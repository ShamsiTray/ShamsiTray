"""Tests for main.py: startup wiring, failure paths and the first-run
tutorial flow — with every external surface stubbed so main() can run to
completion inside pytest (it normally ends with app.exec()).
"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint

import main as main_module
import portable_common
from config import APP_CONFIG

# The tests below replace main_module.QLockFile wholesale; capturing the real
# error enum here lets their stubs hand main() genuine values.
REAL_LOCK_ERRORS = main_module.QLockFile.LockError


class FakeApp:
    """Stand-in for QApplication capturing the wiring main() performs."""
    instances = []

    def __init__(self, argv):
        self.argv = argv
        self.quit_on_last_window_closed = None
        self.font = None
        FakeApp.instances.append(self)

    @staticmethod
    def setHighDpiScaleFactorRoundingPolicy(policy):
        FakeApp.rounding_policy = policy

    @staticmethod
    def primaryScreen():
        return SimpleNamespace(
            availableGeometry=lambda: SimpleNamespace(center=lambda: QPoint(400, 300)))

    def setQuitOnLastWindowClosed(self, value):
        self.quit_on_last_window_closed = value

    def setFont(self, font):
        self.font = font

    def setStyleSheet(self, style):
        self.style_sheet = style

    def palette(self):
        return "PALETTE"

    def exec(self):
        return 0


class FakeTray:
    instances = []

    def __init__(self, settings=None, launched_by_updater=False):
        self.settings = settings
        self.launched_by_updater = launched_by_updater
        self.shown = False
        self.tutorial_window = None
        self.released_offers = 0
        FakeTray.instances.append(self)

    def show(self):
        self.shown = True

    def release_deferred_update_offer(self):
        self.released_offers += 1


class UncontendedLock:
    """A lock that always acquires; in-process reboots reuse a traceback-held
    real QLockFile from the prior boot, which only happens in tests."""

    def __init__(self, path):
        self.path = path

    def setStaleLockTime(self, ms):
        pass

    def tryLock(self, timeout=0):
        return True

    def unlock(self):
        pass


class FakeSignal:
    """Just enough of Qt's signal for the boot's one connection."""

    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)


class FakeTutorial:
    instances = []

    def __init__(self):
        self.styled = False
        self.shown = False
        self.palette = None
        self.pos = None
        self.closed = FakeSignal()
        FakeTutorial.instances.append(self)

    def rect(self):
        return SimpleNamespace(center=lambda: QPoint(0, 0))

    def setPalette(self, palette):
        self.palette = palette

    def update_styles(self):
        self.styled = True

    def show(self):
        self.shown = True

    def move(self, pos):
        self.pos = pos


@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    """Stub every external surface of main() and redirect user data."""
    monkeypatch.setattr(APP_CONFIG, "USER_DATA_DIR", tmp_path / "appdata")
    monkeypatch.setattr(APP_CONFIG, "USER_LOG_DIR", tmp_path / "appdata" / "logs")
    monkeypatch.setattr(APP_CONFIG, "LOG_FILE_PATH", tmp_path / "appdata" / "logs" / "app.log")
    monkeypatch.setattr(APP_CONFIG, "SETTINGS_FILE_PATH", tmp_path / "appdata" / "settings.json")
    monkeypatch.setattr(APP_CONFIG, "USER_EVENTS_FILE_PATH", tmp_path / "appdata" / "user_events.json")
    monkeypatch.setattr(APP_CONFIG, "HOLIDAYS_STORE_PATH", tmp_path / "appdata" / "holidays.json")

    FakeApp.instances = []
    FakeTray.instances = []
    FakeTutorial.instances = []
    monkeypatch.setattr(main_module, "QApplication", FakeApp)
    monkeypatch.setattr(main_module, "SystemTrayIcon", FakeTray)
    monkeypatch.setattr(main_module, "TutorialWindow", FakeTutorial)
    monkeypatch.setattr(main_module, "install_qt_message_handler", lambda: None)
    monkeypatch.setattr(main_module, "verify_assets", lambda: None)
    monkeypatch.setattr(main_module, "load_fonts", lambda: None)
    monkeypatch.setattr(main_module, "migrate_from_registry", lambda settings: None)

    notifies = []
    monkeypatch.setattr(main_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: notifies.append((a, k))))
    monkeypatch.setattr(main_module.QSystemTrayIcon, "isSystemTrayAvailable",
                        staticmethod(lambda: True))

    fake_sys = SimpleNamespace(argv=["shamsitray"], platform="linux",
                               exit=lambda code=0: (_ for _ in ()).throw(SystemExit(code)))
    monkeypatch.setattr(main_module, "sys", fake_sys)
    return SimpleNamespace(apps=FakeApp.instances, trays=FakeTray.instances,
                           tutorials=FakeTutorial.instances, notifies=notifies,
                           sys=fake_sys)


def test_main_happy_path_wires_everything(stubbed):
    from utils.json_settings import JsonSettings

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()
    assert exit_info.value.code == 0
    assert len(stubbed.apps) == 1
    app = stubbed.apps[0]
    assert app.quit_on_last_window_closed is False  # tray app: closing windows is fine
    assert app.font is not None                     # concrete default font (pointSize >= 0)
    assert app.font.pointSize() == 10
    # Tray booted with the settings object and shown.
    assert len(stubbed.trays) == 1
    assert isinstance(stubbed.trays[0].settings, JsonSettings)
    assert stubbed.trays[0].shown
    assert stubbed.trays[0].launched_by_updater is False
    # Tutorial already shown before? Not: fresh settings -> no tutorial here is
    # wrong; first run SHOWS it. Checked in the dedicated test below.


def _run_self_check_cli(stubbed, monkeypatch, argv=("shamsitray", "--self-check")):
    """Run main() with the probe flag; returns its exit code."""
    stubbed.sys.argv = list(argv)
    with pytest.raises(SystemExit) as exit_info:
        main_module.main()
    return exit_info.value.code


def test_self_check_probes_the_payload_without_booting(stubbed, monkeypatch):
    """The release workflow's probe verifies the payload and exits.

    A CI runner has no notification area and nobody to dismiss a dialog, so the
    probe must never reach the tray, the tutorial or the single-instance lock -
    it would contend with a running copy and could repair an update it never
    diagnosed. It does create the data dir: for the portable flavor that dir
    appearing beside the exe is the verdict the workflow asserts.
    """
    locks = []
    monkeypatch.setattr(main_module, "QLockFile", lambda path: locks.append(path))

    code = _run_self_check_cli(stubbed, monkeypatch)

    assert code == 0
    assert stubbed.trays == []
    assert stubbed.tutorials == []
    assert locks == []
    assert APP_CONFIG.USER_DATA_DIR.is_dir()


def test_self_check_fails_when_the_payload_is_incomplete(stubbed, monkeypatch):
    def missing_assets():
        raise FileNotFoundError("assets/images/icons/icon.ico")

    monkeypatch.setattr(main_module, "verify_assets", missing_assets)

    assert _run_self_check_cli(stubbed, monkeypatch) == 1
    assert stubbed.trays == []


def test_self_check_creates_its_data_dir_before_its_first_log_record(
        stubbed, monkeypatch):
    """The probe's own first log record must not open the file handler first.

    The rotating handler builds with delay=True and opens at the first record,
    so a probe that logged ahead of ensuring the data dir wrote a
    FileNotFoundError traceback into every packaged run while still exiting 0.
    """
    order = []

    def ensure():
        order.append("data")
        return True

    monkeypatch.setattr(APP_CONFIG, "ensure_user_data_dirs", ensure)
    monkeypatch.setattr(main_module.logger, "info",
                        lambda *a, **k: order.append("log"))

    assert _run_self_check_cli(stubbed, monkeypatch) == 0
    assert order[0] == "data"


def test_self_check_fails_when_the_data_dir_cannot_be_created(stubbed, monkeypatch):
    monkeypatch.setattr(APP_CONFIG, "ensure_user_data_dirs", lambda: False)

    assert _run_self_check_cli(stubbed, monkeypatch) == 1


def test_self_check_refuses_an_interrupted_update_layout_without_creating_data(
        stubbed, monkeypatch, tmp_path):
    """A portable tree whose store still rides the backup sibling must keep
    Data absent: a probe that ensured it would make the next real boot skip
    the restore and leave the user's store behind a backup cleanup can retire."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    backup_data = (app_dir.with_name(app_dir.name + ".old")
                   / portable_common.PORTABLE_DATA_DIR_NAME)
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":1}', encoding="utf-8")

    code = _run_self_check_cli(stubbed, monkeypatch)

    assert code == 1
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()
    assert (backup_data / "settings.json").is_file()


