"""Tests for core.reminder_engine - the pure reminder semantics."""
import logging
from datetime import datetime, time, timedelta

import jdatetime
import pytest

from core import reminder_engine as engine
from utils.event_io import normalize_reminder

TODAY = jdatetime.date(1404, 7, 18)  # Mehr 18, 1404
NOON = datetime(2025, 10, 10, 12, 0, 0)

REMINDER = {"days_before": 0, "time": "09:00"}


def _entry(days, hhmm):
    return normalize_reminder({"days_before": days, "time": hhmm})


# --- fire-at -----------------------------------------------------------------

def test_fire_at_same_day():
    """A same-day reminder fires on the occurrence date at its clock."""
    key = "1404-07-18"
    fire = engine.reminder_fire_at(key, REMINDER, today=TODAY)
    assert fire == datetime(2025, 10, 10, 9, 0, 0)


def test_fire_at_lead_crosses_year_boundary():
    """A lead subtracting past Farvardin 1 reaches into the previous Jalali year."""
    key = "0000-01-03"  # yearly, Farvardin 3
    reminder = _entry(7, "09:00")
    # Occurrence 1405-01-03; minus 7 days lands on Esfand 25 of 1404 (its
    # non-leap Esfand has 29 days).
    fire = engine.reminder_fire_at(key, reminder, today=jdatetime.date(1404, 12, 25))
    assert fire.date() == jdatetime.date(1404, 12, 25).togregorian()


def test_fire_at_monthly_day_31_clamps():
    """A monthly day-31 occurrence clamps to the month's last day; the lead
    subtracts from the clamped date, not from the anchor."""
    key = "0000-00-31"
    reminder = _entry(2, "08:30")
    # Mehr 1404 has 30 days; occurrence is Mehr 30, minus 2 days = Mehr 28.
    fire = engine.reminder_fire_at(key, reminder, today=jdatetime.date(1404, 7, 1))
    assert fire.date() == jdatetime.date(1404, 7, 28).togregorian()
    assert (fire.hour, fire.minute) == (8, 30)


def test_fire_at_yearly_30_esfand_non_leap_clamps():
    """30 Esfand in a non-leap year clamps to the 29th; in a leap year it does not."""
    key = "0000-12-30"
    reminder = _entry(0, "10:00")
    non_leap = engine.reminder_fire_at(key, reminder, today=jdatetime.date(1404, 12, 1))
    assert non_leap.date() == jdatetime.date(1404, 12, 29).togregorian()
    leap = engine.reminder_fire_at(key, reminder, today=jdatetime.date(1403, 12, 1))
    assert leap.date() == jdatetime.date(1403, 12, 30).togregorian()


def test_fire_at_lead_from_jalali_min_year_subtracts_in_gregorian():
    """The store's minimum accepted date with a valid lead must not underflow
    jdatetime.MINYEAR; the lead subtracts in the Gregorian calendar instead."""
    key = "0001-01-01"
    reminder = _entry(1, "09:00")
    assert engine.reminder_fire_at(key, reminder, today=TODAY) == datetime(622, 3, 20, 9, 0)


def test_min_year_lead_does_not_abort_due_or_born_ack():
    """A min-year reminder must not raise out of the store-wide scans and drop
    the other reminders in the mapping."""
    today = jdatetime.date(1, 1, 1)
    now = datetime(622, 3, 20, 9, 5)
    events = {
        "0001-01-01": {"text": "a", "recurrence": "none",
                       "remove_after_finish": False,
                       "reminder": _entry(1, "09:00")},
        "0000-01-02": {"text": "b", "recurrence": "yearly",
                       "remove_after_finish": False,
                       "reminder": _entry(2, "09:00")},
    }
    due = engine.due_reminders(events, now, today=today)
    assert {row.key for row in due} == {"0001-01-01", "0000-01-02"}
    born = engine.newly_armed_past(
        {}, {key: entry["reminder"] for key, entry in events.items()},
        now, today=today)
    assert len(born) == 2


def test_fire_at_none_without_reminder_or_occurrence():
    assert engine.reminder_fire_at("1404-07-18", None, today=TODAY) is None
    assert engine.reminder_fire_at("garbage", REMINDER, today=TODAY) is None
    assert engine.reminder_fire_at("1404-07-18", {"days_before": 0}, today=TODAY) is None
    assert engine.reminder_fire_at("1404-07-18", {"days_before": True, "time": "09:00"},
                                   today=TODAY) is None


# --- the next future fire (occurrence stepping) --------------------------------

def test_next_future_fire_answers_the_current_round_when_its_fire_is_ahead():
    key = "0000-07-05"  # yearly, Mehr 5 - rolled to next year from today
    reminder = _entry(0, "09:00")
    stepped = engine.next_future_fire_at(key, reminder, NOON, today=TODAY)
    assert stepped == engine.reminder_fire_at(key, reminder, today=TODAY)


def test_next_future_fire_steps_a_past_round_to_the_next_year():
    """A yearly reminder edited on its occurrence day after the fire time
    passed: the walk lands on next year's occurrence, not the dead «past»."""
    key = "0000-07-18"  # yearly, Mehr 18 - today
    reminder = _entry(0, "09:00")
    stepped = engine.next_future_fire_at(key, reminder, NOON, today=TODAY)
    assert stepped.date() == jdatetime.date(1405, 7, 18).togregorian()
    assert (stepped.hour, stepped.minute) == (9, 0)


def test_next_future_fire_needs_two_steps_for_a_long_monthly_lead():
    """A 30-day lead on a monthly event, with the clock just past the
    current round's fire: the NEXT round's fire is today's own morning, so
    the honest answer is one more round - two occurrence steps."""
    key = "0000-00-01"  # monthly, day 1
    reminder = _entry(30, "09:00")
    today = jdatetime.date(1404, 9, 1)
    now = datetime.combine(today.togregorian(), time(10, 0))
    stepped = engine.next_future_fire_at(key, reminder, now, today=today)
    # Two steps land on Dey 1 of 1404, whose fire is Azar 1 + 30 days out.
    assert stepped == engine.reminder_fire_at(key, reminder,
                                              today=jdatetime.date(1404, 10, 2))


