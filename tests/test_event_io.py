import json
import logging
import unicodedata

import jdatetime
import pytest

from config import APP_CONFIG
from utils import event_io


@pytest.fixture
def store_path(tmp_path, monkeypatch):
    p = tmp_path / "user_events.json"
    monkeypatch.setattr(APP_CONFIG, "USER_EVENTS_FILE_PATH", p)
    return p


def test_load_missing_file_returns_empty(store_path):
    assert event_io.load_user_events() == {}


def test_save_load_roundtrip(store_path):
    events = {
        "0000-03-21": {"text": "Nowruz", "recurrence": "yearly", "remove_after_finish": False},
        "1405-05-05": {"text": "one-off", "recurrence": "none", "remove_after_finish": True},
    }
    assert event_io.save_user_events(events)
    assert event_io.load_user_events() == events


def test_save_writes_versioned_store(store_path):
    events = {"1405-05-05": {"text": "one-off", "recurrence": "none", "remove_after_finish": True}}
    assert event_io.save_user_events(events)
    raw = json.loads(store_path.read_text(encoding="utf-8"))
    assert raw["version"] == event_io.EVENTS_STORE_VERSION
    assert raw["events"] == events


def test_load_v1_store_auto_migrates_yearly_flag(store_path):
    """A legacy bare-mapping store loads fine and is rewritten as v2 on save."""
    store_path.write_text(json.dumps({
        "0000-03-21": {"text": "Nowruz", "yearly": True, "remove_after_finish": False},
        "1405-05-05": "plain one-off",
    }), encoding="utf-8")
    events = event_io.load_user_events()
    assert events["0000-03-21"] == {"text": "Nowruz", "recurrence": "yearly", "remove_after_finish": False}
    assert events["1405-05-05"] == {"text": "plain one-off", "recurrence": "none", "remove_after_finish": False}
    # Next save upgrades the on-disk format to the versioned envelope.
    assert event_io.save_user_events(events)
    raw = json.loads(store_path.read_text(encoding="utf-8"))
    assert raw["version"] == event_io.EVENTS_STORE_VERSION


def test_recurring_events_never_auto_delete():
    entry, _dropped = event_io.normalize_event_entry(
        {"text": "anniversary", "yearly": True, "remove_after_finish": True})
    assert entry["recurrence"] == "yearly"
    assert entry["remove_after_finish"] is False


def test_load_corrupt_file_returns_empty(store_path, caplog):
    store_path.write_text("{bad json", encoding="utf-8")
    with caplog.at_level(logging.ERROR):
        assert event_io.load_user_events() == {}
    assert any("unreadable" in r.message for r in caplog.records)


def test_load_invalid_utf8_returns_empty(store_path, caplog):
    """An unreadable encoding is treated like any other unreadable store, so the
    app starts with an empty set instead of failing to launch."""
    store_path.write_bytes(b"\xff\xfe{")
    with caplog.at_level(logging.ERROR):
        assert event_io.load_user_events() == {}
    assert event_io.last_load_trusted() is False


def test_load_skips_malformed_entries_and_migrates_strings(store_path):
    store_path.write_text(json.dumps({
        "1403-01-01": {"text": "ok"},
        "broken": {"no_text": True},
        "junk": 42,
    }), encoding="utf-8")
    events = event_io.load_user_events()
    # 'broken'/'junk' fail entry validation; a key that is not a valid event
    # date (e.g. 'legacy') is rejected too - it used to survive into the
    # store as an event the calendar could never display.
    assert set(events) == {"1403-01-01"}
    assert events["1403-01-01"] == {"text": "ok", "recurrence": "none", "remove_after_finish": False}


def test_load_normalizes_legacy_slash_keys(store_path):
    """Legacy '1403/07/07' keys normalize to the canonical dash form."""
    store_path.write_text(json.dumps({"1403/07/07": {"text": "from legacy"}}), encoding="utf-8")
    events = event_io.load_user_events()
    assert set(events) == {"1403-07-07"}
    # And the normalized event is actually visible to the calendar:
    assert event_io.key_matches_date("1403-07-07", jdatetime.date(1403, 7, 7))


def test_load_rekeys_legacy_yearly_flag_to_wildcard_key(store_path):
    """A v1 'yearly' entry on a specific date becomes a real yearly key.

    Matching runs on the key, expiry on the entry; when the two disagreed,
    a 'yearly' birthday on 1400-01-01 only ever fired in 1400.
    """
    store_path.write_text(json.dumps({"1400-01-01": {"text": "birthday", "yearly": True}}), encoding="utf-8")
    events = event_io.load_user_events()
    assert set(events) == {"0000-01-01"}
    assert events["0000-01-01"]["recurrence"] == "yearly"
    assert event_io.key_matches_date("0000-01-01", jdatetime.date(1407, 1, 1))