def test_self_check_fails_on_an_unreadable_settings_store(stubbed, monkeypatch):
    """A store that had to be kept aside is a broken install, not a first run:
    the probe must not report a green payload over data it cannot write."""
    class Unreadable:
        read_only = True
        recovery_backup = "settings.json"

    monkeypatch.setattr(main_module, "JsonSettings", Unreadable)

    assert _run_self_check_cli(stubbed, monkeypatch) == 1


def test_main_installs_the_stylesheet_guard_before_the_tray(stubbed, monkeypatch):
    """The guard precedes every widget the boot builds.

    The tray is the first surface with widgets, so the patch must be in place
    by the time it is constructed - a later install would leave the tray's own
    sheets unguarded.
    """
    calls = []
    monkeypatch.setattr(main_module, "install_stylesheet_guard",
                        lambda: calls.append("install"))
    seen = {}
    real_init = FakeTray.__init__

    def recording_init(self, *args, **kwargs):
        seen["at_tray_boot"] = list(calls)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(FakeTray, "__init__", recording_init)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()
    assert exit_info.value.code == 0
    assert calls == ["install"]
    assert seen["at_tray_boot"] == ["install"]


def test_main_first_run_shows_tutorial(stubbed):
    with pytest.raises(SystemExit):
        main_module.main()
    assert len(stubbed.tutorials) == 1
    tutorial = stubbed.tutorials[0]
    assert tutorial.styled and tutorial.shown
    assert tutorial.palette == "PALETTE"
    tray = stubbed.trays[0]
    assert tray.tutorial_window is tutorial  # kept alive by the controller
    # The tutorial's close is what releases an update offer an automatic round
    # held back while it was up.
    assert tutorial.closed.slots == [tray.release_deferred_update_offer]
    # Marked as shown for the next launch.
    from utils.json_settings import JsonSettings

    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    assert settings.value(APP_CONFIG.TUTORIAL_SHOWN_SETTING_KEY, False, type=bool) is True


def test_main_second_run_skips_tutorial(stubbed):
    # Pre-mark the tutorial as shown.
    from utils.json_settings import JsonSettings

    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    settings.setValue(APP_CONFIG.TUTORIAL_SHOWN_SETTING_KEY, True)

    with pytest.raises(SystemExit):
        main_module.main()
    assert stubbed.tutorials == []
    assert stubbed.trays[0].tutorial_window is None


def test_main_missing_assets_exits_with_error(stubbed, monkeypatch):
    def boom():
        raise FileNotFoundError("One or more required assets are missing: App icon")

    monkeypatch.setattr(main_module, "verify_assets", boom)
    with pytest.raises(SystemExit) as exit_info:
        main_module.main()
    assert exit_info.value.code == 1
    # Fatal surfaces use the themed dialog (no stock QMessageBox left).
    assert stubbed.notifies and "App icon" in stubbed.notifies[0][0][2]
    assert stubbed.notifies[0][1]["danger"] is True
    assert stubbed.trays == []  # never reached the tray boot


def test_main_font_failure_exits_with_error(stubbed, monkeypatch):
    def boom():
        raise RuntimeError("No fonts were loaded from the font directory.")

    monkeypatch.setattr(main_module, "load_fonts", boom)
    with pytest.raises(SystemExit) as exit_info:
        main_module.main()
    assert exit_info.value.code == 1
    assert stubbed.notifies and "fonts were loaded" in stubbed.notifies[0][0][2]


def test_main_without_tray_exits(stubbed):
    stubbed.sys  # keep reference
    import main as m

    # Patch the class method the stubbed module actually consults.
    m.QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: False)
    with pytest.raises(SystemExit) as exit_info:
        main_module.main()
    assert exit_info.value.code == 1
    assert stubbed.trays == []
    assert stubbed.notifies  # themed error dialog instead of QMessageBox


def test_main_single_instance_shows_themed_notice(stubbed, monkeypatch):
    """WIN-1 revisited: the 'another instance is running' popup is a themed
    ConfirmDialog (the last native QMessageBox in the app), then the
    contention exit code - not rc 0, which the portable updater's launch
    confirm would read as a crashed boot and roll a good update back."""

    class LockedLock:
        stale_ms = None
        LockError = REAL_LOCK_ERRORS

        def __init__(self, _path):
            pass

        def setStaleLockTime(self, ms):
            LockedLock.stale_ms = ms

        def tryLock(self, timeout):
            return False  # another instance holds the lock

        def error(self):
            return REAL_LOCK_ERRORS.LockFailedError

    monkeypatch.setattr(main_module, "QLockFile", LockedLock)
    with pytest.raises(SystemExit) as exit_info:
        main_module.main()
    assert exit_info.value.code == portable_common.ALREADY_RUNNING_EXIT
    # The lock guards the app for its whole runtime, so its age must never
    # expire it; 0 is Qt's "no timestamp expiry" (the pid check still heals a
    # lock left by a crashed process).
    assert LockedLock.stale_ms == 0
    assert stubbed.trays == []  # never booted a second tray
    assert stubbed.notifies and "در حال اجرا" in stubbed.notifies[0][0][2]
    # Informational notice: not styled as a failure (danger=False default).
    assert stubbed.notifies[0][1].get("danger") is None


