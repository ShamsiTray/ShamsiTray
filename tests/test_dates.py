"""Date/calendar utility tests: digits, names, leap years, month lengths, rollover."""
import datetime

import jdatetime
import pytest

from utils.date_utils import (
    describe_gregorian_distance,
    year_range_hint,
    DateDistance,
    days_in_gregorian_month,
    days_in_jalali_month,
    describe_date_distance,
    distance_status_word,
    format_distance_breakdown,
    format_distance_total,
    format_distance_total_months,
    format_distance_units,
    format_distance_weeks,
    format_gregorian_long,
    format_gregorian_numeric,
    format_jalali_day_month,
    format_jalali_long,
    format_jalali_numeric,
    fold_search_spans,
    from_persian_digits,
    gregorian_month_name,
    gregorian_weekday_name,
    is_gregorian_leap_year,
    is_jalali_leap_year,
    ms_until_midnight,
    ms_until_next_minute,
    normalize_search_text,
    persian_month_name,
    persian_weekday_name,
    to_persian_digits,
    validate_year_range,
    _add_jalali_months,
    _add_jalali_years,
)


# --- Persian digits ---

def test_digit_conversion_roundtrip():
    assert to_persian_digits("1403/05/05") == "۱۴۰۳/۰۵/۰۵"
    assert from_persian_digits("۱۴۰۳/۰۵/۰۵") == "1403/05/05"
    assert to_persian_digits(from_persian_digits("۱۲۳۴۵")) == "۱۲۳۴۵"


def test_digit_conversion_preserves_non_digits():
    assert to_persian_digits("a1-b2") == "a۱-b۲"
    assert from_persian_digits("a۱-b۲") == "a1-b2"
    assert to_persian_digits(42) == "۴۲"
    assert from_persian_digits("۴۲") == "42"


def test_digit_conversion_normalizes_arabic_indic_and_keeps_nondecimal_digits():
    assert to_persian_digits("٠١٢٣٤٥٦٧٨٩") == "۰۱۲۳۴۵۶۷۸۹"
    # «²» is a digit to str.isdigit() but not an integer digit: translate
    # must leave it untouched instead of raising ValueError.
    assert to_persian_digits("روز ² [ ٩ محرم ]") == "روز ² [ ۹ محرم ]"
    assert to_persian_digits("²³") == "²³"


# --- names ---

def test_month_and_weekday_names():
    assert persian_month_name(1) == "فروردین"
    assert persian_month_name(12) == "اسفند"
    assert gregorian_month_name(1) == "January"
    assert gregorian_month_name(12) == "December"
    assert persian_weekday_name(0) == "شنبه"
    assert persian_weekday_name(6) == "جمعه"


@pytest.mark.parametrize("bad", [0, 13, -1])
def test_month_name_out_of_range_raises(bad):
    with pytest.raises(ValueError):
        persian_month_name(bad)
    with pytest.raises(ValueError):
        gregorian_month_name(bad)


def test_weekday_name_out_of_range_raises():
    for bad in (-1, 7):
        with pytest.raises(ValueError):
            persian_weekday_name(bad)


# --- leap years ---

@pytest.mark.parametrize("year,expected", [
    (2000, True), (2024, True), (2023, False),
    (1900, False),  # century non-400
    (2100, False),
])
def test_gregorian_leap_years(year, expected):
    assert is_gregorian_leap_year(year) is expected


@pytest.mark.parametrize("year,expected", [
    (1387, True), (1391, True), (1395, True), (1399, True),
    (1403, True),  # the current cycle's most recent leap year
    (1400, False), (1401, False), (1402, False), (1404, False),
])
def test_jalali_leap_years(year, expected):
    assert is_jalali_leap_year(year) is expected


def test_jalali_leap_matches_esfand_length():
    # Esfand has 30 days exactly in leap years.
    for year in range(1390, 1420):
        assert is_jalali_leap_year(year) == (days_in_jalali_month(year, 12) == 30)


# --- month lengths ---

def test_jalali_month_lengths():
    for month in range(1, 7):
        assert days_in_jalali_month(1404, month) == 31
    for month in range(7, 12):
        assert days_in_jalali_month(1404, month) == 30
    assert days_in_jalali_month(1404, 12) == 29   # non-leap
    assert days_in_jalali_month(1403, 12) == 30   # leap


