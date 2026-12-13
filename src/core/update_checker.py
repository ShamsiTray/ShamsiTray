"""
Update Checker
--------------

Non-blocking application and holiday-data update checks over QtNetwork.

The app check asks the GitHub releases API for the latest release and reports
the release asset's download URL together with its sha256 digest (GitHub
provides it, so downloads can be verified without a separate checksum file).
The holiday check downloads the raw holidays file, validates it, and swaps the
AppData store atomically. Network failures are logged, never raised.

Reply hygiene: every reply is handled exactly once (the finished handler
disconnects itself), is never read after the transport was aborted, and is
released with deleteLater() right after handling. Reading an aborted TLS
transport is what makes Qt print "QIODevice::read (QSslSocket): device not
open" - the warning accompanies the failure, it is not a failure itself.
The asset download additionally streams to disk in readyRead chunks:
nothing is buffered whole in RAM and the reply is never read after finished
beyond whatever bytes are still demonstrably available.
"""
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Optional, Tuple

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

import portable_common as pc
from config import APP_CONFIG
from portable_common import normalize_version
from utils import holiday_io
from utils.logger import setup_logging

# setup_logging, not a bare getLogger: a module logger with no handlers and
# propagate still on inherits the root's WARNING and writes nowhere, so every
# INFO line below (which source answered a check, why a round failed) was
# dropped in the windowed build - the log the user sends could never say
# whether the static feed was used.
logger = setup_logging(__name__)

NETWORK_TIMEOUT_MS = 20000  # slow GitHub routes timed out at 15s too often
DOWNLOAD_INACTIVITY_TIMEOUT_MS = 30000  # stalled-transfer watchdog
# The release asset each flavor consumes: an installed copy updates by running
# the Inno installer; a portable copy replaces itself from the self-contained
# zip (staged and swapped by the updater). A release carries both, so each
# shape must land the flavor on its OWN asset, never on the other's; the
# mirror-spelled prefixes keep old-asset re-uploads from matching twice.
INSTALLER_ASSET_PREFIX = "ShamsiTraySetup"
INSTALLER_ASSET_SUFFIX = ".exe"
PORTABLE_ZIP_ASSET_PREFIX = "ShamsiTrayPortable"
PORTABLE_ZIP_ASSET_SUFFIX = ".zip"
DAY_MS = 24 * 60 * 60 * 1000

# The release's own words, reduced to what the update ask can show: a changelog
# is prose written for a browser, and the offer card is 340px wide. A release
# publisher appends the artifact digests AFTER the human notes, so the reader
# skips that section (and anything pointing at `SHA256SUMS.txt`) rather than
# printing hashes into a dialog - but resumes at the next heading, because the
# prose a publisher puts below the digests is still the release's own words.
RELEASE_NOTES_MAX_LINES = 8
# One source line's runaway guard, never a display budget: the card wraps its
# text, so a normal sentence must pass through whole. This bounds a pasted URL
# or a one-paragraph release, and the cut lands on a word boundary.
RELEASE_NOTES_LINE_CHARS = 240
# A list item keeps a visible marker: the offer is read as a list of changes,
# and stripping the bullet turned it into one wall of prose.
RELEASE_NOTES_BULLET = "• "
_RELEASE_NOTES_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_RELEASE_NOTES_HEADING_RE = re.compile(r"^#{1,6}\s*")
_RELEASE_NOTES_SHA_HEADING_RE = re.compile(r"^sha-?256\b", re.IGNORECASE)
# A line that only points at the digest file: machine data about the artifacts,
# never something the offer's reader needs.
_RELEASE_NOTES_SUMS_RE = re.compile(r"sha-?256\s*sums", re.IGNORECASE)
_RELEASE_NOTES_BULLET_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_RULE_CHARS = set("-*_= ")

# Test hook: point the holiday check at a local server (e.g.
# `python -m http.server` serving a hand-made holidays.json) without touching
# config.py. Set before launch; read on every check. Development-only: frozen
# (installed) builds ignore it, so an environment variable can never redirect
# the update traffic of a user's machine.
HOLIDAYS_URL_ENV = "SHAMSITRAY_HOLIDAYS_URL"

