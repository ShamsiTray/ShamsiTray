"""Typing in the manager's search box must not rebuild the list per keystroke.

A rebuild constructs one row widget per matching event, so a 1,000-event store
cost about two seconds of frozen input per typed character. The search now
settles on a short pause, and the settle reuses every row whose event and
verdict did not change.
"""
import datetime
import time

import jdatetime
import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from core.reminder_engine import ack_id
from ui.windows.event_manager_window import (EventManagerWindow, EventRow,
                                             SEARCH_DEBOUNCE_MS)
from utils.event_io import make_event_key


def _entry(text):
    return {"text": text, "recurrence": "none", "remove_after_finish": False}


def _seed(store, count, base=jdatetime.date(1406, 1, 1)):
    """``count`` future one-time events, one per day, each with its own text."""
    for index in range(count):
        date = base + datetime.timedelta(days=index)
        store[make_event_key(date, "none")] = _entry(f"رویداد شماره {index}")


@pytest.fixture
def manager(tray, qtbot):
    window = EventManagerWindow(tray)
    qtbot.addWidget(window)
    window.show()
    yield window
    window.close()


@pytest.fixture
def row_builds(monkeypatch):
    """Count EventRow constructions without changing how a row is built."""
    count = {"n": 0}
    original = EventRow.__init__

    def counting(self, *args, **kwargs):
        count["n"] += 1
        original(self, *args, **kwargs)

    monkeypatch.setattr(EventRow, "__init__", counting)
    return count


def _settle(qtbot):
    qtbot.wait(SEARCH_DEBOUNCE_MS + 80)
    QApplication.processEvents()


def _keys(manager):
    return [row.key for row in manager._rows]


def test_a_burst_of_keystrokes_touches_nothing_before_the_pause(manager,
                                                               row_builds):
    _seed(manager.controller.user_events, 20)
    manager.refresh_list()
    row_builds["n"] = 0

    manager.search_input.setFocus()
    QTest.keyClicks(manager.search_input, "abcd")

    assert row_builds["n"] == 0
    assert len(manager._rows) == 20


def test_the_settle_applies_the_query_once(manager, row_builds, qtbot):
    _seed(manager.controller.user_events, 6)
    manager.refresh_list()
    row_builds["n"] = 0

    QTest.keyClicks(manager.search_input, "zzz")
    _settle(qtbot)

    assert row_builds["n"] == 0
    assert manager._rows == []
    assert manager.empty_label.isVisible()


def test_a_row_that_still_matches_is_not_rebuilt(manager, qtbot):
    store = manager.controller.user_events
    store["1406-01-01"] = _entry("خرید نان")
    store["1406-01-02"] = _entry("جلسه کاری")
    store["1406-01-03"] = _entry("خرید کتاب")
    manager.refresh_list()
    kept = next(row for row in manager._rows
                if row.text_label.accessibleName() == "خرید نان")
    built_before = id(kept)

    manager.search_input.setText("خرید")
    _settle(qtbot)

    assert len(manager._rows) == 2
    assert any(id(row) == built_before for row in manager._rows)


def test_clearing_the_query_brings_every_row_back_in_order(manager, qtbot):
    _seed(manager.controller.user_events, 12)
    manager.refresh_list()
    full_order = _keys(manager)

    manager.search_input.setText("شماره ۱")
    _settle(qtbot)
    narrowed = _keys(manager)
    assert 0 < len(narrowed) < len(full_order)

    manager.search_input.setText("")
    _settle(qtbot)
    assert _keys(manager) == full_order


@pytest.mark.parametrize("query", ["", "خرید", "۱۴۰۶", "شماره ۳", "نان",
                                   "zzz", "جلسه ۱"])
def test_every_query_agrees_with_a_rebuild_from_scratch(manager, qtbot, query):
    store = manager.controller.user_events
    store["1406-01-01"] = _entry("خرید نان")
    store["1406-01-02"] = _entry("جلسه کاری")
    store["1406-02-03"] = _entry("خرید کتاب ۱۲")
    manager.refresh_list()

    manager.search_input.setText(query)
    _settle(qtbot)
    settled = _keys(manager)

    fresh = EventManagerWindow(manager.controller)
    try:
        fresh.search_input.setText(query)
        fresh.refresh_list()
        assert settled == _keys(fresh)
    finally:
        fresh.close()
        fresh.deleteLater()


def test_the_debounce_is_a_child_timer_of_the_window(manager):
    timer = manager._search_timer
    assert timer.parent() is manager
    assert timer.isSingleShot()
    assert timer.interval() == SEARCH_DEBOUNCE_MS


def test_an_edited_event_rebuilds_only_its_own_row(manager, row_builds):
    store = manager.controller.user_events
    store["1406-01-01"] = _entry("خرید نان")
    store["1406-01-02"] = _entry("جلسه کاری")
    manager.refresh_list()
    untouched = next(row for row in manager._rows if row.key == "1406-01-02")
    row_builds["n"] = 0

    store["1406-01-01"] = _entry("خرید نان و شیر")
    manager.refresh_list()

    assert row_builds["n"] == 1
    assert next(row for row in manager._rows
                if row.key == "1406-01-02") is untouched


def test_a_row_whose_verdict_moved_is_rebuilt(manager, monkeypatch):
    """Reuse keys on the row's whole state: an acknowledged reminder must
    re-render spent instead of keeping a stale live chip."""
    today = jdatetime.date.today()
    early = datetime.datetime.combine(today.togregorian(), datetime.time(1, 0))
    monkeypatch.setattr(manager.controller, "_reminder_now", lambda: early)
    manager.controller.add_user_event(
        today, "یادآوری‌دار", "none", False, {"days_before": 0, "time": "09:00"})
    key = make_event_key(today, "none")
    manager.refresh_list()
    before = next(row for row in manager._rows if row.key == key)

    manager.refresh_list()
    assert next(row for row in manager._rows if row.key == key) is before

    manager.controller.settings.setValue(
        APP_CONFIG.REMINDERS_ACKED_SETTING_KEY,
        [ack_id(key, today, {"days_before": 0, "time": "09:00"})])
    manager.refresh_list()

    after = next(row for row in manager._rows if row.key == key)
    assert after is not before
    assert after._reminder_acked


def test_typing_over_a_thousand_events_stays_responsive(manager):
    _seed(manager.controller.user_events, 1000)
    manager.refresh_list()
    assert len(manager._rows) == 1000

    manager.search_input.setFocus()
    started = time.perf_counter()
    QTest.keyClicks(manager.search_input, "12345")
    elapsed_ms = (time.perf_counter() - started) * 1000

    # Unfixed, each character rebuilt all 1,000 rows (~1.9 s per keystroke).
    assert elapsed_ms < 1000, f"{elapsed_ms:.0f} ms for five keystrokes"
