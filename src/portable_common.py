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
import os
import tempfile
import unicodedata
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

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


def update_scratch_dirs(app_dir) -> Tuple[Path, Path]:
    """(staging, backup) siblings of `app_dir` the swap renames through."""
    app_dir = Path(app_dir)
    return (app_dir.parent / f"{app_dir.name}{STAGING_SUFFIX}",
            app_dir.parent / f"{app_dir.name}{BACKUP_SUFFIX}")

# The app's single-instance contention exit (src/main.py). The constant lives
# in this Qt-free leaf because the updater's launch-confirm window reads it,
# and the updater can never import the app's own config module. The value
# stays outside the updater's exit contract (0-4) so a code can never mean
# two things.
ALREADY_RUNNING_EXIT = 5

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
    parts = PurePosixPath(name).parts
    if any(part in ("", ".", "..") for part in parts):
        raise ZipEntryError(f"empty or .. segment in entry name: {name!r}")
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
UPDATER_EXE_NAME = "ShamsiTrayUpdater.exe"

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
    tmp.write_text(body + "\n", encoding="utf-8")
    os.replace(tmp, record_path)


def _record_jsonable(value):
    # The updater's in-memory record normalizes zip_path into a Path (the
    # reader's resolved form); the file every side writes is strings.
    return str(value) if isinstance(value, os.PathLike) else value


# --- boot self-heal -----------------------------------------------------------

@dataclass(frozen=True)
class HealResult:
    """What the boot self-heal did; the caller renders the user-facing part.

    ``data_error`` is the OSError text when the Data restore could not run —
    a danger notice case. No field here is "record re-offered": a leftover
    record is never re-offered at boot, by construction.
    """
    data_restored: bool = False
    data_error: str = ""
    record_consumed: bool = False
    temp_cleared: bool = False


def heal_interrupted_update(app_dir) -> HealResult:
    """The one boot self-heal of an interrupted portable update, run BEFORE
    the app pre-creates its Data folder (an ensured empty dir would defeat
    the restore's rename).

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
    """
    app_dir = Path(app_dir)
    if not (app_dir / PORTABLE_MARKER_FILE).is_file():
        return HealResult()
    data_restored, data_error = _restore_data_dir(app_dir)
    record_consumed, temp_cleared = _consume_pending_record(app_dir)
    return HealResult(data_restored=data_restored, data_error=data_error,
                      record_consumed=record_consumed, temp_cleared=temp_cleared)


def _restore_data_dir(app_dir: Path) -> Tuple[bool, str]:
    """Move the backup sibling's Data into the live folder when it is absent."""
    data_dir = app_dir / PORTABLE_DATA_DIR_NAME
    if data_dir.is_dir():
        return False, ""
    backup_data = update_scratch_dirs(app_dir)[1] / PORTABLE_DATA_DIR_NAME
    if not backup_data.is_dir():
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
    temp_cleared = _clear_recorded_temp(record_path)
    try:
        record_path.unlink()
        return True, temp_cleared
    except OSError:
        return False, temp_cleared


def _clear_recorded_temp(record_path: Path) -> bool:
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # An unreadable record is consumed all the same; without a name the
        # temp copy waits for the updater's own day-old sweep.
        return False
    temp = record.get("updater_temp_path") if isinstance(record, dict) else None
    if not (isinstance(temp, str) and temp.strip()):
        return False
    temp_path = Path(temp)
    if not temp_path.is_file():
        return False
    # TEMP env vars can carry an 8.3 spelling (..\RAYLAP~1\..\Temp), so one
    # process's gettempdir() string is another's different spelling of the
    # same dir and the string comparison would refuse a legitimate delete
    # (a frozen E2E observed exactly that). Resolve both sides to real paths
    # before the containment test: safety stays the same (the record's name
    # must still land inside the machine's tempdir) while spelling drift
    # stops hiding a live temp copy until its day-long sweep.
    if not temp_path.resolve().is_relative_to(
            Path(tempfile.gettempdir()).resolve()):
        return False
    try:
        temp_path.unlink()
        return True
    except OSError:
        return False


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