def test_key_matches_date_clamps_monthly_day_31_to_shorter_months():
    """EVT-3: matching must agree with next_occurrence_jdate's clamping.

    A monthly event anchored on day 31 used to match by exact day only, so
    the calendar never showed it in 30- or 29-day months even though the
    next-occurrence calculation resolved it there.
    """
    key = event_io.make_event_key(jdatetime.date(1404, 1, 31), event_io.RECURRENCE_MONTHLY)
    assert key == "0000-00-31"
    # Mordad (5) has 31 days: exact match.
    assert event_io.key_matches_date(key, jdatetime.date(1404, 5, 31))
    # Mehr (7) has 30 days: the event fires on the clamped last day.
    assert event_io.key_matches_date(key, jdatetime.date(1404, 7, 30))
    assert not event_io.key_matches_date(key, jdatetime.date(1404, 7, 29))
    # Esfand in a non-leap year has 29 days.
    assert event_io.key_matches_date(key, jdatetime.date(1404, 12, 29))


def test_key_matches_date_clamps_yearly_30_esfand():
    """EVT-3: yearly 30 Esfand fires on 29 Esfand in non-leap years only."""
    key = event_io.make_event_key(jdatetime.date(1403, 12, 30), event_io.RECURRENCE_YEARLY)
    assert key == "0000-12-30"
    assert event_io.key_matches_date(key, jdatetime.date(1403, 12, 30))   # 1403: leap
    # 1404 is not leap, so 1404-12-30 cannot even be constructed; the event
    # fires on the clamped last day instead.
    assert event_io.key_matches_date(key, jdatetime.date(1404, 12, 29))   # clamped
    assert not event_io.key_matches_date(key, jdatetime.date(1404, 12, 28))


def test_key_matches_date_never_clamps_one_time_events():
    """One-time keys are real dates: they must stay exact."""
    key = "1403-12-30"  # a real leap-year date
    assert event_io.key_matches_date(key, jdatetime.date(1403, 12, 30))
    # And it does NOT clamp: a one-time event anchored to leap-30-Esfand
    # never fires in a non-leap year (29 Esfand is not its day).
    assert not event_io.key_matches_date(key, jdatetime.date(1403, 12, 29))
    assert not event_io.key_matches_date(key, jdatetime.date(1404, 12, 29))


def test_next_occurrence_and_matching_agree_on_clamped_days():
    """The Event Manager badge path and the calendar path must agree."""
    key = "0000-00-31"
    today = jdatetime.date(1404, 8, 1)
    next_date = event_io.next_occurrence_jdate(key, today)
    assert next_date == jdatetime.date(1404, 8, 30)
    assert event_io.key_matches_date(key, next_date)


def test_normalize_rejects_empty_text():
    assert event_io.normalize_event_entry({"text": "   "})[0] is None
    assert event_io.normalize_event_entry(42)[0] is None
    assert event_io.normalize_event_entry("ok")[0] is not None


@pytest.mark.parametrize("value", ["", "   ", "\n\t"])
def test_normalize_rejects_a_blank_legacy_string(value):
    """The oldest store form is a bare string; a blank one is not an event and
    used to load as an unnamed event with an empty title."""
    assert event_io.normalize_event_entry(value)[0] is None


def test_normalize_trims_a_legacy_string():
    assert event_io.normalize_event_entry("  یادداشت  ")[0]["text"] == "یادداشت"


def test_normalize_coerces_unknown_recurrence_to_none():
    entry, _dropped = event_io.normalize_event_entry({"text": "x", "recurrence": "weekly"})
    assert entry["recurrence"] == "none"


def test_normalize_rekeys_yearly_key_on_monthly_entry():
    """Symmetric reconciliation: the key's recurrence loses to the entry's.

    A yearly key (0000-01-01) carrying a monthly entry used to stay yearly
    because only the specific-key direction was reconciled; matching (key)
    and expiry (entry) could therefore disagree forever.
    """
    events, skipped, _dropped = event_io.normalize_events_mapping({
        "0000-01-01": {"text": "rent day", "recurrence": "monthly",
                       "remove_after_finish": False},
    })
    assert skipped == 0
    assert set(events) == {"0000-00-01"}
    assert events["0000-00-01"]["recurrence"] == "monthly"
    assert event_io.key_matches_date("0000-00-01", jdatetime.date(1407, 3, 1))
    assert not event_io.key_matches_date("0000-00-01", jdatetime.date(1407, 3, 2))


def test_normalize_reflags_yearly_entry_on_monthly_key():
    """A monthly key carries no month, so a yearly entry cannot be re-keyed
    from it - the entry is re-flagged to the key's recurrence instead."""
    events, skipped, _dropped = event_io.normalize_events_mapping({
        "0000-00-05": {"text": "anniversary", "recurrence": "yearly",
                       "remove_after_finish": False},
    })
    assert skipped == 0
    assert set(events) == {"0000-00-05"}  # key untouched (no month to anchor)
    entry = events["0000-00-05"]
    assert entry["recurrence"] == "monthly"
    assert entry["remove_after_finish"] is False


def test_normalize_reflags_recurring_key_on_one_time_entry():
    """A wildcard key can never become a one-time key (no year to anchor to),
    so the ENTRY is re-flagged to the key's recurrence instead - key and
    entry must agree in whichever direction is encodable."""
    events, skipped, _dropped = event_io.normalize_events_mapping({
        "0000-07-07": {"text": "legacy", "recurrence": "none",
                       "remove_after_finish": True},
    })
    assert skipped == 0
    assert set(events) == {"0000-07-07"}  # key untouched
    entry = events["0000-07-07"]
    assert entry["recurrence"] == "yearly"
    assert entry["remove_after_finish"] is False  # recurring never auto-deletes


