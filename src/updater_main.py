"""
Standalone Portable Self-Updater (Qt-free by contract)
-----------------------------------------------------

The ShamsiTrayPortable zip ships a second, Qt-free executable: this module,
built as updater.exe. It carries no icon and no product name of its own: it
sits in the user's folder beside the app's exe, and a second product-badged
exe there read as a second app. Nobody launches this one by hand - the running
app downloads an update, stages it into Data, copies this exe into the
per-user shared temp folder, writes Data\\pending_update.json and launches the
copy while quitting. The updater then replaces the app folder on disk and
relaunches the new version - the running exe cannot replace its own image, but
a temp-side helper can.

It must never import PySide6, config or themes: portable_common's
banned-module self-check treats those names in sys.modules as a build
failure, so everything here rides the standard library and ctypes alone.

argv contract
    updater.exe <app_dir>
    Everything else comes from the required Data\\pending_update.json record:
    {protocol, state: staged|applying, target_version, zip_sha256, zip_path,
    updater_temp_path, attempts, pid}

Outcome codes (the process exit code, one full log line before any
MessageBox; the log location is the one `_log_path()` resolves, inside the
per-user shared temp folder):
    0  updated            - swap verified, new app relaunched; the record is
                            consumed and {app}.old is left for manual
                            rollback/cleanup (a running exe cannot delete
                            itself, so the previous tree stays)
    1  refused            - a pre-flight rule said no; nothing was moved
    2  failed, previous restored
    3  failed, rollback also failed - the run names the manual recovery:
                            rename {app_dir}.old back to {app_dir}
    4  banned modules     - app/Qt modules leaked into the updater process;
                            printed to stderr only, never a user dialog

No journal: filesystem state is truth. Every write is bounded so a crash
between steps leaves a diagnosable layout - at worst {app}.old plus the
staged record, which the next boot's self-heal
(portable_common.heal_interrupted_update, run by main) repairs or
consumes.
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import List, Optional, Tuple

import portable_common as pc

# The updater trusts NO import besides portable_common: these exit codes and
# constants are the whole protocol with the app build (commit 6's packaging).
UPDATED_EXIT = 0
REFUSED_EXIT = 1
FAILED_RESTORED_EXIT = 2
FAILED_UNRESTORED_EXIT = 3
BANNED_MODULES_EXIT = 4

_UPDATER_LOG_NAME = "ShamsiTrayUpdater.log"
_STAGING_SUFFIX = ".new"
_BACKUP_SUFFIX = ".old"

# The old process holds its exe image open; renames wait instead of failing on
# the last-moment teardown lag. Each wait is bounded - a wedged app refuses the
# run rather than hanging the updater. The window is ~3 s because the holder is
# usually not the app at all (a shell window sitting in the folder, an antivirus
# scan of the freshly extracted tree) and the run is detached, so patience
# costs nobody anything a visible wait would.
PARENT_EXIT_TIMEOUT_MS = 30_000
_RENAME_ATTEMPTS = 12
_RENAME_RETRY_DELAY_S = 0.25
# ERROR_ACCESS_DENIED / ERROR_SHARING_VIOLATION / ERROR_LOCK_VIOLATION:
# Windows reports a directory held open by a handle (File Explorer, a
# terminal) as access denied too, not only as sharing/lock violations.
_FOLDER_HOLD_WINERRORS = (5, 32, 33)
# What a blocked folder move reads as, and what to do about it. The raw OSError
# text (with its WinError number and paths) stays in the log: it told a user
# nothing.
_IN_USE_ADVICE = (
    "Close anything using that folder (File Explorer, a terminal, an archive "
    "tool, or an antivirus scan), then open ShamsiTray and check for updates "
    "again.")

# A relaunched tray app is proven when it writes the readiness file after its
# startup checks and tray show. Cold starts can take several seconds (first
# run and slow antivirus scans longer), so a 2 s window rolled back healthy
# updates; allow 30 s while still treating any exit as an immediate failure.
LAUNCH_CONFIRM_MS = 30_000
_LAUNCH_POLL_INTERVAL_S = 0.05
_TERMINATE_WAIT_S = 2.0

# Test seam: the one Popen the updater makes (relaunching the app).
_popen = subprocess.Popen

# (staging, backup) sibling suffixes: spelled once in portable_common; this
# module only crafts the tuple through pc.update_scratch_dirs.

_MP_ICON_INFO = 0x40
_MP_ICON_WARNING = 0x30
_MP_ICON_ERROR = 0x10
_MP_SETFOREGROUND = 0x00010000
_MP_TOPMOST = 0x00040000


class Refusal(Exception):
    """A pre-flight rule answered no. Nothing has been moved; the tree is
    exactly as the run found it."""


class _UnconfirmedContention(Exception):
    """The launched copy exited on instance-lock contention, so it never ran
    its startup checks. Another instance holds the lock; startup was not
    confirmed, so the update is left applied (never rolled back under a boot
    that may be using the tree) and reported as a refusal."""


class _UnconfirmedLaunch(Exception):
    """The launched copy neither confirmed readiness nor confirmed exit, so
    the applied tree stays in place instead of rolling back under a boot
    that may still be using it."""


class _SwapState:
    """Which forward-swap steps completed, for the reverse walk."""

    def __init__(self):
        self.moved_old = False
        self.moved_new = False
        self.moved_data = False


# --- reporting ----------------------------------------------------------------

def _log_path() -> Path:
    """The one log file this run appends to (tests redirect this seam)."""
    return pc.shared_temp_dir() / _UPDATER_LOG_NAME


def _log(message: str) -> None:
    """Append one timestamped line to the updater log; never fatal."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n"
    try:
        with open(_log_path(), "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def _message_box(text: str, icon: int) -> None:
    """The one Windows notice the run ends with. Best-effort."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.MessageBoxW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p,
                                       ctypes.c_wchar_p, ctypes.c_uint)
        user32.MessageBoxW.restype = ctypes.c_int
        user32.MessageBoxW(None, text, "ShamsiTray Updater",
                           icon | _MP_SETFOREGROUND | _MP_TOPMOST)
    except (AttributeError, OSError):
        pass


def _self_path() -> Optional[Path]:
    """This process's own executable, or None in an unfrozen run."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    return None


def _unlink_best_effort(path: Path) -> None:
    try:
        os.unlink(path)
        _log(f"removed {path}")
    except OSError as e:
        # A running image cannot be deleted on Windows (rename would work);
        # the copy is left for a later run's >= 1-day sweep.
        _log(f"could not remove {path} ({e}); leaving it for a later sweep")


# --- tree / record pre-flight -------------------------------------------------

def _paths_for(app_dir: Path) -> Tuple[Path, Path]:
    # The sibling names are spelled once in portable_common so the boot
    # self-heal and this updater can never drift apart.
    return pc.update_scratch_dirs(app_dir)


def _check_tree(app_dir: Path) -> None:
    """Stated identity of the folder the run was pointed at.

    The rules and their wording live in portable_common so the app-side
    stager refuses the same tree (and says the same thing) before it quits.
    """
    try:
        pc.check_update_tree(app_dir)
    except pc.UpdateTreeError as e:
        raise Refusal(str(e)) from None


def _read_record(app_dir: Path) -> Tuple[dict, Path]:
    """The staged-update record, validated against this protocol version."""
    record_path = app_dir / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE
    if not record_path.is_file():
        raise Refusal(f"no update is staged - {record_path.name} is missing")
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refusal(f"the update record is unreadable ({e})") from e
    if not isinstance(record, dict):
        raise Refusal("the update record is not an object")
    protocol = record.get("protocol")
    if protocol != pc.UPDATER_PROTOCOL_VERSION:
        raise Refusal(f"the update record uses protocol {protocol!r}; this "
                      f"updater speaks version {pc.UPDATER_PROTOCOL_VERSION}")
    state = record.get("state")
    if state == "failed":
        raise Refusal("a previous update attempt failed; recheck for "
                      "updates to stage and run it again")
    if state not in ("staged", "applying"):
        raise Refusal(f"the update record's state {state!r} is not a live state")

    target = pc.normalize_version(record.get("target_version"))
    if target is None:
        raise Refusal("the update record's target version is not a plain "
                      "numeric version")
    record["target_version"] = target

    sha = record.get("zip_sha256")
    if not isinstance(sha, str) or len(sha) != 64 or not sha.isascii() \
            or not sha.isalnum():
        raise Refusal("the update record's sha256 checksum is not a digest")
    record["zip_sha256"] = sha.lower()

    zip_path = record.get("zip_path")
    if not isinstance(zip_path, str) or not zip_path.strip():
        raise Refusal("the update record's zip_path is missing")
    resolved = Path(zip_path)
    if not resolved.is_absolute():
        resolved = app_dir / resolved
    record["zip_path"] = resolved

    pid = record.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise Refusal("the update record's pid is not a process id")
    temp_path = record.get("updater_temp_path")
    if not isinstance(temp_path, str) or not temp_path.strip():
        raise Refusal("the update record's updater_temp_path is missing")
    if pc.contained_temp_path(temp_path, app_dir) is None:
        raise Refusal("the update record's updater_temp_path is not this "
                      "copy's updater under the machine's temp folder - the "
                      "record is not trusted to name a copy outside it")
    attempts = record.get("attempts")
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 0:
        raise Refusal("the update record's attempts counter is invalid")
    return record, record_path


def _sweep_stale_updater_copy(record: dict, app_dir: Path) -> None:
    """Best-effort removal of a previous attempt's temp copy, aged >= 1 day.

    The record names the copy THIS attempt runs from (the app wrote a fresh
    one just before Popen), so our own image is never the candidate.
    """
    ours = _self_path()
    candidate = pc._contained_temp_copy(record, app_dir)
    if candidate is None:
        # Missing or outside the tempdir: neither ours to sweep nor a path
        # this process may delete.
        return
    if ours is not None and os.path.normcase(os.path.realpath(str(candidate))) \
            == os.path.normcase(os.path.realpath(str(ours))):
        return
    try:
        age_s = time.time() - candidate.stat().st_mtime
    except OSError:
        return
    if age_s >= 86400:
        _unlink_best_effort(candidate)


@contextmanager
def _verify_zip(record: dict):
    """Open the staged zip once, verify THAT handle's bytes, yield it open.

    Hashing the path and then reopening it would let another writer swap the
    file between verification and extraction; hashing and extracting the same
    open handle (kept open across both) closes that window.
    """
    zip_path: Path = record["zip_path"]
    try:
        handle = open(zip_path, "rb")
    except FileNotFoundError:
        raise Refusal(f"the staged update zip is missing: {zip_path}") from None
    except OSError as e:
        raise Refusal(f"the staged update zip could not be opened for its "
                      f"checksum ({e})") from e
    try:
        digest = hashlib.sha256()
        try:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        except OSError as e:
            raise Refusal(f"the staged update zip could not be read for its "
                          f"checksum ({e})") from e
        actual = digest.hexdigest()
        if actual != record["zip_sha256"]:
            raise Refusal(f"the staged update zip failed its sha256 verification "
                          f"(expected {record['zip_sha256'][:12]}..., got "
                          f"{actual[:12]}...) - the download is corrupt; check "
                          "for updates again to re-stage")
        try:
            handle.seek(0)
            zf = zipfile.ZipFile(handle)
        except (zipfile.BadZipFile, OSError) as e:
            raise Refusal(f"the staged update zip cannot be opened ({e})") from e
        try:
            yield zf
        finally:
            # ZipFile does not close a file object handed to it.
            try:
                zf.close()
            except OSError:
                pass
    finally:
        handle.close()


def _tree_size(path: Path) -> int:
    total = 0
    for dirpath, _dirs, filenames in os.walk(path):
        for name in filenames:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                pass
    return total


def _disk_free(path: Path) -> int:
    return shutil.disk_usage(path).free


def _verify_space(app_dir: Path, zf: zipfile.ZipFile) -> None:
    """Free bytes >= zip + the tree twice (staging copy + the swap's backup)."""
    try:
        zip_size = os.fstat(zf.fp.fileno()).st_size
    except (AttributeError, OSError, ValueError) as e:
        raise Refusal(f"the staged update zip could not be measured ({e})") from e
    needed = zip_size + 2 * _tree_size(app_dir)
    free = _disk_free(app_dir)
    if free < needed:
        raise Refusal(f"not enough free space for the update: {needed:,} B "
                      f"needed, {free:,} B free")


# --- staging ------------------------------------------------------------------

def _rmtree(path: Path) -> None:
    """rmtree tolerating read-only files (the manifest is shipped read-only)."""
    def _force(function, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE)
        except OSError:
            pass
        function(target)

    shutil.rmtree(path, onexc=_force)


def _file_version(path: Path) -> Optional[str]:
    """The exe's four-part dotted version, or None when it cannot be read."""
    parts = pc.read_file_version(path)
    if parts is None:
        return None
    return ".".join(str(n) for n in parts)


def _staged_relative_files(root: Path) -> set:
    """NFC/casefold keys of every FILE under `root`, relative paths."""
    keys = set()
    for dirpath, _dirs, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        for name in filenames:
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            keys.add(pc.nfc_key(rel))
    return keys


def _stage_new_tree(staging: Path, record: dict, app_dir: Path, zf) -> None:
    """Extract the verified zip into a fresh .new folder, then judge it.

    Swap-owned names (the marker, Data/**) never extract - the swap provides
    both itself from the old tree and the user's live store. Errors clean up
    only a staging folder this attempt created, never a pre-existing one.
    """
    created = False

    def refuse(reason: str):
        if created:
            _rmtree_best_effort(staging)
        raise Refusal(reason)

    try:
        if staging.exists():
            if not pc.staging_dir_is_owned(staging):
                # Never delete a folder the updater did not create: the
                # staging name is derived, so an unrelated folder may occupy
                # it. Refuse without touching anything.
                raise Refusal(
                    f"an unrelated folder already occupies the update staging "
                    f"path {staging} - move it out of the way, then try the "
                    f"update again")
            _rmtree(staging)
        staging.mkdir(parents=True)
        created = True
        (staging / pc.STAGING_MARKER_NAME).write_text(
            "ShamsiTray update staging\n", encoding="utf-8")

        names = [n for n in zf.namelist() if not n.endswith("/")]
        if len(names) > pc.MAX_ZIP_ENTRIES:
            refuse(f"the update bundle holds too many entries "
                   f"({len(names)} > {pc.MAX_ZIP_ENTRIES})")
        for name in names:
            try:
                pc.validate_zip_entry_name(name, root=staging)
            except pc.ZipEntryError as e:
                refuse(f"unsafe entry name in the update bundle: {e}")
        conflict = pc.find_path_conflicts(names)
        if conflict is not None:
            refuse(f"conflicting path in the update bundle: {conflict}")

        for name in names:
            if pc.zip_entry_is_swap_owned(name):
                continue
            target = staging.joinpath(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)

        manifest_path = staging / pc.MANIFEST_NAME
        try:
            manifest = pc.parse_manifest(
                manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, pc.ManifestError) as e:
            refuse(f"the bundle manifest is missing or invalid ({e}) - "
                   "the bundle cannot be trusted for an automatic swap")

        # The staged tree == the manifest, except the marker: the zip carries
        # it but the swap-owned rule skips extraction; the old tree's copy is
        # the one the swap certifies. The staging sentinel is our own and is
        # not part of the bundle.
        actual = _staged_relative_files(staging) | {pc.nfc_key(pc.PORTABLE_MARKER_FILE)}
        actual.discard(pc.nfc_key(pc.STAGING_MARKER_NAME))
        required = {pc.nfc_key(entry) for entry in manifest}
        if actual != required:
            refuse("the staged files do not match the bundle manifest")

        staged_version = _file_version(staging / pc.APP_EXE_NAME)
        if staged_version != record["target_version"]:
            refuse(f"the staged app version is {staged_version or 'unknown'}, "
                   f"not the target {record['target_version']}")

        if not (app_dir / pc.PORTABLE_MARKER_FILE).is_file():
            refuse("the old tree lost its portable marker - nothing to copy "
                   "into the new tree")
        # The replacement tree must resolve portable the moment it becomes
        # launchable under the live name. Copying the marker before publish
        # leaves the old tree's copy in place for rollback - never move it.
        try:
            shutil.copyfile(app_dir / pc.PORTABLE_MARKER_FILE,
                            staging / pc.PORTABLE_MARKER_FILE)
        except OSError as e:
            refuse(f"could not put {pc.PORTABLE_MARKER_FILE} into the staged "
                   f"tree ({e})")
    except Refusal:
        raise
    except (OSError, zipfile.BadZipFile) as e:
        if created:
            _rmtree_best_effort(staging)
        raise Refusal(f"staging the update failed ({e})") from e


def _rmtree_best_effort(staging: Path) -> None:
    try:
        if staging.exists():
            _rmtree(staging)
    except OSError:
        pass


# --- record writes ------------------------------------------------------------

def _record_path_for(app_dir: Path) -> Path:
    return app_dir / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE


def _write_record(record_path: Path, record: dict, state: str) -> None:
    """Record writes ride best-effort for good reason - by the end of a failed
    run the Data folder may sit inside a backup tree the user must restore
    by hand, and a write error there must not mask the recovery message. The
    shared writer (portable_common.write_pending_record) owns the fixed key
    order and the atomic replace; here a failure only logs.
    """
    payload = dict(record, state=state)
    try:
        pc.write_pending_record(record_path, payload)
        _log(f"update record -> state={state}")
    except OSError as e:
        _log(f"could not write the update record ({state}): {e}")


# --- waiting for the running app ---------------------------------------------

def _wait_pid_exit(pid: int, timeout_ms: int) -> None:
    """Block until the given process has terminated.

    OpenProcess failing means it already exited (or never existed on this
    machine - a stick carried across hosts). A waiting process that outlives
    the deadline raises. Bounded on purpose: a hung app refuses the update
    rather than hanging a windowless process forever.
    """
    if sys.platform != "win32":
        return
    import ctypes
    SYNCHRONIZE = 0x00100000
    WAIT_TIMEOUT = 0x00000102
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = (ctypes.c_uint, ctypes.c_long, ctypes.c_uint)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    kernel32.WaitForSingleObject.restype = ctypes.c_uint
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_long
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
    if not handle:
        return
    try:
        if kernel32.WaitForSingleObject(ctypes.c_void_p(handle),
                                        int(timeout_ms)) == WAIT_TIMEOUT:
            raise TimeoutError(f"process {pid}")
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


# --- the swap -----------------------------------------------------------------

def _rename(src: Path, dst: Path) -> None:
    """Directory rename with bounded patience.

    os.rename, never replace: the destination must not exist, so a stray
    folder can never be silently overwritten. Small retries ride over the
    last-moment handle teardown lag between the app's death and its image
    lock releasing (AV scanners love to hold a just-closed folder).
    """
    for attempt in range(1, _RENAME_ATTEMPTS + 1):
        try:
            os.rename(src, dst)
            return
        except OSError:
            if attempt == _RENAME_ATTEMPTS:
                raise
            time.sleep(_RENAME_RETRY_DELAY_S)


def _is_folder_hold_or_denial(error: BaseException) -> bool:
    """True when Windows refused the move possibly because the folder is held.

    os.rename reports a held directory as PermissionError with winerror 32/33
    (sharing/lock violation), or as winerror 5 (ERROR_ACCESS_DENIED) - the
    access-denied shape an open Explorer window produced. The errno-13 shape
    carries no winerror at all, the same pair the boot heal's liveness probe
    documents. All three are worded as possibly held or access denied rather
    than pretending to know which. The cause chain is walked because
    _swap_forward re-raises each step inside its own named OSError.
    """
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        winerror = getattr(current, "winerror", None)
        if winerror is not None:
            return winerror in _FOLDER_HOLD_WINERRORS
        if isinstance(current, PermissionError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _swap_forward(app_dir: Path, staging: Path, backup: Path,
                  state: _SwapState) -> None:
    """The transactional forward walk; each step names itself in its error.

    app -> {app}.old, then the staged .new tree (which already carries its own
    marker copy) -> app, and finally Data back from the backup into the live
    folder - the zip never carried it.
    """
    try:
        # 1. The old tree retires to the backup name (its Data rides along).
        _rename(app_dir, backup)
    except OSError as e:
        raise OSError(f"retiring the app folder to the backup tree: {e}") from e
    state.moved_old = True
    try:
        # 2. The staged tree takes the live name, marker already in place.
        _rename(staging, app_dir)
    except OSError as e:
        raise OSError(f"lifting the staged tree into place: {e}") from e
    state.moved_new = True
    # 3. The user's store moves into the new tree - last, so earlier
    #    failures leave it riding with the backup untouched.
    data = backup / pc.PORTABLE_DATA_DIR_NAME
    if data.is_dir():
        try:
            _rename(data, app_dir / pc.PORTABLE_DATA_DIR_NAME)
        except OSError as e:
            raise OSError(f"moving Data into the new tree: {e}") from e
        state.moved_data = True


def _rollback(swapping: _SwapState, backup: Path,
              app_dir: Path, cause: str,
              folder_blocked: bool = False) -> Tuple[int, str]:
    """Reverse every completed forward step; report the manual recovery when
    even the reversal fails.

    The forward walk moves the user's store into the live tree last, so a
    rollback may delete that tree or rename the backup back only once Data
    is safely back under the backup: removing the live tree while the store
    still sits inside it would delete the user's data.

    The report has to be truthful about how far the run got: a failure on the
    FIRST move leaves the folder exactly as it was, and telling the user the
    swap was "reversed" (or that the previous version is "back in place") for
    a run that moved nothing made a folder-in-use problem read as a failed
    swap. The technical cause keeps its place in the log either way.
    """
    touched = (swapping.moved_old or swapping.moved_new
               or swapping.moved_data)
    problems: List[str] = []
    data_evacuated = True
    if swapping.moved_new and (app_dir / pc.PORTABLE_DATA_DIR_NAME).exists():
        # The live tree is the new one, so before it can be deleted the
        # store must be back under the backup. That includes Data a racing
        # boot restored into the live tree while the forward walk was
        # paused - moved_data stays false then, yet the only store lives
        # inside the tree about to be removed. If the reverse rename cannot
        # put it under the backup, leave both trees in place.
        try:
            _rename(app_dir / pc.PORTABLE_DATA_DIR_NAME,
                    backup / pc.PORTABLE_DATA_DIR_NAME)
            swapping.moved_data = False
        except OSError as e:
            data_evacuated = False
            problems.append(
                f"Data could not be moved back under {backup.name} ({e}); it is "
                f"still inside {app_dir.name} and both folders were left in place")
    if data_evacuated:
        try:
            if swapping.moved_new:
                # The live tree is the staged NEW tree: no user data was ever
                # in it (swap-owned names never extract, and Data was just
                # moved back out), so removing it deletes nothing of the
                # user's.
                _rmtree(app_dir)
                swapping.moved_new = False
        except OSError as e:
            problems.append(f"could not remove the failed new tree inside "
                            f"{app_dir} ({e})")
        try:
            if swapping.moved_old:
                _rename(backup, app_dir)
                swapping.moved_old = False
        except OSError as e:
            problems.append(f"the previous version could not be moved back from "
                            f"{backup} ({e})")

    if problems:
        if data_evacuated:
            recovery = (f"manual recovery: sort out the leftovers named above, "
                        f"then rename {backup} back to {app_dir}, and start "
                        f"ShamsiTray")
        else:
            recovery = (f"manual recovery: move "
                        f"{app_dir / pc.PORTABLE_DATA_DIR_NAME} into {backup}, "
                        f"move the failed new tree out of {app_dir}, rename "
                        f"{backup} back to {app_dir}, and start ShamsiTray")
        reason = [f"The update failed and could not restore the previous "
                  f"version automatically: {cause}."] + problems + [recovery]
        _log("ROLLBACK FAILED:\n    " + "\n    ".join(reason))
        return FAILED_UNRESTORED_EXIT, "\n\n".join(reason)

    if not touched:
        # Nothing was ever moved, so there is nothing to restore: the folder is
        # untouched and the report says exactly that.
        _log(f"nothing had been moved - the update was not applied: {cause}")
        reason = (f"The update was not applied: "
                  f"{_failure_phrase(cause, folder_blocked)}."
                  f"\n\nNothing was moved - {app_dir} is exactly as it was, and "
                  f"your current version still runs.")
        if folder_blocked:
            reason += "\n\n" + _IN_USE_ADVICE
        return FAILED_RESTORED_EXIT, reason

    _log(f"reversed the swap after a failure: {cause}")
    return FAILED_RESTORED_EXIT, (
        f"The update failed: {_failure_phrase(cause, folder_blocked)}\n\n"
        f"The previous version is back in place and ShamsiTray was not "
        f"changed. {_IN_USE_ADVICE if folder_blocked else 'Check for updates again later.'}")


def _failure_phrase(cause: str, folder_blocked: bool) -> str:
    """How the report names the cause; a blocked folder reads as possibly held."""
    if folder_blocked:
        return ("Windows refused to move the app folder - another program may "
                "have the app folder open (File Explorer, terminal, archive "
                "tool, or an antivirus scan), or Windows denied access")
    return cause


# --- postconditions and launch ------------------------------------------------

def _postconditions(app_dir: Path, record: dict, had_data: bool,
                    had_settings: bool) -> Optional[str]:
    """The live tree must prove itself BEFORE anything is launched."""
    problems = []
    live_version = _file_version(app_dir / pc.APP_EXE_NAME)
    if live_version != record["target_version"]:
        problems.append(f"the live app's version is "
                        f"{live_version or 'unknown'}, not "
                        f"{record['target_version']}")
    if not (app_dir / pc.PORTABLE_MARKER_FILE).is_file():
        problems.append("the portable marker is missing from the new tree")
    if not (app_dir / pc.STAGING_MARKER_NAME).is_file():
        problems.append("the staged tree's ownership marker is missing")
    if had_data and not (app_dir / pc.PORTABLE_DATA_DIR_NAME).is_dir():
        problems.append("the Data folder is missing from the new tree")
    if had_settings and not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                             / "settings.json").is_file():
        problems.append("settings.json did not survive the swap")
    if problems:
        return "; ".join(problems)
    return None


def _launch(app_dir: Path, token: str) -> Tuple[Optional[subprocess.Popen], Optional[str]]:
    """Start the new tree's exe with its readiness token; (process, reason)."""
    exe = app_dir / pc.APP_EXE_NAME
    env = pc.sanitized_launch_env()
    env[pc.UPDATE_READY_TOKEN_ENV] = token
    try:
        proc = _popen([str(exe)], cwd=str(app_dir), env=env, close_fds=True)
    except OSError as e:
        return None, f"the updated app could not be started ({e})"
    return proc, None


def _terminate_launched(proc: subprocess.Popen) -> bool:
    """Stop a launched boot that failed to confirm readiness; True only once
    its exit is confirmed. Terminate, then kill, each followed by a bounded
    wait: an unconfirmed exit must never hand the tree to a rollback."""
    def _exited() -> bool:
        try:
            return proc.poll() is not None
        except Exception:
            return False

    for stop in ("terminate", "kill"):
        stopper = getattr(proc, stop, None)
        if stopper is not None:
            try:
                stopper()
            except Exception:
                pass
        try:
            if proc.wait(timeout=_TERMINATE_WAIT_S) is not None or _exited():
                return True
        except Exception:
            pass
        if _exited():
            return True
    return _exited()


def _remove_ready_file(token: str) -> None:
    try:
        pc.update_ready_path(token).unlink()
    except (OSError, ValueError):
        pass


def _confirm_seconds() -> str:
    """The confirm window as the user-facing notice words it (never 0)."""
    return f"{LAUNCH_CONFIRM_MS / 1000:g}"


def _launch_confirmed(proc: subprocess.Popen, token: str) -> Optional[str]:
    """None = a boot that stands; else the failure reason.

    The one verdict that stands: the launched boot wrote the readiness file
    after its startup checks (assets, fonts, settings, tray show). Process
    survival alone is NOT success - a tray boot stuck waiting or about to
    fail its checks would otherwise let the updater commit an update that
    never started. ``ALREADY_RUNNING_EXIT`` is NOT readiness either: the
    child never ran its startup checks because another instance holds the
    lock. A manual boot arriving once the updater owns the folder yields
    before taking that lock (``await_update_ready``), so contention here is
    reported as unconfirmed - the caller leaves the tree applied and never
    rolls back under a live instance. A readiness failure with no contender
    terminates the launched process best-effort before the caller rolls the
    swap back.

    Readiness is judged by the signal's own monotonic stamp against the
    launch deadline, not by when a poll observed it or by the loop clock
    sampled before the read: a timely signal first seen after a slow poll
    still counts, and a late signal read while the old clock still looked
    early does not. Both deadline forms are derived from one start sample so
    a gap between clock reads cannot extend the window, and a poll that is
    about to terminate at the deadline re-reads the signal once more so a
    timely write landing between its readiness read and deadline sample is
    still accepted.
    """
    start_ns = time.monotonic_ns()
    deadline_ns = start_ns + LAUNCH_CONFIRM_MS * 1_000_000
    try:
        while True:
            rc = proc.poll()
            if rc is not None:
                if rc == pc.ALREADY_RUNNING_EXIT:
                    raise _UnconfirmedContention(
                        "another ShamsiTray instance already holds the "
                        "instance lock, so the updated startup was not "
                        "confirmed - the update was left applied; close the "
                        "running instance and start ShamsiTray again")
                # Including rc 0: a tray app has no business quitting seconds
                # after boot, so an instant clean exit is an instant crash.
                return (f"the updated app exited within the first "
                        f"{_confirm_seconds()} seconds (code {rc})")
            ready_at_ns = pc.update_ready_signal_time_ns(token)
            if ready_at_ns is not None and ready_at_ns <= deadline_ns:
                _log("launched copy confirmed startup readiness")
                return None
            if time.monotonic_ns() >= deadline_ns:
                ready_at_ns = pc.update_ready_signal_time_ns(token)
                if ready_at_ns is not None and ready_at_ns <= deadline_ns:
                    _log("launched copy confirmed startup readiness")
                    return None
                if _terminate_launched(proc):
                    return (f"the updated app did not confirm it finished "
                            f"starting within the first "
                            f"{_confirm_seconds()} seconds")
                raise _UnconfirmedLaunch(
                    "the updated app did not confirm it finished starting "
                    f"within the first {_confirm_seconds()} seconds and could "
                    "not be confirmed exited - the update was left applied; "
                    "close ShamsiTray and start it again")
            time.sleep(_LAUNCH_POLL_INTERVAL_S)
    finally:
        _remove_ready_file(token)


# --- outcome plumbing ---------------------------------------------------------

def _finish_success(app_dir: Path, record: dict) -> Tuple[int, str]:
    _unlink_best_effort(_record_path_for(app_dir))
    temp_copy = pc._contained_temp_copy(record, app_dir)
    if temp_copy is not None:
        _unlink_best_effort(temp_copy)
    # The payload is shared by release filename under the temp dir, so another
    # portable copy staging the same release still owns it; only this run's
    # record and temp updater copy are ours to remove.
    _log(f"updated; previous version kept at "
         f"{_paths_for(app_dir)[1]} for manual rollback")
    return UPDATED_EXIT, ""


def _update(app_dir: Path) -> Tuple[int, str]:
    """The whole run against one app folder; raises Refusal pre-swap."""
    try:
        with pc.updater_run_lock(app_dir):
            return _update_under_lock(app_dir)
    except pc.UpdaterBusyError as e:
        raise Refusal(str(e)) from None


def _update_under_lock(app_dir: Path) -> Tuple[int, str]:
    _check_tree(app_dir)
    record, record_path = _read_record(app_dir)
    staging, backup = _paths_for(app_dir)
    _log(f"update run: app_dir={app_dir} staging={staging.name} "
         f"target=v{record['target_version']} state={record['state']}")
    try:
        # The per-copy ownership marker lives BESIDE the app folder so the
        # swap's tree renames never carry it away; a racing boot checks it
        # while the record is temporarily absent mid-swap.
        pc.write_update_owner(app_dir, record["updater_temp_path"],
                              record["target_version"])
    except OSError as e:
        raise Refusal(f"could not record updater ownership beside {app_dir} "
                      f"({e}) - nothing was changed") from e
    try:
        return _apply_update(app_dir, record, record_path, staging, backup)
    finally:
        if not pc.remove_update_owner(app_dir):
            _log(f"could not remove the updater ownership marker beside {app_dir}")


def _apply_update(app_dir: Path, record: dict, record_path: Path,
                  staging: Path, backup: Path) -> Tuple[int, str]:
    """The staged apply itself, under a visible ownership marker."""
    _sweep_stale_updater_copy(record, app_dir)
    with _verify_zip(record) as zf:
        _verify_space(app_dir, zf)
        _stage_new_tree(staging, record, app_dir, zf)

    _write_record(record_path, record, "applying")

    had_data = (app_dir / pc.PORTABLE_DATA_DIR_NAME).is_dir()
    had_settings = (app_dir / pc.PORTABLE_DATA_DIR_NAME
                    / "settings.json").is_file()

    try:
        _wait_pid_exit(record["pid"], PARENT_EXIT_TIMEOUT_MS)
    except TimeoutError:
        # Nothing was touched: remove this attempt's extracted staging tree
        # (it is ours alone - never the live tree or .old) and put the staged
        # record back so the staged state stays truthful (the next boot does
        # not re-offer it - close the app and check for updates again).
        _rmtree_best_effort(staging)
        _write_record(record_path, record, "staged")
        raise Refusal(
            f"the running ShamsiTray did not exit within "
            f"{PARENT_EXIT_TIMEOUT_MS // 1000} seconds - the update was not "
            "attempted and nothing changed; close the app and check for "
            "updates again")

    swapping = _SwapState()

    def fail(code: int, reason: str) -> Tuple[int, str]:
        """Every post-staging failure: the staged tree never outlives the run.

        A refused swap used to leave the extracted tree (the whole bundle,
        ~115 MB) sitting beside the app folder until some later attempt wiped
        it. Nothing needs it - the zip is the source of truth and the next
        attempt re-extracts - so a failed run cleans up after itself. Best
        effort: the report must never be masked by a cleanup error.
        """
        if staging.exists():
            _rmtree_best_effort(staging)
            if staging.exists():
                _log(f"could not remove the staging tree {staging}")
        _write_record(record_path, record, "failed")
        return code, reason

    try:
        _swap_forward(app_dir, staging, backup, swapping)
    except OSError as e:
        code, reason = _rollback(swapping, backup, app_dir, str(e),
                                 folder_blocked=_is_folder_hold_or_denial(e))
        return fail(code, reason)

    post_failure = _postconditions(app_dir, record, had_data, had_settings)
    if post_failure is not None:
        _log(f"POSTCONDITION FAILURE: {post_failure}")
        code, reason = _rollback(swapping, backup, app_dir,
                                 f"the swapped-in tree failed its own checks "
                                 f"({post_failure})")
        return fail(code, reason)

    # The staged tree is proven and live: drop the staging sentinel so the
    # published app folder carries no updater bookkeeping.
    _unlink_best_effort(app_dir / pc.STAGING_MARKER_NAME)

    token = pc.new_update_token()
    proc, launch_failure = _launch(app_dir, token)
    if launch_failure is not None:
        code, reason = _rollback(swapping, backup, app_dir,
                                 launch_failure)
        return fail(code, reason)
    try:
        boot_failure = _launch_confirmed(proc, token)
    except (_UnconfirmedContention, _UnconfirmedLaunch) as e:
        # Another boot may own the tree, or the launched child may still be
        # alive using it; never roll back under it. Mark the record dead so
        # no later boot waits on this updater, and leave the applied tree
        # for the next boot's heal to consume.
        _log(str(e))
        _write_record(record_path, record, "failed")
        return REFUSED_EXIT, str(e)
    if boot_failure is not None:
        _log(boot_failure)
        code, reason = _rollback(swapping, backup, app_dir,
                                 boot_failure)
        return fail(code, reason)

    # The launched copy confirmed readiness, so the retired tree is final.
    # Mark it as this installation's own before the ownership marker goes away
    # in finally: a later boot may delete it only with that proof, while a
    # failure here leaves the backup in place for the user to keep or move.
    try:
        pc.write_retired_backup_marker(backup, record["target_version"])
    except OSError as e:
        _log(f"could not mark the retired backup {backup} ({e}); it will be "
             "kept beside the app")

    return _finish_success(app_dir, record)


def run(argv: Optional[List[str]] = None) -> int:
    """The process entry point. Returns the outcome exit code.

    ``--self-check`` is the packaging step's smoke test: the banned-module
    verdict above, the platform here, nothing that opens a dialog a build
    step cannot click.
    """
    argv = list(sys.argv if argv is None else argv)
    banned = pc.banned_runtime_modules(sys.modules)
    if banned:
        # stderr only: a build accident, not a user-facing state - and a
        # windowed build's stderr goes to the build console, never onto a
        # user's screen.
        print(f"ShamsiTray updater: app/Qt modules leaked into the updater "
              f"process: {', '.join(banned)}", file=sys.stderr)
        _log(f"BANNED MODULES: {', '.join(banned)}")
        return BANNED_MODULES_EXIT

    if argv[1:2] == ["--self-check"]:
        if sys.platform != "win32":
            print(f"ShamsiTray updater: Windows is required, this host is "
                  f"{sys.platform}", file=sys.stderr)
            _log("self-check: refused, not a Windows host")
            return REFUSED_EXIT
        print(f"ShamsiTray updater self-check OK "
              f"(protocol {pc.UPDATER_PROTOCOL_VERSION})")
        _log("self-check: ok")
        return 0

    if sys.platform != "win32":
        _message_box("This updater runs on Windows only.", _MP_ICON_ERROR)
        return REFUSED_EXIT

    try:
        if len(argv) != 2:
            raise Refusal("usage: updater.exe <app folder>")
        code, reason = _update(Path(argv[1]))
    except Refusal as refusal:
        code, reason = REFUSED_EXIT, str(refusal)
        _log(f"REFUSED: {reason}")
    except Exception:  # E/F/W lint set: a windowed process must not die silently
        import traceback
        traceback_text = traceback.format_exc()
        _log(f"UNEXPECTED ERROR:\n{traceback_text}")
        code, reason = REFUSED_EXIT, ("unexpected updater error - nothing "
                                      "may have been changed; see "
                                      f"{_log_path()}")

    if code == UPDATED_EXIT:
        _log("outcome: updated")
        return code
    _log(f"outcome: exit {code}")
    # Log is already on disk - a report the user can quote beats the box.
    _message_box(reason, _MP_ICON_WARNING if code == REFUSED_EXIT
                 else _MP_ICON_ERROR if code in (FAILED_RESTORED_EXIT,
                                                 FAILED_UNRESTORED_EXIT)
                 else _MP_ICON_ERROR)
    if (self_path := _self_path()) is not None:
        # The temp copy dies with the run: best-effort unlink (a running
        # image resists deletion on Windows; the >=1-day sweep catches it).
        _unlink_best_effort(self_path)
    return code


if __name__ == "__main__":
    sys.exit(run())