def test_next_future_fire_steps_through_the_year_boundary_clamp():
    """30 Esfand in a non-leap year clamps to the 29th; the day-after anchor
    rolls to Farvardin 1 and the next round clamps again in its own year."""
    key = "0000-12-30"  # yearly, Esfand 30
    reminder = _entry(0, "10:00")
    today = jdatetime.date(1404, 12, 29)  # the clamped occurrence, 1404 is non-leap
    now = datetime.combine(today.togregorian(), time(11, 0))
    stepped = engine.next_future_fire_at(key, reminder, now, today=today)
    assert stepped.date() == jdatetime.date(1405, 12, 29).togregorian()
    assert (stepped.hour, stepped.minute) == (10, 0)


def test_next_future_fire_stops_at_a_dead_one_time():
    """A past one-time event never advances: its stored date re-answers the
    same fire forever, so the walk stops instead of pretending a round."""
    key = "1403-05-05"
    assert engine.next_future_fire_at(key, _entry(0, "09:00"), NOON,
                                      today=TODAY) is None


def test_next_future_fire_gives_up_beyond_the_bound():
    """A clock far past every round the bound allows steps through returns
    no date at all - no hint beats a wrong date."""
    key = "0000-00-01"  # monthly, day 1
    reminder = _entry(30, "09:00")
    today = jdatetime.date(1404, 9, 1)
    now = datetime.combine(today.togregorian(), time(10, 0)) + timedelta(days=130)
    assert engine.next_future_fire_at(key, reminder, now, today=today) is None


def test_next_future_fire_none_without_reminder_or_occurrence():
    assert engine.next_future_fire_at("1404-07-18", None, NOON, today=TODAY) is None
    assert engine.next_future_fire_at("garbage", REMINDER, NOON, today=TODAY) is None


# --- due ---------------------------------------------------------------------

def _events(*keys, reminder=REMINDER):
    return {key: {"text": f"event {key}", "recurrence": "none",
                  "remove_after_finish": False,
                  **({"reminder": reminder} if reminder else {})} for key in keys}


def test_due_requires_fire_time_reached():
    events = _events("1404-07-18")
    before = NOON.replace(hour=8)  # the 09:00 fire time is still ahead
    assert engine.due_reminders(events, before, today=TODAY) == []
    due = engine.due_reminders(events, NOON, today=TODAY)
    assert len(due) == 1
    assert due[0].key == "1404-07-18"
    assert due[0].days_remaining == 0


def test_due_skips_occurrence_before_today():
    """A past one-time event's reminder never fires: the event is gone from
    the calendar's future, so it is not surfaced as late either."""
    events = _events("1403-05-05")
    assert engine.due_reminders(events, NOON, today=TODAY) == []


def test_due_acks_suppress_and_reappear_per_occurrence():
    events = _events("0000-05-05")  # yearly, Ordibehesht 5
    occurrence = jdatetime.date(1404, 5, 5)
    reminder_id = engine.ack_id("0000-05-05", occurrence, REMINDER)
    assert engine.due_reminders(events, NOON, [reminder_id], today=TODAY) == []
    # The NEXT year's occurrence is a fresh id and fires again.
    next_today = jdatetime.date(1405, 5, 1)
    now = NOON + timedelta(days=365)
    due = engine.due_reminders(events, now, [reminder_id], today=next_today)
    assert len(due) == 1
    assert due[0].ack_id != reminder_id


def test_due_days_remaining_counts_to_occurrence():
    """A 7-days-before reminder firing today still counts 7 days to the event."""
    key = "1404-07-25"
    events = _events(key, reminder=_entry(7, "09:00"))
    due = engine.due_reminders(events, datetime(2025, 10, 10, 10, 0), today=TODAY)
    assert len(due) == 1
    assert due[0].days_remaining == 7


def test_due_without_reminder_field_is_silent():
    events = {"1404-07-18": {"text": "plain", "recurrence": "none",
                             "remove_after_finish": False}}
    assert engine.due_reminders(events, NOON, today=TODAY) == []


# --- late flag / grace -------------------------------------------------------

def test_is_late_uses_grace():
    assert not engine.is_late(NOON - timedelta(minutes=1), NOON)
    assert not engine.is_late(NOON - engine.REMINDER_GRACE, NOON)
    assert engine.is_late(NOON - engine.REMINDER_GRACE - timedelta(seconds=1), NOON)


def test_fire_minute_passed_draws_the_editor_boundary():
    """K6: the editor's own verdict is minute-granular, not the grace. The
    current minute is firable whatever its seconds; any earlier minute is
    not, and the minute tick is what closes it."""
    assert not engine.fire_minute_passed(datetime(2025, 10, 10, 12, 0, 0), NOON)
    assert not engine.fire_minute_passed(datetime(2025, 10, 10, 12, 0, 59),
                                         NOON + timedelta(seconds=59))
    assert engine.fire_minute_passed(datetime(2025, 10, 10, 11, 59, 59), NOON)
    assert engine.fire_minute_passed(datetime(2025, 10, 10, 12, 0, 0),
                                     NOON + timedelta(minutes=1))
    assert not engine.fire_minute_passed(datetime(2025, 10, 10, 12, 1), NOON)
    assert not engine.fire_minute_passed(datetime(2025, 10, 10, 12, 2), NOON)


def test_within_grace_still_fires_normally():
    """A reminder created or saved inside the grace window is not born-acked
    and is due: the 'next minute' test event that lands a few seconds late
    shows a normal card, not a silent miss."""
    events = _events("1404-07-18", reminder=_entry(0, "11:58"))
    recent = engine.newly_armed_past({}, {"1404-07-18": _entry(0, "11:58")},
                                     NOON - timedelta(seconds=30), today=TODAY)
    assert recent == []
    assert len(engine.due_reminders(events, NOON - timedelta(seconds=30), today=TODAY)) == 1


def test_hint_predicate_is_superset_of_born_ack():
    """Wherever born-ack fires, the card row is due and the editor's past
    hint is showing - enforcement can never precede a visible warning."""
    key = "1404-07-18"
    reminder = {"days_before": 0, "time": "12:00"}  # fires at NOON
    events = _events(key, reminder=reminder)
    offsets = [timedelta(0), timedelta(minutes=1), engine.REMINDER_GRACE,
               engine.REMINDER_GRACE + timedelta(seconds=1),
               timedelta(hours=1), timedelta(days=1), timedelta(days=-1)]
    for offset in offsets:
        now = NOON + offset
        born = engine.newly_armed_past({}, {key: reminder}, now, today=TODAY)
        due_ids = {row.ack_id for row in engine.due_reminders(
            events, now, today=TODAY)}
        if born:
            assert engine.fire_minute_passed(NOON, now), \
                f"born-ack without recall hint at offset {offset}"
            assert engine.is_late(NOON, now)
            assert set(born) <= due_ids, \
                f"born-ack without a due card row at offset {offset}"


