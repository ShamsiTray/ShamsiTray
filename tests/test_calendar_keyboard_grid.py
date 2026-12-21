"""Keyboard and reader behavior of the calendar's day grid."""
import datetime

import jdatetime
import pytest
from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QAccessible, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui.windows.calendar_window import PersianCalendarWidget
from config import APP_CONFIG
from utils.ui_helpers import contrast_ratio, mix_colors


@pytest.fixture
def calendar(qtbot):
    widget = PersianCalendarWidget({}, {})
    qtbot.addWidget(widget)
    widget.current_date = widget.selected_date = widget.display_date = jdatetime.date(1404, 12, 29)
    widget.fill_calendar_grid()
    widget.show()
    QApplication.setActiveWindow(widget)
    qtbot.waitUntil(widget.isVisible)
    return widget


def cells(calendar):
    return [cell for row in calendar.day_labels for cell in row]


def focused_date():
    return QApplication.focusWidget().jalali_date


def focus_day(calendar, day):
    target = next(cell for cell in cells(calendar) if cell.jalali_date == day)
    target.setFocus(Qt.FocusReason.TabFocusReason)
    return target


def test_grid_is_one_tab_stop_on_selected_date(calendar):
    tab_stops = [cell for cell in cells(calendar)
                 if cell.focusPolicy() & Qt.FocusPolicy.TabFocus]
    assert len(tab_stops) == 1
    assert tab_stops[0].jalali_date == calendar.selected_date
    calendar.gregorian_date_label.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(calendar.gregorian_date_label, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is tab_stops[0]
    QTest.keyClick(tab_stops[0], Qt.Key.Key_Tab)
    assert QApplication.focusWidget() not in cells(calendar)


def test_rtl_arrows_move_focus_without_selecting(calendar):
    target = next(cell for cell in cells(calendar) if cell.jalali_date == calendar.selected_date)
    target.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(target, Qt.Key.Key_Right)
    assert focused_date() == calendar.selected_date - datetime.timedelta(days=1)
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Left)
    assert focused_date() == calendar.selected_date


def test_page_down_clamps_day_and_enter_selects(calendar):
    target = next(cell for cell in cells(calendar) if cell.jalali_date == calendar.selected_date)
    target.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(target, Qt.Key.Key_PageDown)
    assert focused_date() == jdatetime.date(1405, 1, 29)
    assert calendar.selected_date == jdatetime.date(1404, 12, 29)
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Space)
    assert calendar.selected_date == jdatetime.date(1405, 1, 29)


def test_day_accessibility_names_events_and_holidays(calendar):
    day = calendar.selected_date
    calendar.holidays_cache = {day.year: {(day.month, day.day): ["جشن"]}}
    calendar.user_events = {day.strftime("%Y-%m-%d"): {
        "text": "event", "recurrence": "none", "remove_after_finish": False}}
    calendar.fill_calendar_grid()
    target = next(cell for cell in cells(calendar) if cell.jalali_date == day)
    assert "جشن" in target.accessibleName()
    assert "رویداد" in target.accessibleName()
    assert QAccessible.queryAccessibleInterface(target).role() == QAccessible.Role.Cell
    assert calendar.calendar_grid.accessibleName()
    assert QAccessible.queryAccessibleInterface(calendar.calendar_grid).role() == QAccessible.Role.Table


@pytest.mark.parametrize("key,offset", [
    (Qt.Key.Key_Up, -7), (Qt.Key.Key_Down, 7),
    (Qt.Key.Key_Home, -6), (Qt.Key.Key_End, 0),
])
def test_week_keys_follow_the_row(calendar, key, offset):
    day = calendar.selected_date
    target = focus_day(calendar, day)
    QTest.keyClick(target, key)
    assert focused_date() == day + datetime.timedelta(days=offset)
    assert calendar.selected_date == day


