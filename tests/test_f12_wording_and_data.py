"""Wording and data: one string or one predicate each, changed through the
module that owns it.

Covers the tray tooltip's section headers, the update popup's badge, caption
and notice keys, the portable refusal's user-facing sentence, the holiday
store's digit system, the tutorial's title, fallback and direction, and the
year fields' digit class. The last test is the guard: a retired string must
never come back.

The calendar header's month title and Gregorian date line are not a defect -
they answer different questions (see ``test_calendar_window.py``).
"""
import json
import re
import zipfile
from html import unescape
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import portable_common as pc
from config import APP_CONFIG
from core import app_controller as controller_module
from core import portable_update
from core.app_controller import SystemTrayIcon
from ui.widgets.event_input import EventInputWidget
from ui.widgets.go_to_date import GoToDateWindow
from ui.windows.converter_window import DateConverterWindow
from ui.windows.holiday_viewer_window import (HolidayRowWidget,
                                              HolidayViewerWindow,
                                              split_lunar_date)
from ui.windows.tutorial_window import TutorialWindow
from utils.holiday_io import parse_holidays

PERSIAN_DIGITS = set(APP_CONFIG.PERSIAN_DIGITS)
LATIN_DIGITS = set("0123456789")
ARABIC_INDIC_DIGITS = set("٠١٢٣٤٥٦٧٨٩")


# --- helpers ---------------------------------------------------------------------------------


def _capture_update_popup(tray, monkeypatch):
    """Build the update popup without a modal loop and hand back the dialog."""
    captured = {}

    def fake_exec_centered(self, parent=None, screen=None):
        captured["dialog"] = self
        self.choice = None
        return 0

    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered",
                        fake_exec_centered)
    tray._update_dialog_open = False
    tray._show_update_popup("9.9.9", "http://example.invalid/x.zip", "sha")
    return captured["dialog"]


def _capture_notify(monkeypatch):
    calls = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: calls.append((a, k))))
    return calls