@pytest.mark.parametrize("bad", [0, 13])
def test_jalali_month_length_out_of_range_raises(bad):
    with pytest.raises(ValueError):
        days_in_jalali_month(1404, bad)


def test_gregorian_month_lengths():
    assert days_in_gregorian_month(2024, 2) == 29
    assert days_in_gregorian_month(2023, 2) == 28
    assert days_in_gregorian_month(2024, 4) == 30
    assert days_in_gregorian_month(2024, 12) == 31  # December uses the guarded path


@pytest.mark.parametrize("bad", [0, 13, -1])
def test_gregorian_month_out_of_range_raises(bad):
    """Month 0 used to fall through to 1 January of the previous year and answer
    31 — a confident answer to a question that has none."""
    with pytest.raises(ValueError):
        days_in_gregorian_month(2024, bad)


# --- year-range validation messages ---

def test_validate_year_range():
    assert validate_year_range(1400, 1, 1600, is_jalali=True) is None
    assert validate_year_range(1601, 1, 1600, is_jalali=True) is not None
    assert "۱۶۰۰" in validate_year_range(1700, 1, 1600, is_jalali=True)
    assert validate_year_range(2000, 623, 2200, is_jalali=False) is None
    message = validate_year_range(300, 623, 2200, is_jalali=False)
    assert "623" in message and "2200" in message


# --- epoch / boundary edge cases ---

def test_jdatetime_boundary_dates_roundtrip():
    # Year 1 in both calendars round-trips through Gregorian without crashing.
    edge = jdatetime.date(1, 1, 1)
    greg = edge.togregorian()
    assert jdatetime.date.fromgregorian(date=greg) == edge


def test_jalali_gregorian_known_conversions():
    assert jdatetime.date(1403, 1, 1).togregorian() == datetime.date(2024, 3, 20)
    assert jdatetime.date.fromgregorian(date=datetime.date(2024, 3, 20)) == jdatetime.date(1403, 1, 1)
    assert jdatetime.date(1404, 1, 1).togregorian() == datetime.date(2025, 3, 21)


def test_last_day_of_month_roundtrip():
    # The last Jalali day of every month maps to a valid Gregorian date and back.
    for year in (1403, 1404):
        for month in range(1, 13):
            last = days_in_jalali_month(year, month)
            jdate = jdatetime.date(year, month, last)
            assert jdatetime.date.fromgregorian(date=jdate.togregorian()) == jdate


def test_weekday_mapping_matches_gregorian():
    # jdatetime weekday: Saturday=0 .. Friday=6; python weekday: Monday=0 .. Sunday=6.
    for offset in range(0, 400, 7):
        jdate = jdatetime.date(1404, 5, 1) + datetime.timedelta(days=offset)
        gdate = jdate.togregorian()
        assert (jdate.weekday() + 5) % 7 == gdate.weekday()


# --- midnight scheduling helper ---

def test_ms_until_midnight_known_points():
    assert ms_until_midnight(datetime.datetime(2025, 1, 1, 23, 59, 59, 500000)) == 500
    assert ms_until_midnight(datetime.datetime(2025, 1, 1, 12, 0, 0)) == 12 * 3600 * 1000
    assert ms_until_midnight(datetime.datetime(2025, 1, 1, 0, 0, 0)) == 24 * 3600 * 1000


def test_ms_until_midnight_across_month_end():
    assert ms_until_midnight(datetime.datetime(2025, 1, 31, 23, 59, 0)) == 60 * 1000
    assert ms_until_midnight(datetime.datetime(2025, 12, 31, 23, 0, 0)) == 3600 * 1000


def test_ms_until_midnight_never_negative():
    value = ms_until_midnight(datetime.datetime(2025, 6, 15, 13, 59, 59, 999999))
    assert value >= 0


def test_ms_until_midnight_accepts_an_aware_datetime():
    """Building the midnight naive raised TypeError against an aware ``now``."""
    now = datetime.datetime(2025, 6, 1, 23, 45, tzinfo=datetime.timezone.utc)
    assert ms_until_midnight(now) == 15 * 60 * 1000


