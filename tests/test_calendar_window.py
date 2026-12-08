"""Tests for ui.windows.calendar_window: grid filling, navigation, day
styling, the event editor overlay and the go-to-date popup."""
import datetime

import jdatetime
import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG, Config
from ui.windows import base_window as base_window_module
from ui.windows import calendar_window as calendar_window_module
from ui.windows.calendar_window import (EVENT_EDITOR_DRAFT_TTL_MS, DayStyle,
                                        PersianCalendarWidget)
from ui.widgets import confirm_dialog as confirm_dialog_module
from ui.widgets.calendar_day_cell import ClickableLabel
from ui.widgets.go_to_date import GoToDateWindow
from utils.date_utils import to_persian_digits
from utils.ui_helpers import mix_colors
from utils.event_io import REMINDER_DAILY_FIELD, REMINDER_FIELD


@pytest.fixture
def calendar(qtbot):
    widget = PersianCalendarWidget({}, {})
    qtbot.addWidget(widget)
    widget.show()  # real visibility semantics for children/overlays
    return widget


# --- construction & grid ---------------------------------------------------------


def test_window_sized_to_config(calendar):
    assert calendar.width() == APP_CONFIG.CALENDAR_WIDTH
    assert calendar.height() == APP_CONFIG.CALENDAR_HEIGHT


@pytest.mark.parametrize("kind", ["holiday", "event", "both"])
@pytest.mark.parametrize("selected", [True, False])
def test_today_special_keeps_palette_ink_and_v1_wash(calendar, kind, selected):
    day = jdatetime.date(1405, 9, 9)
    calendar.current_date = day
    calendar.selected_date = day if selected else day + datetime.timedelta(days=1)
    calendar.holidays_cache = ({day.year: {(day.month, day.day): ["Holiday"]}}
                               if kind in ("holiday", "both") else {})
    calendar.user_events = ({day.strftime("%Y-%m-%d"): {
        "text": "Event", "recurrence": "none", "remove_after_finish": False}}
        if kind in ("event", "both") else {})
    original = Config.current_palette
    try:
        for theme, _, palette in APP_CONFIG.theme_catalog():
            APP_CONFIG.set_theme(theme)
            style = calendar._determine_day_style(day, True)
            base = palette["ACCENT_COLOR" if kind == "event" else "HOLIDAY_COLOR"]
            ground = mix_colors(palette["BACKGROUND_COLOR"], base, 0.30 if selected else 0.15)
            assert style.text_color == style.hover_text_color == base
            assert style.background_color == style.hover_background_color == ground
            assert base in style.border_style
            calendar.selected_date = day + datetime.timedelta(days=1) if selected else day
            other = calendar._determine_day_style(day, True)
            assert other.background_color != style.background_color, (theme, kind)
            calendar.selected_date = day if selected else day + datetime.timedelta(days=1)
    finally:
        Config.current_palette = original


@pytest.mark.parametrize("theme", ["dark", "nord", "isfahan_ivory", "burgundy_and_blue"])
def test_today_special_number_uses_holiday_color_in_rendered_calendar(calendar, theme, qtbot):
    original = Config.current_palette
    try:
        APP_CONFIG.set_theme(theme)
        day = jdatetime.date(1405, 9, 9)
        calendar.current_date = calendar.selected_date = calendar.display_date = day
        calendar.holidays_cache = {day.year: {(day.month, day.day): ["Holiday"]}}
        calendar.update_styles()
        qtbot.wait(20)
        cell = next(cell for row in calendar.day_labels for cell in row
                    if cell.jalali_date == day)
        image = calendar.grab().toImage()
        dpr = image.devicePixelRatio()
        origin = cell.mapTo(calendar, QPoint(0, 0))
        x, y = round(origin.x() * dpr), round(origin.y() * dpr)
        width, height = round(cell.width() * dpr), round(cell.height() * dpr)
        ground = image.pixelColor(x + round(8 * dpr), y + round(8 * dpr))
        expected = QColor(calendar._determine_day_style(day, True).text_color)
        ink = min((image.pixelColor(px, py)
                   for px in range(x + round(8 * dpr), x + width - round(8 * dpr))
                   for py in range(y + round(8 * dpr), y + height - round(8 * dpr))),
                  key=lambda color: sum((a - b) ** 2 for a, b in
                                        zip(color.getRgb()[:3], expected.getRgb()[:3])))
        assert ink == expected
        assert ground != ink
    finally:
        Config.current_palette = original


@pytest.mark.parametrize("kind", ["plain", "friday", "event", "event_friday", "holiday", "both"])
def test_selecting_special_today_is_visible(calendar, kind, qtbot):
    day = jdatetime.date(1405, 9, 13 if kind in ("friday", "event_friday") else 4)
    calendar.display_date = calendar.current_date = day
    calendar.selected_date = day + datetime.timedelta(days=1)
    calendar.holidays_cache = ({day.year: {(day.month, day.day): ["Holiday"]}}
                               if kind in ("holiday", "both") else {})
    calendar.user_events = ({day.strftime("%Y-%m-%d"): {"text": "Event"}}
                            if kind in ("event", "event_friday", "both") else {})
    calendar.fill_calendar_grid()
    before = calendar._determine_day_style(day, True)
    cell = next(cell for row in calendar.day_labels for cell in row if cell.jalali_date == day)
    before_image = cell.grab().toImage()
    QTest.mouseClick(cell, Qt.MouseButton.LeftButton, pos=cell.rect().center())
    qtbot.wait(10)
    assert calendar.selected_date == day
    after = calendar._determine_day_style(day, True)
    assert (before.background_color, before.border_style) != (
        after.background_color, after.border_style)
    after_image = cell.grab().toImage()
    dpr = after_image.devicePixelRatio()
    x = y = round(8 * dpr)
    assert before_image.pixelColor(x, y) != after_image.pixelColor(x, y)


@pytest.mark.parametrize("holiday,event,friday,expected", [
    (False, False, False, False),
    (False, True, False, False),
    (False, True, True, False),
    (True, False, False, False),
    (True, False, True, True),
    (True, True, False, True),
    (True, True, True, True),
])
def test_holiday_dot_shows_only_collisions(calendar, holiday, event, friday, expected):
    day = jdatetime.date(1405, 9, 13 if friday else 4)
    calendar.display_date = day
    calendar.current_date = calendar.selected_date = day
    calendar.holidays_cache = {day.year: {(day.month, day.day): ["Holiday"]}} if holiday else {}
    calendar.user_events = ({day.strftime("%Y-%m-%d"): {"text": "Event"}}
                            if event else {})
    calendar.fill_calendar_grid()
    cell = next(cell for row in calendar.day_labels for cell in row if cell.jalali_date == day)
    assert cell._day_dots == (0, expected, False)
    if holiday:
        assert "تعطیل: Holiday" in cell.accessibleName()
    if event:
        assert "رویداد" in cell.accessibleName()


@pytest.mark.parametrize("direction", [-1, 1])
def test_holiday_dot_is_muted_outside_displayed_month(calendar, direction):
    day = jdatetime.date(1405, 9, 1 if direction < 0 else 30)
    calendar.display_date = day
    calendar.fill_calendar_grid()
    other = next(cell.jalali_date for row in calendar.day_labels for cell in row
                 if ((cell.jalali_date.month < day.month) if direction < 0
                     else (cell.jalali_date.month > day.month)))
    calendar.holidays_cache = {other.year: {(other.month, other.day): ["Holiday"]}}
    calendar.user_events = {other.strftime("%Y-%m-%d"): {"text": "Event"}}
    calendar.fill_calendar_grid()
    cell = next(cell for row in calendar.day_labels for cell in row if cell.jalali_date == other)
    assert cell._day_dots == (0, True, True)
    calendar.display_date = other
    calendar.fill_calendar_grid()
    cell = next(cell for row in calendar.day_labels for cell in row if cell.jalali_date == other)
    assert cell._day_dots == (0, True, False)


def test_several_events_on_one_date_get_a_dot_each_beyond_the_first(calendar):
    """One event is the day number's own accent ink, so it needs no dot; each
    further event stacks a dot. A date holds at most three events - one per
    recurrence mode - so the grid's own ceiling is two dots."""
    day = jdatetime.date(1405, 9, 4)
    calendar.display_date = day
    calendar.holidays_cache = {}
    # The store's three modes that can land on one visible date.
    keys = [day.strftime("%Y-%m-%d"), "0000-09-04", "0000-00-04"]
    for count, expected in ((1, 0), (2, 1), (3, 2)):
        calendar.user_events = {keys[index]: {"text": f"E{index}"}
                                for index in range(count)}
        calendar.fill_calendar_grid()
        cell = next(cell for row in calendar.day_labels for cell in row
                    if cell.jalali_date == day)
        assert cell._day_dots == (expected, False, False)


def test_the_dot_row_stops_at_what_the_cell_can_hold(qtbot):
    """A count past the store's own ceiling still paints inside the cell - the
    row clamps to MAX_EVENT_DOTS instead of running off the day's edge."""
    from ui.widgets.calendar_day_cell import MAX_EVENT_DOTS, CalendarDayCell

    cell = CalendarDayCell()
    qtbot.addWidget(cell)
    cell.set_day_dots(events=6, holiday=True)
    assert cell._day_dots == (MAX_EVENT_DOTS, True, False)


def test_holiday_dot_paints_exact_color_and_muted_alpha(qtbot):
    from ui.widgets.calendar_day_cell import CalendarDayCell

    cell = CalendarDayCell()
    qtbot.addWidget(cell)
    cell.resize(40, 40)
    cell.setStyleSheet("background-color: #ffffff;")
    cell.show()
    holiday = APP_CONFIG.get_current_palette()["HOLIDAY_COLOR"]
    for muted in (False, True):
        cell.set_day_dots(holiday=True, muted=muted)
        image = cell.grab().toImage()
        dpr = image.devicePixelRatio()
        actual = image.pixelColor(round(20 * dpr), round(34 * dpr))
        expected = QColor(mix_colors("#ffffff", holiday, 0.45) if muted else holiday)
        assert all(abs(a - b) <= 1 for a, b in zip(actual.getRgb()[:3], expected.getRgb()[:3]))


def test_event_and_holiday_dots_paint_one_row_in_order(qtbot):
    """Accent dots first, the holiday dot last, one centred row: with 3 events
    and a holiday the row is accent · accent · holiday, so a date that is both
    busy and official says both at once."""
    from ui.widgets.calendar_day_cell import CalendarDayCell

    cell = CalendarDayCell()
    qtbot.addWidget(cell)
    cell.resize(40, 40)
    cell.setStyleSheet("background-color: #ffffff;")
    cell.show()
    palette = APP_CONFIG.get_current_palette()
    cell.set_day_dots(events=3, holiday=True)
    image = cell.grab().toImage()
    dpr = image.devicePixelRatio()
    for x, ink in ((12, palette["ACCENT_COLOR"]), (20, palette["ACCENT_COLOR"]),
                   (28, palette["HOLIDAY_COLOR"])):
        actual = image.pixelColor(round(x * dpr), round(34 * dpr))
        expected = QColor(ink)
        assert all(abs(a - b) <= 1
                   for a, b in zip(actual.getRgb()[:3], expected.getRgb()[:3])), x


def test_grid_has_six_rows_seven_cols(calendar):
    assert len(calendar.day_labels) == PersianCalendarWidget.ROWS
    assert all(len(row) == PersianCalendarWidget.COLS for row in calendar.day_labels)
    assert all(isinstance(cell, ClickableLabel) for row in calendar.day_labels for cell in row)


def test_grid_opens_on_current_month(calendar):
    today = jdatetime.date.today()
    assert calendar.display_date == today
    assert calendar.month_label.text() == APP_CONFIG.PERSIAN_MONTHS[today.month - 1]
    assert calendar.year_label.text() == to_persian_digits(today.year)


def test_the_header_title_follows_the_browsed_month_and_the_date_line_the_selection(calendar):
    """R13-11 is intentional: the title names the month on screen, while the
    Gregorian line reports the SELECTED cell - the two answer different
    questions, and pinning both keeps a later "fix" from silently changing
    what the header means."""
    calendar.display_date = jdatetime.date(1405, 1, 1)
    calendar.selected_date = jdatetime.date(1405, 9, 6)
    calendar._update_header()
    assert calendar.month_label.text() == APP_CONFIG.PERSIAN_MONTHS[0]
    assert calendar.year_label.text() == to_persian_digits(1405)
    assert calendar.gregorian_date_label.text() == calendar.selected_date.togregorian().strftime("%m/%d/%Y")


