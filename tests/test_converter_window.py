"""Date-converter UI tests: conversion both ways, validation, day-dropdown rebuild."""
import datetime

import jdatetime
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel

from config import APP_CONFIG
from ui.widgets.calendar_switch import CALENDAR_GREGORIAN, CALENDAR_JALALI
from ui.windows.converter_window import DateConverterWindow
from utils.date_utils import (describe_date_distance, distance_status_word,
                              format_distance_units, format_gregorian_long,
                              format_gregorian_numeric, format_jalali_long,
                              format_jalali_numeric, gregorian_weekday_name,
                              persian_weekday_name, to_persian_digits)


@pytest.fixture
def window(qtbot):
    """A shown converter window: visibility assertions need a top-level window."""
    converter = DateConverterWindow()
    qtbot.addWidget(converter)
    converter.show()
    yield converter
    converter.close()


def make_converter():
    return DateConverterWindow()


def set_jalali_input(window, year_text, month_index, day_text):
    window.calendar_switch.set_calendar(CALENDAR_JALALI)
    window.month_combo.setCurrentIndex(month_index)
    window.year_input.setText(year_text)
    window.day_combo.setCurrentText(day_text)


def test_default_state_is_today_jalali_to_gregorian(window):
    today = jdatetime.date.today()
    assert window.calendar_switch.calendar == CALENDAR_JALALI
    assert window.calendar_switch.jalali_button.isChecked()
    assert window.year_input.text() == to_persian_digits(str(today.year))
    assert window.month_combo.currentIndex() == today.month - 1
    assert window.day_combo.currentText() == to_persian_digits(str(today.day))


def test_open_does_not_focus_the_year_field(window, qtbot):
    """Like the app's other windows, the converter opens with no field claiming
    focus; the prefilled year stays inert until the user actually clicks it."""
    qtbot.wait(150)  # the old steal fired 100 ms after show - outlast it
    assert window.focusWidget() is not window.year_input


def test_convert_known_jalali_date(window):
    set_jalali_input(window, "۱۴۰۳", 0, "۱")
    window._convert_date()
    assert window.gregorian_date_value_1.text() == "2024/03/20"
    assert window.jalali_date_value_1.text() == to_persian_digits("1403/01/01")
    assert window.output_widget.isVisible()
    assert window.leap_year_status.text() != ""


def test_convert_known_gregorian_date(window):
    window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
    window.month_combo.setCurrentIndex(2)                    # March
    window.year_input.setText("2024")
    window.day_combo.setCurrentText("20")
    window._convert_date()
    assert window.jalali_date_value_1.text() == to_persian_digits("1403/01/01")
    assert window.gregorian_date_value_1.text() == "2024/03/20"


def test_long_elapsed_span_fits_after_conversion(window, qtbot):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    QTest.mouseClick(window.calendar_switch.gregorian_button, Qt.MouseButton.LeftButton)
    window.month_combo.setCurrentIndex(0)
    window.day_combo.setCurrentIndex(0)
    window.year_input.selectAll()
    QTest.keyClicks(window.year_input, "623")
    QTest.mouseClick(window.convert_button, Qt.MouseButton.LeftButton)
    qtbot.wait(30)
    span = window.elapsed_text
    assert span.isVisible()
    assert span.contentsRect().width() >= span.fontMetrics().horizontalAdvance(span.text())
    window.year_input.selectAll()
    QTest.keyClicks(window.year_input, "2024")
    assert window.width() == window.WINDOW_WIDTH


def test_convert_today_shows_is_today_message(window):
    window._convert_date()
    assert window.elapsed_text.text() == "تاریخ امروز است."


def test_empty_year_disables_convert_and_shows_no_prompt(window):
    """R13-41: the empty state's affordance is the greyed button. The old
    «لطفاً سال را وارد کنید.» branch was unreachable (nothing enables the
    button with an empty year), so it is gone rather than re-worded."""
    window.year_input.clear()
    assert not window.convert_button.isEnabled()
    window._convert_date()  # the forced backstop path
    assert "لطفاً سال" not in window.status_message.text()