class _SpringForward(datetime.tzinfo):
    """A zone that jumps +1:00 -> +2:00 at 2025-03-30 02:00 (local rules)."""

    _SWITCH = datetime.datetime(2025, 3, 30, 2)

    def utcoffset(self, dt):
        return datetime.timedelta(hours=1 if dt.replace(tzinfo=None) < self._SWITCH else 2)

    def dst(self, dt):
        return datetime.timedelta(hours=1)


def test_ms_until_midnight_counts_elapsed_time_across_a_dst_shift():
    """Wall-clock subtraction reports 22.5 h across this window; the clock
    springs forward an hour, so the real gap to the next midnight is 21.5 h."""
    now = datetime.datetime(2025, 3, 30, 1, 30, tzinfo=_SpringForward())
    assert (datetime.datetime(2025, 3, 31, 0, 0) - now.replace(tzinfo=None)) \
        == datetime.timedelta(hours=22, minutes=30)  # the wall-clock reading
    assert ms_until_midnight(now) == int(21.5 * 3600 * 1000)


# --- minute-tick scheduling helper ---

def test_ms_until_next_minute_known_points():
    """An exact boundary schedules the NEXT minute (60 000), the convention
    ``ms_until_midnight`` already uses for midnight; a fraction inside the
    minute answers the remainder."""
    assert ms_until_next_minute(datetime.datetime(2025, 1, 1, 12, 0, 0)) == 60 * 1000
    assert ms_until_next_minute(datetime.datetime(2025, 1, 1, 12, 0, 30, 500000)) == 29500
    assert ms_until_next_minute(datetime.datetime(2025, 1, 1, 12, 0, 59, 500000)) == 500
    assert ms_until_next_minute(datetime.datetime(2025, 1, 1, 12, 0, 59, 999999)) == 1


def test_ms_until_next_minute_is_always_positive_and_within_a_minute():
    for second in range(60):
        for micro in (0, 1, 500000, 999999):
            now = datetime.datetime(2025, 6, 15, 13, 4, second, micro)
            value = ms_until_next_minute(now)
            assert 1 <= value <= 60 * 1000


def test_ms_until_next_minute_accepts_an_aware_datetime():
    now = datetime.datetime(2025, 6, 1, 23, 45, 20, tzinfo=datetime.timezone.utc)
    assert ms_until_next_minute(now) == 40 * 1000


# --- numeric copy formats (کپی تاریخ submenu) ---

def test_format_jalali_numeric_zero_pads():
    assert format_jalali_numeric(jdatetime.date(1405, 7, 1)) == "1405/07/01"
    assert format_jalali_numeric(jdatetime.date(1200, 12, 29)) == "1200/12/29"


def test_format_gregorian_numeric_zero_pads_and_converts():
    assert format_gregorian_numeric(jdatetime.date(1405, 7, 1)) == "2026/09/23"
    gdate = jdatetime.date(1404, 5, 2).togregorian()
    assert format_gregorian_numeric(jdatetime.date(1404, 5, 2)) == \
        f"{gdate.year}/{gdate.month:02d}/{gdate.day:02d}"


# --- date distance (فاصله تا امروز) ---


def test_distance_takes_whole_years_even_when_the_day_clamps():
    """1403 is leap so Esfand 30 exists, but 1405's Esfand stops at 29 - which is
    exactly where two years on lands, so the user reads «۲ سال», not 1 year 11 months."""
    distance = describe_date_distance(jdatetime.date(1405, 12, 29),
                                      today=jdatetime.date(1403, 12, 30))
    assert (distance.years, distance.months, distance.days) == (2, 0, 0)
    assert distance.total_days == 730


def test_distance_takes_whole_months_when_the_day_clamps_down():
    """Shahrivar has 31 days and Mehr 30, so a monthly anchor on 31 lands on 30."""
    distance = describe_date_distance(jdatetime.date(1405, 7, 30),
                                      today=jdatetime.date(1405, 6, 31))
    assert (distance.years, distance.months, distance.days) == (0, 1, 0)
    assert distance.total_days == 30


