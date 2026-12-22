"""Tab order reads with the window, not against it (R13-23, R13-45)."""

import jdatetime
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui.windows.date_distance_window import DateDistanceWindow
from ui.windows.event_manager_window import EventManagerWindow
from utils.event_io import make_event_key


def _activate(widget, qtbot):
    widget.activateWindow()
    qtbot.wait(20)
    if (QApplication.platformName() == "offscreen"
            and QApplication.activeWindow() is not widget.window()):
        QApplication.setActiveWindow(widget.window())
    qtbot.wait(20)


def _tab_chain(window, qtbot, limit=400):
    """Every stop the Tab key visits from ``window``'s first stop until the
    chain wraps: the widget order the user actually walks."""
    _activate(window, qtbot)
    stops = []
    current = QApplication.focusWidget() or window
    for _ in range(limit):
        QTest.keyClick(current, Qt.Key.Key_Tab)
        qtbot.wait(1)
        if (QApplication.platformName() == "offscreen"
                and QApplication.activeWindow() is None and window.isVisible()):
            QApplication.setActiveWindow(window)
        nxt = QApplication.focusWidget()
        if nxt is None or (stops and nxt is stops[0]):
            break
        stops.append(nxt)
        current = nxt
    return stops


@pytest.fixture
def distance_window(qtbot):
    window = DateDistanceWindow()
    qtbot.addWidget(window)
    window.show()
    yield window
    window.close()


def test_an_ltr_date_row_tabs_day_month_year(distance_window, qtbot):
    """The field layout reads year/month/day; the requested Tab walk is reversed."""
    window = distance_window
    _activate(window, qtbot)
    row = window.from_row
    row.day_combo.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.wait(10)
    assert QApplication.focusWidget() is row.day_combo

    QTest.keyClick(row.day_combo, Qt.Key.Key_Tab)
    qtbot.wait(10)
    assert QApplication.focusWidget() is row.month_combo

    QTest.keyClick(row.month_combo, Qt.Key.Key_Tab)
    qtbot.wait(10)
    assert QApplication.focusWidget() is row.year_input


def test_the_rtl_editor_row_keeps_its_own_reading_order(qtbot):
    """The control beside the LTR row: the event editor's RTL row reads
    day/month/year left to right, i.e. year -> month -> day reading
    right-to-left, and its chain already walked that way."""
    from ui.widgets.event_input import DateSelectorRow

    row = DateSelectorRow()
    qtbot.addWidget(row)
    row.show()
    _activate(row, qtbot)
    row.year_input.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.wait(10)

    QTest.keyClick(row.year_input, Qt.Key.Key_Tab)
    qtbot.wait(10)
    assert QApplication.focusWidget() is row.month_combo

    QTest.keyClick(row.month_combo, Qt.Key.Key_Tab)
    qtbot.wait(10)
    assert QApplication.focusWidget() is row.day_combo


@pytest.fixture
def manager(tray, qtbot):
    window = EventManagerWindow(tray)
    qtbot.addWidget(window)
    window.show()
    yield window
    window.close()


def test_the_manager_footer_tabs_before_row_actions(manager, qtbot):
    """Import/export remain reachable without traversing every event action."""
    today = jdatetime.date.today()
    for offset in range(1, 4):
        key = make_event_key(today + jdatetime.timedelta(days=offset))
        manager.controller.user_events[key] = {
            "text": f"رویداد {offset}", "recurrence": "none",
            "remove_after_finish": False}
    manager.refresh_list()
    QApplication.processEvents()

    stops = _tab_chain(manager, qtbot)
    order = {id(widget): index for index, widget in enumerate(stops)}
    rows = manager._rows
    assert len(rows) == 3

    first_action = rows[0].edit_button
    last_action = rows[-1].delete_button
    assert id(first_action) in order
    assert id(last_action) in order
    assert id(manager.export_button) in order
    assert id(manager.import_button) in order

    assert order[id(manager.import_button)] < order[id(first_action)]
    assert order[id(manager.import_button)] < order[id(last_action)]
    assert order[id(rows[0].edit_button)] < order[id(rows[1].edit_button)]
    assert order[id(rows[1].edit_button)] < order[id(rows[2].edit_button)]
    assert (order[id(manager.export_button)]
            < order[id(manager.import_button)])