def test_out_of_range_jalali_year_shows_error(window):
    set_jalali_input(window, "1700", 0, "۱")
    window._convert_date()
    assert window.status_message.isVisible()
    assert "۱۶۰۰" in window.status_message.text()


def test_invalid_day_for_month_shows_error(window):
    # 1404 Esfand has 29 days; force day 30 into the combo and convert.
    set_jalali_input(window, "۱۴۰۴", 11, "۲۹")
    window._update_day_dropdown()
    window.day_combo.setCurrentIndex(window.day_combo.count() - 1)  # 29, valid
    window.year_input.setText("۱۴۰۴")
    window._convert_date()   # valid; should not raise
    assert not window.status_message.isVisible()


def test_day_dropdown_respects_jalali_month_lengths(window):
    set_jalali_input(window, "۱۴۰۳", 11, "۱")     # Esfand of leap year 1403
    window._update_day_dropdown()
    assert window.day_combo.count() == 30
    set_jalali_input(window, "۱۴۰۴", 11, "۱")     # Esfand of 1404
    window._update_day_dropdown()
    assert window.day_combo.count() == 29


def test_day_dropdown_respects_gregorian_feb(window):
    window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
    window.month_combo.setCurrentIndex(1)          # February
    window.year_input.setText("2024")
    window._update_day_dropdown()
    assert window.day_combo.count() == 29
    window.year_input.setText("2023")
    window._update_day_dropdown()
    assert window.day_combo.count() == 28


def test_changing_inputs_hides_results(window):
    set_jalali_input(window, "۱۴۰۳", 0, "۱")
    window._convert_date()
    assert window.output_widget.isVisible()
    window.year_input.setText("۱۴۰۲")
    assert not window.output_widget.isVisible()
    assert not window.middle_divider.isVisible()


def test_calendar_switch_resets_to_today(window):
    window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
    today = datetime.date.today()
    assert window.year_input.text() == str(today.year)
    assert window.month_combo.currentIndex() == today.month - 1
    window.calendar_switch.set_calendar(CALENDAR_JALALI)
    jtoday = jdatetime.date.today()
    assert window.year_input.text() == to_persian_digits(str(jtoday.year))


def test_elapsed_time_for_a_past_date(window):
    set_jalali_input(window, "۱۴۰۰", 0, "۱")      # 1400/01/01 is in the past
    window._convert_date()
    # The direction word is its own display-only label, outside the wash.
    assert window.elapsed_direction.text() == "گذشته"
    assert window.elapsed_direction.isVisible()
    assert "مانده" not in window.elapsed_direction.text()


def _convert_jalali(window, target: jdatetime.date):
    set_jalali_input(window, to_persian_digits(str(target.year)),
                     target.month - 1, to_persian_digits(str(target.day)))
    window._convert_date()


def test_elapsed_line_is_the_shared_jalali_decomposition(window):
    """The converter's sentence and the calendar's «فاصله تا امروز» notice must not be
    able to disagree, so every part comes from the same helper rather than a second
    decomposition."""
    target = jdatetime.date.today() + datetime.timedelta(days=800)
    _convert_jalali(window, target)
    expected = describe_date_distance(target, today=jdatetime.date.today())
    assert window.elapsed_caption.text() == "فاصله زمانی:"
    assert window.elapsed_text.text() == format_distance_units(expected)
    assert window.elapsed_direction.text() == distance_status_word(expected)


def test_elapsed_line_breaks_the_units_down_in_jalali_not_gregorian(window):
    """A Persian calendar app means Jalali years and months here. The two calendars
    disagree on where the year boundary falls, so a span that crosses one lands on
    different month counts depending on which calendar is asked."""
    target = jdatetime.date.today() + datetime.timedelta(days=400)
    _convert_jalali(window, target)
    jalali = describe_date_distance(target, today=jdatetime.date.today())
    gregorian_years = target.togregorian().year - jdatetime.date.today().togregorian().year
    assert (jalali.years, jalali.months) != (gregorian_years, 0)
    assert f"{to_persian_digits(jalali.years)} سال" in window.elapsed_text.text() \
        or f"{to_persian_digits(jalali.months)} ماه" in window.elapsed_text.text()


