"""The manager's editor hands the keyboard back to the row it was opened from."""

import jdatetime
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from utils.event_io import make_event_key


@pytest.fixture
def manager(tray, qtbot):
    key = make_event_key(jdatetime.date.today() + jdatetime.timedelta(days=2))
    tray.user_events[key] = {"text": "Test", "recurrence": "none",
                             "remove_after_finish": False}
    tray._open_event_manager()
    window = tray.event_manager_window
    # The keyboard path under test needs the window genuinely active: an
    # inactive window records its focus child but sends no FocusIn, and the
    # manager's return-focus rule reads the focus reason the button saw.
    window.activateWindow()
    qtbot.wait(20)
    if (QApplication.platformName() == "offscreen"
            and QApplication.activeWindow() is not window):
        QApplication.setActiveWindow(window)
    qtbot.wait(20)
    return window


# The rows' focus is read off the manager's own window: activation arrives as
# a queued event, so the application-level focus read can still answer None in
# a long run even though the window's focus widget is the row.
@pytest.mark.parametrize("finish", ["cancel", "save"])
def test_keyboard_edit_returns_to_the_rebuilt_row(manager, qtbot, finish):
    key = manager._rows[0].key
    # Walk the keyboard onto the row: a button that already holds focus gets no
    # FocusIn at all, and the manager's return-focus rule is "the keyboard
    # opened this editor" - so focus has to be elsewhere first.
    manager.add_button.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    button = manager._rows[0].edit_button
    button.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert button.hasFocus()
    assert button._keyboard_focused
    QTest.keyClick(button, Qt.Key.Key_Return)
    editor = manager.event_input_widget
    assert editor.isVisible()
    assert manager._edit_return_focus == (key, 0)
    if finish == "save":
        editor.text_edit.setPlainText("Changed")
        QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    else:
        QTest.keyClick(editor.entry_focus, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not editor.isVisible())
    row = next(row for row in manager._rows if row.key == key)
    assert manager.focusWidget() is row.edit_button


def test_a_row_that_vanished_hands_focus_to_its_neighbour(tray, manager, qtbot):
    second = make_event_key(jdatetime.date.today() + jdatetime.timedelta(days=3))
    tray.user_events[second] = {"text": "Other", "recurrence": "none",
                                "remove_after_finish": False}
    manager.refresh_list()
    gone = "0000-13-01"  # a key no rebuilt row carries
    manager._restore_edit_focus((gone, 0))
    assert manager.focusWidget() is manager._rows[0].edit_button


def test_a_mouse_edit_does_not_force_row_focus(manager):
    row = manager._rows[0]
    QTest.mouseClick(row.edit_button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(manager.event_input_widget.cancel_button, Qt.MouseButton.LeftButton)
    assert manager.focusWidget() is not row.edit_button
