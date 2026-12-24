"""Keyboard activation, focus visibility, shortcuts and dialog key handling across the tool windows."""

import datetime

import jdatetime
import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from config import APP_CONFIG
from tests.accessible_names import unnamed_controls
from ui.widgets.calendar_switch import CalendarSwitch
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.windows.converter_window import DateConverterWindow
from ui.windows.date_distance_window import DateDistanceWindow
from ui.windows.holiday_viewer_window import HolidayViewerWindow
from ui.windows.tutorial_window import TutorialWindow
from utils.event_io import make_event_key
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


@pytest.mark.parametrize("kind", ["converter", "distance", "holidays", "manager"])
@pytest.mark.parametrize("key,modifier", [
    (Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier),
    (Qt.Key.Key_W, Qt.KeyboardModifier.ControlModifier),
])
def test_tool_window_close_shortcuts(qtbot, tray, kind, key, modifier):
    if kind == "converter":
        window = DateConverterWindow()
    elif kind == "distance":
        window = DateDistanceWindow()
    elif kind == "holidays":
        window = HolidayViewerWindow({})
    else:
        tray._open_event_manager()
        window = tray.event_manager_window
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    QTest.keyClick(QApplication.focusWidget() or window, key, modifier)
    assert not window.isVisible()


@pytest.mark.parametrize("key,modifier", [
    (Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier),
    (Qt.Key.Key_W, Qt.KeyboardModifier.ControlModifier),
])
def test_converter_close_shortcuts_work_from_year_field(qtbot, key, modifier):
    window = DateConverterWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    window.year_input.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(window.year_input, key, modifier)
    assert not window.isVisible()


def test_escape_in_manager_editor_cancels_only_editor(tray, qtbot):
    tray._open_event_manager()
    window = tray.event_manager_window
    QTest.mouseClick(window.add_button, Qt.MouseButton.LeftButton)
    QApplication.setActiveWindow(window)
    editor = window.event_input_widget
    editor.text_edit.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(editor.text_edit, Qt.Key.Key_Escape)
    assert window.isVisible()
    assert not editor.isVisible()


def test_ctrl_w_closes_manager_from_editor(tray, qtbot):
    tray._open_event_manager()
    window = tray.event_manager_window
    QTest.mouseClick(window.add_button, Qt.MouseButton.LeftButton)
    QApplication.setActiveWindow(window)
    editor = window.event_input_widget
    editor.text_edit.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(editor.text_edit, Qt.Key.Key_W, Qt.KeyboardModifier.ControlModifier)
    assert not window.isVisible()


def test_calendar_and_holiday_navigation_have_meaningful_names(tray, qtbot):
    calendar = tray.calendar_widget
    assert calendar.right_arrow_btn.accessibleName() == "ماه قبل"
    assert calendar.left_arrow_btn.accessibleName() == "ماه بعد"
    assert calendar.right_arrow_btn._tooltip_text == "ماه قبل"
    assert calendar.left_arrow_btn._tooltip_text == "ماه بعد"
    viewer = HolidayViewerWindow({})
    qtbot.addWidget(viewer)
    assert viewer.prev_year_btn.accessibleName() == "سال قبل"
    assert viewer.next_year_btn.accessibleName() == "سال بعد"
    assert viewer.prev_year_btn._tooltip_text == "سال قبل"
    assert viewer.next_year_btn._tooltip_text == "سال بعد"
    assert viewer.year_combo.accessibleName() == "سال"


@pytest.mark.parametrize("caption", ["❯", "❮", "\uf00d"])
def test_glyph_only_button_is_reported_as_unnamed(qtbot, caption):
    parent = QWidget()
    qtbot.addWidget(parent)
    button = QPushButton(caption, parent)
    assert button in unnamed_controls(parent)


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Space])
def test_danger_confirmation_enter_agrees(qtbot, key):
    """The user opened the card on purpose, so Enter is their yes."""
    dialog = ConfirmDialog(None, "Delete?", "Confirm deletion", danger=True)
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.setActiveWindow(dialog)
    assert QApplication.focusWidget() is dialog.confirm_button
    QTest.keyClick(dialog.confirm_button, key)
    assert dialog.result() == dialog.DialogCode.Accepted