def test_month_header_fits_immediately_after_each_navigation(calendar, qtbot):
    calendar.display_date = jdatetime.date(1405, 1, 1)
    calendar.fill_calendar_grid()
    qtbot.wait(30)
    for _ in range(12):
        QTest.mouseClick(calendar.left_arrow_btn, Qt.MouseButton.LeftButton)
        label = calendar.month_label
        assert label.contentsRect().width() >= label.sizeHint().width()


def test_header_buttons_fit_their_own_font_metrics(calendar):
    for button in (calendar.left_arrow_btn, calendar.right_arrow_btn, calendar.today_btn):
        metrics = button.fontMetrics()
        assert button.width() >= metrics.horizontalAdvance(button.text()) + 2
        assert button.height() >= metrics.height()


def test_header_growth_keeps_calendar_grid_inside_popup(calendar, qtbot):
    qtbot.wait(30)
    for cell in (cell for week in calendar.day_labels for cell in week):
        bounds = cell.rect().translated(cell.mapTo(calendar, QPoint(0, 0)))
        assert calendar.rect().contains(bounds), (calendar.rect(), bounds)


def test_grid_cells_carry_jalali_dates_and_persian_digits(calendar):
    calendar.fill_calendar_grid()
    cells = [cell for row in calendar.day_labels for cell in row]
    assert len(cells) == 42
    first = cells[0].jalali_date
    second = cells[1].jalali_date
    assert (second - first).days == 1  # sequential days
    for cell in cells:
        assert cell.text() == to_persian_digits(cell.jalali_date.day)


def test_grid_starts_on_the_first_weekday(calendar):
    calendar.display_date = jdatetime.date(1404, 5, 1)
    calendar.fill_calendar_grid()
    first_cell = calendar.day_labels[0][0]
    first_of_month = jdatetime.date(1404, 5, 1)
    offset = first_of_month.weekday()  # cells back-fill from the week start
    assert first_cell.jalali_date == first_of_month - jdatetime.timedelta(days=offset)


def test_adjacent_month_days_are_greyed(calendar):
    calendar.display_date = jdatetime.date(1404, 5, 15)
    calendar.fill_calendar_grid()
    grey = APP_CONFIG.current_palette["GREY_COLOR"]
    outside_plain_cells = [cell for row in calendar.day_labels for cell in row
                           if cell.jalali_date.month != 5 and cell.jalali_date.weekday() != 6]
    assert outside_plain_cells, "1404-05 never fills a 6x7 grid edge to edge"
    for cell in outside_plain_cells:
        assert grey in cell.styleSheet()


# --- day styling ------------------------------------------------------------------


def test_holiday_day_is_holiday_red(calendar):
    calendar.holidays_cache = {1404: {(5, 3): ["جشن بزرگ"]}}
    style = calendar._determine_day_style(jdatetime.date(1404, 5, 3), True)
    assert style.text_color == APP_CONFIG.current_palette["HOLIDAY_COLOR"]


def test_friday_is_holiday_red(calendar):
    friday = None
    for day in range(1, 29):
        candidate = jdatetime.date(1404, 5, day)
        if candidate.weekday() == 6:
            friday = candidate
            break
    style = calendar._determine_day_style(friday, True)
    assert style.text_color == APP_CONFIG.current_palette["HOLIDAY_COLOR"]


def test_user_event_day_is_accent(calendar):
    calendar.user_events = {"1404-05-04": {"text": "yaddasht", "recurrence": "none",
                                            "remove_after_finish": False}}
    style = calendar._determine_day_style(jdatetime.date(1404, 5, 4), True)
    assert style.text_color == APP_CONFIG.current_palette["ACCENT_COLOR"]


def test_today_and_selected_get_border(calendar):
    target = jdatetime.date(1404, 5, 5)
    calendar.current_date = target
    calendar.selected_date = target
    style = calendar._determine_day_style(target, True)
    assert style.border_style.startswith("1px solid")
    assert style.font_size == 17  # today pops one size up


@pytest.mark.parametrize("theme", [Config.Theme.DARK, "catppuccin_latte"])
def test_out_of_month_holiday_is_tinted_not_full_red(calendar, theme):
    """Out-of-month days carry the holiday tint via rgba(), never the full red.

    The tint derives from the active palette's holiday colour, so it is asserted
    in both themes rather than against the dark one's literal.
    """
    APP_CONFIG.set_theme(theme)
    tint = QColor(APP_CONFIG.get_current_palette()["HOLIDAY_COLOR"])
    calendar.holidays_cache = {1404: {(4, 30): ["جشن ماه قبل"]}}
    style = calendar._determine_day_style(jdatetime.date(1404, 4, 30), False)
    assert style.text_color.startswith(
        f"rgba({tint.red()}, {tint.green()}, {tint.blue()}, ")
    assert not style.text_color.startswith("#")  # a tint, not the solid colour
    assert style.border_style == "none"


def test_tooltip_html_escapes_holiday_reasons(calendar):
    calendar.holidays_cache = {1404: {(5, 3): ["<b>恶意</b> title"]}}
    style = calendar._determine_day_style(jdatetime.date(1404, 5, 3), True)
    assert "&lt;b&gt;" in style.tooltip  # escaped, never raw HTML from data
    assert "<b>恶意</b>" not in style.tooltip


def test_tooltip_combines_holiday_and_event_lines(calendar):
    calendar.holidays_cache = {1404: {(5, 3): ["جشن"]}}
    calendar.user_events = {"1404-05-03": {"text": "important!", "recurrence": "none",
                                            "remove_after_finish": False}}
    style = calendar._determine_day_style(jdatetime.date(1404, 5, 3), True)
    assert "جشن" in style.tooltip and "important!" in style.tooltip
    assert style.tooltip.startswith("<qt>")


def test_tooltip_lists_every_event_on_the_date(calendar):
    """A one-time and a monthly event on one date both appear in the tooltip.

    Only the priority winner was listed, so the monthly event looked absent from
    the very surface a user reads to find out what is scheduled."""
    calendar.user_events = {
        "1404-05-03": {"text": "one-time thing", "recurrence": "none",
                       "remove_after_finish": False},
        "0000-00-03": {"text": "monthly thing", "recurrence": "monthly",
                       "remove_after_finish": False},
    }
    style = calendar._determine_day_style(jdatetime.date(1404, 5, 3), True)
    assert "one-time thing" in style.tooltip
    assert "monthly thing" in style.tooltip


def test_tooltip_tells_same_text_events_apart_by_recurrence(calendar):
    """Two events on one date may carry the same text - one per recurrence mode.

    Listed bare they printed as two identical lines, in the very surface a user
    reads to find out what is scheduled, so a recurring event now carries the
    same parenthetical the day menu's rows do.
    """
    calendar.user_events = {
        "1404-05-03": {"text": "پرداخت قبض", "recurrence": "none",
                       "remove_after_finish": False},
        "0000-00-03": {"text": "پرداخت قبض", "recurrence": "monthly",
                       "remove_after_finish": False},
    }
    style = calendar._determine_day_style(jdatetime.date(1404, 5, 3), True)
    assert style.tooltip.count("پرداخت قبض") == 2
    assert "پرداخت قبض (ماهانه)" in style.tooltip
    assert "پرداخت قبض (سالانه)" not in style.tooltip


def test_a_lone_monthly_event_tooltip_carries_its_mark(calendar):
    """The mark is not reserved for the collision case: a lone recurring event
    says so, because that is information the cell's colour cannot carry."""
    calendar.user_events = {
        "0000-05-03": {"text": "شارژ ساختمان", "recurrence": "monthly",
                       "remove_after_finish": False},
    }
    style = calendar._determine_day_style(jdatetime.date(1404, 5, 3), True)
    assert "شارژ ساختمان (ماهانه)" in style.tooltip


def test_plain_day_has_no_tooltip(calendar):
    plain = None
    for day in range(1, 28):
        candidate = jdatetime.date(1404, 6, day)
        if candidate.weekday() != 6:
            plain = candidate
            break
    style = calendar._determine_day_style(plain, True)
    assert style.tooltip == ""


# --- navigation --------------------------------------------------------------------


def test_prev_next_month_navigation(calendar):
    calendar.display_date = jdatetime.date(1404, 5, 15)
    calendar.prev_month()
    assert (calendar.display_date.year, calendar.display_date.month) == (1404, 4)
    calendar.next_month()
    calendar.next_month()
    assert (calendar.display_date.year, calendar.display_date.month) == (1404, 6)


def test_navigation_wraps_year_boundaries(calendar):
    calendar.display_date = jdatetime.date(1404, 1, 15)
    calendar.prev_month()
    assert (calendar.display_date.year, calendar.display_date.month) == (1403, 12)
    calendar.next_month()
    calendar.next_month()
    assert (calendar.display_date.year, calendar.display_date.month) == (1404, 2)


def test_navigation_stops_at_supported_year_bounds(calendar):
    """UI-7: navigation clamps to the app-wide 1200-1600 range."""
    calendar.display_date = jdatetime.date(APP_CONFIG.SUPPORTED_MIN_YEAR, 1, 15)
    calendar.prev_month()
    assert calendar.display_date.year == APP_CONFIG.SUPPORTED_MIN_YEAR

    calendar.display_date = jdatetime.date(APP_CONFIG.SUPPORTED_MAX_YEAR, 12, 15)
    calendar.next_month()
    assert calendar.display_date.year == APP_CONFIG.SUPPORTED_MAX_YEAR


def test_day_click_on_an_out_of_range_cell_is_ignored(calendar):
    """The grid's leading/trailing cells belong to the neighbouring month:
    clicking the trailing cell of month 12 of 1600 used to walk the view into
    1601, outside the range navigation and go-to-date are clamped to."""
    calendar.display_date = jdatetime.date(APP_CONFIG.SUPPORTED_MAX_YEAR, 12, 15)
    calendar.fill_calendar_grid()
    trailing = [cell.jalali_date for row in calendar.day_labels for cell in row
                if cell.jalali_date is not None
                and cell.jalali_date.year > APP_CONFIG.SUPPORTED_MAX_YEAR]
    assert trailing, "month 12 of 1600 must show leading days of 1601"

    calendar.day_labels[0][0].clicked.emit(trailing[0])
    assert calendar.display_date.year == APP_CONFIG.SUPPORTED_MAX_YEAR

    calendar.display_date = jdatetime.date(APP_CONFIG.SUPPORTED_MIN_YEAR, 1, 15)
    calendar.fill_calendar_grid()
    leading = [cell.jalali_date for row in calendar.day_labels for cell in row
               if cell.jalali_date is not None
               and cell.jalali_date.year < APP_CONFIG.SUPPORTED_MIN_YEAR]
    assert leading, "month 1 of 1200 must show trailing days of 1199"

    calendar.day_labels[-1][-1].clicked.emit(leading[-1])
    assert calendar.display_date.year == APP_CONFIG.SUPPORTED_MIN_YEAR


def test_navigation_clamps_day_to_target_month_length(calendar):
    # Jalali months 1-6 have 31 days, 7-11 have 30: 06-31 -> 07-30 clamps.
    calendar.display_date = jdatetime.date(1404, 6, 31)
    calendar.next_month()
    assert (calendar.display_date.year, calendar.display_date.month) == (1404, 7)
    assert calendar.display_date.day == 30


def test_go_to_today_resets_all_dates(calendar):
    calendar.display_date = jdatetime.date(1403, 1, 1)
    calendar.selected_date = jdatetime.date(1403, 1, 1)
    calendar.go_to_today()
    today = jdatetime.date.today()
    assert calendar.display_date == today
    assert calendar.selected_date == today
    assert calendar.current_date == today


def test_go_to_date_moves_and_hides_overlay(calendar):
    calendar.go_to_date(1403, 5)
    assert (calendar.display_date.year, calendar.display_date.month) == (1403, 5)
    assert not calendar.overlay_blocker.isVisible()


def test_go_to_date_clamps_day(calendar):
    calendar.display_date = jdatetime.date(1404, 6, 31)
    calendar.go_to_date(1404, 7)  # 30-day month
    assert calendar.display_date.day == 30


