"""Event key-model tests: recurrence keys, date matching, next occurrence, expiry."""
import jdatetime
import pytest

from utils import event_io
from utils.date_utils import days_in_jalali_month


# --- key construction / parsing ---

def test_make_event_key_encodes_recurrence():
    jdate = jdatetime.date(1404, 5, 5)
    assert event_io.make_event_key(jdate, event_io.RECURRENCE_NONE) == "1404-05-05"
    assert event_io.make_event_key(jdate, event_io.RECURRENCE_YEARLY) == "0000-05-05"
    assert event_io.make_event_key(jdate, event_io.RECURRENCE_MONTHLY) == "0000-00-05"


def test_parse_event_key_roundtrip():
    assert event_io.parse_event_key("1404-05-05") == (1404, 5, 5)
    assert event_io.parse_event_key("0000-05-05") == (None, 5, 5)
    assert event_io.parse_event_key("0000-00-05") == (None, None, 5)


def test_parse_event_key_rejects_garbage():
    assert event_io.parse_event_key("not-a-date") is None
    assert event_io.parse_event_key("1404-13-05") is None   # month 13
    assert event_io.parse_event_key("1404-05-32") is None   # day 32
    assert event_io.parse_event_key("1404-05") is None      # missing part
    assert event_io.parse_event_key("") is None


# --- key normalization ---

@pytest.mark.parametrize("key,expected", [
    ("1405-08-01", "1405-08-01"),          # one-time
    ("0000-08-01", "0000-08-01"),          # yearly: wildcard year
    ("0000-00-01", "0000-00-01"),          # monthly: wildcard year and month
    ("1403/07/07", "1403-07-07"),          # legacy slash form
])
def test_normalize_event_key_accepts_the_key_shapes(key, expected):
    assert event_io.normalize_event_key(key) == expected


@pytest.mark.parametrize("key", ["1403-00-31", "1403/00/01", "1403-00-00"])
def test_normalize_event_key_rejects_a_wildcard_month_with_a_real_year(key):
    """``1403-00-31`` means nothing as a key — a wildcard month is only a
    recurring shape on a wildcard year — and it used to reach jdatetime as
    ``date(1403, None, 31)`` from ``next_occurrence_jdate``."""
    assert event_io.normalize_event_key(key) is None


@pytest.mark.parametrize("key", [
    "1403-13-01",   # month 13
    "1403-05-32",   # day 32
    "1403-07-31",   # month 7 has 30 days
    "1404-12-30",   # 30 Esfand in a non-leap year
    "broken",
])
def test_normalize_event_key_rejects_impossible_dates(key):
    assert event_io.normalize_event_key(key) is None


# --- date matching ---

def test_key_matches_date_all_modes():
    jdate = jdatetime.date(1404, 5, 5)
    assert event_io.key_matches_date("1404-05-05", jdate)
    assert event_io.key_matches_date("0000-05-05", jdate)
    assert event_io.key_matches_date("0000-00-05", jdate)
    # Non-matching anchors:
    assert not event_io.key_matches_date("1404-05-06", jdate)
    assert not event_io.key_matches_date("0000-06-05", jdate)
    assert not event_io.key_matches_date("0000-00-06", jdate)


def test_keys_matching_date_collects_collisions():
    jdate = jdatetime.date(1404, 5, 5)
    events = {
        "1404-05-05": {"text": "a", "recurrence": "none", "remove_after_finish": False},
        "0000-05-05": {"text": "b", "recurrence": "yearly", "remove_after_finish": False},
        "0000-00-05": {"text": "c", "recurrence": "monthly", "remove_after_finish": False},
        "1404-06-06": {"text": "d", "recurrence": "none", "remove_after_finish": False},
    }
    assert sorted(event_io.keys_matching_date(events, jdate)) == ["0000-00-05", "0000-05-05", "1404-05-05"]


