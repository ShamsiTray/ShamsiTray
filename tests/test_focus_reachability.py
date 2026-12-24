"""Keyboard and mouse reachability for the app's overlays and tray menu."""

import jdatetime
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


def _activate(widget, qtbot):
    widget.activateWindow()
    qtbot.wait(20)
    if (QApplication.platformName() == "offscreen"
            and QApplication.activeWindow() is not widget.window()):
        QApplication.setActiveWindow(widget.window())
    qtbot.wait(20)


def test_escape_dismisses_calendar(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    QTest.keyClick(calendar, Qt.Key.Key_Escape)
    assert not calendar.isVisible()


def test_calendar_notice_takes_focus_and_escape_only_dismisses_notice(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar._present_notice("Test", "Test")
    overlay = calendar._notice_overlay
    qtbot.wait(20)
    assert overlay.confirm_button.hasFocus()
    QTest.keyClick(overlay.confirm_button, Qt.Key.Key_Escape)
    assert not overlay.isVisible()
    assert calendar.isVisible()
    assert not calendar.overlay_blocker.isVisible()


def test_calendar_space_with_card_up_does_not_page_month(tray, qtbot):
    """R13-12: Space on a card must not act on the grid dimmed behind it."""
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    month = (calendar.current_date.year, calendar.current_date.month)
    calendar.left_arrow_btn.setFocus(Qt.FocusReason.OtherFocusReason)
    calendar._present_notice("Test", "Test")
    overlay = calendar._notice_overlay
    qtbot.wait(20)
    assert overlay.confirm_button.hasFocus()
    display_date = calendar.display_date
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Space)
    qtbot.wait(20)
    assert (calendar.current_date.year, calendar.current_date.month) == month
    assert calendar.display_date == display_date
    assert not overlay.isVisible()
    assert calendar.left_arrow_btn.hasFocus()
    assert calendar.left_arrow_btn.property("keyboardFocused") is True


def test_calendar_notice_tab_stays_in_overlay_and_restores_focus(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar.today_btn.setFocus(Qt.FocusReason.OtherFocusReason)
    calendar._present_notice("Test", "Test")
    overlay = calendar._notice_overlay
    for _ in range(5):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
        assert overlay.isAncestorOf(QApplication.focusWidget())
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Escape)
    assert calendar.today_btn.hasFocus()
    assert calendar.today_btn.property("keyboardFocused") is True


def test_keyboard_closed_editor_returns_ringed_focus_to_its_day(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    cell = next(c for row in calendar.day_labels for c in row
                if c.jalali_date == calendar.current_date)
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(cell, Qt.Key.Key_N)
    qtbot.wait(20)
    editor = calendar.event_input_widget
    assert editor.isVisible()
    assert editor.entry_focus.hasFocus()
    QTest.keyClick(editor.entry_focus, Qt.Key.Key_Escape)
    qtbot.wait(20)
    assert not editor.isVisible()
    assert cell.hasFocus()
    assert cell._keyboard_focused is True


def test_calendar_go_to_escape_leaves_calendar_open(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar._open_go_to_date_window()
    window = calendar.go_to_window
    qtbot.wait(20)
    assert window.isVisible()
    # The card's own entry seat holds the keyboard, not the year field (N1):
    # no caret on open, and Tab reaches the pickers from there.
    assert window.entry_focus.hasFocus()
    assert not window.year_input.hasFocus()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Escape)
    assert not window.isVisible()
    assert calendar.isVisible()


def test_go_to_tab_walk_stays_inside_and_escape_releases_blocker(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar._open_go_to_date_window()
    window = calendar.go_to_window
    visited = set()
    for _ in range(12):
        focused = QApplication.focusWidget()
        visited.add(focused)
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        assert window.isAncestorOf(QApplication.focusWidget())
    assert len(visited) >= 3
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not calendar.overlay_blocker.isVisible())
    assert calendar.isVisible()


def test_day_menu_escape_returns_focus_to_calendar(tray, qtbot, monkeypatch):
    from PySide6.QtGui import QContextMenuEvent
    from shiboken6 import isValid

    from ui.widgets.menu_widgets import CenteredTextMenu

    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar.today_btn.setFocus(Qt.FocusReason.OtherFocusReason)
    menus = []

    def show_menu(menu, pos):
        """Stand in for the blocking exec, closing on a real Esc.

        The calendar deletes the menu once exec returns (R13-16), so the
        wrapper must not be touched after the call: only what a closed menu
        left behind is asserted below."""
        menus.append(menu)
        menu.popup(pos)
        QTest.qWait(50)
        QTest.keyClick(menu, Qt.Key.Key_Escape)
        QTest.qWait(50)

    monkeypatch.setattr(CenteredTextMenu, "exec", show_menu)
    cell = next(cell for row in calendar.day_labels for cell in row if cell.jalali_date)
    cell.contextMenuEvent(QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, cell.rect().center(), cell.mapToGlobal(cell.rect().center())))

    menu = menus[-1]
    assert calendar.today_btn.hasFocus()
    qtbot.wait(20)   # the deferred delete lands
    assert not isValid(menu)


@pytest.mark.parametrize("surface", ["calendar", "manager"])
def test_editor_takes_focus_contains_tab_and_esc_cancels(tray, qtbot, surface):
    if surface == "calendar":
        host = tray.calendar_widget
        host.show()
        _activate(host, qtbot)
        host._show_event_input_widget(jdatetime.date.today())
    else:
        tray._open_event_manager()
        host = tray.event_manager_window
        _activate(host, qtbot)
        QTest.mouseClick(host.add_button, Qt.MouseButton.LeftButton)
    editor = host.event_input_widget
    qtbot.wait(20)
    assert editor.isVisible()
    # The overlay owns the keyboard from the moment it opens - on the card's
    # own entry seat, so no caret starts blinking in the box (N1) - and Tab
    # walks the form from there.
    assert editor.entry_focus.hasFocus()
    assert not editor.text_edit.hasFocus()
    assert host.rect().contains(editor.geometry())
    from config import APP_CONFIG

    accent = APP_CONFIG.get_current_palette()["ACCENT_COLOR"].lower()
    idle_border = editor.text_edit.grab().toImage()
    assert (idle_border.pixelColor(idle_border.width() // 2, 0).name().lower()
            != accent)
    # The reading order differs by shape (the manager's add flow shows the date
    # row, so its year field comes first); walk to the box either way.
    for _ in range(10):
        if editor.text_edit.hasFocus():
            break
        QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
        assert editor.isAncestorOf(QApplication.focusWidget())
    assert editor.text_edit.hasFocus()
    focus_border = editor.text_edit.grab().toImage()
    assert (focus_border.pixelColor(focus_border.width() // 2, 0).name().lower()
            == accent)
    editor.cancel_button.setFocus(Qt.FocusReason.OtherFocusReason)
    visited = set()
    for step in range(20):
        focused = QApplication.focusWidget()
        visited.add(focused)
        key = Qt.Key.Key_Tab if step % 2 == 0 else Qt.Key.Key_Backtab
        QTest.keyClick(focused, key)
        assert editor.isAncestorOf(QApplication.focusWidget())
    assert len(visited) >= 2
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Escape)
    assert not editor.isVisible()
    assert host.isVisible()


def test_calendar_editor_escape_discards_draft_and_inner_page_first(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar._show_event_input_widget(jdatetime.date.today())
    editor = calendar.event_input_widget
    QTest.keyClicks(editor.text_edit, "draft")
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Escape)
    assert editor.isVisible()
    assert editor._reminder_stack.currentWidget() is not editor._reminder_scroll
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Escape)
    assert not editor.isVisible()
    assert calendar._editor_draft is None
    assert calendar.isVisible()


def test_escape_cancels_a_restored_calendar_draft(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar._show_event_input_widget(jdatetime.date.today())
    QTest.keyClicks(calendar.event_input_widget.text_edit, "draft")
    calendar.hide()
    assert calendar._editor_draft is not None
    calendar.show()
    _activate(calendar, qtbot)
    editor = calendar.event_input_widget
    assert editor.isVisible() and editor.text_edit.toPlainText() == "draft"
    QTest.keyClick(editor.text_edit, Qt.Key.Key_Escape)
    assert not editor.isVisible()
    calendar.hide()
    calendar.show()
    assert not editor.isVisible()
    assert calendar._editor_draft is None


def test_download_enter_does_not_cancel(qtbot):
    """Enter on a running card must not abort the transfer, and Esc only
    collapses it: a collapse is not an abort either. The card itself only
    asks to hide; the controller decides whether a bubble can take its
    place."""
    from ui.widgets.download_dialog import DownloadUpdateDialog

    dialog = DownloadUpdateDialog("1.2.3")
    qtbot.addWidget(dialog)
    dialog.show()
    _activate(dialog, qtbot)
    canceled, hidden = [], []
    dialog.canceled.connect(lambda: canceled.append(True))
    dialog.hide_requested.connect(lambda: hidden.append(True))
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
        QTest.keyClick(dialog.cancel_button, key)
        assert dialog.isVisible() and not canceled
    QTest.keyClick(dialog.cancel_button, Qt.Key.Key_Escape)
    assert canceled == []
    assert hidden == [True]
    assert dialog.isVisible()


@pytest.mark.parametrize("key", [Qt.Key.Key_Escape, Qt.Key.Key_Return])
def test_tutorial_keyboard_dismissal(qtbot, key):
    from ui.windows.tutorial_window import TutorialWindow

    window = TutorialWindow()
    qtbot.addWidget(window)
    window.show()
    _activate(window, qtbot)
    QTest.keyClick(window, key)
    assert not window.isVisible()


def test_gallery_filter_click_takes_focus_for_arrows(tray, qtbot):
    from ui.widgets.gallery_widgets import FILTER_ORDER

    tray._open_theme_gallery()
    window = tray.theme_gallery_window
    _activate(window, qtbot)
    control = window.filter_control
    target = FILTER_ORDER[1]
    QTest.mouseClick(control, Qt.MouseButton.LeftButton,
                     pos=control._segment_rect(target).center().toPoint())
    assert control.hasFocus(), (
        control.current_filter(), target, control.rect(),
        control._segment_rect(target), QApplication.activeWindow(),
        QApplication.focusWidget())
    QTest.keyClick(control, Qt.Key.Key_Left)
    assert control.current_filter() != target


def test_tray_toggle_activates_on_release_only(tray, qtbot):
    from ui.widgets.checkbox import IconCheckboxActionWidget

    menu = tray.contextMenu()
    menu.popup(menu.pos())
    qtbot.wait(20)
    widget = next(a.defaultWidget() for a in menu.actions()
                  if hasattr(a, "defaultWidget")
                  and isinstance(a.defaultWidget(), IconCheckboxActionWidget))
    try:
        initial = widget.isChecked()
        QTest.mousePress(widget, Qt.MouseButton.LeftButton)
        assert widget.isChecked() == initial
        QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=widget.rect().center())
        assert widget.isChecked() != initial
    finally:
        menu.close()


def test_tray_toggle_drag_out_cancels(tray, qtbot):
    from PySide6.QtCore import QPoint

    from ui.widgets.checkbox import IconCheckboxActionWidget

    menu = tray.contextMenu()
    menu.popup(menu.pos())
    qtbot.wait(20)
    widget = next(a.defaultWidget() for a in menu.actions()
                  if hasattr(a, "defaultWidget")
                  and isinstance(a.defaultWidget(), IconCheckboxActionWidget))
    try:
        initial = widget.isChecked()
        QTest.mousePress(widget, Qt.MouseButton.LeftButton)
        QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=QPoint(-5, -5))
        assert widget.isChecked() == initial
    finally:
        menu.close()


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Space])
def test_tray_toggle_keyboard_activation_stays_open(tray, qtbot, key):
    from ui.widgets.checkbox import IconCheckboxActionWidget

    menu = tray.contextMenu()
    menu.popup(menu.pos())
    qtbot.wait(20)
    action = next(a for a in menu.actions()
                  if hasattr(a, "defaultWidget")
                  and isinstance(a.defaultWidget(), IconCheckboxActionWidget))
    widget = action.defaultWidget()
    try:
        initial = widget.isChecked()
        menu.setActiveAction(action)
        QTest.keyClick(menu, key)
        assert widget.isChecked() != initial
        assert menu.isVisible()
    finally:
        menu.close()


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Space])
def test_tray_toggle_ignores_key_auto_repeat(tray, qtbot, key):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent

    from ui.widgets.checkbox import IconCheckboxActionWidget

    menu = tray.contextMenu()
    menu.popup(menu.pos())
    qtbot.wait(20)
    action = next(a for a in menu.actions()
                  if hasattr(a, "defaultWidget")
                  and isinstance(a.defaultWidget(), IconCheckboxActionWidget))
    widget = action.defaultWidget()
    try:
        initial = widget.isChecked()
        menu.setActiveAction(action)
        QTest.keyClick(menu, key)
        toggled = widget.isChecked()
        assert toggled != initial
        repeated = QKeyEvent(QEvent.Type.KeyPress, key,
                             Qt.KeyboardModifier.NoModifier, "", True, 1)
        QApplication.sendEvent(menu, repeated)
        assert widget.isChecked() == toggled, (
            "holding the key must not toggle the row again")
        assert menu.isVisible()
    finally:
        menu.close()