def test_go_to_date_with_a_day_selects_it(calendar):
    """An explicit day also becomes the selection - the reminder jump's
    path, so the calendar opens with the occurrence's day highlighted the
    same way a click would leave it. An overlong day clamps to the
    month's length."""
    calendar.go_to_date(1404, 7, 18)
    assert calendar.display_date == jdatetime.date(1404, 7, 18)
    assert calendar.selected_date == jdatetime.date(1404, 7, 18)
    calendar.go_to_date(1404, 7, 31)  # 30-day month
    assert calendar.selected_date == jdatetime.date(1404, 7, 30)


def test_go_to_date_without_a_day_keeps_the_selection(calendar):
    """The go-to-date menu navigates only: the selection stays the user's
    own click state, untouched by a bare month navigation."""
    target = jdatetime.date(1404, 4, 20)
    calendar._on_day_clicked(target)
    calendar.go_to_date(1403, 5)
    assert calendar.selected_date == target
    assert calendar.display_date.year == 1403


def test_go_to_date_invalid_input_is_swallowed(calendar):
    calendar.go_to_date("bogus", "data")  # must not raise
    assert calendar.overlay_blocker.isHidden()


def test_go_to_date_keeps_the_blocker_of_an_open_surface(calendar):
    """A reminder jump can land while the editor or a confirm card still
    owns the dimmer: navigation must not hide that surface's blocker. Only
    the go-to-date dialog's own dimmer comes down when no surface holds it."""
    calendar._show_event_input_widget(calendar.current_date)
    assert calendar.overlay_blocker.isVisible()
    calendar.go_to_date(1403, 5)
    assert calendar.overlay_blocker.isVisible()
    calendar._handle_event_canceled()
    assert not calendar.overlay_blocker.isVisible()

    calendar._present_notice("فاصله تا امروز")
    assert calendar.overlay_blocker.isVisible()
    calendar.go_to_date(1403, 6)
    assert calendar.overlay_blocker.isVisible()
    assert calendar._active_overlay is calendar._notice_overlay
    calendar._dismiss_active_overlay()
    assert not calendar.overlay_blocker.isVisible()


def test_has_open_sub_window_ignores_a_hidden_overlay(calendar):
    """A hidden confirm card is no unfinished work: the flag follows the
    overlay's own visibility, not just the attribute pointing at it."""
    calendar._active_overlay = calendar._remove_overlay
    assert calendar._remove_overlay.isHidden()
    assert calendar.has_open_sub_window() is False
    calendar._present_notice("فاصله تا امروز")
    assert calendar.has_open_sub_window() is True
    calendar._dismiss_active_overlay()
    assert calendar.has_open_sub_window() is False


def test_day_click_selects_and_moves_display(calendar):
    calendar.display_date = jdatetime.date(1404, 5, 15)
    target = jdatetime.date(1404, 4, 20)  # previous-month cell
    calendar._on_day_clicked(target)
    assert calendar.selected_date == target
    assert calendar.display_date == target


def test_day_click_ignored_while_editor_open(calendar, monkeypatch):
    monkeypatch.setattr(calendar.event_input_widget, "isVisible", lambda: True)
    before = calendar.selected_date
    calendar._on_day_clicked(jdatetime.date(1404, 8, 8))
    assert calendar.selected_date == before


def test_gregorian_format_toggle(calendar):
    before = calendar.gregorian_date_label.text()
    calendar._toggle_gregorian_format(None)
    after = calendar.gregorian_date_label.text()
    assert before != after
    # One format is m/d/Y, the other 'Mon DD, YYYY'.
    import re
    assert bool(re.match(r"^\d{2}/\d{2}/\d{4}$", before)) != bool(re.match(r"^[A-Z][a-z]{2} \d{2}, \d{4}$", before))


# --- event editor overlay ---------------------------------------------------------


def test_show_event_input_opens_overlay_for_new_event(calendar):
    jdate = jdatetime.date(1404, 5, 10)
    calendar._show_event_input_widget(jdate)
    assert calendar.event_input_widget.isVisible()
    assert calendar.editing_date == jdate
    assert calendar.overlay_blocker.isVisible()


def test_the_add_editor_is_blank_even_on_an_event_day(calendar):
    """«افزودن رویداد» must create, not edit: it opens empty so a second,
    different event can join whatever the date already holds."""
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {"0000-00-10": {"text": "Take medication", "recurrence": "monthly",
                                           "remove_after_finish": False}}
    calendar._show_event_input_widget(jdate)
    editor = calendar.event_input_widget

    assert editor.text_edit.toPlainText() == ""
    assert calendar._editing_event_key is None
    assert editor.recurrence() == "none"


def test_the_edit_editor_prefills_the_event_it_was_opened_for(calendar):
    jdate = jdatetime.date(1404, 5, 10)
    entry = {"text": "existing", "recurrence": "monthly", "remove_after_finish": False}
    calendar.user_events = {"0000-00-10": entry}
    calendar._show_event_input_for_specific(jdate, "0000-00-10", entry)
    editor = calendar.event_input_widget

    assert editor.text_edit.toPlainText() == "existing"
    assert editor.recurrence() == "monthly"
    assert calendar._editing_event_key == "0000-00-10"


def test_the_modes_already_used_on_the_date_are_greyed_out(calendar):
    """A date can hold only one event per mode, so the add editor disables the
    ones taken instead of silently replacing them after the user fills it in."""
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {"0000-00-10": {"text": "Take medication", "recurrence": "monthly",
                                           "remove_after_finish": False}}
    calendar._show_event_input_widget(jdate)
    combo = calendar.event_input_widget.recurrence_combo

    enabled = {mode: combo.model().item(index).isEnabled()
               for index, mode in enumerate(("none", "monthly", "yearly"))}

    assert enabled == {"none": True, "monthly": False, "yearly": True}
    # The label stays readable - the disabled state is what carries the rule.
    assert combo.itemText(1) == "ماهانه"


def test_a_disabled_mode_is_readable_but_visibly_unavailable(calendar):
    """A mode the date already spent stays listed so it reads as a spent choice,
    not a hidden one, and it is painted in the theme's muted grey."""
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {"0000-00-10": {"text": "Take medication", "recurrence": "monthly",
                                           "remove_after_finish": False}}
    calendar._show_event_input_widget(jdate)
    combo = calendar.event_input_widget.recurrence_combo

    muted = combo.model().item(1).data(Qt.ItemDataRole.ForegroundRole)

    assert muted is not None, "a disabled row must carry its own colour"
    assert QColor(muted) == QColor(APP_CONFIG.get_current_palette()["GREY_COLOR"])
    assert muted != combo.model().item(0).data(Qt.ItemDataRole.ForegroundRole)
    assert muted != combo.model().item(2).data(Qt.ItemDataRole.ForegroundRole)


def test_the_dimmed_modes_follow_the_theme(calendar):
    """The disabled recurrence rows are re-tinted from whichever palette is
    active, so switching the theme moves their grey with it."""
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {"0000-00-10": {"text": "Take medication", "recurrence": "monthly",
                                           "remove_after_finish": False}}
    # The "before" reading is the dark palette's grey: select it rather than
    # inherit whatever the host has active (conftest restores the palette).
    APP_CONFIG.set_theme(Config.Theme.DARK)
    calendar._show_event_input_widget(jdate)
    widget = calendar.event_input_widget
    widget.update_styles()
    dark_grey = widget.recurrence_combo.model().item(1).data(Qt.ItemDataRole.ForegroundRole)

    APP_CONFIG.set_theme("catppuccin_latte")
    widget.update_styles()
    light_grey = widget.recurrence_combo.model().item(1).data(Qt.ItemDataRole.ForegroundRole)

    assert QColor(dark_grey) == QColor(Config.DARK_PALETTE["GREY_COLOR"])
    light_palette = APP_CONFIG._theme_map["catppuccin_latte"]
    assert QColor(light_grey) == QColor(light_palette["GREY_COLOR"])
    assert QColor(light_grey) != QColor(dark_grey)


def test_the_confirm_overlays_follow_the_theme(calendar):
    """(Bug 5) The three confirm overlays are persistent children built once at
    construction and styled in palette colors; update_styles() used to skip
    them, so a theme switch under an open calendar left the delete/merge cards
    dressed in the old palette until the whole popup was rebuilt. All three
    are swept in both directions - a one-way, one-card check could hide a
    card that only drifts when leaving light."""
    overlays = (calendar._notice_overlay, calendar._remove_overlay,
                calendar._merge_overlay)

    APP_CONFIG.set_theme("catppuccin_latte")
    calendar.update_styles()  # must cascade to the overlays like its siblings
    light_fill = APP_CONFIG._theme_map["catppuccin_latte"]["INPUT_BG_COLOR"]
    for overlay in overlays:
        assert light_fill in overlay.detail_label.styleSheet()

    APP_CONFIG.set_theme(Config.Theme.DARK)
    calendar.update_styles()
    dark_fill = Config.DARK_PALETTE["INPUT_BG_COLOR"]
    for overlay in overlays:
        assert dark_fill in overlay.detail_label.styleSheet()


@pytest.mark.parametrize("taken,expected", [
    ({"none": "1404-05-10"}, "monthly"),
    ({"monthly": "0000-00-10"}, "none"),
    ({"yearly": "0000-05-10"}, "none"),
    ({"none": "1404-05-10", "yearly": "0000-05-10"}, "monthly"),
])
def test_the_add_editor_never_starts_on_a_disabled_mode(calendar, taken, expected):
    """«بدون تکرار» is row 0 and the add path prefills it, so a date that
    already holds a one-time event used to open the editor showing a disabled
    row as the active choice - and to report that disabled mode back on save."""
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {
        key: {"text": key, "recurrence": mode, "remove_after_finish": False}
        for mode, key in taken.items()
    }
    calendar._show_event_input_widget(jdate)
    editor = calendar.event_input_widget

    index = editor.recurrence_combo.currentIndex()

    assert index >= 0
    assert editor.recurrence_combo.model().item(index).isEnabled() is True
    assert editor.recurrence() == expected
    assert editor.recurrence() not in taken
    # The row the editor started on is one the date has not spent yet.
    assert editor.recurrence_combo.model().item(index).data(Qt.ItemDataRole.ForegroundRole) is None


def test_the_editor_refuses_to_open_when_every_mode_is_taken(calendar):
    """All three modes on one date leaves nothing to add, so there is no editor
    to open with an unusable mode."""
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {
        "1404-05-10": {"text": "Doctor", "recurrence": "none", "remove_after_finish": False},
        "0000-00-10": {"text": "Take medication", "recurrence": "monthly",
                       "remove_after_finish": False},
        "0000-05-10": {"text": "Dentist", "recurrence": "yearly", "remove_after_finish": False},
    }
    calendar._show_event_input_widget(jdate)

    assert not calendar.event_input_widget.isVisible()
    assert calendar.editing_date is None


def test_opening_the_edit_editor_clears_the_greyed_out_modes(calendar):
    """The editor widget is shared; a disabled row left over from an add must not
    follow the user into an edit, where changing the recurrence is allowed."""
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {"0000-00-10": {"text": "Take medication", "recurrence": "monthly",
                                           "remove_after_finish": False}}
    calendar._show_event_input_widget(jdate)
    calendar._hide_event_input_widget()
    entry = calendar.user_events["0000-00-10"]
    calendar._show_event_input_for_specific(jdate, "0000-00-10", entry)

    combo = calendar.event_input_widget.recurrence_combo
    assert all(combo.model().item(index).isEnabled() for index in range(3))


def test_show_event_input_ignored_when_already_open(calendar, monkeypatch):
    jdate = jdatetime.date(1404, 5, 10)
    calendar._show_event_input_widget(jdate)
    monkeypatch.setattr(calendar.event_input_widget, "isVisible", lambda: True)
    calendar.editing_date = None
    calendar._show_event_input_widget(jdatetime.date(1404, 6, 6))
    assert calendar.editing_date is None  # second request rejected


def test_saved_event_emits_and_closes(calendar, qtbot):
    received = []
    calendar.event_added.connect(lambda j, t, r, a, rem: received.append((j, t, r, a, rem)))
    calendar._show_event_input_widget(jdatetime.date(1404, 5, 10))
    calendar._handle_event_saved("the text", "none", True, None)
    assert received == [(jdatetime.date(1404, 5, 10), "the text", "none", True, None)]
    assert not calendar.event_input_widget.isVisible()
    assert calendar.editing_date is None
    assert calendar.overlay_blocker.isHidden()


