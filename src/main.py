"""
Main Application Entry Point
-----------------------------

This module contains the primary entry point that initializes and runs the
ShamsiTray application. It sets up the application instance, handles asset
verification, loads necessary resources like fonts, and launches the system
tray icon controller.
"""
import ctypes
import os
import sys

from PySide6.QtCore import QLockFile, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from config import APP_CONFIG
from portable_common import (ALREADY_RUNNING_EXIT, HANDOFF_FAILED_EXIT,
                             PORTABLE_DATA_DIR_NAME, UPDATE_READY_TOKEN_ENV,
                             await_update_ready, clean_superseded_backup,
                             heal_interrupted_update, live_update_owner,
                             record_boot_failure, relaunch_app,
                             signal_update_ready, take_update_announcement,
                             update_scratch_dirs, valid_update_token)
from utils.asset_loader import verify_assets, load_fonts
from utils.date_utils import to_persian_digits
from utils.json_settings import JsonSettings
from utils.logger import install_qt_message_handler, setup_logging
from utils.settings_migration import migrate_from_registry
from utils.stylesheet_guard import install_stylesheet_guard
from core.app_controller import SystemTrayIcon
from core.update_checker import (clear_applied_installer,
                                 discard_pending_installer, is_newer_version,
                                 pending_installer_matches)
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.windows.tutorial_window import TutorialWindow

logger = setup_logging(__name__)
# The Qt-free heal module cannot import utils.logger (that imports config),
# so its wait-start diagnostics ride the shared handlers from here.
setup_logging("portable_common")

def _handoff_failure_notice() -> None:
    """A native message box: no QApplication exists yet at handoff time."""
    try:
        ctypes.windll.user32.MessageBoxW(
            None, "بروزرسانی اعمال شد. لطفا برنامه را دوباره اجرا کنید.",
            APP_CONFIG.APP_NAME, 0x00000040)  # MB_ICONINFORMATION
    except Exception:
        # The handoff failure path must never break the exit itself; the
        # log line beside it carries the same fact.
        pass


def _uninstall_marker_signature(marker) -> str:
    """Identity of one uninstall marker file, or ``""`` when unreadable."""
    try:
        info = marker.stat()
    except OSError:
        return ""
    return (f"{info.st_ino}:{info.st_mtime_ns}:"
            f"{info.st_ctime_ns}:{info.st_size}")


def _reset_has_pending_writes(settings) -> bool:
    """Whether any retained-data reset write is still only in memory."""
    return any(settings.has_pending_write(key) for key in (
        APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY,
        APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
        APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY,
        APP_CONFIG.UNINSTALLED_MARKER_HANDLED_SETTING_KEY,
    ))


def _version_changed(recorded: str, running: str) -> bool:
    """Whether two version strings name two different releases.

    Not a string comparison: the running version can be padded to four parts
    while the recorded one carries three (a tag spells "1.4.23", an exe
    resource "1.4.23.0"), and announcing a change that did not happen is worse
    than staying quiet. Two versions the numeric compare cannot read are
    treated as unchanged for the same reason - the notice is a claim.
    """
    if recorded == running:
        return False
    return is_newer_version(recorded, running) or is_newer_version(running, recorded)


# The frozen payload's smoke test, run by the release workflow against the
# installed tree and the extracted portable tree. A probe, not a boot: it
# verifies the shipped assets and fonts, creates the data dir, reads the
# settings store, and exits. No lock (a probe must never contend with a
# running instance), no boot heal (a probe must never repair), no tray - a CI
# runner has no notification area, and the payload is what this judges. It is
# also dialog-free on purpose: nothing on a runner could dismiss a modal, so
# the exit code is the whole report. For a portable copy the created Data dir
# is the proof the tree resolved as the portable flavor.
SELF_CHECK_FLAG = "--self-check"


def _interrupted_portable_update_layout() -> bool:
    """Whether a portable boot still owes Data a restore from the backup.

    ``--self-check`` is a smoke probe and must never repair or pre-create the
    data dir: when the live Data folder is absent but the backup sibling holds
    one, creating Data would make the next real boot skip the restore and
    leave the user's store stranded inside a backup the cleanup may retire.
    """
    app_dir = APP_CONFIG.APP_DIR
    if not (APP_CONFIG.IS_PORTABLE_BUILD and app_dir):
        return False
    if (app_dir / PORTABLE_DATA_DIR_NAME).is_dir():
        return False
    backup_data = update_scratch_dirs(app_dir)[1] / PORTABLE_DATA_DIR_NAME
    return backup_data.is_dir()