def test_total_days_is_not_a_conversion_of_the_units():
    """Ten whole years is 3653 days, not 3650 - three leap days fall in the span.
    A fixed-length reading of years/months/days is wrong here, and is the obvious
    'simplification' this decomposition must not be collapsed into."""
    distance = describe_date_distance(jdatetime.date(1405, 1, 1),
                                      today=jdatetime.date(1395, 1, 1))
    assert (distance.years, distance.months, distance.days) == (10, 0, 0)
    assert distance.total_days == 3653
    assert distance.total_days != 365 * distance.years


def test_identical_unit_breakdowns_can_span_different_day_counts():
    """Both gaps are three whole months; one covers 89 days and the other 90,
    because the months involved differ in length. The units alone cannot recover
    the day count."""
    shorter = describe_date_distance(jdatetime.date(1402, 1, 1),
                                     today=jdatetime.date(1401, 10, 1))
    longer = describe_date_distance(jdatetime.date(1405, 11, 1),
                                    today=jdatetime.date(1405, 8, 1))
    assert (shorter.years, shorter.months, shorter.days) == \
           (longer.years, longer.months, longer.days) == (0, 3, 0)
    assert (shorter.total_days, longer.total_days) == (89, 90)


def test_distance_is_signed_by_direction_and_symmetric():
    earlier, later = jdatetime.date(1403, 5, 5), jdatetime.date(1406, 8, 9)
    forward = describe_date_distance(later, today=earlier)
    backward = describe_date_distance(earlier, today=later)
    assert forward.total_days == -backward.total_days
    assert (forward.years, forward.months, forward.days) == \
           (backward.years, backward.months, backward.days)
    assert forward.total_days > 0 and backward.total_days < 0


def test_same_date_is_today_with_no_units():
    today = jdatetime.date(1405, 7, 1)
    distance = describe_date_distance(today, today=today)
    assert distance.is_today
    assert (distance.years, distance.months, distance.days, distance.total_days) == (0, 0, 0, 0)


def test_is_today_agrees_with_the_sign_of_total_days():
    base = jdatetime.date(1405, 7, 1)
    for offset in (-400, -30, -1, 0, 1, 30, 400):
        distance = describe_date_distance(base + datetime.timedelta(days=offset),
                                          today=base)
        assert distance.is_today == (distance.total_days == 0)
        assert distance.total_days == offset
        if offset == 0:
            assert (distance.years, distance.months, distance.days) == (0, 0, 0)


def test_has_calendar_units_is_false_only_under_one_month():
    """The property exists so a surface can avoid rendering the total twice:
    under a month the breakdown is pure days, which *is* the total."""
    base = jdatetime.date(1404, 8, 20)
    for offset in (-400, -31, -30, -29, -1, 1, 29, 30, 31, 366, 400):
        distance = describe_date_distance(base + datetime.timedelta(days=offset),
                                          today=base)
        has_units = distance.years > 0 or distance.months > 0
        assert distance.has_calendar_units == has_units
        # And that is the whole point: without a month or a year the two
        # formatters emit the identical sentence.
        assert (format_distance_breakdown(distance) == format_distance_total(distance)) is not has_units


def test_has_calendar_units_is_false_for_today_too():
    """Today has no calendar units, which is why it cannot stand in for the
    is_today branch - both formatters are undefined for it (see below)."""
    today = jdatetime.date(1405, 7, 1)
    assert not describe_date_distance(today, today=today).has_calendar_units


def test_formatters_are_undefined_for_today_and_look_like_it():
    """Characterisation, not endorsement.

    Both docstrings promise "Not defined for today", but nothing raised, so a
    caller could mistake the output for a real distance: the total reads
    "۰ روز گذشته" and the breakdown collapses to the bare direction word with no
    unit at all - plus the separator space the join leaves behind, since the
    part list really is empty. Pinning today's output keeps that trap visible; if
    a refactor ever changes it, the callers branching on is_today are the ones to
    revisit.
    """
    today = jdatetime.date(1405, 7, 1)
    distance = describe_date_distance(today, today=today)
    assert distance.is_today
    assert format_distance_total(distance) == "۰ روز گذشته"
    assert format_distance_breakdown(distance) == " گذشته"


