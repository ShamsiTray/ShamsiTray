"""
Portable Shared Primitives (Qt-free by contract)
------------------------------------------------

The one module the whole portable story imports: the single-source updater
exe (plain ctypes, no Qt), the running app (through core/portable_update)
and the packaging script on the developer's machine.

It must never import config, themes or anything Qt: the updater's
self-check (`banned_runtime_modules`) treats those names in ``sys.modules``
as a build failure, so this module stays stdlib-only and the app re-exports
the flavor constants from here instead of the other way around.
"""
from pathlib import Path, PurePosixPath
import ctypes
import hashlib
import json
import logging
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Tuple

_log = logging.getLogger(__name__)

# --- bundle identity ---------------------------------------------------------

# The marker binds a shipped folder to portable flavor (config re-exports
# these; the folder NOT importing config is why the names live here).
PORTABLE_MARKER_FILE = "portable.flag"
PORTABLE_DATA_DIR_NAME = "Data"

# The app executable every bundle must carry (its version resource is the
# postcondition the updater verifies before launching the swapped-in tree).
APP_EXE_NAME = "ShamsiTray.exe"

# The manifest rides every portable bundle: every file the packager shipped,
# one full relative path per line. It is written read-only and is never
# regenerated from the directory afterwards - it is the allowlist the swap
# verifies against, so a missing or unparsable manifest means "unknown" and
# refuses auto-apply. It is a safety net against accidental loss, not a
# security boundary (anyone who can edit it can already replace the exe).
MANIFEST_NAME = "bundle_manifest.txt"

# Schema version of Data/pending_update.json (the staging record the app
# writes before launching the updater and the next boot reads). Bump on any
# record-shape change.
UPDATER_PROTOCOL_VERSION = 1
PENDING_UPDATE_FILE = "pending_update.json"

# The two transient siblings the updater's swap renames through: the staged
# new tree (.new) and the retired previous tree (.old). Spell them once —
# the updater's swap and recovery message and the app's boot self-heal must
# name the same folders.
STAGING_SUFFIX = ".new"
BACKUP_SUFFIX = ".old"

# Sentinel written into the staging sibling the moment the updater creates it.
# A folder already sitting at the derived staging name is only cleared when it
# carries this marker (i.e. a leftover from an earlier interrupted run);
# anything else there is refused and left untouched.
STAGING_MARKER_NAME = ".shamsitray-staging"

# Written into the retired previous tree by the updater only after its
# launched successor confirms readiness. A later boot deletes a `.old` sibling
# only when this proof (or the live updater ownership marker naming the same
# running version) is present, so an unrelated folder that happens to sit at
# the backup name is never removed.
RETIRED_BACKUP_MARKER_NAME = ".shamsitray-retired"
RETIRED_BACKUP_FIELDS = ("protocol", "target_version")


def update_scratch_dirs(app_dir) -> Tuple[Path, Path]:
    """(staging, backup) siblings of `app_dir` the swap renames through."""
    app_dir = Path(app_dir)
    return (app_dir.parent / f"{app_dir.name}{STAGING_SUFFIX}",
            app_dir.parent / f"{app_dir.name}{BACKUP_SUFFIX}")


def staging_dir_is_owned(staging) -> bool:
    """Whether `staging` was created by this updater (carries its sentinel)."""
    return (Path(staging) / STAGING_MARKER_NAME).is_file()


class UpdateTreeError(RuntimeError):
    """The app folder cannot accept a portable update.

    The exception text is the technical fact the log and updater keep; the
    optional ``user_message`` is the Persian sentence the app-side stager can
    show without leaking paths or English diagnostics.
    """

    def __init__(self, message: str, user_message: str = ""):
        super().__init__(message)
        self.user_message = user_message or message


def check_update_tree(app_dir) -> None:
    """Read-only preflight of the folder a portable update would swap.

    Shared by the app-side stager - so a refusal reaches the user while the
    app still runs - and the standalone updater, so the two halves cannot
    disagree. Nothing here writes, renames or deletes.
    """
    app_dir = Path(app_dir)
    if not app_dir.is_dir():
        raise UpdateTreeError(
            f"the app folder was not found: {app_dir}",
            "پوشه برنامه پیدا نشد؛ بروزرسانی ممکن نیست.")
    if not (app_dir / PORTABLE_MARKER_FILE).is_file():
        raise UpdateTreeError(
            f"{PORTABLE_MARKER_FILE} is missing next to the exe - this copy "
            "is not marked as portable, so the update refuses to touch it",
            "نشانه نسخه پرتابل کنار برنامه پیدا نشد؛ این نسخه قابلیت بروزرسانی ندارد.")
    if not (app_dir / APP_EXE_NAME).is_file():
        raise UpdateTreeError(
            f"the app executable ({APP_EXE_NAME}) is missing",
            "فایل اجرایی برنامه پیدا نشد؛ بروزرسانی ممکن نیست.")
    staging, backup = update_scratch_dirs(app_dir)
    if staging.exists() and not staging_dir_is_owned(staging):
        raise UpdateTreeError(
            f"an unrelated folder already occupies the update staging path "
            f"{staging} - move it out of the way, then try the update again",
            "پوشه ای ناشناس جای پوشه موقت بروزرسانی را گرفته است. آن را جابه جا "
            "کنید و دوباره تلاش کنید.")
    if backup.exists():
        live_data = app_dir / PORTABLE_DATA_DIR_NAME
        backup_data = backup / PORTABLE_DATA_DIR_NAME
        if backup_data.is_dir() and not live_data.is_dir():
            # An interrupted update can leave the store only inside the
            # backup tree: a failed swap moves Data back there, and a broken
            # rollback can stop before the previous version is restored.
            raise UpdateTreeError(
                f"a previous update was interrupted and left {backup} beside "
                f"the app folder - your {PORTABLE_DATA_DIR_NAME} folder is "
                f"inside it; restore the previous version before updating: "
                f"close the app, move {app_dir.name} aside without deleting "
                f"it, rename {backup} to {app_dir}, and start the app",
                "بروزرسانی قبلی نیمه کاره مانده و داده های شما در پوشه پشتیبان "
                "است. برنامه را ببندید، پوشه برنامه را کنار بگذارید و پوشه "
                "پشتیبان را به جای آن برگردانید.")
        # A completed update leaves the previous version in the backup as the
        # manual rollback copy; the live tree holds the current store, so the
        # backup only has to be kept or moved out of the way.
        raise UpdateTreeError(
            f"a previous update left its backup at {backup} beside the app "
            f"folder - keep it as a manual rollback copy or move it out of "
            f"the way, then try the update again; the current "
            f"{PORTABLE_DATA_DIR_NAME} folder inside {app_dir.name} is "
            f"left untouched",
            "از بروزرسانی قبلی یک پوشه پشتیبان کنار برنامه مانده است. آن را "
            "نگه دارید یا جابه جا کنید و دوباره تلاش کنید.")


# The updater's per-copy ownership marker: a sibling of the app folder (so
# the swap's tree renames never carry it away) naming the temp updater copy
# it runs from. While an owner marker whose copy is still alive exists, the
# updater owns the swap even when the pending record is temporarily absent
# from the live Data path mid-swap.
OWNER_FILE_SUFFIX = ".update-owner"
OWNER_FIELDS = ("protocol", "updater_temp_path", "target_version")


def update_owner_path(app_dir) -> Path:
    """The updater ownership marker beside `app_dir`."""
    app_dir = Path(app_dir)
    return app_dir.parent / f"{app_dir.name}{OWNER_FILE_SUFFIX}"