def _valid_zip(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("ShamsiTray.exe", b"stub")
    return path


def _portable_app_dir(tmp_path: Path) -> Path:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / pc.PORTABLE_MARKER_FILE).write_bytes(b"")
    (app_dir / pc.APP_EXE_NAME).write_bytes(b"stub app")
    (app_dir / pc.UPDATER_EXE_NAME).write_bytes(b"stub updater")
    (app_dir / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    (tmp_path / "Temp").mkdir(exist_ok=True)
    return app_dir


# --- a section header must never outlive its text -------------------------------


def test_a_long_event_never_leaves_a_dangling_section_header(tray):
    """The 157-character event case from the report: the cap used to pop the
    text and keep «رویداد:» as the tooltip's last line."""
    import jdatetime

    today = jdatetime.date.today()
    tray.add_user_event(today, "ا" * 157, "none", False)
    try:
        tray.update_tray_icon(force=True)
        tooltip = tray.toolTip()
        assert not tooltip.rstrip().endswith("رویداد:")
        assert not tooltip.rstrip().endswith("رویدادها:")
        assert not tooltip.rstrip().endswith("تعطیلی:")
    finally:
        tray.remove_user_event(today)


@pytest.mark.parametrize("header", ["رویداد:", "رویدادها:", "تعطیلی:"])
def test_fit_tooltip_drops_a_header_together_with_its_last_line(header):
    identity = ["جمعه", "1405/09/06", "\u200f۰۶ آذر ۱۴۰۵"]
    fitted = SystemTrayIcon._fit_tooltip(identity + [header, "x" * 157])
    assert fitted.splitlines()[-1] != header
    assert len(fitted) <= 127


def test_fit_tooltip_keeps_a_header_whose_text_survives():
    """The pairing rule only drops a header when its content goes with it."""
    identity = ["جمعه", "1405/09/06", "\u200f۰۶ آذر ۱۴۰۵"]
    fitted = SystemTrayIcon._fit_tooltip(identity + ["رویداد:", "کوتاه"])
    assert fitted.endswith("رویداد:\nکوتاه")


# --- the badge takes the accent, «نادیده گرفتن» stays the only red ----------------


def test_the_update_badge_takes_the_accent_and_ignore_stays_the_only_red(tray, monkeypatch):
    dialog = _capture_update_popup(tray, monkeypatch)
    palette = APP_CONFIG.get_current_palette()
    badge = dialog.icon_badge.styleSheet()
    assert palette["ACCENT_COLOR"] in badge
    assert palette["HOLIDAY_COLOR"] not in badge
    kinds = [kind for _text, kind, _display in dialog._actions]
    assert kinds.count("danger") == 1
    assert dialog._actions[1] == ("نادیده گرفتن", "danger", "نادیده گرفتن")


# --- the ghost choice must say what it does -------------------------------------


def test_the_ghost_choice_says_what_it_does(tray, monkeypatch):
    """«بعداً یادآوری کن» promised a reminder the round never schedules; the
    stamp means «ask again tomorrow»."""
    dialog = _capture_update_popup(tray, monkeypatch)
    assert dialog._actions[2] == ("فردا دوباره بپرس", "ghost", "فردا دوباره بپرس")


# --- one notice per fact ---------------------------------------------------------


def test_the_download_failure_card_is_one_short_sentence(tray, monkeypatch):
    """The failed-download card says the cause once and offers the two ways
    out - a retry and the releases page - instead of a paragraph to read."""
    chosen = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "choose",
                        staticmethod(lambda *a, **k: chosen.append((a, k))))
    tray._on_download_failed("timeout")

    assert len(chosen) == 1
    _args, kwargs = chosen[0]
    assert "\n" not in kwargs["detail"]
    assert len(kwargs["detail"]) <= 90
    captions = [caption for caption, _kind in kwargs["actions"]]
    assert captions[0] == "دوباره تلاش کن"
    assert "صفحه Releases" in captions
    assert [kind for _c, kind in kwargs["actions"]].count("accent") == 1


def test_a_portable_refusal_is_persian_and_carries_no_paths(tray, monkeypatch, tmp_path):
    calls = _capture_notify(monkeypatch)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", tmp_path)
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: True))

    def refuse(*_args, **_kwargs):
        raise portable_update.PortableApplyError(
            "فایل بروزرسانی خوانده نشد.",
            technical=r"the downloaded update zip is unreadable: C:\Users\x.zip")

    monkeypatch.setattr(controller_module.portable_update, "stage_and_launch", refuse)
    tray._offer_portable_apply(r"C:\Users\x.zip", "9.9.9")

    assert len(calls) == 1
    _args, kwargs = calls[0]
    detail = kwargs["detail"]
    assert detail == "فایل بروزرسانی خوانده نشد."
    assert "C:\\" not in detail and "/" not in detail and ".exe" not in detail
    assert not re.search(r"[A-Za-z]", detail), "the notice must not fall back to English"
    assert kwargs["key"] == controller_module.PORTABLE_APPLY_NOTICE_KEY