def test_target_key_for_prefers_the_exact_day_over_a_clamped_match():
    """A clamped month matches two same-recurrence keys (the exact 0000-00-30
    and a clamped 0000-00-31), and mapping order must not decide which one an
    edit lands on: the exact-day anchor is the event the user is looking at."""
    month_with_30_days = jdatetime.date(1405, 7, 30)  # Mehr has 30 days
    events = {
        "0000-00-31": {"text": "monthly on the 31st", "recurrence": "monthly",
                       "remove_after_finish": False},
        "0000-00-30": {"text": "monthly on the 30th", "recurrence": "monthly",
                       "remove_after_finish": False},
    }
    assert event_io.target_key_for(events, month_with_30_days, "monthly") == "0000-00-30"
    assert event_io.target_key_for(
        dict(reversed(list(events.items()))), month_with_30_days, "monthly") == "0000-00-30"
    # Nothing of that recurrence on the date: a fresh key is derived.
    assert event_io.target_key_for({}, month_with_30_days, "monthly") == "0000-00-30"
    # A different recurrence keeps to its own anchor rule.
    assert event_io.target_key_for(events, month_with_30_days, "none") == "1405-07-30"


def test_events_for_date_priority_specific_then_yearly_then_monthly():
    jdate = jdatetime.date(1404, 5, 5)
    events = {
        "0000-05-05": {"text": "yearly", "recurrence": "yearly", "remove_after_finish": False},
        "0000-00-05": {"text": "monthly", "recurrence": "monthly", "remove_after_finish": False},
    }
    assert event_io.events_for_date(events, jdate)[0] == "0000-05-05"
    del events["0000-05-05"]
    assert event_io.events_for_date(events, jdate)[0] == "0000-00-05"
    del events["0000-00-05"]
    assert event_io.events_for_date(events, jdate) is None


def test_events_for_date_ignores_unparseable_keys():
    events = {"garbage": {"text": "x", "recurrence": "none", "remove_after_finish": False}}
    assert event_io.events_for_date(events, jdatetime.date(1404, 5, 5)) is None


# --- next occurrence ---

def test_next_occurrence_one_time_returns_stored_date_even_in_past():
    assert event_io.next_occurrence_jdate(
        "1400-01-01", today=jdatetime.date(1404, 1, 1)) == jdatetime.date(1400, 1, 1)


def test_next_occurrence_yearly_rolls_forward():
    today = jdatetime.date(1404, 5, 10)
    # Same year when not passed yet:
    assert event_io.next_occurrence_jdate("0000-05-20", today) == jdatetime.date(1404, 5, 20)
    # Next year when already passed:
    assert event_io.next_occurrence_jdate("0000-05-01", today) == jdatetime.date(1405, 5, 1)


def test_next_occurrence_yearly_today_counts_as_today():
    today = jdatetime.date(1404, 5, 5)
    assert event_io.next_occurrence_jdate("0000-05-05", today) == jdatetime.date(1404, 5, 5)


def test_next_occurrence_monthly_rolls_to_next_month():
    today = jdatetime.date(1404, 5, 10)
    assert event_io.next_occurrence_jdate("0000-00-20", today) == jdatetime.date(1404, 5, 20)
    assert event_io.next_occurrence_jdate("0000-00-05", today) == jdatetime.date(1404, 6, 5)


def test_next_occurrence_monthly_wraps_year():
    today = jdatetime.date(1404, 12, 15)
    assert event_io.next_occurrence_jdate("0000-00-05", today) == jdatetime.date(1405, 1, 5)


def test_next_occurrence_monthly_clamps_day_to_month_length():
    today = jdatetime.date(1404, 7, 1)  # target month 7 has 30 days; day 31 clamps to 30
    assert event_io.next_occurrence_jdate("0000-00-31", today) == jdatetime.date(1404, 7, 30)


def test_next_occurrence_yearly_clamps_esfand_30_into_non_leap_years():
    # From a non-leap year (1405, Esfand has 29 days), yearly Esfand 30 clamps
    # to Esfand 29 of that same year when not yet passed.
    today = jdatetime.date(1405, 12, 28)
    assert event_io.next_occurrence_jdate("0000-12-30", today) == jdatetime.date(1405, 12, 29)
    assert days_in_jalali_month(1405, 12) == 29
    # In a leap year (1403) the real 30th still wins.
    today = jdatetime.date(1403, 12, 28)
    assert event_io.next_occurrence_jdate("0000-12-30", today) == jdatetime.date(1403, 12, 30)