def test_normalize_agreeing_key_and_entry_stay_untouched():
    events, skipped, _dropped = event_io.normalize_events_mapping({
        "1405-03-01": {"text": "one-shot", "recurrence": "none",
                       "remove_after_finish": True},
        "0000-01-01": {"text": "nowruz", "recurrence": "yearly",
                       "remove_after_finish": False},
    })
    assert skipped == 0
    assert set(events) == {"1405-03-01", "0000-01-01"}
    assert events["1405-03-01"]["recurrence"] == "none"
    assert events["0000-01-01"]["recurrence"] == "yearly"


def test_save_failure_reports_false(store_path, monkeypatch):
    import os

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken_replace)
    assert event_io.save_user_events({"k": {"text": "x"}}) is False


def test_export_import_roundtrip(tmp_path):
    events = {"1403-05-05": {"text": "meeting", "recurrence": "none", "remove_after_finish": True}}
    out = tmp_path / "export.json"
    assert event_io.export_events_to_file(events, out)
    imported, skipped, _dropped = event_io.import_events_from_file(out)
    assert imported == events
    assert skipped == 0


def test_import_counts_malformed_entries(tmp_path):
    p = tmp_path / "import.json"
    p.write_text(json.dumps({
        "a": {"text": "x"},       # key 'a' is not a valid event date -> skipped
        "b": 123,                  # malformed entry -> skipped
        "c": None,                 # malformed entry -> skipped
    }), encoding="utf-8")
    result = event_io.import_events_from_file(p)
    assert result is not None
    imported, skipped, _dropped = result
    assert imported == {}
    assert skipped == 3


def test_import_unreadable_or_invalid_root_returns_none(tmp_path):
    assert event_io.import_events_from_file(tmp_path / "missing.json") is None
    p = tmp_path / "list.json"
    p.write_text("[1, 2]", encoding="utf-8")
    assert event_io.import_events_from_file(p) is None


def test_save_empty_allowed_after_trusted_empty_load(store_path):
    assert event_io.load_user_events() == {}
    assert event_io.save_user_events({}) is True


def test_save_empty_refused_after_unreadable_load(store_path, caplog):
    store_path.write_text("{bad json", encoding="utf-8")
    with caplog.at_level(logging.CRITICAL):
        assert event_io.load_user_events() == {}
        assert event_io.save_user_events({}) is False
    assert any("Refusing to persist" in r.message for r in caplog.records)
    assert store_path.read_text(encoding="utf-8") == "{bad json"


def test_save_empty_refused_after_foreign_format_load(store_path):
    # A v2 envelope whose payload yields zero trusted events must not be
    # bulldozed with an empty save.
    store_path.write_text(json.dumps({"version": 2, "events": [1, 2]}), encoding="utf-8")
    assert event_io.load_user_events() == {}
    assert event_io.save_user_events({}) is False
    assert json.loads(store_path.read_text(encoding="utf-8"))["version"] == 2


def test_save_nonempty_allowed_even_after_untrusted_load(store_path):
    store_path.write_text("{bad json", encoding="utf-8")
    event_io.load_user_events()
    key = "1405-01-01"
    assert event_io.save_user_events({key: {"text": "x", "recurrence": "none", "remove_after_finish": False}}) is True
    assert event_io.load_user_events()[key]["text"] == "x"


def test_successful_save_heals_trust_flag(store_path):
    """EVT-1: the untrusted-load protection must not stick forever.

    corrupt -> load (untrusted) -> save (heals) -> delete the last event ->
    the resulting EMPTY save must be allowed; previously the stale flag
    refused it forever.
    """
    store_path.write_text("{bad json", encoding="utf-8")
    assert event_io.load_user_events() == {}
    assert event_io.last_load_trusted() is False
    key = "1405-01-01"
    assert event_io.save_user_events({key: {"text": "x", "recurrence": "none", "remove_after_finish": False}})
    assert event_io.last_load_trusted() is True
    # User deletes the last event -> empty store -> must persist now.
    assert event_io.save_user_events({}) is True
    assert event_io.load_user_events() == {}


def test_failed_load_then_successful_reload_allows_empty_save(store_path):
    """GPT's second EVT-1 scenario: a clean reload clears the flag too."""
    store_path.write_text("{bad json", encoding="utf-8")
    assert event_io.load_user_events() == {}
    assert event_io.last_load_trusted() is False
    store_path.unlink()  # back to the clean missing-file state
    assert event_io.load_user_events() == {}
    assert event_io.last_load_trusted() is True
    assert event_io.save_user_events({}) is True


# --- Import reconciliation (EVT-5) ---------------------------------------------


def _entry(text, recurrence="none", remove_after_finish=False):
    return {"text": text, "recurrence": recurrence, "remove_after_finish": remove_after_finish}