def test_main_reports_a_settings_reset(tmp_path, stubbed):
    """An unreadable settings store is not a first run: the app says so at
    startup instead of silently reverting every preference."""
    settings_path = APP_CONFIG.SETTINGS_FILE_PATH
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("{not json", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 0
    assert stubbed.trays  # booted normally, with defaults
    assert any("بازنشانی تنظیمات" in args[1] for args, _kwargs in stubbed.notifies)
    _args, kwargs = next(n for n in stubbed.notifies if "بازنشانی تنظیمات" in n[0][1])
    assert "settings.json.corrupt" in kwargs["detail"]


def test_main_warns_when_the_unreadable_store_cannot_be_preserved(tmp_path, stubbed, monkeypatch):
    """Neither path could keep the bytes, so the store refuses to write over the
    only copy left: the notice has to say saving is off for this session and
    that changes made in it are lost at exit - not that a backup was kept."""
    settings_path = APP_CONFIG.SETTINGS_FILE_PATH
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("{not json", encoding="utf-8")

    def refused(*_args, **_kwargs):
        raise OSError("locked")

    monkeypatch.setattr("utils.json_settings.os.replace", refused)
    monkeypatch.setattr("utils.json_settings._copy_bytes", refused)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 0
    _args, kwargs = next(n for n in stubbed.notifies if "خطا در ذخیره تنظیمات" in n[0][1])
    assert "نسخه پشتیبان" in _args[2]              # no backup could be made
    assert "غیرفعال شده است" in kwargs["detail"]    # saving is off this session
    assert "از بین خواهند رفت" in kwargs["detail"]   # and the changes die with it
    assert kwargs["danger"] is True                 # a failure, not a plain notice
    # The kept-aside wording must not appear: nothing was preserved.
    assert not any("بازنشانی تنظیمات" in args[1] for args, _kwargs in stubbed.notifies)
    assert settings_path.read_text(encoding="utf-8") == "{not json"  # untouched


def test_main_stays_quiet_on_a_first_run(tmp_path, stubbed):
    """No store at all is a first run, not a loss: no reset notice."""
    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 0
    assert not any("بازنشانی تنظیمات" in args[1] for args, _kwargs in stubbed.notifies)


def test_main_lock_error_other_than_contention_exits_non_zero(stubbed, monkeypatch):
    """An unwritable data dir or a full disk fails the lock with no other
    instance running; reporting that as "already running" and exiting 0 would
    make the launch look fine while nothing actually started."""

    class BrokenLock:
        LockError = REAL_LOCK_ERRORS

        def __init__(self, _path):
            pass

        def setStaleLockTime(self, ms):
            pass

        def tryLock(self, timeout):
            return False

        def error(self):
            return REAL_LOCK_ERRORS.UnknownError

    monkeypatch.setattr(main_module, "QLockFile", BrokenLock)
    with pytest.raises(SystemExit) as exit_info:
        main_module.main()
    assert exit_info.value.code == 1
    assert stubbed.trays == []  # never booted a tray on a broken lock
    assert stubbed.notifies and "قفل" in stubbed.notifies[0][0][2]
    # Styled as a failure, unlike the already-running informational notice.
    assert stubbed.notifies[0][1].get("danger") is True


def test_main_registers_windows_appid_only_on_windows(stubbed, monkeypatch):
    calls = []

    fake_ctypes = SimpleNamespace(windll=SimpleNamespace(shell32=SimpleNamespace(
        SetCurrentProcessExplicitAppUserModelID=lambda appid: calls.append(appid))))
    monkeypatch.setattr(main_module, "ctypes", fake_ctypes)
    with pytest.raises(SystemExit):
        main_module.main()
    assert calls == []  # on Linux the win32 branch is skipped entirely


def test_main_appusermodelid_is_stable_across_releases(stubbed, monkeypatch):
    """WIN-3 revisited: the AppUserModelID must NOT carry the version.

    Microsoft's AppUserModelID docs: the version segment is only for apps
    whose versions must coexist as distinct taskbar entities and should be
    omitted otherwise, so an upgrade keeps the same identity (pinning, jump
    lists). The version-qualified ID reset taskbar identity every release."""
    calls = []

    fake_ctypes = SimpleNamespace(windll=SimpleNamespace(shell32=SimpleNamespace(
        SetCurrentProcessExplicitAppUserModelID=lambda appid: calls.append(appid))))
    monkeypatch.setattr(main_module, "ctypes", fake_ctypes)
    stubbed.sys.platform = "win32"
    with pytest.raises(SystemExit):
        main_module.main()
    assert calls == [f"{APP_CONFIG.COMPANY_NAME}.{APP_CONFIG.APP_NAME}"]
    assert APP_CONFIG.APP_VERSION not in calls[0]  # stable, version-free


# --- portable boot self-heal wired into main() -----------------------------------

def _portable_app_dir(tmp_path):
    app_dir = tmp_path / "tree" / "ShamsiTray"
    app_dir.mkdir(parents=True)
    (app_dir / portable_common.PORTABLE_MARKER_FILE).write_bytes(b"")
    return app_dir


def _stub_portable_flavor(monkeypatch, app_dir):
    """Make APP_CONFIG read portable everywhere, data paths included.

    The real ensure_user_data_dirs() must target app_dir/Data (not the
    installed fixture's appdata sink): if main() ever ran it ahead of the
    heal it would create an empty Data folder there and block the restore,
    which is exactly the ordering the heal tests pin.
    """
    data_dir = app_dir / portable_common.PORTABLE_DATA_DIR_NAME
    logs_dir = data_dir / "logs"
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", app_dir)
    monkeypatch.setattr(APP_CONFIG, "USER_DATA_DIR", data_dir)
    monkeypatch.setattr(APP_CONFIG, "USER_LOG_DIR", logs_dir)
    monkeypatch.setattr(APP_CONFIG, "LOG_FILE_PATH", logs_dir / "shamsitray.log")
    monkeypatch.setattr(APP_CONFIG, "SETTINGS_FILE_PATH", data_dir / "settings.json")
    monkeypatch.setattr(APP_CONFIG, "USER_EVENTS_FILE_PATH",
                        data_dir / "user_events.json")
    monkeypatch.setattr(APP_CONFIG, "HOLIDAYS_STORE_PATH",
                        data_dir / "holidays.json")


class _AcceptingLock:
    """A single-instance lock that always grants, for tests past the lock."""

    LockError = REAL_LOCK_ERRORS

    def __init__(self):
        self._order = None

    def record_into(self, order):
        self._order = order

    def setStaleLockTime(self, ms):
        pass

    def tryLock(self, timeout):
        if self._order is not None:
            self._order.append("lock")
        return True

    def error(self):
        return REAL_LOCK_ERRORS.NoError

    def unlock(self):
        if self._order is not None:
            self._order.append("unlock")


def test_main_heals_a_lost_data_dir_before_the_data_dir_is_ensured(
        stubbed, monkeypatch, tmp_path):
    """The heal must run BEFORE ensure_user_data_dirs pre-creates an empty
    Data dir: the restore's rename only observes Data MISSING. The pin is
    what the real ensure sees - a restored store with its settings.json,
    not the empty dir pre-creation would have made."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    backup_data = app_dir.parent / "ShamsiTray.old" \
        / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":1}', encoding="utf-8")
    (backup_data / portable_common.PENDING_UPDATE_FILE).write_text(
        json.dumps({
            "protocol": portable_common.UPDATER_PROTOCOL_VERSION,
            "state": "staged",
            "updater_temp_path": str(
                portable_common.updater_copy_path(app_dir)),
        }),
        encoding="utf-8")

    seen_at_ensure = []
    real_ensure = APP_CONFIG.ensure_user_data_dirs

    def recording_ensure():
        seen_at_ensure.append((app_dir / portable_common.PORTABLE_DATA_DIR_NAME
                               / "settings.json").is_file())
        return real_ensure()

    monkeypatch.setattr(APP_CONFIG, "ensure_user_data_dirs", recording_ensure)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 0
    # The restore happened before EVERY ensure call (main pre-creates the
    # Data dir at least once during a boot).
    assert seen_at_ensure and all(seen_at_ensure)
    # The restore says itself, and points at the surviving backup.
    restored = [(args, kwargs) for args, kwargs in stubbed.notifies
                if len(args) > 2 and "بازیابی" in args[2]]
    assert len(restored) == 1
    _args, kwargs = restored[0]
    assert kwargs.get("danger") is None    # informational, not a failure
    assert "ShamsiTray.old" in kwargs["detail"]


def test_main_reports_a_failed_data_restore(stubbed, monkeypatch, tmp_path):
    """When the restore rename loses (a file standing at Data), the notice
    is danger-toned and names the user's own next step - where the Data is
    and how it comes back. The literal OSError text stays in the log."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).write_text(
        "not a dir", encoding="utf-8")
    (app_dir.parent / "ShamsiTray.old"
     / portable_common.PORTABLE_DATA_DIR_NAME).mkdir(parents=True)
    (app_dir.parent / "ShamsiTray.old" / portable_common.PORTABLE_DATA_DIR_NAME
     / "settings.json").write_text('{"k":2}', encoding="utf-8")
    (app_dir.parent / "ShamsiTray.old" / portable_common.PORTABLE_DATA_DIR_NAME
     / portable_common.PENDING_UPDATE_FILE).write_text(
        json.dumps({
            "protocol": portable_common.UPDATER_PROTOCOL_VERSION,
            "state": "staged",
            "updater_temp_path": str(
                portable_common.updater_copy_path(app_dir)),
        }),
        encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    failures = [(args, kwargs) for args, kwargs in stubbed.notifies
                if len(args) > 2 and "ShamsiTray.old" in args[2]]
    assert len(failures) == 1
    _args, kwargs = failures[0]
    assert kwargs.get("danger") is True
    assert "منتقل" in kwargs["detail"]      # the manual move is named
    assert (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).is_file()
    assert (app_dir.parent / "ShamsiTray.old" / portable_common.PORTABLE_DATA_DIR_NAME
            / "settings.json").is_file()    # the backup kept everything
    # The failure is still diagnosable outside Data (the rotating log can't
    # be written without creating the absent folder); dialog text stays clean.
    boot_log = tmp_path / portable_common.BOOT_LOG_NAME
    assert "Data restore failed" in boot_log.read_text(encoding="utf-8")


def test_main_refuses_an_unverified_backup_and_explains(
        stubbed, monkeypatch, tmp_path):
    """A backup sibling's Data with no marker or pending record tying it to
    this copy is never adopted: both trees stay untouched, ensure does not
    create Data, and the operator notice says to check which store is right."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    backup_data = app_dir.parent / "ShamsiTray.old" \
        / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"unrelated":true}',
                                               encoding="utf-8")
    ensure_calls = []
    monkeypatch.setattr(
        APP_CONFIG, "ensure_user_data_dirs",
        lambda: ensure_calls.append(True) or False)
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert ensure_calls == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()
    assert (backup_data / "settings.json").read_text(
        encoding="utf-8") == '{"unrelated":true}'
    backups = [(args, kwargs) for args, kwargs in stubbed.notifies
               if len(args) > 2 and "ShamsiTray.old" in (
                   args[2] + kwargs.get("detail", ""))]
    assert len(backups) == 1
    _args, kwargs = backups[0]
    assert kwargs.get("danger") is True
    assert "بررسی" in kwargs["detail"]
    assert "هیچ تغییری" in kwargs["detail"]
    assert "Data restore failed" not in kwargs["detail"]
    boot_log = tmp_path / portable_common.BOOT_LOG_NAME
    assert "no ownership evidence" in boot_log.read_text(encoding="utf-8")


def test_main_unverified_backup_with_occupied_data_names_the_move(
        stubbed, monkeypatch, tmp_path):
    """When something already stands at Data, the unverified-backup notice
    says to move it aside without deleting it before moving the backup's
    Data, while still warning that the backup's provenance is unverified."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    live_data = app_dir / portable_common.PORTABLE_DATA_DIR_NAME
    live_data.write_text("occupied", encoding="utf-8")
    backup_data = app_dir.parent / "ShamsiTray.old" \
        / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":11}', encoding="utf-8")
    ensure_calls = []
    monkeypatch.setattr(
        APP_CONFIG, "ensure_user_data_dirs",
        lambda: ensure_calls.append(True) or False)
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert ensure_calls == []
    assert live_data.read_text(encoding="utf-8") == "occupied"
    assert (backup_data / "settings.json").is_file()
    backups = [(args, kwargs) for args, kwargs in stubbed.notifies
               if len(args) > 2 and "ShamsiTray.old" in (
                   args[2] + kwargs.get("detail", ""))]
    assert len(backups) == 1
    _args, kwargs = backups[0]
    detail = kwargs["detail"]
    assert kwargs.get("danger") is True
    assert "بدون حذف کردن" in detail
    assert "کنار بگذارید" in detail
    assert "هیچ تغییری" in detail
    assert "Data restore failed" not in detail


def test_main_lock_error_unverified_backup_still_reports_it(
        stubbed, monkeypatch, tmp_path):
    """The non-contention lock-failure path applies the same provenance
    refusal: no Data is created, both trees stay untouched, the operator
    notice shows, and the lock failure still exits 1."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    backup_data = app_dir.parent / "ShamsiTray.old" \
        / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":7}', encoding="utf-8")

    class BrokenLock:
        LockError = REAL_LOCK_ERRORS

        def __init__(self, _path):
            pass

        def setStaleLockTime(self, ms):
            pass

        def tryLock(self, timeout):
            return False

        def error(self):
            return REAL_LOCK_ERRORS.UnknownError

    monkeypatch.setattr(main_module, "QLockFile", BrokenLock)
    ensure_calls = []
    monkeypatch.setattr(
        APP_CONFIG, "ensure_user_data_dirs",
        lambda: ensure_calls.append(True) or False)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert ensure_calls == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()
    assert (backup_data / "settings.json").is_file()
    backups = [(args, kwargs) for args, kwargs in stubbed.notifies
               if len(args) > 2 and "ShamsiTray.old" in (
                   args[2] + kwargs.get("detail", ""))]
    assert len(backups) == 1
    assert backups[0][1].get("danger") is True


def test_main_updater_launch_unverified_backup_exits_without_signal_or_notice(
        stubbed, monkeypatch, tmp_path):
    """An updater-launched boot refuses an unverified backup silently too:
    no readiness signal, no modal notice, and Data stays absent."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    token = "0123456789abcdef" * 2
    monkeypatch.setenv(portable_common.UPDATE_READY_TOKEN_ENV, token)
    backup_data = app_dir.parent / "ShamsiTray.old" \
        / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":8}', encoding="utf-8")
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())
    signals = []
    monkeypatch.setattr(main_module, "signal_update_ready",
                        lambda ready_token: signals.append(ready_token))
    ensure_calls = []
    monkeypatch.setattr(
        APP_CONFIG, "ensure_user_data_dirs",
        lambda: ensure_calls.append(True) or False)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert signals == []
    assert stubbed.notifies == []
    assert stubbed.trays == []
    assert ensure_calls == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()
    assert (backup_data / "settings.json").is_file()