# --- ack ids -----------------------------------------------------------------

def test_ack_id_shape_and_parsing_roundtrip():
    occurrence = jdatetime.date(1404, 7, 18)
    value = engine.ack_id("1404-07-18", occurrence, REMINDER)
    assert value == "1404-07-18|1404-07-18|0|09:00"
    assert engine.parse_ack_id(value) == ("1404-07-18", occurrence, 0, "09:00")


def test_ack_id_rejects_empty_format_spec_occurrence():
    """The occurrence must survive stringification: an f-string would pass an
    empty format spec and render the whole date empty (jdatetime trap),
    merging every occurrence of a key into one id."""
    occurrence = jdatetime.date(1404, 7, 18)
    value = engine.ack_id("0000-05-05", occurrence, REMINDER)
    assert "|" + "" not in value.split("|")[1]  # occurrence part is never empty
    assert engine.parse_ack_id(value)[1] == occurrence


def test_ack_id_differs_per_occurrence_of_same_key():
    """Acknowledging a yearly event once must not suppress it forever."""
    first = engine.ack_id("0000-05-05", jdatetime.date(1404, 5, 5), REMINDER)
    second = engine.ack_id("0000-05-05", jdatetime.date(1405, 5, 5), REMINDER)
    assert first != second


def test_ack_id_differs_after_settings_change():
    """A reminder-time change is a different reminder: it re-fires."""
    occurrence = jdatetime.date(1404, 7, 18)
    base = engine.ack_id("1404-07-18", occurrence, REMINDER)
    moved = engine.ack_id("1404-07-18", occurrence, _entry(0, "18:00"))
    assert base != moved
    lead = engine.ack_id("1404-07-18", occurrence, _entry(1, "09:00"))
    assert base != lead


@pytest.mark.parametrize("value", [
    None,
    42,
    "1404-07-18|1404-07-18|0",          # three parts
    "1404-07-18|1404-07-18|0|09:00|extra",  # five parts
    "bad|1404-07-18|0|09:00",           # unparseable key
    "1404-07-18|1404-13-01|0|09:00",    # month 13
    "1404-07-18|1404-07-31|0|09:00",    # Mehr 31 does not exist
    "1404-07-18|1404-7-18|0|09:00",     # non-canonical date
    "1404-07-18|1404-07-18|31|09:00",   # days beyond the bound
    "1404-07-18|1404-07-18|-1|09:00",   # negative lead
    "1404-07-18|1404-07-18|+0|09:00",   # signed day spelling
    "1404-07-18|1404-07-18|00|09:00",   # zero-padded day spelling
    "1404-07-18|1404-07-18|0|24:00",    # hour 24
    "1404-07-18|1404-07-18|0|9:00",     # non-canonical clock
    "1404-07-18|1404-07-18|0|0900",     # missing colon
])
def test_parse_ack_id_rejects_malformed(value):
    assert engine.parse_ack_id(value) is None


# --- prune -------------------------------------------------------------------

def test_prune_drops_passed_occurrences_and_malformed(caplog):
    today = jdatetime.date(1404, 7, 18)
    live = engine.ack_id("0000-05-05", jdatetime.date(1404, 8, 5), REMINDER)
    passed = engine.ack_id("0000-05-05", jdatetime.date(1404, 5, 5), REMINDER)
    with caplog.at_level(logging.WARNING):
        pruned = engine.prune_ack_ids([live, passed, "garbage", None, 7], today=today)
    assert pruned == [live]
    assert any("malformed ack id" in r.message for r in caplog.records)


def test_prune_is_order_preserving():
    today = jdatetime.date(1404, 7, 18)
    ids = [engine.ack_id("0000-00-05", jdatetime.date(1404, 7, 20), REMINDER),
           engine.ack_id("0000-00-10", jdatetime.date(1404, 7, 25), _entry(0, "18:00"))]
    assert engine.prune_ack_ids(ids, today=today) == ids


# --- occurrence acked (the manager row's spent verdict) ------------------------

def test_occurrence_acked_answers_the_current_occurrences_id():
    key = "1404-07-18"
    entry = {"reminder": REMINDER}
    live_id = engine.ack_id(key, TODAY, REMINDER)
    assert not engine.occurrence_acked(key, entry, [], today=TODAY)
    assert engine.occurrence_acked(key, entry, [live_id], today=TODAY)


def test_occurrence_acked_re_lights_on_a_settings_edit_only():
    """The reminder settings ride the ack id: re-timing re-lights the row,
    while a text edit cannot - the id cannot see text."""
    key = "1404-07-18"
    entry = {"reminder": REMINDER}
    acked = [engine.ack_id(key, TODAY, REMINDER)]
    assert engine.occurrence_acked(key, {**entry, "text": "Renamed"}, acked,
                                   today=TODAY)
    moved = dict(entry, reminder={"days_before": 0, "time": "18:00"})
    assert not engine.occurrence_acked(key, moved, acked, today=TODAY)


def test_occurrence_acked_walks_a_recurring_event_to_its_next_round():
    """A spent verdict names ONE occurrence: last year's ack does not grey
    this year's round, because the occurrence the row reads has moved."""
    key = "0000-07-05"  # yearly, Mehr 5 - Mehr 5 of 1404 is behind TODAY
    entry = {"reminder": REMINDER}
    occurrence = engine.next_occurrence_jdate(key, today=TODAY)
    assert occurrence == jdatetime.date(1405, 7, 5)
    assert engine.occurrence_acked(key, entry, [engine.ack_id(key, occurrence, REMINDER)],
                                   today=TODAY)
    last_round = engine.ack_id(key, jdatetime.date(1404, 7, 5), REMINDER)
    assert not engine.occurrence_acked(key, entry, [last_round], today=TODAY)


