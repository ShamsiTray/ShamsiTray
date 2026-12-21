"""Closing an in-calendar overlay must return the keyboard to the popup body.

Qt moves focus to the next widget in the tab chain whenever the focused child
is hidden, and reports that move as a Tab walk. The focus ring reads the
reason at face value, so a mouse-only close ended with the accent ring
painted on the month arrow; the body is the popup's keyboard seat now, so
the arrow must stay unringed and untouched. These tests drive the real
overlays with the mouse and assert where focus landed and what painted.
"""

import jdatetime
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

RING_BAND_PX = 2


def _activate(widget, qtbot):
    widget.activateWindow()
    qtbot.wait(20)
    if (QApplication.platformName() == "offscreen"
            and QApplication.activeWindow() is not widget.window()):
        QApplication.setActiveWindow(widget.window())
    qtbot.wait(20)


def _open_calendar(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    _activate(calendar, qtbot)
    return calendar


def _arrow_without_ring(calendar):
    """The next-month arrow as an untouched popup paints it.

    The arrow is the control Qt picks when an overlay's own focused child
    goes away, so it is the one a mouse-only close could ring.
    """
    arrow = calendar.left_arrow_btn
    assert not arrow.hasFocus()
    return arrow, arrow.grab().toImage()


def _ringed_widgets(root):
    return [widget for widget in root.findChildren(QWidget)
            if widget.property("keyboardFocused") is True]


def _assert_settled(calendar, arrow, idle, qtbot):
    focused = QApplication.focusWidget()
    assert focused is calendar, f"focus landed on {focused!r} instead of the popup body"
    assert _ringed_widgets(calendar) == []
    # The ring is a 1px border colour swap: no pixels and no geometry move.
    assert arrow.grab().toImage() == idle


def test_editor_closed_by_mouse_leaves_the_arrow_unringed(tray, qtbot):
    calendar = _open_calendar(tray, qtbot)
    arrow, idle = _arrow_without_ring(calendar)
    geometry = arrow.geometry()

    calendar._show_event_input_widget(jdatetime.date.today())
    editor = calendar.event_input_widget
    qtbot.wait(20)
    assert editor.isVisible()
    assert editor.entry_focus.hasFocus()

    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    qtbot.wait(20)

    assert not editor.isVisible()
    _assert_settled(calendar, arrow, idle, qtbot)
    assert arrow.geometry() == geometry


def test_editor_closed_by_escape_leaves_the_arrow_unringed(tray, qtbot):
    calendar = _open_calendar(tray, qtbot)
    arrow, idle = _arrow_without_ring(calendar)

    calendar._show_event_input_widget(jdatetime.date.today())
    editor = calendar.event_input_widget
    qtbot.wait(20)
    QTest.keyClick(editor.entry_focus, Qt.Key.Key_Escape)
    qtbot.wait(20)

    assert not editor.isVisible()
    _assert_settled(calendar, arrow, idle, qtbot)


def test_go_to_closed_by_mouse_leaves_the_arrow_unringed(tray, qtbot):
    calendar = _open_calendar(tray, qtbot)
    arrow, idle = _arrow_without_ring(calendar)

    calendar._open_go_to_date_window()
    window = calendar.go_to_window
    qtbot.wait(20)
    assert window.isVisible()
    assert window.entry_focus.hasFocus()

    QTest.mouseClick(window.cancel_button, Qt.MouseButton.LeftButton)
    qtbot.wait(20)

    # The card deletes itself on close, so the verdict is read off the calendar.
    assert calendar.go_to_window is None
    assert not calendar.overlay_blocker.isVisible()
    _assert_settled(calendar, arrow, idle, qtbot)


def test_confirm_card_closed_by_mouse_leaves_the_arrow_unringed(tray, qtbot):
    calendar = _open_calendar(tray, qtbot)
    arrow, idle = _arrow_without_ring(calendar)

    calendar._present_notice("Test", "Test")
    overlay = calendar._notice_overlay
    qtbot.wait(20)
    assert overlay.isVisible()

    QTest.mouseClick(overlay.confirm_button, Qt.MouseButton.LeftButton)
    qtbot.wait(20)

    assert not overlay.isVisible()
    assert not calendar.overlay_blocker.isVisible()
    _assert_settled(calendar, arrow, idle, qtbot)