# --- ordering ---

def test_events_sorted_by_next_occurrence():
    events = {
        "0000-00-05": {"text": "monthly", "recurrence": "monthly", "remove_after_finish": False},   # 1404/06/05
        "0000-05-20": {"text": "yearly", "recurrence": "yearly", "remove_after_finish": False},     # 1404/05/20
        "1404-05-12": {"text": "soon", "recurrence": "none", "remove_after_finish": False},         # 1404/05/12
        "1400-01-01": {"text": "past", "recurrence": "none", "remove_after_finish": False},         # past: last group
        "broken-key": {"text": "bad", "recurrence": "none", "remove_after_finish": False},          # unparseable: very last
    }
    order = event_io.events_sorted_by_next_occurrence(events, today=jdatetime.date(1404, 5, 10))
    assert order[:3] == ["1404-05-12", "0000-05-20", "0000-00-05"]
    assert order[3] == "1400-01-01"
    assert order[-1] == "broken-key"


# --- expiry (auto-delete) ---

def test_clean_expired_keys_removes_only_past_one_time_auto_delete():
    today = jdatetime.date(1404, 5, 10)
    events = {
        "1404-05-01": {"text": "expired", "recurrence": "none", "remove_after_finish": True},
        "1404-05-10": {"text": "today, not yet expired", "recurrence": "none", "remove_after_finish": True},
        "1404-05-20": {"text": "future", "recurrence": "none", "remove_after_finish": True},
        "1404-05-02": {"text": "past but keep", "recurrence": "none", "remove_after_finish": False},
        "0000-05-01": {"text": "recurring never expires", "recurrence": "yearly", "remove_after_finish": False},
    }
    expired = event_io.clean_expired_keys(events, today)
    assert expired == ["1404-05-01"]


def test_clean_expired_keys_skips_unparseable():
    today = jdatetime.date(1404, 5, 10)
    events = {"bad-key": {"text": "x", "recurrence": "none", "remove_after_finish": True}}
    assert event_io.clean_expired_keys(events, today) == []


def test_clean_expired_keys_empty_store():
    assert event_io.clean_expired_keys({}, jdatetime.date(1404, 5, 10)) == []


def test_is_expired_one_time_is_the_rule_clean_expired_layers_the_flag_on():
    """The exported predicate carries only the expired-one-time verdict; the
    auto-delete flag is clean_expired_keys' own condition on top of it."""
    today = jdatetime.date(1404, 5, 10)
    events = {
        "1404-05-01": {"text": "past, unflagged", "recurrence": "none", "remove_after_finish": False},
        "1404-05-10": {"text": "today is not behind", "recurrence": "none", "remove_after_finish": True},
        "1404-05-20": {"text": "future", "recurrence": "none", "remove_after_finish": True},
        "0000-05-01": {"text": "recurring", "recurrence": "yearly", "remove_after_finish": False},
        "0000-00-02": {"text": "recurring", "recurrence": "monthly", "remove_after_finish": False},
        "bad-key": {"text": "x", "recurrence": "none", "remove_after_finish": True},
    }
    assert event_io.is_expired_one_time(events, "1404-05-01", today) is True
    assert event_io.is_expired_one_time(events, "1404-05-10", today) is False
    assert event_io.is_expired_one_time(events, "1404-05-20", today) is False
    assert event_io.is_expired_one_time(events, "0000-05-01", today) is False
    assert event_io.is_expired_one_time(events, "0000-00-02", today) is False
    assert event_io.is_expired_one_time(events, "bad-key", today) is False
    assert event_io.is_expired_one_time({}, "1404-05-01", today) is False


def test_is_expired_one_time_resolves_the_default_today():
    """An omitted ``today`` resolves like the sibling date calls do - the
    verdict answers, instead of the default reaching the comparison as
    None and raising."""
    real_today = jdatetime.date.today()
    past = (real_today - jdatetime.timedelta(days=3)).strftime("%Y-%m-%d")
    future = (real_today + jdatetime.timedelta(days=3)).strftime("%Y-%m-%d")
    events = {
        past: {"text": "past", "recurrence": "none", "remove_after_finish": False},
        future: {"text": "future", "recurrence": "none", "remove_after_finish": False},
    }
    assert event_io.is_expired_one_time(events, past) is True
    assert event_io.is_expired_one_time(events, future) is False