def test_main_failed_restore_notice_stops_before_a_replacement_data_dir(
        stubbed, monkeypatch, tmp_path):
    """The manual-recovery wording is fixed before ensure_user_data_dirs
    could create an empty replacement Data folder; the failed restore exits
    before ensure so the next boot can retry, and names this copy's actual
    backup sibling rather than assuming ShamsiTray.old."""
    app_dir = _portable_app_dir(tmp_path)
    custom_app = app_dir.with_name("OtherApp")
    app_dir.rename(custom_app)
    app_dir = custom_app
    _stub_portable_flavor(monkeypatch, app_dir)
    monkeypatch.setattr(
        main_module, "heal_interrupted_update",
        lambda *args, **kwargs: portable_common.HealResult(data_error="denied"))

    ensure_calls = []
    monkeypatch.setattr(
        APP_CONFIG, "ensure_user_data_dirs",
        lambda: ensure_calls.append(True) is None)
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    backup = custom_app.parent / f"{custom_app.name}.old"
    failures = [(args, kwargs) for args, kwargs in stubbed.notifies
                if len(args) > 2 and str(backup) in args[2]]
    assert len(failures) == 1
    assert str(backup) in failures[0][1]["detail"]
    assert ensure_calls == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()


def test_main_updater_launch_failed_restore_exits_without_signal_or_notice(
        stubbed, monkeypatch, tmp_path):
    """An updater-launched boot whose restore failed must not signal
    readiness or show a modal (the updater rolls the apply back) and must
    leave Data absent for the next boot."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    token = "0123456789abcdef" * 2
    monkeypatch.setenv(portable_common.UPDATE_READY_TOKEN_ENV, token)
    monkeypatch.setattr(
        main_module, "heal_interrupted_update",
        lambda *args, **kwargs: portable_common.HealResult(data_error="denied"))
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())
    signals = []
    monkeypatch.setattr(main_module, "signal_update_ready",
                        lambda ready_token: signals.append(ready_token))
    ensure_calls = []
    monkeypatch.setattr(
        APP_CONFIG, "ensure_user_data_dirs",
        lambda: ensure_calls.append(True) is None)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert signals == []
    assert stubbed.notifies == []
    assert stubbed.trays == []
    assert ensure_calls == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()
    assert "denied" in (tmp_path / portable_common.BOOT_LOG_NAME).read_text(
        encoding="utf-8")


def test_main_updater_launch_defers_notices_until_after_readiness_signal(
        stubbed, monkeypatch, tmp_path):
    """The updater-launched successor skips the boot wait/consume, shows its
    tray, signals readiness, and only then surfaces pending modal notices so
    the updater's launch-confirm window is never blocked by one."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    token = "0123456789abcdef" * 2
    monkeypatch.setenv(portable_common.UPDATE_READY_TOKEN_ENV, token)
    heal_calls = []

    def fake_heal(healed_dir, running_version=None, launched_by_updater=False):
        heal_calls.append((healed_dir, running_version, launched_by_updater))
        return portable_common.HealResult(data_restored=True)

    monkeypatch.setattr(main_module, "heal_interrupted_update", fake_heal)
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())
    signal_at = {}

    def fake_signal(ready_token):
        signal_at["token"] = ready_token
        signal_at["tray_shown"] = bool(stubbed.trays and stubbed.trays[0].shown)
        signal_at["notices"] = list(stubbed.notifies)
        return True

    monkeypatch.setattr(main_module, "signal_update_ready", fake_signal)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 0
    assert heal_calls == [(app_dir, APP_CONFIG.APP_VERSION, True)]
    assert stubbed.trays[0].launched_by_updater is True
    assert signal_at["token"] == token
    assert signal_at["tray_shown"] is True
    assert signal_at["notices"] == []           # modal notice deferred
    assert stubbed.notifies                     # and shown right after


def test_main_yields_before_the_lock_while_an_updater_owns_the_marker(
        stubbed, monkeypatch, tmp_path):
    """A manual launch waits before taking the instance lock while the
    updater owns the folder (so it never steals the successor's lock during
    the confirm window); if the updater is still busy at the cap it exits
    without taking the lock, logging, showing a modal, or creating Data."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    monkeypatch.delenv(portable_common.UPDATE_READY_TOKEN_ENV, raising=False)
    monkeypatch.setattr(main_module, "await_update_ready",
                        lambda app_dir: True)
    locks = []
    monkeypatch.setattr(main_module, "QLockFile",
                        lambda path: locks.append(path) or _AcceptingLock())

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert locks == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()
    assert stubbed.notifies == []
    assert stubbed.trays == []


def test_main_stays_quiet_when_there_is_nothing_to_heal(
        stubbed, monkeypatch, tmp_path):
    """A healthy portable boot (Data is right there) heals nothing and says
    nothing about .old at all."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).mkdir()

    with pytest.raises(SystemExit):
        main_module.main()

    assert stubbed.trays                    # booted normally
    assert not any("ShamsiTray.old" in sw for _args, kwargs in stubbed.notifies
                   for sw in [kwargs.get("detail") or ""])


# --- the portable update's own boot ----------------------------------------------