def _run_self_check() -> int:
    """Verify the shipped payload; returns the process exit code."""
    install_qt_message_handler()
    if _interrupted_portable_update_layout():
        record_boot_failure(
            "Self-check refused: a portable Data restore is pending from the "
            "backup sibling; the probe must not create Data.")
        return 1
    # The data dir comes FIRST: the rotating file handler opens lazily on the
    # first record, so a probe that logged before creating Data wrote a
    # FileNotFoundError traceback into every packaged run - and the exit code
    # was still right, which is exactly why it went unnoticed.
    if not APP_CONFIG.ensure_user_data_dirs():
        logger.error("Self-check failed: cannot create %s",
                     APP_CONFIG.USER_DATA_DIR)
        return 1
    logger.info("Self-check: %s v%s (%s flavor), app dir %s",
                APP_CONFIG.APP_NAME, APP_CONFIG.APP_VERSION,
                "portable" if APP_CONFIG.IS_PORTABLE_BUILD else "installed",
                APP_CONFIG.APP_DIR)
    try:
        verify_assets()
        load_fonts()
    except (FileNotFoundError, RuntimeError, OSError) as e:
        logger.error("Self-check failed: %s", e)
        return 1
    # A store that could not be read is a broken install, not a first run.
    settings = JsonSettings()
    if settings.read_only or settings.recovery_backup:
        logger.error("Self-check failed: the settings store is unreadable.")
        return 1
    logger.info("Self-check passed.")
    return 0


def _ensure_qapp(app):
    """Build the one QApplication on first need.

    QApplication is constructed only after the lock and the boot heal; the
    early handoff may exit without ever creating one (its failure notice is
    native). Branches that need a themed notice ask for it here.
    """
    if app is not None:
        return app
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    # One seam for the styling churn, installed before any widget exists so
    # every surface is covered: Qt re-parses and re-polishes on every
    # ``setStyleSheet``, even for the sheet the widget already carries, and
    # the app re-applies identical sheets per window open (a calendar open
    # measured 179 calls, all identical). See utils.stylesheet_guard.
    install_stylesheet_guard()
    return app


def _log_portable_fallback_reason() -> None:
    reason = getattr(APP_CONFIG, "PORTABLE_FALLBACK_REASON", "")
    if reason:
        logger.warning(reason)


def _manual_recovery_notice_args(app_dir):
    """The failed Data-restore notice: names the actual backup sibling and,
    when something already stands at Data, tells the user to move it aside
    without deleting it before restoring the backup's Data. Built before
    any replacement Data folder exists so the wording matches the disk."""
    _, backup = update_scratch_dirs(app_dir)
    live_data = app_dir / PORTABLE_DATA_DIR_NAME
    detail = "بروزرسانی وسط جابجایی پوشه داده ها نیمه کاره قطع شده است. "
    if live_data.exists():
        detail += (f"برنامه را ببندید، مسیر {PORTABLE_DATA_DIR_NAME} فعلی را "
                   f"بدون حذف کردن کنار بگذارید، سپس پوشه "
                   f"{PORTABLE_DATA_DIR_NAME} را از داخل {backup} کنار فایل "
                   f"های برنامه منتقل کنید.")
    else:
        detail += (f"برای بازیابی دستی، پوشه {PORTABLE_DATA_DIR_NAME} را از "
                   f"داخل {backup} کنار فایل های برنامه منتقل کنید.")
    return ("بروزرسانی", f"داده های شما در پوشه {backup} است.",
            {"detail": detail, "danger": True,
             "glyph": APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION})


def _manual_recovery_notice(app_dir) -> None:
    title, message, kwargs = _manual_recovery_notice_args(app_dir)
    ConfirmDialog.notify(None, title, message, **kwargs)