@pytest.mark.parametrize("day,key,expected", [
    (jdatetime.date(1399, 12, 30), Qt.Key.Key_PageDown, jdatetime.date(1400, 1, 30)),
    (jdatetime.date(1400, 1, 31), Qt.Key.Key_PageUp, jdatetime.date(1399, 12, 30)),
    (jdatetime.date(1404, 1, 31), Qt.Key.Key_PageUp, jdatetime.date(1403, 12, 30)),
    (jdatetime.date(1403, 1, 31), Qt.Key.Key_PageUp, jdatetime.date(1402, 12, 29)),
])
def test_page_keys_keep_or_clamp_day_across_year(calendar, day, key, expected):
    calendar.selected_date = calendar.display_date = day
    calendar.fill_calendar_grid()
    QTest.keyClick(focus_day(calendar, day), key)
    assert focused_date() == expected
    assert (calendar.display_date.year, calendar.display_date.month) == (expected.year, expected.month)


@pytest.mark.parametrize("edge,key,delta", [
    (0, Qt.Key.Key_Right, -1), (-1, Qt.Key.Key_Left, 1),
])
def test_arrow_crosses_both_visible_edges(calendar, edge, key, delta):
    cell = cells(calendar)[edge]
    day = cell.jalali_date
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(cell, key)
    expected = day + datetime.timedelta(days=delta)
    assert focused_date() == expected
    assert (calendar.display_date.year, calendar.display_date.month) == (expected.year, expected.month)


def test_control_home_focuses_today_without_selecting(calendar):
    calendar.current_date = jdatetime.date(1405, 4, 8)
    selected = calendar.selected_date
    QTest.keyClick(focus_day(calendar, selected), Qt.Key.Key_Home,
                   Qt.KeyboardModifier.ControlModifier)
    assert focused_date() == calendar.current_date
    assert calendar.selected_date == selected


def test_browsed_date_is_tab_stop_if_selection_and_today_are_offscreen(calendar):
    calendar.display_date = jdatetime.date(1405, 7, 12)
    calendar.fill_calendar_grid()
    target = [cell for cell in cells(calendar) if cell.focusPolicy() & Qt.FocusPolicy.TabFocus]
    assert len(target) == 1
    assert target[0].jalali_date == calendar.display_date


def test_mouse_click_on_another_day_removes_keyboard_ring(calendar):
    before = focus_day(calendar, calendar.selected_date)
    assert before._keyboard_focused
    other = next(cell for cell in cells(calendar)
                 if cell.jalali_date == calendar.selected_date - datetime.timedelta(days=1))
    QTest.mouseClick(other, Qt.MouseButton.LeftButton)
    assert calendar.selected_date == other.jalali_date
    assert not any(cell.hasFocus() and cell._keyboard_focused for cell in cells(calendar))
    assert other.focusPolicy() & Qt.FocusPolicy.TabFocus


def test_tab_reentry_returns_to_selection_not_unselected_cursor(calendar):
    selected = calendar.selected_date
    QTest.keyClick(focus_day(calendar, selected), Qt.Key.Key_Right)
    moved = QApplication.focusWidget()
    assert moved.jalali_date != selected
    QTest.keyClick(moved, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() not in cells(calendar)
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Backtab)
    assert focused_date() == selected


