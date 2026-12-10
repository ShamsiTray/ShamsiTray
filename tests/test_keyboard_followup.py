"""Keyboard and live-theme regressions across the date surfaces."""
import datetime

import jdatetime
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from config import APP_CONFIG
from ui.widgets.calendar_switch import CalendarSwitch
from ui.windows.converter_window import DateConverterWindow
from ui.windows.date_distance_window import DateDistanceWindow
from ui.windows.holiday_viewer_window import HolidayViewerWindow
from ui.windows.tutorial_window import TutorialWindow
from utils.ui_helpers import FocusRingButton, accent_button_stylesheet, contrast_ratio


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space])
def test_focused_convert_button_activates_with_keyboard(qtbot, key):
    window = DateConverterWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    window.convert_button.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(window.convert_button, key)
    assert window.output_widget.isVisibleTo(window)


def test_cyberpunk_convert_focus_outline_is_visible_on_window(qtbot):
    APP_CONFIG.set_theme("cyberpunk_2077")
    try:
        window = DateConverterWindow()
        qtbot.addWidget(window)
        window.show()
        QApplication.setActiveWindow(window)
        button = window.convert_button
        button.setFocus(Qt.FocusReason.TabFocusReason)
        qtbot.waitUntil(button.hasFocus)
        image = button.grab().toImage()
        ink = image.pixelColor(image.width() // 2, 0)
        ground = QColor(APP_CONFIG.get_current_palette()["BACKGROUND_COLOR"])
        assert contrast_ratio(ink, ground) >= 3, (ink.name(), ground.name())
    finally:
        APP_CONFIG.set_theme("dark")


def test_cyberpunk_calendar_switch_focus_outline_is_visible(qtbot):
    APP_CONFIG.set_theme("cyberpunk_2077")
    try:
        window = DateConverterWindow()
        qtbot.addWidget(window)
        window.show()
        QApplication.setActiveWindow(window)
        button = window.calendar_switch.jalali_button
        button.setFocus(Qt.FocusReason.TabFocusReason)
        qtbot.waitUntil(button.hasFocus)
        image = button.grab().toImage()
        ink = image.pixelColor(image.width() // 2, 0)
        ground = QColor(APP_CONFIG.get_current_palette()["INPUT_BG_COLOR"])
        assert contrast_ratio(ink, ground) >= 3, (ink.name(), ground.name())
    finally:
        APP_CONFIG.set_theme("dark")


@pytest.mark.parametrize("hover", [False, True])
def test_filled_button_focus_outline_is_visible_against_each_theme(qtbot, hover):
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(180, 90)
    button = FocusRingButton("Action", window)
    button.setGeometry(20, 20, 140, 50)
    window.show()
    QApplication.setActiveWindow(window)
    button.clearFocus()
    button.setFocus(Qt.FocusReason.TabFocusReason)
    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, hover)
    qtbot.waitUntil(button.hasFocus)
    for theme, _, palette in APP_CONFIG.theme_catalog():
        window.setStyleSheet(f"background: {palette['BACKGROUND_COLOR']};")
        button.setStyleSheet(accent_button_stylesheet(palette))
        image = button.grab().toImage()
        ink = image.pixelColor(image.width() // 2, 0)
        assert contrast_ratio(ink, QColor(palette["BACKGROUND_COLOR"])) >= 3, (
            theme, hover, ink.name(), button.hasFocus(), button.property("keyboardFocused"))


@pytest.mark.parametrize("calendar", ["jalali", "gregorian"])
def test_selected_switch_focus_outline_is_visible_against_each_theme(qtbot, monkeypatch, calendar):
    switch = CalendarSwitch()
    qtbot.addWidget(switch)
    switch.set_calendar(calendar)
    switch.show()
    QApplication.setActiveWindow(switch)
    button = (switch.jalali_button if calendar == "jalali"
              else switch.gregorian_button)
    button.clearFocus()
    button.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(button.hasFocus)
    for theme, _, palette in APP_CONFIG.theme_catalog():
        monkeypatch.setattr(type(APP_CONFIG), "current_palette", palette)
        switch.update_styles()
        image = button.grab().toImage()
        ink = image.pixelColor(image.width() // 2, 0)
        assert contrast_ratio(ink, QColor(palette["INPUT_BG_COLOR"])) >= 3, (
            theme, calendar, ink.name())


def test_today_elapsed_result_is_not_a_tab_stop(qtbot):
    window = DateConverterWindow()
    qtbot.addWidget(window)
    window.show()
    window.convert_button.click()
    assert window.elapsed_text.property("copyable") is False
    assert not (window.elapsed_text.focusPolicy() & Qt.FocusPolicy.TabFocus)


@pytest.mark.parametrize("calendar,row_name", [
    ("jalali", "from_row"), ("jalali", "to_row"),
    ("gregorian", "greg_from_row"), ("gregorian", "greg_to_row"),
])
def test_distance_fields_tab_day_month_year(qtbot, calendar, row_name):
    window = DateDistanceWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    window.calendar_switch.set_calendar(calendar)
    row = getattr(window, row_name)
    row.day_combo.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(row.day_combo, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is row.month_combo
    QTest.keyClick(row.month_combo, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is row.year_input
    QTest.keyClick(row.year_input, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert QApplication.focusWidget() is row.month_combo
    QTest.keyClick(row.month_combo, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert QApplication.focusWidget() is row.day_combo


def test_manager_date_fields_visual_year_month_day_and_keyboard_reverse(tray, qtbot):
    tray._open_event_manager()
    window = tray.event_manager_window
    QTest.mouseClick(window.add_button, Qt.MouseButton.LeftButton)
    QApplication.setActiveWindow(window)
    qtbot.wait(20)
    row = window.event_input_widget.date_row
    assert row.year_input.x() < row.month_combo.x() < row.day_combo.x()
    row.day_combo.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(row.day_combo, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is row.month_combo
    QTest.keyClick(row.month_combo, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is row.year_input


def test_manager_reminder_focus_ring_encloses_label_and_checkbox(tray, qtbot):
    """The gate's ring is one outline over the glyph AND the caption.

    A captioned box paints the ring over both its parts, so the manager host
    needs no outline of its own: the widget that takes the focus is the
    widget that draws it."""
    tray._open_event_manager()
    window = tray.event_manager_window
    QTest.mouseClick(window.add_button, Qt.MouseButton.LeftButton)
    QApplication.setActiveWindow(window)
    editor = window.event_input_widget
    box = editor.reminder_checkbox
    box.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(lambda: box._keyboard_focused)
    ring = box._focus_ring_rect()
    for widget in (box.text_label, box.icon_label):
        bounds = widget.rect()
        bounds.moveTopLeft(widget.mapTo(box, bounds.topLeft()))
        assert ring.contains(bounds)
    QTest.mouseClick(box, Qt.MouseButton.LeftButton)
    assert box._keyboard_focused is False


def test_manager_reminder_focus_ring_survives_toggle_and_theme_change(tray, qtbot):
    """A theme swap re-faces the box; the ring keeps enclosing both parts."""
    tray._open_event_manager()
    window = tray.event_manager_window
    QTest.mouseClick(window.add_button, Qt.MouseButton.LeftButton)
    QApplication.setActiveWindow(window)
    editor = window.event_input_widget
    box = editor.reminder_checkbox
    box.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(lambda: box._keyboard_focused)
    QTest.keyClick(box, Qt.Key.Key_Space)
    assert box.isChecked()
    assert box._keyboard_focused
    tray._gallery_commit_theme("catppuccin_latte")
    assert box._keyboard_focused
    ring = box._focus_ring_rect()
    for widget in (box.text_label, box.icon_label):
        bounds = widget.rect()
        bounds.moveTopLeft(widget.mapTo(box, bounds.topLeft()))
        assert ring.contains(bounds)
    editor.text_edit.setFocus(Qt.FocusReason.TabFocusReason)
    assert not box.hasFocus()


def test_holiday_viewer_tabs_right_arrow_then_year_then_left_arrow(qtbot):
    window = HolidayViewerWindow({1404: {}, 1405: {}, 1406: {}})
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    window.year_combo.setCurrentIndex(1)
    assert QApplication.focusWidget() is window
    QTest.keyClick(window, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is window.prev_year_btn
    QTest.keyClick(window.prev_year_btn, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is window.year_combo
    QTest.keyClick(window.year_combo, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is window.next_year_btn


def test_mouse_selected_calendar_cell_accepts_arrow_keys(tray, qtbot):
    calendar = tray.calendar_widget
    day = jdatetime.date.today()
    calendar.current_date = calendar.selected_date = calendar.display_date = day
    calendar.fill_calendar_grid()
    calendar.show()
    QApplication.setActiveWindow(calendar)
    cell = next(cell for row in calendar.day_labels for cell in row if cell.jalali_date == day)
    QTest.mouseClick(cell, Qt.MouseButton.LeftButton, pos=cell.rect().center())
    QTest.keyClick(QApplication.focusWidget() or calendar, Qt.Key.Key_Left)
    assert QApplication.focusWidget().jalali_date == day + datetime.timedelta(days=1)


@pytest.mark.parametrize("surface", ["converter", "distance"])
def test_calendar_switch_has_keyboard_only_focus_state(qtbot, surface):
    window = DateConverterWindow() if surface == "converter" else DateDistanceWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    button = window.calendar_switch.jalali_button
    button.clearFocus()
    button.setFocus(Qt.FocusReason.TabFocusReason)
    assert button.property("keyboardFocused") is True
    assert 'keyboardFocused="true"' in window.calendar_switch.styleSheet()


@pytest.mark.parametrize("surface", ["converter", "distance"])
def test_calendar_switch_arrow_keys_choose_adjacent_segment(qtbot, surface):
    window = DateConverterWindow() if surface == "converter" else DateDistanceWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    switch = window.calendar_switch
    switch.jalali_button.clearFocus()
    switch.jalali_button.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(switch.jalali_button, Qt.Key.Key_Left)
    assert switch.calendar == "gregorian"
    assert switch.gregorian_button.hasFocus()
    QTest.keyClick(switch.gregorian_button, Qt.Key.Key_Right)
    assert switch.calendar == "jalali"
    assert switch.jalali_button.hasFocus()


def test_first_calendar_tab_reaches_previous_month(tray):
    calendar = tray.calendar_widget
    calendar.show()
    QApplication.setActiveWindow(calendar)
    calendar.setFocus(Qt.FocusReason.OtherFocusReason)
    QTest.keyClick(calendar, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is calendar.right_arrow_btn


def test_calendar_header_actions_are_keyboard_reachable(tray, qtbot):
    calendar = tray.calendar_widget
    calendar.show()
    QApplication.setActiveWindow(calendar)
    calendar.month_year_control.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(calendar.month_year_control, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: calendar.go_to_window is not None
                    and calendar.go_to_window.isVisible())
    calendar.go_to_window.close()
    qtbot.wait(30)
    before = calendar.gregorian_date_label.text()
    calendar.gregorian_date_label.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(calendar.gregorian_date_label, Qt.Key.Key_Space)
    assert calendar.gregorian_date_label.text() != before


def test_tab_after_calendar_grid_does_not_focus_blank_body(tray):
    calendar = tray.calendar_widget
    calendar.show()
    QApplication.setActiveWindow(calendar)
    cell = next(cell for row in calendar.day_labels for cell in row
                if cell.focusPolicy() & Qt.FocusPolicy.TabFocus)
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(cell, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is not calendar


@pytest.mark.parametrize("surface", ["converter", "distance"])
def test_title_bar_remains_keyboard_reachable(qtbot, surface):
    window = DateConverterWindow() if surface == "converter" else DateDistanceWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    assert window.title_bar.minimize_button.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert window.title_bar.exit_button.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert QApplication.focusWidget() is window
    QTest.keyClick(window, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is window.calendar_switch.jalali_button


def test_manager_waits_for_tab_before_focusing_add(tray):
    tray._open_event_manager()
    window = tray.event_manager_window
    QApplication.setActiveWindow(window)
    assert QApplication.focusWidget() is window
    QTest.keyClick(window, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is window.add_button


def test_gallery_waits_for_tab_before_focusing_filter(tray):
    tray._open_theme_gallery()
    window = tray.theme_gallery_window
    QApplication.setActiveWindow(window)
    assert QApplication.focusWidget() is window
    QTest.keyClick(window, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is window.filter_control


def test_tutorial_waits_for_tab_before_focusing_close(qtbot):
    window = TutorialWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    assert QApplication.focusWidget() is window
    QTest.keyClick(window, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is window.close_button


def test_converter_enter_without_a_focused_control_does_not_convert(qtbot):
    window = DateConverterWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    QTest.keyClick(window, Qt.Key.Key_Return)
    assert not window.output_widget.isVisibleTo(window)


def test_minimized_converter_keeps_user_focus(qtbot):
    window = DateConverterWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    window.year_input.setFocus(Qt.FocusReason.TabFocusReason)
    window.showMinimized()
    window.showNormal()
    QApplication.setActiveWindow(window)
    assert QApplication.focusWidget() is window.year_input