def test_keys_share_visible_date_matrix():
    share = event_io.keys_share_visible_date
    # Identical keys always share (trivially).
    assert share("1405-08-01", "1405-08-01") is True
    assert share("0000-08-01", "0000-08-01") is True
    # The reported scenario: one-time 1405-08-01 vs yearly 0000-08-01.
    assert share("1405-08-01", "0000-08-01") is True
    assert share("0000-08-01", "1405-08-01") is True
    # One-time vs yearly on different days/months: never.
    assert share("1405-08-01", "0000-08-02") is False
    assert share("1405-08-01", "0000-09-01") is False
    # One-time vs monthly on the same day-of-month.
    assert share("1405-08-01", "0000-00-01") is True
    assert share("1405-08-01", "0000-00-02") is False
    # Two different one-time keys are two different real dates: never.
    assert share("1405-08-01", "1405-08-02") is False
    assert share("1405-08-01", "1406-08-01") is False
    # Yearly vs yearly: same month/day only (day 1 never clamps).
    assert share("0000-08-01", "0000-09-01") is False
    assert share("0000-08-01", "0000-08-15") is False
    # Monthly day 31 vs monthly day 30: BOTH clamp onto 30-day and 29-day
    # months' last day, so they share dates (e.g. every month 7-12).
    assert share("0000-00-31", "0000-00-30") is True
    # Yearly Esfand 30 clamps onto Esfand 29 in non-leap years: shares with
    # monthly day 29 (and with yearly Esfand 29).
    assert share("0000-12-30", "0000-00-29") is True
    assert share("0000-12-30", "0000-12-29") is True


def test_dedupe_events_by_visible_date_keeps_other_text_same_date_entries():
    """The fold folds same-event duplicates only; a shared visible date alone
    claims nothing. A one-time and a yearly entry whose texts differ are
    independent events - the store legally holds one per recurrence mode per
    date - so the fold must not collapse them (or lose one to file order)."""
    events = dict([
        ("1405-08-01", _entry("test")),
        ("0000-08-01", _entry("Himeta's Birthday", "yearly")),  # same day as above
        ("1405-09-10", _entry("unrelated")),                     # other day
        ("0000-00-01", _entry("monthly ticker", "monthly")),     # fires on the same day 01 too
    ])
    deduped, replaced = event_io.dedupe_events_by_visible_date(events)
    assert deduped == events
    assert replaced == 0


def test_dedupe_events_by_visible_date_folds_same_event_duplicates():
    """Same-event duplicates do fold: the same words under another key shape
    on a shared visible date are one event's representation upgrade, and the
    later entry wins. Entries on other dates never compete, whatever their
    text."""
    events = dict([
        ("1405-08-01", _entry("first wording")),
        ("0000-08-01", _entry("first wording", "yearly")),  # same words, same slot: folds the one-timer
        ("1405-09-10", _entry("unrelated")),                # other day, other words: untouched
        ("1406-09-01", _entry("first wording")),            # other DATE, same words: independent
    ])
    deduped, replaced = event_io.dedupe_events_by_visible_date(events)
    assert deduped == {"0000-08-01": _entry("first wording", "yearly"),
                       "1405-09-10": _entry("unrelated"),
                       "1406-09-01": _entry("first wording")}
    assert replaced == 1


def test_entries_claim_the_same_event_matrix():
    """The one-event definition every importer answer is built on: a shared
    visible date AND (the same canonical key OR the same text). Different
    words on one day, or the same words on different days, are strangers."""
    share = event_io.entries_claim_the_same_event
    # Same key: one store slot, whatever the words (dict.update's last write).
    assert share("1405-08-01", _entry("a"), "1405-08-01", _entry("b"))
    # Same words under another key shape on the shared date: one event's
    # representation upgrade (yearly key over the one-time store shape).
    assert share("1405-08-01", _entry("same words"),
                 "0000-08-01", _entry("same words", "yearly"))
    # Same words on a different visible date: independent events.
    assert not share("1405-08-01", _entry("same words"),
                     "1406-08-01", _entry("same words"))
    # Different words on the shared date: independent events (the store holds
    # one event per recurrence mode per date; these two are two of them).
    assert not share("1405-08-01", _entry("test"),
                     "0000-08-01", _entry("Himeta's Birthday", "yearly"))
    # The monthly wildcard shares day 01 the same way the calendar shows it.
    assert not share("1405-08-01", _entry("one-time"),
                     "0000-00-01", _entry("monthly ticker", "monthly"))
    assert share("1405-08-01", _entry("ticker words"),
                 "0000-00-01", _entry("ticker words", "monthly"))


def test_build_import_plan_counts_exact_and_cross_collisions():
    existing = {
        "1405-08-01": _entry("existing one-time"),
        "0000-09-15": _entry("existing yearly other month", "yearly"),
    }
    imported = {
        # Exact-key overwrite of the existing one-time.
        "1405-08-01": _entry("imported same key"),
        # Exact-key overwrite of the existing yearly (same canonical key).
        "0000-09-15": _entry("imported yearly", "yearly"),
        # Disjoint date: no collision.
        "1406-01-20": _entry("clean import"),
    }
    plan = event_io.build_import_plan(existing, imported)
    assert set(plan.applied) == {"1405-08-01", "0000-09-15", "1406-01-20"}
    assert set(plan.replaced_existing) == {"1405-08-01", "0000-09-15"}
    assert plan.replaced_existing["1405-08-01"]["text"] == "existing one-time"
    assert plan.internal_replaced == 0