def test_main_announces_the_update_its_handoff_note_proves(
        stubbed, monkeypatch, tmp_path):
    """A boot already running the note's target version announces the swap -
    that is the proof the update landed - and consumes the note. The wording
    carries the release version, the success glyph and no danger tone."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).mkdir()
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")
    portable_common.record_update_handoff(app_dir, "1.4.0", "9.9.9")

    with pytest.raises(SystemExit):
        main_module.main()

    announced = [(args, kwargs) for args, kwargs in stubbed.notifies
                 if len(args) > 2 and "بروزرسانی شد" in args[2]]
    assert len(announced) == 1
    assert "۹.۹.۹" in announced[0][0][2]
    assert announced[0][1].get("danger") is None
    assert announced[0][1].get("glyph") == APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID
    assert not portable_common.update_handoff_path(app_dir).exists()


def test_main_retires_the_backup_after_a_good_boot(stubbed, monkeypatch,
                                                   tmp_path):
    """One good boot is the whole rollback window, so the next start deletes
    the retirement-marked tree - a stray .old otherwise makes the updater
    refuse the next update."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = app_dir.with_name(app_dir.name + ".old")
    backup.mkdir()
    (backup / portable_common.APP_EXE_NAME).write_bytes(b"MZ-old")
    portable_common.write_retired_backup_marker(
        backup, APP_CONFIG.APP_VERSION)
    monkeypatch.setattr(portable_common, "read_file_version",
                        lambda path: (1, 3, 0, 0))

    with pytest.raises(SystemExit):
        main_module.main()

    assert not backup.exists()
    assert app_dir.is_dir()


def test_main_keeps_an_unverified_backup_after_a_good_boot(
        stubbed, monkeypatch, tmp_path):
    """An unrelated .old sibling (no updater retirement proof, or Data still
    inside it) is not this installation's retired tree and survives boot."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = app_dir.with_name(app_dir.name + ".old")
    backup_data = backup / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"user": true}', encoding="utf-8")
    (backup / portable_common.APP_EXE_NAME).write_bytes(b"MZ-old")
    monkeypatch.setattr(portable_common, "read_file_version",
                        lambda path: (1, 3, 0, 0))

    with pytest.raises(SystemExit):
        main_module.main()

    assert (backup_data / "settings.json").is_file()


def test_main_keeps_the_backup_while_a_restore_notice_points_at_it(
        stubbed, monkeypatch, tmp_path):
    """The restore notice sends the user to the same folder the cleanup
    would delete, so a boot that had to restore Data keeps it."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    backup = app_dir.with_name(app_dir.name + ".old")
    backup_data = backup / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":1}', encoding="utf-8")
    (backup_data / portable_common.PENDING_UPDATE_FILE).write_text(
        json.dumps({
            "protocol": portable_common.UPDATER_PROTOCOL_VERSION,
            "state": "staged",
            "updater_temp_path": str(
                portable_common.updater_copy_path(app_dir)),
        }),
        encoding="utf-8")
    (backup / portable_common.APP_EXE_NAME).write_bytes(b"MZ-old")

    with pytest.raises(SystemExit):
        main_module.main()

    assert backup.is_dir()
    assert (app_dir / portable_common.PORTABLE_DATA_DIR_NAME
            / "settings.json").is_file()


def test_main_removes_the_installer_the_boot_proves_it_ran(
        stubbed, monkeypatch, tmp_path):
    """The installed flavor's setup file is deleted by the first boot already
    running the version it installed: the installer relaunches the app, so
    that boot is the proof, and the file's one consumer is gone."""
    import core.update_checker as update_checker_module

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    payload = temp / "ShamsiTraySetup-9.9.9.exe"
    payload.write_bytes(b"MZ-setup")
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")

    from utils.json_settings import JsonSettings

    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    settings.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
                      str(payload))
    settings.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "9.9.9")

    with pytest.raises(SystemExit):
        main_module.main()

    assert not payload.exists()
    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)
    # That same proof is the one moment an installed copy can say the update
    # landed - the portable flavor's confirmation has its own note, this one
    # has nothing else.
    messages = [args[2] for args, _kwargs in stubbed.notifies]
    assert "برنامه با موفقیت به نسخه ۹.۹.۹ بروزرسانی شد." in messages


def test_a_failed_installer_cleanup_stays_quiet_until_a_later_boot_proves_it(
        stubbed, monkeypatch, tmp_path):
    """A matching pending target whose setup file could not be removed yet has
    not been confirmed by cleanup; the generic version-change fallback must
    not announce it now and then let the cleanup boot announce it again."""
    import core.update_checker as update_checker_module

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    payload = temp / "ShamsiTraySetup-9.9.9.exe"
    payload.write_bytes(b"MZ-setup")
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())
    _store_last_run_version(tmp_path, "1.4.0")

    from utils.json_settings import JsonSettings

    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    settings.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
                      str(payload))
    settings.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "9.9.9")

    real_unlink = Path.unlink

    def refusing_unlink(self, *args, **kwargs):
        if Path(self).resolve() == payload.resolve():
            raise PermissionError("still running")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refusing_unlink)
    with pytest.raises(SystemExit):
        main_module.main()

    assert _update_notices(stubbed) == []
    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    assert settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY) == "9.9.9"

    monkeypatch.setattr(Path, "unlink", real_unlink)
    with pytest.raises(SystemExit):
        main_module.main()

    notices = _update_notices(stubbed)
    assert len(notices) == 1
    assert notices[0][0][2] == "برنامه با موفقیت به نسخه ۹.۹.۹ بروزرسانی شد."
    assert not payload.exists()
    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


# --- the lock-before-heal order --------------------------------------------------

def test_main_takes_the_single_instance_lock_before_the_heal(
        stubbed, monkeypatch, tmp_path):
    """The lock-first order: a portable boot acquires the single-instance
    lock BEFORE the heal runs, so a boot racing a live updater's swap cannot
    repair under it."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    order = []

    class RecordingLock:
        LockError = REAL_LOCK_ERRORS

        def __init__(self, _path):
            pass

        def setStaleLockTime(self, ms):
            pass

        def tryLock(self, timeout):
            order.append("lock")
            return True

        def error(self):
            return REAL_LOCK_ERRORS.NoError

    monkeypatch.setattr(main_module, "QLockFile", RecordingLock)

    def recording_heal(_app_dir, running_version=None):
        order.append("heal")
        return portable_common.HealResult()

    monkeypatch.setattr(main_module, "heal_interrupted_update", recording_heal)

    with pytest.raises(SystemExit):
        main_module.main()

    assert order == ["lock", "heal"]


def test_main_contention_skips_the_boot_heal(stubbed, monkeypatch, tmp_path):
    """A second launch under contention never heals: the instance holding
    the lock either has healthy data or ran its own heal at its own boot -
    and healing here could move the store out from under a live updater's
    swap."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    backup_data = app_dir.parent / "ShamsiTray.old" \
        / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":1}', encoding="utf-8")
    (backup_data / portable_common.PENDING_UPDATE_FILE).write_text(
        json.dumps({"state": "staged", "updater_temp_path": ""}),
        encoding="utf-8")

    class LockedLock:
        LockError = REAL_LOCK_ERRORS

        def __init__(self, _path):
            pass

        def setStaleLockTime(self, ms):
            pass

        def tryLock(self, timeout):
            return False

        def error(self):
            return REAL_LOCK_ERRORS.LockFailedError

    monkeypatch.setattr(main_module, "QLockFile", LockedLock)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == portable_common.ALREADY_RUNNING_EXIT
    # Nothing was repaired: the store still rides the backup with its record,
    # and no live Data dir was created ahead of a later real boot.
    assert (backup_data / "settings.json").is_file()
    assert (backup_data / portable_common.PENDING_UPDATE_FILE).is_file()
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()