def test_distance_defaults_to_the_real_today():
    today = jdatetime.date.today()
    assert describe_date_distance(today) == describe_date_distance(today, today=today)
    assert describe_date_distance(today + datetime.timedelta(days=1)).total_days == 1


def test_distance_units_are_never_negative():
    base = jdatetime.date(1403, 1, 1)
    for offset in (-500, -45, -1, 1, 45, 500):
        distance = describe_date_distance(base + datetime.timedelta(days=offset),
                                          today=base)
        assert distance.years >= 0 and distance.months >= 0 and distance.days >= 0


def test_distance_reapplying_the_units_lands_exactly_on_the_target():
    """The decomposition is only useful if replaying it reproduces the later date,
    which is what pins the largest-unit-first order and the per-step clamping.
    The replay starts from the earlier of the pair, since that is where the
    units were counted from."""
    today = jdatetime.date(1399, 1, 1)
    for offset in range(-900, 901, 7):
        target = today + datetime.timedelta(days=offset)
        distance = describe_date_distance(target, today=today)
        earlier, later = (today, target) if offset >= 0 else (target, today)
        replayed = _add_jalali_months(_add_jalali_years(earlier, distance.years),
                                      distance.months)
        replayed += datetime.timedelta(days=distance.days)
        assert replayed == later
        assert distance.total_days == offset


@pytest.mark.parametrize("earlier,later,expected_years", [
    (jdatetime.date(1200, 1, 1), jdatetime.date(1600, 12, 29), 400),
    (jdatetime.date(1, 1, 1), jdatetime.date(1600, 12, 29), 1599),
    (jdatetime.date(1, 1, 1), jdatetime.date(9377, 1, 1), 9376),
])
def test_distance_survives_the_widest_expressible_spans(earlier, later, expected_years):
    """The extreme spans expressible at all - the app's support span and both
    its sides of it, up to the jdatetime edge."""
    distance = describe_date_distance(later, today=earlier)
    assert distance.years == expected_years
    assert distance.total_days == (later - earlier).days
    replayed = _add_jalali_months(_add_jalali_years(earlier, distance.years),
                                  distance.months)
    assert replayed + datetime.timedelta(days=distance.days) == later


def test_gregorian_distance_survives_datetime_own_edges():
    """The Gregorian twin of the edge walk: the closing probe must construct
    year 10000, which date refuses - the walk stops there, it does not leak
    the raise to the caller."""
    earlier, later = datetime.date(1, 1, 1), datetime.date(9999, 12, 31)
    distance = describe_gregorian_distance(later, today=earlier)
    assert (distance.years, distance.months, distance.days) == (9998, 11, 30)
    assert distance.total_days == (later - earlier).days


def test_distance_formatters_read_as_persian_sentences():
    future = describe_date_distance(jdatetime.date(1406, 5, 10),
                                    today=jdatetime.date(1404, 3, 5))
    past = describe_date_distance(jdatetime.date(1395, 1, 1),
                                  today=jdatetime.date(1405, 1, 1))
    assert format_distance_total(future) == "۷۹۷ روز مانده"
    assert format_distance_breakdown(future) == "۲ سال و ۲ ماه و ۵ روز مانده"
    assert format_distance_total(past) == "۳۶۵۳ روز گذشته"
    assert format_distance_breakdown(past) == "۱۰ سال گذشته"


def test_distance_formatters_agree_on_direction():
    """Both renderers must name the same direction, or the dialog headline and its
    detail line would contradict each other."""
    base = jdatetime.date(1405, 7, 1)
    for offset in (-70, -1, 1, 70):
        distance = describe_date_distance(base + datetime.timedelta(days=offset),
                                          today=base)
        word = "مانده" if offset > 0 else "گذشته"
        assert format_distance_total(distance).endswith(word)
        assert format_distance_breakdown(distance).endswith(word)


def test_distance_status_word_names_each_direction():
    """The converter's direction label gets its word from the distance itself,
    so it renders the same verdict every formatter spells out."""
    base = jdatetime.date(1405, 7, 1)
    past = describe_date_distance(base - datetime.timedelta(days=1), today=base)
    future = describe_date_distance(base + datetime.timedelta(days=1), today=base)
    assert distance_status_word(past) == "گذشته"
    assert distance_status_word(future) == "مانده"