def test_occurrence_acked_is_false_without_a_reminder_or_occurrence():
    """No reminder, a malformed one (the normalize guard) and an occurrence
    the calendar has already spent all read unacked."""
    assert not engine.occurrence_acked("1404-07-18", {}, [], today=TODAY)
    assert not engine.occurrence_acked("1404-07-18", {"reminder": {"days_before": 0}},
                                       [], today=TODAY)
    assert not engine.occurrence_acked("1404-07-01", {"reminder": REMINDER},
                                       [], today=TODAY)
    assert not engine.occurrence_acked("garbage", {"reminder": REMINDER}, [],
                                       today=TODAY)


# --- born-ack diff -----------------------------------------------------------

def test_newly_armed_past_acks_new_past_reminder():
    """Creating an event at 14:00 with a 09:00 reminder arms it silently."""
    ids = engine.newly_armed_past({}, {"1404-07-18": REMINDER},
                                  NOON, today=TODAY)
    assert ids == [engine.ack_id("1404-07-18", jdatetime.date(1404, 7, 18), REMINDER)]


def test_newly_armed_past_ignores_unchanged_text_side():
    """The snapshot holds reminders only: a text-only store change diffs to
    nothing and can never re-arm."""
    old = {"1404-07-18": REMINDER}
    assert engine.newly_armed_past(old, {"1404-07-18": REMINDER}, NOON, today=TODAY) == []


def test_newly_armed_past_rearms_on_settings_change():
    """Moving a dismissed reminder's time to a still-future clock re-arms it;
    moving it to an already-passed clock born-acks it."""
    old = {"1404-07-18": REMINDER}  # 09:00, dismissed
    moved = {"1404-07-18": _entry(0, "18:00")}
    assert engine.newly_armed_past(old, moved, NOON, today=TODAY) == []  # future: fires at 18:00
    earlier = {"1404-07-18": _entry(0, "08:00")}
    ids = engine.newly_armed_past(old, earlier, NOON, today=TODAY)
    assert ids == [engine.ack_id("1404-07-18", jdatetime.date(1404, 7, 18), _entry(0, "08:00"))]


def test_newly_armed_past_ignores_removed_and_future():
    old = {"1404-07-18": REMINDER, "0000-05-05": _entry(1, "09:00")}
    new = {"0000-05-05": None}  # one removed, one text edit on a recurring
    assert engine.newly_armed_past(old, new, NOON, today=TODAY) == []
    upcoming = {"0000-05-05": _entry(0, "09:00")}  # yearly, fires in 1405
    assert engine.newly_armed_past({}, upcoming, NOON, today=TODAY) == []


def test_newly_armed_past_within_grace_is_not_born_acked():
    """The grace keeps a just-passed fire time alive: the card is showing it
    (or about to), so the reminder still fires."""
    ids = engine.newly_armed_past({}, {"1404-07-18": _entry(0, "11:59")},
                                  NOON, today=TODAY)
    assert ids == []
    # A minute past the grace, the same reminder is born acknowledged.
    ids = engine.newly_armed_past({}, {"1404-07-18": _entry(0, "11:59")},
                                  NOON + timedelta(minutes=3), today=TODAY)
    assert len(ids) == 1


def test_reminder_map_reads_every_key():
    events = {
        "1404-07-18": {"text": "a", "recurrence": "none", "remove_after_finish": False,
                       "reminder": REMINDER},
        "1404-07-19": {"text": "b", "recurrence": "none", "remove_after_finish": False},
    }
    assert engine.reminder_map(events) == {"1404-07-18": REMINDER, "1404-07-19": None}


# --- daily chains («هر روز تا رویداد») ----------------------------------------

def _daily(days, hhmm):
    return normalize_reminder({"days_before": days, "time": hhmm, "daily": True})


def test_chain_days_walks_the_lead_down_to_the_event_day():
    assert engine.chain_days(_daily(3, "09:00")) == (3, 2, 1, 0)
    assert engine.chain_days(_daily(0, "09:00")) == (0,)


def test_a_plain_reminder_is_a_chain_of_one():
    """The non-daily shape is untouched: a chain of one reproduces the exact
    plain reminder - fire-at, ack id, due row - so pre-daily stores read
    identically."""
    assert engine.chain_days(_entry(7, "09:00")) == (7,)
    assert engine._day_reminder(_entry(7, "09:00"), 7) == _entry(7, "09:00")


def test_chain_days_is_empty_without_a_usable_lead():
    assert engine.chain_days(None) == ()
    assert engine.chain_days({"time": "09:00"}) == ()
    assert engine.chain_days({"days_before": 31, "time": "09:00"}) == ()


def test_a_daily_chain_fires_each_day_at_its_own_clock():
    """Every chain day is the plain fire-at asked with the day substituted:
    the occurrence and clamping semantics stay in the one owner."""
    key = "1404-07-20"
    today = jdatetime.date(1404, 7, 18)
    chain = engine.chain_days(_daily(2, "09:00"))
    fires = [engine.reminder_fire_at(
        key, engine._day_reminder(_daily(2, "09:00"), day), today=today)
        for day in chain]
    assert [f.date() for f in fires] == [
        jdatetime.date(1404, 7, 18).togregorian(),
        jdatetime.date(1404, 7, 19).togregorian(),
        jdatetime.date(1404, 7, 20).togregorian()]
    assert all((f.hour, f.minute) == (9, 0) for f in fires)


def test_a_chain_day_carries_its_own_contract_shaped_ack_id():
    """The chain day IS the ``days_before`` half of the id: no new format,
    and the ids differ per day so acking one never suppresses the next."""
    key = "1404-07-20"
    occurrence = jdatetime.date(1404, 7, 20)
    reminder = _daily(2, "09:00")
    ids = [engine.ack_id(key, occurrence, engine._day_reminder(reminder, day))
           for day in engine.chain_days(reminder)]
    assert ids == ["1404-07-20|1404-07-20|2|09:00",
                   "1404-07-20|1404-07-20|1|09:00",
                   "1404-07-20|1404-07-20|0|09:00"]
    for value in ids:
        assert engine.parse_ack_id(value) is not None


def test_due_expands_the_chain_one_row_per_due_day():
    """A daily lead-2 event two days out at NOON: day 2's fire (today 09:00)
    is due, day 1's (tomorrow 09:00) is still ahead."""
    key = "1404-07-20"
    events = _events(key, reminder=_daily(2, "09:00"))
    due = engine.due_reminders(events, NOON, today=TODAY)
    assert [row.ack_id for row in due] == ["1404-07-20|1404-07-20|2|09:00"]
    assert all(row.days_remaining == 2 for row in due)