def test_main_non_contention_lock_failure_still_heals_portable(
        stubbed, monkeypatch, tmp_path):
    """The lock failing WITHOUT contention (a full disk, an unwritable temp)
    says nothing about Data: the portable boot still repairs an interrupted
    update before reporting the lock failure and exiting."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    backup_data = app_dir.parent / "ShamsiTray.old" \
        / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":1}', encoding="utf-8")
    (backup_data / portable_common.PENDING_UPDATE_FILE).write_text(
        json.dumps({
            "protocol": portable_common.UPDATER_PROTOCOL_VERSION,
            "state": "staged",
            "updater_temp_path": str(
                portable_common.updater_copy_path(app_dir)),
        }),
        encoding="utf-8")

    class BrokenLock:
        LockError = REAL_LOCK_ERRORS

        def __init__(self, _path):
            pass

        def setStaleLockTime(self, ms):
            pass

        def tryLock(self, timeout):
            return False

        def error(self):
            return REAL_LOCK_ERRORS.UnknownError

    monkeypatch.setattr(main_module, "QLockFile", BrokenLock)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    # The repair ran before the failure report: the store came back.
    assert (app_dir / portable_common.PORTABLE_DATA_DIR_NAME
            / "settings.json").is_file()
    assert stubbed.notifies and "قفل" in stubbed.notifies[0][0][2]


def test_main_lock_error_failed_restore_leaves_data_absent_and_names_backup(
        stubbed, monkeypatch, tmp_path):
    """A failed restore on the non-contention lock-error path must not let
    ensure_user_data_dirs create an empty replacement Data folder (which
    would make the next boot skip the restore): the danger notice names the
    actual backup sibling and the manual move, never the raw OSError."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    backup_data = app_dir.parent / "ShamsiTray.old" \
        / portable_common.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":1}', encoding="utf-8")

    class BrokenLock:
        LockError = REAL_LOCK_ERRORS

        def __init__(self, _path):
            pass

        def setStaleLockTime(self, ms):
            pass

        def tryLock(self, timeout):
            return False

        def error(self):
            return REAL_LOCK_ERRORS.UnknownError

    monkeypatch.setattr(main_module, "QLockFile", BrokenLock)
    monkeypatch.setattr(
        main_module, "heal_interrupted_update",
        lambda *args, **kwargs: portable_common.HealResult(
            data_error="raw-oserror-text"))
    ensure_calls = []
    monkeypatch.setattr(APP_CONFIG, "ensure_user_data_dirs",
                        lambda: ensure_calls.append(True) or False)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert ensure_calls == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()
    backup = app_dir.parent / f"{app_dir.name}.old"
    failures = [(args, kwargs) for args, kwargs in stubbed.notifies
                if len(args) > 2 and str(backup) in args[2]]
    assert len(failures) == 1
    assert failures[0][1].get("danger") is True
    assert "منتقل" in failures[0][1]["detail"]
    assert "raw-oserror-text" not in failures[0][0][2]
    assert "raw-oserror-text" not in failures[0][1]["detail"]


def test_main_busy_updater_exits_without_repairing_or_creating_data(
        stubbed, monkeypatch, tmp_path):
    """The settle cap expired with the updater still live: the boot must
    exit without restoring, consuming, showing a modal, or creating Data."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    monkeypatch.setattr(
        main_module, "heal_interrupted_update",
        lambda *args, **kwargs: portable_common.HealResult(
            updater_busy=True, apply_settle_reason="deadline"))
    ensure_calls = []
    monkeypatch.setattr(APP_CONFIG, "ensure_user_data_dirs",
                        lambda: ensure_calls.append(True) or False)
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert ensure_calls == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()
    assert stubbed.notifies == []
    assert stubbed.trays == []


def test_main_rechecks_the_owner_after_taking_the_lock(
        stubbed, monkeypatch, tmp_path):
    """A marker published between the pre-lock wait and taking the lock
    makes the boot release the lock and yield again before booting the
    tray (so it never starves the updater's own launch-confirm child)."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    order = []
    ready_calls = []

    def fake_ready(ready_dir):
        ready_calls.append(ready_dir)
        return False

    owner_answers = iter([True, False])
    monkeypatch.setattr(main_module, "await_update_ready", fake_ready)
    monkeypatch.setattr(main_module, "live_update_owner",
                        lambda ready_dir: next(owner_answers))

    class RecordingLock(_AcceptingLock):
        def tryLock(self, timeout):
            order.append("lock")
            return True

        def unlock(self):
            order.append("unlock")

    lock = RecordingLock()
    monkeypatch.setattr(main_module, "QLockFile", lambda path: lock)
    booted = []

    def fake_heal(healed_dir, running_version=None):
        booted.append(True)
        return portable_common.HealResult()

    monkeypatch.setattr(main_module, "heal_interrupted_update", fake_heal)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 0
    assert order == ["lock", "unlock", "lock"]
    assert ready_calls == [app_dir, app_dir]
    assert booted == [True]
    assert stubbed.trays


def test_main_owner_busy_after_lock_unlock_exits_without_booting(
        stubbed, monkeypatch, tmp_path):
    """If the second wait hits the liveness cap, the boot exits nonzero
    without starting the tray or creating Data."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    ready_answers = iter([False, True])
    monkeypatch.setattr(main_module, "await_update_ready",
                        lambda ready_dir: next(ready_answers))
    monkeypatch.setattr(main_module, "live_update_owner", lambda ready_dir: True)
    unlock_calls = []

    class RecordingLock(_AcceptingLock):
        def unlock(self):
            unlock_calls.append(True)

    monkeypatch.setattr(main_module, "QLockFile", lambda path: RecordingLock())
    ensure_calls = []
    monkeypatch.setattr(
        APP_CONFIG, "ensure_user_data_dirs",
        lambda: ensure_calls.append(True) is None)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert unlock_calls == [True]
    assert ensure_calls == []
    assert stubbed.trays == []
    assert stubbed.notifies == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()


def test_main_lock_error_busy_updater_exits_without_creating_data(
        stubbed, monkeypatch, tmp_path):
    """A busy updater on the lock-error path also leaves Data absent and
    exits non-zero without touching the mid-swap tree."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)

    class BrokenLock:
        LockError = REAL_LOCK_ERRORS

        def __init__(self, _path):
            pass

        def setStaleLockTime(self, ms):
            pass

        def tryLock(self, timeout):
            return False

        def error(self):
            return REAL_LOCK_ERRORS.UnknownError

    monkeypatch.setattr(main_module, "QLockFile", BrokenLock)
    monkeypatch.setattr(
        main_module, "heal_interrupted_update",
        lambda *args, **kwargs: portable_common.HealResult(updater_busy=True))
    ensure_calls = []
    monkeypatch.setattr(APP_CONFIG, "ensure_user_data_dirs",
                        lambda: ensure_calls.append(True) or False)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == 1
    assert ensure_calls == []
    assert not (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).exists()
    assert stubbed.notifies == []


# --- the boot handoff (main() exits so the updated tree runs) --------------------

def test_main_passes_the_running_version_to_the_heal(stubbed, monkeypatch,
                                                     tmp_path):
    """The handoff verdict needs this process's own version as the baseline:
    the wiring hands APP_CONFIG.APP_VERSION to the heal."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    seen = {}

    def fake_heal(healed_dir, running_version=None):
        seen["app_dir"] = healed_dir
        seen["running_version"] = running_version
        return portable_common.HealResult()

    monkeypatch.setattr(main_module, "heal_interrupted_update", fake_heal)
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())

    with pytest.raises(SystemExit):
        main_module.main()

    assert seen["app_dir"] == app_dir
    assert seen["running_version"] == APP_CONFIG.APP_VERSION


def test_main_hands_off_to_the_updated_tree(stubbed, monkeypatch, tmp_path):
    """A boot that healed after the updater's swap exits so the updated
    tree runs: the lock is released BEFORE the spawn, the updated exe is
    launched from its own directory, and main() returns instead of booting
    the tray."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    monkeypatch.setattr(main_module, "heal_interrupted_update",
                        lambda healed_dir, running_version=None:
                        portable_common.HealResult(handoff_required=True))
    order = []
    monkeypatch.setattr(main_module, "relaunch_app",
                        lambda launched_dir: order.append(("spawn", launched_dir)))

    lock = _AcceptingLock()
    lock.record_into(order)
    monkeypatch.setattr(main_module, "QLockFile", lambda path: lock)

    rc = main_module.main()

    assert rc == 0
    assert order == ["lock", "unlock", ("spawn", app_dir)]