def test_every_portable_refusal_has_a_persian_reason(tmp_path, monkeypatch):
    """Every refusal path carries a Persian sentence for the user while the
    exception text stays the technical fact the log needs."""
    app_dir = _portable_app_dir(tmp_path)
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: tmp_path / "Temp")
    good_zip = _valid_zip(tmp_path / "update.zip")
    good_sha = pc.sha256_file(good_zip)
    missing_zip = tmp_path / "gone.zip"
    monkeypatch.setattr(portable_update, "_launch", lambda argv: None)

    def unreadable():
        portable_update.stage_and_launch(app_dir, missing_zip, "9.9.9", good_sha)

    def missing_marker():
        marked = app_dir / pc.PORTABLE_MARKER_FILE
        marked.unlink()
        try:
            portable_update.stage_and_launch(app_dir, good_zip, "9.9.9", good_sha)
        finally:
            marked.write_bytes(b"")

    def missing_updater():
        updater = app_dir / pc.UPDATER_EXE_NAME
        updater.unlink()
        try:
            portable_update.stage_and_launch(app_dir, good_zip, "9.9.9", good_sha)
        finally:
            updater.write_bytes(b"stub updater")

    def missing_digest():
        portable_update.stage_and_launch(app_dir, good_zip, "9.9.9", "")

    def wrong_digest():
        portable_update.stage_and_launch(app_dir, good_zip, "9.9.9", "00" * 32)

    def staging_refused():
        with monkeypatch.context() as m:
            m.setattr(portable_update.shutil, "copy2",
                      lambda *a, **k: (_ for _ in ()).throw(OSError(13, "denied")))
            portable_update.stage_and_launch(app_dir, good_zip, "9.9.9", good_sha)

    def record_refused():
        with monkeypatch.context() as m:
            m.setattr(pc, "write_pending_record",
                      lambda *a, **k: (_ for _ in ()).throw(OSError(13, "denied")))
            portable_update.stage_and_launch(app_dir, good_zip, "9.9.9", good_sha)

    def launch_refused():
        with monkeypatch.context() as m:
            m.setattr(portable_update, "_launch",
                      lambda *a, **k: (_ for _ in ()).throw(OSError(5, "refused")))
            portable_update.stage_and_launch(app_dir, good_zip, "9.9.9", good_sha)

    for trigger in (unreadable, missing_marker, missing_updater, missing_digest,
                    wrong_digest, staging_refused, record_refused, launch_refused):
        with pytest.raises(portable_update.PortableApplyError) as excinfo:
            trigger()
        reason = excinfo.value.user_message
        assert reason, "every refusal must carry a user-facing sentence"
        assert not re.search(r"[A-Za-z]", reason), reason
        assert "\\" not in reason and "/" not in reason, reason
        assert ".exe" not in reason.lower(), reason


# --- one digit system in the holiday data ---------------------------------------


def test_the_bundled_holiday_store_carries_one_digit_system():
    payload = json.loads(APP_CONFIG.HOLIDAYS_FILE_PATH.read_text(encoding="utf-8"))
    offenders = []
    for year, entries in payload["holidays"].items():
        for month_day, descriptions in entries.items():
            for description in ([descriptions] if isinstance(descriptions, str)
                                else descriptions):
                if LATIN_DIGITS & set(description) or ARABIC_INDIC_DIGITS & set(description):
                    offenders.append(f"{year}/{month_day}: {description}")
    assert offenders == [], offenders
    # The version stays where it is on purpose: the digit normalization is a
    # formatting fix, and an existing install keeps its own copy of the store
    # until the next real data release replaces it.
    assert payload["version"] == 140500


def test_the_store_seam_normalizes_every_digit_system():
    """One seam, every consumer: a stored or downloaded copy that still carries
    Arabic-Indic or Latin numerals is parsed to Persian, so the viewer, the
    calendar's tooltip and its accessible name cannot disagree."""
    data, skipped = parse_holidays({"1407": {"3-14": ["تاسوعای حسینی [ ٩ محرم ]",
                                                 "قیام 15 خرداد"]}})
    assert skipped == 0
    names = data[1407][(3, 14)]
    assert names == ["تاسوعای حسینی [ ۹ محرم ]", "قیام ۱۵ خرداد"]
    assert split_lunar_date(names[0]) == ("تاسوعای حسینی", "۹ محرم")
    assert split_lunar_date(names[1]) == ("قیام ۱۵ خرداد", "")