def test_danger_confirmation_escape_still_declines(qtbot):
    dialog = ConfirmDialog(None, "Delete?", "Confirm deletion", danger=True)
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.setActiveWindow(dialog)
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert dialog.result() == dialog.DialogCode.Rejected
    assert not dialog.isVisible()


def _ordinary_update_dialog():
    """The update offer's shape: a three-way ask that appears on its own."""
    return ConfirmDialog(None, "بروزرسانی", "نسخه جدید آماده است",
                         danger=False,
                         actions=[("دانلود", "accent"),
                                  ("نادیده گرفتن", "ghost"),
                                  ("یادآوری بعداً", "ghost")])


@pytest.mark.parametrize("key", [Qt.Key.Key_Space, Qt.Key.Key_Return,
                                 Qt.Key.Key_Enter])
def test_ordinary_confirmation_ignores_stray_keys(qtbot, key):
    """An ordinary ask can land while the user is typing in another program,
    so a stray Space/Return/Enter must not accept it. The dialog itself holds
    the seat and none of its actions is Qt's auto-default."""
    dialog = _ordinary_update_dialog()
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.setActiveWindow(dialog)
    assert QApplication.focusWidget() is dialog
    assert all(not button.autoDefault() and not button.isDefault()
               for button in dialog.buttons)

    QTest.keyClick(QApplication.focusWidget(), key)

    assert dialog.choice is None
    assert dialog.isVisible()
    assert dialog.result() == dialog.DialogCode.Rejected


def test_ordinary_confirmation_escape_still_declines(qtbot):
    dialog = _ordinary_update_dialog()
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.setActiveWindow(dialog)
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert dialog.result() == dialog.DialogCode.Rejected
    assert dialog.choice is None
    assert not dialog.isVisible()


def test_ordinary_confirmation_tab_reaches_an_action(qtbot):
    """The neutral seat costs nothing: Tab walks into the button row, and a
    focused action still answers Enter."""
    dialog = _ordinary_update_dialog()
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.setActiveWindow(dialog)

    QTest.keyClick(dialog, Qt.Key.Key_Tab)
    focused = QApplication.focusWidget()
    assert focused in dialog.buttons

    QTest.keyClick(focused, Qt.Key.Key_Return)
    assert dialog.choice is not None
    assert not dialog.isVisible()


@pytest.mark.parametrize("key,index", [(Qt.Key.Key_Left, -1),
                                        (Qt.Key.Key_Right, 0)])
def test_ordinary_confirmation_arrow_enters_the_button_row(qtbot, key, index):
    """The neutral seat keeps the prompt's arrow walk: a bare Left/Right lands
    on the row's left/right end, and the buttons' own row walk takes over."""
    dialog = _ordinary_update_dialog()
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.setActiveWindow(dialog)
    assert QApplication.focusWidget() is dialog

    QTest.keyClick(dialog, key)

    assert QApplication.focusWidget() is dialog.buttons[index]
    assert dialog.choice is None
    assert dialog.isVisible()


def test_ordinary_confirmation_mouse_click_still_applies(qtbot):
    dialog = ConfirmDialog(None, "بروزرسانی", "نسخه جدید آماده است",
                           confirm_text="باشه", danger=False)
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.setActiveWindow(dialog)
    QTest.mouseClick(dialog.confirm_button, Qt.MouseButton.LeftButton)
    assert dialog.choice == "باشه"
    assert dialog.result() == dialog.DialogCode.Accepted


