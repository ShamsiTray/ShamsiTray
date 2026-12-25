"""
Portable Update (the app side)
------------------------------

The staging/launch half of the portable update story. The controller hands
this module the release facts the download already verified (zip path, target
version, trusted release sha256); module owns every step whose failure must
leave the app running:

- the temp copy of the bundled updater: ONE deterministic name per app folder
  in the shared temp dir, so two portable copies never stage over each other's
  copy (or let a stale record delete the other copy's running image) while the
  next attempt on the same copy overwrites its own orphan - no cleanup ever
  works by pattern, and a failure here refuses the apply;
- the pending-update record (Data/pending_update.json), written through the
  shared portable_common writer so the standalone updater's reader cannot
  drift from what the app stages;
- the detached launch of that updater copy.

Any refusal keeps the app alive: the caller surfaces ``PortableApplyError``,
the record and the temp copy are cleaned by their own exact paths only, and
the updater's own machinery (verify/swap/rollback, src/updater_main.py) never
sees a half-staged state. The app quits only after launch was accepted; from
then on the record and the updater own the rest of the story.
"""
import logging
import os
import shutil
import stat
import subprocess
from pathlib import Path

import portable_common as pc

logger = logging.getLogger(__name__)

# The temp copy's one deterministic per-folder name lives in portable_common
# (`updater_copy_path`), so the stager, the boot heal and the standalone
# updater agree on which file a record may name.
def temp_copy_path(app_dir) -> Path:
    """The one deterministic updater copy staged for `app_dir`."""
    return pc.updater_copy_path(app_dir)


# The updater must outlive the quitting app and must not hold this process's
# console (a windowed tray app has none) or its process group - detachment is
# exactly what both flags are for.
_LAUNCH_CREATIONFLAGS = (subprocess.DETACHED_PROCESS
                         | subprocess.CREATE_NEW_PROCESS_GROUP)


class PortableApplyError(Exception):
    """A refusal to stage the portable update.

    ``user_message`` is the Persian sentence the user is shown and never
    carries a path or an English diagnostic; the exception's own text stays the
    technical fact (paths, errno text) so the log can say what actually failed.
    """

    def __init__(self, user_message: str, technical: str = ""):
        super().__init__(technical or user_message)
        self.user_message = user_message
        self.technical = technical or user_message


def _launch(argv: list) -> subprocess.Popen:
    """Call-through seam for tests (the one Popen the app side makes)."""
    # Launch from outside the app tree: on Windows a process's current
    # directory stays locked against rename, and the updater must be able to
    # rename app_dir once the tray exits. The sanitized env keeps this frozen
    # app's PyInstaller state from leaking into the onefile updater.
    return subprocess.Popen(argv, creationflags=_LAUNCH_CREATIONFLAGS,
                            cwd=pc.shared_temp_dir(),
                            env=pc.sanitized_launch_env())


def _destination_state(path: Path):
    try:
        st = path.stat()
        return (st.st_size, st.st_mtime_ns, getattr(st, "st_ino", 0))
    except OSError:
        return None


def _clean_staged_copy(path: Path, before) -> None:
    """Remove a temp copy this attempt created or modified; leave an untouched
    pre-existing copy (e.g. a still-running update) alone."""
    after = _destination_state(path)
    if before is not None and after == before:
        return
    _unlink_quiet(path)