def _unverified_backup_notice_args(app_dir):
    """The refused-restore notice: a backup sibling's Data cannot be tied to
    this copy, so both trees stay untouched and the operator must identify
    the right store before moving anything. A live Data path already occupying
    the destination must be moved aside without deleting it first."""
    _, backup = update_scratch_dirs(app_dir)
    live_data = app_dir / PORTABLE_DATA_DIR_NAME
    detail = (f"یک پوشه {PORTABLE_DATA_DIR_NAME} در {backup} وجود دارد، اما "
              "معلوم نیست به همین نسخه از برنامه تعلق داشته باشد. برای "
              "جلوگیری از بازیابی اشتباه، هیچ تغییری در پوشه برنامه و پوشه "
              "پشتیبان داده نشد. ")
    if live_data.exists():
        detail += (f"برنامه را ببندید، پوشه {PORTABLE_DATA_DIR_NAME} فعلی را "
                   "بدون حذف کردن کنار بگذارید، سپس محتویات پوشه پشتیبان را "
                   "بررسی کنید و فقط اگر مربوط به همین نسخه است، پوشه "
                   f"{PORTABLE_DATA_DIR_NAME} آن را به پوشه برنامه منتقل "
                   "کنید.")
    else:
        detail += ("برنامه را ببندید، محتویات پوشه پشتیبان را بررسی کنید و "
                   "فقط اگر مربوط به همین نسخه است، پوشه "
                   f"{PORTABLE_DATA_DIR_NAME} آن را به پوشه برنامه منتقل "
                   "کنید.")
    return ("بازیابی داده ها", "پوشه پشتیبان قابل تأیید نیست.",
            {"detail": detail, "danger": True,
             "glyph": APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION})


def _unverified_backup_notice(app_dir) -> None:
    title, message, kwargs = _unverified_backup_notice_args(app_dir)
    ConfirmDialog.notify(None, title, message, **kwargs)