def test_distance_breakdown_skips_empty_units():
    distance = describe_date_distance(jdatetime.date(1406, 1, 6),
                                      today=jdatetime.date(1404, 1, 1))
    assert (distance.years, distance.months, distance.days) == (2, 0, 5)
    assert format_distance_breakdown(distance) == "۲ سال و ۵ روز مانده"


# --- search normalization ---


def test_normalize_search_text_covers_every_digit_family():
    assert normalize_search_text("۱۲") == "12"
    assert normalize_search_text("١٢") == "12"  # Arabic-Indic, U+0660 block
    assert normalize_search_text("12") == "12"


def test_normalize_search_text_folds_arabic_letters_and_zwnj():
    assert normalize_search_text("علي") == normalize_search_text("علی")
    assert normalize_search_text("كتاب") == normalize_search_text("کتاب")
    assert normalize_search_text("می\u200cشود") == normalize_search_text("میشود")


def test_normalize_search_text_is_case_insensitive():
    assert normalize_search_text("Meeting") == normalize_search_text("meeting")


def test_normalize_search_text_folds_every_spelling_of_one_word():
    """A word is spelled as the writer hears it: the fold drops what carries no
    ink - whitespace and the Unicode format characters, the zero-width non-joiner
    above all - so «نمی‌شود», «نمی شود» and «نمیشود» become one needle."""
    spelled = {normalize_search_text(text)
               for text in ("نمی‌شود", "نمی شود", "نمیشود")}
    assert spelled == {normalize_search_text("نمیشود")}
    assert normalize_search_text("نمی\u00a0شود") == normalize_search_text("نمیشود")
    assert normalize_search_text("نمی\u200bشود") == normalize_search_text("نمیشود")
    assert normalize_search_text("CTRL") == normalize_search_text("ctrl")


def test_a_folded_character_names_the_span_it_came_from():
    """The folded form and the reader's form differ only by what was dropped, so
    every kept character must remember where it sat in the original string: that
    mapping is what lets a search mark paint back onto the author's spelling."""
    text = "می شود"
    folded, spans = fold_search_spans(text)
    assert folded == "میشود"
    assert len(spans) == len(folded)
    assert [text[start:end] for start, end in spans] == list(folded)
    # The dropped space is inside the run's span, not a character of its own.
    assert spans[1] == (1, 2) and spans[2] == (3, 4)


def test_normalize_search_text_adds_the_arabic_digit_range():
    """from_persian_digits covers the Persian set only; the search needed the
    Arabic-Indic range as well, which is why it has its own table."""
    assert from_persian_digits("١٢") == "١٢"
    assert normalize_search_text("١٢") == "12"


# --- long-form date formatting ---


def test_gregorian_long_uses_app_tables_not_the_process_locale():
    """The names must not come from strftime('%A'/'%B').

    Those follow the process locale, so the same call produced Persian names on
    a Persian Windows install and English ones elsewhere - the copy entry's text
    changed with the machine's language settings."""
    assert format_gregorian_long(datetime.date(2025, 10, 21)) == "Tuesday ۲۱ October ۲۰۲۵"


def test_gregorian_long_latin_digits_variant():
    assert (format_gregorian_long(datetime.date(2025, 10, 21), persian_digits=False)
            == "Tuesday 21 October 2025")


def test_gregorian_long_matches_the_weekday_table():
    """Every weekday lands on its own name - the table is Monday-first, the
    one indexing trap this format is exposed to."""
    monday = datetime.date(2025, 10, 20)
    for offset, name in enumerate(["Monday", "Tuesday", "Wednesday", "Thursday",
                                    "Friday", "Saturday", "Sunday"]):
        assert format_gregorian_long(monday + datetime.timedelta(days=offset),
                                     persian_digits=False).startswith(name)


def test_jalali_and_gregorian_long_agree_on_one_day():
    """The two long formats describe the same instant - the rows are read side
    by side and copied together."""
    j_date = jdatetime.date(1404, 8, 29)
    assert format_jalali_long(j_date, persian_digits=False) == "پنج\u200cشنبه 29 آبان 1404"
    assert (format_gregorian_long(j_date.togregorian(), persian_digits=False)
            == "Thursday 20 November 2025")


