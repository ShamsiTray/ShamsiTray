"""F11 - state that was decided once must be re-derived (round 13 G8).

Four verdicts in this app were taken once and never revisited: the
always-on-top row flipped a native flag by re-creating the popup's window
(R13-05), the autostart row kept the tick a failed registry write never
made true (R13-32), the holiday viewer kept yesterday's "upcoming" verdicts
(R13-47) and the tutorial destroyed its movie on hide without ever loading
it again (R13-72). Each test drives the real widgets and real input and then
reads the state the user would see.
"""
from contextlib import contextmanager

import jdatetime
from PySide6.QtCore import QEvent, QObject, Qt, QPoint
from PySide6.QtGui import QMovie
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from ui.widgets.checkbox import IconCheckboxActionWidget
from ui.windows import calendar_window as calendar_window_module
from ui.windows.holiday_viewer_window import HolidayRowWidget
from ui.windows.tutorial_window import TutorialWindow

TOP = Qt.WindowType.WindowStaysOnTopHint
AOT_ROW_TEXT = "تقویم همیشه در بالا"
STARTUP_ROW_TEXT = "راه اندازی همراه با سیستم"


# --- helpers ---------------------------------------------------------------------------------


def _row(menu, text: str) -> IconCheckboxActionWidget:
    for widget in menu.findChildren(IconCheckboxActionWidget):
        if widget.text_label.text() == text:
            return widget
    raise AssertionError(f"no {text!r} row in the tray menu")


def _open_popup(tray):
    tray.show_calendar()
    QApplication.processEvents()
    calendar = tray.calendar_widget
    assert calendar.isVisible()
    return calendar


def _open_menu(tray):
    """The tray's menu, popped up; the caller closes it (see ``_popped_menu``)."""
    menu = tray.contextMenu()
    assert menu is not None
    menu.popup(QPoint(120, 120))
    QApplication.processEvents()
    assert menu.isVisible()
    return menu


@contextmanager
def _popped_menu(tray):
    """A popped-up tray menu that is always closed again.

    A menu left visible past its test paints inside the next test's event pump,
    where the previous test's tray (and the actions parented to it) are already
    gone - a setup error in an unrelated test, not a failure of this one.
    """
    menu = _open_menu(tray)
    try:
        yield menu
    finally:
        menu.close()


class _PopupEvents(QObject):
    """Record every Show/Hide the popup's native window goes through."""

    def __init__(self):
        super().__init__()
        self.types = []

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            self.types.append(event.type())
        return False


def _watch(window) -> _PopupEvents:
    spy = _PopupEvents()
    window.installEventFilter(spy)
    return spy


def _band_seam(monkeypatch):
    """Record the temporary topmost moves the popup asks Win32 for (F1a)."""
    calls = []

    def _move(hwnd, enabled):
        calls.append((hwnd, enabled))
        return True

    monkeypatch.setattr(calendar_window_module, "win32_set_topmost", _move)
    return calls


def _heads_up_flags(window) -> bool:
    """The band the live native window is actually in (what the user sees)."""
    handle = window.windowHandle()
    assert handle is not None, "the window must be up to ask about its band"
    return bool(handle.flags() & TOP)


def _as_the_apps_active_window(monkeypatch, window) -> None:
    """Pin the popup's activation premise for the offscreen platform.

    On Windows the tray menu is a popup of this same application, so the
    calendar popup stays the application's active window while the menu is
    open (measured with the menu popped up: ``QApplication.activeWindow()``
    answers the popup). The offscreen platform does not track activation that
    way, and an active window left behind by an earlier test would decide the
    unpinned-not-active dismissal instead of the code under test.
    """
    monkeypatch.setattr(window, "isActiveWindow", lambda: True)


# --- R13-05: the always-on-top row must not tear the open popup down -------------