def test_build_import_plan_keeps_internal_same_date_imports_of_other_texts():
    """File-internal same-date entries with different texts are independent:
    the store may hold several events per date (one per recurrence mode), so
    the fold must not collapse them nor lose one to file order."""
    imported = {
        "1405-08-01": _entry("first"),
        "0000-08-01": _entry("second (yearly, same day)", "yearly"),
    }
    plan = event_io.build_import_plan({}, imported)
    # Nothing exists yet and nothing was folded.
    assert plan.replaced_existing == {}
    assert plan.internal_replaced == 0
    assert plan.applied == imported


def test_build_import_plan_no_collisions():
    existing = {"1405-08-01": _entry("a")}
    imported = {"1406-03-05": _entry("b")}
    plan = event_io.build_import_plan(existing, imported)
    assert plan.replaced_existing == {}
    assert plan.internal_replaced == 0
    assert set(plan.applied) == {"1406-03-05"}


def test_build_import_plan_skips_store_identical_entries():
    """Entries the store already holds exactly (same key, same normalized
    entry) are no-op skips: they never reach the confirmation, and the rest
    of the file applies around them."""
    existing = {
        "1405-08-01": _entry("kept exactly"),
        "1405-09-10": _entry("existing"),
    }
    imported = {
        "1405-08-01": _entry("kept exactly"),   # identical -> unchanged
        "1405-09-10": _entry("different text"),  # same key, other content
        "1406-02-14": _entry("fresh"),           # new
    }
    plan = event_io.build_import_plan(existing, imported)
    assert plan.unchanged == {"1405-08-01": _entry("kept exactly")}
    assert set(plan.applied) == {"1405-09-10", "1406-02-14"}
    assert set(plan.replaced_existing) == {"1405-09-10"}
    assert plan.internal_replaced == 0


def test_build_import_plan_keeps_an_other_text_stray_beside_the_store_copy():
    """A file entry that lands on the same visible day as a store event but
    tells a different story imports BESIDE it: the store's yearly copy and
    the file's one-time stray are independent events, so the file order can
    never decide which copy survives. (The exact Himeta import shape.)"""
    stray_first = {
        "1405-08-05": _entry("test"),                      # lands on 1405-08-05
        "0000-08-05": _entry("Himeta's Birthday", "yearly"),  # exact store copy, later
    }
    store_copy_first = {
        "0000-08-05": _entry("Himeta's Birthday", "yearly"),
        "1405-08-05": _entry("test"),
    }
    for imported in (stray_first, store_copy_first):
        plan = event_io.build_import_plan({"0000-08-05": _entry("Himeta's Birthday", "yearly")},
                                          imported)
        assert plan.unchanged == {"0000-08-05": _entry("Himeta's Birthday", "yearly")}
        assert plan.applied == {"1405-08-05": _entry("test")}
        assert plan.replaced_existing == {}
        assert plan.internal_replaced == 0


def test_build_import_plan_folds_a_same_text_stray_around_a_later_store_identical_entry():
    """The skip split runs after the fold, not before: a store-identical
    entry that trails a same-text same-date stray in the file folds the stray
    away, so the plan keeps the user's copy instead of confirming its
    eviction and re-placing it with the stray."""
    existing = {"1405-08-05": _entry("copied note")}
    imported = {
        "0000-08-05": _entry("copied note", "yearly"),  # same-event stray
        "1405-08-05": _entry("copied note"),            # exact store copy, later
    }
    plan = event_io.build_import_plan(existing, imported)
    assert plan.unchanged == {"1405-08-05": _entry("copied note")}
    assert plan.applied == {}
    assert plan.replaced_existing == {}
    assert plan.internal_replaced == 1


def test_breakable_chunks_a_long_unbreakable_run():
    """A pasted URL is one token: word wrap breaks between words but never
    inside one, so the display form re-chunks runs over 25 chars with
    zero-width spaces, losing nothing - the chunk join re-reads the token,
    and no run of 25+ survives the chunking."""
    token = "x" * 400
    shown = event_io.breakable(token)
    chunks = shown.split("\u200b")
    assert all(len(chunk) <= 20 for chunk in chunks)
    assert "".join(chunks) == token
    assert "x" * 25 not in shown


def test_breakable_leaves_ordinary_text_byte_for_byte():
    """A zero-width space between Persian letters would break their joining,
    so only absurd runs of 25+ are ever touched - ordinary words, however
    many, come back exactly as they went in."""
    text = "word " * 80
    assert event_io.breakable(text) == text
    short = "یک رویداد کوتاه"
    assert event_io.breakable(short) == short


def test_breakable_keeps_marks_glued_to_their_base():
    """A combining mark renders attached to the base character before it, so
    a chunk boundary landing between them strands the accent: the stride's
    boundary walks back off the mark instead, and no ZERO WIDTH SPACE sits
    beside one."""
    token = "x" * 19 + "e\u0301" + "y" * 30  # naive cut would fall at the accent
    shown = event_io.breakable(token)
    chunks = shown.split("\u200b")
    assert "".join(chunks) == token  # the chunk join re-reads the token
    for chunk in chunks:
        assert unicodedata.category(chunk[0]) not in ("Mn", "Mc", "Me")
    # the accented pair itself survives whole, in one chunk
    assert "e\u0301" in shown