@pytest.mark.parametrize("key,modifier", [
    (Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
    (Qt.Key.Key_Enter, Qt.KeyboardModifier.NoModifier),
    (Qt.Key.Key_Menu, Qt.KeyboardModifier.NoModifier),
    (Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier),
])
def test_keyboard_menu_keeps_original_day_during_refill(calendar, qtbot, key, modifier):
    day = calendar.selected_date
    cell = focus_day(calendar, day)
    received = []
    cell.distance_requested.disconnect(calendar._show_date_distance)
    cell.distance_requested.connect(received.append)
    observed = []
    timer = QTimer(calendar)
    timer.setSingleShot(True)

    def use_menu():
        menu = QApplication.activePopupWidget()
        if menu is None:
            observed.append("missing")
            return
        observed.append(menu)
        calendar.display_date = jdatetime.date(1405, 3, 10)
        calendar.fill_calendar_grid()
        action = next(action for action in menu.actions()
                      if getattr(action, "defaultWidget", lambda: None)() is not None
                      and action.defaultWidget().accessibleName() == "فاصله تا امروز")
        menu.setActiveAction(action)
        QTest.keyClick(menu, Qt.Key.Key_Return)
        if menu.isVisible():
            menu.close()

    timer.timeout.connect(use_menu)
    timer.start(50)
    QTest.keyClick(cell, key, modifier)
    assert observed and observed[0] != "missing"
    qtbot.waitUntil(lambda: bool(received), timeout=1000)
    assert received == [day]


@pytest.mark.parametrize("kind", ["plain", "today", "friday", "holiday", "event"])
def test_keyboard_ring_is_painted_without_moving_the_day(calendar, qtbot, kind):
    day = jdatetime.date(1405, 4, 10)
    if kind == "friday":
        day += datetime.timedelta(days=(6 - day.weekday()) % 7)
    calendar.display_date = day
    calendar.selected_date = day
    calendar.current_date = day if kind == "today" else jdatetime.date(1405, 4, 1)
    calendar.holidays_cache = ({day.year: {(day.month, day.day): ["جشن"]}}
                               if kind == "holiday" else {})
    calendar.user_events = ({day.strftime("%Y-%m-%d"): {
        "text": "event", "recurrence": "none", "remove_after_finish": False}}
        if kind == "event" else {})
    calendar.fill_calendar_grid()
    target = next(cell for cell in cells(calendar) if cell.jalali_date == day)
    target.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.wait(10)
    geometry = target.geometry()
    without_ring = target.grab().toImage()
    target.clearFocus()
    target.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.wait(10)
    assert target.grab().toImage() != without_ring
    assert target.geometry() == geometry
    QTest.mouseClick(target, Qt.MouseButton.LeftButton)
    qtbot.wait(10)
    assert not any(cell.hasFocus() and cell._keyboard_focused for cell in cells(calendar))
    assert target.grab().toImage() == without_ring


@pytest.mark.parametrize("key", [Qt.Key.Key_Space])
def test_keyboard_selects_the_same_day_as_a_click(calendar, key):
    day = calendar.selected_date - datetime.timedelta(days=2)
    target = focus_day(calendar, day)
    QTest.keyClick(target, key)
    keyboard_state = (calendar.selected_date, calendar.display_date,
                      calendar.gregorian_date_label.text(), target.styleSheet())
    calendar.selected_date = calendar.display_date = day + datetime.timedelta(days=2)
    calendar.fill_calendar_grid()
    target = next(cell for cell in cells(calendar) if cell.jalali_date == day)
    QTest.mouseClick(target, Qt.MouseButton.LeftButton)
    assert (calendar.selected_date, calendar.display_date,
            calendar.gregorian_date_label.text(), target.styleSheet()) == keyboard_state


def test_escape_from_keyboard_menu_returns_to_day_with_ring(calendar):
    cell = focus_day(calendar, calendar.selected_date)
    timer = QTimer(calendar)
    timer.setSingleShot(True)

    def dismiss():
        menu = QApplication.activePopupWidget()
        if menu:
            QTest.keyClick(menu, Qt.Key.Key_Escape)

    timer.timeout.connect(dismiss)
    timer.start(50)
    QTest.keyClick(cell, Qt.Key.Key_Menu)
    assert calendar.isVisible()
    assert cell.hasFocus()
    assert cell._keyboard_focused


def test_grid_wrapper_keeps_the_layout_at_its_natural_height(calendar):
    assert calendar.calendar_grid.height() == calendar.calendar_grid_layout.sizeHint().height()


@pytest.mark.parametrize("edge,key", [
    (jdatetime.date(1200, 1, 1), Qt.Key.Key_Right),
    (jdatetime.date(1600, 12, 29), Qt.Key.Key_PageDown),
])
def test_keyboard_respects_the_supported_year_bounds(calendar, edge, key):
    calendar.display_date = calendar.selected_date = edge
    calendar.fill_calendar_grid()
    QTest.keyClick(focus_day(calendar, edge), key)
    assert focused_date() == edge
    assert calendar.display_date == edge


def test_copy_menu_keeps_original_day_after_refill(calendar):
    day = calendar.selected_date
    cell = focus_day(calendar, day)
    clipboard = QApplication.clipboard()
    clipboard.clear()
    seen = []
    timer = QTimer(calendar)
    timer.setSingleShot(True)

    def use_menu():
        menu = QApplication.activePopupWidget()
        if menu is None:
            seen.append("missing")
            return
        calendar.display_date = jdatetime.date(1405, 3, 10)
        calendar.fill_calendar_grid()
        copy_action = next(action for action in menu.actions() if action.menu() is not None)
        menu.setActiveAction(copy_action)
        QTest.keyClick(menu, Qt.Key.Key_Left)
        submenu = QApplication.activePopupWidget()
        if submenu is menu or submenu is None:
            seen.append("submenu missing")
            menu.close()
            return
        action = next(action for action in submenu.actions() if not action.isSeparator())
        submenu.setActiveAction(action)
        QTest.keyClick(submenu, Qt.Key.Key_Return)
        seen.append("copied")
        submenu.close()
        menu.close()

    timer.timeout.connect(use_menu)
    timer.start(50)
    QTest.keyClick(cell, Qt.Key.Key_Menu)
    assert seen == ["copied"]
    assert clipboard.text() == f"{day.year:04d}/{day.month:02d}/{day.day:02d}"


@pytest.mark.parametrize("kind", ["today", "event"])
def test_keyboard_ring_contrasts_with_the_rendered_day(calendar, qtbot, kind):
    day = jdatetime.date(1405, 4, 10)
    calendar.display_date = calendar.selected_date = day
    calendar.current_date = day if kind == "today" else jdatetime.date(1405, 4, 1)
    calendar.user_events = ({day.strftime("%Y-%m-%d"): {
        "text": "event", "recurrence": "none", "remove_after_finish": False}}
        if kind == "event" else {})
    calendar.fill_calendar_grid()
    cell = focus_day(calendar, day)
    cell.clearFocus()
    cell.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.wait(10)
    before = calendar.grab().toImage()
    cell.clearFocus()
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.wait(10)
    after = calendar.grab().toImage()
    dpr = after.devicePixelRatio()
    pos = cell.mapTo(calendar, QPoint(0, 0))
    left, top = round(pos.x() * dpr), round(pos.y() * dpr)
    ratios = [contrast_ratio(before.pixelColor(x, y), after.pixelColor(x, y))
              for x in range(left + round(10 * dpr), left + round(25 * dpr))
              for y in range(top + round(1 * dpr), top + round(5 * dpr))]
    assert max(ratios) >= 3


@pytest.mark.parametrize("kind", ["today", "event", "holiday", "plain"])
@pytest.mark.parametrize("hover", [False, True])
def test_keyboard_ring_contrast_across_themes(calendar, kind, hover):
    day = jdatetime.date(1405, 4, 10)
    calendar.selected_date = calendar.display_date = day
    calendar.current_date = day if kind == "today" else jdatetime.date(1405, 4, 1)
    calendar.holidays_cache = ({day.year: {(day.month, day.day): ["جشن"]}}
                               if kind == "holiday" else {})
    calendar.user_events = ({day.strftime("%Y-%m-%d"): {
        "text": "event", "recurrence": "none", "remove_after_finish": False}}
        if kind == "event" else {})
    cell = next(cell for row in calendar.day_labels for cell in row)
    cell.jalali_date = day
    cell.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, hover)
    for theme, _, palette in APP_CONFIG.theme_catalog():
        APP_CONFIG.set_theme(theme)
        style = calendar._determine_day_style(day, True)
        fill = style.hover_background_color if hover else style.background_color
        ground = palette["BACKGROUND_COLOR"]
        if fill.startswith("rgba("):
            red, green, blue, alpha = [float(part.strip()) for part in fill[5:-1].split(",")]
            ground = mix_colors(ground, QColor(int(red), int(green), int(blue)).name(),
                                alpha if alpha <= 1 else alpha / 255)
        elif fill != "transparent":
            ground = fill
        ink = calendar.day_focus_ring_color(cell)
        assert contrast_ratio(QColor(ink), QColor(ground)) >= 4, (theme, kind, hover)
        neutral = QColor.fromHsl(0, 0, QColor(palette["TEXT_COLOR"]).lightness())
        if contrast_ratio(neutral, QColor(ground)) >= 4:
            assert QColor(ink).name() == neutral.name()