def test_is_expired_one_time_fails_closed_on_wildcard_month_key():
    """A concrete year with a wildcard month is not a one-time key shape
    (normalize_event_key keeps it out of the store); fed to the public rule
    directly it must fail closed, not raise inside next_occurrence_jdate."""
    today = jdatetime.date(1404, 5, 10)
    events = {"1404-00-05": {"text": "x", "recurrence": "none",
                             "remove_after_finish": False}}
    assert event_io.is_expired_one_time(events, "1404-00-05", today) is False
    assert event_io.is_expired_one_time(events, "1404-00-05") is False


# --- event-text preview for the themed cards ---

def test_truncate_preview_keeps_short_text_whole():
    short = "یادداشت کوتاه"
    assert event_io.truncate_preview(short) == short


def test_truncate_preview_cuts_long_text_with_ellipsis():
    """One preview form for every card quoting an entry: a hard cut at 40
    characters plus the ellipsis, never a mid-word fade or a second idiom."""
    long = "و" * 45
    assert event_io.truncate_preview(long) == "و" * 40 + "…"
    assert event_io.truncate_preview("و" * 40) == "و" * 40  # exactly at the limit fits


def test_truncate_preview_keeps_newlines_and_counts_across_them():
    """Event text comes from a QTextEdit, so it can carry hard breaks; the
    cap counts the whole text and the breaks survive into the preview, where
    the card's per-line anchoring renders them as its own lines."""
    multi = "یکی\nدو\nسه"
    assert event_io.truncate_preview(multi) == multi
    lines = ["خط اول بلند " * 3, "خط دوم بلند " * 3]
    joined = "\n".join(lines)
    cut = event_io.truncate_preview(joined)
    assert len(joined) > 40
    assert cut == joined[:40] + "…"


# --- the anchored display form ---

def test_anchored_pins_the_paragraph_right_to_left():
    """The first strong character would otherwise decide the line's base
    direction: «۲۰۲۶ plan» starts with digits and «Doctor» with Latin, and
    both must still read on the RTL surface they sit on."""
    for raw in ("Doctor", "۲۰۲۶ plan", "جلسه با تیم"):
        display = event_io.anchored(raw)
        assert display.startswith("\u200f")
        assert raw in display
        assert "\u200b" not in display  # no word-wrap aid mixed in


def test_anchored_suffix_follows_a_latin_run():
    """A line ending on a Latin strong character closes with LRM so a
    trailing neutral (punctuation) stays with the Latin run - «Ali?» keeps
    its mark on the word's right side - while a Persian line takes none."""
    assert event_io.anchored("جلسه با Ali?").endswith("Ali?\u200e")
    assert event_io.anchored("ادامه دارد").endswith("ادامه دارد")
    assert not event_io.anchored("۲۰۲۶").endswith("\u200e")  # digits never decide


def test_anchored_anchors_each_line():
    """A newline is a paragraph boundary for bidi too, so every line is
    judged on its own last strong character."""
    display = event_io.anchored("جلسه با Ali?\nادامه دارد")
    lines = display.split("\n")
    assert lines[0].endswith("Ali?\u200e")
    assert lines[1].endswith("ادامه دارد")
    assert all(line.startswith("\u200f") for line in lines)


def test_anchored_keeps_the_marks_out_of_the_length():
    """Anchoring is applied after truncation, so the marks never eat the
    preview's 40-character budget."""
    long = "و" * 45
    anchored = event_io.anchored(event_io.truncate_preview(long))
    assert anchored == "\u200f" + "و" * 40 + "…"


# --- ask-window revalidation ---