def test_calendar_exact_tab_order(tray, qtbot):
    window = tray.calendar_widget
    window.show()
    window.setFocus(Qt.FocusReason.OtherFocusReason)
    selected = next(cell for row in window.day_labels for cell in row
                    if cell.focusPolicy() & Qt.FocusPolicy.TabFocus)
    assert _tab_chain(window, qtbot) == [
        window.right_arrow_btn, window.month_year_control, window.left_arrow_btn,
        window.today_btn, window.gregorian_date_label, selected]


def test_distance_exact_tab_order_with_results(distance_window, qtbot):
    window = distance_window
    window.from_row.set_date(jdatetime.date(1400, 1, 1))
    window.to_row.set_date(jdatetime.date(1405, 3, 10))
    window.setFocus(Qt.FocusReason.OtherFocusReason)
    assert _tab_chain(window, qtbot) == [
        window.calendar_switch.jalali_button, window.calendar_switch.gregorian_button,
        window.from_row.day_combo, window.from_row.month_combo, window.from_row.year_input,
        window.to_row.day_combo, window.to_row.month_combo, window.to_row.year_input,
        window.copy_all_button, window.hero_row, window.result_breakdown,
        window.result_months, window.result_weeks,
        window.title_bar.minimize_button, window.title_bar.exit_button]


def test_holiday_exact_tab_order(qtbot):
    from ui.windows.holiday_viewer_window import HolidayViewerWindow

    window = HolidayViewerWindow({
        1403: {(1, 1): ["الف"]}, 1404: {(1, 1): ["ب"]}, 1405: {(1, 1): ["ج"]}})
    qtbot.addWidget(window)
    window.show()
    window.year_combo.setCurrentIndex(1)
    window.setFocus(Qt.FocusReason.OtherFocusReason)
    assert _tab_chain(window, qtbot) == [
        window.prev_year_btn, window.year_combo, window.next_year_btn,
        window.scroll_area, window.title_bar.minimize_button, window.title_bar.exit_button]


def test_converter_exact_tab_order_with_results(qtbot):
    from tests.test_converter_window import _convert_jalali
    from ui.windows.converter_window import DateConverterWindow

    window = DateConverterWindow()
    qtbot.addWidget(window)
    window.show()
    _convert_jalali(window, jdatetime.date(1400, 1, 1))
    window.setFocus(Qt.FocusReason.OtherFocusReason)
    assert _tab_chain(window, qtbot) == [
        window.calendar_switch.jalali_button, window.calendar_switch.gregorian_button,
        window.day_combo, window.month_combo, window.year_input, window.convert_button,
        window.gregorian_date_value_1, window.gregorian_date_value_2,
        window.jalali_date_value_1, window.jalali_date_value_2, window.elapsed_text,
        window.title_bar.minimize_button, window.title_bar.exit_button]


def test_gallery_exact_tab_order(qtbot):
    from ui.windows.theme_gallery_window import ThemeGalleryWindow

    window = ThemeGalleryWindow(on_preview=lambda _: None, on_commit=lambda _: None,
                                on_cancel=lambda _: None, current_key_provider=lambda: "dark",
                                holidays={}, events={})
    qtbot.addWidget(window)
    window.show()
    window.setFocus(Qt.FocusReason.OtherFocusReason)
    assert _tab_chain(window, qtbot) == [
        window.filter_control, window.grid, window.apply_button,
        window.title_bar.minimize_button, window.title_bar.exit_button]


def test_manager_exact_fallback_tab_order_with_events(manager, qtbot):
    today = jdatetime.date.today()
    for offset in range(2):
        manager.controller.user_events[make_event_key(today + jdatetime.timedelta(days=offset))] = {
            "text": f"رویداد {offset}", "recurrence": "none", "remove_after_finish": False}
    manager.refresh_list()
    manager.setFocus(Qt.FocusReason.OtherFocusReason)
    actions = [button for row in manager._rows for button in (row.edit_button, row.delete_button)]
    assert _tab_chain(manager, qtbot) == [
        manager.add_button, manager.search_input, manager.month_combo, manager.type_combo,
        manager.past_checkbox, manager.export_button, manager.import_button,
        *actions, manager.title_bar.minimize_button, manager.title_bar.exit_button]