def test_canceled_event_only_closes(calendar):
    received = []
    calendar.event_added.connect(lambda *a: received.append(a))
    calendar._show_event_input_widget(jdatetime.date(1404, 5, 10))
    calendar._handle_event_canceled()
    assert received == []
    assert calendar.editing_date is None


# --- key-scoped edits (a day can hold several events) ------------------------------


def _capture_updates(calendar):
    """Collect the key-scoped edit signal and the generic one, side by side."""
    keyed, generic = [], []
    calendar.event_updated_by_key.connect(
        lambda *args: keyed.append(args))
    calendar.event_added.connect(lambda *args: generic.append(args))
    return keyed, generic


def _two_events_on_one_date(calendar):
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {
        "1404-05-10": {"text": "Doctor", "recurrence": "none", "remove_after_finish": True},
        "0000-00-10": {"text": "Pay bills", "recurrence": "monthly", "remove_after_finish": False},
    }
    return jdate


def test_specific_edit_saves_against_the_selected_key(calendar):
    """The per-event menu edits ONE of the day's events: the save must name that
    key instead of falling back to the date-level add."""
    jdate = _two_events_on_one_date(calendar)
    keyed, generic = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "0000-00-10", calendar.user_events["0000-00-10"])

    calendar._handle_event_saved("Pay bills later", "monthly", False, None)

    assert keyed == [("0000-00-10", jdate, "Pay bills later", "monthly", False, "", None)]
    assert generic == []
    assert calendar._editing_event_key is None      # the key dies with the editor


def test_single_event_day_edits_that_event_by_key(calendar):
    """The single-event «ویرایش رویداد» row edits that event by key: switching
    the recurrence must replace it, not add a second copy."""
    jdate = jdatetime.date(1404, 5, 10)
    entry = {"text": "Doctor", "recurrence": "none", "remove_after_finish": False}
    calendar.user_events = {"1404-05-10": entry}
    keyed, generic = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "1404-05-10", entry)
    assert calendar._editing_event_key == "1404-05-10"

    calendar._handle_event_saved("Doctor", "monthly", False, None)

    assert keyed == [("1404-05-10", jdate, "Doctor", "monthly", False, "", None)]
    assert generic == []


def test_a_day_with_several_events_keeps_the_date_level_path(calendar):
    """«افزودن رویداد» stays date-level however many events the date holds: it
    creates a new key rather than editing one of them."""
    jdate = _two_events_on_one_date(calendar)
    keyed, generic = _capture_updates(calendar)
    calendar._show_event_input_widget(jdate)
    assert calendar._editing_event_key is None

    calendar._handle_event_saved("new", "none", False, None)

    assert keyed == []
    assert generic == [(jdate, "new", "none", False, None)]


def test_new_event_still_saves_date_level(calendar):
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {}
    keyed, generic = _capture_updates(calendar)
    calendar._show_event_input_widget(jdate)

    calendar._handle_event_saved("brand new", "none", False, None)

    assert keyed == []
    assert generic == [(jdate, "brand new", "none", False, None)]


def test_adding_to_a_recurring_date_emits_a_new_date_level_event(calendar):
    """The point of the separate add row: a one-time event joins the recurring
    one instead of editing it, so the save carries no key."""
    jdate = jdatetime.date(1404, 5, 10)
    calendar.user_events = {"0000-00-10": {"text": "Take medication", "recurrence": "monthly",
                                           "remove_after_finish": False}}
    keyed, generic = _capture_updates(calendar)
    calendar._show_event_input_widget(jdate)

    calendar._handle_event_saved("Doctor appointment", "none", False, None)

    assert keyed == []
    assert generic == [(jdate, "Doctor appointment", "none", False, None)]


def test_edit_onto_an_occupied_key_asks_before_touching_the_store(calendar):
    """Changing the recurrence can land the event on a key another event owns.
    Overwriting it would silently destroy that event, so nothing is emitted yet."""
    jdate = _two_events_on_one_date(calendar)
    keyed, generic = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "1404-05-10", calendar.user_events["1404-05-10"])

    calendar._handle_event_saved("Doctor", "monthly", False, None)

    assert keyed == [] and generic == []
    assert calendar._merge_overlay.isVisible()
    assert calendar.overlay_blocker.isVisible()
    assert calendar._pending_merge == ("1404-05-10", jdate, "0000-00-10",
                                       "Doctor", "monthly", False, "Doctor", None)
    assert not calendar.event_input_widget.isVisible()


def test_clamped_month_edit_asks_merge_for_the_occupied_clamped_anchor(calendar):
    """Editing a one-time event shown on a clamped day into a monthly one used
    to derive a fresh 0000-00-30 destination, miss the monthly event actually
    occupying the date through its clamped 0000-00-31 key, and emit the edit -
    which the store then refused in silence. The destination resolves through
    the shared anchor rule, so the ask appears and nothing is emitted yet."""
    jdate = jdatetime.date(1405, 7, 30)  # Mehr has 30 days: day 31 clamps to 30
    calendar.user_events = {
        "0000-00-31": {"text": "monthly on the 31st", "recurrence": "monthly",
                       "remove_after_finish": False},
        "1405-07-30": {"text": "One-time", "recurrence": "none", "remove_after_finish": True},
    }
    keyed, generic = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "1405-07-30",
                                            calendar.user_events["1405-07-30"])

    calendar._handle_event_saved("One-time", "monthly", False, None)

    assert keyed == [] and generic == []
    assert calendar._merge_overlay.isVisible()
    assert calendar._pending_merge == ("1405-07-30", jdate, "0000-00-31",
                                       "One-time", "monthly", False, "One-time", None)


def test_confirmed_merge_saves_against_the_occupied_key(calendar):
    jdate = _two_events_on_one_date(calendar)
    keyed, _ = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "1404-05-10", calendar.user_events["1404-05-10"])
    calendar._handle_event_saved("Doctor", "monthly", False, None)

    calendar._merge_overlay.confirm_button.click()

    assert keyed == [("1404-05-10", jdate, "Doctor", "monthly", False, "0000-00-10", None)]
    assert not calendar._merge_overlay.isVisible()
    assert not calendar.overlay_blocker.isVisible()
    assert calendar._pending_merge is None


def test_cancelled_merge_changes_nothing(calendar):
    jdate = _two_events_on_one_date(calendar)
    keyed, generic = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "1404-05-10", calendar.user_events["1404-05-10"])
    calendar._handle_event_saved("Doctor", "monthly", False, None)

    calendar._merge_overlay.cancel_button.click()

    assert keyed == [] and generic == []
    assert calendar.user_events == {
        "1404-05-10": {"text": "Doctor", "recurrence": "none", "remove_after_finish": True},
        "0000-00-10": {"text": "Pay bills", "recurrence": "monthly", "remove_after_finish": False},
    }
    assert not calendar._merge_overlay.isVisible()
    assert calendar.overlay_blocker.isHidden()


def test_merge_ask_previews_the_event_that_would_be_kept(calendar):
    """The question is the description line, the kept event's text is the box -
    the same split the delete card uses."""
    jdate = _two_events_on_one_date(calendar)
    calendar._show_event_input_for_specific(jdate, "1404-05-10", calendar.user_events["1404-05-10"])

    calendar._handle_event_saved("Doctor", "monthly", False, None)

    overlay = calendar._merge_overlay
    assert overlay.message_label.text() == ("رویدادی با تکرار ماهانه از قبل روی این تاریخ "
                                          "وجود دارد؛ ادغام شود؟")
    assert overlay.detail_label.text() == "Pay bills"
    assert overlay.parent() is calendar
    assert not overlay.isWindow()


def test_unchanged_recurrence_never_asks_even_with_another_event_on_the_date(calendar):
    """The target key is the edited event's own key while the recurrence stands, so
    the other event on the date cannot be mistaken for a collision."""
    jdate = _two_events_on_one_date(calendar)
    keyed, _ = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "0000-00-10", calendar.user_events["0000-00-10"])

    calendar._handle_event_saved("Pay bills", "monthly", False, None)

    assert keyed == [("0000-00-10", jdate, "Pay bills", "monthly", False, "", None)]
    assert not calendar._merge_overlay.isVisible()


def test_merge_ask_is_dropped_when_the_source_entry_changed(calendar, monkeypatch):
    """The ask bound consent to the KEY, not to the entry the user saw, and the
    store stays shared while it waits. A source re-worded under the same key
    would have that change discarded by the parked edit, so the yes is dropped
    and reported in the popup - not applied to content nobody approved."""
    jdate = _two_events_on_one_date(calendar)
    keyed, generic = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "1404-05-10",
                                            calendar.user_events["1404-05-10"])
    calendar._handle_event_saved("Doctor", "monthly", False, None)
    assert calendar._pending_merge is not None

    dialogs = []
    monkeypatch.setattr(confirm_dialog_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: dialogs.append(a)))
    # The entry changed under the same key while the ask was pending.
    calendar.user_events["1404-05-10"]["text"] = "تغییر یافته"
    calendar._merge_overlay.confirm_button.click()

    assert keyed == [] and generic == []          # the consent applied to nothing
    assert calendar._pending_merge is None
    assert not calendar._merge_overlay.isVisible()
    # Reported inside the popup: a top-level dialog would take the activation an
    # unpinned calendar closes on.
    assert dialogs == []
    assert calendar._active_overlay is calendar._notice_overlay
    assert calendar._notice_overlay.isVisible()
    assert "ادغام" in calendar._notice_overlay.title_label.text()


def test_hiding_the_calendar_drops_a_pending_merge(calendar):
    """A hidden calendar must not answer a merge later, exactly like the delete ask."""
    jdate = _two_events_on_one_date(calendar)
    keyed, _ = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "1404-05-10", calendar.user_events["1404-05-10"])
    calendar._handle_event_saved("Doctor", "monthly", False, None)

    calendar.hide()
    calendar._merge_overlay.confirm_button.click()

    assert keyed == []


def test_merge_can_only_be_answered_once(calendar):
    jdate = _two_events_on_one_date(calendar)
    keyed, _ = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "1404-05-10", calendar.user_events["1404-05-10"])
    calendar._handle_event_saved("Doctor", "monthly", False, None)

    calendar._merge_overlay.confirm_button.click()
    calendar._on_merge_choice(calendar._merge_overlay.confirm_button.text())

    assert len(keyed) == 1


def test_edited_target_key_mirrors_the_store_rule(calendar):
    jdate = jdatetime.date(1404, 5, 10)
    # Same recurrence: the event keeps its own key even on a clamped occurrence.
    assert calendar._edited_target_key(jdate, "0000-00-31", "monthly") == "0000-00-31"
    # A changed recurrence is re-derived from the occurrence shown.
    assert calendar._edited_target_key(jdate, "1404-05-10", "monthly") == "0000-00-10"
    assert calendar._edited_target_key(jdate, "1404-05-10", "yearly") == "0000-05-10"
    # A new event has no key yet, so there is no target to reason about.
    assert calendar._edited_target_key(jdate, None, "monthly") is None


# --- the reminder rides the calendar's flows -----------------------------------------

def _prefilled_calendar(qtbot, provider):
    widget = PersianCalendarWidget({}, {}, reminder_prefill=provider)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def test_the_add_editor_inherits_the_pair_unticked(qtbot):
    """E1: the remembered lead and clock are the Add's starting values, but
    neither box opens ticked."""
    calendar = _prefilled_calendar(qtbot, lambda: {"days_before": 1, "time": "09:00"})
    # A live day: the prefill is the add flow's promise, and a past day would
    # read as dead and suppress it (the editor's own tests pin that).
    calendar._show_event_input_widget(jdatetime.date.today() + jdatetime.timedelta(days=10))
    editor = calendar.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()
    assert editor.reminder() is None
    qtbot.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == {"days_before": 1, "time": "09:00"}