# Round-state vocabulary for the round_finished(app, holidays) signal.
# App: "update_found" / "current" / "unavailable" / "failed" / "skipped"
# (holidays-only round). "unavailable" = a newer release EXISTS but cannot be
# offered safely (no update asset for this flavor, no valid sha256 digest,
# untrusted URL) - reporting that as "current" would tell a manual check
# «بروز است» while a newer release sits on the server.
# Holidays: "updated" / "current" / "failed".
APP_STATE_UPDATE_FOUND = "update_found"
APP_STATE_CURRENT = "current"
APP_STATE_UNAVAILABLE = "unavailable"
APP_STATE_FAILED = "failed"
APP_STATE_SKIPPED = "skipped"
HOLIDAYS_STATE_UPDATED = "updated"
HOLIDAYS_STATE_CURRENT = "current"
HOLIDAYS_STATE_FAILED = "failed"

# Download offers are pinned to GitHub over TLS: the releases API response is
# trusted for the URL only as far as its host is the project's.
SAFE_DOWNLOAD_SCHEME = "https"
SAFE_DOWNLOAD_HOST_SUFFIXES = ("github.com", "githubusercontent.com")


def _version_base_parts(value: str) -> Optional[Tuple[int, ...]]:
    """Numeric dot parts of a version tag, ignoring any pre-release suffix.

    ``1.4.0`` -> (1, 4, 0), ``v2.0`` -> (2, 0), ``1.5.0-beta`` -> (1, 5, 0),
    ``junk`` -> None. The suffix split is what makes a pre-release tag
    comparable at all: without it, ``int('0-beta')`` raises and the tag is
    refused, which reads as "up to date" in the log.
    """
    text = str(value).strip().lstrip('vV ')
    # A pre-release suffix follows the first '-': 1.5.0-beta, 2.0-rc1.
    base = text.split('-', 1)[0].strip()
    if not base:
        return None
    try:
        return tuple(int(p) for p in base.split('.'))
    except ValueError:
        return None


def is_prerelease_tag(tag: str) -> bool:
    """True when a release tag carries a pre-release suffix (``1.5.0-beta``).

    The NAME-BASED fallback of ``is_prerelease_payload``, used only when the
    release payload carries no ``prerelease`` field of its own. Policy:
    pre-releases are never offered as updates - the caller skips them with a
    clear log line rather than a refusal that reads exactly like "the app is
    up to date".
    """
    text = str(tag).strip().lstrip('vV ')
    return '-' in text


def is_prerelease_payload(payload: dict, tag: str) -> bool:
    """Whether the release the payload describes is a pre-release.

    GitHub's own ``prerelease`` flag decides when present - a name-based rule
    alone would blackball a STABLE tag like ``1.4.1-hotfix`` forever (and the
    ``/releases/latest`` endpoint never returns pre-releases or drafts, so the
    flag is authoritative in practice). The tag-suffix check remains only as
    the fallback for payloads without the field (hand-made API responses).
    """
    field = payload.get('prerelease')
    if field is None:
        return is_prerelease_tag(tag)
    return bool(field)


def is_newer_version(latest: str, current: str) -> bool:
    """True when `latest` is strictly newer than `current` (dot-separated integers).

    A pre-release suffix on the tag is ignored for the comparison (the tag's
    base version decides); offering pre-releases is the caller's policy via
    ``is_prerelease_tag``.
    """
    latest_parts = _version_base_parts(latest)
    current_parts = _version_base_parts(current)
    if latest_parts is None or current_parts is None:
        return False
    width = max(len(latest_parts), len(current_parts))
    latest_parts += (0,) * (width - len(latest_parts))
    current_parts += (0,) * (width - len(current_parts))
    return latest_parts > current_parts


def is_safe_download_url(url: str) -> bool:
    """True for https URLs hosted by GitHub.

    ``browser_download_url`` comes from the same API response as the digest, so
    pinning the host adds no tamper resistance against the response itself - it
    guarantees the offer can never point anywhere BUT the project's release
    infrastructure, whatever a compromised or broken API response claims.
    """
    try:
        parsed = urllib.parse.urlparse(str(url))
    except ValueError:
        return False
    if parsed.scheme.lower() != SAFE_DOWNLOAD_SCHEME:
        return False
    host = (parsed.hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in SAFE_DOWNLOAD_HOST_SUFFIXES)


def digest_hex(digest_field: str) -> Optional[str]:
    """Extract the hex part of a GitHub asset digest ('sha256:abc...')."""
    if not digest_field or ':' not in digest_field:
        return None
    algorithm, _, value = digest_field.partition(':')
    return value.lower() if algorithm.lower() == 'sha256' else None