def test_long_formatters_can_drop_the_weekday():
    """with_weekday=False keeps the same date spelling, only without the
    leading name - the converter's side-by-side cards read the weekday as
    their own line."""
    j_date = jdatetime.date(1404, 8, 29)
    assert format_jalali_long(j_date, with_weekday=False) == "۲۹ آبان ۱۴۰۴"
    g_date = j_date.togregorian()
    assert (format_gregorian_long(g_date, persian_digits=False, with_weekday=False)
            == "20 November 2025")


def test_the_short_jalali_date_is_the_long_form_without_its_year():
    """The day-and-month form is the long form's own day and month: the two
    cannot spell one day differently."""
    j_date = jdatetime.date(1404, 8, 29)
    assert format_jalali_day_month(j_date) == "۲۹ آبان"
    assert (format_jalali_long(j_date, with_weekday=False)
            .startswith(format_jalali_day_month(j_date) + " "))


def test_gregorian_weekday_name_reads_the_table():
    assert gregorian_weekday_name(datetime.date(2025, 10, 20).weekday()) == "Monday"
    with pytest.raises(ValueError):
        gregorian_weekday_name(7)


def test_format_jalali_long_agrees_with_weekday_and_month_names():
    d = jdatetime.date(1404, 12, 29)
    expected = (f"{persian_weekday_name(d.weekday())} {to_persian_digits(29)} "
                f"{persian_month_name(12)} {to_persian_digits(1404)}")
    assert format_jalali_long(d) == expected


def test_format_jalali_long_matches_the_distance_popup_line():
    """The distance overlay's closing line and this helper are one string, not
    two spellings of the same date."""
    d = jdatetime.date(1405, 7, 1)
    assert format_jalali_long(d) == "چهارشنبه ۱ مهر ۱۴۰۵"


def test_both_full_copy_payload_pairs_the_two_long_forms():
    """The «هر دو کامل» payload is the two long lines, newline separated."""
    j_date = jdatetime.date(1404, 8, 29)
    payload = (f"{format_jalali_long(j_date, persian_digits=False)}\n"
               f"{format_gregorian_long(j_date.togregorian(), persian_digits=False)}")
    assert payload == "پنج\u200cشنبه 29 آبان 1404\nThursday 20 November 2025"


def test_long_forms_reject_out_of_range_month():
    with pytest.raises(ValueError):
        format_gregorian_long(datetime.date(2025, 13, 1))


def test_distance_is_immutable():
    distance = DateDistance(years=1, months=2, days=3, total_days=400)
    with pytest.raises(Exception):
        distance.years = 2


def test_has_full_weeks_starts_at_seven_days_in_either_direction():
    """Under a week the weeks line would only restate the day total."""
    base = jdatetime.date(1404, 8, 20)
    for offset, expected in ((-8, True), (-7, True), (-6, False), (-1, False),
                             (0, False), (1, False), (6, False), (7, True), (90, True)):
        distance = describe_date_distance(base + datetime.timedelta(days=offset), today=base)
        assert distance.has_full_weeks is expected


def test_format_distance_weeks_is_a_fixed_seven_day_conversion_without_direction():
    base = jdatetime.date(1405, 1, 1)
    cases = {107: "۱۵ هفته و ۲ روز", 14: "۲ هفته", 7: "۱ هفته", 8: "۱ هفته و ۱ روز",
             -107: "۱۵ هفته و ۲ روز"}
    for offset, expected in cases.items():
        distance = describe_date_distance(base + datetime.timedelta(days=offset), today=base)
        assert format_distance_weeks(distance) == expected


def test_format_distance_units_is_the_breakdown_without_the_direction_word():
    base = jdatetime.date(1405, 1, 1)
    for offset in (107, -107, 400):
        distance = describe_date_distance(base + datetime.timedelta(days=offset), today=base)
        units = format_distance_units(distance)
        assert "مانده" not in units and "گذشته" not in units
        # The directional breakdown is exactly the neutral one plus its word.
        assert format_distance_breakdown(distance).startswith(units + " ")