def test_e1_sequence_one_edit_daily_then_cancel_then_add(qtbot):
    """E1 sequence 1: an edit still shows the event's own daily reminder;
    cancelling it and opening Add leaves both boxes unticked, with the pair
    kept as the tick's starting values."""
    daily = {"days_before": 2, "time": "09:30", REMINDER_DAILY_FIELD: True}
    calendar = _prefilled_calendar(qtbot, lambda: daily)
    jdate = jdatetime.date.today() + jdatetime.timedelta(days=10)
    key = f"{jdate.year:04d}-{jdate.month:02d}-{jdate.day:02d}"
    entry = {"text": "Daily thing", "recurrence": "none",
             "remove_after_finish": False, REMINDER_FIELD: daily}
    calendar.user_events = {key: entry}
    calendar._show_event_input_for_specific(jdate, key, entry)
    editor = calendar.event_input_widget
    assert editor.reminder_checkbox.isChecked()
    assert editor.daily_checkbox.isChecked()
    assert editor.reminder() == daily
    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    assert not calendar.event_input_widget.isVisible()
    calendar._show_event_input_widget(jdate)
    editor = calendar.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()
    assert editor.reminder() is None
    assert editor.lead_picker.value() == 2
    assert editor.time_field.time() == "09:30"
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == {"days_before": 2, "time": "09:30"}
    assert not editor.daily_checkbox.isChecked()


def test_e1_sequence_two_saved_reminder_comes_back_unticked(qtbot):
    """E1 sequence 2: add, tick, save, open Add again - the saved pair is
    still the starting value, but the box comes back unticked."""
    holder = {"pair": {"days_before": 2, "time": "09:30"}}
    calendar = _prefilled_calendar(qtbot, lambda: holder["pair"])
    calendar.event_added.connect(
        lambda j, t, r, a, rem: holder.__setitem__("pair", rem))
    jdate = jdatetime.date.today() + jdatetime.timedelta(days=10)
    calendar._show_event_input_widget(jdate)
    editor = calendar.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor.text_edit, "Probe saved")
    QApplication.processEvents()
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == {"days_before": 2, "time": "09:30"}
    QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    assert holder["pair"] == {"days_before": 2, "time": "09:30"}
    calendar._show_event_input_widget(jdate + jdatetime.timedelta(days=1))
    editor = calendar.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()
    assert editor.reminder() is None
    assert editor.lead_picker.value() == 2
    assert editor.time_field.time() == "09:30"
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == {"days_before": 2, "time": "09:30"}


def test_e1_sequence_three_past_gate_then_live_date(qtbot):
    """E1 sequence 3: a past Add disables the unticked box; the next Add on a
    live day is enabled, still unticked, and ticks into the remembered pair."""
    pair = {"days_before": 2, "time": "09:30"}
    calendar = _prefilled_calendar(qtbot, lambda: pair)
    today = jdatetime.date.today()
    calendar._show_event_input_widget(today - jdatetime.timedelta(days=3))
    editor = calendar.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.reminder_checkbox.isEnabled()
    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    calendar._show_event_input_widget(today + jdatetime.timedelta(days=10))
    editor = calendar.event_input_widget
    assert editor.reminder_checkbox.isEnabled()
    assert not editor.reminder_checkbox.isChecked()
    assert editor.lead_picker.value() == 2
    assert editor.time_field.time() == "09:30"
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == pair


def test_e1_sequence_four_subpage_daily_then_back_and_cancel(qtbot):
    """E1 sequence 4: tick, open the sub-page, tick «هر روز», «بازگشت» (which
    discards it), «لغو», then Add - both boxes unticked again."""
    pair = {"days_before": 2, "time": "09:30"}
    calendar = _prefilled_calendar(qtbot, lambda: pair)
    jdate = jdatetime.date.today() + jdatetime.timedelta(days=10)
    calendar._show_event_input_widget(jdate)
    editor = calendar.event_input_widget
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    QTest.mouseClick(editor.lead_picker._chips[1], Qt.MouseButton.LeftButton)
    QTest.mouseClick(editor.daily_checkbox, Qt.MouseButton.LeftButton)
    assert editor.daily_checkbox.isChecked()
    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)  # «بازگشت»
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert not editor.daily_checkbox.isChecked()
    assert editor.reminder() == pair
    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)  # «لغو»
    assert not calendar.event_input_widget.isVisible()
    calendar._show_event_input_widget(jdate)
    editor = calendar.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()
    assert editor.lead_picker.value() == 2
    assert editor.time_field.time() == "09:30"
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == pair


def test_the_add_flow_anchors_the_hint_to_the_clicked_day(qtbot):
    """The picker is hidden in the calendar, so the hint measures the day the
    editor was opened for."""
    calendar = _prefilled_calendar(qtbot, lambda: {"days_before": 0, "time": "00:00"})
    calendar._show_event_input_widget(jdatetime.date.today() + jdatetime.timedelta(days=10))
    editor = calendar.event_input_widget
    qtbot.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    hint = editor.reminder_hint_label
    assert not hint.isHidden()
    # The clock joins «ساعت» with a no-break space: a wrapped hint never
    # strands the time on its own line.
    assert "ساعت\u00a0۰۰:۰۰" in hint.text()


def test_an_edit_prefills_the_events_own_reminder(qtbot):
    """An edit shows what the event carries - a provider answer must not
    surprise one onto an event that never had a reminder. The event sits on
    a live day: a past one-time is gated off by design (the editor's own
    tests pin that)."""
    calendar = _prefilled_calendar(qtbot, lambda: {"days_before": 7, "time": "06:00"})
    jdate = jdatetime.date.today() + jdatetime.timedelta(days=10)
    key = f"{jdate.year:04d}-{jdate.month:02d}-{jdate.day:02d}"
    entry = {"text": "Doctor", "recurrence": "none", "remove_after_finish": False,
             REMINDER_FIELD: {"days_before": 2, "time": "10:15"}}
    calendar.user_events = {key: entry}
    calendar._show_event_input_for_specific(jdate, key, entry)
    assert calendar.event_input_widget.reminder() == {"days_before": 2, "time": "10:15"}


def test_an_edit_of_a_reminderless_event_stays_unchecked(qtbot):
    calendar = _prefilled_calendar(qtbot, lambda: {"days_before": 7, "time": "06:00"})
    jdate = jdatetime.date(1404, 5, 10)
    entry = {"text": "Doctor", "recurrence": "none", "remove_after_finish": False}
    calendar.user_events = {"1404-05-10": entry}
    calendar._show_event_input_for_specific(jdate, "1404-05-10", entry)
    assert calendar.event_input_widget.reminder() is None


def test_a_confirmed_merge_carries_the_edited_reminder(calendar):
    jdate = _two_events_on_one_date(calendar)
    keyed, _ = _capture_updates(calendar)
    calendar._show_event_input_for_specific(jdate, "1404-05-10",
                                            calendar.user_events["1404-05-10"])
    reminder = {"days_before": 1, "time": "09:00"}
    calendar._handle_event_saved("Doctor", "monthly", False, reminder)
    calendar._merge_overlay.confirm_button.click()
    assert keyed == [("1404-05-10", jdate, "Doctor", "monthly", False,
                      "0000-00-10", reminder)]


def test_remove_event_requires_confirmation(calendar):
    """A context-menu click must never delete silently: the overlay comes up and
    only answering «حذف» removes anything."""
    received = []
    calendar.event_removed.connect(lambda j: received.append(j))
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    assert received == []
    assert calendar._remove_overlay.isVisible()
    assert calendar.overlay_blocker.isVisible()
    assert calendar._pending_remove == jdatetime.date(1404, 5, 10)
    calendar._remove_overlay.cancel_button.click()
    assert received == []


def test_confirmed_remove_emits_event_removed(calendar):
    received = []
    calendar.event_removed.connect(lambda j: received.append(j))
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    calendar._remove_overlay.confirm_button.click()
    assert received == [jdatetime.date(1404, 5, 10)]


def test_delete_confirmation_is_an_in_calendar_overlay(calendar):
    """The question is part of the popup: dimmed grid behind it, no separate
    window, and nothing to drag away."""
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    overlay = calendar._remove_overlay
    assert overlay.parent() is calendar
    assert not overlay.isWindow()
    assert overlay.width() <= calendar.width()   # the calendar is 305px wide
    assert overlay.title_label.text() == "حذف رویداد"
    assert overlay._danger


def test_delete_question_stays_out_of_the_preview_box(calendar):
    """The description line states what is about to happen; the box holds the
    event being acted on, so the two can never blur into one another."""
    calendar.user_events = {"1404-05-10": {"text": "یادداشت مهم", "recurrence": "none",
                                           "remove_after_finish": False}}
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    overlay = calendar._remove_overlay
    assert overlay.message_label.text() == "این رویداد حذف شود؟"
    assert overlay.detail_label.text() == "یادداشت مهم"
    assert "حذف شود" not in overlay.detail_label.text()


def test_delete_confirmation_without_event_text_shows_no_box(calendar):
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    overlay = calendar._remove_overlay
    overlay.show()
    assert overlay.message_label.text() == "این رویداد حذف شود؟"
    assert not overlay.detail_label.isVisible()


def test_delete_ask_names_the_series_a_recurring_event_covers(calendar):
    """A recurring key is one entry but many occurrences: reached from a day
    row, the card has to ask about the whole series rather than read like a
    single-event deletion."""
    calendar.user_events = {"0000-00-10": {"text": "اجاره", "recurrence": "monthly",
                                           "remove_after_finish": False}}
    calendar._remove_event_by_key("0000-00-10")
    overlay = calendar._remove_overlay
    assert "ماهانه" in overlay.message_label.text()
    assert "تمام تکرارهای آن حذف خواهند شد" in overlay.message_label.text()
    assert overlay.detail_label.text() == "اجاره"


def test_delete_ask_covers_every_event_a_date_level_delete_removes(calendar):
    """The card previews one event, the answer removes the day's whole key set
    (``remove_for_date``), so the question counts them and names the kinds
    instead of asking about the event it happens to show."""
    calendar.user_events = {
        "1404-05-10": {"text": "امروز", "recurrence": "none", "remove_after_finish": False},
        "0000-00-10": {"text": "اجاره", "recurrence": "monthly", "remove_after_finish": False},
        "0000-05-10": {"text": "سالگرد", "recurrence": "yearly", "remove_after_finish": False},
    }
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    message = calendar._remove_overlay.message_label.text()
    assert "۳ رویداد" in message
    for label in ("بدون تکرار", "ماهانه", "سالانه"):
        assert label in message


def test_answering_the_delete_confirmation_tears_it_down(calendar):
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    calendar._remove_overlay.confirm_button.click()
    assert not calendar._remove_overlay.isVisible()
    assert calendar._active_overlay is None
    assert calendar._pending_remove is None
    assert not calendar.overlay_blocker.isVisible()


def test_delete_confirmation_emits_only_once_per_confirmation(calendar):
    """The pending date is cleared before the emit, so a second answer - or a
    re-entrant one - cannot delete twice."""
    received = []
    calendar.event_removed.connect(lambda j: received.append(j))
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    overlay = calendar._remove_overlay
    overlay.confirm_button.click()
    overlay.confirm_button.click()
    assert received == [jdatetime.date(1404, 5, 10)]


def test_delete_ask_is_repeated_when_the_event_changed_under_it(calendar):
    """The card names one event and the removal covers per-date entries, and the
    ask waits while the rest of the app keeps writing. Deleting on the snapshot
    would destroy content the user never saw, so the answer is revalidated and
    the question put again from the live store."""
    calendar.user_events = {"1404-05-10": {"text": "یادداشت مهم", "recurrence": "none",
                                           "remove_after_finish": False}}
    received = []
    calendar.event_removed.connect(lambda j: received.append(j))
    calendar._remove_event(jdatetime.date(1404, 5, 10))

    # The entry was re-worded while the card was up.
    calendar.user_events["1404-05-10"]["text"] = "چیزی دیگر"
    calendar._remove_overlay.confirm_button.click()

    assert received == []                                   # nothing deleted yet
    assert calendar._active_overlay is calendar._remove_overlay
    assert calendar._remove_overlay.detail_label.text() == "چیزی دیگر"
    calendar._remove_overlay.confirm_button.click()          # the fresh question
    assert received == [jdatetime.date(1404, 5, 10)]


def test_delete_ask_is_repeated_when_an_event_joins_the_same_date(calendar):
    """A date-level delete removes every entry sharing the visible date, so an
    event added beside the one the card named belongs to the subject it asked
    about - the question goes up again instead of deleting a set nobody saw."""
    calendar.user_events = {"1404-05-10": {"text": "یادداشت", "recurrence": "none",
                                           "remove_after_finish": False}}
    received = []
    calendar.event_removed.connect(lambda j: received.append(j))
    calendar._remove_event(jdatetime.date(1404, 5, 10))

    calendar.user_events["0000-05-10"] = {"text": "سالانه", "recurrence": "yearly",
                                          "remove_after_finish": False}
    calendar._remove_overlay.confirm_button.click()

    assert received == []
    assert calendar._active_overlay is calendar._remove_overlay