def test_manager_delete_dialog_enter_agrees(tray, qtbot):
    """The manager's delete ask answers Enter, like the calendar's card."""
    key = make_event_key(jdatetime.date.today())
    tray.user_events[key] = {"text": "آزمایش", "recurrence": "none",
                             "remove_after_finish": False}
    tray._open_event_manager()
    window = tray.event_manager_window
    QApplication.setActiveWindow(window)
    seen = []

    def open_ask():
        """The delete ask, found without trusting global window activation."""
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, ConfirmDialog) and dialog.isVisible():
            return dialog
        for candidate in QApplication.topLevelWidgets():
            if isinstance(candidate, ConfirmDialog) and candidate.isVisible():
                return candidate
        return None

    def answer():
        dialog = open_ask()
        if dialog is None:
            if not seen:
                timer.start(10)
            return
        # The offscreen platform can leave the global focus on the manager's
        # delete glyph while the modal dialog owns its own focus child; ask the
        # dialog itself, or the key lands on the glyph and opens a second ask
        # that nothing is left to answer.
        focused = dialog.focusWidget()
        seen.append((dialog, focused))
        QTest.keyClick(focused, Qt.Key.Key_Return)

    # The ask runs its own modal loop, so a child timer answers it from inside.
    timer = QTimer(window)
    timer.setSingleShot(True)
    timer.timeout.connect(answer)
    timer.start(50)
    QTest.mouseClick(window._rows[0].delete_button, Qt.MouseButton.LeftButton)
    assert seen, "the delete ask never opened"
    dialog, focused = seen[0]
    assert focused is dialog.confirm_button
    assert key not in tray.user_events