def test_due_includes_an_overlapping_monthly_round():
    """A 30-day lead on a monthly day-1 event on Aban 1 at noon: this
    round's fire was a month ago and next round's fire was this morning, so
    both occurrences are due at once and carry their own ack ids."""
    today = jdatetime.date(1404, 8, 1)
    now = datetime.combine(today.togregorian(), time(12, 0))
    reminder = _entry(30, "09:00")
    events = _events("0000-00-01", reminder=reminder)
    due = engine.due_reminders(events, now, today=today)
    assert [row.occurrence for row in due] == [
        jdatetime.date(1404, 8, 1), jdatetime.date(1404, 9, 1)]
    assert [row.ack_id for row in due] == [
        "0000-00-01|1404-08-01|30|09:00",
        "0000-00-01|1404-09-01|30|09:00"]
    one = engine.due_reminders(events, now, [due[0].ack_id], today=today)
    assert [row.occurrence for row in one] == [jdatetime.date(1404, 9, 1)]


def test_newly_armed_past_born_acks_every_overlapping_round():
    today = jdatetime.date(1404, 8, 1)
    now = datetime.combine(today.togregorian(), time(12, 0))
    reminder = _entry(30, "09:00")
    born = engine.newly_armed_past({}, {"0000-00-01": reminder}, now,
                                   today=today)
    assert born == [
        "0000-00-01|1404-08-01|30|09:00",
        "0000-00-01|1404-09-01|30|09:00"]


def test_acking_a_chain_day_never_suppresses_the_next():
    """The point of the feature: yesterday's fire acked, today's still fires -
    each day's own id is the one thing that mutes it."""
    key = "1404-07-20"
    events = _events(key, reminder=_daily(2, "09:00"))
    day2 = "1404-07-20|1404-07-20|2|09:00"
    tomorrow = jdatetime.date(1404, 7, 19)
    noon = NOON + timedelta(days=1)
    # Unacked day 2 keeps its row beside day 1's; acked, only day 1 remains.
    two_rows = engine.due_reminders(events, noon, [], today=tomorrow)
    assert [row.ack_id for row in two_rows] == \
        ["1404-07-20|1404-07-20|2|09:00", "1404-07-20|1404-07-20|1|09:00"]
    one_row = engine.due_reminders(events, noon, [day2], today=tomorrow)
    assert [row.ack_id for row in one_row] == ["1404-07-20|1404-07-20|1|09:00"]
    assert one_row[0].days_remaining == 1


def test_the_whole_chain_walks_day_by_day_until_the_event():
    """Ack day 2, then day 1: the day of the event the final fire is the only
    row left, and after it is acked the chain is silent."""
    key = "1404-07-20"
    events = _events(key, reminder=_daily(2, "09:00"))
    acked = ["1404-07-20|1404-07-20|2|09:00", "1404-07-20|1404-07-20|1|09:00"]
    event_day = jdatetime.date(1404, 7, 20)
    noon = datetime.combine(event_day.togregorian(), time(12, 0))
    due = engine.due_reminders(events, noon, acked, today=event_day)
    assert [row.ack_id for row in due] == ["1404-07-20|1404-07-20|0|09:00"]
    assert engine.due_reminders(events, noon,
                                acked + ["1404-07-20|1404-07-20|0|09:00"],
                                today=event_day) == []


def test_a_daily_chain_skips_a_spent_occurrence_like_a_plain_reminder():
    events = _events("1403-05-05", reminder=_daily(2, "09:00"))
    assert engine.due_reminders(events, NOON, today=TODAY) == []


def test_next_future_fire_answers_the_next_chain_day():
    """Mid-chain the hint names the NEXT fire of the chain, not the stored
    lead's: day 2 fired this morning, day 1 fires tomorrow morning."""
    key = "1404-07-20"
    reminder = _daily(2, "09:00")
    stepped = engine.next_future_fire_at(key, reminder, NOON, today=TODAY)
    assert stepped.date() == jdatetime.date(1404, 7, 19).togregorian()
    assert (stepped.hour, stepped.minute) == (9, 0)


def test_next_future_fire_walks_a_spent_chain_to_the_next_round():
    """A yearly daily chain whose whole round fired today steps to NEXT
    year's round and answers that chain's earliest still-future fire."""
    key = "0000-07-18"  # yearly, Mehr 18 - today
    reminder = _daily(1, "09:00")
    stepped = engine.next_future_fire_at(key, reminder, NOON, today=TODAY)
    assert stepped.date() == jdatetime.date(1405, 7, 17).togregorian()
    assert (stepped.hour, stepped.minute) == (9, 0)


def test_next_future_fire_is_none_for_a_fully_spent_one_time_chain():
    key = "1404-07-18"  # one-time, today: both chain days fired by NOON
    reminder = _daily(1, "09:00")
    assert engine.next_future_fire_at(key, reminder, NOON, today=TODAY) is None


def test_next_future_fire_none_without_a_reminder_still_holds_for_chains():
    assert engine.next_future_fire_at("1404-07-20", None, NOON,
                                      today=TODAY) is None


def test_daily_chain_span_names_the_first_pending_fire_and_the_event_day():
    """The live span's two ends: a chain whose day-2 fire is behind the
    clock still runs from tomorrow's day-1 fire through the event day -
    only a prefix of a round can be spent, so the last pending fire is
    the occurrence day's own."""
    key = "1404-07-20"
    reminder = _daily(2, "09:00")
    span = engine.daily_chain_span(key, reminder, NOON, today=TODAY)
    assert span is not None
    assert span[0].date() == jdatetime.date(1404, 7, 19).togregorian()
    assert span[1].date() == jdatetime.date(1404, 7, 20).togregorian()
    for fire in span:
        assert (fire.hour, fire.minute) == (9, 0)


def test_daily_chain_span_start_is_the_next_future_fire():
    """The span's start and the one-fire walk answer the same first
    pending fire - the two functions share one round scan."""
    key = "1404-07-20"
    reminder = _daily(2, "09:00")
    span = engine.daily_chain_span(key, reminder, NOON, today=TODAY)
    stepped = engine.next_future_fire_at(key, reminder, NOON, today=TODAY)
    assert span[0] == stepped