def test_delete_ask_for_a_vanished_entry_is_dropped(calendar):
    """The per-event row is validated too: by the time the answer arrives there
    is nothing left to delete, so the request is dropped rather than put again
    with an empty box."""
    calendar.user_events = {"1404-05-10": {"text": "یادداشت", "recurrence": "none",
                                           "remove_after_finish": False}}
    removed = []
    calendar.event_removed_by_key.connect(lambda k: removed.append(k))
    calendar._remove_event_by_key("1404-05-10")

    del calendar.user_events["1404-05-10"]
    calendar._remove_overlay.confirm_button.click()

    assert removed == []
    assert calendar._active_overlay is None
    assert not calendar._remove_overlay.isVisible()


def test_a_second_delete_request_cannot_replace_the_pending_one(calendar):
    """Two context-menu clicks in a row: the first confirmation owns the answer,
    so the second date can never be the one deleted."""
    received = []
    calendar.event_removed.connect(lambda j: received.append(j))
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    calendar._remove_event(jdatetime.date(1404, 5, 20))
    assert calendar._pending_remove == jdatetime.date(1404, 5, 10)
    calendar._remove_overlay.confirm_button.click()
    assert received == [jdatetime.date(1404, 5, 10)]


def test_hiding_the_calendar_drops_a_pending_deletion(calendar):
    """The popup closing mid-question must not leave a date waiting to be
    deleted: reopening and answering later would remove an event the user was no
    longer looking at."""
    received = []
    calendar.event_removed.connect(lambda j: received.append(j))
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    calendar.hide()
    assert calendar._pending_remove is None
    assert calendar._active_overlay is None
    assert not calendar._remove_overlay.isVisible()
    assert not calendar.overlay_blocker.isVisible()
    # And a late answer to the dismissed card does nothing.
    calendar._on_remove_choice(calendar._remove_overlay.confirm_button.text())
    assert received == []


def test_reopening_the_calendar_leaves_no_stale_overlay(calendar):
    calendar._show_date_distance(jdatetime.date(1404, 8, 20))
    calendar.hide()
    calendar.show()
    assert not calendar.overlay_blocker.isVisible()
    assert not calendar._notice_overlay.isVisible()
    assert not calendar._remove_overlay.isVisible()
    assert calendar._active_overlay is None


def test_remove_event_ignores_none(calendar):
    calendar._remove_event(None)  # must not raise


def test_editor_open_cancels_day_tooltips(calendar, monkeypatch):
    killed = []

    class SpyCell(ClickableLabel):
        def cancel_pending_tooltip(self):
            killed.append(1)

    # Swap the grid cells for spies.
    for row in range(calendar.ROWS):
        for col in range(calendar.COLS):
            spy = SpyCell()
            spy.jalali_date = calendar.day_labels[row][col].jalali_date
            calendar.day_labels[row][col] = spy
    calendar._show_event_input_widget(jdatetime.date(1404, 5, 10))
    assert len(killed) == 42


# --- go-to-date popup ---------------------------------------------------------------


def test_deferred_go_to_creator_is_a_no_op_over_a_hidden_calendar(calendar):
    """The menu arms a 50 ms singleShot for this creator; losing activation can
    dismiss the calendar in that window, and the callback used to build and show
    the go-to window (and its overlay blocker) over a hidden calendar."""
    calendar.hide()
    try:
        calendar._open_go_to_date_window()
        assert calendar.go_to_window is None
        assert not calendar.overlay_blocker.isVisible()
    finally:
        calendar.show()


def test_open_go_to_date_window_shows_overlay(calendar, qtbot):
    calendar._open_go_to_date_window()
    qtbot.addWidget(calendar.go_to_window)
    assert isinstance(calendar.go_to_window, GoToDateWindow)
    assert calendar.overlay_blocker.isVisible()
    calendar.go_to_window.close()


def test_go_to_date_selection_moves_calendar(calendar, qtbot):
    calendar._open_go_to_date_window()
    window = calendar.go_to_window
    qtbot.addWidget(window)
    window.date_selected.emit(1402, 3)
    assert (calendar.display_date.year, calendar.display_date.month) == (1402, 3)
    assert not calendar.overlay_blocker.isVisible()
    window.close()


def test_go_to_window_destroyed_clears_overlay(calendar, qtbot):
    calendar._open_go_to_date_window()
    window = calendar.go_to_window
    window.close()
    qtbot.waitUntil(lambda: calendar.go_to_window is None, timeout=3000)
    assert calendar.overlay_blocker.isHidden()


def test_calendar_teardown_with_popup_open_is_safe(qtbot):
    # The popup is a child window, so Qt deletes it from the calendar's own
    # destructor, after the siblings it would touch. Raising out of that slot
    # aborts the process instead of failing the test, so this one guards the
    # handler's shutdown path. The widget is not registered with qtbot: it is
    # deleted here, and qtbot would re-close it at teardown.
    calendar = PersianCalendarWidget({}, {})
    calendar.show()
    calendar._open_go_to_date_window()
    gone = []
    calendar.destroyed.connect(lambda: gone.append(True))
    calendar.deleteLater()
    qtbot.waitUntil(lambda: bool(gone), timeout=3000)


def test_stale_go_to_window_is_replaced(calendar, qtbot):
    stale = GoToDateWindow(calendar)  # hidden, parented: "stale" instance
    calendar.go_to_window = stale
    calendar._open_go_to_date_window()
    qtbot.addWidget(calendar.go_to_window)
    assert calendar.go_to_window is not stale
    assert calendar.go_to_window.isVisible()
    calendar.go_to_window.close()
    stale.deleteLater()  # the stale one was already deleteLater'd by the app


def test_stale_go_to_window_destruction_keeps_current(calendar, qtbot):
    # A window opened by the app is wired to the destroyed handler; replacing
    # a hidden instance must not let its deferred destruction clear the new one.
    calendar._open_go_to_date_window()
    first = calendar.go_to_window
    first.hide()  # hidden, not yet destroyed: like a close pending deleteLater
    stale_destroyed = []
    first.destroyed.connect(lambda *_: stale_destroyed.append(True))
    calendar._open_go_to_date_window()
    current = calendar.go_to_window
    qtbot.addWidget(current)
    assert current is not first
    assert calendar.overlay_blocker.isVisible()
    qtbot.waitUntil(lambda: bool(stale_destroyed), timeout=3000)
    assert calendar.go_to_window is current
    assert calendar.overlay_blocker.isVisible()


def test_hide_event_tears_down_overlay_and_go_to(calendar):
    calendar._open_go_to_date_window()
    calendar._show_event_input_widget(jdatetime.date(1404, 5, 10))
    calendar.hide()
    assert not calendar.event_input_widget.isVisible()
    assert calendar.overlay_blocker.isHidden()
    assert calendar.editing_date is None
    # Closing the calendar also closed the go-to-date child.
    assert calendar.go_to_window is None or not calendar.go_to_window.isVisible()


# --- hover normalization -------------------------------------------------------------


def test_normalize_day_hover_clears_stale_flag(calendar):
    calendar.show()
    cell = calendar.day_labels[0][0]
    cell.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
    # The offscreen cursor cannot be inside a cell far from (0,0).
    cell.move(1000, 1000)
    calendar.normalize_day_hover()
    assert not cell.underMouse()
    cell.move(0, 0)
    calendar.hide()


# --- popup semantics -----------------------------------------------------------------


def test_calendar_opts_into_popup_dismissal():
    """Tray-triggered flyout, not a form: unpinned, an outside click closes it."""
    assert PersianCalendarWidget.CLOSE_ON_OUTSIDE_CLICK_WHEN_UNPINNED is True


# --- a sub-window outlives an outside click (P8) ---------------------------------------


def _outside_click(calendar, monkeypatch, active=None):
    """Deliver the activation change a click into another application sends."""
    class _App:
        @staticmethod
        def activeWindow():
            return active

    monkeypatch.setattr(base_window_module, "QApplication", _App)
    monkeypatch.setattr(calendar, "isActiveWindow", lambda: False)
    calendar.changeEvent(QEvent(QEvent.Type.ActivationChange))


def _unpinned(calendar):
    """The calendar as an unpinned flyout, shown after the unpin."""
    calendar.set_always_on_top(False)
    calendar.show()
    return calendar


def test_the_popup_reports_its_open_sub_windows(calendar):
    """The editor, the go-to-date window and the confirm cards are the popup's
    unfinished work - the only sub-windows that hold it open."""
    assert calendar.has_open_sub_window() is False
    calendar._show_event_input_widget(calendar.current_date)
    assert calendar.has_open_sub_window() is True
    calendar._handle_event_canceled()
    assert calendar.has_open_sub_window() is False
    calendar._open_go_to_date_window()
    assert calendar.has_open_sub_window() is True
    calendar.go_to_window.close()
    QTest.qWait(20)
    assert calendar.has_open_sub_window() is False
    calendar._ask_to_remove(jdate=calendar.current_date)
    assert calendar.has_open_sub_window() is True
    calendar._remove_overlay.cancel_button.click()
    assert calendar.has_open_sub_window() is False


def test_an_open_editor_survives_an_outside_click(calendar, monkeypatch):
    """P8: with always-on-top off, a click elsewhere used to close the calendar
    and take the half-written event with it."""
    _unpinned(calendar)
    calendar._show_event_input_widget(calendar.current_date)
    calendar.event_input_widget.text_edit.setPlainText("نوشته نشده")

    _outside_click(calendar, monkeypatch)

    assert calendar.isVisible()
    assert calendar.event_input_widget.isVisible()
    assert calendar.event_input_widget.text_edit.toPlainText() == "نوشته نشده"


def test_the_next_outside_click_closes_it_once_the_editor_is_cancelled(
        calendar, monkeypatch):
    """The protection ends with the sub-window: cancelling the editor hands the
    popup back to normal click-away behavior."""
    _unpinned(calendar)
    calendar._show_event_input_widget(calendar.current_date)
    _outside_click(calendar, monkeypatch)
    assert calendar.isVisible()

    calendar._handle_event_canceled()
    assert not calendar.event_input_widget.isVisible()

    _outside_click(calendar, monkeypatch)
    assert not calendar.isVisible()


def test_the_next_outside_click_closes_it_once_the_event_is_saved(
        calendar, monkeypatch):
    """A save tears the editor down the same way a cancel does."""
    saved = []
    calendar.event_added.connect(lambda *args: saved.append(args))
    _unpinned(calendar)
    calendar._show_event_input_widget(calendar.current_date)
    calendar.event_input_widget.text_edit.setPlainText("رویداد تازه")
    _outside_click(calendar, monkeypatch)
    assert calendar.isVisible()

    calendar.event_input_widget.save_button.click()
    assert saved and not calendar.event_input_widget.isVisible()

    _outside_click(calendar, monkeypatch)
    assert not calendar.isVisible()


def test_the_go_to_date_window_survives_an_outside_click(calendar, monkeypatch):
    """P8's second surface: the go-to-date window is the popup's own dialog, so
    a click elsewhere must not close it (or the calendar under it)."""
    _unpinned(calendar)
    calendar._open_go_to_date_window()
    assert calendar.go_to_window is not None
    year_field = calendar.go_to_window.year_input
    year_field.setText("1403")

    _outside_click(calendar, monkeypatch)

    assert calendar.isVisible()
    assert calendar.go_to_window.isVisible()
    assert year_field.text() == "1403"

    calendar.go_to_window.close()
    QTest.qWait(20)
    _outside_click(calendar, monkeypatch)
    assert not calendar.isVisible()


def test_a_confirm_card_survives_an_outside_click(calendar, monkeypatch):
    """P8's third surface: a delete confirmation waiting for an answer is not
    an idle flyout - losing focus must not throw the question away."""
    _unpinned(calendar)
    calendar._ask_to_remove(jdate=calendar.current_date)
    assert calendar._active_overlay is calendar._remove_overlay

    _outside_click(calendar, monkeypatch)

    assert calendar.isVisible()
    assert calendar._active_overlay is calendar._remove_overlay
    assert calendar._remove_overlay.isVisible()

    calendar._remove_overlay.cancel_button.click()
    _outside_click(calendar, monkeypatch)
    assert not calendar.isVisible()


