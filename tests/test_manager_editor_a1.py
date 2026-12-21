"""The manager editor follows its content without moving the basic toggle."""
import datetime

import jdatetime
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


def _open(tray, qtbot):
    tray._open_event_manager()
    manager = tray.event_manager_window
    QTest.mouseClick(manager.add_button, Qt.MouseButton.LeftButton)
    editor = manager.event_input_widget
    editor.date_row.set_date(jdatetime.date.today() + datetime.timedelta(days=20))
    qtbot.wait(30)
    return manager, editor


def _global_rect(widget, host):
    point = widget.mapTo(host, QPoint(0, 0))
    return point.x(), point.y(), widget.width(), widget.height()


def test_basic_reminder_toggle_keeps_the_checkbox_and_text_box_in_place(tray, qtbot):
    manager, editor = _open(tray, qtbot)
    checkbox = editor.reminder_checkbox
    editor.text_edit.setFocus()
    QTest.keyClicks(editor.text_edit, "Sample event")
    off = editor.geometry()
    text_off = _global_rect(editor.text_edit, manager)
    checkbox_off = _global_rect(checkbox, manager)
    assert off.top() == type(manager).EDITOR_PREFERRED_TOP_PX
    assert editor.text_edit.height() <= 4 * QFontMetricsF(editor.text_edit.font()).lineSpacing() + 2
    for checked in (True, False, True, False):
        QTest.mousePress(checkbox, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert checkbox.isChecked() is checked
        assert _global_rect(checkbox, manager) == checkbox_off
        assert _global_rect(editor.text_edit, manager) == text_off
        QTest.mouseRelease(checkbox, Qt.MouseButton.LeftButton)
        qtbot.wait(20)
        assert checkbox.isChecked() is checked
        assert editor.text_edit.toPlainText() == "Sample event"
        assert editor.geometry().top() == off.top()
        assert (editor.height() > off.height()) is checked
    assert editor.geometry() == off


def test_daily_row_grows_within_the_window_and_returns_to_the_basic_position(tray, qtbot):
    manager, editor = _open(tray, qtbot)
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    qtbot.wait(20)
    basic = editor.geometry()
    text_basic = _global_rect(editor.text_edit, manager)
    QTest.mouseClick(editor.lead_picker._chips[7], Qt.MouseButton.LeftButton)
    qtbot.wait(30)
    assert editor.daily_row.isVisible()
    assert editor.geometry().top() < basic.top()
    assert manager.rect().adjusted(8, 8, -8, -8).contains(editor.geometry())
    assert editor.save_button.isVisibleTo(editor)
    QTest.mouseClick(editor.daily_checkbox, Qt.MouseButton.LeftButton)
    assert editor.daily_checkbox.isChecked()
    QTest.mouseClick(editor.lead_picker._chips[0], Qt.MouseButton.LeftButton)
    qtbot.wait(30)
    assert not editor.daily_row.isVisible()
    assert editor.geometry() == basic
    assert _global_rect(editor.text_edit, manager) == text_basic
