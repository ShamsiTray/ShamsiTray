"""The manager editor grows from its balanced anchor as content needs room."""

import datetime

import jdatetime
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

MARGIN = 8


def _open_editor(tray, qtbot):
    tray._open_event_manager()
    manager = tray.event_manager_window
    manager.activateWindow()
    qtbot.wait(20)
    QTest.mouseClick(manager.add_button, Qt.MouseButton.LeftButton)
    qtbot.wait(20)
    return manager, manager.event_input_widget


def _click(widget, qtbot):
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
    qtbot.wait(20)


def _rect(editor):
    return editor.geometry().getRect()


def _outside(editor):
    """Visible controls whose rect leaves the editor's own rect."""
    outside = []
    for child in editor.findChildren(QWidget):
        if not child.isVisible() or child.size().isEmpty():
            continue
        origin = child.mapTo(editor, QPoint(0, 0))
        rect = QRect(origin, child.size())
        if not editor.rect().contains(rect):
            outside.append((child.objectName() or type(child).__name__,
                            rect.getRect()))
    return outside


def test_basic_toggle_keeps_its_anchor_and_larger_states_fit(tray, qtbot):
    manager, editor = _open_editor(tray, qtbot)
    editor.date_row.set_date(jdatetime.date.today() + datetime.timedelta(days=20))
    assert editor.isVisible()
    off = _rect(editor)
    assert off[1] == manager.EDITOR_PREFERRED_TOP_PX

    _click(editor.reminder_checkbox, qtbot)
    assert editor.reminder_checkbox.isChecked()
    basic = _rect(editor)
    assert basic[1] == off[1] and basic[3] > off[3]

    _click(editor.lead_picker._chips[7], qtbot)
    assert editor.daily_row.isVisible()
    daily = _rect(editor)
    assert daily[1] <= basic[1]
    assert manager.rect().adjusted(MARGIN, MARGIN, -MARGIN, -MARGIN).contains(editor.geometry())
    _click(editor.lead_picker._custom_chip, qtbot)
    assert _rect(editor) == daily
    _click(editor.daily_checkbox, qtbot)
    assert editor.daily_checkbox.isChecked()
    assert _rect(editor) == daily
    _click(editor.daily_checkbox, qtbot)
    assert _rect(editor) == daily

    hour_cell = editor.time_field._hour_cell
    QTest.mouseClick(hour_cell, Qt.MouseButton.LeftButton)
    QTest.keyClicks(hour_cell, "09")
    qtbot.wait(20)
    assert _rect(editor) == daily

    _click(editor.lead_picker._chips[0], qtbot)
    assert _rect(editor) == basic
    _click(editor.reminder_checkbox, qtbot)
    assert not editor.reminder_checkbox.isChecked()
    assert _rect(editor) == off
    _click(editor.reminder_checkbox, qtbot)
    assert _rect(editor) == basic


def test_every_control_stays_inside_the_window_at_the_margins(tray, qtbot):
    manager, editor = _open_editor(tray, qtbot)
    inside = manager.rect().adjusted(MARGIN, MARGIN, -MARGIN, -MARGIN)

    def check(label):
        qtbot.wait(20)
        assert inside.contains(editor.geometry()), label
        assert _outside(editor) == [], label

    check("off")
    _click(editor.reminder_checkbox, qtbot)
    check("on")
    _click(editor.lead_picker._custom_chip, qtbot)
    check("stepper")
    _click(editor.lead_picker._chips[7], qtbot)
    _click(editor.daily_checkbox, qtbot)
    check("daily")
    _click(editor.reminder_checkbox, qtbot)
    check("unticked")


def test_the_text_box_stays_compact_through_the_basic_toggle(tray, qtbot):
    manager, editor = _open_editor(tray, qtbot)
    editor.date_row.set_date(jdatetime.date.today() + datetime.timedelta(days=20))
    box = editor.text_edit

    assert not editor.reminder_checkbox.isChecked()
    box_off = box.height()
    box_origin = box.mapTo(manager, QPoint(0, 0))

    _click(editor.reminder_checkbox, qtbot)
    assert editor.reminder_checkbox.isChecked()
    assert box.height() == box_off
    assert box.mapTo(manager, QPoint(0, 0)) == box_origin

    _click(editor.lead_picker._chips[7], qtbot)
    _click(editor.daily_checkbox, qtbot)
    qtbot.wait(20)
    # The tallest honest state buys its room from the text box: with the
    # 40px date row the band under the pin holds three full lines and
    # change, never fewer - the panel's own rows are the ones that never
    # yield (the test below).
    lines = QFontMetricsF(box.font()).lineSpacing()
    assert box.height() >= 3 * lines - 1
    assert manager.rect().adjusted(MARGIN, MARGIN, -MARGIN, -MARGIN).contains(editor.geometry())


def test_the_reminder_panel_never_yields_height_to_the_text_floor(tray, qtbot):
    """The 4-line floor must never be taken out of the panel's own rows."""
    manager, editor = _open_editor(tray, qtbot)
    _click(editor.reminder_checkbox, qtbot)
    panel = editor.lead_panel
    chips_row = panel.layout().itemAt(0)
    hint = chips_row.sizeHint().height()

    # «همان روز» hides the daily row; a lead with days reveals it - the
    # tallest reminder state, and the one where the floor meets the pin.
    assert not editor.daily_row.isVisible()
    assert panel.height() == panel.sizeHint().height()
    _click(editor.lead_picker._chips[7], qtbot)
    qtbot.wait(20)
    assert editor.daily_row.isVisible()
    assert chips_row.geometry().height() == hint
    assert panel.height() == panel.sizeHint().height()


def test_the_past_date_gate_restores_the_overlay_state(tray, qtbot):
    manager, editor = _open_editor(tray, qtbot)
    today = jdatetime.date.today()
    # A month/day that cannot clamp when the year changes: Esfand 30 would
    # clamp to 29 in a non-leap year, so restoring only the year would leave
    # the date behind today and fail the gate assertion for the wrong reason.
    safe = jdatetime.date(today.year, 1, 15)
    if safe < today:
        safe = jdatetime.date(today.year + 1, 1, 15)
    editor.date_row.set_date(safe)
    qtbot.wait(20)
    off = _rect(editor)
    _click(editor.reminder_checkbox, qtbot)
    on = _rect(editor)

    # A real typed year lands the event behind today, which switches the
    # reminder gate off and disables it.
    editor.year_input.setFocus()
    QTest.keyClick(editor.year_input, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(editor.year_input, str(safe.year - 1))
    qtbot.wait(40)
    assert editor.event_date() < today
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.reminder_checkbox.isEnabled()
    assert _rect(editor) == off

    # Back to a live day: the tick is restored and the height is the same.
    QTest.keyClick(editor.year_input, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(editor.year_input, str(safe.year))
    qtbot.wait(40)
    assert editor.event_date() >= today
    assert editor.reminder_checkbox.isChecked()
    assert _rect(editor) == on


def test_the_calendar_editor_is_untouched_by_the_pin(tray, qtbot):
    """The calendar's compact editor still follows its own content."""
    calendar = tray.calendar_widget
    calendar.show()
    calendar.activateWindow()
    qtbot.wait(20)
    calendar._show_event_input_widget(jdatetime.date.today())
    qtbot.wait(20)
    editor = calendar.event_input_widget
    assert editor.isVisible()
    off = editor.geometry().getRect()
    _click(editor.reminder_checkbox, qtbot)
    assert editor.geometry().getRect() != off
    _click(editor.reminder_checkbox, qtbot)
    assert editor.geometry().getRect() == off