def test_the_viewer_renders_persian_digits_from_a_mixed_store(qtbot):
    cache, _skipped = parse_holidays(
        {"1407": {"3-14": ["تاسوعای حسینی [ ٩ محرم ]", "قیام 15 خرداد"]}})
    window = HolidayViewerWindow(cache)
    qtbot.addWidget(window)
    window.year_combo.setCurrentIndex(window.year_combo.findData(1407))
    rows = window.list_container.findChildren(HolidayRowWidget)
    assert len(rows) == 1
    html = rows[0].title_label.text()
    painted = unescape(re.sub(r"<[^>]+>", "", html))
    assert not (LATIN_DIGITS & set(painted)), painted
    assert not (ARABIC_INDIC_DIGITS & set(painted)), painted
    assert "۹ محرم" in painted and "۱۵ خرداد" in painted
    window.close()


# --- the tutorial --------------------------------------------------------


def test_the_tutorial_title_and_accessible_name_are_persian(qtbot):
    window = TutorialWindow()
    qtbot.addWidget(window)
    assert window.windowTitle() == "خوش آمدید"
    assert window.accessibleName() == "خوش آمدید"
    window._close_tutorial()


def test_the_tutorial_fallback_text_is_persian(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(APP_CONFIG, "TUTORIAL_GIF_PATH", tmp_path / "gone.gif")
    window = TutorialWindow()
    qtbot.addWidget(window)
    assert window.gif_label.text() == "تصویر آموزش پیدا نشد."
    assert not re.search(r"[A-Za-z]", window.gif_label.text())


def test_the_tutorial_stays_rtl_whatever_the_app_default_is(qtbot):
    """The app is RTL throughout; the window must not inherit a different
    direction from whatever hosts it."""
    previous = QApplication.layoutDirection()
    QApplication.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
    try:
        window = TutorialWindow()
        qtbot.addWidget(window)
        assert window.layoutDirection() == Qt.LayoutDirection.RightToLeft
        window.show()
        assert window.message_label.alignment() & Qt.AlignmentFlag.AlignHCenter
        window._close_tutorial()
    finally:
        QApplication.setLayoutDirection(previous)


# --- the year fields accept every digit system the app normalizes ----------------


def _enter_year(window, payload):
    """Latin digits are typed; the other two systems arrive as a paste, which
    is how they reach the field in practice - and ``QTest.keyClicks`` cannot
    carry a non-ASCII character (PySide6 aborts the process inside it)."""
    window.year_input.clear()
    window.year_input.setFocus()
    if payload.isascii():
        QTest.keyClicks(window.year_input, payload)
        return
    QGuiApplication.clipboard().setText(payload)
    QTest.keyClick(window.year_input, Qt.Key.Key_V,
                   Qt.KeyboardModifier.ControlModifier)


@pytest.mark.parametrize("typed", ["1405", "۱۴۰۵", "١٤٠٥"])
def test_the_shared_year_validator_accepts_every_digit_system(qtbot, typed):
    """The year is read through ``int()``, which accepts all three systems;
    a validator that refuses one of them refuses a paste the app can read."""
    goto = GoToDateWindow()
    editor = EventInputWidget()
    converter = DateConverterWindow()
    for window in (goto, editor, converter):
        qtbot.addWidget(window)
    probes = ((goto, goto), (editor, editor.date_row), (converter, converter))
    for window, probe in probes:
        _enter_year(window, typed)
        assert window.year_input.text() == typed, (
            f"{type(window).__name__} refused {typed!r}")
        assert probe._year_is_submittable(), (
            f"{type(window).__name__} does not read {typed!r} as a year")


# --- the retired strings must never come back --------------------------------------------


def test_retired_strings_never_come_back():
    """One guard for the wording this round retires."""
    retired = {
        "بعداً یادآوری کن": "the ghost choice was reworded",
        "لطفاً سال را وارد کنید.": "the unreachable message was removed",
        "Welcome Guide": "the tutorial took a Persian title",
        "GIF file not found.": "the fallback took Persian wording",
    }
    sources = list((Path(APP_CONFIG.PROJECT_ROOT) / "src").rglob("*.py"))
    assert sources
    found = []
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for string, why in retired.items():
            if string in text:
                found.append(f"{path.name}: {string!r} ({why})")
    assert found == [], found