def is_valid_sha256(value: Optional[str]) -> bool:
    """True when ``value`` is a well-formed 64-char hex sha256 digest.

    Used at the update-offer boundary: a missing/empty/malformed digest must
    not slip through as '' and skip the final download checksum comparison,
    leaving the installer accepted unverified.
    """
    return bool(value) and re.fullmatch(r"[0-9a-fA-F]{64}", value) is not None


def file_sha256(path) -> Optional[str]:
    """sha256 hex digest of a local file, or None when it cannot be read.

    Lets the controller reuse an already-downloaded asset when its digest
    matches the release's, instead of re-downloading the same file.
    """
    hasher = hashlib.sha256()
    try:
        with open(os.fspath(path), 'rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                hasher.update(chunk)
    except OSError:
        return None
    return hasher.hexdigest()


def should_notify(latest_version: str, ignored_version: Optional[str]) -> bool:
    """Auto checks stay quiet about versions the user chose to ignore."""
    return latest_version != ignored_version


def update_download_path(asset_url: str) -> Path:
    """Where this flavor's release asset lands: its own file name under the
    machine's temp dir.

    The payload is transient - the apply is its only consumer and the user
    never needs the file - so it belongs where Windows already sweeps it.
    Downloads is the user's folder, and an automatic check writing there
    left a ~100 MB file behind on every update; its one-time fallback (the
    user-data dir) was worse still, because a portable copy's data dir is
    the very tree the swap replaces.
    """
    return Path(tempfile.gettempdir()) / Path(
        urllib.parse.urlparse(asset_url).path).name


def _same_version(first: str, second: str) -> bool:
    """Equality on the numeric version parts, trailing zeros padded
    (``1.4 == 1.4.0``); junk on either side is never equal."""
    left, right = _version_base_parts(first), _version_base_parts(second)
    if left is None or right is None:
        return False
    width = max(len(left), len(right))
    return (left + (0,) * (width - len(left))
            == right + (0,) * (width - len(right)))


def clear_applied_installer(settings, running_version: str) -> str:
    """Remove the setup file a completed install was run from, and forget it.

    The installer relaunches the app (``postinstall`` in SetupScript.iss), so
    the first boot whose own version equals the recorded target is the
    install's proof and the file's only consumer is gone. Equality, never
    «newer»: a later install is not proof THIS file ran, and the next
    download overwrites the pair anyway. A file Windows already swept is the
    same verdict - the record goes too.

    The path came out of a settings file, so the deletion is gated on the
    machine's temp dir (``portable_common.contained_temp_file``); a path
    outside it is forgotten but never touched. A failed unlink keeps the
    pair so a later boot retries.

    Answers the confirmed target version (``""`` when this boot proves no
    install). The caller needs the version, not the path: the same proof is
    what lets the boot announce the completed update, which is something an
    installed copy never says otherwise.
    """
    path_value = str(settings.value(
        APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY, "") or "")
    target = str(settings.value(
        APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "") or "")
    if not path_value or not target:
        return ""
    if not _same_version(running_version, target):
        return ""
    payload = pc.contained_temp_file(path_value)
    if payload is not None:
        try:
            payload.unlink()
        except OSError as e:
            # Keep the pair so a later boot retries; the confirmation waits
            # for the boot that actually finishes this cleanup.
            logger.warning("Could not remove the applied installer at %s: %s",
                           payload, e)
            return ""
        logger.info("Removed the applied installer payload at %s.", payload)
    settings.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY, "")
    settings.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "")
    return target