def test_daily_chain_span_walks_a_spent_chain_to_the_next_round():
    """A yearly daily chain whose whole round fired today: both ends name
    NEXT year's chain - the occurrence-day end moves with the round, it
    is never this year's already-spent event day."""
    key = "0000-07-18"  # yearly, Mehr 18 - today
    reminder = _daily(1, "09:00")
    span = engine.daily_chain_span(key, reminder, NOON, today=TODAY)
    assert span is not None
    assert span[0].date() == jdatetime.date(1405, 7, 17).togregorian()
    assert span[1].date() == jdatetime.date(1405, 7, 18).togregorian()


def test_daily_chain_span_is_none_for_a_fully_spent_one_time_chain():
    key = "1404-07-18"  # one-time, today: both chain days fired by NOON
    reminder = _daily(1, "09:00")
    assert engine.daily_chain_span(key, reminder, NOON, today=TODAY) is None


def test_daily_chain_span_none_without_a_reminder():
    assert engine.daily_chain_span("1404-07-20", None, NOON, today=TODAY) is None
    assert engine.daily_chain_span("garbage", _daily(2, "09:00"), NOON,
                                   today=TODAY) is None


def test_occurrence_acked_for_a_chain_needs_every_day_acked():
    """K5: the round is the unit of the spent verdict. Acknowledging the
    fires that have already happened while later ones are still coming
    leaves the row lit - the manager chip must not grey mid-chain."""
    key = "1404-07-20"
    entry = {"reminder": _daily(2, "09:00")}
    tomorrow = jdatetime.date(1404, 7, 19)
    day2 = "1404-07-20|1404-07-20|2|09:00"
    day1 = "1404-07-20|1404-07-20|1|09:00"
    day0 = "1404-07-20|1404-07-20|0|09:00"
    assert not engine.occurrence_acked(key, entry, [], today=tomorrow)
    assert not engine.occurrence_acked(key, entry, [day2], today=tomorrow)
    assert not engine.occurrence_acked(key, entry, [day2, day1], today=tomorrow)
    assert engine.occurrence_acked(key, entry, [day2, day1, day0],
                                   today=tomorrow)


def test_occurrence_acked_chain_first_day_stays_lit_for_the_fires_ahead():
    """Acknowledging a chain's first fire cannot spend it: the days still
    ahead will each fire and be acknowledged in turn, so the row only greys
    after the last one."""
    key = "1404-07-20"
    entry = {"reminder": _daily(2, "09:00")}
    day2 = "1404-07-20|1404-07-20|2|09:00"
    day1 = "1404-07-20|1404-07-20|1|09:00"
    day0 = "1404-07-20|1404-07-20|0|09:00"
    assert not engine.occurrence_acked(key, entry, [], today=TODAY)
    assert not engine.occurrence_acked(key, entry, [day2], today=TODAY)
    assert engine.occurrence_acked(key, entry, [day2, day1, day0], today=TODAY)


def test_occurrence_acked_chain_last_day_needs_the_event_days_own_fire():
    """On the event day every earlier fire may be acknowledged and the row
    still reads lit until the day-0 fire - the chain's last - is
    acknowledged too."""
    key = "1404-07-20"
    entry = {"reminder": _daily(2, "09:00")}
    day2 = "1404-07-20|1404-07-20|2|09:00"
    day1 = "1404-07-20|1404-07-20|1|09:00"
    day0 = "1404-07-20|1404-07-20|0|09:00"
    event_day = jdatetime.date(1404, 7, 20)
    assert not engine.occurrence_acked(key, entry, [day2, day1],
                                       today=event_day)
    assert engine.occurrence_acked(key, entry, [day2, day1, day0],
                                   today=event_day)


def test_occurrence_acked_chain_next_round_rearms():
    """A recurring chain's spent verdict is per round: the next round's
    fires carry a new occurrence in their ids, so last round's acks leave
    the row lit again."""
    key = "0000-07-20"  # yearly
    reminder = _daily(2, "09:00")
    entry = {"reminder": reminder}
    first_round = jdatetime.date(1404, 7, 20)
    acked = [engine.ack_id(key, first_round, {**reminder, "days_before": lead})
             for lead in (2, 1, 0)]
    assert engine.occurrence_acked(key, entry, acked, today=first_round)
    assert not engine.occurrence_acked(key, entry, acked,
                                       today=jdatetime.date(1404, 7, 21))


def test_occurrence_acked_chain_born_acks_alone_stay_lit():
    """A chain imported mid-way has its already-fired days born
    acknowledged silently; the days still ahead are unacked, so the row
    stays lit until they fire and are acknowledged."""
    key = "1404-07-19"
    reminder = _daily(3, "09:00")
    born = engine.newly_armed_past({}, {key: reminder}, NOON, today=TODAY)
    assert born == ["1404-07-19|1404-07-19|3|09:00",
                    "1404-07-19|1404-07-19|2|09:00",
                    "1404-07-19|1404-07-19|1|09:00"]
    assert not engine.occurrence_acked(key, {"reminder": reminder}, born,
                                       today=TODAY)
    day0 = engine.ack_id(key, jdatetime.date(1404, 7, 19),
                         {**reminder, "days_before": 0})
    assert engine.occurrence_acked(key, {"reminder": reminder}, born + [day0],
                                   today=TODAY)


def test_occurrence_acked_a_retimed_chain_re_lights():
    """A clock edit rewrites every id of the round, so the old acks no
    longer name the chain's fires."""
    key = "1404-07-20"
    reminder = _daily(2, "09:00")
    occurrence = jdatetime.date(1404, 7, 20)
    old = [engine.ack_id(key, occurrence, {**reminder, "days_before": lead})
           for lead in (2, 1, 0)]
    assert engine.occurrence_acked(key, {"reminder": reminder}, old,
                                   today=occurrence)
    assert not engine.occurrence_acked(
        key, {"reminder": {**reminder, "time": "10:00"}}, old,
        today=occurrence)