def test_breakable_keeps_a_zwj_pair_whole():
    """A ZWJ glues the characters around it, so the boundary must never sit
    beside one - breaking inside an emoji join would render two faces."""
    token = "b" * 19 + "👨\u200d👩" + "c" * 10  # naive cut would fall at the ZWJ
    shown = event_io.breakable(token)
    assert "👨\u200d👩" in shown


def test_build_import_plan_same_text_other_key_shape_still_replaces():
    """The skip is exact-form, not same-text: a yearly file key over a
    one-time store key is a real takeover and stays a confirmed replace."""
    existing = {"1405-08-01": _entry("same words")}
    imported = {"0000-08-01": _entry("same words", "yearly")}
    plan = event_io.build_import_plan(existing, imported)
    assert plan.unchanged == {}
    assert plan.applied == {"0000-08-01": _entry("same words", "yearly")}
    assert set(plan.replaced_existing) == {"1405-08-01"}


# --- canonical-key collisions are accounted for ---------------------------------


def test_normalize_counts_slash_vs_dash_duplicate_keys():
    """'1405/01/01' and '1405-01-01' both normalize to 1405-01-01: the second
    entry used to silently overwrite the first. Now the loss is counted."""
    raw = {
        "1405/01/01": {"text": "Event A"},
        "1405-01-01": {"text": "Event B"},
    }
    events, skipped, _dropped = event_io.normalize_events_mapping(raw)
    assert set(events) == {"1405-01-01"}
    assert events["1405-01-01"]["text"] == "Event B"  # deterministic last write wins
    assert skipped == 1


def test_normalize_counts_recurrence_rekey_collision():
    """A yearly re-key that lands on an existing wildcard key is a collision."""
    raw = {
        "0000-01-01": {"text": "existing yearly"},
        "1400-01-01": {"text": "v1 birthday", "yearly": True},  # re-keys to 0000-01-01
    }
    events, skipped, _dropped = event_io.normalize_events_mapping(raw)
    assert set(events) == {"0000-01-01"}
    assert events["0000-01-01"]["text"] == "v1 birthday"
    assert skipped == 1


def test_collision_loaded_from_store_marks_load_untrusted(store_path):
    store_path.write_text(json.dumps({
        "1405/01/01": {"text": "A"},
        "1405-01-01": {"text": "B"},
    }), encoding="utf-8")
    events = event_io.load_user_events()
    assert set(events) == {"1405-01-01"}
    assert event_io.last_load_trusted() is False
    # ...and the refusal still guards the empty save afterwards.
    assert event_io.save_user_events({}) is False


# --- a clean load resets the trusted flag ---------------------------------------


def test_load_clean_file_resets_trusted_flag(store_path):
    """Malformed load, then the file repaired externally, then reload(): the
    store must be trusted again, or every later save behaves as if the data
    is still suspect."""
    store_path.write_text("{bad json", encoding="utf-8")
    assert event_io.load_user_events() == {}
    assert event_io.last_load_trusted() is False
    # The file "gets repaired" (a real, clean store) and the app reloads it.
    store_path.write_text(json.dumps({
        "1405-05-05": {"text": "ok", "recurrence": "none", "remove_after_finish": True},
    }), encoding="utf-8")
    events = event_io.load_user_events()
    assert set(events) == {"1405-05-05"}
    assert event_io.last_load_trusted() is True
    assert event_io.save_user_events({}) is True  # empty save allowed again

# --- which recurrence modes are still free on a date -------------------------------


def test_recurrences_on_date_reports_the_modes_the_day_is_taken_by():
    events = {
        "1404-05-02": {"text": "Doctor", "recurrence": "none"},
        "0000-00-02": {"text": "Take medication", "recurrence": "monthly"},
    }
    assert event_io.recurrences_on_date(events, jdatetime.date(1404, 5, 2)) == {"none", "monthly"}
    # A different day of the month is untouched by that monthly event.
    assert event_io.recurrences_on_date(events, jdatetime.date(1404, 5, 3)) == set()


def test_recurrences_on_date_follows_a_clamped_occurrence():
    """A day-31 monthly event is shown on the 30th too, and that date already
holds an event of that mode - adding another would replace its anchor."""
    events = {"0000-00-31": {"text": "Monthly", "recurrence": "monthly"}}
    assert event_io.recurrences_on_date(events, jdatetime.date(1404, 7, 30)) == {"monthly"}
    # A 31-day month shows the anchor on its own day, not on the 30th.
    assert event_io.recurrences_on_date(events, jdatetime.date(1404, 6, 30)) == set()


def test_free_recurrences_on_date_shrinks_as_modes_are_taken():
    events = {
        "1404-05-02": {"text": "Doctor", "recurrence": "none"},
        "0000-00-02": {"text": "Take medication", "recurrence": "monthly"},
    }
    jdate = jdatetime.date(1404, 5, 2)
    assert event_io.free_recurrences_on_date(events, jdate) == {"yearly"}

    events["0000-05-02"] = {"text": "Dentist", "recurrence": "yearly"}
    # One event per mode per date: with all three there is nothing left to add,
    # which is what the day's add row reports by being absent.
    assert event_io.free_recurrences_on_date(events, jdate) == set()


