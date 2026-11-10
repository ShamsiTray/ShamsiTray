"""
Main Application Entry Point
-----------------------------

This module contains the primary entry point that initializes and runs the
ShamsiTray application. It sets up the application instance, handles asset
verification, loads necessary resources like fonts, and launches the system
tray icon controller.
"""
import ctypes
import sys

from PySide6.QtCore import QLockFile, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from config import APP_CONFIG
from portable_common import ALREADY_RUNNING_EXIT, heal_interrupted_update
from utils.asset_loader import verify_assets, load_fonts
from utils.json_settings import JsonSettings
from utils.logger import install_qt_message_handler, setup_logging
from utils.settings_migration import migrate_from_registry
from core.app_controller import SystemTrayIcon
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.windows.tutorial_window import TutorialWindow

logger = setup_logging(__name__)

def main():
    """Initialize and run the ShamsiTray application."""

    # The portable boot self-heal runs BEFORE anything else: the
    # interrupted-update repair only observes the user's store ABSENT, so no
    # data-dir pre-creation may happen ahead of it - the logger's file handler
    # is delayed (delay=True) precisely so neither its import-time build nor
    # a first record can create the dirs first. The ensure right behind it is
    # safe again: the store is repaired (or stayed lost), so pre-creating the
    # dirs is just what every boot already did.
    heal = None
    if APP_CONFIG.IS_PORTABLE_BUILD and APP_CONFIG.APP_DIR:
        heal = heal_interrupted_update(APP_CONFIG.APP_DIR)
    APP_CONFIG.ensure_user_data_dirs()
    if heal is not None and (heal.record_consumed or heal.data_restored
                             or heal.data_error):
        logger.info("portable boot heal: %s", heal)

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    # Route Qt's own diagnostics into the rotating log and drop the two
    # known-benign internals warnings (QSslSocket teardown, QSS font resolve)
    # that kept popping up as stderr noise after normal operations.
    install_qt_message_handler()

    logger.info(f"Starting {APP_CONFIG.APP_NAME} v{APP_CONFIG.APP_VERSION} "
                f"({'portable' if APP_CONFIG.IS_PORTABLE_BUILD else 'installed'} flavor)")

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

    # Single-instance guard, acquired BEFORE any user-state work: without it, the
    # installer's auto-run plus a manual launch produce two tray icons racing on
    # the same settings and events files. The lock must also cover the one-time
    # registry->JSON migration, which is exactly the kind of stateful step two
    # near-simultaneous launches could both run before either acquired a later
    # lock. The lock lives in the user-data dir for an installed copy and in
    # the machine's temp dir for a portable one (see Config.instance_lock_path),
    # and auto-heals when a crashed process leaves it behind (QLockFile tests
    # staleness itself).
    lock = QLockFile(str(APP_CONFIG.instance_lock_path()))
    # The lock guards the app for its whole runtime, so it must never expire by
    # age: Qt documents that a resource protected indefinitely should always
    # call setStaleLockTime(0). Zero only turns the timestamp expiry off - a
    # lock whose owner is gone is still detected and healed through the pid
    # check, so a crashed instance does not block the next launch.
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if lock.error() != QLockFile.LockError.LockFailedError:
            # A lock failure other than contention has a cause of its own: an
            # unwritable data dir (PermissionError) or a full disk
            # (UnknownError) fails the lock with no other instance around, and
            # reporting that as "already running" while exiting 0 would make
            # the launch look fine while nothing actually started.
            logger.error(f"Cannot acquire the single-instance lock ({lock.error().name}); exiting.")
            ConfirmDialog.notify(None, "خطای اجرا",
                                 "برنامه نتوانست قفل اجرا را ایجاد کند. دسترسی به پوشه داده‌ها را بررسی کنید.",
                                 glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION,
                                 danger=True)
            sys.exit(1)
        logger.warning("Another ShamsiTray instance is already running; exiting.")
        ConfirmDialog.notify(None, "اجرای برنامه",
                             "یک نسخه دیگر از برنامه در حال اجرا است.",
                             glyph=APP_CONFIG.FAS.FA_CIRCLE_INFO)
        # A distinct code, not 0: the portable updater's launch-confirm
        # window reads ANY exit as a crashed boot and would roll back a
        # good update - this one means "another instance already runs the
        # updated tree" there.
        sys.exit(ALREADY_RUNNING_EXIT)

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
            ConfirmDialog.notify(
                None, "خطا در ذخیره تنظیمات",
                "فایل تنظیمات قابل خواندن نیست و امکان تهیه نسخه پشتیبان از آن وجود ندارد.",
                detail="برای جلوگیری از آسیب به فایل اصلی، ذخیره تنظیمات در این اجرای برنامه "
                       "غیرفعال شده است. تغییراتی که اکنون در تنظیمات ایجاد می‌کنید، پس از بستن "
                       "برنامه از بین خواهند رفت.",
                danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION)
            logger.warning("Settings are read-only: the unreadable store could not be kept aside, "
                           "so no preference change will be saved this session.")
        else:
            ConfirmDialog.notify(
                None, "بازنشانی تنظیمات",
                "فایل تنظیمات خوانده نشد و تنظیمات به حالت پیش‌فرض بازگشت.",
                detail=f"فایل قبلی با نام «{settings.recovery_backup}» در پوشه داده‌های برنامه نگه داشته شد.",
                glyph=APP_CONFIG.FAS.FA_CIRCLE_INFO)
            logger.warning(f"Settings were reset; the unreadable store is at {settings.recovery_backup!r}.")

    # User-facing half of the portable boot self-heal (the repair itself ran
    # before ensure_user_data_dirs, above). The .old backup is never deleted
    # and never renamed by the app - its fate stays with the user.
    if heal is not None and (heal.data_restored or heal.data_error):
        if heal.data_restored:
            ConfirmDialog.notify(
                None, "بروزرسانی", "داده های شما بازیابی شد.",
                detail="پوشه ShamsiTray.old نسخه قبلی برنامه را نگه می دارد؛ "
                       "بعد از بررسی می توانید حذفش کنید.",
                glyph=APP_CONFIG.FAS.FA_CIRCLE_INFO)
            logger.info("portable boot heal: Data restored from the backup sibling.")
        else:
            logger.warning("portable boot heal: Data restore failed (%s).", heal.data_error)
            ConfirmDialog.notify(
                None, "بروزرسانی", "داده های شما در پوشه ShamsiTray.old است.",
                detail="بروزرسانی وسط جابجایی پوشه داده ها نیمه کاره قطع شده است. "
                       "برای بازیابی دستی، پوشه Data را از داخل ShamsiTray.old "
                       "کنار فایل های برنامه منتقل کنید.",
                danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION)

    tray_icon = SystemTrayIcon(settings=settings)
    tray_icon.show()
    logger.info("System tray icon initialized")

    if not settings.value(APP_CONFIG.TUTORIAL_SHOWN_SETTING_KEY, False, type=bool):
        logger.info("First run detected: Showing tutorial window")

        tutorial = TutorialWindow()
        tray_icon.tutorial_window = tutorial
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