def test_tab_enters_on_today_when_selection_is_outside_the_grid(calendar):
    calendar.current_date = calendar.display_date = jdatetime.date(1405, 7, 12)
    calendar.selected_date = jdatetime.date(1404, 1, 1)
    calendar.fill_calendar_grid()
    stop = next(cell for cell in cells(calendar)
                if cell.focusPolicy() & Qt.FocusPolicy.TabFocus)
    assert stop.jalali_date == calendar.current_date


@pytest.mark.parametrize("kind", ["add", "edit", "remove"])
def test_keyboard_event_action_keeps_opened_date(calendar, qtbot, kind):
    day = calendar.selected_date
    calendar.user_events = {day.strftime("%Y-%m-%d"): {
        "text": "event", "recurrence": "none", "remove_after_finish": False}}
    calendar.fill_calendar_grid()
    cell = focus_day(calendar, day)
    signal, slot, caption = {
        "add": (cell.add_event_requested, calendar._show_event_input_widget, "افزودن رویداد"),
        "edit": (cell.edit_event_requested_specific, calendar._show_event_input_for_specific,
                 "ویرایش رویداد"),
        "remove": (cell.remove_event_requested, calendar._remove_event, "حذف رویداد"),
    }[kind]
    signal.disconnect(slot)
    received = []
    signal.connect(lambda *args: received.append(args))
    timer = QTimer(calendar)
    timer.setSingleShot(True)

    def choose():
        menu = QApplication.activePopupWidget()
        calendar.display_date = jdatetime.date(1405, 3, 10)
        calendar.fill_calendar_grid()
        action = next(action for action in menu.actions()
                      if getattr(action, "defaultWidget", lambda: None)() is not None
                      and action.defaultWidget().accessibleName() == caption)
        menu.setActiveAction(action)
        QTest.keyClick(menu, Qt.Key.Key_Return)
        if menu.isVisible():
            menu.close()

    timer.timeout.connect(choose)
    timer.start(50)
    QTest.keyClick(cell, Qt.Key.Key_Menu)
    qtbot.waitUntil(lambda: bool(received), timeout=1000)
    assert received[0][0] == day


@pytest.mark.parametrize("activation", [Qt.Key.Key_Return, Qt.Key.Key_Space])
def test_day_menu_action_responds_to_keyboard_activation(calendar, qtbot, activation):
    day = calendar.selected_date
    cell = focus_day(calendar, day)
    cell.distance_requested.disconnect(calendar._show_date_distance)
    received = []
    cell.distance_requested.connect(received.append)
    timer = QTimer(calendar)
    timer.setSingleShot(True)

    def choose():
        menu = QApplication.activePopupWidget()
        action = next(action for action in menu.actions()
                      if getattr(action, "defaultWidget", lambda: None)() is not None
                      and action.defaultWidget().accessibleName() == "فاصله تا امروز")
        menu.setActiveAction(action)
        QTest.keyClick(menu, activation)
        if menu.isVisible():
            menu.close()

    timer.timeout.connect(choose)
    timer.start(50)
    QTest.keyClick(cell, Qt.Key.Key_Menu)
    qtbot.waitUntil(lambda: bool(received), timeout=1000)
    assert received == [day]