def release_notes_excerpt(body: str) -> str:
    """The plain-text gist of a release body, for the update offer.

    Markdown is not the app's to render, so headings lose their marks, links
    keep their text, emphasis and code ticks go, and fenced blocks (where a
    publisher's digests live) are dropped whole. A list item keeps a «•» so
    the changes read as a list. A SHA256 section is machine data about the
    artifacts and is skipped whole - the heading, its digest list and the
    line pointing at ``SHA256SUMS.txt`` - but the publisher's prose usually
    continues BELOW it (the app's own releases end with an «Updating» note),
    and that prose is still the release's own words, so the walk resumes at
    the next heading instead of stopping there. A release whose only text
    was that digest block would otherwise offer an entirely blank notes
    area. The result is bounded to ``RELEASE_NOTES_MAX_LINES`` lines; the card
    wraps them, so a line is only cut when it runs away past
    ``RELEASE_NOTES_LINE_CHARS``, and then at a word boundary. "" means the
    release carried nothing a reader could use, and the offer then shows no
    notes at all.
    """
    if not body:
        return ""
    lines = []
    in_fence = False
    skipping_digests = False
    for raw in str(body).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or not line or line.startswith("<!--"):
            continue
        if set(line) <= _RULE_CHARS:
            continue  # a horizontal rule says nothing
        line = _RELEASE_NOTES_LINK_RE.sub(r"\1", line)
        is_heading = bool(_RELEASE_NOTES_HEADING_RE.match(line))
        line = _RELEASE_NOTES_HEADING_RE.sub("", line)
        line = re.sub(r"\*\*|__|`", "", line).strip()
        if is_heading:
            # Only another heading ends the digest section; its own heading
            # starts it and is not prose either.
            skipping_digests = bool(_RELEASE_NOTES_SHA_HEADING_RE.match(line))
            if skipping_digests:
                continue
        if skipping_digests or _RELEASE_NOTES_SUMS_RE.search(line):
            continue
        bulleted = bool(_RELEASE_NOTES_BULLET_RE.match(line))
        line = _RELEASE_NOTES_BULLET_RE.sub("", line).strip()
        if not line or line.lower().startswith("full changelog"):
            continue
        line = _clip_notes_line(line)
        lines.append(RELEASE_NOTES_BULLET + line if bulleted else line)
        if len(lines) >= RELEASE_NOTES_MAX_LINES:
            break
    return "\n".join(lines)


def _clip_notes_line(line: str) -> str:
    """Bound a runaway line at a word boundary; a normal sentence passes whole."""
    if len(line) <= RELEASE_NOTES_LINE_CHARS:
        return line
    cut = line[:RELEASE_NOTES_LINE_CHARS - 1]
    space = cut.rfind(" ")
    if space > RELEASE_NOTES_LINE_CHARS // 2:
        cut = cut[:space]
    return cut.rstrip(" \t،,;:.") + "…"


def _asset_flavor_shape() -> Tuple[str, str]:
    """(asset name prefix, suffix) the running flavor consumes."""
    if APP_CONFIG.IS_PORTABLE_BUILD:
        return PORTABLE_ZIP_ASSET_PREFIX, PORTABLE_ZIP_ASSET_SUFFIX
    return INSTALLER_ASSET_PREFIX, INSTALLER_ASSET_SUFFIX


def _version_tokens(name: str) -> Tuple[str, ...]:
    """Normalized dotted version tokens present in an asset name."""
    tokens = []
    for match in re.findall(r"\d+(?:\.\d+)+", name):
        normalized = normalize_version(match)
        if normalized is not None:
            tokens.append(normalized)
    return tuple(tokens)


def _find_update_asset(payload: dict, prefix: str, suffix: str) -> Optional[dict]:
    """The release asset named by the given shape, or None."""
    candidates = []
    for asset in payload.get('assets', []):
        name = str(asset.get('name', ''))
        if name.startswith(prefix) and name.endswith(suffix):
            candidates.append(asset)
    if not candidates:
        return None
    # A release can carry more than one matching asset (re-upload, legacy
    # naming), and a candidate that explicitly names a different version is
    # never this release's asset - the updater would refuse its executable's
    # version. Names with no version token stay eligible; the match is a
    # complete version token, so v1.4.1 never selects v1.4.10.
    tag = str(payload.get('tag_name', '')).strip().lstrip('vV ')
    release_tokens = _version_tokens(tag) if tag else ()
    release_version = release_tokens[0] if release_tokens else None
    if release_version is not None:
        compatible = []
        for asset in candidates:
            name = str(asset.get('name', ''))
            tokens = _version_tokens(name)
            if not tokens or release_version in tokens:
                compatible.append(asset)
        if not compatible:
            return None
        candidates = compatible
    if tag:
        canonical = f"{prefix}-{tag}{suffix}"
        for asset in candidates:
            name = str(asset.get('name', ''))
            if name == canonical:
                return asset
    if release_version is not None:
        for asset in candidates:
            name = str(asset.get('name', ''))
            if release_version in _version_tokens(name):
                return asset
    return candidates[0]


