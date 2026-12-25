"""
Update Checker
--------------

Non-blocking application and holiday-data update checks over QtNetwork.

The app check reads the static update feed first - ``update.json``, a file the
release step commits beside the release it describes - and only falls back to
the GitHub releases API when the feed cannot answer. Both transports produce
one payload shape, so the offer rules live in one place; the feed is primary
because GitHub's hourly API allowance is charged per source IP, and a mobile
carrier's CGNAT address can carry thousands of this app's users on one bucket.
Either source also names the release asset's download URL and its sha256
digest, so a download is verified without a separate checksum file.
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
import datetime
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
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
# Six parallel range requests beat one on the link this was measured on: six
# streams ran 1.35-1.7x the single-stream median with no run slower than the
# single stream's best, while two and four bought almost nothing. One number
# to tune.
DOWNLOAD_SEGMENTS = 6
# Below this the extra round trips cost more than the parallelism buys.
DOWNLOAD_SEGMENT_MIN_BYTES = 4 * 1024 * 1024
# Six streams answering in ~25 KB chunks reached 2200 progress emissions for a
# 52 MB asset (420 a second), and every one of them re-lays the download card's
# counters. The counter is read by a person, so it is told at a human rate; a
# single stream never needed this because its chunks were already large.
DOWNLOAD_PROGRESS_INTERVAL_MS = 100
# The release asset each flavor consumes: an installed copy updates by running
# the Inno installer; a portable copy replaces itself from the self-contained
# zip (staged and swapped by the updater). A release carries both, so each
# shape must land the flavor on its OWN asset, never on the other's; the
# mirror-spelled prefixes keep old-asset re-uploads from matching twice.
INSTALLER_ASSET_PREFIX = "ShamsiTraySetup"
INSTALLER_ASSET_SUFFIX = ".exe"
PORTABLE_ZIP_ASSET_PREFIX = "ShamsiTrayPortable"
PORTABLE_ZIP_ASSET_SUFFIX = ".zip"
# The static feed's own schema version. A build reads only the schema it knows:
# an unknown one is refused and the releases API answers instead, which is what
# keeps a shipped build from misreading a file a later release changed.
RELEASE_FEED_SCHEMA = 1
# The two app-update sources, named where the cached answer remembers which one
# it came from (an ETag is only meaningful to the host that issued it).
RELEASE_SOURCE_FEED = "feed"
RELEASE_SOURCE_API = "api"
DAY_MS = 24 * 60 * 60 * 1000

# How many lines of a changelog the offer's notes box shows AT ONCE. A view cap,
# never a budget on the release's own words: the box scrolls past it, so a long
# changelog is reachable in full instead of being cut down to its first few
# lines (the shape a reader reported as "it cuts off most of the text").
RELEASE_NOTES_VIEW_LINES = 10
# A sanity bound on the excerpt itself, sized so no real changelog meets it (the
# app's own releases run about thirty lines) while a runaway body cannot build a
# label thousands of lines tall. Reaching it appends its own ellipsis line.
RELEASE_NOTES_MAX_LINES = 120
# One source line's runaway guard, never a display budget: the card wraps a
# normal sentence, so the guard has to sit far above real prose (the app's own
# changelog runs to ~250-character bullets) and only catch what is genuinely
# unreadable in a 340px card - a pasted URL, a whole paragraph on one line. The
# cut lands on a word boundary.
RELEASE_NOTES_LINE_CHARS = 600
# The two line kinds the excerpt keeps apart, because the offer renders them as
# a LIST rather than a wall: a section heading and a bullet. The markers are the
# app's own single-character ones (not the publisher's markdown level) so the
# plain form still reads as an outline, and the card can tell the rows apart.
NOTES_HEADING_MARK = "# "
NOTES_BULLET_MARK = "- "
# The commit prefix the app's own release notes lead with («fix(update): …»):
# rendering it as its own badge is what makes a wall of same-looking rows
# scannable at a glance.
RELEASE_NOTE_PREFIX_RE = re.compile(
    r"^(?P<kind>feat|fix|perf|refactor|docs|test|style|build|ci|chore|revert)"
    r"(?P<scope>\([^)]*\))?!?:\s*(?P<text>.+)$", re.IGNORECASE)
_RELEASE_NOTES_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_RELEASE_NOTES_HEADING_RE = re.compile(r"^#{1,6}\s*")
_RELEASE_NOTES_SHA_HEADING_RE = re.compile(r"^sha-?256\b", re.IGNORECASE)
# GitHub's generated notes open with a section heading that says nothing about
# this release («What's Changed» above every one of them): the offer's own
# section captions are the outline, so that wrapper heading is noise.
_RELEASE_NOTES_NOISE_HEADING_RE = re.compile(
    r"^what(?:[’']s)?\s+changed\b", re.IGNORECASE)
# A line that only points at the digest file: machine data about the artifacts,
# never something the offer's reader needs.
_RELEASE_NOTES_SUMS_RE = re.compile(r"sha-?256\s*sums", re.IGNORECASE)
_RELEASE_NOTES_BULLET_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_RULE_CHARS = set("-*_= ")

# A rate-limited check is a REFUSAL, not a failure, and the two must never share
# a wording: GitHub answers 403/429 and says when it will accept again, while
# "your internet is down" is a different diagnosis entirely. Pressing on before
# the reset is exactly what GitHub's docs warn can escalate to a ban, so the
# wait is honoured instead of retried.
RATE_LIMIT_FALLBACK_S = 60
_RATE_LIMIT_BODY_RE = re.compile(r"rate limit", re.IGNORECASE)
_RATE_LIMIT_STATUSES = (403, 429)

# Why a round produced no answer. The controller words each one differently,
# because they are different facts about the user's network and GitHub's own
# behaviour - collapsing them into one "check your internet connection" line is
# what made a rate-limited or slow round look like a broken connection.
FAILURE_UNREACHABLE = "unreachable"  # no route to GitHub at all
FAILURE_SLOW = "slow"                # reachable, but no answer in time
FAILURE_SERVER = "server"            # GitHub answered with something unusable
_UNREACHABLE_ERRORS = frozenset((
    "HostNotFoundError", "ConnectionRefusedError", "NetworkSessionFailedError",
    "TemporaryNetworkFailureError", "UnknownNetworkError",
    "ProxyConnectionRefusedError", "ProxyNotFoundError",
    "ProxyTimeoutError", "ProxyAuthenticationRequiredError",
))
_SLOW_ERRORS = frozenset((
    "TimeoutError", "OperationCanceledError", "BackgroundRequestNotAllowedError",
))


@dataclass(frozen=True)
class RateLimit:
    """How long the server asked this client to wait before asking again."""

    wait_s: int
    until: "datetime.datetime"


def _header(headers: dict, name: str) -> str:
    """One response header, case-insensitively, stripped ("" when absent)."""
    lowered = str(name).lower()
    for key, value in headers.items():
        if str(key).lower() == lowered:
            return str(value).strip()
    return ""


def _retry_after_seconds(headers: dict, now: "datetime.datetime") -> Optional[int]:
    """The wait a rate-limit response asked for, from any of its own headers.

    ``retry-after`` is either a delta in seconds or an HTTP date (RFC 9110
    allows both), and GitHub's secondary limits use it. The primary limit only
    says when the window RESETS, as an epoch stamp in ``x-ratelimit-reset``.
    Neither being present is the fallback the module documents.
    """
    raw = _header(headers, "retry-after")
    if raw:
        try:
            seconds = int(float(raw))
        except ValueError:
            seconds = 0
            try:
                moment = parsedate_to_datetime(raw)
                if moment.tzinfo is not None:
                    moment = moment.astimezone().replace(tzinfo=None)
                seconds = int((moment - now).total_seconds())
            except (TypeError, ValueError, IndexError, OverflowError):
                seconds = 0
        if seconds > 0:
            return seconds
    reset = _header(headers, "x-ratelimit-reset")
    if reset:
        try:
            seconds = int(float(reset) - now.timestamp())
        except ValueError:
            seconds = 0
        if seconds > 0:
            return seconds
    return None


def rate_limit_wait(status_code: int, headers: dict, body_text: str,
                    now: "datetime.datetime") -> Optional[RateLimit]:
    """The wait this response imposes, or None when it is not a refusal.

    429 is always a rate limit. 403 only counts as one when GitHub's own
    signals say so (``x-ratelimit-remaining: 0``, or the documented body
    message) - a bare 403 is a permission problem, and reporting that as "too
    many requests" would send the user off to wait for nothing.
    """
    if status_code not in _RATE_LIMIT_STATUSES:
        return None
    exhausted = _header(headers, "x-ratelimit-remaining") == "0"
    if status_code == 403 and not exhausted and not _RATE_LIMIT_BODY_RE.search(body_text or ""):
        return None
    wait = _retry_after_seconds(headers, now) or RATE_LIMIT_FALLBACK_S
    wait = max(1, int(wait))
    return RateLimit(wait_s=wait, until=now + datetime.timedelta(seconds=wait))


def classify_network_failure(error_name: str) -> str:
    """The failure vocabulary a transport error maps onto (see FAILURE_*)."""
    name = str(error_name or "")
    if name in _UNREACHABLE_ERRORS:
        return FAILURE_UNREACHABLE
    if name in _SLOW_ERRORS:
        return FAILURE_SLOW
    return FAILURE_SERVER


def _now() -> "datetime.datetime":
    """The clock behind every rate-limit verdict (tests pin it)."""
    return datetime.datetime.now()


# Test hook: point the holiday check at a local server (e.g.
# `python -m http.server` serving a hand-made holidays.json) without touching
# config.py. Set before launch; read on every check. Development-only: frozen
# (installed) builds ignore it, so an environment variable can never redirect
# the update traffic of a user's machine.
HOLIDAYS_URL_ENV = "SHAMSITRAY_HOLIDAYS_URL"

# Round-state vocabulary for the round_finished(app, holidays) signal.
# App: "update_found" / "current" / "unavailable" / "failed" / "limited" /
# "skipped" (holidays-only round). "unavailable" = a newer release EXISTS but
# cannot be offered safely (no update asset for this flavor, no valid sha256
# digest, untrusted URL) - reporting that as "current" would tell a manual
# check «بروز است» while a newer release sits on the server. "limited" = the
# server refused the round and named when it would accept again, which is a
# different answer from "your connection is down" and must not be worded as one.
# Holidays: "updated" / "current" / "failed".
APP_STATE_UPDATE_FOUND = "update_found"
APP_STATE_CURRENT = "current"
APP_STATE_UNAVAILABLE = "unavailable"
APP_STATE_FAILED = "failed"
APP_STATE_LIMITED = "limited"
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


def asset_size_bytes(asset: dict) -> int:
    """The release asset's own byte size, or 0 when it did not name one.

    0 means "unknown", never a zero-byte download: the offer words it by saying
    nothing extra, so a missing or malformed field must not reach the card as a
    size. bools are refused here for the same reason they are refused in any
    length - True is not a byte count.
    """
    value = asset.get('size')
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value > 0 else 0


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


def _has_part_prefix(part_path: str) -> bool:
    """Is there a resumable part on disk already?

    A prefix rules the parallel split out, because continuing one is exactly
    what the single-stream path knows how to do.
    """
    try:
        return os.path.getsize(part_path) > 0
    except OSError:
        return False


def _content_length(reply: QNetworkReply) -> int:
    """The body size a reply declared, or 0 when it named none.

    ``rawHeader`` is asked with a ``str`` in PySide6; it rejects ``bytes``.
    """
    raw = bytes(reply.rawHeader("Content-Length") or b"")
    try:
        value = int(raw.decode("latin-1").strip())
    except (ValueError, UnicodeDecodeError):
        return 0
    return value if value > 0 else 0


def _content_range_start(raw: bytes) -> Optional[int]:
    """The first byte offset a 206's ``Content-Range`` names, or None.

    ``Content-Range: bytes 1234-5678/9012`` - only the first number matters
    here: it says where in the asset this body begins, which is the one thing
    that decides whether the bytes already on disk really are its prefix. An
    unreadable or absent header answers None, which never equals a resumable
    offset and so falls back to a fresh transfer.
    """
    try:
        text = bytes(raw or b"").decode("latin-1")
    except (TypeError, UnicodeDecodeError):
        return None
    match = re.match(r"\s*bytes\s+(\d+)\s*-", text, re.IGNORECASE)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _same_version(first: str, second: str) -> bool:
    """Equality on the numeric version parts, trailing zeros padded
    (``1.4 == 1.4.0``); junk on either side is never equal."""
    left, right = _version_base_parts(first), _version_base_parts(second)
    if left is None or right is None:
        return False
    width = max(len(left), len(right))
    return (left + (0,) * (width - len(left))
            == right + (0,) * (width - len(right)))


def _pending_installer(settings) -> Tuple[str, str]:
    path_value = str(settings.value(
        APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY, "") or "")
    target = str(settings.value(
        APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "") or "")
    return path_value, target


def pending_installer_matches(settings, running_version: str) -> bool:
    """Whether the store still holds an installer whose target this boot runs.

    A failed cleanup keeps the pending pair for a later boot; the generic
    version-change notice must stay quiet meanwhile, or the update would be
    announced twice once the cleanup path finally proves it.
    """
    path_value, target = _pending_installer(settings)
    return bool(path_value and target
                and _same_version(running_version, target))


def discard_pending_installer(settings) -> None:
    """Forget a retained pending-installer pair without announcing an update.

    A fresh installation over retained data inherits the previous copy's
    bookkeeping, including a setup path/target left behind by an install that
    was uninstalled before the boot could prove it. The pair must never make
    this boot claim an update, so it is cleared together. The payload is only
    removed when it still sits inside the machine temp dir, through the same
    containment rule ``clear_applied_installer`` uses.
    """
    path_value, target = _pending_installer(settings)
    if not path_value and not target:
        return
    payload = pc.contained_temp_file(path_value) if path_value else None
    if payload is not None:
        try:
            payload.unlink()
        except OSError as e:
            logger.warning("Could not remove the stale installer at %s: %s",
                           payload, e)
        else:
            logger.info("Removed the stale installer payload at %s.", payload)
    settings.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY, "")
    settings.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "")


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
    path_value, target = _pending_installer(settings)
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
    """The release body reduced to the shape the offer renders.

    Markdown is not the app's to render, so headings lose their degree marks,
    links keep their text, code ticks go, and fenced blocks (where a
    publisher's digests live) are dropped whole. What is KEPT is the outline:
    a heading line carries ``NOTES_HEADING_MARK`` and a list item
    ``NOTES_BULLET_MARK``, so the offer can lay the changelog out as sections
    and bullets instead of one flat wall of same-looking sentences. Those two
    markers are the app's own (the publisher's ``#``-level is not carried), and
    the plain text still reads as an outline. A bold run keeps its ``**`` pair
    for the same reason - it is the one level inside a row (a bullet's lead-in
    term), and the renderer colours and weights it. GitHub's «What's Changed»
    wrapper heading is dropped outright: every generated release carries it, so
    it names the sheet rather than anything in this release.

    A SHA256 section is machine data about the artifacts and is skipped whole -
    the heading, its digest list and the line pointing at ``SHA256SUMS.txt`` -
    but the publisher's prose usually continues BELOW it (the app's own releases
    end with an «Updating» note), and that prose is still the release's own
    words, so the walk resumes at the next heading instead of stopping there. A
    release whose only text was that digest block would otherwise offer an
    entirely blank notes area.

    Nothing here is priced in what the card can show: the box scrolls, so the
    whole changelog stays reachable. Only two bounds exist - ``RELEASE_NOTES_MAX_LINES``
    (a sanity ceiling no real changelog reaches, marked by its own ellipsis line)
    and ``RELEASE_NOTES_LINE_CHARS`` (one runaway line, cut at a word boundary
    since the card wraps the rest). "" means the release carried nothing a
    reader could use, and the offer then shows no notes at all.
    """
    if not body:
        return ""
    lines = []
    in_fence = False
    skipping_digests = False
    truncated = False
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
        # Inline emphasis is a LEVEL the offer renders: a bullet's bold lead-in
        # («**Event manager** (مدیریت رویدادها): ») is the reader's handle on
        # the row, so the bold markers survive the reduction instead of being
        # flattened into the sentence. ``__bold__`` folds onto the same pair;
        # code ticks go, because their words are read as words.
        line = re.sub(r"`", "", line.replace("__", "**")).strip()
        # The verdicts below read the WORDS, not the markers: a rendered bold
        # pair must not hide a line from the rules that classify it.
        plain = line.replace("**", "")
        if is_heading:
            if _RELEASE_NOTES_NOISE_HEADING_RE.match(plain):
                continue
            # Only another heading ends the digest section; its own heading
            # starts it and is not prose either.
            skipping_digests = bool(_RELEASE_NOTES_SHA_HEADING_RE.match(plain))
            if skipping_digests:
                continue
        if skipping_digests or _RELEASE_NOTES_SUMS_RE.search(line):
            continue
        bulleted = bool(_RELEASE_NOTES_BULLET_RE.match(line))
        line = _RELEASE_NOTES_BULLET_RE.sub("", line).strip()
        if not line or line.replace("**", "").lower().startswith("full changelog"):
            continue
        line = _clip_notes_line(line)
        if bulleted:
            line = NOTES_BULLET_MARK + line
        elif is_heading:
            line = NOTES_HEADING_MARK + line
        lines.append(line)
        if len(lines) >= RELEASE_NOTES_MAX_LINES:
            truncated = True
            break
    if truncated:
        lines.append("…")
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


_CACHED_RELEASE_KEYS = ("tag_name", "prerelease", "draft", "body")
_CACHED_ASSET_KEYS = ("name", "browser_download_url", "digest", "size")


def _trim_release_payload(payload) -> Optional[dict]:
    """The part of a release answer a 304 has to re-emit, and nothing else.

    A 304 carries no body, so the stored answer must be able to produce the
    same offer on its own: the tag, the body the notes come from, and each
    asset's name/URL/digest/size. Everything else the API sends (owner, URLs of
    its own, timestamps) is dead weight in a settings file.
    """
    if not isinstance(payload, dict):
        return None
    trimmed = {key: payload[key] for key in _CACHED_RELEASE_KEYS if key in payload}
    assets = []
    for asset in payload.get("assets") or []:
        if isinstance(asset, dict):
            assets.append({key: asset[key] for key in _CACHED_ASSET_KEYS
                           if key in asset})
    if assets:
        trimmed["assets"] = assets
    return trimmed


def release_asset_url(tag: str, name: str) -> str:
    """Where the release's own asset downloads from, derived not stored.

    The feed names each asset by its file name only: the URL is a function of
    the tag and that name, so a published file cannot disagree with itself
    (a stale URL pointing at a renamed asset). The result still goes through
    ``is_safe_download_url`` at the offer, so deriving it here widens nothing.
    """
    return (f"https://github.com/{APP_CONFIG.UPDATE_REPO_SLUG}"
            f"/releases/download/{tag}/{name}")


def parse_release_feed(raw) -> dict:
    """The static update feed, validated, in the releases API's own shape.

    ``update.json`` names the release and lists its files - name, size and
    sha256 - and nothing else: the download URL is derived from the tag
    (``release_asset_url``), so the file cannot point a client anywhere. It is
    normalized here into the payload the API answers with, so no rule
    downstream knows which source it is reading.

    It is validated rather than trusted. A wrong schema, a missing tag, an
    empty file list, or an asset without a usable digest is a fact about the
    published file, never an answer about the app: the caller asks the API
    instead of reading it as "up to date". A leading BOM is tolerated - the
    file is written by a script, and a byte-order mark is a publishing detail
    rather than a contract change.
    """
    text = bytes(raw or b"").decode("utf-8-sig")
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("the feed is not a JSON object")
    schema = payload.get("schema")
    if schema != RELEASE_FEED_SCHEMA:
        raise ValueError(f"unsupported feed schema {schema!r}")
    tag = str(payload.get("tag", "")).strip()
    if not tag:
        raise ValueError("the feed names no release tag")
    assets = payload.get("assets")
    if not isinstance(assets, list):
        raise ValueError("the feed carries no asset list")
    normalized = []
    for asset in assets:
        if not isinstance(asset, dict):
            raise ValueError("an asset entry is not a JSON object")
        name = str(asset.get("name", "")).strip()
        if not name:
            raise ValueError("an asset entry names no file")
        sha256 = digest_hex(f"sha256:{asset.get('sha256', '')}")
        if not is_valid_sha256(sha256):
            raise ValueError(f"asset {name} carries no usable sha256 digest")
        size = asset.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError(f"asset {name} carries no usable size")
        normalized.append({
            "name": name,
            "browser_download_url": release_asset_url(tag, name),
            "digest": f"sha256:{sha256}",
            "size": size,
        })
    if not normalized:
        # Every release this project publishes carries files, so an empty list
        # is a truncated write rather than a release with nothing in it.
        raise ValueError("the feed names no files")
    return {
        "tag_name": tag,
        "body": str(payload.get("notes") or ""),
        "assets": normalized,
    }


class UpdateCache:
    """The update facts that outlive a restart.

    Two of them are GitHub's own bookkeeping, and both were in-memory only:

    * the pause GitHub asked for, which the next boot then ignored - asking
      again inside a pause is exactly the shape that escalates one into a ban;
    * the ETag of the release answer, with that answer beside it. A conditional
      request that answers 304 is not charged against the hourly allowance,
      which is what makes the pair worth keeping - but a 304 has no body, so an
      ETag alone could not re-emit anything.

    Every operation is best-effort. A settings store that cannot be written
    must not break a check, and a malformed entry reads as absent.
    """

    def __init__(self, settings):
        self._settings = settings

    # --- GitHub's pause ---------------------------------------------------

    def pause_until(self) -> Optional["datetime.datetime"]:
        """The stored reset, or None when there is none (or it is unreadable)."""
        raw = self._settings.value(APP_CONFIG.UPDATE_RATE_LIMIT_SETTING_KEY, "")
        if not raw:
            return None
        try:
            return datetime.datetime.fromisoformat(str(raw))
        except (TypeError, ValueError):
            logger.warning("Ignoring an unreadable stored rate-limit reset: %r", raw)
            return None

    def save_pause(self, until: "datetime.datetime") -> None:
        self._write(APP_CONFIG.UPDATE_RATE_LIMIT_SETTING_KEY,
                    until.isoformat(timespec="seconds"))

    def clear_pause(self) -> None:
        if not self._settings.value(APP_CONFIG.UPDATE_RATE_LIMIT_SETTING_KEY, ""):
            return
        self._write(APP_CONFIG.UPDATE_RATE_LIMIT_SETTING_KEY, "")

    # --- the release answer, and the ETag that names it -------------------

    def etag(self) -> str:
        return str(self._settings.value(
            APP_CONFIG.UPDATE_RELEASE_ETAG_SETTING_KEY, "") or "")

    def answer_source(self) -> str:
        """Which host issued the stored ETag (``RELEASE_SOURCE_*``).

        An absent key is the API: it is the only source a build predating the
        feed ever stored an answer from, so a migrating install keeps working
        instead of losing its 304 shortcut.
        """
        raw = str(self._settings.value(
            APP_CONFIG.UPDATE_RELEASE_SOURCE_SETTING_KEY, "") or "")
        return raw if raw in (RELEASE_SOURCE_FEED, RELEASE_SOURCE_API) \
            else RELEASE_SOURCE_API

    def answer(self) -> Optional[dict]:
        """The release answer the stored ETag names (None when unusable)."""
        raw = self._settings.value(APP_CONFIG.UPDATE_RELEASE_ANSWER_SETTING_KEY, "")
        if not raw:
            return None
        try:
            payload = json.loads(str(raw))
        except (TypeError, ValueError):
            logger.warning("Ignoring an unreadable stored release answer.")
            return None
        return payload if isinstance(payload, dict) else None

    def save_answer(self, etag: str, payload,
                    source: str = RELEASE_SOURCE_API) -> None:
        """Store one answer with its ETag and the source that issued them.

        An answer the source sent no ETag for cannot be re-validated, so it is
        not worth keeping: the stored pair would only ever be replaced.
        """
        trimmed = _trim_release_payload(payload) if etag else None
        if not trimmed:
            self.clear_answer()
            return
        # Invalidate the stored validator BEFORE replacing its body: each
        # write is a separate flush, and an interrupted one must leave either
        # a matching pair or no usable ETag - never a new ETag over the old
        # answer, which a 304 could keep re-serving until upstream changed it.
        self._write(APP_CONFIG.UPDATE_RELEASE_ETAG_SETTING_KEY, "")
        self._write(APP_CONFIG.UPDATE_RELEASE_ANSWER_SETTING_KEY,
                    json.dumps(trimmed, ensure_ascii=False))
        self._write(APP_CONFIG.UPDATE_RELEASE_SOURCE_SETTING_KEY, str(source))
        self._write(APP_CONFIG.UPDATE_RELEASE_ETAG_SETTING_KEY, str(etag))

    def clear_answer(self) -> None:
        # Any of the three keys means there is something to forget: an answer
        # whose ETag is gone can never be re-validated, and leaving it behind
        # would let a later ask send a validator nobody holds a body for.
        keys = (APP_CONFIG.UPDATE_RELEASE_ETAG_SETTING_KEY,
                APP_CONFIG.UPDATE_RELEASE_ANSWER_SETTING_KEY,
                APP_CONFIG.UPDATE_RELEASE_SOURCE_SETTING_KEY)
        if not any(self._settings.value(key, "") for key in keys):
            return
        for key in keys:
            self._write(key, "")

    def _write(self, key: str, value: str) -> None:
        try:
            self._settings.setValue(key, value)
        except Exception as e:
            # The cache is an optimisation and a courtesy, never a requirement:
            # a read-only store must not take a check down with it.
            logger.warning("Could not store %s: %s", key, e)


class UpdateChecker(QObject):
    app_update_available = Signal(str, str, str, str, int)  # version, asset_url, sha256_hex, notes, size_bytes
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

    def __init__(self, current_data_version: int = 0, parent=None, cache=None):
        super().__init__(parent)
        self._current_data_version = current_data_version
        self._manager = QNetworkAccessManager(self)
        self._pending = 0
        self._round_kind = "full"  # "full" = app + holidays, "holidays" = quiet refresh
        self._app_found: Optional[Tuple[str, str, str, str, int]] = None
        self._app_failed = False
        self._app_unavailable = False
        self._app_limited = False
        self._app_failure_reason = ""
        # GitHub's own bookkeeping survives a restart (see UpdateCache): the
        # pause it asked for, and the release answer with the ETag naming it.
        self._cache = cache
        # When GitHub said it would accept again (None = not limited). It no
        # longer refuses a round - the static feed lies outside the allowance -
        # and is honoured at the API fallback instead, where asking sooner than
        # the reset is exactly what escalates a pause into a ban.
        self._app_limited_until = self._restored_pause()
        # Conditional requests: the source's own ETag and the payload it names,
        # so a repeat press re-reads the same answer with a 304 (which GitHub
        # does not charge against the limit) instead of spending another request
        # of the hour's allowance. The source keyed beside them matters: the
        # ETag is only meaningful to the host that issued it.
        self._app_etag = self._cache.etag() if self._cache is not None else ""
        self._app_payload_cache = (self._cache.answer()
                                   if self._cache is not None else None)
        self._app_answer_source = (self._cache.answer_source()
                                   if self._cache is not None
                                   else RELEASE_SOURCE_API)
        self._holidays_applied = False
        self._holidays_failed = False
        self._download_reply: Optional[QNetworkReply] = None
        # The segment replies of a parallel download (empty for the single
        # stream). ``_download_reply`` stays the single-stream handle and the
        # probe's, so cancel and "is a download running" cover both without
        # either side having to know which shape is live.
        self._download_replies: list = []

    def _restored_pause(self) -> Optional["datetime.datetime"]:
        """The pause a previous session stored, dropped once it has expired."""
        if self._cache is None:
            return None
        until = self._cache.pause_until()
        if until is None or until <= _now():
            # An expired pause is no state at all; forget it so the file stops
            # claiming a wait that is already over.
            if until is not None:
                self._cache.clear_pause()
                logger.info("Stored GitHub pause expired at %s; asking again.",
                            until.isoformat(timespec="seconds"))
            return None
        logger.info("Honouring the stored GitHub pause until %s.",
                    until.isoformat(timespec="seconds"))
        return until

    # --- checks ---

    def is_rate_limited(self) -> bool:
        """True while GitHub has refused this client and named a later time."""
        until = self._app_limited_until
        return until is not None and _now() < until

    def limit_wait_seconds(self) -> int:
        """How long until the server accepts again (0 when it already does)."""
        until = self._app_limited_until
        if until is None:
            return 0
        return max(0, int(round((until - _now()).total_seconds())))

    def app_failure_reason(self) -> str:
        """Why the last round produced no app answer (see FAILURE_*)."""
        if self._app_limited:
            return "limited"
        return self._app_failure_reason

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

        The app half asks the static feed and the releases API only when the
        feed cannot answer (``_on_feed_reply``). A pause GitHub asked for
        therefore no longer refuses the round: the pause governs the API, and
        the feed is a plain file download that it does not touch, so a stored
        pause is honoured at the fallback itself. The holiday fetch rides along
        - raw.githubusercontent is independent of both.
        """
        if self._pending:
            return False
        self._round_kind = "full"
        self._app_found = None
        self._app_failed = False
        self._app_unavailable = False
        self._app_limited = False
        self._app_failure_reason = ""
        self._holidays_applied = False
        self._holidays_failed = False
        self._get(APP_CONFIG.APP_UPDATE_FEED_URL, self._on_feed_reply,
                  self._conditional_headers(RELEASE_SOURCE_FEED))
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
        """Abort whatever is in flight - the probe, the single stream, or every
        segment of a parallel transfer - and forget the handles."""
        replies = list(self._download_replies)
        self._download_replies = []
        if self._download_reply is not None:
            replies.append(self._download_reply)
            self._download_reply = None
        seen = set()
        for reply in replies:
            if id(reply) in seen:
                continue
            seen.add(id(reply))
            reply.abort()

    def is_downloading(self) -> bool:
        """True while an update download is in flight.

        Lets the controller refuse a second download request BEFORE building its
        progress dialog, so a repeated «دانلود» can never spawn an orphaned,
        frozen dialog next to the live one.
        """
        return self._download_reply is not None or bool(self._download_replies)

    def _get(self, url: str, handler, extra_headers: Optional[dict] = None):
        """Start one GET. ``extra_headers`` carries the conditional request's
        ``If-None-Match`` (the only request that sends any today)."""
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(NETWORK_TIMEOUT_MS)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        request.setRawHeader(b"User-Agent", f"{APP_CONFIG.APP_NAME}/{APP_CONFIG.APP_VERSION}".encode())
        for name, value in (extra_headers or {}).items():
            request.setRawHeader(name, value)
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
                     else APP_STATE_LIMITED if self._app_limited
                     else APP_STATE_FAILED if self._app_failed
                     else APP_STATE_UNAVAILABLE if self._app_unavailable
                     else APP_STATE_CURRENT)
        if self._app_found:
            self.app_update_available.emit(*self._app_found)
        if self._holidays_applied:
            self.holidays_updated.emit()
        if self._app_found is None:
            if self._app_failed:
                self.check_failed.emit(self._app_failure_reason or "network")
            elif self._app_limited:
                # A refusal is reported through round_finished's own state; the
                # failure channel stays for rounds that produced no answer.
                pass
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
        # instead of waiting out the 24h gate. A LIMITED round counts too, but
        # the controller schedules it at the server's own reset instead of the
        # ordinary retry delay.
        self.check_concluded.emit(
            self._app_failed or self._app_unavailable or self._app_limited)

    def _conditional_headers(self,
                             source: str = RELEASE_SOURCE_API) -> Optional[dict]:
        """``If-None-Match`` for the cached release answer, when there is one.

        GitHub charges a conditional request that answers 304 NOTHING against
        the hourly allowance, which is what makes a session's repeat presses
        cheap instead of each one burning a slot. The header is only sent to the
        source that issued the ETag: an answer the feed named says nothing about
        the API's copy of the same release, and a host handed someone else's
        validator either ignores it or fails the request.
        """
        if not self._app_etag or self._app_payload_cache is None:
            return None
        if self._app_answer_source != source:
            return None
        return {b"If-None-Match": self._app_etag.encode("ascii", "ignore")}

    @staticmethod
    def _response_headers(reply: QNetworkReply) -> dict:
        """The response's headers as a plain ``str -> str`` map.

        ``rawHeader`` is asked with a ``str`` in PySide6 (it rejects a bytes
        argument outright), while ``rawHeaderList`` hands back byte arrays."""
        headers = {}
        for name in reply.rawHeaderList():
            text = bytes(name).decode("latin-1")
            headers[text] = bytes(reply.rawHeader(text)).decode("latin-1")
        return headers

    def _record_app_failure(self, reason: str, detail: str = "") -> None:
        self._app_failed = True
        self._app_failure_reason = reason
        logger.warning("App update check failed (%s)%s", reason,
                       f": {detail}" if detail else "")

    def _classify_app_refusal(self, reply: QNetworkReply, status: int) -> bool:
        """Record why the app request produced no payload.

        Returns True when the reply was a rate-limit refusal (recorded as such
        with the wait the server named), False for any other failure - each
        landing in its own vocabulary so the notice can say what really
        happened instead of blaming the user's connection.
        """
        body = ""
        if reply.isOpen():
            try:
                body = bytes(reply.readAll()).decode("utf-8", "replace")
            except Exception:
                body = ""
        headers = self._response_headers(reply)
        limit = rate_limit_wait(status, headers, body, _now())
        if limit is not None:
            self._app_limited = True
            self._app_limited_until = limit.until
            if self._cache is not None:
                # GitHub's pause outlives this process: a restart that forgot
                # it would ask inside the pause, which is what escalates one
                # into a ban.
                self._cache.save_pause(limit.until)
            logger.warning(
                "GitHub refused the update check as rate limited (HTTP %s); "
                "waiting %ss (remaining=%s).", status, limit.wait_s,
                _header(headers, "x-ratelimit-remaining") or "?")
            return True
        error = reply.error()
        reason = classify_network_failure(error.name)
        self._record_app_failure(
            reason,
            f"HTTP {status or '?'} {self._error_text(reply)}")
        return False

    def _on_feed_reply(self, reply: QNetworkReply):
        """Read the static update feed, falling back to the releases API.

        The feed is a plain file download, so it spends none of the API's
        hourly allowance - which is why it is the primary source. Anything that
        keeps it from answering (an unreachable host, a missing or half-written
        file, a schema this build does not know) is a reason to ask the API,
        never an answer about the app: a release published without a feed still
        has to be found.
        """
        try:
            status = reply.attribute(
                QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            status = int(status) if status is not None else 0
            # 304 is the success shape of a repeat check: this build already
            # holds the answer the feed's ETag names, body and all. The source
            # test keeps it honest - only the feed's own validator was sent.
            if (status == 304 and self._app_payload_cache is not None
                    and self._app_answer_source == RELEASE_SOURCE_FEED):
                logger.info("Update feed unchanged since the last check (HTTP 304).")
                self._drop_spent_pause()
                self._apply_release_payload(self._app_payload_cache)
                return
            reason = ""
            payload = None
            try:
                if (reply.error() != QNetworkReply.NetworkError.NoError
                        or status not in (0, 200)):
                    reason = f"HTTP {status or '?'}: {self._error_text(reply)}"
                else:
                    # An aborted reply must never be read: reading a closed TLS
                    # transport is what makes Qt print "device not open".
                    payload = parse_release_feed(
                        bytes(reply.readAll()) if reply.isOpen() else b"")
            except Exception as e:
                reason = str(e) or type(e).__name__
            if payload is None:
                # Started from here, before this request finishes: the round
                # must never conclude between the two asks.
                self._fall_back_to_the_api(reason)
                return
            self._remember_feed_answer(reply, payload)
            logger.info("The update feed answered the check (%s); the releases "
                        "API was not asked.",
                        APP_CONFIG.APP_UPDATE_FEED_URL)
            self._drop_spent_pause()
            self._apply_release_payload(payload)
        except Exception as e:
            # An unreadable feed is GitHub answering with something unusable -
            # never the user's connection.
            self._record_app_failure(FAILURE_SERVER, str(e))
        finally:
            self._finish_request()

    def _remember_feed_answer(self, reply: QNetworkReply, payload: dict) -> None:
        """Store the feed's answer with its ETag, for a later conditional ask."""
        etag = bytes(reply.rawHeader("ETag")).decode("latin-1").strip()
        self._app_payload_cache = payload
        self._app_answer_source = RELEASE_SOURCE_FEED
        # Assigned even when empty: an ETag from the OTHER source names a
        # different body and must never be re-sent beside this one.
        self._app_etag = etag
        if self._cache is not None:
            self._cache.save_answer(etag, payload, RELEASE_SOURCE_FEED)

    def _drop_spent_pause(self) -> None:
        """Forget a stored pause whose reset has already passed."""
        until = self._app_limited_until
        if until is None or _now() < until:
            return
        self._app_limited_until = None
        if self._cache is not None:
            self._cache.clear_pause()

    def _fall_back_to_the_api(self, reason: str) -> None:
        """Ask the releases API when the static feed could not answer.

        GitHub's pause governs its API, not the feed, so it is honoured HERE:
        the round still reports the wait the server named, but only after the
        feed has had its say. A pause that is still running costs no request
        and never turns a working feed into a refusal.
        """
        if self.is_rate_limited():
            self._app_limited = True
            logger.warning(
                "Update feed unusable (%s); GitHub's API asked for a %ss pause, "
                "so it is not asked.", reason, self.limit_wait_seconds())
            return
        if self._cache is not None:
            # The gate is open, so a stored pause has been spent: dropping it
            # keeps the settings file honest about there being no wait.
            self._cache.clear_pause()
        logger.info("Update feed unusable (%s); asking the releases API instead.",
                    reason)
        self._get(APP_CONFIG.APP_RELEASES_API_URL, self._on_app_reply,
                  self._conditional_headers(RELEASE_SOURCE_API))

    def _on_app_reply(self, reply: QNetworkReply):
        try:
            status = reply.attribute(
                QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            status = int(status) if status is not None else 0
            # 304 is answered BEFORE the error test: a conditional request that
            # says "nothing changed" is the success shape of a repeat press.
            if (status == 304 and self._app_payload_cache is not None
                    and self._app_answer_source == RELEASE_SOURCE_API):
                logger.info("Release answer unchanged since the last check (HTTP 304).")
                payload = self._app_payload_cache
            else:
                if reply.error() != QNetworkReply.NetworkError.NoError:
                    self._classify_app_refusal(reply, status)
                    return
                # Aborted replies (timeout / remote close) must never be read:
                # reading a closed TLS transport is exactly what makes Qt print
                # "QIODevice::read (QSslSocket): device not open".
                payload_text = bytes(reply.readAll()).decode('utf-8') if reply.isOpen() else ''
                payload = json.loads(payload_text)
                self._app_payload_cache = payload
                self._app_answer_source = RELEASE_SOURCE_API
                etag = bytes(reply.rawHeader("ETag")).decode("latin-1").strip()
                # Assigned even when empty, and the source follows it: an ETag
                # from the other source names a different body and must never be
                # re-sent beside this one.
                self._app_etag = etag
                if self._cache is not None:
                    # The ETag and the answer it names are one fact: a 304 has
                    # no body, so the stored pair is what lets the next session
                    # re-emit this offer without spending a request.
                    self._cache.save_answer(etag, payload, RELEASE_SOURCE_API)
                logger.info("The releases API answered the check (%s).",
                            APP_CONFIG.APP_RELEASES_API_URL)
            if self._cache is not None:
                # Any answer - 304 included - means GitHub is accepting again.
                self._cache.clear_pause()
            self._apply_release_payload(payload)
        except Exception as e:
            # An unreadable body is GitHub answering with something unusable -
            # never the user's connection.
            self._record_app_failure(FAILURE_SERVER, str(e))
        finally:
            self._finish_request()

    def _apply_release_payload(self, payload: dict) -> None:
        """Turn a release answer into this round's app verdict.

        ONE tail for both transports: the static feed normalizes itself into the
        releases API's own shape, so the offer rules below can never disagree
        about which asset may be offered, which digest must be present and what
        the notes say.
        """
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
        self._app_found = (version, download_url, sha256, notes,
                           asset_size_bytes(asset))
        logger.info(f"App update available: {version}")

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
                        version: str = '', *, _restart_depth: int = 0) -> bool:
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
        connection right at the end of the transfer.

        Resuming: a `.part` left by an earlier attempt is a prefix of THIS
        asset (the name is the release's own, so two versions cannot collide),
        and the retry continues it with ``Range: bytes=<size>-`` instead of
        fetching the hundred megabytes again. The response decides before the
        first body byte lands: a 206 continues the prefix, while a 200 (a
        server that ignored the range), a range starting anywhere else and a
        416 all mean the bytes on disk are not this body's prefix - the file
        is dropped and the body taken whole. A digest mismatch on a resumed
        transfer takes the same second chance from zero, once (``_restart_depth``
        is that guard, and it is the only keyword a caller never passes): a
        part that cannot be trusted must not fail a retry that would have
        worked. The part SURVIVES a transport failure and an explicit stop -
        the bytes on disk are exactly what the next attempt wants, and a
        stopped transfer resumes from them automatically with no extra status
        line - while a wrong digest on a fresh transfer (the asset's own
        problem) removes it. A stop with no bytes yet (including one during
        the size probe) leaves no empty part behind.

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

        A FRESH transfer (no part on disk) asks the asset for its size and
        range support in one HEAD first, because that is the only way to know
        whether splitting it is possible at all. A small asset, a server that
        offers no ranges and a probe that cannot answer all take the single
        stream, so the split is an accelerator rather than a new failure mode
        (``_download_segments`` says what it does and what it costs).
        """
        if self._download_reply is not None or self._download_replies:
            logger.warning("Update download ignored: another download is already in progress.")
            return False
        destination_path = os.fspath(destination)
        part_path = destination_path + ".part"
        # Fail before touching the network: an unwritable destination is the
        # user's own disk, and a probe round trip would only delay the report.
        # The file this creates is empty, so it is no prefix and changes nothing
        # for either path below.
        try:
            with open(part_path, "ab"):
                pass
        except OSError as e:
            logger.error(f"Update download failed: cannot write {part_path}: {e}")
            self.download_failed.emit(str(e))
            return False
        if _restart_depth == 0 and not _has_part_prefix(part_path):
            if self._begin_probe(url, destination_path, part_path,
                                 expected_sha256, version):
                return True
        return self._download_single(url, destination_path, expected_sha256,
                                     version, _restart_depth=_restart_depth)

    def _download_single(self, url: str, destination, expected_sha256: str = '',
                         version: str = '', *, _restart_depth: int = 0) -> bool:
        """The one-stream transfer: resume, streaming and watchdog, described
        in ``download_update``'s contract that both paths share."""
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(0)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        request.setRawHeader(b"User-Agent", f"{APP_CONFIG.APP_NAME}/{APP_CONFIG.APP_VERSION}".encode())
        destination_path = os.fspath(destination)
        part_path = destination_path + ".part"
        try:
            prefix = os.path.getsize(part_path)
        except OSError:
            prefix = 0
        hasher = hashlib.sha256()
        try:
            if prefix:
                try:
                    with open(part_path, "rb") as seeded:
                        for chunk in iter(lambda: seeded.read(1024 * 1024), b""):
                            hasher.update(chunk)
                except OSError:
                    # The leftover went away (or cannot be read) between the
                    # size check and the seed: start over rather than fail a
                    # download over a stale file.
                    prefix = 0
                    hasher = hashlib.sha256()
            if prefix:
                request.setRawHeader(b"Range", f"bytes={prefix}-".encode())
                file_handle = open(part_path, "ab")
                logger.info(f"Resuming the update download at {prefix} bytes.")
            else:
                file_handle = open(part_path, "wb")
        except OSError as e:
            logger.error(f"Update download failed: cannot write {part_path}: {e}")
            self.download_failed.emit(str(e))
            return False

        self._download_reply = self._manager.get(request)
        reply = self._download_reply
        # What the file already holds. A body that does not continue it resets
        # both, which is what keeps the progress the dialog shows honest.
        offset = prefix
        # Recorded once: the arbitration below may move `offset` to zero, but
        # "we asked to resume" is the fact that earns the second chance.
        attempted_resume = prefix > 0
        # One decision per download, ever: the watchdog, an I/O error and the
        # natural finished all race for the same cleanup/report path.
        settled = [False]
        # The response is judged against the prefix on disk exactly once, when
        # its headers and its first body byte are both known.
        arbitrated = [False]
        # Watches for a stalled transfer: transfer timeouts are disabled for
        # downloads (large file over slow links), so nothing else catches a
        # connection that simply stops delivering bytes.
        watchdog = QTimer(reply)
        watchdog.setSingleShot(True)
        watchdog.setInterval(DOWNLOAD_INACTIVITY_TIMEOUT_MS)

        def _close_part():
            nonlocal file_handle
            if file_handle is not None:
                try:
                    file_handle.close()
                except OSError:
                    pass
                file_handle = None

        def _discard_part():
            _close_part()
            try:
                os.remove(part_path)
            except OSError:
                pass

        def _fail(message: str, keep_part: bool = False):
            """Report a failed download; the part outlives a dropped link or a stop."""
            if keep_part:
                _close_part()
            else:
                _discard_part()
            logger.error(f"Update download failed: {message}")
            self.download_failed.emit(message)

        def _keep_part_on_stop():
            """Close the part and keep what arrived for the next attempt's resume.

            A stop with nothing received yet (a fresh start or the size probe)
            removes the empty file rather than leaving a zero-byte prefix.
            """
            _close_part()
            try:
                kept = os.path.getsize(part_path)
            except OSError:
                kept = 0
            if kept:
                logger.info(f"Update download stopped; kept {kept} bytes "
                            "for the next attempt.")
                return
            try:
                os.remove(part_path)
            except OSError:
                pass
            logger.info("Update download canceled.")

        def _take_body_whole():
            """Reopen the part from zero: what is on disk is not this body's prefix."""
            nonlocal file_handle, hasher, offset
            _close_part()
            try:
                file_handle = open(part_path, "wb")
            except OSError as e:
                _fail(str(e))
                return False
            hasher = hashlib.sha256()
            offset = 0
            return True

        def _response_invalidates_resume() -> bool:
            """Whether the reply's answer shows it did not continue the part.

            A transport failure with no HTTP response at all has proven
            nothing about the prefix, so it keeps the bytes already collected;
            a status that is not the requested 206 continuation does.
            """
            if not attempted_resume:
                return False
            status = reply.attribute(
                QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if status is None:
                return False
            if status == 206:
                start = _content_range_start(
                    bytes(reply.rawHeader("Content-Range")))
                return start != offset
            return True

        def _arbitrate_response():
            """Does this response continue the part, or was the range ignored?

            The digest cannot answer this alone: a server that answered 200 to a
            Range request sends the whole asset, and appending it to the prefix
            would produce a file that is longer than the release. The status and
            Content-Range say which it is before a single byte lands.
            """
            arbitrated[0] = True
            if not attempted_resume:
                return True
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            start = _content_range_start(bytes(reply.rawHeader("Content-Range")))
            if status == 206 and start == offset:
                return True
            if status == 206:
                logger.warning(
                    f"Update resume refused: the server sent bytes from {start}, "
                    f"not {offset}; downloading the whole file instead.")
            elif status == 200:
                logger.info("The server ignored the resume range; downloading the whole file.")
            else:
                logger.warning(f"Update resume refused (status {status}); "
                               f"downloading the whole file instead.")
            return _take_body_whole()

        def _restart_from_zero(reason: str) -> bool:
            """Fetch the whole asset after a resume proved unusable, once.

            A refused range and a prefix that fails the digest are both this
            case: the bytes on disk were not the release's own, so retrying them
            can never succeed. One restart keeps that from costing the user a
            manual retry; ``_restart_depth`` keeps it from becoming a loop.
            """
            if not attempted_resume or _restart_depth:
                return False
            logger.warning(f"Update download restarted from zero: {reason}")
            _discard_part()
            self.download_update(url, destination, expected_sha256, version,
                                 _restart_depth=_restart_depth + 1)
            return True

        def on_progress(received: int, total: int):
            # The dialog's counter names the whole asset, not what this
            # connection transferred: a resumed transfer starts partway in.
            self.download_progress.emit(offset + received,
                                        offset + total if total > 0 else -1)

        def on_ready_read():
            try:
                watchdog.start()  # data flowed: restart the inactivity window
                try:
                    if not arbitrated[0] and not _arbitrate_response():
                        settled[0] = True
                        watchdog.stop()
                        reply.abort()
                        release_reply()
                        return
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
            try:
                reply.downloadProgress.disconnect(on_progress)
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
                # A stalled connection's bytes are a prefix the retry wants.
                _fail(f"no data for {DOWNLOAD_INACTIVITY_TIMEOUT_MS // 1000}s; connection stalled",
                      keep_part=True)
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
                        if error == QNetworkReply.NetworkError.OperationCanceledError:
                            _keep_part_on_stop()
                            self.download_failed.emit("canceled")
                            return
                        message = self._error_text(reply)
                        # Only a reply that invalidated the resume earns the
                        # from-zero restart: a transport failure after a valid
                        # 206 continuation keeps the prefix it already built.
                        if _response_invalidates_resume() \
                                and _restart_from_zero(
                                    f"the server refused the resume ({message})"):
                            return
                        # A dropped link leaves the bytes it delivered: that is
                        # the prefix the user's next retry continues from.
                        _fail(message, keep_part=True)
                        return
                    if reply.bytesAvailable():
                        tail = bytes(reply.readAll())
                        hasher.update(tail)
                        file_handle.write(tail)
                    file_handle.close()
                    file_handle = None
                    if expected_sha256 and hasher.hexdigest() != expected_sha256.lower():
                        if _restart_from_zero("the bytes downloaded did not match the digest"):
                            return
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
        reply.downloadProgress.connect(on_progress)
        reply.finished.connect(on_finished)
        return True

    def _begin_probe(self, url: str, destination_path: str, part_path: str,
                     expected_sha256: str, version: str) -> bool:
        """Ask the asset for its size and range support, then split it or not.

        Returns True when the question is in flight: the probe either starts
        the parallel transfer or hands the whole job to the single stream.
        False means the request could not even be made, so the caller fetches
        the asset whole, exactly as it always did.
        """
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(NETWORK_TIMEOUT_MS)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        request.setRawHeader(
            b"User-Agent",
            f"{APP_CONFIG.APP_NAME}/{APP_CONFIG.APP_VERSION}".encode())
        try:
            reply = self._manager.head(request)
        except Exception as e:
            logger.info(f"Update download: the size probe could not start ({e}).")
            return False
        self._download_reply = reply
        settled = [False]

        def release():
            if self._download_reply is reply:
                self._download_reply = None
            try:
                reply.finished.disconnect(on_finished)
            except TypeError:
                pass
            reply.deleteLater()

        def on_finished():
            # One shot: the probe answers once, and a cancel abandons it.
            if settled[0]:
                return
            settled[0] = True
            try:
                error = reply.error()
                status = reply.attribute(
                    QNetworkRequest.Attribute.HttpStatusCodeAttribute)
                size = _content_length(reply)
                ranges = (bytes(reply.rawHeader("Accept-Ranges") or b"")
                          .strip().lower() == b"bytes")
                message = (self._error_text(reply)
                           if error != QNetworkReply.NetworkError.NoError else "")
            except Exception:
                logger.exception("Update download probe handler raised; containing the error.")
                release()
                self._download_single(url, destination_path, expected_sha256, version)
                return
            release()
            try:
                if error == QNetworkReply.NetworkError.OperationCanceledError:
                    logger.info("Update download canceled.")
                    try:
                        os.remove(part_path)  # the empty one this call made
                    except OSError:
                        pass
                    self.download_failed.emit("canceled")
                    return
                if (error != QNetworkReply.NetworkError.NoError
                        or status is None or not 200 <= status < 300):
                    logger.info(f"Update download: the size probe failed "
                                f"({message}); fetching it as one stream.")
                elif not ranges:
                    logger.info("Update download: the server offers no ranges; "
                                "fetching it as one stream.")
                elif size < DOWNLOAD_SEGMENT_MIN_BYTES:
                    logger.info(f"Update download: {size} bytes is under the "
                                f"{DOWNLOAD_SEGMENT_MIN_BYTES}-byte segment floor; "
                                "fetching it as one stream.")
                else:
                    self._download_segments(url, destination_path, part_path, size,
                                            expected_sha256, version)
                    return
                self._download_single(url, destination_path, expected_sha256, version)
            except Exception:
                logger.exception("Update download probe fallback raised; containing the error.")

        reply.finished.connect(on_finished)
        return True

    def _download_segments(self, url: str, destination_path: str, part_path: str,
                           size: int, expected_sha256: str, version: str) -> bool:
        """Fetch ``size`` bytes as DOWNLOAD_SEGMENTS parallel byte ranges.

        Measured rather than assumed: six streams ran 1.35-1.7x the
        single-stream median on the link this was sized on, with no six-stream
        run slower than the single stream's best, so the split is the
        difference between a 52 MB bundle arriving in ten seconds and in seven.

        A server can advertise ``Accept-Ranges: bytes`` on the HEAD probe and
        still answer range GETs with 200 and the whole body. That is detected
        before any byte is trusted, and the transfer falls back once to the
        ordinary single stream rather than corrupting the assembled file.

        The part file is preallocated to the whole size and every segment seeks
        to its own offset, so each byte has exactly one owner and the segments
        cannot interleave. Progress sums them, which keeps the dialog's counter
        naming the whole asset.

        The promise the split cannot keep is cross-run resume, because a
        half-filled preallocated file is a prefix of nothing. A dropped link
        or an explicit stop therefore keeps only the CONTIGUOUS prefix its
        segments managed to fill - the run of complete ranges from zero - and
        truncates the rest away, which is exactly the prefix the ordinary
        single-stream resume continues from on the next attempt (an empty
        prefix removes the file). A bad digest drops the file, the same as it
        always did.
        """
        try:
            file_handle = open(part_path, "w+b")
            file_handle.truncate(size)
        except OSError as e:
            logger.error(f"Update download failed: cannot write {part_path}: {e}")
            self.download_failed.emit(str(e))
            return False

        step = size // DOWNLOAD_SEGMENTS
        segments = []
        for index in range(DOWNLOAD_SEGMENTS):
            start = index * step
            end = size - 1 if index == DOWNLOAD_SEGMENTS - 1 else start + step - 1
            segments.append({"start": start, "end": end,
                             "length": end - start + 1,
                             "received": 0, "done": False, "reply": None})

        received_total = [0]
        settled = [False]
        last_report = [0.0]
        # One watchdog for the lot: a stalled segment and a stalled transfer
        # are the same condition, and six replies would only say it six times.
        watchdog = QTimer(self)
        watchdog.setSingleShot(True)
        watchdog.setInterval(DOWNLOAD_INACTIVITY_TIMEOUT_MS)

        def _close():
            nonlocal file_handle
            if file_handle is not None:
                try:
                    file_handle.close()
                except OSError:
                    pass
                file_handle = None

        def _stop_watchdog():
            try:
                watchdog.timeout.disconnect(on_timeout)
            except (TypeError, RuntimeError):
                pass
            watchdog.stop()
            watchdog.deleteLater()

        # A wasted bandwidth guard for the 200-on-range fallback below: once
        # the server has answered one range request ignoring Range, all six
        # would otherwise stream the whole asset to the wrong offsets.
        fallback_started = [False]

        def _release(seg):
            reply = seg["reply"]
            if reply is None:
                return
            seg["reply"] = None
            for signal in (reply.finished, reply.readyRead):
                try:
                    signal.disconnect()
                except (TypeError, RuntimeError):
                    pass
            self._download_replies = [item for item in self._download_replies
                                      if item is not reply]
            reply.deleteLater()

        def _abort_all():
            for seg in segments:
                if seg["reply"] is not None:
                    try:
                        seg["reply"].abort()
                    except RuntimeError:
                        pass

        def _store(seg, data: bytes):
            """Write a segment's next bytes at its own offset, then report.

            The write happens per chunk, but the report is rate-limited: six
            streams would otherwise re-lay the dialog's counters hundreds of
            times a second for numbers no eye can read. The completion path
            emits the final (size, size) regardless."""
            file_handle.seek(seg["start"] + seg["received"])
            file_handle.write(data)
            seg["received"] += len(data)
            received_total[0] += len(data)
            now = time.monotonic()
            if (now - last_report[0]) * 1000 >= DOWNLOAD_PROGRESS_INTERVAL_MS:
                last_report[0] = now
                self.download_progress.emit(received_total[0], size)

        def _contiguous_prefix() -> int:
            """How much of the file, from byte zero, is really there."""
            filled = 0
            for seg in segments:
                if seg["done"]:
                    filled += seg["length"]
                    continue
                filled += seg["received"]
                break
            return filled

        def _fail(message: str, keep_prefix: bool = False):
            if settled[0]:
                return
            settled[0] = True
            _stop_watchdog()
            _abort_all()
            prefix = _contiguous_prefix() if keep_prefix else 0
            _close()
            for seg in segments:
                _release(seg)
            if prefix:
                try:
                    with open(part_path, "r+b") as trimmed:
                        trimmed.truncate(prefix)
                    logger.info(f"Update download kept {prefix} bytes for the retry.")
                except OSError:
                    prefix = 0
            if not prefix:
                try:
                    os.remove(part_path)
                except OSError:
                    pass
            logger.error(f"Update download failed: {message}")
            self.download_failed.emit(message)

        def _finish():
            if settled[0]:
                return
            settled[0] = True
            _stop_watchdog()
            _close()
            for seg in segments:
                _release(seg)
            self.download_progress.emit(size, size)
            try:
                digest = hashlib.sha256()
                with open(part_path, "rb") as assembled:
                    for chunk in iter(lambda: assembled.read(1024 * 1024), b""):
                        digest.update(chunk)
                if expected_sha256 and digest.hexdigest() != expected_sha256.lower():
                    raise RuntimeError(
                        "Downloaded update failed the sha256 check; it was not saved.")
                os.replace(part_path, destination_path)
                logger.info(f"Update file saved to {destination_path} (sha256 verified).")
                self.update_downloaded.emit(destination_path, version,
                                            expected_sha256.lower())
            except Exception as e:
                try:
                    os.remove(part_path)
                except OSError:
                    pass
                logger.error(f"Update download failed: {e}")
                self.download_failed.emit(str(e))

        def on_timeout():
            _fail(f"no data for {DOWNLOAD_INACTIVITY_TIMEOUT_MS // 1000}s; "
                  "connection stalled", keep_prefix=True)

        def _fall_back_to_single(reason: str):
            """A range request answered 200: drop the split and stream whole.

            The HEAD probe advertised ranges, but the GET ignored the Range
            header and sent the whole asset. The bytes already read belong to
            one offset, not their segments', so the file is discarded and the
            ordinary single stream fetches it from zero.
            """
            if settled[0]:
                return
            settled[0] = True
            _stop_watchdog()
            _abort_all()
            _close()
            for seg in segments:
                _release(seg)
            self._download_replies = []
            try:
                os.remove(part_path)
            except OSError:
                pass
            logger.warning(f"Update download: {reason}; fetching it as one stream.")
            self._download_single(url, destination_path, expected_sha256, version)

        def on_ready(seg):
            if settled[0]:
                return
            try:
                watchdog.start()  # data flowed: restart the inactivity window
                reply = seg["reply"]
                if reply is None:
                    return
                status = reply.attribute(
                    QNetworkRequest.Attribute.HttpStatusCodeAttribute)
                if status == 200:
                    fallback_started[0] = True
                    _fall_back_to_single(
                        "a parallel range was answered with 200 instead of 206")
                    return
                data = bytes(reply.readAll())
                if data:
                    _store(seg, data)
            except OSError as e:
                _release(seg)
                _fail(str(e), keep_prefix=True)
            except Exception:
                logger.exception("Update download segment read raised; containing the error.")

        def on_segment_finished(seg):
            reply = seg["reply"]
            if reply is None:
                return
            if settled[0]:
                _release(seg)
                return
            error = QNetworkReply.NetworkError.NoError
            status = None
            message = ""
            try:
                error = reply.error()
                status = reply.attribute(
                    QNetworkRequest.Attribute.HttpStatusCodeAttribute)
                if error != QNetworkReply.NetworkError.NoError:
                    message = self._error_text(reply)
                if (error == QNetworkReply.NetworkError.NoError
                        and status == 200 and not fallback_started[0]):
                    fallback_started[0] = True
                    _release(seg)
                    _fall_back_to_single(
                        "a parallel range was answered with 200 instead of 206")
                    return
                if reply.bytesAvailable():
                    tail = bytes(reply.readAll())
                    if tail:
                        _store(seg, tail)
            except OSError as e:
                _release(seg)
                _fail(str(e), keep_prefix=True)
                return
            except Exception:
                logger.exception("Update download segment handler raised; containing the error.")
                error = QNetworkReply.NetworkError.UnknownNetworkError
            _release(seg)
            if error == QNetworkReply.NetworkError.OperationCanceledError:
                _fail("canceled", keep_prefix=True)
                return
            if error != QNetworkReply.NetworkError.NoError:
                _fail(message, keep_prefix=True)
                return
            if status != 206:
                _fail(f"a parallel range was answered with {status} instead of 206",
                      keep_prefix=True)
                return
            if seg["received"] != seg["length"]:
                _fail(f"a parallel range came up short ({seg['received']} of "
                      f"{seg['length']} bytes)", keep_prefix=True)
                return
            seg["done"] = True
            # A finished segment is a milestone, not a chunk: report it even
            # inside the throttle window, so the counter always shows the last
            # whole range boundary it reached.
            last_report[0] = time.monotonic()
            self.download_progress.emit(received_total[0], size)
            if all(item["done"] for item in segments):
                _finish()

        self._download_replies = []
        for seg in segments:
            request = QNetworkRequest(QUrl(url))
            request.setTransferTimeout(0)
            request.setAttribute(
                QNetworkRequest.Attribute.RedirectPolicyAttribute,
                QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
            # HTTP/2 would multiplex every range onto ONE connection, and six
            # streams sharing one congestion window download slower than one
            # stream (measured: 9.8 s against the single stream's 4.0 s). The
            # split only pays when each range gets its own connection.
            request.setAttribute(
                QNetworkRequest.Attribute.Http2AllowedAttribute, False)
            request.setRawHeader(
                b"User-Agent",
                f"{APP_CONFIG.APP_NAME}/{APP_CONFIG.APP_VERSION}".encode())
            request.setRawHeader(
                b"Range", f"bytes={seg['start']}-{seg['end']}".encode())
            reply = self._manager.get(request)
            seg["reply"] = reply
            self._download_replies.append(reply)
            reply.readyRead.connect(lambda seg=seg: on_ready(seg))
            reply.finished.connect(lambda seg=seg: on_segment_finished(seg))
        watchdog.timeout.connect(on_timeout)
        watchdog.start()
        self.download_progress.emit(0, size)
        return True