def test_has_month_total_needs_a_whole_year():
    """Without a year the breakdown already is the months-and-days reading."""
    base = jdatetime.date(1405, 1, 1)
    for offset, expected in ((107, False), (364, False), (366, True), (-400, True)):
        distance = describe_date_distance(base + datetime.timedelta(days=offset), today=base)
        assert distance.has_month_total is expected


def test_format_distance_total_months_folds_years_into_months():
    first, second = jdatetime.date(1382, 6, 2), jdatetime.date(1388, 2, 22)
    distance = describe_date_distance(second, today=first)
    assert (distance.years, distance.months, distance.days) == (5, 8, 20)
    assert format_distance_total_months(distance) == "۶۸ ماه و ۲۰ روز"
    # Reversed order measures the same gap; no direction word either way.
    assert format_distance_total_months(describe_date_distance(first, today=second)) == "۶۸ ماه و ۲۰ روز"
    exact = describe_date_distance(jdatetime.date(1402, 1, 1), today=jdatetime.date(1400, 1, 1))
    assert format_distance_total_months(exact) == "۲۴ ماه"


def test_describe_gregorian_distance_uses_gregorian_month_lengths():
    start, end = datetime.date(2026, 3, 21), datetime.date(2026, 7, 6)
    distance = describe_gregorian_distance(end, today=start)
    assert (distance.years, distance.months, distance.days, distance.total_days) == (0, 3, 15, 107)
    # The same two days in Jalali split differently (3 months 14 days).
    jalali = describe_date_distance(jdatetime.date.fromgregorian(date=end),
                                    today=jdatetime.date.fromgregorian(date=start))
    assert jalali.total_days == distance.total_days
    assert (jalali.months, jalali.days) == (3, 14)


def test_describe_gregorian_distance_is_symmetric_and_flags_today():
    a, b = datetime.date(2000, 3, 1), datetime.date(2024, 3, 1)
    forward = describe_gregorian_distance(b, today=a)
    backward = describe_gregorian_distance(a, today=b)
    assert (forward.years, forward.months, forward.days) == (24, 0, 0)
    assert (backward.years, backward.months, backward.days) == (24, 0, 0)
    assert forward.total_days == -backward.total_days
    assert describe_gregorian_distance(a, today=a).is_today


def test_describe_gregorian_distance_clamps_to_the_last_valid_day():
    # One year on from a leap day lands on 28 February.
    distance = describe_gregorian_distance(datetime.date(2025, 2, 28),
                                           today=datetime.date(2024, 2, 29))
    assert (distance.years, distance.months, distance.days) == (1, 0, 0)


def test_year_range_hint_can_show_latin_digits_for_gregorian_surfaces():
    assert year_range_hint(1200, 1600) == "سال باید بین ۱۲۰۰ تا ۱۶۰۰ باشد"
    assert year_range_hint(1821, 2221, persian_digits=False) == "سال باید بین 1821 تا 2221 باشد"

# --- jdatetime leap parity ------------------------------------------------------

@pytest.mark.parametrize("year,leap", [
    (1502, True),
    (1503, False),
    (1568, True),
    (1569, False),
])
def test_jalali_leap_years_agree_with_jdatetime_far_from_today(year, leap):
    """jdatetime's arithmetic-cycle boundary years: 1502 and 1568 are leap,
    1503 and 1569 are not. Pin both the helper and jdatetime's own answer so a
    jdatetime bump that changes the cycle fails here instead of silently
    shifting Esfand lengths."""
    if leap:
        jdatetime.date(year, 12, 30)
    else:
        with pytest.raises(ValueError):
            jdatetime.date(year, 12, 30)
    assert is_jalali_leap_year(year) is leap
    assert days_in_jalali_month(year, 12) == (30 if leap else 29)


def test_esfand_30_of_1502_is_a_real_date():
    esfand_30 = jdatetime.date(1502, 12, 30)
    assert esfand_30.year == 1502 and esfand_30.month == 12 and esfand_30.day == 30
    assert jdatetime.date.fromgregorian(date=esfand_30.togregorian()) == esfand_30
    assert days_in_jalali_month(1503, 12) == 29
