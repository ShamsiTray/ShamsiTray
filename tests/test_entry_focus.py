"""What holds the keyboard when an overlay opens, and where Tab goes from there.

Both the event editor and the go-to-date card used to open with the caret
blinking in a text box - a control nobody had touched yet, and one that also
took the first Tab stop. The card now owns its own entry seat: focus lands on
the card itself (its zero-size seat), no caret shows, Esc still cancels and the
first Tab walks into the form at the card's reading order. A click on a
non-focusable part of the card must never take the caret away from a box the
user is typing in - Qt hands focus to the nearest focusable ancestor of a
clicked widget, which is exactly why the seat is a widget of its own instead of
the card's focus policy.
"""

import jdatetime
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from ui.widgets.event_input import EventInputWidget, RECURRENCE_NONE


def _activate(widget, qtbot):
    widget.activateWindow()
    qtbot.wait(20)
    if (QApplication.platformName() == "offscreen"
            and QApplication.activeWindow() is not widget.window()):
        QApplication.setActiveWindow(widget.window())
    qtbot.wait(20)


def _open_calendar_editor(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar._show_event_input_widget(jdatetime.date.today())
    qtbot.wait(20)
    return calendar, calendar.event_input_widget


def _open_manager_editor(tray, qtbot):
    tray._open_event_manager()
    manager = tray.event_manager_window
    _activate(manager, qtbot)
    QTest.mouseClick(manager.add_button, Qt.MouseButton.LeftButton)
    qtbot.wait(20)
    return manager, manager.event_input_widget


_HOSTS = {"calendar": _open_calendar_editor, "manager": _open_manager_editor}


@pytest.mark.parametrize("shape", ["calendar", "manager"])
def test_an_opened_editor_holds_the_keyboard_on_its_card(tray, qtbot, shape):
    host, editor = _HOSTS[shape](tray, qtbot)
    assert editor.isVisible()
    assert editor.entry_focus.hasFocus()
    assert QApplication.focusWidget() is not editor.text_edit
    assert not editor.text_edit.hasFocus()


def test_the_text_box_paints_no_focus_border_until_the_user_reaches_it(tray, qtbot):
    """The ring follows the focus: idle on open, accent once Tab enters the box."""
    calendar, editor = _open_calendar_editor(tray, qtbot)
    accent = APP_CONFIG.get_current_palette()["ACCENT_COLOR"].lower()

    def top_border():
        image = editor.text_edit.grab().toImage()
        return image.pixelColor(image.width() // 2, 0).name().lower()

    assert top_border() != accent
    QTest.keyClick(editor.entry_focus, Qt.Key.Key_Tab)
    qtbot.wait(10)
    assert editor.text_edit.hasFocus()
    assert top_border() == accent


def test_typing_on_the_card_waits_for_the_text_box(tray, qtbot):
    calendar, editor = _open_calendar_editor(tray, qtbot)
    QTest.keyClicks(editor.entry_focus, "milk")
    qtbot.wait(10)
    assert editor.text_edit.toPlainText() == ""
    assert editor.isVisible()

    QTest.keyClick(editor.entry_focus, Qt.Key.Key_Tab)
    qtbot.wait(10)
    QTest.keyClicks(editor.text_edit, "milk")
    qtbot.wait(10)
    assert editor.text_edit.toPlainText() == "milk"


@pytest.mark.parametrize("shape", ["calendar", "manager"])
def test_escape_on_the_card_cancels_the_editor(tray, qtbot, shape):
    host, editor = _HOSTS[shape](tray, qtbot)
    QTest.keyClick(editor.entry_focus, Qt.Key.Key_Escape)
    qtbot.wait(20)
    assert not editor.isVisible()
    assert host.isVisible()


@pytest.mark.parametrize("shape", ["calendar", "manager"])
def test_shift_tab_from_the_card_enters_the_form(tray, qtbot, shape):
    host, editor = _HOSTS[shape](tray, qtbot)
    QTest.keyClick(editor.entry_focus, Qt.Key.Key_Backtab)
    qtbot.wait(10)
    focused = QApplication.focusWidget()
    assert focused is not editor.entry_focus
    assert editor.isAncestorOf(focused)


def test_a_restored_draft_opens_with_the_card_focused(tray, qtbot):
    """The draft brings the text back; the caret still waits for the user."""
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar._show_event_input_widget(jdatetime.date.today())
    editor = calendar.event_input_widget
    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor.text_edit, "Buy bread")
    qtbot.wait(10)
    assert editor.text_edit.toPlainText() == "Buy bread"

    calendar.hide()
    calendar.show()
    _activate(calendar, qtbot)

    assert editor.isVisible()
    assert editor.text_edit.toPlainText() == "Buy bread"
    assert editor.entry_focus.hasFocus()
    assert not editor.text_edit.hasFocus()


def test_a_click_in_the_text_box_still_focuses_it(tray, qtbot):
    calendar, editor = _open_calendar_editor(tray, qtbot)
    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert editor.text_edit.hasFocus()
    QTest.keyClicks(editor.text_edit, "milk")
    qtbot.wait(10)
    assert editor.text_edit.toPlainText() == "milk"


def test_a_click_on_a_plain_part_of_the_card_keeps_the_caret_where_it_was(qtbot):
    """The seat's whole point: a click on the card's own furniture - a label,
    a heading, a chip - must not steal the keyboard from an input. (Making the
    CARD focusable did exactly that, because Qt focuses the nearest focusable
    ancestor of the clicked widget.)"""
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    host = QWidget()
    editor = EventInputWidget(reminder_single_line=False)
    editor.setParent(host)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(editor)
    qtbot.addWidget(host)
    host.show()
    host.activateWindow()
    QApplication.processEvents()
    editor.set_data("", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                    reminder={"days_before": 1, "time": "09:00"})
    QApplication.processEvents()

    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert editor.text_edit.hasFocus()
    QTest.keyClicks(editor.text_edit, "draft")
    QTest.mouseClick(editor.title_label, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert editor.text_edit.hasFocus()
    assert editor.text_edit.toPlainText() == "draft"


def test_a_click_on_the_calendar_editor_title_keeps_the_caret_in_the_text_box(
        tray, qtbot):
    """The calendar ancestor is not click-focusable: clicking the editor's
    own furniture must not pull focus out of its text box."""
    calendar, editor = _open_calendar_editor(tray, qtbot)
    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert editor.text_edit.hasFocus()
    QTest.keyClicks(editor.text_edit, "draft")
    QTest.mouseClick(editor.title_label, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert editor.text_edit.hasFocus()
    QTest.keyClicks(editor.text_edit, "2")
    qtbot.wait(10)
    assert editor.text_edit.toPlainText() == "draft2"


# --- the go-to-date card -----------------------------------------------------


def _open_go_to(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    calendar._open_go_to_date_window()
    qtbot.wait(20)
    return calendar, calendar.go_to_window


def test_go_to_date_opens_with_the_card_focused_and_tab_reaches_the_pickers(
        tray, qtbot):
    from tests.accessible_names import unnamed_controls

    calendar, window = _open_go_to(tray, qtbot)
    assert window.isVisible()
    assert window.entry_focus.hasFocus()
    assert not window.year_input.hasFocus()
    assert unnamed_controls(window) == []

    QTest.keyClick(window.entry_focus, Qt.Key.Key_Tab)
    qtbot.wait(10)
    assert window.month_combo.hasFocus()


def test_escape_from_the_go_to_date_card_closes_only_that_card(tray, qtbot):
    calendar, _window = _open_go_to(tray, qtbot)
    QTest.keyClick(calendar.go_to_window.entry_focus, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: calendar.go_to_window is None)
    assert calendar.isVisible()


def test_return_from_the_seat_still_confirms_the_go_to_date(tray, qtbot):
    """The open card no longer parks the caret in the year field, so the
    confirm that used to ride that field's returnPressed must still answer an
    immediate Return."""
    calendar, _window = _open_go_to(tray, qtbot)
    chosen = []
    calendar.go_to_window.date_selected.connect(
        lambda year, month: chosen.append((year, month)))
    QTest.keyClick(calendar.go_to_window.entry_focus, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: calendar.go_to_window is None)
    assert len(chosen) == 1
