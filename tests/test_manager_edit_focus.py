"""The manager's editor hands the keyboard back to the row it was opened from."""

import jdatetime
import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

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
    # A keyboard open owes its control the ring back, not just the focus.
    assert row.edit_button._keyboard_focused


@pytest.mark.parametrize("surface", ["add", "edit"])
def test_a_pointer_close_settles_on_the_window_seat(manager, qtbot, surface):
    """A mouse-only close rings nothing and arms nothing.

    Qt hands the keyboard to the next widget in the tab chain when the
    focused editor child hides, and reports that move as a Tab walk: the
    «افزودن رویداد» button came back ringed after every mouse close, and a
    stray Return then opened a blank editor. The close settles on the
    window's own seat instead - the state the manager opens in - so the ring
    is gone and Return reaches nothing.
    """
    if surface == "add":
        QTest.mouseClick(manager.add_button, Qt.MouseButton.LeftButton)
    else:
        QTest.mouseClick(manager._rows[0].edit_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    editor = manager.event_input_widget
    assert editor.isVisible()
    assert manager._edit_return_focus is None
    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not editor.isVisible())
    assert manager.focusWidget() is manager
    assert not manager.add_button._keyboard_focused
    QTest.keyClick(manager, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert not editor.isVisible()


def test_a_keyboard_add_returns_the_ring_to_its_button(manager, qtbot):
    """A keyboard add started at «افزودن رویداد», so the close ends there."""
    manager.add_button.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert manager.add_button._keyboard_focused
    QTest.keyClick(manager.add_button, Qt.Key.Key_Return)
    editor = manager.event_input_widget
    assert editor.isVisible()
    assert manager._return_focus_widget is manager.add_button
    QTest.keyClick(editor.entry_focus, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: not editor.isVisible())
    assert manager.focusWidget() is manager.add_button
    assert manager.add_button._keyboard_focused


@pytest.mark.parametrize("finish", ["cancel", "save"])
def test_a_pointer_add_close_returns_to_the_window_seat(manager, qtbot, finish):
    QTest.mouseClick(manager.add_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    editor = manager.event_input_widget
    assert editor.isVisible()
    if finish == "save":
        editor.text_edit.setPlainText("Fresh")
        QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    else:
        QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not editor.isVisible())
    assert manager.focusWidget() is manager
    assert not manager.add_button._keyboard_focused


def test_a_row_that_vanished_hands_focus_to_its_neighbour(tray, manager, qtbot):
    second = make_event_key(jdatetime.date.today() + jdatetime.timedelta(days=3))
    tray.user_events[second] = {"text": "Other", "recurrence": "none",
                                "remove_after_finish": False}
    manager.refresh_list()
    gone = "0000-13-01"  # a key no rebuilt row carries
    manager._restore_edit_focus((gone, 0))
    assert manager.focusWidget() is manager._rows[0].edit_button


def _add_second_row(manager, tray) -> str:
    second = make_event_key(jdatetime.date.today() + jdatetime.timedelta(days=3))
    tray.user_events[second] = {"text": "Other", "recurrence": "none",
                                "remove_after_finish": False}
    manager.refresh_list()
    QApplication.processEvents()
    return second


def _answer_delete_ask(window, *, keyboard: bool):
    """Answer the manager's delete confirmation from inside its modal loop."""
    seen = []
    timer = QTimer(window)
    timer.setSingleShot(True)

    def answer():
        dialog = QApplication.activeModalWidget()
        if dialog is None or not dialog.isVisible():
            if not seen:
                timer.start(10)
            return
        seen.append(dialog)
        if keyboard:
            focused = dialog.focusWidget()
            QTest.keyClick(focused, Qt.Key.Key_Return)
        else:
            QTest.mouseClick(dialog.confirm_button, Qt.MouseButton.LeftButton)
        # Offscreen leaves the modal dialog as the active window after it
        # closes; the real desktop hands activation back to the manager
        # before the delete handler resumes.
        window.activateWindow()

    timer.timeout.connect(answer)
    timer.start(50)
    return seen


def test_a_pointer_delete_settles_on_the_manager_seat(tray, manager, qtbot):
    """Deleting a row by mouse must not arm a ringed neighbour.

    Destroying the focused delete glyph makes Qt advance through the tab chain
    with a Tab reason, painting the next row's edit ring as if the keyboard
    had moved there. The pointer delete settles on the manager's own seat
    with no visible ring.
    """
    survivor_key = _add_second_row(manager, tray)
    doomed_key = manager._rows[0].key
    seen = _answer_delete_ask(manager, keyboard=False)
    QTest.mouseClick(manager._rows[0].delete_button,
                     Qt.MouseButton.LeftButton)
    assert seen, "the delete ask never opened"
    assert doomed_key not in tray.user_events
    assert [row.key for row in manager._rows] == [survivor_key]
    assert manager.focusWidget() is manager
    survivor = manager._rows[0]
    assert not survivor.edit_button.hasFocus()
    assert survivor.edit_button.property("keyboardFocused") is not True
    assert [w for w in manager.findChildren(QWidget)
            if w.isVisible()
            and w.property("keyboardFocused") is True] == []


def test_a_keyboard_delete_rings_the_surviving_neighbour(tray, manager, qtbot):
    """A keyboard delete hands its ring back deliberately.

    The deleted row is gone, so the restored target is the surviving row's
    edit action - focused with the shortcut reason so its ring is armed
    without a stale Tab walk.
    """
    survivor_key = _add_second_row(manager, tray)
    doomed_key = manager._rows[0].key
    delete_button = manager._rows[0].delete_button
    delete_button.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert delete_button._keyboard_focused
    seen = _answer_delete_ask(manager, keyboard=True)
    QTest.keyClick(delete_button, Qt.Key.Key_Return)
    assert seen, "the delete ask never opened"
    assert doomed_key not in tray.user_events
    survivor = next(row for row in manager._rows if row.key == survivor_key)
    assert len(manager._rows) == 1
    assert manager.focusWidget() is survivor.edit_button
    assert survivor.edit_button.property("keyboardFocused") is True