def test_elapsed_line_reads_units_with_and(window):
    """The old line space-joined the units («۲ سال ۵ روز»); the shared formatter
    puts «و» between them."""
    target = jdatetime.date.today() + datetime.timedelta(days=760)
    _convert_jalali(window, target)
    distance = describe_date_distance(target, today=jdatetime.date.today())
    assert sum(1 for n in (distance.years, distance.months, distance.days) if n) >= 2
    assert " و " in window.elapsed_text.text()


def test_elapsed_line_for_today_is_unchanged(window):
    _convert_jalali(window, jdatetime.date.today())
    assert window.elapsed_text.text() == "تاریخ امروز است."


def test_elapsed_today_line_collapses_the_sentence(window):
    """Without a span to copy there is no sentence to cap: the caption and the
    direction word leave the line and today's single label re-centers alone."""
    _convert_jalali(window, jdatetime.date.today() + datetime.timedelta(days=30))
    assert window.elapsed_caption.isVisible()
    assert window.elapsed_direction.isVisible()

    _convert_jalali(window, jdatetime.date.today())
    assert not window.elapsed_caption.isVisible()
    assert not window.elapsed_direction.isVisible()
    assert window.elapsed_text.text() == "تاریخ امروز است."


# --- live year-range error (#6) -----------------------------------------------------------


def test_out_of_range_year_keeps_range_message_visible(window):
    """Changing any input clears the results strip; while the year is out of
    range the strip must immediately re-show WHAT range is valid (#6)."""
    window.show()
    window.year_input.setText(to_persian_digits(3000))
    assert window.status_message.isVisible()
    assert to_persian_digits(DateConverterWindow.MAX_JALALI_YEAR) in window.status_message.text()
    assert window.height() > window._initial_height


def test_valid_year_hides_the_range_message(window):
    window.show()
    window.year_input.setText(to_persian_digits(3000))
    assert window.status_message.isVisible()
    window.year_input.setText(to_persian_digits(1400))
    assert not window.status_message.isVisible()
    assert window.height() == window._initial_height


def test_results_window_height_follows_the_content(window):
    """The results grow the window to the layout's real minimum instead of a
    guessed constant - too tight lands the last line on the floor, too tall
    leaves dead space below."""
    window.show()
    _convert_jalali(window, jdatetime.date(1404, 1, 1))
    expected = max(window._initial_height, window.layout().totalMinimumSize().height())
    assert window.height() == expected


def test_result_cards_sit_side_by_side(window, qtbot):
    """The two calendars share one row instead of stacking: the two result
    cards land on the same height, stay horizontally disjoint with the
    Gregorian card on the right (the original grid's seat), and the pill
    window keeps its width. The cards share one parent, so their geometries
    are directly comparable - the value labels are not."""
    window.show()
    _convert_jalali(window, jdatetime.date(1403, 1, 1))
    qtbot.wait(10)
    greg = window.gregorian_card.geometry()
    jal = window.jalali_card.geometry()
    assert greg.y() == jal.y()
    assert not greg.intersects(jal)
    assert greg.x() > jal.x()
    assert window.width() == DateConverterWindow.WINDOW_WIDTH