def test_tray_action_waits_for_release_and_cancels_outside(tray, qtbot):
    from PySide6.QtCore import QPoint

    from ui.widgets.menu_widgets import MenuActionWidget

    menu = tray.contextMenu()
    menu.popup(menu.pos())
    qtbot.wait(20)
    action = next(a for a in menu.actions()
                  if hasattr(a, "defaultWidget")
                  and isinstance(a.defaultWidget(), MenuActionWidget))
    widget = action.defaultWidget()
    fired = []
    widget.triggered.connect(lambda: fired.append(True))
    try:
        QTest.mousePress(widget, Qt.MouseButton.LeftButton)
        assert not fired
        QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=QPoint(-5, -5))
        assert not fired
        QTest.mousePress(widget, Qt.MouseButton.LeftButton)
        QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=widget.rect().center())
        assert fired == [True]
    finally:
        menu.close()


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Space])
def test_tray_action_keyboard_activates_and_closes(tray, qtbot, key):
    from ui.widgets.menu_widgets import MenuActionWidget

    menu = tray.contextMenu()
    menu.popup(menu.pos())
    qtbot.wait(20)
    action = next(a for a in menu.actions()
                  if hasattr(a, "defaultWidget")
                  and isinstance(a.defaultWidget(), MenuActionWidget))
    fired = []
    action.triggered.connect(lambda: fired.append(True))
    try:
        menu.setActiveAction(action)
        QTest.keyClick(menu, key)
        assert fired == [True]
        assert not menu.isVisible()
    finally:
        menu.close()
