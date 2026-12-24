"""Round 15: midnight entry in the reminder clock."""

import datetime

import jdatetime
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui.widgets.event_input import REMINDER_PAST_HINT
from ui.widgets.reminder_controls import TimeField
from utils.date_utils import to_persian_digits


def test_typing_24_in_the_hour_cell_enters_midnight(qtbot):
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.setActiveWindow(field)
    QTest.mouseClick(field._hour_cell, Qt.MouseButton.LeftButton)
    QTest.keyClicks(field._hour_cell, "24")
    assert field.time() == "00:00"
    assert field._minute_cell.hasFocus()


@pytest.mark.parametrize("value,expected", [
    ("24", "00:00"), ("۲۴", "00:00"), ("٢٤", "00:00"),
    ("24:30", "00:30"), ("۲۴:۳۰", "00:30"), ("٢٤:٣٠", "00:30"),
])
def test_pasting_midnight_in_any_digit_system(qtbot, value, expected):
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.setActiveWindow(field)
    QTest.mouseClick(field._hour_cell, Qt.MouseButton.LeftButton)
    QApplication.clipboard().setText(value)
    QTest.keyClick(field._hour_cell, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert field.time() == expected


@pytest.mark.parametrize("value,expected", [("23", "23:00"), ("25", "05:00"),
                                            ("29", "09:00")])
def test_neighboring_typed_hours_keep_their_rules(qtbot, value, expected):
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.setActiveWindow(field)
    QTest.mouseClick(field._hour_cell, Qt.MouseButton.LeftButton)
    QTest.keyClicks(field._hour_cell, value)
    assert field.time() == expected


@pytest.mark.parametrize("host", ["calendar", "manager"])
@pytest.mark.parametrize("entry", ["typed", "paste_hour", "paste_time"])
def test_editor_saves_midnight_from_user_input(tray, qtbot, host, entry):
    date = jdatetime.date.today() + datetime.timedelta(days=20)
    if host == "calendar":
        window = tray.calendar_widget
        window.show()
        window._show_event_input_widget(date)
    else:
        tray._open_event_manager()
        window = tray.event_manager_window
        QTest.mouseClick(window.add_button, Qt.MouseButton.LeftButton)
    editor = window.event_input_widget
    qtbot.waitUntil(editor.isVisible)
    if host == "manager":
        editor.date_row.set_date(date)
    QTest.mouseClick(editor.text_edit.viewport(), Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor.text_edit, "Midnight")
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    if host == "calendar":
        QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    field = editor.time_field
    QTest.mouseClick(field._hour_cell, Qt.MouseButton.LeftButton)
    if entry == "typed":
        QTest.keyClicks(field._hour_cell, "24")
    else:
        QApplication.clipboard().setText("24:30" if entry == "paste_time" else "24")
        QTest.keyClick(field._hour_cell, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    minutes = "30" if entry == "paste_time" else field.time().split(":")[1]
    assert field.time() == f"00:{minutes}"
    assert editor.reminder()["time"] == f"00:{minutes}"
    assert to_persian_digits(f"00:{minutes}") in editor.reminder_hint_label.text()
    assert editor.save_button.isEnabled()
    if host == "calendar":
        QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not editor.isVisible())
    key = date.strftime("%Y-%m-%d")
    assert tray.user_events[key]["reminder"]["time"] == f"00:{minutes}"


@pytest.mark.parametrize("host", ["calendar", "manager"])
def test_midnight_entry_obeys_the_late_reminder_gate(tray, qtbot, monkeypatch, host):
    today = jdatetime.date.today()
    if host == "calendar":
        window = tray.calendar_widget
        window.show()
        window._show_event_input_widget(today)
    else:
        tray._open_event_manager()
        window = tray.event_manager_window
        QTest.mouseClick(window.add_button, Qt.MouseButton.LeftButton)
    editor = window.event_input_widget
    qtbot.waitUntil(editor.isVisible)
    monkeypatch.setattr(editor, "_reminder_now",
                        lambda: datetime.datetime.combine(today.togregorian(),
                                                          datetime.time(10, 0)))
    QTest.mouseClick(editor.text_edit.viewport(), Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor.text_edit, "Midnight")
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    if host == "calendar":
        QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QTest.mouseClick(editor.time_field._hour_cell, Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor.time_field._hour_cell, "24")
    assert editor.reminder()["time"].startswith("00:")
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()