class UpdateChecker(QObject):
    app_update_available = Signal(str, str, str, str)  # version, asset_url, sha256_hex, notes
    holidays_updated = Signal()
    no_updates = Signal()  # app current AND holidays current: nothing changed, nothing failed
    check_failed = Signal(str)
    check_concluded = Signal(bool)  # True when the APP check failed (retry verdict)
    # One signal carrying the WHOLE round's verdict: (app, holidays) using the
    # APP_STATE_* / HOLIDAYS_STATE_* constants. The controller builds its
    # manual-check message from here, so the two halves of a round can never be
    # reported separately or falsely.
    round_finished = Signal(str, str)
    download_progress = Signal(int, int)  # received bytes, total bytes (-1 if unknown)
    update_downloaded = Signal(str, str, str)  # verified local file path, version, release sha256
    download_failed = Signal(str)

    def __init__(self, current_data_version: int = 0, parent=None):
        super().__init__(parent)
        self._current_data_version = current_data_version
        self._manager = QNetworkAccessManager(self)
        self._pending = 0
        self._round_kind = "full"  # "full" = app + holidays, "holidays" = quiet refresh
        self._app_found: Optional[Tuple[str, str, str, str]] = None
        self._app_failed = False
        self._app_unavailable = False
        self._holidays_applied = False
        self._holidays_failed = False
        self._download_reply: Optional[QNetworkReply] = None

    # --- checks ---

    @property
    def round_kind(self) -> str:
        """What the current (or last configured) round asks: "full" or "holidays".

        Read by the controller when a manual check lands on a busy checker, so a
        press during a quiet holidays-only refresh can QUEUE a full check instead
        of marking that refresh manual - a skipped round must never message, so
        marking it would swallow the press. Meaningful only while a round is in
        flight (``check()`` returned False); between rounds it simply carries the
        last round's kind.
        """
        return self._round_kind

    def _holidays_url(self) -> str:
        """Holiday endpoint, honouring the test override only outside a build.

        The env hook is a development aid: a frozen (installed) build ignores
        it, so an environment variable can never redirect the update traffic of
        a user's machine.
        """
        override = ""
        if not getattr(sys, 'frozen', False):
            override = os.environ.get(HOLIDAYS_URL_ENV, "").strip()
        return override or APP_CONFIG.HOLIDAYS_UPDATE_URL

    def check(self) -> bool:
        """Fire both update checks asynchronously; results arrive via signals.

        Returns True only when a round actually started. Callers that track
        whether the running round is manual must set that flag only on True:
        setting it unconditionally mis-attributes an in-flight automatic round
        when this call was a no-op (the ``_pending`` guard).
        """
        if self._pending:
            return False
        self._round_kind = "full"
        self._app_found = None
        self._app_failed = False
        self._app_unavailable = False
        self._holidays_applied = False
        self._holidays_failed = False
        self._get(APP_CONFIG.APP_RELEASES_API_URL, self._on_app_reply)
        self._get(self._holidays_url(), self._on_holidays_reply)
        return True

    def check_holidays(self) -> bool:
        """Quiet holidays-only refresh: no app check, no app verdict.

        A failed holiday fetch must not wait 24h for the next full round, but
        retrying the FULL round would re-pop the app popup after "remind later"
        and stamp "last checked" on a round that never asked the app question.
        This refetches just the holiday file; it emits holidays_updated on
        success (the normal refresh path) and round_finished("skipped", ...) -
        never check_concluded, so the app verdict and its stamping stay
        untouched. Returns True when started.
        """
        if self._pending:
            return False
        self._round_kind = "holidays"
        self._holidays_applied = False
        self._holidays_failed = False
        self._get(self._holidays_url(), self._on_holidays_reply)
        return True

    def cancel_download(self):
        if self._download_reply is not None:
            self._download_reply.abort()
            self._download_reply = None

    def is_downloading(self) -> bool:
        """True while an update download is in flight.

        Lets the controller refuse a second download request BEFORE building its
        progress dialog, so a repeated «دانلود» can never spawn an orphaned,
        frozen dialog next to the live one.
        """
        return self._download_reply is not None

    def _get(self, url: str, handler):
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(NETWORK_TIMEOUT_MS)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        request.setRawHeader(b"User-Agent", f"{APP_CONFIG.APP_NAME}/{APP_CONFIG.APP_VERSION}".encode())
        reply = self._manager.get(request)
        self._pending += 1

        def on_finished():
            # One-shot by construction: a reply's finished() must be handled
            # exactly once, then the reply is released. A lambda left connected
            # would re-enter after a timeout abort and read an already-closed
            # device ("device not open").
            try:
                reply.finished.disconnect(on_finished)
            except TypeError:
                pass
            try:
                handler(reply)
            except Exception:
                # The handler's own finally-block emits Qt signals (the conclude
                # path emits several); an exception raised by a slot could
                # otherwise escape back into Qt's C++ dispatch, which PyQt
                # answers with qFatal. Contain it: the pending bookkeeping
                # already ran inside the handler.
                logger.exception("Update reply handler raised; containing the error.")
            finally:
                reply.deleteLater()

        reply.finished.connect(on_finished)

    @staticmethod
    def _error_text(reply: QNetworkReply) -> str:
        error = reply.error()
        return f"{error.name} ({error.value}): {reply.errorString()}"

    def _finish_request(self):
        self._pending -= 1
        if self._pending <= 0:
            self._conclude()

    def _conclude(self):
        holidays_state = (HOLIDAYS_STATE_UPDATED if self._holidays_applied
                          else HOLIDAYS_STATE_FAILED if self._holidays_failed
                          else HOLIDAYS_STATE_CURRENT)
        if self._round_kind == "holidays":
            # Quiet refresh: only the holiday outcome exists to report.
            if self._holidays_applied:
                self.holidays_updated.emit()
            self.round_finished.emit(APP_STATE_SKIPPED, holidays_state)
            return
        app_state = (APP_STATE_UPDATE_FOUND if self._app_found
                     else APP_STATE_FAILED if self._app_failed
                     else APP_STATE_UNAVAILABLE if self._app_unavailable
                     else APP_STATE_CURRENT)
        if self._app_found:
            self.app_update_available.emit(*self._app_found)
        if self._holidays_applied:
            self.holidays_updated.emit()
        if self._app_found is None:
            if self._app_failed:
                self.check_failed.emit("network")
            elif self._app_unavailable:
                # The skip paths already logged WHY the release cannot be
                # offered; it must not read as "no updates".
                pass
            elif holidays_state == HOLIDAYS_STATE_CURRENT:
                # "No updates" must mean the holidays are CURRENT, not merely
                # "didn't change": a failed holiday fetch must not read as
                # "app and holiday file are up to date".
                self.no_updates.emit()
        # One end-of-round signal carrying the WHOLE verdict, so the controller
        # can message a manual check without reporting the two halves separately
        # (or falsely).
        self.round_finished.emit(app_state, holidays_state)
        # Definitive end of this round, success or not: lets the controller
        # stamp "last checked" only for real answers and retry the rest.
        #
        # The verdict tracks the APP check only. The holiday refresh has its own
        # state and log line, and a failed holiday download must not mark the
        # whole round failed - that would retry the app update every 10 minutes
        # and bring the popup back after "remind later". An UNAVAILABLE round
        # counts as failed here: no clean stamp, so the release is re-checked
        # instead of waiting out the 24h gate.
        self.check_concluded.emit(self._app_failed or self._app_unavailable)

    def _on_app_reply(self, reply: QNetworkReply):
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                raise RuntimeError(self._error_text(reply))
            # Aborted replies (timeout / remote close) must never be read:
            # reading a closed TLS transport is exactly what makes Qt print
            # "QIODevice::read (QSslSocket): device not open".
            payload_text = bytes(reply.readAll()).decode('utf-8') if reply.isOpen() else ''
            payload = json.loads(payload_text)
            tag = str(payload.get('tag_name', '')).strip()
            if is_prerelease_payload(payload, tag):
                # Policy: pre-releases are never offered; log the skip so it
                # cannot be mistaken for "App is up to date".
                logger.info(f"Ignoring pre-release {tag!r}; only stable releases are offered.")
                return
            if not is_newer_version(tag, APP_CONFIG.APP_VERSION):
                logger.info(f"App is up to date (latest release: {tag or 'unknown'}).")
                return
            asset = self._find_update_asset(payload)
            if asset is None:
                # A newer release exists but cannot be offered: the round must
                # report "unavailable", not "current".
                self._app_unavailable = True
                logger.warning(f"Release {tag} has no update asset for this copy's flavor; the app update offer is unavailable.")
                return
            sha256 = digest_hex(str(asset.get('digest', '')))
            if not is_valid_sha256(sha256):
                # A release without a verifiable digest is never offered: an
                # empty digest would compare equal and skip the download's final
                # sha256 check, accepting the update asset unverified.
                self._app_unavailable = True
                logger.warning(f"Release {tag} update asset has no valid sha256 digest; the app update offer is unavailable.")
                return
            download_url = str(asset['browser_download_url'])
            if not is_safe_download_url(download_url):
                # The offer is pinned to GitHub over https. The digest protects
                # against corruption, not a tampered response - an unexpected
                # host/scheme is refused outright.
                self._app_unavailable = True
                logger.warning(f"Release {tag} update asset URL is not a trusted GitHub https URL; the app update offer is unavailable.")
                return
            version = tag.lstrip('vV ')
            notes = release_notes_excerpt(payload.get('body', ''))
            self._app_found = (version, download_url, sha256, notes)
            logger.info(f"App update available: {version}")
        except Exception as e:
            self._app_failed = True
            logger.warning(f"App update check failed: {e}")
        finally:
            self._finish_request()

    @staticmethod
    def _find_update_asset(payload: dict) -> Optional[dict]:
        """The release asset the running flavor consumes (config's verdict)."""
        return _find_update_asset(payload, *_asset_flavor_shape())

    def _on_holidays_reply(self, reply: QNetworkReply):
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                raise RuntimeError(self._error_text(reply))
            payload = bytes(reply.readAll()) if reply.isOpen() else b""
            # Validate the payload fully BEFORE comparing versions: an invalid
            # or unversioned remote reads as version 0 and looks exactly like
            # "nothing newer", which would silently end the check.
            validated = holiday_io.validate_payload(payload)
            if validated is None:
                self._holidays_failed = True
                return
            _parsed, remote_version = validated
            if remote_version <= self._current_data_version:
                logger.info(f"Holiday data is up to date (remote version {remote_version}).")
                return
            # The payload was already fully validated above: hand that result
            # to replace_store so it is parsed exactly once.
            if not holiday_io.replace_store(payload, validated=validated):
                self._holidays_failed = True
                return
            self._current_data_version = remote_version
            self._holidays_applied = True
        except Exception as e:
            self._holidays_failed = True
            logger.warning(f"Holiday update check failed: {e}")
        finally:
            self._finish_request()

    # --- update asset download ---

    def download_update(self, url: str, destination, expected_sha256: str = '',
                        version: str = '') -> bool:
        """Stream the update asset to `destination` chunk by chunk; emits
        download_progress, then update_downloaded(path, version, sha256) after sha256
        verification, or download_failed. Returns True when a download was
        started, False when it was rejected (another one already running).

        The asset is the flavor's own release file (the Inno installer for an
        installed copy, the portable zip for a portable one - see
        _asset_flavor_shape); neither goes anywhere it does not belong until
        the controller offers it to the user.

        Data is consumed in readyRead as it arrives and written straight to a
        `<name>.part` file, which is renamed over `destination` only after the
        digest verifies. Streaming keeps RAM flat regardless of file size,
        and it never reads the reply after finished - a finished-time readAll()
        can land after the transport has already closed, the exact "read a
        closed device" pattern behind Qt's "QIODevice::read (QSslSocket):
        device not open" noise when the remote (or a middlebox) drops the
        connection right at the end of the transfer. A crash mid-download
        leaves at worst a harmless stray .part file in the temp dir.

        Robustness: exactly one download may run at a time (two would overwrite
        the shared reply/hasher state mid-flight), the readyRead slot catches
        OSError so a slot exception cannot abort the whole process (Qt calls
        qFatal for those), and an inactivity watchdog fails a stalled connection
        after DOWNLOAD_INACTIVITY_TIMEOUT_MS instead of hanging the dialog
        forever.

        A rejected second request returns False and emits NOTHING: reusing
        ``download_failed`` for it would close the live download dialog and
        display "download failed" while the first transfer is still running
        fine in the background.
        """
        if self._download_reply is not None:
            logger.warning("Update download ignored: another download is already in progress.")
            return False

        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(0)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        request.setRawHeader(b"User-Agent", f"{APP_CONFIG.APP_NAME}/{APP_CONFIG.APP_VERSION}".encode())
        destination_path = os.fspath(destination)
        part_path = destination_path + ".part"
        try:
            file_handle = open(part_path, "wb")
        except OSError as e:
            logger.error(f"Update download failed: cannot write {part_path}: {e}")
            self.download_failed.emit(str(e))
            return False

        self._download_reply = self._manager.get(request)
        reply = self._download_reply
        reply.downloadProgress.connect(self.download_progress.emit)
        hasher = hashlib.sha256()
        # One decision per download, ever: the watchdog, an I/O error and the
        # natural finished all race for the same cleanup/report path.
        settled = [False]
        # Watches for a stalled transfer: transfer timeouts are disabled for
        # downloads (large file over slow links), so nothing else catches a
        # connection that simply stops delivering bytes.
        watchdog = QTimer(reply)
        watchdog.setSingleShot(True)
        watchdog.setInterval(DOWNLOAD_INACTIVITY_TIMEOUT_MS)

        def _discard_part():
            nonlocal file_handle
            if file_handle is not None:
                try:
                    file_handle.close()
                except OSError:
                    pass
                file_handle = None
            try:
                os.remove(part_path)
            except OSError:
                pass

        def _fail(message: str):
            _discard_part()
            logger.error(f"Update download failed: {message}")
            self.download_failed.emit(message)

        def on_ready_read():
            try:
                watchdog.start()  # data flowed: restart the inactivity window
                try:
                    # Consume whatever arrived now; readAll() is only ever called
                    # on the open transport inside this handler.
                    data = bytes(reply.readAll())
                    if data:
                        hasher.update(data)
                        file_handle.write(data)
                except OSError as e:
                    # Disk full / AV scanning the .part: an exception escaping a Qt
                    # slot hard-aborts the process (qFatal), so I/O failures are
                    # converted into the normal download_failed flow here.
                    if not settled[0]:
                        settled[0] = True
                        watchdog.stop()
                        reply.abort()
                        release_reply()
                        _fail(str(e))
            except Exception:
                # Same qFatal rule as the finished handler: whatever a connected
                # slot raised, it must not escape back into Qt's dispatch.
                logger.exception("Update download read handler raised; containing the error.")

        def release_reply():
            if self._download_reply is reply:
                self._download_reply = None
            try:
                reply.finished.disconnect(on_finished)
            except TypeError:
                pass
            try:
                reply.readyRead.disconnect(on_ready_read)
            except TypeError:
                pass
            reply.deleteLater()

        def on_watchdog_timeout():
            if settled[0]:
                return
            settled[0] = True
            try:
                reply.abort()
                release_reply()
                _fail(f"no data for {DOWNLOAD_INACTIVITY_TIMEOUT_MS // 1000}s; connection stalled")
            except Exception:
                # _fail emits a Qt signal: a raising slot must not escape into Qt.
                logger.exception("Update download watchdog handler raised; containing the error.")

        def on_finished():
            # One-shot by construction: disconnect both handlers, then decide.
            # No readAll() "just in case" here: the transport may already be
            # closed by the time finished runs, and only bytesAvailable() data
            # (a final readyRead racing finished) is still legitimately there.
            nonlocal file_handle
            release_reply()
            watchdog.stop()
            if settled[0]:
                # The watchdog or an I/O error already cleaned up and reported;
                # this late finished belongs to the aborted transport.
                return
            settled[0] = True
            try:
                try:
                    error = reply.error()
                    if error != QNetworkReply.NetworkError.NoError:
                        raise RuntimeError(
                            "canceled" if error == QNetworkReply.NetworkError.OperationCanceledError
                            else self._error_text(reply))
                    if reply.bytesAvailable():
                        tail = bytes(reply.readAll())
                        hasher.update(tail)
                        file_handle.write(tail)
                    file_handle.close()
                    file_handle = None
                    if expected_sha256 and hasher.hexdigest() != expected_sha256.lower():
                        raise RuntimeError("Downloaded update failed the sha256 check; it was not saved.")
                    os.replace(part_path, destination_path)
                    logger.info(f"Update file saved to {destination_path} (sha256 verified).")
                    trusted_digest = expected_sha256.lower()
                    self.update_downloaded.emit(destination_path, version,
                                                trusted_digest)
                except Exception as e:
                    _discard_part()
                    logger.error(f"Update download failed: {e}")
                    self.download_failed.emit(str(e))
            except Exception:
                # update_downloaded/download_failed land in application slots;
                # an exception raised there must never escape into Qt (qFatal).
                logger.exception("Update download completion handler raised; containing the error.")

        watchdog.timeout.connect(on_watchdog_timeout)
        watchdog.start()
        reply.readyRead.connect(on_ready_read)
        reply.finished.connect(on_finished)
        return True