def test_the_pinned_calendar_never_dismisses_on_focus_loss(calendar, monkeypatch):
    """Pinned, the popup ignores an outside click with a sub-window or without
    one - the fix must not change that."""
    calendar.show()
    assert calendar._always_on_top is True
    calendar._show_event_input_widget(calendar.current_date)
    _outside_click(calendar, monkeypatch)
    assert calendar.isVisible()
    calendar._handle_event_canceled()
    _outside_click(calendar, monkeypatch)
    assert calendar.isVisible()


# --- the popup keeps its band while a sub-window is open (F1a) -------------------------


def _band_seam(monkeypatch):
    """Record the band moves the popup asks Win32 for."""
    calls = []

    def _move(hwnd, enabled):
        calls.append((hwnd, enabled))
        return True

    monkeypatch.setattr(calendar_window_module, "win32_set_topmost", _move)
    return calls


def _live_band(window) -> bool:
    """The band the live native window is in (the widget's flag record goes
    stale after a live move - the window is never re-created)."""
    handle = window.windowHandle()
    assert handle is not None, "the window must be up to ask about its band"
    return bool(handle.flags() & Qt.WindowType.WindowStaysOnTopHint)


def test_an_unpinned_popup_holds_the_band_while_its_editor_is_open(
        calendar, monkeypatch):
    """F1a: with always-on-top off the popup is a flyout, so another window
    covered it and the user - thinking it had closed - clicked the tray and lost
    the half-written event. An open sub-window keeps the popup in the band."""
    calls = _band_seam(monkeypatch)
    _unpinned(calendar)
    calls.clear()

    calendar._show_event_input_widget(calendar.current_date)
    assert calendar.sub_window_topmost is True
    assert calls == [(int(calendar.winId()), True)]

    calendar._handle_event_canceled()
    assert calendar.sub_window_topmost is False
    assert calls[-1] == (int(calendar.winId()), False)
    # The band is the popup's, never the user's setting.
    assert calendar._always_on_top is False
    assert _live_band(calendar) is False


def test_the_band_is_released_only_with_the_last_sub_window(calendar, monkeypatch):
    """A second surface opening over the first must not re-ask, and closing it
    must not hand the band away while the editor still needs it."""
    calls = _band_seam(monkeypatch)
    _unpinned(calendar)
    calls.clear()

    calendar._show_event_input_widget(calendar.current_date)
    calendar._present_notice("فاصله تا امروز")
    assert [enabled for _, enabled in calls] == [True]

    calendar._dismiss_active_overlay()
    assert calendar.sub_window_topmost is True
    assert [enabled for _, enabled in calls] == [True]

    calendar._handle_event_canceled()
    assert [enabled for _, enabled in calls] == [True, False]


def test_dismissing_the_last_overlay_releases_the_band(calendar, monkeypatch):
    """The teardown re-derives the band after clearing the active overlay, so
    an already-hidden overlay that fires no Hide event cannot leave the band
    applied."""
    calls = _band_seam(monkeypatch)
    _unpinned(calendar)
    calls.clear()
    calendar._present_notice("فاصله تا امروز")
    assert calendar.sub_window_topmost is True
    calendar._dismiss_active_overlay()
    assert calendar.sub_window_topmost is False
    assert [enabled for _, enabled in calls] == [True, False]


def test_the_go_to_date_window_claims_and_releases_the_band(calendar, monkeypatch):
    calls = _band_seam(monkeypatch)
    _unpinned(calendar)
    calls.clear()

    calendar._open_go_to_date_window()
    assert calendar.go_to_window is not None
    assert calendar.sub_window_topmost is True

    calendar.go_to_window.close()
    QTest.qWait(20)
    assert calendar.sub_window_topmost is False
    assert [enabled for _, enabled in calls] == [True, False]


def test_a_pinned_popup_never_asks_for_its_own_band(calendar, monkeypatch):
    """Pinned, Qt's own flag is the band; the temporary claim must not fight it."""
    calls = _band_seam(monkeypatch)
    calendar.set_always_on_top(True)
    calendar.show()
    calls.clear()

    calendar._show_event_input_widget(calendar.current_date)
    calendar._present_notice("فاصله تا امروز")
    assert calendar.sub_window_topmost is False
    assert calls == []


def test_pinning_drops_the_temporary_claim_without_taking_the_band_away(
        calendar, monkeypatch):
    """Turning the setting on while a sub-window is open leaves the band to
    Qt's flag: no second move, and the claim is forgotten."""
    calls = _band_seam(monkeypatch)
    _unpinned(calendar)
    calendar._show_event_input_widget(calendar.current_date)
    calls.clear()

    calendar.set_always_on_top(True)

    assert calls == []
    assert calendar.sub_window_topmost is False
    # The band is read off the live window, not the widget's flag record: the
    # window was never re-created, so its record is the stale one (R13-05).
    assert _live_band(calendar) is True
    assert calendar.isVisible()


def test_hiding_the_popup_takes_the_temporary_band_back(calendar, monkeypatch):
    """A hidden popup must not keep the band: the next open would be topmost
    even though the user's setting says otherwise."""
    calls = _band_seam(monkeypatch)
    _unpinned(calendar)
    calendar._show_event_input_widget(calendar.current_date)
    calls.clear()

    calendar.hide()

    assert calendar.sub_window_topmost is False
    assert [enabled for _, enabled in calls] == [False]


# --- the editor's unsaved input outlives the popup (F1b) -------------------------------


def _typed_editor(calendar, jdate, text="Buy bread"):
    """Open the add editor on ``jdate`` and type into the real text box."""
    calendar._show_event_input_widget(jdate)
    editor = calendar.event_input_widget
    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor.text_edit, text)
    QApplication.processEvents()
    return editor


def _pick_reminder(editor, lead=1, preset=0):
    """Tick the reminder and pick through the compact sub-page's own chips."""
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    editor._open_reminder_page()
    QApplication.processEvents()
    QTest.mouseClick(editor.lead_picker._chips[lead], Qt.MouseButton.LeftButton)
    QTest.mouseClick(editor.time_presets._chips[preset], Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def test_a_closed_popup_hands_the_typed_event_back_on_the_next_open(calendar):
    """F1b: a tray click closes the popup and used to take the editor's input
    with it. The session keeps the draft and reopens the editor on the next
    open, card focused with the text back (N1's entry rule)."""
    today = jdatetime.date.today()
    editor = _typed_editor(calendar, today, "Buy bread")
    _pick_reminder(editor, lead=1, preset=0)
    QTest.mouseClick(editor.remove_after_finish_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == {"days_before": 1, "time": "08:00"}
    assert editor.remove_after_finish_checkbox.isChecked()

    calendar.hide()
    calendar.show()

    assert editor.isVisible()
    assert editor.text_edit.toPlainText() == "Buy bread"
    assert editor.reminder() == {"days_before": 1, "time": "08:00"}
    assert editor.reminder_checkbox.isChecked()
    assert editor.remove_after_finish_checkbox.isChecked()
    assert editor.focusWidget() is editor.entry_focus
    assert not editor.text_edit.hasFocus()
    assert calendar.editing_date == today
    assert calendar._editing_event_key is None


def test_the_draft_carries_the_recurrence_and_the_daily_flag(calendar):
    """The draft is the editor's whole visible state, not only its text: the
    picked recurrence and the chain flag come back with it."""
    jdate = jdatetime.date.today() + jdatetime.timedelta(days=10)
    editor = _typed_editor(calendar, jdate, "Water the plants")
    editor.recurrence_combo.setCurrentIndex(2)  # yearly, through the same signal a key flip rides
    _pick_reminder(editor, lead=7, preset=0)
    QTest.mouseClick(editor.daily_checkbox, Qt.MouseButton.LeftButton)
    assert editor.recurrence() == "yearly"
    assert editor.reminder() == {"days_before": 7, "time": "08:00", REMINDER_DAILY_FIELD: True}

    calendar.hide()
    calendar.show()

    assert editor.isVisible()
    assert editor.recurrence() == "yearly"
    assert editor.reminder() == {"days_before": 7, "time": "08:00", REMINDER_DAILY_FIELD: True}
    assert editor.daily_checkbox.isChecked()


def test_saving_the_restored_draft_clears_it(calendar):
    editor = _typed_editor(calendar, jdatetime.date.today(), "Buy bread")
    calendar.hide()
    calendar.show()
    assert editor.isVisible()
    saved = []
    calendar.event_added.connect(lambda *args: saved.append(args))

    QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)

    assert saved and saved[0][1] == "Buy bread"
    assert calendar._editor_draft is None
    calendar.hide()
    calendar.show()
    assert not calendar.event_input_widget.isVisible()


def test_cancelling_the_restored_draft_clears_it(calendar):
    editor = _typed_editor(calendar, jdatetime.date.today(), "Buy bread")
    calendar.hide()
    calendar.show()
    assert editor.isVisible()

    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)

    assert calendar._editor_draft is None
    calendar.hide()
    calendar.show()
    assert not calendar.event_input_widget.isVisible()


def test_an_empty_editor_leaves_no_draft(calendar):
    """Nothing typed is nothing to lose: the next open must not greet the user
    with a blank card they did not ask for."""
    calendar._show_event_input_widget(jdatetime.date.today())

    calendar.hide()
    calendar.show()

    assert calendar._editor_draft is None
    assert not calendar.event_input_widget.isVisible()


def test_the_draft_expires_after_the_session_ttl(calendar):
    """Half an hour is one named constant, and the verdict reads the calendar's
    injectable clock, so the expiry is testable without waiting for it."""
    clock = [1000.0]
    calendar._draft_clock = lambda: clock[0]
    _typed_editor(calendar, jdatetime.date.today(), "Stale")

    calendar.hide()

    assert calendar._editor_draft is not None
    assert calendar._draft_timer.interval() == EVENT_EDITOR_DRAFT_TTL_MS
    assert calendar._draft_timer.isActive()

    clock[0] += EVENT_EDITOR_DRAFT_TTL_MS / 1000.0
    calendar.show()

    assert calendar._editor_draft is None
    assert not calendar._draft_timer.isActive()
    assert not calendar.event_input_widget.isVisible()


def test_the_draft_timer_drops_the_slot(calendar):
    """The same constant arms a child timer, so a draft nobody comes back for
    cannot outlive its half hour in memory either."""
    _typed_editor(calendar, jdatetime.date.today(), "Stale")
    calendar.hide()
    assert calendar._editor_draft is not None

    calendar._draft_timer.timeout.emit()

    assert calendar._editor_draft is None


def test_the_newest_unsaved_editor_wins_the_slot(calendar):
    """One slot, and the newest unsaved work is what the next open must show:
    work typed after a restore replaces the draft it came from."""
    editor = _typed_editor(calendar, jdatetime.date.today(), "first")
    calendar.hide()
    calendar.show()
    assert editor.text_edit.toPlainText() == "first"

    editor.text_edit.clear()
    QTest.keyClicks(editor.text_edit, "second")
    calendar.hide()
    calendar.show()

    assert editor.text_edit.toPlainText() == "second"


def test_a_restored_edit_saves_back_to_the_same_event(calendar):
    """The draft remembers WHICH event it was editing, so the restored save
    updates that entry instead of adding a second one."""
    jdate = jdatetime.date.today() + jdatetime.timedelta(days=10)
    key = f"{jdate.year:04d}-{jdate.month:02d}-{jdate.day:02d}"
    entry = {"text": "Original", "recurrence": "none", "remove_after_finish": False}
    calendar.user_events = {key: entry}
    calendar._show_event_input_for_specific(jdate, key, entry)
    editor = calendar.event_input_widget
    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    QTest.keyClick(editor.text_edit, Qt.Key.Key_End)
    QTest.keyClicks(editor.text_edit, " edited")
    assert editor.text_edit.toPlainText() == "Original edited"

    calendar.hide()
    calendar.show()

    assert editor.isVisible()
    assert calendar._editing_event_key == key
    assert calendar.editing_date == jdate
    assert editor.text_edit.toPlainText() == "Original edited"
    updated = []
    calendar.event_updated_by_key.connect(lambda *args: updated.append(args))
    QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    assert updated and updated[0][0] == key
    assert updated[0][2] == "Original edited"


