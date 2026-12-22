"""Delete on a focused day: one event asks, several open the delete submenu."""

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from utils.event_io import make_event_key


def _day_cell(calendar, date):
    return next(cell for row in calendar.day_labels for cell in row
                if cell.jalali_date == date)


def test_delete_on_a_day_without_events_does_nothing(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    QApplication.setActiveWindow(calendar)
    cell = _day_cell(calendar, calendar.current_date)
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(cell, Qt.Key.Key_Delete)
    assert calendar._active_overlay is None
    assert QApplication.focusWidget() is cell


def test_delete_on_a_day_with_one_event_opens_its_confirmation(tray, qtbot):
    calendar = tray.calendar_widget
    date = calendar.current_date
    key = make_event_key(date)
    tray.user_events[key] = {"text": "Test", "recurrence": "none",
                             "remove_after_finish": False}
    calendar.fill_calendar_grid()
    calendar.show()
    QApplication.setActiveWindow(calendar)
    cell = _day_cell(calendar, date)
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(cell, Qt.Key.Key_Delete)
    assert calendar._active_overlay is calendar._remove_overlay
    assert calendar._pending_remove == date


def test_delete_on_a_day_with_several_events_opens_the_delete_submenu(tray, qtbot):
    calendar = tray.calendar_widget
    date = calendar.current_date
    for recurrence in ("none", "yearly"):
        key = make_event_key(date, recurrence)
        tray.user_events[key] = {"text": recurrence, "recurrence": recurrence,
                                 "remove_after_finish": False}
    calendar.fill_calendar_grid()
    calendar.show()
    QApplication.setActiveWindow(calendar)
    cell = _day_cell(calendar, date)
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    # The menu runs its own modal loop; a child timer inspects it from inside
    # that loop and closes it so the test can finish.
    seen = []
    timer = QTimer(cell)
    timer.setSingleShot(True)

    def inspect_and_close():
        menus = [menu for menu in cell.findChildren(QMenu) if menu.isVisible()]
        submenu = next((menu for menu in menus if menu.title() == "حذف رویداد"), None)
        rows = [] if submenu is None else [action.text() for action in submenu.actions()
                                           if not action.isSeparator()]
        seen.append((menus, submenu, submenu is not None and submenu.isVisible(), rows))
        for menu in menus:
            menu.close()

    timer.timeout.connect(inspect_and_close)
    timer.start(50)
    QTest.keyClick(cell, Qt.Key.Key_Delete)
    assert seen
    menus, submenu, open_with_highlight, rows = seen[0]
    assert submenu is not None
    assert open_with_highlight
    assert len(rows) == 2


def _open_remove_overlay(tray, qtbot):
    calendar = tray.calendar_widget
    date = calendar.current_date
    key = make_event_key(date)
    tray.user_events[key] = {"text": "Test", "recurrence": "none",
                             "remove_after_finish": False}
    calendar.fill_calendar_grid()
    calendar.show()
    QApplication.setActiveWindow(calendar)
    cell = _day_cell(calendar, date)
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(cell, Qt.Key.Key_Delete)
    overlay = calendar._remove_overlay
    qtbot.wait(20)
    return calendar, key, overlay


def test_delete_card_enter_agrees(tray, qtbot):
    """Enter on the card the Delete key opened removes the event."""
    calendar, key, overlay = _open_remove_overlay(tray, qtbot)
    assert overlay.isVisible()
    assert QApplication.focusWidget() is overlay.confirm_button
    QTest.keyClick(overlay.confirm_button, Qt.Key.Key_Return)
    assert key not in tray.user_events
    assert not overlay.isVisible()
    assert calendar._pending_remove is None


def test_delete_card_opened_by_keyboard_rings_its_confirm_button(tray, qtbot):
    _calendar, _key, overlay = _open_remove_overlay(tray, qtbot)
    assert overlay.confirm_button.hasFocus()
    assert overlay.confirm_button._keyboard_focused is True
    assert overlay.confirm_button.property("keyboardFocused") is True


def test_delete_card_tab_walk_is_its_two_buttons_only(tray, qtbot):
    """The event preview is reading matter, not a Tab stop."""
    calendar, _key, overlay = _open_remove_overlay(tray, qtbot)
    seen = {QApplication.focusWidget()}
    for _ in range(6):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
        seen.add(QApplication.focusWidget())
    assert seen == {overlay.confirm_button, overlay.cancel_button}