# --- the optional reminder field ---------------------------------------------------

def test_normalize_reminder_accepts_valid_shapes():
    assert event_io.normalize_reminder({"days_before": 0, "time": "09:00"}) == \
        {"days_before": 0, "time": "09:00"}
    assert event_io.normalize_reminder({"days_before": 30, "time": "23:59"}) == \
        {"days_before": 30, "time": "23:59"}


def test_normalize_reminder_canonicalizes_persian_digits():
    """int() reads Persian digits, so a stored ``۰۹:۰۰`` and a hand-edited one
    normalize onto the same ASCII form - one time cannot exist twice."""
    assert event_io.normalize_reminder({"days_before": 0, "time": "۰۹:۰۰"}) == \
        {"days_before": 0, "time": "09:00"}


@pytest.mark.parametrize("value", [
    None,
    "09:00",                      # a string is not a reminder dict
    {"days_before": "soon", "time": "09:00"},
    {"days_before": True, "time": "09:00"},   # bool is not an int here
    {"days_before": -1, "time": "09:00"},
    {"days_before": 31, "time": "09:00"},
    {"days_before": 0, "time": "24:00"},
    {"days_before": 0, "time": "09:60"},
    {"days_before": 0, "time": "0900"},
    {"days_before": 0, "time": None},
    {"time": "09:00"},            # missing lead
    {"days_before": 0},           # missing clock
])
def test_normalize_reminder_rejects_malformed(value):
    assert event_io.normalize_reminder(value) is None


def test_reminder_absent_is_omitted_not_null():
    """The field is omitted entirely when the event carries none - a null
    would change the entry shape the store's tests pin - and an absent
    reminder is no drop: only a rejected one signals."""
    entry, dropped = event_io.normalize_event_entry({"text": "plain"})
    assert entry == {"text": "plain", "recurrence": "none", "remove_after_finish": False}
    assert "reminder" not in entry
    assert dropped is False


def test_a_valid_reminder_is_no_drop():
    """A well-formed reminder normalizes into the entry and answers no
    drop - the flag exists for the accounting, not for every read."""
    entry, dropped = event_io.normalize_event_entry(
        {"text": "kept", "recurrence": "none", "remove_after_finish": False,
         "reminder": {"days_before": 2, "time": "09:00"}})
    assert entry["reminder"] == {"days_before": 2, "time": "09:00"}
    assert dropped is False


def test_an_explicit_null_reminder_is_no_drop():
    """«reminder»: null reads as "no reminder" the same way an absent one
    does - the field is omitted and nothing is counted."""
    entry, dropped = event_io.normalize_event_entry(
        {"text": "plain", "reminder": None})
    assert entry == {"text": "plain", "recurrence": "none", "remove_after_finish": False}
    assert "reminder" not in entry
    assert dropped is False


def test_malformed_reminder_dropped_event_survives():
    entry, dropped = event_io.normalize_event_entry(
        {"text": "kept", "recurrence": "none", "remove_after_finish": False,
         "reminder": {"days_before": "soon"}})
    assert entry == {"text": "kept", "recurrence": "none", "remove_after_finish": False}
    assert dropped is True


def test_an_unusable_entry_answers_no_drop():
    """An entry the store refuses is already counted as skipped - its
    whole loss is that line, and its reminder was never evaluated. The
    drop signal exists for SURVIVING entries only, so the two accountings
    never double-report one event."""
    _entry, dropped = event_io.normalize_event_entry(
        {"text": "   ", "reminder": {"days_before": "soon"}})
    assert dropped is False


def test_normalize_counts_dropped_reminders_across_entries():
    """Every malformed reminder a file carries counts once, whatever
    happens to its own entry: two dropped reminders on two surviving
    entries, and an explicit null beside them counts nothing."""
    events, skipped, dropped = event_io.normalize_events_mapping({
        "1405-08-01": {"text": "a", "reminder": {"days_before": "soon"}},
        "1405-08-02": {"text": "b", "reminder": {"time": "09:00"}},
        "1405-08-03": {"text": "c", "reminder": None},
        "1405-08-04": {"text": "d", "reminder": {"days_before": 1, "time": "09:00"}},
    })
    assert skipped == 0
    assert dropped == 2
    assert set(events) == {"1405-08-01", "1405-08-02", "1405-08-03", "1405-08-04"}
    # Only the well-formed one survives into an entry.
    assert events["1405-08-04"]["reminder"] == {"days_before": 1, "time": "09:00"}
    assert "reminder" not in events["1405-08-01"]