def write_update_owner(app_dir, updater_temp_path, target_version) -> Path:
    """Write the updater ownership marker atomically before any swap work."""
    owner_path = update_owner_path(app_dir)
    payload = {
        "protocol": UPDATER_PROTOCOL_VERSION,
        "updater_temp_path": str(updater_temp_path),
        "target_version": str(target_version),
    }
    body = json.dumps({key: _record_jsonable(payload.get(key))
                       for key in OWNER_FIELDS},
                      ensure_ascii=False, indent=2)
    tmp = owner_path.with_name(owner_path.name + ".tmp")
    try:
        tmp.write_text(body + "\n", encoding="utf-8")
        os.replace(tmp, owner_path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return owner_path


OWNER_REMOVE_ATTEMPTS = 5
OWNER_REMOVE_RETRY_S = 0.02


def remove_update_owner(app_dir) -> bool:
    """Remove the updater ownership marker best-effort.

    A waiting boot polls this marker while the updater finishes; on Windows
    its open read handle can make the unlink fail with a sharing violation.
    A short retry lets the next sample pass before reporting the failure.
    """
    path = update_owner_path(app_dir)
    for attempt in range(OWNER_REMOVE_ATTEMPTS):
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt + 1 == OWNER_REMOVE_ATTEMPTS:
                return False
            time.sleep(OWNER_REMOVE_RETRY_S)
    return False


class UpdaterBusyError(RuntimeError):
    """Another updater run already holds this app folder's serialization lock."""


class AutostartBusyError(RuntimeError):
    """The host-wide autostart lock could not be acquired (busy or unusable)."""


def _try_os_lock(fd: int) -> bool:
    """Take an exclusive non-blocking byte-range lock, or report it busy."""
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _release_os_lock(fd: int) -> None:
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def app_identity_digest(app_dir) -> str:
    """A stable 16-hex identity for one app folder path.

    realpath-then-normcase normalization folds case, separator and 8.3
    spelling variants of the same folder onto one digest.
    """
    canonical = os.path.normcase(
        os.path.realpath(os.fspath(Path(app_dir))))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def updater_lock_path(app_dir) -> Path:
    """The per-app-folder updater serialization lock (inside the shared temp)."""
    digest = app_identity_digest(app_dir)
    return shared_temp_dir() / f"ShamsiTray-updater-{digest}.lock"


# ONE deterministic staged-updater name per app folder. Keying it by the
# folder's identity keeps separate portable copies sharing the temp dir from
# overwriting each other's copy or letting a stale record delete another
# copy's running image; the heal and the updater also require a record's
# temp path to carry THIS copy's name, so a record cannot name arbitrary
# files in the user's temp folder for deletion.
TEMP_COPY_STEM = "ShamsiTrayPendingUpdater"


def updater_copy_path(app_dir) -> Path:
    """The one deterministic staged updater copy for `app_dir`."""
    digest = app_identity_digest(app_dir)
    return shared_temp_dir() / f"{TEMP_COPY_STEM}-{digest}.exe"


@contextmanager
def updater_run_lock(app_dir):
    """Serialize updater runs on one app folder before the ownership marker.

    An OS byte-range lock (released by the OS if the process dies) is held
    from before `write_update_owner` through the whole swap and marker
    cleanup. A second run refuses instead of overwriting the first run's
    marker, consuming its staging tree or clearing its owner in `finally`;
    the boot heal takes it too so stale-marker removal cannot race marker
    publication.
    Existence of a marker file alone is never the lock, so a crash leaves
    nothing that blocks a later run.
    """
    path = updater_lock_path(app_dir)
    fd = os.open(os.fspath(path), os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if not _try_os_lock(fd):
            raise UpdaterBusyError(
                "another update is already running for this app folder - "
                "wait for it to finish and check for updates again")
        locked = True
        yield path
    finally:
        if locked:
            _release_os_lock(fd)
        try:
            os.close(fd)
        except OSError:
            pass


# --- autostart serialization --------------------------------------------------
# Every portable copy on the host shares one autostart Run value name, so the
# read-check-write/delete sequence around it must be serialized ACROSS
# processes: copy A's OFF must never read its own value and then delete a
# value copy B just wrote. The lock is keyed by the value name (not the app
# folder) and lives in the per-user LocalAppData temp folder resolved through
# the shell API, never a process-specific TMP/TEMP/TMP override.
AUTOSTART_LOCK_WAIT_S = 2.0
_AUTOSTART_LOCK_POLL_S = 0.02


def _local_appdata_temp() -> Path:
    """The per-user LocalAppData Temp known folder; raises OSError."""
    if os.name != "nt":
        return Path(tempfile.gettempdir())
    buf = ctypes.create_unicode_buffer(32768)
    hr = ctypes.windll.shell32.SHGetFolderPathW(
        None, 0x001C, None, 0, buf)
    if hr != 0 or not buf.value:
        code = hr & 0xFFFFFFFF
        raise OSError(
            f"could not resolve LocalAppData (0x{code:08x})")
    return Path(buf.value) / "Temp"


def _profile_dir() -> Path:
    """The user profile known folder, resolved through the shell; raises
    OSError.

    Never the process environment: two launches of the same user can carry
    different LOCALAPPDATA or USERPROFILE values, and a fallback read from
    either would split the instance lock and the updater's readiness files
    into different namespaces. The shell API answers per user, so every
    process agrees.
    """
    if os.name != "nt":
        return Path(tempfile.gettempdir())
    buf = ctypes.create_unicode_buffer(32768)
    hr = ctypes.windll.shell32.SHGetFolderPathW(
        None, 0x0028, None, 0, buf)
    if hr != 0 or not buf.value:
        code = hr & 0xFFFFFFFF
        raise OSError(
            f"could not resolve the user profile (0x{code:08x})")
    return Path(buf.value)


def _fallback_temp_dir() -> Path:
    """A deterministic per-user temp folder when the shell known folder is
    unavailable.

    Never the process TMP/TEMP/TMPDIR override, and never a process
    environment value such as LOCALAPPDATA or USERPROFILE either: every
    launch for this user must resolve one folder for the instance lock,
    updater lock, record containment and readiness files, so a boot cannot
    look elsewhere and mistake a live updater's signals for foreign ones.
    The profile folder comes from the shell, which is per user and identical
    for every process. If it cannot be resolved, the operation that needs it
    fails and refuses; it is never silently moved to a per-launch directory.
    """
    if os.name != "nt":
        return Path(tempfile.gettempdir())
    return _profile_dir() / "AppData" / "Local" / "Temp"


def shared_temp_dir() -> Path:
    """The temp folder every process of this user resolves identically.

    Process TMP/TEMP/TMPDIR overrides are per-launch: a boot, the updater
    and a second copy could otherwise look in different folders for the same
    instance lock, updater lock, record-named copy or readiness file. The
    LocalAppData known folder is the same for every process of the user; when
    it cannot be resolved or its Temp folder is absent, a deterministic
    per-user fallback is used instead of the process temp dir.
    """
    try:
        known = _local_appdata_temp()
    except (OSError, AttributeError):
        known = None
    if known is not None and known.is_dir():
        return known
    return _fallback_temp_dir()


def _autostart_lock_dir() -> Path:
    """The per-user lock directory shared by every copy on the host."""
    return _local_appdata_temp()


def autostart_lock_path(value_name: str) -> Path:
    """The host-wide lock for one shared autostart Run value name."""
    canonical = os.path.normcase(os.path.normpath(str(value_name).strip()))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return _autostart_lock_dir() / f"ShamsiTray-autostart-{digest}.lock"


@contextmanager
def autostart_run_lock(value_name: str, wait_s: Optional[float] = None):
    """Serialize autostart Run-value mutations across every copy on the host.

    A bounded wait absorbs a copy that is just finishing its own operation; a
    holder that outlives the wait raises `AutostartBusyError` so the caller
    refuses the operation instead of interleaving with it. `wait_s=0` makes
    one non-blocking attempt (updater-launched boot reconciliation must not
    outlast the updater's readiness window). A lock file that cannot be opened
    is the same refusal, never a startup crash; exceptions raised by the
    guarded registry operation itself are not caught here.
    """
    try:
        path = autostart_lock_path(value_name)
        fd = os.open(os.fspath(path), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as e:
        raise AutostartBusyError(
            f"could not open the autostart lock: {e}") from e
    locked = False
    try:
        wait = AUTOSTART_LOCK_WAIT_S if wait_s is None else max(0.0, float(wait_s))
        deadline = time.monotonic() + wait
        while not _try_os_lock(fd):
            if time.monotonic() >= deadline:
                raise AutostartBusyError(
                    "another copy is updating the autostart entry; try again "
                    "in a moment")
            time.sleep(_AUTOSTART_LOCK_POLL_S)
        locked = True
        yield path
    finally:
        if locked:
            _release_os_lock(fd)
        try:
            os.close(fd)
        except OSError:
            pass


# --- readiness handshake ------------------------------------------------------
# The updater launches the new app with a per-launch token in its environment;
# the app echoes the token into a ready file in the machine's temp dir once its
# startup checks (and tray show) succeeded. The updater's launch confirmation
# waits for that signal instead of treating process survival as a successful
# boot - a surviving process stuck in the boot heal or about to fail its asset
# checks is not a boot the update can commit to.
UPDATE_READY_TOKEN_ENV = "SHAMSITRAY_UPDATER_READY_TOKEN"
_UPDATE_TOKEN_BYTES = 16
_UPDATE_TOKEN_HEX = frozenset("0123456789abcdef")
_UPDATE_READY_PREFIX = "ShamsiTray-update-ready-"


def new_update_token() -> str:
    """A fresh lowercase hex launch token for one updater-launched boot."""
    import secrets
    return secrets.token_hex(_UPDATE_TOKEN_BYTES)


def valid_update_token(value: object) -> Optional[str]:
    """The token when it is exactly the 32-char lowercase hex shape, else None."""
    if not isinstance(value, str):
        return None
    if len(value) != _UPDATE_TOKEN_BYTES * 2:
        return None
    if any(ch not in _UPDATE_TOKEN_HEX for ch in value):
        return None
    return value


def update_ready_path(token: str) -> Path:
    """The ready-file path for a validated launch token (inside the shared temp)."""
    valid = valid_update_token(token)
    if valid is None:
        raise ValueError("invalid update readiness token")
    return shared_temp_dir() / f"{_UPDATE_READY_PREFIX}{valid}.flag"


def signal_update_ready(token: str) -> bool:
    """Atomically publish the readiness signal for `token`; best-effort.

    The signal names the moment it became ready (monotonic ns on its second
    line), so the updater judges arrival against its launch deadline from the
    signal itself instead of from whenever a poll happened to observe it.
    """
    try:
        ready_path = update_ready_path(token)
    except ValueError:
        return False
    tmp = ready_path.with_name(ready_path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(f"{token}\n{time.monotonic_ns()}\n")
        os.replace(tmp, ready_path)
        return True
    except OSError:
        return False
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def update_ready_signal_time_ns(token: str) -> Optional[int]:
    """Monotonic ns stamped on the valid readiness signal for `token`.

    None when the signal is absent, torn or names another token: a missing
    timestamp is not readiness either, because arrival could not be judged.
    """
    try:
        ready_path = update_ready_path(token)
        lines = ready_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if len(lines) < 2 or lines[0].strip() != token:
        return None
    try:
        return int(lines[1].strip())
    except ValueError:
        return None


def update_ready_confirmed(token: str) -> bool:
    """True when the app published a valid readiness signal for `token`."""
    return update_ready_signal_time_ns(token) is not None

# The app's single-instance contention exit (src/main.py). The constant lives
# in this Qt-free leaf because the updater's launch-confirm window reads it,
# and the updater can never import the app's own config module. The value
# stays outside the updater's exit contract (0-4) so a code can never mean
# two things.
ALREADY_RUNNING_EXIT = 5

# The boot handoff's failure exit (src/main.py): a boot that healed AFTER the
# updater's swap was supposed to exit so the updated tree could run, and
# spawning it failed - the update IS applied, so the boot leaves a notice and
# this code (the user starts the app themselves). Same contract rule: outside
# the updater's 0-4 and distinct from the contention 5.
HANDOFF_FAILED_EXIT = 6

# --- zip extraction hardening ------------------------------------------------

MAX_ZIP_ENTRIES = 20_000  # the one-folder bundle holds a few thousand files
MAX_PATH_CHARS = 260  # plain MAX_PATH: reject deep-USB overflows, no \\?\ mask

# Names Windows treats as devices whatever the extension (COM0/LPT0 excluded:
# reserved without digits only from 1-9).
_DOS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{n}" for prefix in ("COM", "LPT") for n in range(1, 10)
}


class ZipEntryError(ValueError):
    """A zip entry name the extractor must never join onto the app folder."""


def validate_zip_entry_name(name: str, root: Optional[os.PathLike] = None) -> None:
    """Reject any zip entry name unsafe to extract under `root`.

    The rules are the Windows reality of USB sticks and antivirus scanners,
    not zip spec: entry names carry forward slashes (any backslash is
    hostile), UTF-8 文 names are NFC-compared by the collision pass, and the
    path is refused outright (never masked with \\\\?\\) when joining it would
    cross MAX_PATH, so an extraction never writes halfway by accident.

    `root` is optional so a manifest (relative paths, unknown final root)
    validates with the same rules minus the length check.
    """
    if not name or not isinstance(name, str):
        raise ZipEntryError(f"empty or non-string entry name: {name!r}")
    if any(ord(ch) < 0x20 for ch in name) or "\x7f" in name:
        raise ZipEntryError(f"control character in entry name: {name!r}")
    if "\\" in name:
        raise ZipEntryError(f"backslash in entry name: {name!r}")
    if ":" in name:
        raise ZipEntryError(f"colon in entry name (drive letter or ADS): {name!r}")
    if name.startswith("/"):
        raise ZipEntryError(f"absolute entry name: {name!r}")
    # Judge the raw slash-separated segments BEFORE PurePosixPath normalizes
    # them: it would drop "." or empty segments and turn "." into an empty
    # parts tuple, which staging then indexed blindly.
    raw_parts = tuple(name.split("/"))
    if any(part in ("", ".", "..") for part in raw_parts):
        raise ZipEntryError(f"empty or . / .. segment in entry name: {name!r}")
    parts = raw_parts
    for part in parts:
        if part != part.rstrip(" ."):
            raise ZipEntryError(f"trailing dot/space in a name segment: {name!r}")
        if part.split(".")[0].upper() in _DOS_RESERVED:
            raise ZipEntryError(f"DOS reserved device name: {name!r}")
    if root is not None and len(os.path.join(os.fspath(root), *parts)) >= MAX_PATH_CHARS:
        raise ZipEntryError(f"entry would exceed MAX_PATH ({MAX_PATH_CHARS}): {name!r}")


def zip_entry_is_swap_owned(name: str) -> bool:
    """True for entries the swap provides itself, so the zip must skip them.

    `portable.flag` is copied from the old tree, and `Data/**` is the user's
    live store moved by rename - neither may be extracted from the zip, or a
    stale bundle copy would silently clobber current user data.
    """
    parts = PurePosixPath(name).parts
    return name == PORTABLE_MARKER_FILE or parts[0] == PORTABLE_DATA_DIR_NAME


def nfc_key(name: str) -> str:
    """The FAT-safe comparison key of a relative path: NFC, forward slashes."""
    return unicodedata.normalize("NFC", name.replace("\\", "/")).casefold()


def find_path_conflicts(names: Iterable[str]) -> Optional[str]:
    """The first conflicting relationship inside a set of relative paths.

    USB sticks are usually FAT/exFAT: case- and NFC-insensitive. Returns a
    human-readable reason for the first of: duplicate names after
    NFC+casefold, a file that is also a directory of another entry
    (`a/b` vs `a/b/c`), or a file and a directory claiming the same stem.
    None when the set is safe to extract together.
    """
    seen: dict = {}
    for name in names:
        key = nfc_key(name)
        parts = PurePosixPath(key).parts
        # Every ancestor directory of an entry must stay a directory.
        ancestors = ["/".join(parts[:i]) for i in range(1, len(parts))]
        for path in (*ancestors, key):
            expected = "dir" if path in ancestors else "file"
            prior = seen.get(path)
            if prior is not None:
                # A kind mismatch (file vs directory of another entry), or a
                # repeated file - two files sharing a directory prefix are
                # the one legal repeat (a common parent folder).
                if prior != expected or expected == "file":
                    return path
                continue
            seen[path] = expected
    return None


# --- bundle manifest ---------------------------------------------------------

class ManifestError(ValueError):
    """The bundle manifest is missing, malformed or names an unsafe path."""


def parse_manifest(text: str) -> Tuple[str, ...]:
    """The manifest's file list: NFC relative paths, in file order.

    Full-line `#` comments and blank lines are allowed (the packager writes
    a comment header). Every line goes through the zip-name rules, so a
    manifest that names anything the extractor would refuse fails HERE -
    before a swap trusts it as the allowlist.
    """
    entries = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            validate_zip_entry_name(line)
        except ZipEntryError as e:
            raise ManifestError(f"manifest line {lineno}: {e}") from e
        entries.append(unicodedata.normalize("NFC", line))
    return tuple(entries)


def bundle_manifest_text(root: os.PathLike) -> str:
    """The manifest body for a directory: one sorted, NFC, forward-slash
    relative path per line. Walks every file under `root`; called again
    after the manifest itself is written it self-lists (idempotent)."""
    root_path = os.fspath(root)
    lines = []
    for dirpath, _dirnames, filenames in os.walk(root_path):
        rel_dir = os.path.relpath(dirpath, root_path).replace("\\", "/")
        for filename in filenames:
            # "." collapses away so top-level files never gain a "./" prefix.
            lines.append(unicodedata.normalize("NFC", PurePosixPath(rel_dir, filename).as_posix()))
    return "\n".join(sorted(lines)) + "\n"


# --- version resources -------------------------------------------------------

# Every component of a Windows VERSIONINFO resource is a 16-bit word; a
# normalized version with a larger component can never match an exe's resource.
MAX_VERSION_COMPONENT = 0xFFFF


def normalize_version(value: object) -> Optional[str]:
    """A four-part dotted numeric version string, or None.

    `1.4.0` -> `1.4.0.0`, `1.4.0.1` -> `1.4.0.1`; more than four parts or
    any non-numeric part (including a pre-release suffix - version
    RESOURCES never carry one) is None. Comparisons of a release tag
    against an exe's version resource go through this on both sides.
    """
    text = str(value).strip()
    if not text:
        return None
    parts = text.split(".")
    if len(parts) > 4:
        return None
    numbers = []
    for part in parts:
        # Version RIDs are ASCII digits only; str.isdigit/int would also take
        # fullwidth or Arabic-Indic digits, which no Windows resource carries.
        if not (part.isascii() and part.isdecimal()):
            return None
        numbers.append(int(part))
    numbers.extend([0] * (4 - len(numbers)))
    return ".".join(str(n) for n in numbers)


def version_fits_file_resource(normalized: Optional[str]) -> bool:
    """True when a normalize_version() result can be a VERSIONINFO resource.

    Each of the four dotted components must be <= 65535: a release tag like
    `1.65536.0` normalizes to `1.65536.0.0` but no bundle executable can carry
    that version resource, so the portable apply must refuse it before staging.
    """
    if normalized is None:
        return False
    try:
        return all(int(part) <= MAX_VERSION_COMPONENT
                   for part in normalized.split("."))
    except (AttributeError, ValueError):
        return False


_VERSION_DLL: Optional[ctypes.WinDLL] = None
try:  # non-Windows / stripped-down pythons never load it; callers see only None
    _VERSION_DLL = ctypes.WinDLL("version")
except (AttributeError, OSError):
    pass


def read_file_version(path: os.PathLike) -> Optional[Tuple[int, int, int, int]]:
    """The (major, minor, build, revision) product version of a PE file.

    Plain ctypes over Version.dll (the updater bundles no pywin32). None on
    any failure: no resource, unreadable file, or a fixed-info signature
    that does not match - the caller treats None as "version unknown".
    """
    if _VERSION_DLL is None:
        return None
    path_str = os.fspath(path)
    size = _VERSION_DLL.GetFileVersionInfoSizeW(path_str, None)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not _VERSION_DLL.GetFileVersionInfoW(path_str, 0, size, data):
        return None
    handle = ctypes.c_void_p()
    length = ctypes.c_uint()
    if not _VERSION_DLL.VerQueryValueW(data, "\\", ctypes.byref(handle), ctypes.byref(length)):
        return None
    # VS_FIXEDFILEINFO: dwSignature, dwStrucVersion, dwFileVersionMS/LS,
    # dwProductVersionMS/LS - each version DWORD packs (major, minor) or
    # (build, revision) as its high/low 16 bits.
    words = ctypes.cast(handle, ctypes.POINTER(ctypes.c_uint * 6)).contents
    if words[0] != 0xFEEF04BD:
        return None
    return (words[2] >> 16, words[2] & 0xFFFF, words[3] >> 16, words[3] & 0xFFFF)


# --- digest verification -----------------------------------------------------

# The updater exe every portable bundle carries; the app (core/portable_update)
# stages its temp copy from that tree file. Rides the leaf like APP_EXE_NAME.
# Deliberately bare and unbranded: it ships in the user's own folder beside the
# app exe, where a second product-badged exe (same logo, same name shape) read
# as a second app - and nobody ever starts this one by hand.
UPDATER_EXE_NAME = "updater.exe"

# The pending-update record schema both sides write and read: protocol,
# staging state, the target release version, the zip + its sha256, the EXACT
# launched temp updater copy, then the app's pid and its attempt counter.
# One tuple owns the shape so the app-side stager and the updater's reader
# cannot drift apart.
RECORD_FIELDS = ("protocol", "state", "target_version", "zip_sha256",
                 "zip_path", "updater_temp_path", "attempts", "pid")


def write_pending_record(record_path, record: dict) -> None:
    """The one record writer: fixed key order, atomic replace.

    ``record`` must carry every RECORD_FIELDS entry, with string values (the
    updater's reader validates them as such). Raises OSError so callers
    decide the severity: the updater rides a late write best-effort, while
    the app-side staging refuses the whole apply.
    """
    body = json.dumps({key: _record_jsonable(record.get(key)) for key in RECORD_FIELDS},
                      ensure_ascii=False, indent=2)
    tmp = Path(record_path).with_name(Path(record_path).name + ".tmp")
    try:
        tmp.write_text(body + "\n", encoding="utf-8")
        os.replace(tmp, record_path)
    finally:
        # Best-effort side-file cleanup: never masks the write/replace error
        # and never touches the previous record (the atomic replace either
        # landed the new one or left the old one in place).
        try:
            tmp.unlink()
        except OSError:
            pass


def _record_jsonable(value):
    # The updater's in-memory record normalizes zip_path into a Path (the
    # reader's resolved form); the file every side writes is strings.
    return str(value) if isinstance(value, os.PathLike) else value


# --- boot self-heal -----------------------------------------------------------

@dataclass(frozen=True)
class HealResult:
    """What the boot self-heal did; the caller renders the user-facing part.

    ``data_error`` is the OSError text when the Data restore could not run —
    a danger notice case. ``updater_busy`` says the settle cap expired with
    the updater still live: no repair ran and none is safe. No field here is
    "record re-offered": a leftover record is never re-offered at boot, by
    construction. ``apply_wait_s`` and ``apply_settle_reason`` are
    diagnostics only (how long the boot yielded to a live updater before
    repairing, and how that wait ended) — equality ignores them so assertions
    on the repairs stay timing-free, and so do
    ``handoff_required``/``version_read_failed`` (the boot-overlapped-swap
    verdict; callers assert them directly). ``backup_unverified`` says a
    backup sibling's Data folder exists but carries no evidence tying it to
    this copy, so it was left untouched for the operator to sort out.
    """
    data_restored: bool = False
    data_error: str = ""
    record_consumed: bool = False
    temp_cleared: bool = False
    updater_busy: bool = False
    backup_unverified: bool = False
    apply_wait_s: float = field(default=0.0, compare=False)
    apply_settle_reason: str = field(default="", compare=False)
    handoff_required: bool = field(default=False, compare=False)
    version_read_failed: bool = field(default=False, compare=False)


# A failed Data restore must be diagnosable, but the rotating log lives INSIDE
# Data - the folder that is absent precisely because the restore failed.
# Writing a log record there would create the directory a later boot needs to
# observe missing, so the failure goes to a temp-side line instead.
BOOT_LOG_NAME = "ShamsiTrayBoot.log"


def boot_log_path() -> Path:
    """The temp-side diagnostics file for a boot that could not restore Data."""
    return shared_temp_dir() / BOOT_LOG_NAME


def record_boot_failure(text: str) -> Optional[Path]:
    """Append one best-effort diagnostics line outside the user's Data dir.

    Never raises: a diagnostics sink must not break the exit it describes.
    """
    try:
        path = boot_log_path()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {text}\n")
        return path
    except OSError:
        return None


# A boot that arrives while an updater may still be acting on the pending
# record must not repair under it: the heal's restore rename is exactly the
# move a mid-swap updater makes itself (Data back from the backup), so a
# racing boot would take the store out from under the swap and roll a good
# update back. A record is LIVE while its state says the updater owns it
# (staged = accepted, verify/stage in flight; applying = the swap window) and
# the temp copy it names still exists - the updater runs from that copy, so
# its presence is the one liveness signal the record carries.
#
# The wait is driven by that copy, not by a clock: a running image refuses
# write access (the image section keeps its sharing semantics while mapped;
# os.open reports the violation as PermissionError/errno 13 - os.open
# carries no winerror, so the verdict keys on the exception, never on
# winerror 32), while a dead copy opens. Locked means the updater is alive
# and the boot keeps waiting; openable on two consecutive samples means it
# is gone and the boot heals at once (no hold - a dead updater runs no
# renames). The cap only bounds a live-but-STUCK updater, so it is sized for
# the updater's worst honest run on a slow stick: the ~100 MB digest
# re-verify and the staged-tree extract (tens of seconds each), the pid wait
# (updater_main's PARENT_EXIT_TIMEOUT_MS is 30 s), then the swap and the
# 30 s launch confirm. A record the updater already settled (state=failed,
# or a temp copy gone or outside the tempdir) is never live and never waits.
APPLY_LIVENESS_CAP_S = 180.0
APPLY_SETTLE_POLL_S = 0.15
# One settled sample is not enough: mid-swap the record's own path rides the
# tree renames (app -> .old carries it away, .old/Data -> app brings it back),
# so a brief absence must not read as "the updater is done". The settled
# verdict has to hold this long before the wait ends.
APPLY_SETTLE_HOLD_S = 1.0
# Consecutive openable samples before the copy counts as dead: the gap
# between the stager writing the record and the copy's image mapping is
# real but sub-second, and the stager holds the single-instance lock
# through both, so only a crashed stager can expose it to a boot.
APPLY_DEAD_SAMPLES = 2
_LIVE_RECORD_STATES = ("staged", "applying")
_RECORD_STATES = ("staged", "applying", "failed")


def _backup_has_installation_provenance(app_dir: Path,
                                        backup_data: Path) -> bool:
    """Whether this copy's update history proves the backup Data is its own.

    A backup sibling's Data alone is ambiguous: another portable copy or an
    unrelated folder can sit there. Only a validated ownership marker beside
    this app folder, or the pending record that moved with the backup naming
    THIS copy's deterministic updater temp name, ties it to this installation.
    """
    if _read_update_owner(app_dir) is not None:
        return True
    try:
        record = json.loads(
            (backup_data / PENDING_UPDATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(record, dict):
        return False
    if record.get("protocol") != UPDATER_PROTOCOL_VERSION:
        return False
    if record.get("state") not in _RECORD_STATES:
        return False
    return contained_temp_path(record.get("updater_temp_path"),
                               app_dir) is not None


def _backup_restore_unverified(app_dir: Path) -> bool:
    """True when only an unverified backup Data folder stands to restore."""
    if (app_dir / PORTABLE_DATA_DIR_NAME).is_dir():
        return False
    backup_data = update_scratch_dirs(app_dir)[1] / PORTABLE_DATA_DIR_NAME
    if not backup_data.is_dir():
        return False
    return not _backup_has_installation_provenance(app_dir, backup_data)


def contained_temp_path(value: object,
                        app_dir: Optional[Path] = None) -> Optional[Path]:
    """`value` as a path inside the shared temp dir, or None.

    Both writers put the updater's temp copy there, so containment is the
    rule a record's path is judged against before it may be probed or
    deleted: a record naming anything else is corrupt. The shared dir is the
    known-folder temp, never a process TMP/TEMP override - a boot launched
    with a different override must still accept the updater's copy as ours.
    The comparison runs on resolved paths - TEMP env vars can carry an 8.3
    spelling (..\\RAYLAP~1\\..\\Temp), so one process's spelling is another's
    different spelling of the same dir and a string comparison would refuse a
    legitimate copy (a frozen E2E observed exactly that).

    With `app_dir`, the file must also carry THIS copy's deterministic
    updater name (`updater_copy_path`): a record from another copy or one
    edited on the portable drive can then never select an arbitrary file in
    the user's temp folder for probing or deletion.
    """
    if not (isinstance(value, str) and value.strip()):
        return None
    candidate = Path(value)
    try:
        resolved = candidate.resolve()
        temp_root = shared_temp_dir().resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(temp_root):
        return None
    if app_dir is not None:
        expected = updater_copy_path(app_dir).name.casefold()
        if resolved.name.casefold() != expected:
            return None
    return candidate


def _contained_temp_copy(record: object, app_dir: Path) -> Optional[Path]:
    """The record's temp updater copy for `app_dir`, only when it sits inside
    the machine's temp dir under this copy's expected name and exists.
    """
    temp_path = contained_temp_path(
        record.get("updater_temp_path") if isinstance(record, dict) else None,
        app_dir)
    if temp_path is None or not temp_path.is_file():
        return None
    return temp_path


def temp_roots() -> tuple:
    """Every directory Windows may hand out as temp, resolved and de-duped.

    ``gettempdir()`` answers this process's TEMP, but the shell and Explorer
    do not have to agree with it: a copy launched from inside a zip lands in
    ``%LOCALAPPDATA%\\Temp`` whatever TMP says. Both are asked, and the
    comparison keys on the resolved spelling because a TEMP env can carry an
    8.3 form (..\\RAYLAP~1\\..\\Temp) or a symlink.
    """
    candidates = [tempfile.gettempdir()]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(os.path.join(local_app_data, "Temp"))
    roots = []
    seen = set()
    for raw in candidates:
        try:
            resolved = Path(raw).resolve()
        except (OSError, ValueError):
            continue
        key = os.path.normcase(str(resolved))
        if key in seen:
            continue
        seen.add(key)
        roots.append(resolved)
    return tuple(roots)


def _path_in_temp_roots(path_value) -> Optional[Path]:
    """A path read back from disk, only when it resolves inside temp.

    The comparison runs on resolved paths, because a TEMP env can carry an
    8.3 spelling and one process's string is another's different spelling of
    the same directory.
    """
    try:
        candidate = Path(os.fspath(path_value))
    except TypeError:
        return None
    if not str(candidate).strip():
        return None
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    target = os.path.normcase(str(resolved))
    for root in temp_roots():
        base = os.path.normcase(str(root))
        if target == base or target.startswith(base + os.sep):
            return candidate
    return None


def contained_temp_file(path_value) -> Optional[Path]:
    """A record- or settings-named file, only when it sits inside the
    machine's temp dir.

    Both the pending record and the installed flavor's cleanup are paths read
    back from disk, and "delete whatever path it names" would otherwise be an
    arbitrary-file-delete primitive: a corrupt or hand-edited record must
    never name a file outside the one place every writer puts its payload.
    A ``Path`` is accepted beside the string form: the pending record's own
    reader normalizes ``zip_path`` into one before this sees it.
    """
    candidate = _path_in_temp_roots(path_value)
    if candidate is None or not candidate.is_file():
        return None
    return candidate


def app_folder_in_temp(app_dir) -> bool:
    """Whether this copy runs from a folder Windows may sweep.

    The portable bundle ships ``portable.flag`` at its top level, so a copy
    launched straight out of the archive - Explorer extracts to a temp folder
    and runs the exe there - resolves as portable and keeps its data beside
    that exe. An update would then swap a throwaway folder: the app reports
    success, Windows deletes the tree later, and the zip the user still holds
    was never touched. The caller refuses to offer that apply (the controller
    owns the wording); this answers the question alone, so it stays testable
    without a tray.
    """
    if not app_dir:
        return False
    try:
        folder = Path(os.fspath(app_dir))
    except TypeError:
        return False
    if not str(folder).strip() or not folder.is_dir():
        return False
    return _path_in_temp_roots(folder) is not None


def _live_offer(record_path: Path, app_dir: Path) -> Optional[dict]:
    """The pending record while an updater may still be acting on it.

    Live means the state says the updater owns it AND the temp copy it
    names is contained (see ``_contained_temp_copy``): the copy is the one
    liveness signal the record carries, and the caller probes it.
    """
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    if record.get("state") not in _LIVE_RECORD_STATES:
        return None
    if _contained_temp_copy(record, app_dir) is None:
        return None
    return record


def _updater_process_alive(image_path: Path) -> bool:
    """Whether a process is running from the image at `image_path`.

    A running image refuses write access; a dead copy opens for write, and
    a missing one is FileNotFoundError. Every other OSError reads as alive:
    the wait is cap-bounded, and healing under a possibly-live updater is
    the worse error. (Windows fact: ERROR_SHARING_VIOLATION and
    ERROR_ACCESS_DENIED both surface from os.open as PermissionError with
    errno 13.)
    """
    try:
        fd = os.open(os.fspath(image_path), os.O_RDWR)
        os.close(fd)
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _read_update_owner(app_dir: Path) -> Optional[dict]:
    """The updater ownership marker beside `app_dir`, validated, or None.

    The marker lives outside the app folder so the swap's tree renames never
    carry it away. Only a marker naming a temp-contained copy counts.
    """
    try:
        owner = json.loads(update_owner_path(app_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(owner, dict):
        return None
    if owner.get("protocol") != UPDATER_PROTOCOL_VERSION:
        return None
    if contained_temp_path(owner.get("updater_temp_path"), app_dir) is None:
        return None
    return owner


def live_update_owner(app_dir) -> bool:
    """True when the ownership marker names a temp copy that is still alive.

    A missing marker, an unreadable or foreign-protocol one, a copy outside
    the machine's tempdir or under another name, or a copy that opens for
    write all read as not live. The probe creates and removes nothing:
    stale-marker cleanup belongs to the post-lock heal.
    """
    app_dir = Path(app_dir)
    owner = _read_update_owner(app_dir)
    if owner is None:
        return False
    copy = _contained_temp_copy(owner, app_dir)
    return copy is not None and _updater_process_alive(copy)


def await_update_ready(app_dir, timeout_s: Optional[float] = None) -> bool:
    """Wait before taking the instance lock while an updater owns this folder.

    A manual launch that arrives while an updater holds the ownership marker
    must not acquire the successor's lock during the swap/launch-confirm
    window: the updater's own child would then read `ALREADY_RUNNING_EXIT`
    before doing any startup checks, while the competing boot has not yet
    confirmed its own. It also may not sit in the boot heal while the updater
    still owns the folder. So it yields until the updater finishes and
    removes the marker, then proceeds (and normally contends with the running
    successor).

    Returns True when the liveness cap expired with the updater still alive
    (busy); False when no live updater owns the folder - no marker, or a
    marker whose temp copy is missing or dead. The wait is read-only: it
    creates, modifies and removes no files - a stale marker is left for the
    post-lock heal to clear while no updater can be publishing a new one.
    Nothing is logged (logging could pre-create Data before the boot heal
    observes it absent).
    """
    app_dir = Path(app_dir)
    cap = APPLY_LIVENESS_CAP_S if timeout_s is None else timeout_s
    deadline = None
    while True:
        if not live_update_owner(app_dir):
            return False
        if deadline is None:
            deadline = time.monotonic() + cap
        if time.monotonic() >= deadline:
            return True
        time.sleep(APPLY_SETTLE_POLL_S)


def _poll_update_state(app_dir: Path, record_path: Path) -> Tuple[str, Optional[Path], str]:
    """(kind, temp_copy, state_name) for one liveness observation.

    ``live`` names an existing contained temp copy that must be probed (a
    live record first, otherwise the per-copy ownership marker). ``endgame``
    is an ownership marker whose copy is already gone - the boot keeps the
    settle hold instead of treating that as settled instantly. ``inactive``
    means neither signal exists.
    """
    record = _live_offer(record_path, app_dir)
    if record is not None:
        copy = _contained_temp_copy(record, app_dir)
        if copy is not None:
            return "live", copy, str(record.get("state") or "")
        return "endgame", None, str(record.get("state") or "")
    owner = _read_update_owner(app_dir)
    if owner is not None:
        copy = _contained_temp_copy(owner, app_dir)
        if copy is not None:
            return "live", copy, "owner"
        return "endgame", None, "owner"
    return "inactive", None, ""


def _log_live_yield(state: object) -> None:
    # Best-effort and premise-guarded. Liveness may come from the ownership
    # marker alone while the pending record is absent and the live Data
    # directory does not exist yet (mid-swap the record rode the tree rename
    # away), so this log can run without a readable record or existing Data.
    # The shared file handler is delayed and never creates missing
    # directories, and a diagnostics line must never break the boot.
    try:
        _log.info(
            "portable boot heal: an updater may still be applying the "
            "staged update (state=%s); yielding before any repair.", state)
    except Exception:
        pass


def _wait_for_settle(app_dir: Path, record_path: Path) -> Tuple[float, str]:
    """Yield to a live updater until it settles; (seconds waited, reason).

    ``"settled"`` means neither the live record nor the per-copy ownership
    marker names a live updater and that state STAYED so for the hold
    window: the updater consumed the record (success), rewrote it to a dead
    state (a failed rollback), or finished its apply and removed its
    marker. ``"updater_died"`` means the recorded (or owner-named) temp copy
    opened for write on ``APPLY_DEAD_SAMPLES`` consecutive samples - the
    updater runs from that copy, so an openable copy means it is gone, and
    there is no hold because a dead updater runs no renames. ``"deadline"``
    means the cap expired with the copy still locked: a live-but-stuck
    updater that may resume its renames at any time, so the boot reports
    busy and repairs nothing. A boot that never saw a live signal answers
    ``(0.0, "")`` without waiting.
    """
    kind, _copy, state = _poll_update_state(app_dir, record_path)
    if kind == "inactive":
        return 0.0, ""
    if kind == "live":
        _log_live_yield(state)
    start = time.monotonic()
    settled_since = None
    dead_streak = 0
    while time.monotonic() - start < APPLY_LIVENESS_CAP_S:
        kind, temp_copy, _state = _poll_update_state(app_dir, record_path)
        if kind == "live" and temp_copy is not None and temp_copy.is_file():
            # The copy vanished between the record/owner read and the
            # probe: the updater ends by unlinking it right after consuming
            # the record, so this reads as its endgame, not as death - the
            # settle hold absorbs it.
            settled_since = None
            if _updater_process_alive(temp_copy):
                dead_streak = 0
            else:
                dead_streak += 1
                if dead_streak >= APPLY_DEAD_SAMPLES:
                    return time.monotonic() - start, "updater_died"
        else:
            dead_streak = 0
            if settled_since is None:
                settled_since = time.monotonic()
            elif time.monotonic() - settled_since >= APPLY_SETTLE_HOLD_S:
                return time.monotonic() - start, "settled"
        time.sleep(APPLY_SETTLE_POLL_S)
    return time.monotonic() - start, "deadline"


# A boot that arrives while an updater is mid-apply can, when the updater
# finishes first, end up running the OLD image over the NEW tree (this
# process started from the pre-swap directory). Handing off means the boot
# exits and lets the updated exe run instead - never a relaunch of the
# updater, never a re-offer of the record. The verdict is deliberately
# narrow; on any doubt it answers "plain boot", which is always safe:
# - the settle must say the updater finished (or died after finishing):
#   "deadline" means it may still hold renames in flight;
# - the live exe's version resource must equal the record's target - a
#   died-mid-swap updater leaves the OLD exe in place, and an old image over
#   an old tree just boots;
# - the running process itself must NOT already be that version (a user who
#   launched the new exe manually needs no handoff);
# - the Data repair must have reported no error - a boot that owes the user
#   a danger notice must not vanish into a spawn.
_HANDOFF_SETTLE_REASONS = ("settled", "updater_died")
# The live exe's version read is retried briefly: right after the swap the
# new image can still be settling (antivirus scan, lazy close of the old
# image's section), and one None would silently downgrade a good handoff to
# a plain boot.
HANDOFF_READ_ATTEMPTS = 4
HANDOFF_READ_RETRY_S = 0.25


def _read_live_version_with_retry(exe_path: Path) -> Optional[str]:
    """The exe's normalized four-part version resource, or None."""
    for attempt in range(HANDOFF_READ_ATTEMPTS):
        version = read_file_version(exe_path)
        if version is not None:
            return normalize_version(".".join(str(part) for part in version))
        if attempt < HANDOFF_READ_ATTEMPTS - 1:
            time.sleep(HANDOFF_READ_RETRY_S)
    return None


def _handoff_verdict(app_dir: Path, settle_reason: str,
                     target_version: Optional[str],
                     running_version: Optional[str],
                     data_error: str) -> Tuple[bool, bool]:
    """Whether this boot is an old image over the freshly swapped tree.

    Returns ``(handoff_required, version_read_failed)``. The version read is
    the one fallible fact: when it yields nothing after the retries the
    verdict refuses the handoff and flags it, so the caller can log the
    downgrade instead of failing silently.
    """
    if running_version is None or settle_reason not in _HANDOFF_SETTLE_REASONS:
        return False, False
    if data_error or not target_version:
        return False, False
    live = _read_live_version_with_retry(app_dir / APP_EXE_NAME)
    if live is None:
        return False, True
    if (live == normalize_version(target_version)
            and live != normalize_version(running_version)):
        return True, False
    return False, False


def _dead_state_record(record_path: Path) -> bool:
    """True when a readable record on disk is in a settled non-live state
    (the updater's failed-rollback record). Absent or unreadable is False."""
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(record, dict)
            and record.get("state") not in _LIVE_RECORD_STATES)


def _record_target_version(app_dir: Path,
                           record_path: Path) -> Optional[str]:
    """The staged update's target version, read BEFORE the wait runs.

    The wait can end with the record already gone (the updater consumed it
    on success, and mid-swap the record rides the tree renames), so the
    target the handoff verdict needs is captured up front from a live
    record - or from the per-copy ownership marker when the record is
    temporarily absent during the swap. A dead-state record cannot name a
    live update and is never trusted as a handoff target.
    """
    source = _live_offer(record_path, app_dir)
    if source is None:
        source = _read_update_owner(app_dir)
    if not isinstance(source, dict):
        return None
    target = source.get("target_version")
    if isinstance(target, str) and target.strip():
        return target
    return None


def heal_interrupted_update(app_dir,
                            running_version: Optional[str] = None,
                            launched_by_updater: bool = False) -> HealResult:
    """The one boot self-heal of an interrupted portable update, run BEFORE
    the app pre-creates its Data folder (an ensured empty dir would defeat
    the restore's rename) and UNDER the single-instance lock: a boot racing
    a live updater yields to it first (`_wait_for_settle`) instead of
    repairing under the swap.

    Two exact-path repairs, both idempotent:

    - the user's Data back: a failed swap can leave the store riding inside
      the backup sibling while the live folder has none. The rename moves
      the store itself; the backup tree is never deleted and never
      clobbered — a rename refuses when the destination already exists.
    - any leftover pending-update record consumed and its exact-named temp
      updater copy removed best-effort. The updater is never relaunched
      here: a boot runs no file swap the user has not just asked for, so a
      stale offer dies instead of re-offering in a loop — the next update
      check stages a fresh one.

    A layout that lost the whole app folder ("only the .old sibling
    remains") is not repairable from this process: the updater's
    unrestored-rollback message names that manual recovery — rename the
    backup back into place.

    With `running_version` (this process's own version) the heal also rules
    on the handoff: when the settled wait shows the updater applied the
    swap WHILE this boot waited, the disk now holds the target version and
    the running process is older, `HealResult.handoff_required` says this
    old-image boot should exit and let the updated exe run (main.py does
    the spawn). A `None` running version keeps the handoff inert.

    ``launched_by_updater`` marks the successor process the updater itself
    started with the readiness token: the updater still owns the record and
    its temp copy until readiness is confirmed, so this boot skips the wait,
    the record consumption/temp cleanup and the handoff. It still repairs a
    missing Data dir, which is a no-op after a completed swap.

    A wait cap that expires on a live updater returns ``updater_busy=True``
    and touches nothing: the updater still owns the swap and may resume, so
    no restore, record consumption, temp cleanup or marker removal happens.
    """
    app_dir = Path(app_dir)
    if not (app_dir / PORTABLE_MARKER_FILE).is_file():
        return HealResult()
    record_path = app_dir / PORTABLE_DATA_DIR_NAME / PENDING_UPDATE_FILE
    if launched_by_updater:
        if _backup_restore_unverified(app_dir):
            return HealResult(backup_unverified=True)
        data_restored, data_error = _restore_data_dir(app_dir)
        return HealResult(data_restored=data_restored, data_error=data_error)
    target_version = _record_target_version(app_dir, record_path)
    apply_wait_s, apply_settle_reason = _wait_for_settle(app_dir, record_path)
    if apply_settle_reason == "deadline":
        # The wait's cap bounds this boot's startup, not the updater: a
        # live-but-stuck updater still owns the swap and may resume its
        # renames at any moment. Touching Data or the record here would pull
        # the store, marker or temp copy out from under it, so report busy
        # and leave everything exactly as found for main() to exit.
        return HealResult(apply_wait_s=apply_wait_s,
                          apply_settle_reason="deadline",
                          updater_busy=True)
    if (apply_settle_reason == "" and target_version is not None
            and not _dead_state_record(record_path)):
        # A live record was present when the target was captured, then
        # finished and consumed itself before the first poll: the updater
        # settled between the two reads, so the handoff must see a settled
        # wait rather than a no-signal boot. A dead-state record still on
        # disk is the updater's failed rollback, not a completed update.
        apply_settle_reason = "settled"
    # The backup restore runs BEFORE stale-marker cleanup: the marker is one
    # of the two pieces of ownership provenance the restore demands. An
    # unverified backup is refused before any cleanup or record consumption
    # so both trees stay exactly as found.
    if _backup_restore_unverified(app_dir):
        return HealResult(backup_unverified=True,
                          apply_wait_s=apply_wait_s,
                          apply_settle_reason=apply_settle_reason)
    data_restored, data_error = _restore_data_dir(app_dir)
    # The updater settled (or is gone): a surviving ownership marker is
    # stale and would make every later boot wait again. Coordinate the
    # removal with marker publication (the updater holds the run lock from
    # before publishing its marker through its own cleanup) and recheck
    # liveness while holding that protection, so a new updater's marker is
    # never removed on a stale observation. A busy lock means a live run
    # owns the folder and its marker is left for that run / a later boot.
    # A failed restore keeps the marker: it may be the only provenance
    # tying the backup's Data to this copy, so the next boot can retry.
    if not data_error and update_owner_path(app_dir).is_file():
        try:
            with updater_run_lock(app_dir):
                if not live_update_owner(app_dir):
                    remove_update_owner(app_dir)
        except (UpdaterBusyError, OSError):
            pass
    record_consumed, temp_cleared = _consume_pending_record(app_dir)
    handoff_required, version_read_failed = _handoff_verdict(
        app_dir, apply_settle_reason, target_version, running_version,
        data_error)
    return HealResult(data_restored=data_restored, data_error=data_error,
                      record_consumed=record_consumed, temp_cleared=temp_cleared,
                      apply_wait_s=apply_wait_s,
                      apply_settle_reason=apply_settle_reason,
                      handoff_required=handoff_required,
                      version_read_failed=version_read_failed)


def _restore_data_dir(app_dir: Path) -> Tuple[bool, str]:
    """Move the backup sibling's Data into the live folder when it is absent
    and its provenance ties it to this installation."""
    data_dir = app_dir / PORTABLE_DATA_DIR_NAME
    if data_dir.is_dir():
        return False, ""
    backup_data = update_scratch_dirs(app_dir)[1] / PORTABLE_DATA_DIR_NAME
    if not backup_data.is_dir():
        return False, ""
    if not _backup_has_installation_provenance(app_dir, backup_data):
        return False, ""
    try:
        os.rename(backup_data, data_dir)
        return True, ""
    except OSError as e:
        return False, str(e)


def _consume_pending_record(app_dir: Path) -> Tuple[bool, bool]:
    """Remove a leftover record and the temp updater copy it names.

    The temp path only ever rides under the machine's temp dir (both
    writers put it there); the seatbelt keeps a corrupted or forged record
    from naming an arbitrary path for deletion.
    """
    record_path = app_dir / PORTABLE_DATA_DIR_NAME / PENDING_UPDATE_FILE
    if not record_path.is_file():
        return False, False
    temp_cleared = _clear_recorded_temp(record_path, app_dir)
    try:
        record_path.unlink()
        return True, temp_cleared
    except OSError:
        return False, temp_cleared


def _clear_recorded_temp(record_path: Path, app_dir: Path) -> bool:
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # An unreadable record is consumed all the same; without a name the
        # temp copy waits for the updater's own day-old sweep.
        return False
    temp_path = _contained_temp_copy(record, app_dir)
    if temp_path is None:
        return False
    try:
        temp_path.unlink()
        return True
    except OSError:
        return False

# --- the update handoff note --------------------------------------------------

# The app notes an intended update in Data just before it quits, and the next
# boot reads it. The updater reports refusals and failures and says nothing on
# success, so a swap that worked read exactly like a swap that never happened;
# only the new build's own boot can prove the target version is what now runs.
LAST_UPDATE_FILE = "last_update.json"

# How long a note naming a version OTHER than this boot's is trusted: an
# updater that failed leaves its note behind, and an hour is far past the
# updater's worst honest run (its liveness cap is 3 minutes, the pid wait 30
# seconds). Past that, the note is stale and removed silently.
LAST_UPDATE_STALE_S = 3600.0


def record_update_handoff(app_dir, from_version: str, to_version: str) -> None:
    """Note the intended update for the next boot to confirm.

    Raises OSError so the stager decides the severity: the app-side staging
    writes this best-effort (a confirmation nobody can report is worth less
    than refusing a good update).
    """
    path = Path(app_dir) / PORTABLE_DATA_DIR_NAME / LAST_UPDATE_FILE
    body = {"from": str(from_version), "to": str(to_version), "at": time.time()}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(body, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def update_handoff_path(app_dir) -> Path:
    """The note's exact path (the stager removes it when a refusal follows)."""
    return Path(app_dir) / PORTABLE_DATA_DIR_NAME / LAST_UPDATE_FILE


def take_update_announcement(app_dir, running_version: str,
                             now: Optional[float] = None) -> Optional[str]:
    """Consume the handoff note; return the version to announce, or None.

    Announced only when THIS process already runs the target version - that is
    the proof the swap landed and the app was relaunched from the new tree.
    Every other verdict removes the file silently: a boot at the source
    version means the update did not land (the updater's own dialog already
    said why) and a version that is neither end means the note is stale. The
    one note kept is a young one still at the source version: the updater may
    be staging behind this boot, and a boot that outlived it must not consume
    the confirmation the relaunch is about to earn.
    """
    path = update_handoff_path(app_dir)
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Invalid UTF-8 is a torn note, not a reason to abort the boot: remove
        # it so the next launch is not stuck on the same file.
        _remove_quiet(path)
        return None
    except OSError:
        return None
    try:
        body = json.loads(raw)
    except ValueError:
        # Unreadable, but it WAS read: a torn note can never become usable.
        _remove_quiet(path)
        return None
    if not isinstance(body, dict):
        _remove_quiet(path)
        return None
    stated = body.get("to")
    target = normalize_version(stated)
    running = normalize_version(running_version)
    source = normalize_version(body.get("from"))
    if target is not None and running is not None and target == running:
        _remove_quiet(path)
        return str(stated) if stated is not None else target
    if source is not None and running is not None and source == running:
        try:
            age = (now if now is not None else time.time()) - float(body.get("at"))
        except (TypeError, ValueError):
            age = LAST_UPDATE_STALE_S + 1.0
        if 0.0 <= age < LAST_UPDATE_STALE_S:
            return None
    _remove_quiet(path)
    return None


def _remove_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        # A note left behind is consumed by a later boot or overwritten by the
        # next handoff; it never changes a verdict.
        _log.debug("could not remove %s", path)


# --- the superseded backup ----------------------------------------------------

def _is_linked_path(path: Path) -> bool:
    """A symlink, junction or Windows reparse point - never walked as a tree."""
    path = Path(path)
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if is_junction is not None and is_junction():
            return True
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and attrs & reparse)


def write_retired_backup_marker(backup_dir, target_version) -> Path:
    """Write the updater's retirement proof inside the backup tree."""
    backup_dir = Path(backup_dir)
    if _is_linked_path(backup_dir):
        raise OSError(f"refusing to write a marker through linked folder {backup_dir}")
    marker_path = backup_dir / RETIRED_BACKUP_MARKER_NAME
    if _is_linked_path(marker_path):
        raise OSError(f"refusing to write a linked marker {marker_path}")
    payload = {
        "protocol": UPDATER_PROTOCOL_VERSION,
        "target_version": str(target_version),
    }
    body = json.dumps({key: _record_jsonable(payload.get(key))
                       for key in RETIRED_BACKUP_FIELDS},
                      ensure_ascii=False, indent=2)
    tmp = marker_path.with_name(marker_path.name + ".tmp")
    if _is_linked_path(tmp):
        raise OSError(f"refusing to write through linked marker temp {tmp}")
    try:
        tmp.write_text(body + "\n", encoding="utf-8")
        os.replace(tmp, marker_path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return marker_path


def clean_superseded_backup(app_dir, running_version: str) -> bool:
    """Delete the retired tree(s) a completed update left beside the app.

    The backup is a complete runnable copy (~115 MB of program files; its Data
    rides the live folder), and a stray one is not merely clutter: the
    updater treats any `.old` as "a previous run failed harder than it
    recovered" and refuses the next update. One successful boot is the whole
    rollback window, so after it the backup goes.

    Deliberately narrow - the marker is re-checked (a dev checkout or an
    installed copy can never delete into), a pending record means a swap is in
    flight, a backup whose exe reports THIS version is left alone, and a backup
    is deleted only with retirement provenance for THIS running version (the
    updater's marker inside the backup, or the live ownership marker while the
    successor confirms readiness). A backup missing its exe is resumed only
    when it still carries that durable retirement marker, so an interrupted
    deletion can finish while an unrelated folder stays untouched. A backup
    that still holds Data is never touched: a completed swap moved the store
    into the live tree, so Data there is not ours to delete. The `.old` chain
    is walked because running a backup by hand produces `.old.old`.
    """
    app_dir = Path(app_dir)
    if not (app_dir / PORTABLE_MARKER_FILE).is_file():
        return False
    if (app_dir / PORTABLE_DATA_DIR_NAME / PENDING_UPDATE_FILE).is_file():
        return False
    running = normalize_version(running_version)
    if running is None:
        return False
    removed = False
    for backup in _backup_chain(app_dir):
        if _is_linked_path(backup):
            continue
        if (backup / PORTABLE_DATA_DIR_NAME).exists():
            continue
        version = read_file_version(backup / APP_EXE_NAME)
        normalized = (normalize_version(".".join(str(part) for part in version))
                      if version is not None else None)
        if normalized == running:
            continue
        marker_valid = _backup_retired_marker_valid(backup, running)
        if normalized is None:
            # A partial earlier cleanup may already have removed the old exe:
            # the durable retirement marker still authorizes the retry.
            if not marker_valid:
                continue
        elif not _backup_is_retired_for(app_dir, backup, running):
            continue
        if not marker_valid:
            # Live ownership is transient; make the proof durable before
            # deleting anything so a partial removal can always resume.
            try:
                write_retired_backup_marker(backup, running)
            except OSError:
                continue
        if _remove_retired_backup(backup):
            removed = True
    return removed


def _backup_retired_marker_valid(backup: Path,
                                 running: Optional[str]) -> bool:
    """Whether `backup` carries the updater's durable proof for `running`."""
    if running is None:
        return False
    backup = Path(backup)
    if _is_linked_path(backup):
        return False
    marker_path = backup / RETIRED_BACKUP_MARKER_NAME
    if _is_linked_path(marker_path):
        return False
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(marker, dict):
        return False
    if marker.get("protocol") != UPDATER_PROTOCOL_VERSION:
        return False
    return normalize_version(marker.get("target_version")) == running


def _backup_is_retired_for(app_dir: Path, backup: Path,
                           running: Optional[str]) -> bool:
    """Whether this installation's completed update produced `backup`."""
    if running is None or _is_linked_path(backup):
        return False
    owner = _read_update_owner(app_dir)
    if (owner is not None
            and normalize_version(owner.get("target_version")) == running):
        return True
    return _backup_retired_marker_valid(backup, running)


def _backup_chain(app_dir: Path) -> List[Path]:
    """Every `.old` sibling of this folder, shallowest first."""
    parent, name = app_dir.parent, app_dir.name
    chain: List[Path] = []
    suffix = BACKUP_SUFFIX
    while len(chain) < 8:
        candidate = parent / f"{name}{suffix}"
        if _is_linked_path(candidate) or not candidate.is_dir():
            break
        chain.append(candidate)
        suffix += BACKUP_SUFFIX
    return chain


def _remove_retired_backup(backup: Path) -> bool:
    """Remove an authorized backup while keeping its proof until the rest of
    the tree is gone, so a partial removal resumes on the next boot."""
    backup = Path(backup)
    if _is_linked_path(backup):
        return False
    if (backup / PORTABLE_DATA_DIR_NAME).exists():
        return False
    marker = backup / RETIRED_BACKUP_MARKER_NAME
    if _is_linked_path(marker):
        return False
    try:
        marker_bytes = marker.read_bytes()
        entries = sorted(backup.iterdir(), key=lambda entry: entry.name)
    except OSError:
        return False
    for entry in entries:
        if entry.name == RETIRED_BACKUP_MARKER_NAME:
            continue
        if _is_linked_path(entry):
            if not _unlink_quiet(entry):
                return False
        elif entry.is_dir():
            if not _rmtree_quiet(entry):
                return False
        elif not _unlink_quiet(entry):
            return False
    try:
        marker.unlink()
    except OSError:
        try:
            os.chmod(marker, stat.S_IWRITE)
            marker.unlink()
        except OSError:
            return False
    try:
        backup.rmdir()
    except OSError:
        # Put the proof back so a later boot can retry an empty directory.
        try:
            marker.write_bytes(marker_bytes)
        except OSError:
            pass
        return False
    return True


def _unlink_quiet(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except OSError:
        try:
            os.chmod(path, stat.S_IWRITE)
            path.unlink()
            return True
        except OSError:
            return False


def _rmtree_quiet(path: Path) -> bool:
    """Remove a tree, tolerating the bundle's read-only files (the manifest)."""
    failed = []

    def force(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            failed.append(target)

    try:
        shutil.rmtree(path, onexc=force)
        return not failed
    except OSError:
        return False


# --- launching the app exe ----------------------------------------------------

# The PyInstaller 6.x bootloader reads PYINSTALLER_RESET_ENVIRONMENT (=1, then
# unsets it) and passes its state on via _PYI_* inheritance vars - confirmed
# against the v6.22.3 bootloader source. A stale _MEIPASS2 (v3-era) is kept on
# the strip list defensively. Without this, a relaunched app would read the
# UPDATER's extract directory as its _MEIPASS and resolve assets from temp.
# The recipe lives here because two launchers share it: the updater's
# relaunch (updater_main._launch) and the boot handoff (relaunch_app).
_STRIP_ENV_PREFIXES = ("_PYI_", "_MEI")
_RESET_ENVIRONMENT_VAR = "PYINSTALLER_RESET_ENVIRONMENT"


def sanitized_launch_env() -> dict:
    """This process's env without the PyInstaller inheritance vars or a
    stale updater readiness token (each launch carries its own if needed)."""
    env = {key: value for key, value in os.environ.items()
           if not any(key.startswith(prefix) for prefix in _STRIP_ENV_PREFIXES)}
    env.pop(UPDATE_READY_TOKEN_ENV, None)
    env[_RESET_ENVIRONMENT_VAR] = "1"
    return env


# The app exe a launcher starts must outlive its launcher and must not hold
# its console (a windowed tray app has none) or its process group -
# detachment is exactly what both flags are for (core/portable_update launches
# the updater copy with the same pair).
_LAUNCH_CREATIONFLAGS = (subprocess.DETACHED_PROCESS
                         | subprocess.CREATE_NEW_PROCESS_GROUP)


def relaunch_app(app_dir) -> subprocess.Popen:
    """Start the app exe in `app_dir`, detached and env-sanitized.

    The one process a boot spawns: the handoff's updated tree (main.py
    spawns it and exits). `app_dir` is passed in by the caller - the heal's
    argument, which is the pre-swap location the boot was launched from,
    not the running image's own path.
    """
    app_dir = Path(app_dir)
    return subprocess.Popen([str(app_dir / APP_EXE_NAME)], cwd=str(app_dir),
                            env=sanitized_launch_env(), close_fds=True,
                            creationflags=_LAUNCH_CREATIONFLAGS)


def sha256_file(path: os.PathLike) -> Optional[str]:
    """Lowercase hex sha256 of a file's bytes, or None on any read failure.

    The update zip's digest rides the release payload and the staged-update
    record; the updater re-verifies the file on disk against the record
    before trusting it with a swap.
    """
    hasher = hashlib.sha256()
    try:
        with open(os.fspath(path), 'rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                hasher.update(chunk)
    except OSError:
        return None
    return hasher.hexdigest()


# --- updater runtime guard ---------------------------------------------------

# The updater exe links nothing but the standard library: these names in
# sys.modules mean the app's Qt side (or the app itself) leaked into its
# process, and the run must fail loudly instead of silently depending on
# whatever a full PySide6 build would do.
BANNED_RUNTIME_MODULES = ("PySide6", "shiboken6", "PyQt6", "config", "themes")


def banned_runtime_modules(loaded: Optional[dict] = None) -> List[str]:
    """The banned names currently imported (caller passes sys.modules)."""
    if loaded is None:
        import sys
        loaded = sys.modules
    return [name for name in BANNED_RUNTIME_MODULES if name in loaded]