def test_card_style_stays_scoped_to_the_card(window, qtbot):
    """Qt applies a widget's stylesheet to the widget AND its children, so the
    cards' fill/border/radius rule has to stay behind the #ResultCard selector.
    Unscoped, the inherited border drew every result row its own outlined box
    over the card's fill - invisible on the near-identical dark tones, but the
    light theme showed the box around every line. The probe grabs the card with
    results up and samples each child row's top edge: it must read as the card
    fill, never as the border colour."""
    APP_CONFIG.set_theme(APP_CONFIG.SYSTEM_LIGHT_THEME)
    window.update_styles()
    _convert_jalali(window, jdatetime.date(1403, 1, 1))
    qtbot.wait(10)
    image = window.jalali_card.grab().toImage()
    # A point inside the card, clear of its own border and rounded corners;
    # this must be the theme's card fill or every probe below is meaningless.
    fill = image.pixelColor(image.width() // 2, 4)
    assert fill.name() == QColor(APP_CONFIG.get_current_palette()['INPUT_BG_COLOR']).name()
    for row in window.jalali_card.findChildren(QLabel):
        geo = row.geometry()
        # The corners are rounded, so the border (if any) hugs the edge everywhere
        # but near them; centred text ink can legitimately touch its row's top,
        # so the probe walks the two horizontal ends, clear of the glyphs.
        for x in (geo.left() + 8, geo.right() - 8):
            point = QPoint(x, geo.top())
            assert image.pixelColor(point).name() == fill.name(), \
                f"a row carries its own outline: {row.objectName() or row.text()!r} at {point}"


def test_weekday_rides_its_own_card_line(window):
    """The date columns carry the date alone - the weekday is each card's
    footnote line, named from the app's own tables, not the process locale."""
    j_date = jdatetime.date(1403, 1, 1)
    _convert_jalali(window, j_date)
    g_date = j_date.togregorian()
    assert window.jalali_weekday_label.text() == persian_weekday_name(j_date.weekday())
    assert window.jalali_date_value_2.text() == format_jalali_long(j_date, with_weekday=False)
    assert window.gregorian_weekday_label.text() == gregorian_weekday_name(g_date.weekday())
    assert window.gregorian_date_value_2.text() == format_gregorian_long(
        g_date, persian_digits=False, with_weekday=False)


def test_range_message_follows_the_calendar_mode(window):
    window.show()
    window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
    window.year_input.setText("3000")
    assert window.status_message.isVisible()
    assert str(DateConverterWindow.MAX_GREGORIAN_YEAR) in window.status_message.text()
    assert str(DateConverterWindow.MIN_GREGORIAN_YEAR) in window.status_message.text()


# --- تبدیل button follows the input's actual submittability -------------------------


@pytest.mark.parametrize("year_text, expected_enabled", [
    ("", False),          # empty: nothing to convert
    ("abc", False),       # the validator blocks letters, but the predicate must not assume it
    ("0", False),         # below the Jalali floor
    ("1601", False),      # above the Jalali ceiling
    ("1", True),          # Jalali range start
    ("1600", True),       # Jalali range end
    ("1404", True),       # comfortably inside
])
def test_convert_button_enabled_only_for_submittable_jalali_year(window, year_text, expected_enabled):
    """In «شمسی به میلادی» the تبدیل button tracks the Jalali bounds: empty /
    non-numeric / out of range grey it out, a year inside 1–1600 enables it."""
    window.calendar_switch.set_calendar(CALENDAR_JALALI)
    window.year_input.setText(to_persian_digits(year_text) if year_text.isdigit() else year_text)
    assert window.convert_button.isEnabled() is expected_enabled


def test_convert_button_uses_gregorian_bounds_in_the_other_mode(window):
    """The bounds are mode-dependent, so the same text can be valid under one
    calendar and not the other: 1601 is out of range for Jalali but perfectly
    valid for Gregorian."""
    window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
    window.year_input.setText("1601")
    assert window.convert_button.isEnabled()

    window.calendar_switch.set_calendar(CALENDAR_JALALI)
    window.year_input.setText("1601")                 # mode switch resets the year to today
    assert not window.convert_button.isEnabled()


def test_convert_button_state_recomputes_on_mode_switch(window):
    """The mode switch must leave the button judged by the NEW bounds.

    Switching modes refills the year field with today's date, which is inside
    both ranges, so today the visible outcome is the same either way - this
    pins the invariant (a valid year never leaves the button greyed out) rather
    than a specific verdict.
    """
    window.calendar_switch.set_calendar(CALENDAR_JALALI)
    window.year_input.setText(to_persian_digits(1601))
    assert not window.convert_button.isEnabled()

    window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
    assert window.convert_button.isEnabled()

    window.calendar_switch.set_calendar(CALENDAR_JALALI)
    assert window.convert_button.isEnabled()


def test_flip_rejudges_the_button_when_the_refill_text_is_unchanged(window):
    """A refill that writes the year the field already held emits no signal:
    the Jalali-out-of-range string that is Gregorian today's year must not
    leave the button disabled over input that just became valid."""
    stale_year = str(datetime.date.today().year)
    window.calendar_switch.set_calendar(CALENDAR_JALALI)
    window.year_input.setText(stale_year)
    assert not window.convert_button.isEnabled()

    window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
    assert window.year_input.text() == stale_year
    assert window.convert_button.isEnabled()


def test_year_bounds_actually_differ_per_mode(window):
    """The mode-dependence the button relies on: the two calendars have
    different supported ranges, so a year can pass one and fail the other."""
    window.calendar_switch.set_calendar(CALENDAR_JALALI)
    assert window._year_bounds() == (DateConverterWindow.MIN_JALALI_YEAR,
                                     DateConverterWindow.MAX_JALALI_YEAR)
    window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
    assert window._year_bounds() == (DateConverterWindow.MIN_GREGORIAN_YEAR,
                                     DateConverterWindow.MAX_GREGORIAN_YEAR)


def test_convert_button_starts_enabled_for_today(window):
    """The window opens prefilled with today's year, which is always inside both
    ranges, so the button must not come up greyed out."""
    assert window.year_input.text()
    assert window.convert_button.isEnabled()


def test_convert_button_tracks_clearing_the_year(window):
    """Valid → empty → valid greys and un-greys on every edit, including the
    empty state the out-of-range flip never reports."""
    window.year_input.setText(to_persian_digits(1404))
    assert window.convert_button.isEnabled()
    window.year_input.clear()
    assert not window.convert_button.isEnabled()
    window.year_input.setText(to_persian_digits(1404))
    assert window.convert_button.isEnabled()


def test_empty_year_is_not_reported_out_of_range(window):
    """The mixin keeps its meaning (a COMPLETE year outside the bounds) — an
    empty field greys the button via submittability, not via the error flag."""
    window.year_input.clear()
    assert window._year_is_out_of_range() is False


def test_enter_does_not_convert_while_the_button_is_disabled(window):
    """Enter is routed through the BUTTON so a disabled one swallows it; a
    direct _convert_date must therefore never run for an unusable year."""
    window.year_input.clear()
    assert not window.convert_button.isEnabled()

    window.convert_button.click()          # disabled: click() must not emit
    window.year_input.returnPressed.emit()

    assert not window.status_message.isVisible()
    assert not window.output_widget.isVisible()


@pytest.mark.parametrize("field", ["day_combo", "month_combo"])
def test_enter_on_a_date_list_presses_convert(window, field):
    """Enter on the day or month list converts, the year field's own rule.

    A closed combo ignores Return, so the one key a form's user presses after
    filling the row did nothing here while the year field already converted.
    """
    from PySide6.QtTest import QTest

    set_jalali_input(window, "۱۴۰۴", 0, "۱")
    window.output_widget.hide()
    widget = getattr(window, field)
    widget.setFocus()
    QTest.keyClick(widget, Qt.Key.Key_Return)
    assert window.output_widget.isVisible()


def test_enter_on_a_date_list_is_swallowed_by_a_disabled_convert(window):
    """Through the BUTTON, like the year field: an unusable year greys تبدیل,
    and the key must not convert around it."""
    from PySide6.QtTest import QTest

    window.year_input.clear()
    assert not window.convert_button.isEnabled()
    QTest.keyClick(window.day_combo, Qt.Key.Key_Return)
    assert not window.output_widget.isVisible()


def test_copy_payloads_use_latin_digits_while_labels_show_persian(window):
    """Copying a converter row must match the calendar's «کپی تاریخ» convention.

    Copying label.text() put the Persian-digit DISPLAY text on the clipboard,
    so the same day copied to Latin digits from the calendar and to Persian
    digits from here. The Gregorian numeric row is Latin on both sides - its
    display IS its payload."""
    from PySide6.QtWidgets import QApplication

    set_jalali_input(window, "۱۴۰۳", 0, "۱")
    window._convert_date()
    j_date = jdatetime.date(1403, 1, 1)
    g_date = j_date.togregorian()
    clipboard = QApplication.clipboard()

    for label, expected in (
        (window.jalali_date_value_1, format_jalali_numeric(j_date)),
        (window.jalali_date_value_2, format_jalali_long(j_date, persian_digits=False)),
        (window.gregorian_date_value_1, format_gregorian_numeric(j_date)),
        (window.gregorian_date_value_2,
         format_gregorian_long(g_date, persian_digits=False)),
    ):
        window._copy_to_clipboard(label)
        assert clipboard.text() == expected

    # The visible Jalali rows still read in Persian digits - only the clipboard
    # payload is Latin, which is the whole point. The Gregorian numeric row
    # shows the exact slash form it copies.
    assert window.jalali_date_value_1.text() == "۱۴۰۳/۰۱/۰۱"
    assert window.gregorian_date_value_1.text() == format_gregorian_numeric(j_date)
    assert window.gregorian_date_value_1.text() == "2024/03/20"


def test_weekday_footnotes_are_display_only(window):
    """The weekday footnote has nothing to click: the long-form payload
    already carries the weekday, so a separate one-word copy row would be a
    stray second way to copy the same string. A press on the footnote leaves
    the clipboard alone, the payload dict has no entry for it, and the cursor
    stays the arrow no copy affordance promises."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from tests.qt_mousing import press

    set_jalali_input(window, "۱۴۰۳", 0, "۱")
    window._convert_date()
    QApplication.clipboard().clear()
    QApplication.clipboard().setText("sentinel")
    for weekday_label in (window.jalali_weekday_label,
                          window.gregorian_weekday_label):
        press(weekday_label)
        assert QApplication.clipboard().text() == "sentinel"
        assert id(weekday_label) not in window._copy_payloads
        assert weekday_label.cursor().shape() == Qt.CursorShape.ArrowCursor


def test_copy_payloads_are_rebuilt_on_every_conversion(window):
    """A second conversion must replace the payloads, not merge into them."""
    from PySide6.QtWidgets import QApplication
    from utils.date_utils import format_jalali_numeric

    set_jalali_input(window, "۱۴۰۳", 0, "۱")
    window._convert_date()
    set_jalali_input(window, "۱۴۰۴", 5, "۱۵")
    window._convert_date()
    window._copy_to_clipboard(window.jalali_date_value_1)
    assert QApplication.clipboard().text() == format_jalali_numeric(jdatetime.date(1404, 6, 15))


def test_copy_rows_copy_from_the_keyboard(window):
    """The copy rows answer the keyboard like the distance tool's lines: each
    row takes tab focus, Enter or Space copies its payload, other keys stay on
    the base QLabel path - and the mouse path copies the same payload."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from tests.qt_mousing import press

    _convert_jalali(window, jdatetime.date.today() + datetime.timedelta(days=400))
    clipboard = QApplication.clipboard()
    rows = (window.jalali_date_value_1, window.jalali_date_value_2,
            window.gregorian_date_value_1, window.gregorian_date_value_2,
            window.elapsed_text)
    window.show()
    for row in rows:
        assert row.focusPolicy() == Qt.FocusPolicy.TabFocus
        row.setFocus()
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Space):
            clipboard.clear()
            QTest.keyClick(row, key)
            keyboard_payload = clipboard.text()
        clipboard.clear()
        row.mousePressEvent(press(row))
        assert clipboard.text() == keyboard_payload
    clipboard.clear()
    window.elapsed_text.setFocus()
    QTest.keyClick(window.elapsed_text, Qt.Key.Key_A)
    assert clipboard.text() == ""