def main():
    """Initialize and run the ShamsiTray application."""

    # The payload probe (see SELF_CHECK_FLAG) runs before the lock and the
    # boot heal: it must never contend with a running instance, and it must
    # never repair an interrupted update it did not diagnose. A live
    # QApplication is built first for the asset/font checks.
    if SELF_CHECK_FLAG in sys.argv:
        _ensure_qapp(None)
        sys.exit(_run_self_check())

    # Single-instance guard, acquired BEFORE QApplication construction and
    # any user-state work - including the portable boot self-heal below.
    # Without it, the installer's auto-run plus a manual launch produce two
    # tray icons racing on the same settings and events files; with it, a
    # boot racing a live updater's swap cannot heal under that swap
    # (contention skips the heal entirely - the instance holding the lock
    # either has healthy data or ran its own heal at its own boot). For an
    # installed copy the lock file lives inside the user-data dir, so that
    # dir must exist first; for a portable copy the lock lives in the
    # machine's temp dir, so taking it pre-creates nothing the heal needs to
    # observe absent. The lock must also cover the one-time registry->JSON
    # migration, and auto-heals when a crashed process leaves it behind
    # (QLockFile tests staleness itself).
    if not APP_CONFIG.IS_PORTABLE_BUILD:
        APP_CONFIG.ensure_user_data_dirs()
    ready_token = valid_update_token(
        os.environ.get(UPDATE_READY_TOKEN_ENV))
    manual_portable = (ready_token is None
                       and APP_CONFIG.IS_PORTABLE_BUILD
                       and APP_CONFIG.APP_DIR)
    if manual_portable:
        # A manual launch must not take the successor's lock while an updater
        # owns the swap/launch-confirm window (the updater's own child would
        # exit on contention before running a check). It yields until the
        # updater removes its ownership marker, without creating Data or
        # logging; busy means the cap expired with the updater still alive.
        if await_update_ready(APP_CONFIG.APP_DIR):
            sys.exit(1)
    app = None
    lock = QLockFile(str(APP_CONFIG.instance_lock_path()))
    # The lock guards the app for its whole runtime, so it must never expire by
    # age: Qt documents that a resource protected indefinitely should always
    # call setStaleLockTime(0). Zero only turns the timestamp expiry off - a
    # lock whose owner is gone is still detected and healed through the pid
    # check, so a crashed instance does not block the next launch.
    lock.setStaleLockTime(0)
    while True:
        if not lock.tryLock(0):
            if lock.error() != QLockFile.LockError.LockFailedError:
                # A lock failure other than contention has a cause of its own: an
                # unwritable temp/data dir (PermissionError) or a full disk
                # (UnknownError) fails the lock with no other instance around, and
                # reporting that as "already running" while exiting 0 would make
                # the launch look fine while nothing actually started. For a
                # portable copy the interrupted-update repair still runs first:
                # the lock's failure says nothing about Data, and the repair must
                # run before any log write can pre-create the dirs it needs
                # absent (the repair itself never logs). The dirs are created
                # after the repair so the log gets a sink.
                heal = None
                if APP_CONFIG.IS_PORTABLE_BUILD and APP_CONFIG.APP_DIR:
                    if ready_token is not None:
                        heal = heal_interrupted_update(
                            APP_CONFIG.APP_DIR,
                            running_version=APP_CONFIG.APP_VERSION,
                            launched_by_updater=True)
                    else:
                        heal = heal_interrupted_update(APP_CONFIG.APP_DIR)
                if heal is not None and heal.updater_busy:
                    # The updater still owns the mid-swap tree; leave every file
                    # untouched and exit without creating Data.
                    sys.exit(1)
                if heal is not None and heal.backup_unverified:
                    # A backup sibling exists without ownership evidence:
                    # leave both trees untouched instead of adopting a store
                    # that may belong to another copy.
                    record_boot_failure(
                        "portable boot heal: backup Data left untouched "
                        "(no ownership evidence tied to this copy).")
                    if ready_token is None:
                        app = _ensure_qapp(app)
                        _unverified_backup_notice(APP_CONFIG.APP_DIR)
                    sys.exit(1)
                if heal is not None and heal.data_error:
                    # Leave Data absent so a later boot can retry the restore.
                    # The danger notice names the actual backup sibling and the
                    # manual move; raw OSError text stays out of the dialog, and
                    # an updater-launched copy shows nothing so no modal blocks
                    # its launch-confirm window. The rotating log lives inside
                    # Data, so the temp-side sink keeps the failure diagnosable
                    # without pre-creating the absent folder.
                    record_boot_failure(
                        f"portable boot heal: Data restore failed: "
                        f"{heal.data_error}")
                    if ready_token is None:
                        app = _ensure_qapp(app)
                        _manual_recovery_notice(APP_CONFIG.APP_DIR)
                    sys.exit(1)
                APP_CONFIG.ensure_user_data_dirs()
                _log_portable_fallback_reason()
                logger.error(f"Cannot acquire the single-instance lock ({lock.error().name}); exiting.")
                if ready_token is None:
                    app = _ensure_qapp(app)
                    ConfirmDialog.notify(
                        None, "خطای اجرا",
                        "برنامه نتوانست قفل اجرا را ایجاد کند. دسترسی به پوشه داده‌ها را بررسی کنید.",
                        glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION,
                        danger=True)
                sys.exit(1)
            logger.warning("Another ShamsiTray instance is already running; exiting.")
            if ready_token is not None:
                # The updater's launch-confirm reads this code as "another
                # instance already runs the updated tree"; a modal notice would
                # only hold the process alive past that window.
                sys.exit(ALREADY_RUNNING_EXIT)
            app = _ensure_qapp(app)
            ConfirmDialog.notify(None, "اجرای برنامه",
                                 "یک نسخه دیگر از برنامه در حال اجرا است.",
                                 glyph=APP_CONFIG.FAS.FA_CIRCLE_INFO)
            # A distinct code, not 0: the portable updater's launch-confirm
            # window reads ANY exit as a crashed boot and would roll back a
            # good update - this one means "another instance already runs the
            # updated tree" there.
            sys.exit(ALREADY_RUNNING_EXIT)
        # The updater may have published its ownership marker between the
        # pre-lock wait and taking the lock; holding the lock through its
        # launch-confirm window would starve the updater's own child. Yield
        # again, then retry the lock once it settles.
        if manual_portable and live_update_owner(APP_CONFIG.APP_DIR):
            lock.unlock()
            if await_update_ready(APP_CONFIG.APP_DIR):
                sys.exit(1)
            continue
        break

    launched_by_updater = ready_token is not None
    pending_notices = []

    def show_notice(title, message, **kwargs):
        # A boot launched by the updater must reach its ready signal before
        # any modal notice blocks the event loop; notices show right after.
        if launched_by_updater:
            pending_notices.append((title, message, kwargs))
        else:
            ConfirmDialog.notify(None, title, message, **kwargs)

    # The portable boot self-heal, now under the lock: the interrupted-update
    # repair only observes the user's store ABSENT, so no data-dir
    # pre-creation may happen ahead of it - the logger's file handler is
    # delayed (delay=True) precisely so neither its import-time build nor a
    # first record can create the dirs first, and the lock-failure paths
    # above order their own writes the same way. Inside the repair, a record
    # the updater may still be acting on makes the boot WAIT for it to settle
    # (heal_interrupted_update) instead of repairing under a live swap. A
    # busy or failed-restore verdict exits before the ensure below, leaving
    # Data absent for the next boot; a clean heal has repaired the store, so
    # pre-creating the dirs is just what every boot already did.
    heal = None
    if APP_CONFIG.IS_PORTABLE_BUILD and APP_CONFIG.APP_DIR:
        if launched_by_updater:
            heal = heal_interrupted_update(
                APP_CONFIG.APP_DIR,
                running_version=APP_CONFIG.APP_VERSION,
                launched_by_updater=True)
        else:
            heal = heal_interrupted_update(
                APP_CONFIG.APP_DIR,
                running_version=APP_CONFIG.APP_VERSION)
    if heal is not None and heal.updater_busy:
        # The settle cap expired with the updater still live: it still owns
        # the mid-swap tree and may resume at any moment. Exit nonzero without
        # restoring, consuming, logging into or creating Data so the swap
        # is not disturbed; the next launch retries the heal.
        sys.exit(1)
    if heal is not None and heal.backup_unverified:
        # A backup sibling exists without ownership evidence: leave both
        # trees untouched and exit before ensure can create a replacement
        # Data folder. A manual launch tells the operator to identify the
        # right store; an updater-launched boot exits without a signal or a
        # modal notice.
        record_boot_failure(
            "portable boot heal: backup Data left untouched "
            "(no ownership evidence tied to this copy).")
        if not launched_by_updater:
            app = _ensure_qapp(app)
            _unverified_backup_notice(APP_CONFIG.APP_DIR)
        sys.exit(1)
    if heal is not None and heal.handoff_required:
        # This boot healed AFTER the updater's swap: the tree on disk holds
        # the target version and this process is still the old image. Hand
        # the boot over - release the lock, spawn the updated exe, exit.
        # The spawned exe runs its own (no-op) heal and takes the lock back.
        if heal.apply_wait_s > 0:
            logger.info("portable boot heal: waited %.1fs for the updater to "
                        "settle (reason=%s).", heal.apply_wait_s,
                        heal.apply_settle_reason)
        logger.info("portable boot heal: the staged update is live on disk "
                    "while this process is the old image; handing off.")
        lock.unlock()
        try:
            relaunch_app(APP_CONFIG.APP_DIR)
        except OSError as e:
            logger.error("portable handoff: relaunching the updated app "
                         "failed (%s).", e)
            _handoff_failure_notice()
            sys.exit(HANDOFF_FAILED_EXIT)
        # The updated tree takes the boot from here; this process is done.
        return 0
    if heal is not None and heal.data_error:
        # Stop before ensure_user_data_dirs can create a replacement Data
        # folder over the absent one: leaving Data absent lets a later boot
        # retry the restore. A manual launch reports the manual recovery
        # path (its wording is built before any replacement folder exists);
        # an updater-launched boot exits without signaling readiness so the
        # updater rolls the apply back and the notice stays unshown. The
        # rotating log lives inside Data, so the temp-side sink is the only
        # place the OSError text can be recorded without creating it.
        record_boot_failure(
            f"portable boot heal: Data restore failed: {heal.data_error}")
        if not launched_by_updater:
            app = _ensure_qapp(app)
            _manual_recovery_notice(APP_CONFIG.APP_DIR)
        sys.exit(1)
    APP_CONFIG.ensure_user_data_dirs()
    if heal is not None:
        # The waited boot is the diagnosable case ("the app took a while to
        # start"): the seconds and the verdict go to the log even when the
        # settle ended without a repair to report.
        if heal.apply_wait_s > 0:
            logger.info("portable boot heal: waited %.1fs for the updater to "
                        "settle (reason=%s).", heal.apply_wait_s,
                        heal.apply_settle_reason)
        if heal.record_consumed or heal.data_restored:
            logger.info("portable boot heal: %s", heal)
        if heal.data_restored:
            logger.info("portable boot heal: Data restored from the backup sibling.")
        if heal.version_read_failed:
            # Diagnostics AFTER the ensure: a handoff verdict that could not
            # read the updated exe's version refused it, and the boot
            # proceeds as plain - the user should find that in the log.
            logger.warning("portable boot heal: the updated exe's version "
                           "could not be read; no handoff was attempted.")
    _log_portable_fallback_reason()

    # Route Qt's own diagnostics into the rotating log and drop the two
    # known-benign internals warnings (QSslSocket teardown, QSS font resolve)
    # that kept popping up as stderr noise after normal operations.
    install_qt_message_handler()

    logger.info(f"Starting {APP_CONFIG.APP_NAME} v{APP_CONFIG.APP_VERSION} "
                f"({'portable' if APP_CONFIG.IS_PORTABLE_BUILD else 'installed'} flavor)")

    app = _ensure_qapp(app)

    try:
        verify_assets()
    except FileNotFoundError as e:
        ConfirmDialog.notify(None, "خطای فایل‌های برنامه", str(e),
                             danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION)
        sys.exit(1)

    if sys.platform == 'win32':
        try:
            # Stable AppUserModelID: Microsoft's AppUserModelID guidance says the
            # version segment is only for apps that must coexist as separate
            # taskbar entities, and should be omitted otherwise so an upgrade
            # keeps the same identity (pinning, jump lists). A version-qualified
            # ID here reset taskbar identity on every release.
            myappid = f"{APP_CONFIG.COMPANY_NAME}.{APP_CONFIG.APP_NAME}"
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
            logger.debug("Windows AppUserModelID set successfully")
        except Exception as e:
            logger.warning(f"Failed to set Windows AppUserModelID: {e}")

    try:
        load_fonts()
    except (RuntimeError, FileNotFoundError) as e:
        ConfirmDialog.notify(None, "خطای فونت", str(e),
                             danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION)
        sys.exit(1)

    # Give every widget a concrete default font. Without this, widgets that
    # never get an explicit font inherit one with pointSize -1, and Qt emits
    # "QFont::setPointSize: Point size <= 0 (-1)" while re-resolving fonts
    # under Windows fractional DPI scaling (e.g. 125%).
    app.setFont(QFont(APP_CONFIG.FONT_FAMILY, 10))

    if not QSystemTrayIcon.isSystemTrayAvailable():
        ConfirmDialog.notify(None, "خطا", "ناحیه اعلان (System Tray) در این سیستم پیدا نشد.",
                             danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION)
        sys.exit(1)

    settings = JsonSettings()
    migrate_from_registry(settings)

    # An unreadable store is not a first run: the preferences are gone, and the
    # user should know rather than wonder later why their choices reverted. The
    # file itself is normally kept (as <name>.corrupt) so nothing is thrown
    # away; when it could not be kept aside it is still in place and the store
    # refuses to write over it, which the user has to hear about too - otherwise
    # the settings they change in this run look saved and are gone at exit.
    if settings.recovery_backup:
        if settings.read_only:
            show_notice(
                "خطا در ذخیره تنظیمات",
                "فایل تنظیمات قابل خواندن نیست و امکان تهیه نسخه پشتیبان از آن وجود ندارد.",
                detail="برای جلوگیری از آسیب به فایل اصلی، ذخیره تنظیمات در این اجرای برنامه "
                       "غیرفعال شده است. تغییراتی که اکنون در تنظیمات ایجاد می‌کنید، پس از بستن "
                       "برنامه از بین خواهند رفت.",
                danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION)
            logger.warning("Settings are read-only: the unreadable store could not be kept aside, "
                           "so no preference change will be saved this session.")
        else:
            show_notice(
                "بازنشانی تنظیمات",
                "فایل تنظیمات خوانده نشد و تنظیمات به حالت پیش‌فرض بازگشت.",
                detail=f"فایل قبلی با نام «{settings.recovery_backup}» در پوشه داده‌های برنامه نگه داشته شد.",
                glyph=APP_CONFIG.FAS.FA_CIRCLE_INFO)
            logger.warning(f"Settings were reset; the unreadable store is at {settings.recovery_backup!r}.")

    # User-facing half of the portable boot self-heal (the repair itself ran
    # before ensure_user_data_dirs, above). The .old backup is never deleted
    # and never renamed by the app - its fate stays with the user.
    if heal is not None and heal.data_restored:
        _, backup = update_scratch_dirs(APP_CONFIG.APP_DIR)
        show_notice(
            "بروزرسانی", "داده های شما بازیابی شد.",
            detail=f"پوشه {backup} نسخه قبلی برنامه را نگه می دارد؛ "
                   f"بعد از بررسی می توانید حذفش کنید.",
            glyph=APP_CONFIG.FAS.FA_CIRCLE_INFO)

    tray_icon = SystemTrayIcon(settings=settings,
                              launched_by_updater=launched_by_updater)
    tray_icon.show()
    logger.info("System tray icon initialized")
    if ready_token is not None:
        if signal_update_ready(ready_token):
            logger.info("Signaled updater readiness.")
        else:
            logger.warning("Could not signal updater readiness.")
    for title, message, kwargs in pending_notices:
        ConfirmDialog.notify(None, title, message, **kwargs)

    # The uninstaller leaves this marker when the user keeps their data. The
    # next installation is a fresh start for update bookkeeping: seed the
    # baseline and forget any pending installer, so retained data neither
    # announces an update the old copy never ran nor lets a stale pending
    # pair claim one. The marker's signature is persisted with the reset, so
    # a later boot retries removing the same marker without discarding
    # installer state the user recorded after the reset. The marker stays
    # until every reset write has reached the disk, so a failed flush cannot
    # let the next boot read old bookkeeping without the marker to correct it.
    # An unreadable signature cannot identify the marker for a later retry,
    # so it defers all marker work - reset included, plus the generic version
    # notice and baseline write that would otherwise overwrite the baseline
    # the marker must seed - to a boot that can read it instead of recording
    # an empty identity.
    uninstalled_marker = (APP_CONFIG.USER_DATA_DIR
                          / APP_CONFIG.UNINSTALLED_MARKER_NAME)
    marker_deferred = False
    if uninstalled_marker.is_file():
        marker_signature = _uninstall_marker_signature(uninstalled_marker)
        if not marker_signature:
            marker_deferred = True
            logger.warning("Could not read the uninstall marker at %s; "
                           "keeping it and its update bookkeeping for a "
                           "later boot.", uninstalled_marker)
        else:
            handled_signature = str(settings.value(
                APP_CONFIG.UNINSTALLED_MARKER_HANDLED_SETTING_KEY, "") or "")
            if handled_signature != marker_signature:
                settings.setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY,
                                  APP_CONFIG.APP_VERSION)
                discard_pending_installer(settings)
                settings.setValue(
                    APP_CONFIG.UNINSTALLED_MARKER_HANDLED_SETTING_KEY,
                    marker_signature)
                logger.info("Retained data from an uninstalled copy: seeded "
                            "update baseline %s.", APP_CONFIG.APP_VERSION)
            else:
                logger.info("Retrying removal of the already-processed "
                            "uninstall marker.")
            if _reset_has_pending_writes(settings):
                logger.warning("Keeping the uninstall marker at %s: "
                               "retained-data reset writes are still pending.",
                               uninstalled_marker)
            else:
                try:
                    uninstalled_marker.unlink()
                except OSError as e:
                    logger.warning("Could not remove the uninstall marker "
                                   "at %s: %s", uninstalled_marker, e)

    # A portable update's own boot. The handoff note was written before the
    # previous copy quit, and only a boot already running the note's target
    # version may announce it - that IS the swap's proof. The retired backup
    # tree goes in the same breath: its rollback window was one good boot,
    # and a stray .old makes the next update refuse to run. Both are silent
    # in the ordinary case (no note, no backup) and both run after the tray
    # is up, because a boot that cannot show it owes the user the previous
    # tree they can still run.
    # What the two app-driven paths below have already announced. Both can only
    # speak about a swap THEY proved; anything they leave unsaid is the generic
    # version-change notice's business.
    announced_version = ""
    if APP_CONFIG.IS_PORTABLE_BUILD and APP_CONFIG.APP_DIR:
        announced = take_update_announcement(APP_CONFIG.APP_DIR,
                                             APP_CONFIG.APP_VERSION)
        if announced:
            announced_version = announced
            logger.info("portable boot: the update to %s is live.", announced)
            ConfirmDialog.notify(
                None, "بروزرسانی",
                f"برنامه با موفقیت به نسخه {to_persian_digits(announced)} بروزرسانی شد.",
                glyph=APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID)
        # A restore notice points the user at the same backup folder, so the
        # cleanup waits for a boot that owes no such sentence.
        if not (heal is not None and (heal.data_restored or heal.data_error)):
            if clean_superseded_backup(APP_CONFIG.APP_DIR,
                                       APP_CONFIG.APP_VERSION):
                logger.info("portable boot: removed the retired backup tree.")

    # Either flavor's payload goes the same way: a portable zip is removed by
    # the updater the moment the swap lands, and an installed copy's setup
    # file by the first boot already running the version it installed. A boot
    # with nothing recorded is the ordinary case and reads nothing. The
    # installed flavor's confirmation rides the same proof: that boot already
    # running the recorded target IS the install, and it is the only moment
    # an installed copy can honestly say the update landed.
    applied_version = clear_applied_installer(settings, APP_CONFIG.APP_VERSION)
    if applied_version:
        logger.info("installed boot: the update to %s is live.", applied_version)
        ConfirmDialog.notify(
            None, "بروزرسانی",
            f"برنامه با موفقیت به نسخه {to_persian_digits(applied_version)} بروزرسانی شد.",
            glyph=APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID)

    # An update nothing else can prove: a setup the user ran by hand records no
    # installer target, and a portable tree replaced by hand leaves no handoff
    # note - the boot that finds a different version from the one this store
    # last ran is the only witness there is. A first run (no recorded version)
    # has no "before" and stays silent. A move UP is the same news the two
    # app-driven paths above report, so it says it the same way; anything else
    # (a move down, or two spellings the compare cannot read) keeps the neutral
    # sentence, because "updated to" would be a lie about which way it went.
    last_run_version = str(
        settings.value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY, "") or "")
    version_moved = _version_changed(last_run_version, APP_CONFIG.APP_VERSION)
    pending_install = pending_installer_matches(settings, APP_CONFIG.APP_VERSION)
    if not marker_deferred and not announced_version and not applied_version \
            and not pending_install and last_run_version and version_moved:
        if is_newer_version(APP_CONFIG.APP_VERSION, last_run_version):
            logger.info("boot: the app moved up from %s to %s outside its own "
                        "update flow.", last_run_version, APP_CONFIG.APP_VERSION)
            ConfirmDialog.notify(
                None, "بروزرسانی",
                f"برنامه با موفقیت به نسخه {to_persian_digits(APP_CONFIG.APP_VERSION)} بروزرسانی شد.",
                glyph=APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID)
        else:
            logger.info("boot: the app now runs %s, not the recorded %s.",
                        APP_CONFIG.APP_VERSION, last_run_version)
            ConfirmDialog.notify(
                None, "بروزرسانی",
                f"نسخه برنامه اکنون {to_persian_digits(APP_CONFIG.APP_VERSION)} است.",
                detail=f"نسخه قبلی {to_persian_digits(last_run_version)} بود.",
                glyph=APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID)
    if not marker_deferred and last_run_version != APP_CONFIG.APP_VERSION:
        settings.setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY,
                          APP_CONFIG.APP_VERSION)

    if not settings.value(APP_CONFIG.TUTORIAL_SHOWN_SETTING_KEY, False, type=bool):
        logger.info("First run detected: Showing tutorial window")

        tutorial = TutorialWindow()
        tray_icon.tutorial_window = tutorial
        # An update offer an automatic round produced while this window was up
        # is presented when it closes, not on top of the first thing the app
        # ever says.
        tutorial.closed.connect(tray_icon.release_deferred_update_offer)
        tutorial.setPalette(app.palette())
        tutorial.update_styles()
        tutorial.show()
        screen = QApplication.primaryScreen()
        if screen:
            screen_center = screen.availableGeometry().center()
            tutorial.move(screen_center - tutorial.rect().center())
        settings.setValue(APP_CONFIG.TUTORIAL_SHOWN_SETTING_KEY, True)
        logger.debug("Tutorial window displayed and marked as shown")

    logger.info("Application initialization complete, entering main loop")
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