def stage_and_launch(app_dir, zip_path, target_version: str,
                     expected_sha256: str, from_version: str = "") -> None:
    """Stage the pending-update record and launch the updater on `app_dir`.

    The zip must match the release digest the update check offered - the
    trusted identity of the download, compared before anything is staged and
    recorded in the pending record so the updater re-verifies the same value.
    Returns only after the launch was accepted; the caller then quits and the
    updater owns the swap. Raises ``PortableApplyError`` on any refusal, in
    which case the app stays running with no record and no temp copy left
    behind (clean ups ride this call's own exact paths).

    ``from_version`` (this running build) writes the handoff note the next
    boot turns into a success confirmation; without it the note is skipped and
    the update simply applies silently.
    """
    app_dir, zip_path = Path(app_dir), Path(zip_path)
    app_root = app_dir.resolve()
    try:
        temp_root = pc.shared_temp_dir().resolve()
    except OSError as e:
        raise PortableApplyError(
            "پوشه موقت سیستم پیدا نشد. بروزرسانی آغاز نشد.",
            f"the machine's temp folder could not be resolved: {e}") from e
    if temp_root.is_relative_to(app_root):
        raise PortableApplyError(
            "پوشه موقت سیستم داخل پوشه برنامه است؛ بروزرسانی ممکن نیست.",
            f"the machine's temp folder ({temp_root}) is inside the app "
            f"folder ({app_root}); the updater would run from inside the "
            "tree it has to rename, so the update cannot be applied")
    # Run the updater's own read-only tree preflight NOW, while this app is
    # still alive to report the refusal: a missing marker, a missing exe or
    # a leftover .old backup would otherwise fail only after the user's app
    # had already quit.
    try:
        pc.check_update_tree(app_dir)
    except pc.UpdateTreeError as e:
        raise PortableApplyError(e.user_message, str(e)) from None
    expected = str(expected_sha256 or "").strip().lower()
    if not expected:
        raise PortableApplyError(
            "اطلاعات بررسی بروزرسانی ناقص است. لطفاً دوباره بروزرسانی را "
            "بررسی کنید.",
            "the release sha256 digest is missing; the update cannot be "
            "verified")
    digest = pc.sha256_file(zip_path)
    if digest is None:
        raise PortableApplyError(
            "فایل بروزرسانی خوانده نشد. لطفاً دوباره دانلود کنید.",
            f"the downloaded update zip is unreadable: {zip_path}")
    if digest != expected:
        raise PortableApplyError(
            "فایل بروزرسانی با نسخه منتشر شده مطابقت ندارد. لطفاً دوباره "
            "دانلود کنید.",
            f"the downloaded update zip does not match the release digest "
            f"(expected {expected[:12]}..., got {digest[:12]}...): {zip_path}")
    updater_src = app_dir / pc.UPDATER_EXE_NAME
    if not updater_src.is_file():
        raise PortableApplyError(
            "این نسخه قابلیت بروزرسانی ندارد. نسخه پرتابل را دوباره دریافت کنید.",
            f"{pc.UPDATER_EXE_NAME} is missing from this copy's folder; the "
            "update cannot be applied from a tree that is not a portable "
            "bundle")
    temp_path = temp_copy_path(app_dir)
    before = _destination_state(temp_path)
    copied = False
    try:
        shutil.copy2(updater_src, temp_path)
        copied = True
        # The boot heal probes liveness by write-opening this copy, and
        # copy2 preserves a read-only source attribute: a read-only staged
        # copy would read as a RUNNING image for the whole cap. The copy
        # the stager owns is always writable.
        os.chmod(temp_path, stat.S_IWRITE)
    except OSError as e:
        if copied:
            _unlink_quiet(temp_path)
        else:
            _clean_staged_copy(temp_path, before)
        raise PortableApplyError(
            "بروزرسانی آغاز نشد. ممکن است نسخه دیگری از برنامه در حال اجرا باشد.",
            f"could not stage the updater copy at {temp_path} (is another "
            f"copy still running?): {e}")
    record = {
        "protocol": pc.UPDATER_PROTOCOL_VERSION,
        "state": "staged",
        "target_version": target_version,
        "zip_sha256": expected,
        "zip_path": str(zip_path),
        "updater_temp_path": str(temp_path),
        "attempts": 0,
        "pid": os.getpid(),
    }
    record_path = (app_dir / pc.PORTABLE_DATA_DIR_NAME
                   / pc.PENDING_UPDATE_FILE)
    try:
        pc.write_pending_record(record_path, record)
    except OSError as e:
        _unlink_quiet(temp_path)
        raise PortableApplyError(
            "بروزرسانی آغاز نشد. لطفاً دوباره تلاش کنید.",
            f"could not write the pending-update record at {record_path}: "
            f"{e}")
    # The next boot's confirmation, best-effort: the updater is silent on
    # success, and a note that cannot be written must not refuse an update
    # that is otherwise ready to run.
    note_path = pc.update_handoff_path(app_dir)
    if from_version:
        try:
            pc.record_update_handoff(app_dir, from_version, target_version)
        except OSError as e:
            logger.warning("Could not record the update handoff at %s (%s); "
                           "the update still applies.", note_path, e)
    try:
        _launch([str(temp_path), str(app_dir)])
    except OSError as e:
        _unlink_quiet(record_path)
        _unlink_quiet(temp_path)
        _unlink_quiet(note_path)
        raise PortableApplyError(
            "اجرای بروزرسان ممکن نشد. لطفاً دوباره تلاش کنید.",
            f"could not launch the updater: {e}")
    logger.info(
        "Portable update to %s staged: %s -> %s (updater copy %s)",
        target_version, zip_path, record_path, temp_path)


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        # The temp copy disappears on the next attempt (deterministic name);
        # a stranding record is consumed at the next boot. Neither is fatal.
        logger.warning("Could not remove %s during the apply cleanup.", path)