def test_a_draft_whose_event_vanished_leaves_no_editor(calendar):
    """An edit with no event left has no subject: restoring it would save onto
    a key nobody owns, so the draft is dropped instead."""
    jdate = jdatetime.date.today() + jdatetime.timedelta(days=10)
    key = f"{jdate.year:04d}-{jdate.month:02d}-{jdate.day:02d}"
    entry = {"text": "Original", "recurrence": "none", "remove_after_finish": False}
    calendar.user_events = {key: entry}
    calendar._show_event_input_for_specific(jdate, key, entry)
    editor = calendar.event_input_widget
    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor.text_edit, " edited")

    calendar.hide()
    calendar.user_events = {}
    calendar.show()

    assert not editor.isVisible()
    assert calendar._editor_draft is None


def test_a_draft_whose_date_became_past_restores_with_the_gates_applied(calendar):
    """Midnight can land between the popup closing and the next open: the draft
    returns through the editor's own past-date gate - the reminder off and
    disabled, its pair kept for the way back - never as a live tick."""
    today = jdatetime.date.today()
    editor = calendar.event_input_widget
    editor._now = lambda: datetime.datetime.combine(
        today.togregorian(), datetime.time(23, 50))
    _typed_editor(calendar, today, "Late night")
    _pick_reminder(editor, lead=1, preset=0)
    assert editor.reminder_checkbox.isChecked()

    calendar.hide()
    editor._now = lambda: datetime.datetime.combine(
        today.togregorian() + datetime.timedelta(days=1), datetime.time(0, 10))
    calendar.show()

    assert editor.text_edit.toPlainText() == "Late night"
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.reminder_checkbox.isEnabled()
    assert editor.reminder() is None
    # The pair stays on the pickers for the way back to a live date.
    assert editor.lead_picker.value() == 1
    assert editor.time_field.time() == "08:00"


def test_a_restored_draft_keeps_the_late_reminder_block(calendar):
    """A draft restores through the late-reminder gate too: a reminder that was
    already spent when the user picked it keeps «ذخیره» greyed."""
    today = jdatetime.date.today()
    editor = calendar.event_input_widget
    editor._now = lambda: datetime.datetime.combine(
        today.togregorian(), datetime.time(12, 0))
    _typed_editor(calendar, today, "Late pick")
    _pick_reminder(editor, lead=0, preset=0)  # today at 08:00, behind the noon clock
    assert editor.reminder() == {"days_before": 0, "time": "08:00"}
    assert not editor.save_button.isEnabled()

    calendar.hide()
    calendar.show()

    assert editor.reminder() == {"days_before": 0, "time": "08:00"}
    assert not editor.save_button.isEnabled()


def test_a_setting_flip_keeps_the_typed_event(calendar):
    """Flipping always-on-top keeps the popup and an open editor intact, so
    the half-written event survives the setting change."""
    _unpinned(calendar)
    editor = _typed_editor(calendar, jdatetime.date.today(), "Half written")

    calendar.set_always_on_top(True)
    QApplication.processEvents()

    assert calendar._always_on_top is True
    assert calendar.isVisible()
    assert editor.isVisible()
    assert editor.text_edit.toPlainText() == "Half written"


# --- dataclass -----------------------------------------------------------------------


def test_day_style_defaults():
    style = DayStyle(text_color="#ffffff")
    assert style.background_color == "transparent"
    assert style.border_style == "none"
    assert style.font_size == APP_CONFIG.FONT_SIZE_LABEL
    assert style.tooltip == ""


# --- فاصله تا امروز notice ------------------------------------------------------------


def notice_lines(calendar):
    """The notice is an in-calendar overlay now, so read the live card's own text
    instead of intercepting a static call: what the user sees is the widget."""
    return calendar._notice_overlay.detail_label.text().splitlines()


def test_distance_notice_leads_with_the_day_total_and_direction(calendar):
    calendar.current_date = jdatetime.date(1404, 5, 10)
    calendar._show_date_distance(jdatetime.date(1404, 8, 20))
    lines = notice_lines(calendar)
    assert lines[0].endswith("مانده")   # a future day
    assert "روز" in lines[0]


def test_distance_notice_names_a_past_day_as_گذشته(calendar):
    calendar.current_date = jdatetime.date(1404, 5, 10)
    calendar._show_date_distance(jdatetime.date(1403, 2, 1))
    assert notice_lines(calendar)[0].endswith("گذشته")


def test_distance_notice_box_carries_total_breakdown_and_date(calendar):
    calendar.current_date = jdatetime.date(1404, 5, 10)
    calendar._show_date_distance(jdatetime.date(1404, 8, 20))
    lines = notice_lines(calendar)
    assert len(lines) == 3
    assert lines[0].endswith("مانده") and "سال" not in lines[0]   # day total
    assert lines[1].endswith("مانده") and "ماه" in lines[1]      # breakdown
    assert "آبان" in lines[2] and "۱۴۰۴" in lines[2]              # the day's date


def test_distance_notice_omits_the_breakdown_under_one_month(calendar):
    """Under a month the breakdown is the total restated - same days, same
    direction word - so printing both would show one line twice."""
    calendar.current_date = jdatetime.date(1404, 5, 10)
    calendar._show_date_distance(jdatetime.date(1404, 5, 20))   # +10 days
    lines = notice_lines(calendar)
    assert len(lines) == 2
    assert lines[0] == "۱۰ روز مانده"
    assert "۱۰ روز مانده" not in lines[1]      # not repeated
    assert "مرداد" in lines[1]                # the day's own date


def test_distance_notice_for_today_has_no_breakdown(calendar):
    """There is no distance to break down, so the plain literal and the date line
    are all there is."""
    today = jdatetime.date(1404, 5, 10)
    calendar.current_date = today
    calendar._show_date_distance(today)
    lines = notice_lines(calendar)
    assert lines[0] == "تاریخ امروز است."
    assert not any("مانده" in line or "گذشته" in line for line in lines)
    assert len(lines) == 2


def test_distance_notice_is_measured_from_the_calendriers_own_today(calendar):
    """current_date is what the calendar drew today as, so the notice agrees with
    the grid even if the wall clock has moved since the popup opened."""
    calendar.current_date = jdatetime.date(1404, 5, 10)
    calendar._show_date_distance(jdatetime.date(1404, 5, 11))
    lines = notice_lines(calendar)
    assert lines[0] == "۱ روز مانده"
    assert lines.count("۱ روز مانده") == 1


def test_distance_notice_is_an_in_calendar_overlay(calendar):
    """It dims the grid and lives inside the popup - no separate window, and not
    draggable."""
    calendar.current_date = jdatetime.date(1404, 5, 10)
    calendar._show_date_distance(jdatetime.date(1404, 8, 20))
    overlay = calendar._notice_overlay
    assert overlay.parent() is calendar
    assert not overlay.isWindow()
    assert overlay.isVisible()
    assert calendar.overlay_blocker.isVisible()
    assert calendar._active_overlay is overlay
    assert overlay.width() <= calendar.width()   # the calendar is only 305px wide
    assert overlay.icon_badge.text() == APP_CONFIG.FAS.FA_CLOCK
    assert not overlay._danger


def test_distance_notice_dismissal_frees_the_grid(calendar):
    """Answering the notice must lower the dimmer, not just the card.

    The overlay only ever hides itself; the blocker is the calendar's own widget,
    so without a teardown handler the black sheet stayed over a notice that was
    already gone and swallowed every click on the grid.
    """
    calendar.current_date = jdatetime.date(1404, 5, 10)
    calendar._show_date_distance(jdatetime.date(1404, 8, 20))
    assert calendar.overlay_blocker.isVisible()
    # A point in the calendar's left margin: clear of the centred card, so the
    # widget answering there is the dimmer itself and not something inside it.
    probe = calendar.mapToGlobal(QPoint(6, calendar.rect().center().y()))
    assert QApplication.widgetAt(probe) is calendar.overlay_blocker

    calendar._notice_overlay.confirm_button.click()

    assert not calendar._notice_overlay.isVisible()
    assert not calendar.overlay_blocker.isVisible()
    assert calendar._active_overlay is None
    # The real proof the grid is live again: the same point now reaches the grid.
    assert QApplication.widgetAt(probe) is not calendar.overlay_blocker


def test_distance_notice_ignores_a_request_while_another_overlay_is_up(calendar):
    calendar._remove_event(jdatetime.date(1404, 5, 10))
    pending = calendar._pending_remove
    calendar._show_date_distance(jdatetime.date(1404, 8, 20))
    assert calendar._active_overlay is calendar._remove_overlay
    assert calendar._pending_remove == pending


def test_distance_notice_ignores_a_missing_date(calendar):
    calendar._show_date_distance(None)
    assert not calendar._notice_overlay.isVisible()
    assert calendar._active_overlay is None


def test_distance_notice_cancels_pending_day_tooltips(calendar, monkeypatch):
    """The tooltip is a separate top-level window; a re-armed tooltip timer would
    otherwise draw the holiday reason over the overlay."""
    killed = []
    monkeypatch.setattr(calendar, "_cancel_day_tooltips", lambda: killed.append(True))
    calendar.current_date = jdatetime.date(1404, 5, 10)
    calendar._show_date_distance(jdatetime.date(1404, 8, 20))
    assert killed == [True]


def test_day_cells_are_wired_to_the_distance_action(calendar):
    """Emitting from a real cell must reach the calendar, not just exist on it."""
    calendar.current_date = jdatetime.date(1404, 5, 10)
    target = calendar.day_labels[0][0]
    target.jalali_date = jdatetime.date(1404, 8, 20)
    target.distance_requested.emit(target.jalali_date)
    assert calendar._notice_overlay.isVisible()
    assert notice_lines(calendar)[0].endswith("مانده")


def test_the_keyboard_lands_on_the_popup_body_not_the_month_arrow(qtbot):
    """R12-3: the popup opened with the keyboard on the month arrow - the
    first focusable control in its chain - and closing the editor returned
    it there, so Esc left the keyboard on a button nobody had touched."""
    calendar = PersianCalendarWidget({}, {})
    qtbot.addWidget(calendar)
    calendar.show()
    QApplication.processEvents()
    assert QApplication.focusWidget() is calendar

    calendar._show_event_input_widget(jdatetime.date.today())
    QApplication.processEvents()
    assert calendar.event_input_widget.isVisible()

    QTest.keyClick(calendar.event_input_widget, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert not calendar.event_input_widget.isVisible()
    assert QApplication.focusWidget() is calendar


def test_a_press_does_not_grow_the_card_out_from_under_the_button(qtbot):
    """R12-5: typing an off-preset lead and pressing «تأیید» committed the
    lead on the press itself; the daily row appeared, the card grew and the
    button slid down out of the release, so the click was lost."""
    calendar = PersianCalendarWidget({}, {})
    qtbot.addWidget(calendar)
    calendar.show()
    QApplication.processEvents()
    # Twenty days out, a ten-day lead: the fire time is still ahead, so the
    # late-reminder gate stays open and only the card's shape can lose the click.
    future = jdatetime.date.today() + jdatetime.timedelta(days=20)
    calendar._show_event_input_widget(future)
    QApplication.processEvents()
    editor = calendar.event_input_widget

    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll

    # A whole clock makes the sub-page's «تأیید» live (a torn one greys it).
    QTest.mouseClick(editor.time_presets._chips[0], Qt.MouseButton.LeftButton)
    QApplication.processEvents()

    picker = editor.lead_picker
    QTest.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    box = picker._value_edit
    QTest.mouseClick(box, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    QTest.keyClicks(box, "10")
    QApplication.processEvents()
    assert box.text() == "۱۰"
    assert picker.value() == 0, "the typed lead is held until a commit"

    save = editor.save_button
    assert save.isEnabled()
    point = save.rect().center()
    cursor = editor.mapFromGlobal(save.mapToGlobal(point))
    assert editor.childAt(cursor) is save
    height_before = editor.height()

    QTest.mousePress(save, Qt.MouseButton.LeftButton, pos=point)
    QApplication.processEvents()
    assert editor.height() == height_before, "the card grew under the held button"
    assert editor.childAt(cursor) is save, "the button slid out from under the cursor"

    QTest.mouseRelease(save, Qt.MouseButton.LeftButton, pos=point)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert editor.reminder()["days_before"] == 10