def test_ask_is_stale_verdicts():
    """The answer to an ask re-checks what it was shown: equal facts keep the
    ask valid; a re-wording, a vanished key, or an extra fact written beside
    the dialog's wait all stale it (the manager snapshots those as its whole
    store; the calendar as a date's key-to-text subjects)."""
    entry = {"text": "old", "recurrence": "none", "remove_after_finish": False}
    assert event_io.ask_is_stale({"1405-08-01": entry}, {"1405-08-01": entry}) is False
    reworded = dict(entry, text="new")
    assert event_io.ask_is_stale({"1405-08-01": reworded}, {"1405-08-01": entry}) is True
    assert event_io.ask_is_stale({}, {"1405-08-01": entry}) is True          # vanished
    assert event_io.ask_is_stale({"1405-08-01": entry, "1405-09-01": reworded},
                                 {"1405-08-01": entry}) is True               # a writer beside it


def test_ask_is_stale_subjects_form_matches_by_key_and_text():
    """The calendar's subject facts are key-to-text maps; order of collection
    must not matter, only the pairs."""
    shown = {"0000-05-05": "سالانه", "1404-05-05": "یک‌باره"}
    live = dict(reversed(list(shown.items())))
    assert event_io.ask_is_stale(live, shown) is False


# --- recurrence normalization ---

def test_normalize_recurrence():
    assert event_io.normalize_recurrence("none") == "none"
    assert event_io.normalize_recurrence("monthly") == "monthly"
    assert event_io.normalize_recurrence("yearly") == "yearly"
    assert event_io.normalize_recurrence("weekly") == "none"
    assert event_io.normalize_recurrence(None, legacy_yearly=True) == "yearly"
    assert event_io.normalize_recurrence("bogus", legacy_yearly=True) == "yearly"


# --- key parse memoisation ---

def test_parse_event_key_answers_a_repeated_key_from_the_cache():
    """The parse is pure, so the same key is parsed once and shared after.

    Identity is the pin: a cache hit hands back the very tuple the first ask
    produced, where a re-parse would build an equal-but-distinct one.
    """
    event_io._parse_event_key.cache_clear()
    first = event_io.parse_event_key("1404-05-05")
    assert event_io._parse_event_key.cache_info().misses == 1
    second = event_io.parse_event_key("1404-05-05")
    assert first is second
    assert event_io._parse_event_key.cache_info().hits == 1

    # Junk is cached too: the grid asks the same unparseable key repeatedly.
    assert event_io.parse_event_key("not-a-date") is None
    assert event_io.parse_event_key("not-a-date") is None
    info = event_io._parse_event_key.cache_info()
    assert (info.misses, info.hits) == (2, 2)
    # Anything not a string still parses through the string form, as before.
    assert event_io.parse_event_key(None) is None
    assert event_io.parse_event_key(14040505) is None


def test_the_parse_cache_is_bounded():
    """A long import may walk many keys; the cache must not grow without end."""
    event_io._parse_event_key.cache_clear()
    for index in range(event_io._PARSE_KEY_CACHE_SIZE + 50):
        key = "%04d-01-01" % (1300 + index)
        assert event_io.parse_event_key(key) == (1300 + index, 1, 1)
    info = event_io._parse_event_key.cache_info()
    assert info.maxsize == event_io._PARSE_KEY_CACHE_SIZE
    assert info.currsize == event_io._PARSE_KEY_CACHE_SIZE


def test_a_grid_fill_parses_each_key_once_per_fill(qtbot):
    """A 200-event month fill asks thousands of times, parses once per key.

    The fill scans every cell's date against every key, so each key is asked
    a few dozen times per fill; only the first ask is a parse. A second fill
    (same month, same store) parses nothing new.
    """
    from ui.windows.calendar_window import PersianCalendarWidget

    jdate = jdatetime.date(1404, 5, 1)
    events = {}
    for index in range(200):
        day = jdate + jdatetime.timedelta(days=index - 100)
        events[event_io.make_event_key(day)] = {
            "text": "event %d" % index,
            "recurrence": event_io.RECURRENCE_NONE,
            "remove_after_finish": False,
        }

    calendar = PersianCalendarWidget({}, events)
    qtbot.addWidget(calendar)
    event_io._parse_event_key.cache_clear()

    calendar.fill_calendar_grid()
    first = event_io._parse_event_key.cache_info()
    assert first.misses <= len(events) + 1
    assert first.hits > 1000

    calendar.fill_calendar_grid()
    second = event_io._parse_event_key.cache_info()
    assert second.misses == first.misses