def test_the_always_on_top_row_leaves_the_open_popup_and_menu_alone(tray, monkeypatch):
    """The tray menu stays open and the popup is not re-created.

    ``setWindowFlags`` hides the native window to change a flag; while that
    window is the application's active one, the hide also deactivates the
    application and Qt closes every open popup - so the row alone dismissed
    the menu it was clicked in, unlike the other three checkbox rows.
    """
    tray._toggle_always_on_top(True)
    tray._setup_context_menu()
    calendar = _open_popup(tray)
    _as_the_apps_active_window(monkeypatch, calendar)
    with _popped_menu(tray) as menu:
        geometry = calendar.geometry()
        spy = _watch(calendar)

        QTest.mouseClick(_row(menu, AOT_ROW_TEXT), Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert tray.always_on_top is False
        assert tray.settings.value(APP_CONFIG.ALWAYS_ON_TOP_SETTING_KEY, None, type=bool) is False
        assert calendar.isVisible()
        assert menu.isVisible()
        assert calendar.geometry() == geometry
        assert spy.types == [], "the popup's window was torn down and re-created"
        assert _heads_up_flags(calendar) is False


def test_pinning_from_the_tray_keeps_the_popup_up_and_in_the_band(tray, monkeypatch):
    """The same row in the other direction: the popup comes into the band."""
    tray._toggle_always_on_top(False)  # the flyout the row is built from
    tray._setup_context_menu()
    calendar = _open_popup(tray)
    _as_the_apps_active_window(monkeypatch, calendar)
    with _popped_menu(tray) as menu:
        geometry = calendar.geometry()
        spy = _watch(calendar)

        QTest.mouseClick(_row(menu, AOT_ROW_TEXT), Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert tray.always_on_top is True
        assert calendar.isVisible()
        assert menu.isVisible()
        assert calendar.geometry() == geometry
        assert spy.types == []
        assert _heads_up_flags(calendar) is True


def test_the_temporary_band_is_never_mistaken_for_the_users_setting(tray, monkeypatch):
    """F1a's band is not the setting: only the setting drives the row.

    An unpinned popup holds the temporary topmost band while its editor is
    open, so the live native window is already topmost when the user turns
    the setting on. The verdict must still be "pinned because the user asked",
    the temporary claim must be handed back to Qt's flag, and turning the
    setting off again must re-derive the claim from the open editor.
    """
    tray._toggle_always_on_top(False)
    tray._setup_context_menu()
    calendar = _open_popup(tray)
    _as_the_apps_active_window(monkeypatch, calendar)
    calls = _band_seam(monkeypatch)
    calendar._show_event_input_widget(calendar.current_date)
    assert calendar.sub_window_topmost is True
    calls.clear()

    with _popped_menu(tray) as menu:
        QTest.mouseClick(_row(menu, AOT_ROW_TEXT), Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert tray.always_on_top is True
        assert calendar._always_on_top is True
        assert _heads_up_flags(calendar) is True
        assert calendar.sub_window_topmost is False
        assert calls == [], "the user's own flag needed no second band move"
        assert calendar.event_input_widget.isVisible()

        # Off again: the editor is still open, so the temporary band comes back
        # without ever becoming the user's setting.
        QTest.mouseClick(_row(menu, AOT_ROW_TEXT), Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert tray.always_on_top is False
        assert calendar._always_on_top is False
        assert calendar.sub_window_topmost is True
        assert calls[-1] == (int(calendar.winId()), True)


# --- R13-32: the autostart row may only show what the registry agreed to ----------


def _seed_autostart(tray, fake_startup_registry, enabled: bool):
    """Put the autostart truth where the row will read it, and rebuild the menu.

    The row is built from the setting, so a test that changes it outside a click
    rebuilds the menu the way the app builds it at boot.
    """
    tray.settings.setValue(APP_CONFIG.AUTO_START_SETTING_KEY, enabled)
    tray.is_open_at_login = enabled
    fake_startup_registry.value = "D:\\ShamsiTray\\ShamsiTray.exe" if enabled else None
    fake_startup_registry.reset()  # the boot's own first-run write is not under test
    tray._setup_context_menu()


def test_a_failed_autostart_write_leaves_the_open_row_showing_the_truth(
        tray, fake_startup_registry):
    """The tick is a claim about Windows; a failed write cannot make it true.

    The old failure branch rebuilt the context menu - a *closed* one - so the
    row the user was still looking at kept the tick it had just taken, and the
    menu it lived in was retired out from under its own loop.
    """
    _seed_autostart(tray, fake_startup_registry, enabled=False)
    fake_startup_registry.fail_writes = True

    with _popped_menu(tray) as menu:
        row = _row(menu, STARTUP_ROW_TEXT)
        assert row.isChecked() is False

        QTest.mouseClick(row, Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert tray.is_open_at_login is False
        assert row.isChecked() is False, "the row kept a state the registry refused"
        assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, None, type=bool) is False
        assert menu.isVisible()
        assert tray.contextMenu() is menu


def test_a_refused_autostart_delete_keeps_the_open_row_ticked(
        tray, fake_startup_registry):
    """The mirror case: an ON preference whose delete fails keeps the tick."""
    _seed_autostart(tray, fake_startup_registry, enabled=True)
    fake_startup_registry.fail_deletes = True

    with _popped_menu(tray) as menu:
        row = _row(menu, STARTUP_ROW_TEXT)

        QTest.mouseClick(row, Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert tray.is_open_at_login is True
        assert row.isChecked() is True
        assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, None, type=bool) is True
        assert tray.contextMenu() is menu


def test_a_successful_autostart_click_flips_the_row_and_persists(
        tray, fake_startup_registry):
    """Control: the verdict must not hold back a write that did succeed."""
    _seed_autostart(tray, fake_startup_registry, enabled=True)

    with _popped_menu(tray) as menu:
        row = _row(menu, STARTUP_ROW_TEXT)
        assert row.isChecked() is True

        QTest.mouseClick(row, Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert tray.is_open_at_login is False
        assert row.isChecked() is False
        assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, None, type=bool) is False
        assert tray.contextMenu() is menu


# --- R13-47: an open holiday viewer re-derives its day verdicts -------------------


def _movable_today(monkeypatch, ymd):
    """Freeze the viewer's clock on a day the test can move (crossing midnight)."""
    from ui.windows import holiday_viewer_window as hv

    state = {"ymd": ymd}

    class FakeDate(jdatetime.date):
        @classmethod
        def today(cls):
            return cls(*state["ymd"])

    monkeypatch.setattr(hv.jdatetime, "date", FakeDate)
    return hv, state


def test_an_open_holiday_viewer_refreshes_across_midnight(tray, monkeypatch):
    """Yesterday's «فردا» must not stay «فردا» once the day has rolled over."""
    hv, state = _movable_today(monkeypatch, (1405, 9, 10))
    viewer = hv.HolidayViewerWindow({1405: {(9, 10): ["روز الف"], (9, 11): ["روز ب"]}})
    tray.holiday_viewer_window = viewer
    viewer.show()
    QApplication.processEvents()

    rows = {row.day_label.text(): row
            for row in viewer.list_container.findChildren(HolidayRowWidget)}
    assert rows["۱۰"].property("next") is True
    assert rows["۱۰"].tag_label.text() == "امروز"
    assert rows["۱۱"].tag_label.text() == "فردا"
    assert rows["۱۰"].is_past is False

    state["ymd"] = (1405, 9, 11)
    tray._on_midnight_timer_triggered()
    QApplication.processEvents()

    rows = {row.day_label.text(): row
            for row in viewer.list_container.findChildren(HolidayRowWidget)}
    assert rows["۱۰"].is_past is True
    assert rows["۱۰"].tag_label is None, "yesterday's row still carried a countdown"
    assert rows["۱۰"].property("next") is False
    assert rows["۱۱"].property("next") is True
    assert rows["۱۱"].tag_label.text() == "امروز"


def test_a_hidden_holiday_viewer_is_left_alone_at_midnight(tray, monkeypatch):
    """Nothing to refresh: a closed viewer is not rebuilt behind the user's back."""
    hv, state = _movable_today(monkeypatch, (1405, 9, 10))
    viewer = hv.HolidayViewerWindow({1405: {(9, 10): ["روز الف"]}})
    tray.holiday_viewer_window = viewer
    viewer.hide()
    row = viewer.list_container.findChildren(HolidayRowWidget)[0]

    state["ymd"] = (1405, 9, 11)
    tray._on_midnight_timer_triggered()
    QApplication.processEvents()

    assert viewer.list_container.findChildren(HolidayRowWidget) == [row]


# --- R13-72: the tutorial's movie survives a hide/show round trip ----------------


def test_the_tutorial_gif_comes_back_after_hide_and_show(qtbot):
    """Hiding tears the movie down; showing must build a running one again."""
    window = TutorialWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()

    first = window.movie
    assert first is not None and first.state() == QMovie.MovieState.Running
    assert window.gif_label.movie() is first

    window.hide()
    QApplication.processEvents()
    assert getattr(window, "movie", None) is None

    window.show()
    QApplication.processEvents()
    assert window.movie is not None
    assert window.movie is not first
    assert window.movie.state() == QMovie.MovieState.Running
    assert window.gif_label.movie() is window.movie


def test_the_tutorial_gif_survives_minimize_and_restore(qtbot):
    """The manager's «showNormal» restore is the app's own reopen path."""
    window = TutorialWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()

    window.showMinimized()
    QApplication.processEvents()
    window.showNormal()
    QApplication.processEvents()

    assert window.movie is not None
    assert window.movie.state() == QMovie.MovieState.Running
    assert window.gif_label.movie() is window.movie