def test_import_counts_dropped_reminders(tmp_path):
    """The count travels the whole parse chain: the file's malformed
    reminders answer from ``import_events_from_file`` beside the skipped
    entries."""
    p = tmp_path / "import.json"
    p.write_text(json.dumps({
        "1405-08-01": {"text": "x", "reminder": {"days_before": 99}},
        "1405-08-02": {"text": "y", "reminder": "tomorrow"},
        "1405-08-03": {"text": "z", "reminder": {"days_before": 2, "time": "09:00"}},
    }), encoding="utf-8")
    imported, skipped, dropped = event_io.import_events_from_file(p)
    assert skipped == 0
    assert dropped == 2
    # The events survive their dropped reminders by fault isolation.
    assert set(imported) == {"1405-08-01", "1405-08-02", "1405-08-03"}
    assert imported["1405-08-03"]["reminder"] == {"days_before": 2, "time": "09:00"}
    assert "reminder" not in imported["1405-08-01"]


def test_a_dropped_reminder_keeps_the_load_trusted(store_path):
    """A reminder the normalizer rejected is fault isolation by design -
    its entry loaded fine - so the store stays overwritable: only
    entry-level losses mark a load untrusted."""
    store_path.write_text(json.dumps({
        "1405-08-01": {"text": "kept", "reminder": {"days_before": "soon"}},
    }), encoding="utf-8")
    events = event_io.load_user_events()
    assert set(events) == {"1405-08-01"}
    assert "reminder" not in events["1405-08-01"]
    assert event_io.last_load_trusted() is True
    assert event_io.save_user_events({}) is True


def test_normalize_reminder_keeps_daily_flag():
    """``daily: True`` rides the canonical form; absent and False are OMITTED,
    so a non-daily reminder's canonical shape is byte-identical to the
    pre-daily form."""
    assert event_io.normalize_reminder(
        {"days_before": 5, "time": "09:00", "daily": True}) == \
        {"days_before": 5, "time": "09:00", "daily": True}
    assert event_io.normalize_reminder(
        {"days_before": 5, "time": "09:00", "daily": False}) == \
        {"days_before": 5, "time": "09:00"}
    assert event_io.normalize_reminder({"days_before": 5, "time": "09:00"}) == \
        {"days_before": 5, "time": "09:00"}


def test_normalize_reminder_drops_reminder_on_junk_daily():
    """A ``daily`` that is neither absent nor a bool drops the WHOLE reminder
    - half a reminder must never reach the store."""
    assert event_io.normalize_reminder(
        {"days_before": 5, "time": "09:00", "daily": "yes"}) is None
    assert event_io.normalize_reminder(
        {"days_before": 5, "time": "09:00", "daily": 1}) is None
    assert event_io.normalize_reminder(
        {"days_before": 5, "time": "09:00", "daily": None}) is None


def test_dropped_reminder_counts_only_surviving_entries():
    events, skipped, dropped = event_io.normalize_events_mapping({
        "broken": {"text": "x", "reminder": {"days_before": 99}},
        "1405-08-01": {"text": "kept", "reminder": {"days_before": 99}},
    })
    assert skipped == 1
    assert dropped == 1
    assert set(events) == {"1405-08-01"}


def test_dropped_reminder_collision_keeps_only_the_winners_count():
    events, skipped, dropped = event_io.normalize_events_mapping({
        "1405/08/01": {"text": "bad", "reminder": {"days_before": 99}},
        "1405-08-01": {"text": "good",
                       "reminder": {"days_before": 1, "time": "09:00"}},
    })
    assert skipped == 1
    assert dropped == 0
    assert events["1405-08-01"]["text"] == "good"


def test_store_roundtrips_daily_reminder(store_path):
    events = {
        "1404-07-18": {"text": "daily", "recurrence": "none",
                       "remove_after_finish": False,
                       "reminder": {"days_before": 2, "time": "09:00",
                                    "daily": True}},
    }
    assert event_io.save_user_events(events)
    assert event_io.load_user_events() == events
    raw = json.loads(store_path.read_text(encoding="utf-8"))
    # The flag rides the reminder dict on disk, not the entry.
    assert raw["events"]["1404-07-18"]["reminder"] == \
        {"days_before": 2, "time": "09:00", "daily": True}


def test_store_roundtrips_reminder(store_path):
    events = {
        "1404-07-18": {"text": "with", "recurrence": "none", "remove_after_finish": False,
                       "reminder": {"days_before": 1, "time": "09:30"}},
        "1404-07-19": {"text": "without", "recurrence": "none", "remove_after_finish": False},
    }
    assert event_io.save_user_events(events)
    assert event_io.load_user_events() == events
    raw = json.loads(store_path.read_text(encoding="utf-8"))
    # The on-disk shape omits the field for reminder-less events, never null.
    assert "reminder" not in raw["events"]["1404-07-19"]


def test_import_plan_unchanged_detects_reminder_equality():
    """One normalizer on both sides: an entry differing only in its reminder
    is a confirmed replace, an exact one is a no-op."""
    plain = {"text": "same", "recurrence": "none", "remove_after_finish": False}
    reminded = {**plain, "reminder": {"days_before": 0, "time": "09:00"}}
    existing = {"1404-07-18": plain}
    plan = event_io.build_import_plan(existing, {"1404-07-18": dict(plain)})
    assert plan.unchanged == {"1404-07-18": plain}
    plan = event_io.build_import_plan(existing, {"1404-07-18": reminded})
    assert plan.unchanged == {}
    assert plan.applied == {"1404-07-18": reminded}