def test_occurrence_acked_a_plain_reminder_spends_on_its_one_fire():
    """A plain reminder is a chain of one: another day's id can never spend
    it, and its own fire id does."""
    key = "1404-07-20"
    reminder = {"days_before": 2, "time": "09:00"}
    entry = {"reminder": reminder}
    occurrence = jdatetime.date(1404, 7, 20)
    other_days = [engine.ack_id(key, occurrence,
                                {**reminder, "days_before": lead})
                  for lead in (1, 0)]
    own = engine.ack_id(key, occurrence, reminder)
    assert not engine.occurrence_acked(key, entry, [], today=occurrence)
    assert not engine.occurrence_acked(key, entry, other_days,
                                       today=occurrence)
    assert engine.occurrence_acked(key, entry, [own], today=occurrence)


def test_occurrence_acked_a_same_day_daily_reads_the_plain_rule():
    """A «همان روز» daily chain is one day long and fires on the occurrence
    itself: the verdict is the occurrence's own fire id, exactly a plain
    same-day reminder's."""
    key = "1404-07-20"
    entry = {"reminder": _daily(0, "09:00")}
    fire_id = engine.ack_id(key, jdatetime.date(1404, 7, 20), _daily(0, "09:00"))
    assert not engine.occurrence_acked(key, entry, [], today=TODAY)
    assert engine.occurrence_acked(key, entry, [fire_id], today=TODAY)


def test_occurrence_acked_non_daily_stays_exact():
    assert not engine.occurrence_acked("1404-07-18", {"reminder": REMINDER},
                                       [], today=TODAY)
    assert engine.occurrence_acked("1404-07-18", {"reminder": REMINDER},
                                   [engine.ack_id("1404-07-18", TODAY, REMINDER)],
                                   today=TODAY)


def test_newly_armed_past_acks_only_the_chain_days_already_gone():
    """A daily reminder created mid-chain was late for PART of its chain:
    born-ack swallows the days already past beyond the grace, and the days
    still ahead fire on schedule - acking the whole chain here would mute
    the feature the user just asked for."""
    key = "1404-07-22"  # four days out
    reminder = _daily(3, "09:00")
    now = NOON + timedelta(days=2)  # 1404-07-20 12:00
    today = jdatetime.date(1404, 7, 20)
    ids = engine.newly_armed_past({}, {key: reminder}, now, today=today)
    # Days 3 (07-17 09:00) and 2 (07-18 09:00) are beyond the grace; day 1
    # fires tomorrow morning, day 0 on the event day.
    assert ids == ["1404-07-22|1404-07-22|3|09:00",
                   "1404-07-22|1404-07-22|2|09:00"]


def test_newly_armed_past_chain_first_day_acks_only_that_day():
    """A daily reminder created ON the chain's first fire day is late for
    exactly that one day: the other chain days are still ahead."""
    key = "1404-07-20"
    reminder = _daily(2, "09:00")
    ids = engine.newly_armed_past({}, {key: reminder}, NOON, today=TODAY)
    assert ids == ["1404-07-20|1404-07-20|2|09:00"]


def test_newly_armed_past_chain_within_grace_survives():
    """The chain's newest passed fire is still inside the grace: the card is
    showing it (or about to), so nothing is born-acked."""
    key = "1404-07-20"
    reminder = _daily(2, "09:00")
    now = NOON.replace(hour=9) + timedelta(minutes=1)  # 1 min past day 2's fire
    assert engine.newly_armed_past({}, {key: reminder}, now, today=TODAY) == []


# --- snooze --------------------------------------------------------------------

def test_snooze_until_relative_kinds():
    """The relative kinds step the clock forward by their own amount."""
    assert (engine.snooze_until(engine.SNOOZE_MINUTES_KIND, NOON, NOON)
            == NOON + timedelta(minutes=10))
    assert (engine.snooze_until(engine.SNOOZE_HOUR_KIND, NOON, NOON)
            == NOON + timedelta(hours=1))


def test_snooze_until_day_kind_lands_at_the_reminders_clock():
    """«فردا» is tomorrow at the row's own fire clock, not now's: a 09:00
    reminder snoozed at noon comes back the next 09:00."""
    fire_at = NOON.replace(hour=9)
    assert (engine.snooze_until(engine.SNOOZE_DAY_KIND, NOON, fire_at)
            == datetime(2025, 10, 11, 9, 0, 0))


def test_snooze_until_day_kind_crosses_midnight():
    """A late-evening snooze still lands on tomorrow's fire clock."""
    fire_at = NOON.replace(hour=9)
    now = NOON.replace(hour=23, minute=30)
    assert (engine.snooze_until(engine.SNOOZE_DAY_KIND, now, fire_at)
            == datetime(2025, 10, 11, 9, 0, 0))


def test_snooze_until_rejects_an_unknown_kind():
    with pytest.raises(ValueError):
        engine.snooze_until("week", NOON, NOON)


# --- the presentation fold (collapse_due) ------------------------------------------

def test_collapse_due_merges_a_backlog_of_chain_days_into_one_row():
    """The card's presentation fold: a chain day the app was closed
    through and today's fire due together become ONE CollapsedDue, whose
    ids name every due day (input order, earliest fire first), whose
    ``fire_at`` is the newest day's and whose ``days_remaining`` is the
    row's date-line count to the occurrence."""
    key = "1404-07-20"
    events = _events(key, reminder=_daily(2, "09:00"))
    tomorrow = jdatetime.date(1404, 7, 19)
    noon = NOON + timedelta(days=1)
    due = engine.due_reminders(events, noon, today=tomorrow)
    assert [row.ack_id for row in due] == \
        ["1404-07-20|1404-07-20|2|09:00", "1404-07-20|1404-07-20|1|09:00"]
    [collapsed] = engine.collapse_due(due)
    assert collapsed.key == key
    assert collapsed.occurrence == jdatetime.date(1404, 7, 20)
    assert collapsed.ids == ("1404-07-20|1404-07-20|2|09:00",
                             "1404-07-20|1404-07-20|1|09:00")
    # The newest due day's fire time; every chain day shares the clock.
    assert collapsed.fire_at == due[-1].fire_at
    assert collapsed.days_remaining == 1
    assert collapsed.text == due[0].text


def test_collapse_due_passes_a_plain_reminder_through_unchanged():
    """A plain reminder is a chain of one and collapses to itself: the
    single-row card is byte-for-byte the old presentation."""
    events = _events("1404-07-18")
    due = engine.due_reminders(events, NOON, today=TODAY)
    collapsed = engine.collapse_due(due)
    assert [item.ids[0] for item in collapsed] == \
        [row.ack_id for row in due]
    assert len(collapsed) == len(due) == 1
    assert collapsed[0].fire_at == due[0].fire_at
    assert collapsed[0].days_remaining == due[0].days_remaining