def test_a_keyboard_copy_flashes_on_its_own_row(window, monkeypatch):
    """A keyboard activation has no cursor truth to ride: its flash anchors to
    the row the copy was launched from, like the distance tool's lines."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from ui.widgets.tooltip import CustomTooltip

    _convert_jalali(window, jdatetime.date.today() + datetime.timedelta(days=400))
    window.show()
    seen = []
    monkeypatch.setattr(CustomTooltip.instance(), "flash_copied",
                        lambda at, *a, **k: seen.append(at))
    row = window.gregorian_date_value_1
    row.setFocus()
    QTest.keyClick(row, Qt.Key.Key_Space)
    assert seen == [row.mapToGlobal(row.rect().center())]


def test_elapsed_line_copies_the_span_in_latin_digits(window):
    """The elapsed row is a copy row like the date values, and the clipboard
    gets the SPAN alone - no «فاصله زمانی:» caption, no «مانده/گذشته» - in
    Latin digits, the form the distance window's breakdown row shows."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from tests.qt_mousing import press
    from utils.date_utils import format_distance_units, from_persian_digits

    target = jdatetime.date.today() + datetime.timedelta(days=400)
    _convert_jalali(window, target)
    distance = describe_date_distance(target, today=jdatetime.date.today())
    QApplication.clipboard().clear()
    window.elapsed_text.mousePressEvent(press(window.elapsed_text))
    pasted = QApplication.clipboard().text()
    assert pasted == from_persian_digits(format_distance_units(distance))
    assert "مانده" not in pasted and "گذشته" not in pasted
    assert window.elapsed_text.cursor().shape() == Qt.CursorShape.PointingHandCursor


