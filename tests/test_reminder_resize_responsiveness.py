"""The reminder checkbox resizes its editor during the press."""
import datetime

import jdatetime
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


@pytest.mark.parametrize("host", ["calendar", "manager"])
def test_reminder_checkbox_resizes_on_press(tray, qtbot, host):
    if host == "calendar":
        window = tray.calendar_widget
        window.show()
        window._show_event_input_widget(jdatetime.date.today() + datetime.timedelta(days=20))
    else:
        tray._open_event_manager()
        window = tray.event_manager_window
        QTest.mouseClick(window.add_button, Qt.MouseButton.LeftButton)
    editor = window.event_input_widget
    qtbot.waitUntil(editor.isVisible)
    checkbox = editor.reminder_checkbox
    assert checkbox.isEnabled()
    assert not checkbox.isChecked()
    before = editor.height()
    box_before = editor.text_edit.height()
    checkbox_before = checkbox.mapTo(window, QPoint(0, 0))
    QTest.mousePress(checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    during = editor.height()
    box_during = editor.text_edit.height()
    QTest.mouseRelease(checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert checkbox.isChecked()
    if host == "calendar":
        assert during > before
    else:
        assert during > before
        assert box_during == box_before
        assert checkbox.mapTo(window, QPoint(0, 0)) == checkbox_before
    grown = editor.height()
    box_grown = editor.text_edit.height()
    QTest.mousePress(checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    during = editor.height()
    box_during = editor.text_edit.height()
    QTest.mouseRelease(checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert not checkbox.isChecked()
    if host == "calendar":
        assert during < grown
    else:
        assert during < grown
        assert box_during == box_grown
        assert checkbox.mapTo(window, QPoint(0, 0)) == checkbox_before