def test_collapse_due_keeps_two_events_apart():
    """The fold groups by (key, occurrence): two different events never
    merge, even when they share the occurrence date and clock."""
    events = _events("1404-07-18")          # one-time, fires today 09:00
    events.update(_events("0000-07-18"))    # yearly, fires today 09:00 too
    due = engine.due_reminders(events, NOON, today=TODAY)
    assert len(due) == 2
    collapsed = engine.collapse_due(due)
    assert len(collapsed) == 2
    assert {item.key for item in collapsed} == {"1404-07-18", "0000-07-18"}


def test_prune_snoozes_drops_arrived_entries():
    """An entry whose resurface time has arrived no longer holds its row
    back, so the prune drops it - the way the ack prune drops a passed
    occurrence."""
    future = NOON + timedelta(minutes=30)
    arrived = NOON - timedelta(minutes=1)
    kept = engine.prune_snoozes({"k|o|0|09:00": future,
                                 "k|p|0|09:00": arrived}, NOON)
    assert kept == {"k|o|0|09:00": future}
    assert engine.prune_snoozes({}, NOON) == {}


def test_due_reminders_withholds_a_snoozed_row():
    """A snoozed row is out of the due set while its resurface time is
    ahead of the clock and back the moment it is not - the row's own fire
    time never moved."""
    events = _events("1404-07-18")
    ack = engine.ack_id("1404-07-18", TODAY, REMINDER)
    assert [row.ack_id for row in
            engine.due_reminders(events, NOON, today=TODAY)] == [ack]
    snoozed = {ack: NOON + timedelta(minutes=10)}
    assert engine.due_reminders(events, NOON, snoozed=snoozed, today=TODAY) == []
    now = NOON + timedelta(minutes=11)  # the resurface time has arrived
    due = engine.due_reminders(events, now, snoozed=snoozed, today=TODAY)
    assert [row.ack_id for row in due] == [ack]


# --- honest snooze near the event day --------------------------------------------

def test_allowed_snooze_kinds_on_the_event_day_afternoon():
    """On the event day at noon the relative kinds still land before
    midnight; «فردا» would land past the occurrence and is gone."""
    fire_at = NOON.replace(hour=9)
    assert engine.allowed_snooze_kinds(TODAY, fire_at, NOON) == (
        engine.SNOOZE_MINUTES_KIND, engine.SNOOZE_HOUR_KIND)


def test_allowed_snooze_kinds_narrow_toward_midnight():
    """23:49 keeps the ten minutes (lands 23:59); 23:50 crosses midnight
    and nothing may defer any more."""
    fire_at = NOON.replace(hour=9)
    assert engine.allowed_snooze_kinds(
        TODAY, fire_at, NOON.replace(hour=23, minute=49)) == (
        engine.SNOOZE_MINUTES_KIND,)
    assert engine.allowed_snooze_kinds(
        TODAY, fire_at, NOON.replace(hour=23, minute=50)) == ()


def test_allowed_snooze_kinds_on_the_day_before():
    """A day before the event all three still hold: a «فردا» landing on
    the event day at the reminder's own clock is still on time."""
    occurrence = TODAY + timedelta(days=1)
    assert engine.allowed_snooze_kinds(occurrence, NOON, NOON) == (
        engine.SNOOZE_MINUTES_KIND, engine.SNOOZE_HOUR_KIND,
        engine.SNOOZE_DAY_KIND)
    assert engine.allowed_snooze_kinds(
        occurrence, NOON, NOON.replace(hour=23, minute=55)) == engine.SNOOZE_KINDS


def test_allowed_snooze_kinds_far_from_the_event():
    """A lead-7 row may defer «فردا» - it lands long before the event."""
    fire_at = NOON.replace(hour=9)
    assert engine.allowed_snooze_kinds(
        TODAY + timedelta(days=7), fire_at, NOON) == engine.SNOOZE_KINDS


# --- the custom ask's target rules ------------------------------------------------

def test_snooze_target_for_clock_resolves_today_while_ahead():
    """A clock still ahead of now lands today; the resolved target is
    strictly in the future, so a resurface equal to now is never 'honest'."""
    assert (engine.snooze_target_for_clock("12:30", NOON)
            == datetime(2025, 10, 10, 12, 30))
    assert engine.snooze_target_for_clock("12:00", NOON) == datetime(
        2025, 10, 11, 12, 0)  # not ahead today, so tomorrow
    assert engine.snooze_target_for_clock("11:59", NOON) == datetime(
        2025, 10, 11, 11, 59)


def test_snooze_target_for_clock_rejects_a_torn_clock():
    for clock in (None, "", "12", "12:60", "24:00", "ab:cd", "12:00:00"):
        assert engine.snooze_target_for_clock(clock, NOON) is None


def test_snooze_target_allowed_is_ahead_and_on_or_before_the_event_day():
    """One honesty rule for a kind and a custom clock alike: the target must
    still be ahead of now (an arrived one is already due) and land on or
    before the occurrence's own date, or the row could never come back."""
    assert engine.snooze_target_allowed(
        TODAY, NOON + timedelta(minutes=1), NOON)
    assert engine.snooze_target_allowed(
        TODAY, datetime(2025, 10, 10, 23, 59), NOON)
    assert not engine.snooze_target_allowed(
        TODAY, datetime(2025, 10, 11, 0, 1), NOON)  # past the event day
    assert not engine.snooze_target_allowed(TODAY, NOON, NOON)  # already due
    assert not engine.snooze_target_allowed(
        TODAY, NOON - timedelta(minutes=1), NOON)


def test_custom_snooze_available_keeps_todays_last_clock():
    """The custom row has a target while today still has a minute ahead of
    now; at 23:59 only tomorrow would remain, which the event day forbids."""
    assert engine.custom_snooze_available(TODAY, NOON)
    assert engine.custom_snooze_available(
        TODAY, NOON.replace(hour=23, minute=58))
    assert not engine.custom_snooze_available(
        TODAY, NOON.replace(hour=23, minute=59))
    # A day before the event, tomorrow's clocks are still honest.
    assert engine.custom_snooze_available(
        TODAY + timedelta(days=1), NOON.replace(hour=23, minute=59))