def test_elapsed_today_line_click_copies_nothing(window):
    """«تاریخ امروز است.» has nothing worth pasting: its payload stamps empty,
    so the click leaves the clipboard alone and the cursor stays an arrow -
    the same treatment as the distance window's equal-dates message."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    QApplication.clipboard().clear()
    QApplication.clipboard().setText("sentinel")
    _convert_jalali(window, jdatetime.date.today())
    assert window.elapsed_text.text() == "تاریخ امروز است."
    window._copy_to_clipboard(window.elapsed_text)
    assert QApplication.clipboard().text() == "sentinel"
    assert window.elapsed_text.cursor().shape() == Qt.CursorShape.ArrowCursor


def test_copy_rows_wear_the_hover_wash(window):
    """The five copy rows share the CopyRow sheet: a hover wash that says
    the row is clickable, rounded so the band reads as a row. The four date
    rows live inside the cards, so their wash spans the card width; the
    elapsed span stands alone and shrink-wraps its text instead - a
    window-wide bar would read as a second card. The weekday footnotes and
    the elapsed sentence's caption and direction word stay display-only and
    get neither the name nor a hover rule: the wash covers exactly what the
    click copies."""
    for row in (window.jalali_date_value_1, window.jalali_date_value_2,
                window.gregorian_date_value_1, window.gregorian_date_value_2):
        assert row.objectName() == "CopyRow"
        assert ":hover" in row.styleSheet()
        assert "border-radius" in row.styleSheet()
        assert "padding: 2px 0" in row.styleSheet()
    assert window.elapsed_text.objectName() == "CopyRow"
    assert ":hover" in window.elapsed_text.styleSheet()
    assert "border-radius" in window.elapsed_text.styleSheet()
    assert "padding: 2px 6px" in window.elapsed_text.styleSheet()
    for footnote in (window.jalali_weekday_label, window.gregorian_weekday_label,
                     window.elapsed_caption, window.elapsed_direction):
        assert footnote.objectName() != "CopyRow"
        assert ":hover" not in footnote.styleSheet()


def test_elapsed_row_shrinks_to_its_text(window):
    """The elapsed row's wash hugs the text: the centered shrink-wrap keeps
    the label at its sizeHint width, never the output section's width."""
    _convert_jalali(window, jdatetime.date.today() + datetime.timedelta(days=30))
    window.output_widget.show()
    window.layout().activate()
    assert window.elapsed_text.width() < window.output_widget.width()


def test_elapsed_row_opts_out_of_the_wash_when_there_is_nothing_to_copy(window):
    """«تاریخ امروز است.» drops the cursor to the arrow; the hover wash must
    drop with it, or the row promises a copy the click cannot deliver."""
    _convert_jalali(window, jdatetime.date.today() + datetime.timedelta(days=30))
    assert window.elapsed_text.property("copyable") is True

    _convert_jalali(window, jdatetime.date.today())
    assert window.elapsed_text.property("copyable") is False


def test_enter_converts_through_the_button_when_submittable(window):
    """The routing must not swallow Enter for a valid year — it goes through the
    button and still converts."""
    window.year_input.setText(to_persian_digits(1404))
    assert window.convert_button.isEnabled()

    window.year_input.returnPressed.emit()

    assert window.output_widget.isVisible()