def test_main_handoff_spawn_failure_notifies_and_exits_six(
        stubbed, monkeypatch, tmp_path):
    """The update IS applied but the spawn failed: a native notice asks the
    user to start the app, and the boot exits 6 so the failure is visible -
    never a silent 0."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    monkeypatch.setattr(main_module, "heal_interrupted_update",
                        lambda healed_dir, running_version=None:
                        portable_common.HealResult(handoff_required=True))

    def refusing_relaunch(_app_dir):
        raise OSError("no process could be created")

    monkeypatch.setattr(main_module, "relaunch_app", refusing_relaunch)
    notices = []
    monkeypatch.setattr(main_module, "_handoff_failure_notice",
                        lambda: notices.append(True))
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())

    with pytest.raises(SystemExit) as exit_info:
        main_module.main()

    assert exit_info.value.code == main_module.HANDOFF_FAILED_EXIT
    assert notices == [True]


def test_main_hands_off_after_a_real_heal_of_a_swapped_tree(
        stubbed, monkeypatch, tmp_path):
    """End-to-end through the REAL heal: the tree on disk was swapped to the
    target while this boot (an older APP_VERSION) waited for the settle -
    main spawns the updated exe with its Popen facts and exits 0, and the
    consumed record stays consumed."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "1.4.0")

    # The staged record the updater left live, with its temp copy inside
    # the (faked) machine tempdir.
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(portable_common, "shared_temp_dir",
                        lambda: temp_dir)
    live_data = app_dir / portable_common.PORTABLE_DATA_DIR_NAME
    live_data.mkdir()
    temp_copy = portable_common.updater_copy_path(app_dir)
    temp_copy.write_bytes(b"MZ-copy")
    record = {"state": "applying", "target_version": "2.0.0.1",
              "updater_temp_path": str(temp_copy)}
    (live_data / portable_common.PENDING_UPDATE_FILE).write_text(
        json.dumps(record), encoding="utf-8")

    # The swapped tree's exe reads as the target; the copy is not running.
    monkeypatch.setattr(portable_common, "read_file_version",
                        lambda path: (2, 0, 0, 1))
    monkeypatch.setattr(portable_common, "_updater_process_alive",
                        lambda path: False)

    popens = []

    class FakePopen:
        def __init__(self, argv, **kwargs):
            popens.append((argv, kwargs))

    monkeypatch.setattr(portable_common.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(main_module, "QLockFile", lambda path: _AcceptingLock())

    rc = main_module.main()

    assert rc == 0
    argv, kwargs = popens[0]
    assert argv == [str(app_dir / portable_common.APP_EXE_NAME)]
    assert kwargs["cwd"] == str(app_dir)
    env = kwargs["env"]
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert not [key for key in env if key.startswith(("_PYI_", "_MEI"))]
    assert not (live_data / portable_common.PENDING_UPDATE_FILE).exists()


# --- the version-change notice --------------------------------------------------

def _store_last_run_version(tmp_path, version):
    from utils.json_settings import JsonSettings

    path = Path(APP_CONFIG.SETTINGS_FILE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    JsonSettings(path).setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY, version)


def _update_notices(stubbed):
    """Every notice that claims something about the app's version: the neutral
    sentence and the success one the update flows use."""
    return [(args, kwargs) for args, kwargs in stubbed.notifies
            if len(args) > 2 and ("نسخه برنامه اکنون" in args[2]
                                  or args[2].startswith("برنامه با موفقیت"))]


def test_main_announces_a_move_up_with_the_success_wording(
        stubbed, monkeypatch, tmp_path):
    """A setup the user ran by hand records no installer target, and a portable
    tree copied into place leaves no handoff note: the store's own last-run
    version is the only witness an update landed, and the boot that finds a
    newer one says so - in the same words the app-driven paths use, because it
    is the same news - then records the new one."""
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")
    _store_last_run_version(tmp_path, "1.4.0")

    with pytest.raises(SystemExit):
        main_module.main()

    notices = _update_notices(stubbed)
    assert len(notices) == 1
    args, kwargs = notices[0]
    assert args[2] == "برنامه با موفقیت به نسخه ۹.۹.۹ بروزرسانی شد."
    assert kwargs.get("detail") is None
    assert kwargs.get("danger") is None
    assert kwargs.get("glyph") == APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID

    from utils.json_settings import JsonSettings

    assert JsonSettings().value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "9.9.9"


def test_main_reports_a_move_down_without_claiming_an_upgrade(
        stubbed, monkeypatch, tmp_path):
    """"Updated to" is a claim about direction: an older build replacing a
    newer one is still worth naming, and the neutral sentence names it without
    lying about which way it went."""
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "1.4.0")
    _store_last_run_version(tmp_path, "9.9.9")

    with pytest.raises(SystemExit):
        main_module.main()

    notices = _update_notices(stubbed)
    assert len(notices) == 1
    args, kwargs = notices[0]
    assert args[2] == "نسخه برنامه اکنون ۱.۴.۰ است."
    assert "۹.۹.۹" in kwargs["detail"]
    assert "بروزرسانی شد" not in args[2]


def test_main_keeps_quiet_when_only_the_spelling_of_the_version_moved(
        stubbed, tmp_path):
    """A tag spells ``1.4.0`` where an exe resource spells ``1.4.0.0``: the
    same release under two spellings is not a change, and announcing one would
    tell the user their app just updated when nothing happened."""
    _store_last_run_version(tmp_path, APP_CONFIG.APP_VERSION + ".0")

    with pytest.raises(SystemExit):
        main_module.main()

    assert _update_notices(stubbed) == []

    from utils.json_settings import JsonSettings

    assert (JsonSettings().value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY)
            == APP_CONFIG.APP_VERSION)


def test_main_keeps_quiet_when_the_version_did_not_move(stubbed, tmp_path):
    """The ordinary second run: the recorded version is this one."""
    _store_last_run_version(tmp_path, APP_CONFIG.APP_VERSION)

    with pytest.raises(SystemExit):
        main_module.main()

    assert _update_notices(stubbed) == []


def test_main_first_run_records_the_version_without_announcing(
        stubbed, tmp_path):
    """No recorded version is a first run, not an update - the boot stays
    silent and seeds the key."""
    with pytest.raises(SystemExit):
        main_module.main()

    assert _update_notices(stubbed) == []

    from utils.json_settings import JsonSettings

    assert (JsonSettings().value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY)
            == APP_CONFIG.APP_VERSION)


def test_main_does_not_double_announce_a_handoff_proven_update(
        stubbed, monkeypatch, tmp_path):
    """The handoff note already says the swap landed, so the generic notice
    stays out of its way: one update, one sentence."""
    app_dir = _portable_app_dir(tmp_path)
    _stub_portable_flavor(monkeypatch, app_dir)
    (app_dir / portable_common.PORTABLE_DATA_DIR_NAME).mkdir()
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")
    portable_common.record_update_handoff(app_dir, "1.4.0", "9.9.9")
    _store_last_run_version(tmp_path, "1.4.0")

    with pytest.raises(SystemExit):
        main_module.main()

    assert len(_update_notices(stubbed)) == 1
    assert "بروزرسانی شد" in _update_notices(stubbed)[0][0][2]


def test_main_treats_a_reinstall_over_retained_data_as_a_fresh_install(
        stubbed, monkeypatch, tmp_path):
    """Uninstalling without removing the data leaves the update marker; the
    next install must seed its own version instead of claiming the app just
    updated, and must forget a stale pending installer without losing any of
    the retained preferences."""
    import core.update_checker as update_checker_module
    from utils.json_settings import JsonSettings

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    stale_payload = temp / "ShamsiTraySetup-9.9.9.exe"
    stale_payload.write_bytes(b"MZ-setup")
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")

    settings_path = Path(APP_CONFIG.SETTINGS_FILE_PATH)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    stored = JsonSettings(settings_path)
    stored.setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY, "1.4.0")
    stored.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY,
                    "catppuccin_latte")
    stored.setValue(APP_CONFIG.TUTORIAL_SHOWN_SETTING_KEY, True)
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
                    str(stale_payload))
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "9.9.9")
    marker = APP_CONFIG.USER_DATA_DIR / APP_CONFIG.UNINSTALLED_MARKER_NAME
    marker.write_text("retained", encoding="utf-8")

    with pytest.raises(SystemExit):
        main_module.main()

    assert _update_notices(stubbed) == []
    reloaded = JsonSettings(settings_path)
    assert reloaded.value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "9.9.9"
    assert (reloaded.value(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY)
            == "catppuccin_latte")
    assert (reloaded.value(APP_CONFIG.TUTORIAL_SHOWN_SETTING_KEY, False,
                           type=bool) is True)
    assert not reloaded.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not reloaded.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)
    assert not stale_payload.exists()
    assert not marker.exists()


def test_main_keeps_the_uninstall_marker_while_reset_writes_are_pending(
        stubbed, monkeypatch, tmp_path):
    """A failed reset write lives only in memory; removing the marker would
    let the next boot load the old bookkeeping and announce an update the
    reset existed to suppress."""
    import core.update_checker as update_checker_module
    from utils.json_settings import JsonSettings

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    stale_payload = temp / "ShamsiTraySetup-9.9.9.exe"
    stale_payload.write_bytes(b"MZ-setup")
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")

    settings_path = Path(APP_CONFIG.SETTINGS_FILE_PATH)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    stored = JsonSettings(settings_path)
    stored.setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY, "1.4.0")
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
                    str(stale_payload))
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "9.9.9")
    marker = APP_CONFIG.USER_DATA_DIR / APP_CONFIG.UNINSTALLED_MARKER_NAME
    marker.write_text("retained", encoding="utf-8")

    def disk_full(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("utils.json_settings.os.replace", disk_full)

    with pytest.raises(SystemExit):
        main_module.main()

    assert _update_notices(stubbed) == []
    assert marker.is_file()
    reloaded = JsonSettings(settings_path)
    assert reloaded.value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "1.4.0"
    assert (reloaded.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
            == str(stale_payload))
    assert (reloaded.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)
            == "9.9.9")