@pytest.mark.parametrize("editing", [False, True])
def test_compact_editor_exact_tab_order_with_reminder(tray, qtbot, editing):
    window = tray.calendar_widget
    window.show()
    date = window.current_date + jdatetime.timedelta(days=1)
    if editing:
        key = make_event_key(date)
        entry = {"text": "رویداد", "recurrence": "none", "remove_after_finish": False}
        window.user_events[key] = entry
        window._show_event_input_for_specific(date, key, entry)
    else:
        window._show_event_input_widget(date)
    editor = window.event_input_widget
    editor.text_edit.setPlainText("رویداد")
    editor.reminder_checkbox.setChecked(True)
    editor.time_field.set_time("12:00")
    editor._update_reminder_hint()
    editor.focus_entry()
    assert _tab_chain(window, qtbot) == [
        editor.text_edit, editor.recurrence_combo, editor.remove_after_finish_checkbox,
        editor.reminder_checkbox, editor._reminder_pill, editor.save_button,
        editor.cancel_button]


@pytest.mark.parametrize("editing", [False, True])
def test_wide_editor_exact_tab_order_with_reminder(manager, qtbot, editing):
    if editing:
        key = make_event_key(jdatetime.date.today() + jdatetime.timedelta(days=1))
        manager.controller.user_events[key] = {
            "text": "رویداد", "recurrence": "none", "remove_after_finish": False}
        manager.refresh_list()
        manager._on_edit_requested(key)
    else:
        manager._on_add_requested()
    editor = manager.event_input_widget
    editor.date_row.set_date(jdatetime.date.today() + jdatetime.timedelta(days=1))
    editor.text_edit.setPlainText("رویداد")
    editor.reminder_checkbox.setChecked(True)
    editor.time_field.set_time("12:00")
    editor._update_reminder_hint()
    editor.focus_entry()
    lead = editor.lead_picker
    assert _tab_chain(manager, qtbot) == [
        editor.day_combo, editor.month_combo, editor.year_input, editor.text_edit,
        editor.recurrence_combo, editor.remove_after_finish_checkbox, editor.reminder_checkbox,
        *(chip for chip in lead._chips.values() if chip.isVisible() and chip.isEnabled()
          and chip.focusPolicy() & Qt.FocusPolicy.TabFocus),
        *([lead._custom_chip] if lead._custom_chip.isVisible()
          and lead._custom_chip.isEnabled()
          and lead._custom_chip.focusPolicy() & Qt.FocusPolicy.TabFocus else []),
        editor.time_field._hour_cell, editor.time_field._minute_cell,
        *editor.time_presets._chips,
        *([editor.daily_checkbox] if not editor.daily_row.isHidden() else []),
        editor.save_button, editor.cancel_button]


def test_go_to_date_exact_tab_order(tray, qtbot):
    tray.calendar_widget.show()
    tray.calendar_widget._open_go_to_date_window()
    window = tray.calendar_widget.go_to_window
    window.entry_focus.setFocus(Qt.FocusReason.OtherFocusReason)
    assert _tab_chain(window, qtbot) == [
        window.month_combo, window.year_input, window.confirm_button, window.cancel_button]


def test_compact_reminder_page_exact_tab_order(tray, qtbot):
    window = tray.calendar_widget
    window.show()
    window._show_event_input_widget(window.current_date + jdatetime.timedelta(days=20))
    editor = window.event_input_widget
    editor.text_edit.setPlainText("رویداد")
    editor.reminder_checkbox.setChecked(True)
    editor.lead_picker.set_value(7)
    editor.time_field.set_time("12:00")
    editor._update_reminder_hint()
    editor._open_reminder_page()
    editor.entry_focus.setFocus(Qt.FocusReason.OtherFocusReason)
    lead = editor.lead_picker
    # The page's scrolling host is a surface, not a control: it takes no Tab
    # stop, so the walk goes from the picker straight to the buttons.
    assert _tab_chain(window, qtbot) == [
        *(chip for chip in lead._chips.values() if chip.isVisible() and chip.isEnabled()
          and chip.focusPolicy() & Qt.FocusPolicy.TabFocus),
        *([lead._custom_chip] if lead._custom_chip.isVisible()
          and lead._custom_chip.isEnabled()
          and lead._custom_chip.focusPolicy() & Qt.FocusPolicy.TabFocus else []),
        editor.time_field._hour_cell, editor.time_field._minute_cell,
        *editor.time_presets._chips, editor.daily_checkbox,
        editor.save_button, editor.cancel_button]