def test_manager_search_and_add_shortcuts(tray, qtbot):
    tray._open_event_manager()
    window = tray.event_manager_window
    QApplication.setActiveWindow(window)
    QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert QApplication.focusWidget() is window.search_input
    QTest.keyClick(window.search_input, Qt.Key.Key_N, Qt.KeyboardModifier.ControlModifier)
    assert window.event_input_widget.isVisible()
    QTest.keyClick(window.event_input_widget, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert QApplication.focusWidget() is not window.search_input


@pytest.mark.parametrize("sequence,expected", [
    ((Qt.Key.Key_PageUp, Qt.KeyboardModifier.NoModifier), 1403),
    ((Qt.Key.Key_PageDown, Qt.KeyboardModifier.NoModifier), 1405),
    ((Qt.Key.Key_Right, Qt.KeyboardModifier.ControlModifier), 1403),
    ((Qt.Key.Key_Left, Qt.KeyboardModifier.ControlModifier), 1405),
])
def test_holiday_year_shortcuts(qtbot, sequence, expected):
    years = {year: {(1, 1): ["تعطیلی"]} for year in (1403, 1404, 1405)}
    window = HolidayViewerWindow(years)
    qtbot.addWidget(window)
    window.show()
    window.year_combo.setCurrentIndex(window.year_combo.findData(1404))
    QApplication.setActiveWindow(window)
    window.year_combo.setFocus()
    QTest.keyClick(window.year_combo, *sequence)
    assert window.year_combo.currentData() == expected


@pytest.mark.parametrize("modifier", [Qt.KeyboardModifier.NoModifier,
                                       Qt.KeyboardModifier.ControlModifier])
def test_calendar_add_shortcut_uses_focused_day(tray, qtbot, modifier):
    window = tray.calendar_widget
    window.show()
    QApplication.setActiveWindow(window)
    day = next(cell for row in window.day_labels for cell in row
               if cell.focusPolicy() & Qt.FocusPolicy.TabFocus)
    day.setFocus()
    target = day.jalali_date
    QTest.keyClick(day, Qt.Key.Key_N, modifier)
    assert window.event_input_widget.isVisible()
    assert window.editing_date == target


def test_calendar_year_shortcut_clamps_day(tray, qtbot):
    window = tray.calendar_widget
    window.current_date = window.selected_date = window.display_date = jdatetime.date(1403, 12, 30)
    window.fill_calendar_grid()
    window.show()
    QApplication.setActiveWindow(window)
    day = next(cell for row in window.day_labels for cell in row
               if cell.jalali_date == jdatetime.date(1403, 12, 30))
    day.setFocus()
    QTest.keyClick(day, Qt.Key.Key_PageDown, Qt.KeyboardModifier.ControlModifier)
    assert QApplication.focusWidget().jalali_date == jdatetime.date(1404, 12, 29)


def test_manager_delete_shortcut_confirms(tray, qtbot, monkeypatch):
    key = make_event_key(jdatetime.date.today())
    tray.user_events[key] = {"text": "آزمایش", "recurrence": "none",
                             "remove_after_finish": False}
    tray._open_event_manager()
    window = tray.event_manager_window
    seen = []
    monkeypatch.setattr(window, "_confirm_delete", lambda value: seen.append(value) or False)
    QApplication.setActiveWindow(window)
    row = window._rows[0]
    row.edit_button.setFocus()
    QTest.keyClick(row.edit_button, Qt.Key.Key_Delete)
    assert seen == [key]
    assert key in tray.user_events


def test_manager_enter_edits_focused_event(tray, qtbot):
    key = make_event_key(jdatetime.date.today())
    tray.user_events[key] = {"text": "آزمایش", "recurrence": "none",
                             "remove_after_finish": False}
    tray._open_event_manager()
    window = tray.event_manager_window
    QApplication.setActiveWindow(window)
    window._rows[0].edit_button.setFocus()
    QTest.keyClick(window._rows[0].edit_button, Qt.Key.Key_Return)
    assert window.event_input_widget.isVisible()
    assert window._editing_key == key


def test_calendar_go_to_shortcut_and_overlay_gate(tray, qtbot):
    window = tray.calendar_widget
    window.show()
    QApplication.setActiveWindow(window)
    QTest.keyClick(window, Qt.Key.Key_G, Qt.KeyboardModifier.ControlModifier)
    assert window.go_to_window is not None
    assert window.go_to_window.isVisible()


def test_calendar_go_to_shortcut_does_not_interrupt_editor(tray, qtbot):
    window = tray.calendar_widget
    window.show()
    window._show_event_input_widget(window.current_date)
    QApplication.setActiveWindow(window)
    editor = window.event_input_widget
    editor.text_edit.setFocus()
    editor.text_edit.setPlainText("متن")
    QTest.keyClick(editor.text_edit, Qt.Key.Key_G, Qt.KeyboardModifier.ControlModifier)
    assert editor.isVisible()
    assert editor.text_edit.toPlainText() == "متن"
    assert window.go_to_window is None


def test_converter_copy_results_shortcut(qtbot):
    from tests.test_converter_window import _convert_jalali

    window = DateConverterWindow()
    qtbot.addWidget(window)
    window.show()
    _convert_jalali(window, jdatetime.date(1400, 1, 1))
    QApplication.setActiveWindow(window)
    window.year_input.setFocus()
    QApplication.clipboard().clear()
    QTest.keyClick(window.year_input, Qt.Key.Key_C,
                   Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    rows = (window.gregorian_date_value_1, window.gregorian_date_value_2,
            window.jalali_date_value_1, window.jalali_date_value_2)
    assert QApplication.clipboard().text() == "\n".join(
        window._copy_payloads[id(row)] for row in rows)


def test_distance_copy_results_shortcut(qtbot):
    from utils.date_utils import from_persian_digits

    window = DateDistanceWindow()
    qtbot.addWidget(window)
    window.show()
    window.from_row.set_date(jdatetime.date(1400, 1, 1))
    window.to_row.set_date(jdatetime.date(1405, 3, 10))
    QApplication.setActiveWindow(window)
    window.from_row.year_input.setFocus()
    QApplication.clipboard().clear()
    QTest.keyClick(window.from_row.year_input, Qt.Key.Key_C,
                   Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert QApplication.clipboard().text() == from_persian_digits("\n".join(
        (window.hero_row.copy_text(), window.result_breakdown.text(),
         window.result_months.text(), window.result_weeks.text())))