def test_main_retries_marker_cleanup_without_repeating_the_reset(
        stubbed, monkeypatch, tmp_path):
    """If marker deletion fails after the reset persisted, the next boot only
    retries removing that same marker: installer state recorded after the
    reset (a newer setup the user chose to run later) must survive."""
    import core.update_checker as update_checker_module
    from utils.json_settings import JsonSettings

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    stale_payload = temp / "ShamsiTraySetup-9.9.9.exe"
    stale_payload.write_bytes(b"MZ-setup")
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")

    settings_path = Path(APP_CONFIG.SETTINGS_FILE_PATH)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    stored = JsonSettings(settings_path)
    stored.setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY, "1.4.0")
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
                    str(stale_payload))
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "9.9.9")
    marker = APP_CONFIG.USER_DATA_DIR / APP_CONFIG.UNINSTALLED_MARKER_NAME
    marker.write_text("retained", encoding="utf-8")

    real_unlink = Path.unlink

    def refusing_marker_unlink(self, *args, **kwargs):
        if Path(self).resolve() == marker.resolve():
            raise PermissionError("marker held open")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(main_module, "QLockFile", UncontendedLock)
    monkeypatch.setattr(Path, "unlink", refusing_marker_unlink)
    with pytest.raises(SystemExit):
        main_module.main()

    assert marker.is_file()
    assert _update_notices(stubbed) == []
    reloaded = JsonSettings(settings_path)
    assert reloaded.value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "9.9.9"
    assert not stale_payload.exists()
    assert not reloaded.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not reloaded.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)

    newer_payload = temp / "ShamsiTraySetup-10.0.0.exe"
    newer_payload.write_bytes(b"MZ-newer")
    reloaded.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
                      str(newer_payload))
    reloaded.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY,
                      "10.0.0")
    monkeypatch.setattr(Path, "unlink", real_unlink)

    with pytest.raises(SystemExit):
        main_module.main()

    assert not marker.exists()
    assert newer_payload.is_file()
    reloaded = JsonSettings(settings_path)
    assert (reloaded.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
            == str(newer_payload))
    assert (reloaded.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)
            == "10.0.0")
    assert _update_notices(stubbed) == []


def test_main_defers_uninstall_marker_work_until_its_signature_is_readable(
        stubbed, monkeypatch, tmp_path):
    """An unreadable marker state keeps the marker and its bookkeeping
    untouched - no reset, no persisted empty handled signature and no unlink
    attempt - so the reset happens once on a later boot that can identify the
    marker instead of repeating after an empty signature."""
    import core.update_checker as update_checker_module
    from utils.json_settings import JsonSettings

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    stale_payload = temp / "ShamsiTraySetup-9.9.8.exe"
    stale_payload.write_bytes(b"MZ-setup")
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")

    settings_path = Path(APP_CONFIG.SETTINGS_FILE_PATH)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    stored = JsonSettings(settings_path)
    stored.setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY, "9.9.9")
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
                    str(stale_payload))
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "9.9.8")
    marker = APP_CONFIG.USER_DATA_DIR / APP_CONFIG.UNINSTALLED_MARKER_NAME
    marker.write_text("retained", encoding="utf-8")

    real_unlink = Path.unlink
    unlink_attempts = []

    def refusing_marker_unlink(self, *args, **kwargs):
        if Path(self).resolve() == marker.resolve():
            unlink_attempts.append(Path(self))
            raise PermissionError("marker held open")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(main_module, "QLockFile", UncontendedLock)
    monkeypatch.setattr(Path, "unlink", refusing_marker_unlink)
    real_signature = main_module._uninstall_marker_signature
    signatures = iter([""])
    monkeypatch.setattr(
        main_module, "_uninstall_marker_signature",
        lambda path: next(signatures, real_signature(path)))

    with pytest.raises(SystemExit):
        main_module.main()

    assert marker.is_file()
    assert unlink_attempts == []
    assert _update_notices(stubbed) == []
    reloaded = JsonSettings(settings_path)
    assert reloaded.value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "9.9.9"
    assert (reloaded.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
            == str(stale_payload))
    assert (reloaded.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)
            == "9.9.8")
    assert stale_payload.is_file()
    assert not reloaded.value(
        APP_CONFIG.UNINSTALLED_MARKER_HANDLED_SETTING_KEY)

    newer_payload = temp / "ShamsiTraySetup-10.0.0.exe"
    newer_payload.write_bytes(b"MZ-newer")
    reloaded.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
                      str(newer_payload))
    reloaded.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY,
                      "10.0.0")
    monkeypatch.setattr(Path, "unlink", real_unlink)

    with pytest.raises(SystemExit):
        main_module.main()

    assert not marker.exists()
    assert _update_notices(stubbed) == []
    reloaded = JsonSettings(settings_path)
    assert reloaded.value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "9.9.9"
    assert not reloaded.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not reloaded.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)
    assert not newer_payload.exists()


def test_main_defers_the_generic_version_notice_while_the_uninstall_marker_is_unreadable(
        stubbed, monkeypatch, tmp_path):
    """An unreadable retained-data marker defers the generic update notice and
    baseline write too: neither may overwrite the baseline the marker must
    seed once its signature can be read."""
    import core.update_checker as update_checker_module
    from utils.json_settings import JsonSettings

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")
    settings_path = Path(APP_CONFIG.SETTINGS_FILE_PATH)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    stored = JsonSettings(settings_path)
    stored.setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY, "9.9.8")
    marker = APP_CONFIG.USER_DATA_DIR / APP_CONFIG.UNINSTALLED_MARKER_NAME
    marker.write_text("retained", encoding="utf-8")

    monkeypatch.setattr(main_module, "QLockFile", UncontendedLock)
    real_signature = main_module._uninstall_marker_signature
    signatures = iter([""])
    monkeypatch.setattr(
        main_module, "_uninstall_marker_signature",
        lambda path: next(signatures, real_signature(path)))

    with pytest.raises(SystemExit):
        main_module.main()

    assert _update_notices(stubbed) == []
    assert marker.is_file()
    reloaded = JsonSettings(settings_path)
    assert reloaded.value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "9.9.8"
    assert not reloaded.value(
        APP_CONFIG.UNINSTALLED_MARKER_HANDLED_SETTING_KEY)

    with pytest.raises(SystemExit):
        main_module.main()

    assert _update_notices(stubbed) == []
    assert not marker.exists()
    reloaded = JsonSettings(settings_path)
    assert reloaded.value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "9.9.9"


def test_main_resets_again_for_a_later_uninstall_marker(
        stubbed, monkeypatch, tmp_path):
    """A fresh uninstall marker has its own signature even when the previous
    marker's cleanup completed: it gets its own retained-data reset."""
    import core.update_checker as update_checker_module
    from utils.json_settings import JsonSettings

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    monkeypatch.setattr(APP_CONFIG, "APP_VERSION", "9.9.9")
    settings_path = Path(APP_CONFIG.SETTINGS_FILE_PATH)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    marker = APP_CONFIG.USER_DATA_DIR / APP_CONFIG.UNINSTALLED_MARKER_NAME

    stored = JsonSettings(settings_path)
    stored.setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY, "1.4.0")
    marker.write_text("retained", encoding="utf-8")
    monkeypatch.setattr(main_module, "QLockFile", UncontendedLock)
    with pytest.raises(SystemExit):
        main_module.main()
    assert not marker.exists()
    assert JsonSettings(settings_path).value(
        APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "9.9.9"

    # The next install's own pending update is recorded, then that copy is
    # uninstalled without removing data: the new marker must reset it too.
    later_payload = temp / "ShamsiTraySetup-10.0.0.exe"
    later_payload.write_bytes(b"MZ-later")
    stored = JsonSettings(settings_path)
    stored.setValue(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY, "9.9.8")
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY,
                    str(later_payload))
    stored.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, "10.0.0")
    marker.write_text("retained", encoding="utf-8")
    info = marker.stat()
    os.utime(marker, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))

    with pytest.raises(SystemExit):
        main_module.main()

    assert not marker.exists()
    assert not later_payload.exists()
    reloaded = JsonSettings(settings_path)
    assert reloaded.value(APP_CONFIG.LAST_RUN_VERSION_SETTING_KEY) == "9.9.9"
    assert not reloaded.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not reloaded.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)
    assert _update_notices(stubbed) == []

