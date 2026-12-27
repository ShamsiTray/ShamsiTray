"""Tests for the reminder wiring: the ack store, the evaluate steps, the card.

The clock is frozen on the controller's one seam (``_reminder_now``) so every
reminder verdict - firing, born-ack, lateness - reads the same injected time.
Events whose fire time already passed are seeded into the store BEFORE boot
(through the store file, not ``add``) when a test wants them due: an ``add``
at a frozen clock would born-ack them, which is exactly the behavior the
born-ack tests pin separately.
"""
import contextlib
import datetime
import logging
import sys
import time
import types

import jdatetime
import pytest
from PySide6.QtCore import (QEvent, QObject, QPoint, QPointF, QRect, Qt,
                            QTimer, qInstallMessageHandler)
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from config import APP_CONFIG
from core import reminder_engine as engine
from core.app_controller import REMINDER_CARD_EDGE_GAP_PX
from tests.accessible_names import unnamed_controls
import ui.widgets.reminder_card as reminder_card_module
import ui.windows.calendar_window as calendar_window_module
from ui.widgets.menu_widgets import PaintedSeparatorMenu
from ui.widgets.reminder_card import (CLOSE_ROW_ACTION_NAME, SNOOZE_ACTION_NAME,
                                      SNOOZE_CUSTOM_LABEL, SNOOZE_KIND_LABELS,
                                      UNDO_BUTTON_WASH,
                                      ReminderCard, ReminderRow,
                                      SnoozeConfirmation,
                                      snooze_confirmation_text)
from utils.event_io import (RECURRENCE_MONTHLY, RECURRENCE_NONE,
                            RECURRENCE_YEARLY, anchored)
from utils.ui_helpers import mix_colors, muted_ink, plain_menu_stylesheet

FAKE_NOW = datetime.datetime(2025, 10, 10, 12, 0, 0)  # Mehr 18, 1404, noon
FAKE_TODAY = jdatetime.date(1404, 7, 18)
DUE_KEY = "1404-07-18"
DUE_REMINDER = {"days_before": 0, "time": "09:00"}
AHEAD_KEY = "1404-07-19"  # an event still ahead: fires today at noon (lead 1)
AHEAD_REMINDER = {"days_before": 1, "time": "12:00"}


def _due_event(reminder=DUE_REMINDER, text="Doctor"):
    return {"text": text, "recurrence": RECURRENCE_NONE, "remove_after_finish": False,
            "reminder": dict(reminder)}


@pytest.fixture
def make_tray(qtbot, user_data, fake_startup_registry):
    """Boot a tray over an optional pre-written store; returns a factory.

    The regular ``tray`` fixture boots an empty store; the reminder tests
    need events to predate the born-ack seed, so the store file is written
    first and the boot reads it in."""
    from utils.json_settings import JsonSettings
    from core.app_controller import SystemTrayIcon
    from utils import event_io

    def make(events=None):
        if events is not None:
            event_io.save_user_events(events)
        icon = SystemTrayIcon(settings=JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH),
                              startup_registry=fake_startup_registry)
        return icon

    return make


@pytest.fixture
def clock(make_tray, monkeypatch):
    """A booted tray with an empty store, reminder clock frozen on FAKE_NOW."""
    icon = make_tray()
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    return icon


@pytest.fixture
def due_tray(make_tray, monkeypatch):
    """A booted tray whose store already holds one due reminder, clock frozen."""
    icon = make_tray({DUE_KEY: _due_event()})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    return icon


def _boot_due(icon):
    """Open the reminder gate on a store that already held a due reminder."""
    icon._on_reminder_startup_check()
    assert icon.reminder_card is not None and icon.reminder_card.row_count() == 1
    return icon.reminder_card._rows[0]


def test_gallery_theme_commit_restyles_a_visible_reminder(due_tray):
    due_tray._gallery_commit_theme("dark")
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    before = card.header_label.styleSheet()
    due_tray._gallery_commit_theme("catppuccin_latte")
    palette = APP_CONFIG.get_current_palette()
    assert palette["TEXT_COLOR"] in card.header_label.styleSheet()
    assert palette["TEXT_COLOR"] in row.text_label.styleSheet()
    assert card.header_label.styleSheet() != before


def test_hidden_reminder_uses_new_theme_when_it_surfaces(due_tray):
    due_tray._gallery_commit_theme("dark")
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    card.hide()
    due_tray._gallery_commit_theme("catppuccin_latte")
    due_tray._evaluate_reminders()
    assert card.isVisible()
    assert APP_CONFIG.get_current_palette()["TEXT_COLOR"] in card.header_label.styleSheet()
    assert APP_CONFIG.get_current_palette()["TEXT_COLOR"] in row.text_label.styleSheet()


def test_snoozed_reminder_returns_in_the_new_theme(due_tray, monkeypatch, qtbot):
    due_tray._gallery_commit_theme("dark")
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 30)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    qtbot.waitUntil(lambda: not card.isVisible(), timeout=1000)
    due_tray._gallery_commit_theme("catppuccin_latte")
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(minutes=10))
    due_tray._evaluate_reminders()
    assert card.isVisible()
    palette = APP_CONFIG.get_current_palette()
    assert palette["TEXT_COLOR"] in card.header_label.styleSheet()
    assert palette["TEXT_COLOR"] in card._rows[0].text_label.styleSheet()


@pytest.mark.parametrize("shape", ["inline", "single"])
def test_hidden_snooze_confirmation_is_restyled(make_tray, monkeypatch, shape):
    events = {DUE_KEY: _due_event()}
    if shape == "inline":
        events[AHEAD_KEY] = _due_event(reminder=AHEAD_REMINDER, text="Bank")
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._gallery_commit_theme("dark")
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    icon._snooze_reminder(list(card._rows[0].ids), engine.SNOOZE_MINUTES_KIND)
    line = next((entry for entry in card._entries if isinstance(entry, SnoozeConfirmation)), None)
    label = line.label if shape == "inline" else card.confirmation_label
    card.hide()
    icon._gallery_commit_theme("catppuccin_latte")
    assert APP_CONFIG.get_current_palette()["TEXT_COLOR"] in label.styleSheet()


@pytest.mark.parametrize("shape", ["inline", "single"])
def test_undo_press_survives_expiry_on_the_real_card(make_tray, monkeypatch, qtbot, shape):
    events = {DUE_KEY: _due_event()}
    if shape == "inline":
        events[AHEAD_KEY] = _due_event(reminder=AHEAD_REMINDER, text="Bank")
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 350)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    target = card._rows[0]
    target_key = target.key
    icon._snooze_reminder(list(target.ids), engine.SNOOZE_MINUTES_KIND)
    line = next((entry for entry in card._entries if isinstance(entry, SnoozeConfirmation)), None)
    button = line.undo_button if shape == "inline" else card.undo_snooze_button
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    qtbot.wait(500)
    assert card.isVisible()
    if shape == "inline":
        assert line in card._entries
    else:
        assert card._confirmation_active
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
    assert any(row.key == target_key for row in card._rows)


def test_hovering_undo_does_not_hold_the_real_card_open(due_tray, monkeypatch, qtbot):
    row = _boot_due(due_tray)
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 120)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    card = due_tray.reminder_card
    QTest.mouseMove(card.undo_snooze_button, card.undo_snooze_button.rect().center())
    qtbot.waitUntil(lambda: not card.isVisible(), timeout=1000)


# --- the ack store ---------------------------------------------------------------

def test_stored_ack_silences_the_row(due_tray):
    due_tray.settings.setValue(APP_CONFIG.REMINDERS_ACKED_SETTING_KEY,
                               [engine.ack_id(DUE_KEY, FAKE_TODAY, DUE_REMINDER)])
    due_tray._reminders_ready = True
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card is None


def test_ack_ids_survive_a_roundtrip_through_settings(clock):
    ack = engine.ack_id(DUE_KEY, FAKE_TODAY, DUE_REMINDER)
    clock._add_acked_ids([ack])
    assert clock._read_acked_reminders() == [ack]
    # The file itself holds the list, so a fresh settings instance reads it.
    from utils.json_settings import JsonSettings
    assert JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH).value(
        APP_CONFIG.REMINDERS_ACKED_SETTING_KEY, None) == [ack]


def test_malformed_and_duplicate_acks_are_cleaned_on_read(clock):
    clock.settings.setValue(APP_CONFIG.REMINDERS_ACKED_SETTING_KEY,
                            ["garbage", 42, engine.ack_id(DUE_KEY, FAKE_TODAY, DUE_REMINDER),
                             engine.ack_id(DUE_KEY, FAKE_TODAY, DUE_REMINDER)])
    assert clock._read_acked_reminders() == [engine.ack_id(DUE_KEY, FAKE_TODAY, DUE_REMINDER)]


def test_evaluate_writes_only_on_change(make_tray, monkeypatch):
    icon = make_tray({DUE_KEY: _due_event()})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    writes = []
    real_set = icon.settings.setValue

    def counting_set(key, value):
        if key == APP_CONFIG.REMINDERS_ACKED_SETTING_KEY:
            writes.append(value)
        return real_set(key, value)

    monkeypatch.setattr(icon.settings, "setValue", counting_set)
    icon._on_reminder_startup_check()
    icon._evaluate_reminders()
    icon._evaluate_reminders()
    assert writes == []  # the prune had nothing to change; no write at all
    icon._ack_reminder_ids(icon.reminder_card.ack_ids())
    assert len(writes) == 1


def test_reminder_acked_ids_is_the_shape_cleaned_store(clock):
    ack = engine.ack_id(DUE_KEY, FAKE_TODAY, DUE_REMINDER)
    clock.settings.setValue(APP_CONFIG.REMINDERS_ACKED_SETTING_KEY,
                            ["garbage", ack, ack])
    assert clock.reminder_acked_ids() == [ack]


def _bell_color(row):
    sheet = row.bell_label.styleSheet()
    return sheet[sheet.index("color: ") + 7:].split(";")[0]


def _acked_bell_ink():
    """The acknowledged bell uses the chosen whole-chip fade."""
    from ui.windows.event_manager_window import SPENT_REMINDER_OPACITY

    palette = APP_CONFIG.current_palette
    fill = mix_colors(palette["INPUT_BG_COLOR"], palette["TEXT_COLOR"], 0.07)
    return mix_colors(palette["INPUT_BG_COLOR"], muted_ink(palette, fill, minimum=3.0),
                      SPENT_REMINDER_OPACITY)


def test_an_ack_write_refreshes_the_open_manager_only_on_change(make_tray,
                                                                monkeypatch,
                                                                qtbot):
    """The manager rows' spent verdict rides the ack store, so a real ack
    write re-renders an open manager the same way a store change would -
    and an unchanged write (the prune's no-op round) refreshes nobody."""
    from utils.event_io import make_event_key
    from ui.windows.event_manager_window import EventManagerWindow

    icon = make_tray()
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    today = jdatetime.date.today()
    key = make_event_key(today, RECURRENCE_NONE)
    reminder = {"days_before": 0, "time": "09:00"}
    icon.event_service.add(today, "یادآوری‌دار", RECURRENCE_NONE, False,
                           reminder=reminder)
    manager = EventManagerWindow(icon)
    qtbot.addWidget(manager)
    icon.event_manager_window = manager
    manager.show()
    row = next(r for r in manager._rows if r.key == key)
    assert _bell_color(row) == APP_CONFIG.current_palette["ACCENT_COLOR"]

    calls = []
    real_refresh = manager.refresh_list
    monkeypatch.setattr(manager, "refresh_list",
                        lambda: (calls.append(1), real_refresh())[1])
    ack = engine.ack_id(key, today, reminder)
    icon._write_acked_reminders([ack])
    assert calls == [1]
    row = next(r for r in manager._rows if r.key == key)
    assert _bell_color(row) == _acked_bell_ink()
    icon._write_acked_reminders([ack])
    assert calls == [1]


def test_a_failed_ack_write_is_retried_while_the_value_stays_unchanged(
        clock, monkeypatch):
    """The ack store writes only on change, but a failed flush leaves the
    value in memory and on disk stale. An unchanged retry must still reach
    setValue - and it must not re-render the manager, because nothing the
    rows read changed."""
    import os as os_module

    from utils.json_settings import JsonSettings

    real_replace = os_module.replace
    ack = engine.ack_id(DUE_KEY, FAKE_TODAY, DUE_REMINDER)
    key = APP_CONFIG.REMINDERS_ACKED_SETTING_KEY
    refreshes = []
    monkeypatch.setattr(clock, "_refresh_event_manager",
                        lambda: refreshes.append(1))
    monkeypatch.setattr(
        os_module, "replace",
        lambda a, b: (_ for _ in ()).throw(OSError("disk full")))

    clock._write_acked_reminders([ack])
    assert clock.settings.has_pending_write(key)
    assert clock._read_acked_reminders() == [ack]
    assert refreshes == [1]

    monkeypatch.setattr(os_module, "replace", real_replace)
    clock._write_acked_reminders([ack])   # unchanged: the retry writes
    assert not clock.settings.has_pending_write(key)
    assert JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH).value(key, None) == [ack]
    assert refreshes == [1]               # no real change, no re-render


# --- born-ack over store changes ---------------------------------------------------

def test_imported_past_reminder_is_born_acked_silently(clock):
    """An import can carry a reminder whose fire time passed this morning
    (tomorrow's event, led back across it): it is born acknowledged and the
    card never shows it."""
    imported = {"1404-07-19": _due_event(reminder={"days_before": 1, "time": "09:00"},
                                         text="ساک")}
    clock.event_service.apply_import(clock.event_service.plan_import(imported))
    expected = engine.ack_id("1404-07-19", jdatetime.date(1404, 7, 19),
                             {"days_before": 1, "time": "09:00"})
    assert expected in clock._read_acked_reminders()
    assert clock.reminder_card is None


def test_imported_reminder_still_ahead_is_not_born_acked(clock):
    imported = {"1404-07-19": _due_event(reminder={"days_before": 0, "time": "09:00"},
                                         text="ساک")}
    clock.event_service.apply_import(clock.event_service.plan_import(imported))
    assert clock._read_acked_reminders() == []


def test_startup_cleanup_commit_leaves_no_acks(make_tray):
    """A past-dated auto-delete event with a reminder: the boot cleanup
    removes it before the calendar exists (the store hook's guard), so no
    born-ack ever runs for it."""
    events = {"1404-07-01": {"text": "old", "recurrence": RECURRENCE_NONE,
                             "remove_after_finish": True, "reminder": dict(DUE_REMINDER)}}
    icon = make_tray(events)
    assert icon._read_acked_reminders() == []
    assert "1404-07-01" not in icon._reminder_rows_snapshot


def test_past_dated_auto_delete_add_leaves_no_ack_and_no_snapshot_entry(clock):
    clock._on_reminder_startup_check()
    clock.event_service.add(jdatetime.date(1404, 7, 1), "old", RECURRENCE_NONE, True,
                            reminder=dict(DUE_REMINDER))
    assert clock._read_acked_reminders() == []
    assert "1404-07-01" not in clock._reminder_rows_snapshot
    assert "1404-07-01" not in clock.event_service.events


def test_boot_does_not_ack_a_due_reminder(due_tray):
    _boot_due(due_tray)
    assert due_tray._read_acked_reminders() == []


# --- the daily chain («هر روز تا رویداد») end to end -------------------------------

CHAIN_KEY = "1404-07-20"
CHAIN_REMINDER = {"days_before": 2, "time": "09:00", "daily": True}


def test_a_chain_walks_day_by_day_through_acks(make_tray, monkeypatch):
    """One reminder, one fire per day: the card carries day 2, an ack mutes
    exactly that day, and tomorrow day 1 fires under its own id - then the
    event's own day, then silence. The chain is the feature: no day's ack
    ever covers another."""
    events = {CHAIN_KEY: {"text": "Doctor", "recurrence": RECURRENCE_NONE,
                          "remove_after_finish": False,
                          "reminder": dict(CHAIN_REMINDER)}}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    assert icon.reminder_card.row_count() == 1
    assert icon.reminder_card._rows[0].ids == ("1404-07-20|1404-07-20|2|09:00",)
    icon._ack_reminder_ids(icon.reminder_card.ack_ids())

    tomorrow = FAKE_NOW + datetime.timedelta(days=1)
    monkeypatch.setattr(icon, "_reminder_now", lambda: tomorrow)
    icon._evaluate_reminders()
    assert icon.reminder_card.row_count() == 1
    assert icon.reminder_card._rows[0].ids == ("1404-07-20|1404-07-20|1|09:00",)
    icon._ack_reminder_ids(icon.reminder_card.ack_ids())

    event_day = FAKE_NOW + datetime.timedelta(days=2)
    monkeypatch.setattr(icon, "_reminder_now", lambda: event_day)
    icon._evaluate_reminders()
    assert icon.reminder_card.row_count() == 1
    assert icon.reminder_card._rows[0].ids == ("1404-07-20|1404-07-20|0|09:00",)
    icon._ack_reminder_ids(icon.reminder_card.ack_ids())
    assert icon.reminder_card.row_count() == 0
    assert icon._read_acked_reminders() == [
        "1404-07-20|1404-07-20|2|09:00",
        "1404-07-20|1404-07-20|1|09:00",
        "1404-07-20|1404-07-20|0|09:00"]


def test_an_imported_chain_born_acks_only_the_days_already_gone(clock):
    """A chain imported mid-way: the days whose fire already passed beyond
    the grace are born acknowledged silently, and the days still ahead stay
    armed - the card fires tomorrow morning, not three days late."""
    imported = {"1404-07-19": _due_event(reminder={"days_before": 3, "time": "09:00",
                                                   "daily": True}, text="ساک")}
    clock.event_service.apply_import(clock.event_service.plan_import(imported))
    acked = clock._read_acked_reminders()
    assert "1404-07-19|1404-07-19|3|09:00" in acked
    assert "1404-07-19|1404-07-19|2|09:00" in acked
    assert "1404-07-19|1404-07-19|1|09:00" in acked   # this morning, beyond the grace
    # The event day's own fire (tomorrow 09:00) is still armed.
    assert "1404-07-19|1404-07-19|0|09:00" not in acked
    assert clock.reminder_card is None


def test_a_half_acknowledged_chain_keeps_the_manager_chip_lit(
        make_tray, monkeypatch, qtbot):
    """K5 through the real card and the real manager: each «باشه» spends
    only the fire it acknowledged, and the manager's reminder chip stays
    lit until the chain's event-day fire has been acknowledged too."""
    from ui.windows.event_manager_window import EventManagerWindow

    monkeypatch.setattr(jdatetime.date, "today",
                        staticmethod(lambda: FAKE_TODAY))
    events = {CHAIN_KEY: {"text": "Doctor", "recurrence": RECURRENCE_NONE,
                          "remove_after_finish": False,
                          "reminder": dict(CHAIN_REMINDER)}}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    manager = EventManagerWindow(icon)
    qtbot.addWidget(manager)
    icon.event_manager_window = manager
    manager.show()
    accent = APP_CONFIG.current_palette["ACCENT_COLOR"]
    spent = _acked_bell_ink()

    def manager_bell():
        row = next(r for r in manager._rows if r.key == CHAIN_KEY)
        return _bell_color(row)

    assert manager_bell() == accent
    QTest.mouseClick(icon.reminder_card.ack_all_button,
                     Qt.MouseButton.LeftButton)
    assert manager_bell() == accent  # day 1 of the chain is still ahead

    tomorrow = FAKE_NOW + datetime.timedelta(days=1)
    monkeypatch.setattr(icon, "_reminder_now", lambda: tomorrow)
    icon._evaluate_reminders()
    assert icon.reminder_card.row_count() == 1
    QTest.mouseClick(icon.reminder_card.ack_all_button,
                     Qt.MouseButton.LeftButton)
    assert manager_bell() == accent  # the event day's own fire is still ahead

    event_day = FAKE_NOW + datetime.timedelta(days=2)
    monkeypatch.setattr(icon, "_reminder_now", lambda: event_day)
    icon._evaluate_reminders()
    assert icon.reminder_card.row_count() == 1
    QTest.mouseClick(icon.reminder_card.ack_all_button,
                     Qt.MouseButton.LeftButton)
    assert manager_bell() == spent


def test_a_snoozed_chain_row_writes_no_ack_and_keeps_the_chip_lit(
        make_tray, monkeypatch, qtbot):
    """A snooze defers a fire, it never acknowledges it: the manager chip
    stays lit and the ack store is untouched."""
    from ui.windows.event_manager_window import EventManagerWindow

    monkeypatch.setattr(jdatetime.date, "today",
                        staticmethod(lambda: FAKE_TODAY))
    events = {CHAIN_KEY: {"text": "Doctor", "recurrence": RECURRENCE_NONE,
                          "remove_after_finish": False,
                          "reminder": dict(CHAIN_REMINDER)}}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    manager = EventManagerWindow(icon)
    qtbot.addWidget(manager)
    icon.event_manager_window = manager
    manager.show()

    snoozed_ids = list(icon.reminder_card.ack_ids())
    icon._snooze_reminder(snoozed_ids, "10m")
    assert icon._read_acked_reminders() == []
    assert all(value in icon._read_snoozes() for value in snoozed_ids)
    assert not engine.occurrence_acked(
        CHAIN_KEY, icon.user_events[CHAIN_KEY], icon._read_acked_reminders(),
        today=FAKE_TODAY)
    row = next(r for r in manager._rows if r.key == CHAIN_KEY)
    assert _bell_color(row) == APP_CONFIG.current_palette["ACCENT_COLOR"]


# --- the card over evaluations -----------------------------------------------------

def test_boot_past_due_reminder_names_its_own_time(due_tray):
    """A late row says which REMINDER fired late and when - the old «گذشته»
    tag rode the event's date line and read as if the event had passed."""
    row = _boot_due(due_tray)
    assert row._late is True
    assert row.late_row.isVisible()
    assert row.late_label.text() == "یادآوری برای ساعت\u00a0۰۹:۰۰ بود"
    assert row.accessibleDescription() == row.late_label.text()
    assert "گذشته" not in row.meta_label.text()
    # The label's display text is the anchored form (bidi marks are for the
    # renderer); the raw text rides the accessible name.
    assert row.text_label.text() == anchored("Doctor")
    assert row.text_label.accessibleName() == "Doctor"
    assert row.days_remaining == 0
    assert due_tray.reminder_card.isVisible()


def test_a_late_row_from_an_earlier_day_names_that_day(make_tray, monkeypatch):
    """A reminder that fired on an earlier day names its own day: the event
    here is still ahead, so nothing on the row may read as its date having
    passed."""
    events = {AHEAD_KEY: _due_event(reminder={"days_before": 2, "time": "09:00"})}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    assert row._late is True
    assert row.days_remaining == 1
    # Fired on the 17th (two days before the 19th event), still due today.
    assert row.late_label.text() == "یادآوری برای ۱۷ مهر، ساعت\u00a0۰۹:۰۰ بود"


def test_a_collapsed_daily_row_names_its_latest_due_day(make_tray, monkeypatch):
    """A chain's row stands for every due day of its group; the line names
    the LATEST one - today's fire - not the oldest backlog day."""
    events = {CHAIN_KEY: {"text": "Doctor", "recurrence": RECURRENCE_NONE,
                          "remove_after_finish": False,
                          "reminder": {"days_before": 3, "time": "09:00",
                                       "daily": True}}}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    # Two chain days are due (the 17th and the 18th); the row's own fire
    # time is the newest, so the line reads today's clock and no date.
    assert len(row.ids) == 2
    assert row._late is True
    assert row.late_label.text() == "یادآوری برای ساعت\u00a0۰۹:۰۰ بود"


def test_removing_the_reminder_drops_the_row(due_tray):
    _boot_due(due_tray)
    due_tray.event_service.update_key(DUE_KEY, FAKE_TODAY, "Doctor", reminder=None)
    assert due_tray.reminder_card.row_count() == 0
    assert not due_tray.reminder_card.isVisible()


def test_deleting_the_event_drops_the_row(due_tray):
    _boot_due(due_tray)
    due_tray.event_service.delete_key(DUE_KEY)
    assert due_tray.reminder_card.row_count() == 0
    assert not due_tray.reminder_card.isVisible()


def test_retime_within_grace_replaces_the_row_in_place(due_tray):
    """A reminder retimed to a clock still inside the fire window is not
    born-acked (the grace keeps it alive) and is still due: the same event
    row is replaced in place, not dropped and re-added as a second one."""
    _boot_due(due_tray)
    due_tray.event_service.update_key(DUE_KEY, FAKE_TODAY, "Doctor",
                                      reminder={"days_before": 0, "time": "11:59"})
    assert due_tray.reminder_card.row_count() == 1
    row = due_tray.reminder_card._rows[0]
    assert engine.parse_ack_id(row.ids[0])[3] == "11:59"
    # The retimed reminder was never acked: it is on the card, live.
    assert due_tray._read_acked_reminders() == []


def test_on_time_row_carries_no_late_line(make_tray, monkeypatch):
    events = {DUE_KEY: _due_event(reminder={"days_before": 0, "time": "11:59"})}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    assert row._late is False
    assert not row.late_row.isVisible()
    assert row.late_label.text() == ""
    assert row.accessibleDescription() == ""
    # A later round with a bigger clock keeps the row and never re-judges it.
    monkeypatch.setattr(icon, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(minutes=10))
    icon._evaluate_reminders()
    assert icon.reminder_card._rows[0] is row
    assert row._late is False
    assert not row.late_row.isVisible()


def test_midnight_relabel_moves_the_countdown(make_tray, monkeypatch):
    """A day boundary moves the countdown without touching the row: a yearly
    event tomorrow, led back to a fire time already past today, still fires
    and counts one day - then counts none on the event's own day."""
    events = {"0000-07-19": _due_event(reminder={"days_before": 1, "time": "09:00"})}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    assert row.days_remaining == 1
    next_day = FAKE_NOW + datetime.timedelta(days=1)  # the event's own day
    monkeypatch.setattr(icon, "_reminder_now", lambda: next_day)
    icon._evaluate_reminders()
    assert icon.reminder_card.row_count() == 1
    assert icon.reminder_card._rows[0] is row
    assert row.days_remaining == 0


# --- acknowledgments ---------------------------------------------------------------

def test_row_ack_button_acks_only_its_row(make_tray, monkeypatch):
    events = {DUE_KEY: _due_event(),
              "0000-07-18": _due_event(text="yearly")}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    assert icon.reminder_card.row_count() == 2
    row = icon.reminder_card._rows[0]
    row.ack_button.click()
    assert icon.reminder_card.row_count() == 1
    assert engine.parse_ack_id(icon._read_acked_reminders()[0])[0] == row.key
    # The other row survives, still unacked.
    assert icon.reminder_card._rows[0].key != row.key
    assert icon.reminder_card.ack_ids() not in ([], icon._read_acked_reminders())


def test_ack_all_acks_every_row_and_hides_the_card(make_tray, monkeypatch):
    events = {DUE_KEY: _due_event(),
              "0000-07-18": _due_event(text="yearly")}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    icon.reminder_card.ack_all_button.click()
    assert icon.reminder_card.row_count() == 0
    assert not icon.reminder_card.isVisible()
    assert len(icon._read_acked_reminders()) == 2


def test_stale_ack_ids_are_refused(due_tray):
    """An id not currently due (already acked) never enters the store twice."""
    _boot_due(due_tray)
    stale = engine.ack_id(DUE_KEY, FAKE_TODAY, DUE_REMINDER)
    due_tray._ack_reminder_ids([stale])
    assert due_tray._read_acked_reminders() == [stale]
    # A second pass over the same id adds nothing.
    due_tray._ack_reminder_ids([stale])
    assert due_tray._read_acked_reminders() == [stale]


# --- the jump action -----------------------------------------------------------------

def test_jump_shows_the_occurrence_without_acking(due_tray):
    row = _boot_due(due_tray)
    row.jump_button.click()
    assert due_tray.calendar_widget.isVisible()
    assert due_tray.calendar_widget.display_date.year == 1404
    assert due_tray.calendar_widget.display_date.month == 7
    assert due_tray.calendar_widget.selected_date == jdatetime.date(1404, 7, 18)
    assert due_tray._read_acked_reminders() == []
    assert due_tray.reminder_card.row_count() == 1


def test_jump_clamps_an_out_of_range_year(due_tray):
    """An imported event beyond the calendar's range still opens the popup,
    on the nearest browsable year of the occurrence's month, its day
    selected."""
    row = _boot_due(due_tray)
    row.jump_requested.emit(DUE_KEY, jdatetime.date(1700, 3, 2))
    assert due_tray.calendar_widget.isVisible()
    assert due_tray.calendar_widget.display_date.year == APP_CONFIG.SUPPORTED_MAX_YEAR
    assert due_tray.calendar_widget.selected_date \
        == jdatetime.date(APP_CONFIG.SUPPORTED_MAX_YEAR, 3, 2)


# --- the minute tick -----------------------------------------------------------------

def test_minute_tick_slot_evaluates(due_tray):
    # Before the gate opens the tick stays silent: no card, no acks.
    due_tray._on_minute_tick_reminders()
    assert due_tray.reminder_card is None
    due_tray._on_reminder_startup_check()
    assert due_tray.reminder_card.row_count() == 1


def test_gate_keeps_the_pre_boot_rounds_silent(make_tray, monkeypatch):
    icon = make_tray({DUE_KEY: _due_event()})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._evaluate_reminders()
    icon._on_minute_tick_reminders()
    assert icon.reminder_card is None
    assert icon._read_acked_reminders() == []
    icon._on_reminder_startup_check()
    assert icon.reminder_card.row_count() == 1


# --- the card widget itself -----------------------------------------------------------

def _due(key, occ, text="Doctor", days_before=0, hhmm="09:00",
         fire_at=None, days_remaining=0):
    """One collapsed card item for a due reminder: the tests address the
    card's presentation surface, so the per-day row the engine returns is
    folded the same way the controller folds its due set."""
    reminder = {"days_before": days_before, "time": hhmm}
    if fire_at is None:
        fire_at = datetime.datetime.combine(occ.togregorian(),
                                            datetime.time(*map(int, hhmm.split(":"))))
    row = engine.DueReminder(key=key, occurrence=occ, text=text, fire_at=fire_at,
                             ack_id=engine.ack_id(key, occ, reminder),
                             days_remaining=days_remaining)
    return engine.collapse_due([row])[0]


def test_card_reconcile_appends_and_hides_when_empty(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    assert card.row_count() == 1
    assert card.ack_ids() == [first.ids[0]]
    card.reconcile([], FAKE_NOW)
    assert card.row_count() == 0
    assert not card.isVisible()


def test_card_reconcile_replaces_by_identity_before_dropping(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, hhmm="09:00",
                 fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    # The same identity under new settings (a still-due retimed reminder):
    # the row is replaced, not dropped-and-appended.
    retimed = _due(DUE_KEY, FAKE_TODAY, hhmm="11:59",
                   fire_at=FAKE_NOW - datetime.timedelta(minutes=1))
    changed = card.reconcile([retimed], FAKE_NOW)
    assert changed is True
    assert card.row_count() == 1
    assert card.ack_ids() == [retimed.ids[0]]
    # A drop (the identity left the due set) also reports a change.
    assert card.reconcile([], FAKE_NOW) is True


def test_a_backlog_of_chain_days_collapses_into_one_row(qtbot):
    """Two chain days of one event due at once (a day the app was closed
    through) are ONE presentation row: its ids name both days in fire
    order, so acking the row acks both through one ask - and the card
    never shows the event twice. The card-level duplicate the per-day
    rows once risked (a survivor resurrected by a sibling's replacement)
    cannot arise from a collapsed due set: one identity, one item, one
    row."""
    card = ReminderCard()
    qtbot.addWidget(card)
    events = {CHAIN_KEY: {"text": "Doctor", "recurrence": RECURRENCE_NONE,
                          "remove_after_finish": False,
                          "reminder": dict(CHAIN_REMINDER)}}
    now = FAKE_NOW + datetime.timedelta(days=1)
    due = engine.due_reminders(events, now,
                               today=jdatetime.date(1404, 7, 19))
    card.reconcile(engine.collapse_due(due), FAKE_NOW)
    assert card.row_count() == 1
    assert card.ack_ids() == ["1404-07-20|1404-07-20|2|09:00",
                              "1404-07-20|1404-07-20|1|09:00"]
    row = card._rows[0]
    assert row.ids == ("1404-07-20|1404-07-20|2|09:00",
                       "1404-07-20|1404-07-20|1|09:00")
    received = []
    card.acknowledge_requested.connect(lambda ids: received.append(ids))
    row.ack_button.click()
    assert received == [["1404-07-20|1404-07-20|2|09:00",
                         "1404-07-20|1404-07-20|1|09:00"]]
    # The controller's re-check accepted both ids: the card empties.
    card.reconcile([], FAKE_NOW)
    assert card.row_count() == 0


def test_card_reconcile_relabel_only_reports_no_change(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    item = _due("0000-07-18", FAKE_TODAY, hhmm="09:00",
                fire_at=FAKE_NOW - datetime.timedelta(hours=3), days_remaining=1)
    card.reconcile([item], FAKE_NOW)
    row = card._rows[0]
    moved = _due(item.key, item.occurrence, hhmm="09:00",
                 fire_at=item.fire_at, days_remaining=0)
    assert card.reconcile([moved], FAKE_NOW) is False
    assert card._rows[0] is row
    assert row.days_remaining == 0


def test_card_reconcile_replaces_a_row_whose_text_was_reworded(qtbot):
    """An edited event re-enters the card under the same identity and the
    same id group: the row must take the fresh text over, not keep reading
    the old wording. The text label is plain text so a pasted markup token
    shows literally rather than rendering as rich text."""
    card = ReminderCard()
    qtbot.addWidget(card)
    item = _due(DUE_KEY, FAKE_TODAY, text="Doctor",
                fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([item], FAKE_NOW)
    row = card._rows[0]
    assert row.raw_text == "Doctor"
    assert row.text_label.textFormat() == Qt.TextFormat.PlainText
    assert row.late_row.parentWidget() is row
    assert not row.late_row.isWindow()

    reworded = _due(item.key, item.occurrence, text="Dentist <b>",
                    fire_at=item.fire_at)
    assert card.reconcile([reworded], FAKE_NOW) is True
    fresh = card._rows[0]
    assert fresh is not row
    assert fresh.raw_text == "Dentist <b>"
    assert fresh.text_label.textFormat() == Qt.TextFormat.PlainText
    assert "<b>" in fresh.text_label.text()
    assert card.reconcile([reworded], FAKE_NOW) is False


def test_a_plain_tick_never_relayouts_the_card(qtbot, monkeypatch):
    """A relabel-only round rewrites the countdown in place: tearing the
    layout down and re-adding every row each minute is what twitched the
    card, and re-connecting there stacked a second wiring onto the first."""
    card = ReminderCard()
    qtbot.addWidget(card)
    item = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3),
                days_remaining=1)
    card.reconcile([item], FAKE_NOW)
    row = card._rows[0]
    original_set_parent = type(row).setParent
    moves = []

    def spy_set_parent(self, parent):
        moves.append((self.key, parent))
        return original_set_parent(self, parent)

    monkeypatch.setattr(type(row), "setParent", spy_set_parent)
    adjusts = []
    monkeypatch.setattr(card, "adjustSize", lambda: adjusts.append(1))
    jumps = []
    card.jump_requested.connect(lambda key, occ: jumps.append(key))
    row.jump_button.click()
    assert jumps == [DUE_KEY]
    moved = _due(item.key, item.occurrence, hhmm="09:00",
                 fire_at=item.fire_at, days_remaining=0)
    assert card.reconcile([moved], FAKE_NOW) is False
    assert moves == []
    assert adjusts == []
    row.jump_button.click()
    assert jumps == [DUE_KEY, DUE_KEY]  # one emission per click, not two


def test_the_per_row_close_button_only_shows_with_two_rows(qtbot):
    """The ✕ means «this one, not the others»: with one row the «باشه»
    footer is the whole job, and a second row is what makes per-row closing
    worth having. Both crossings are live - a row dropping off hides it
    again."""
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    assert card._rows[0].ack_button.isHidden()
    second = _due("0000-07-18", FAKE_TODAY, text="yearly")
    card.reconcile([first, second], FAKE_NOW)
    assert [row.ack_button.isHidden() for row in card._rows] == [False, False]
    card.reconcile([first], FAKE_NOW)
    assert card._rows[0].ack_button.isHidden()


def test_the_row_close_button_says_what_it_does(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    second = _due("0000-07-18", FAKE_TODAY, text="yearly")
    card.reconcile([first, second], FAKE_NOW)
    row = card._rows[0]
    # TooltipButton stores the text (the themed tooltip reads it, Qt's own
    # toolTip() stays empty); the accessible name says it to screen readers.
    assert row.ack_button._tooltip_text == CLOSE_ROW_ACTION_NAME
    assert row.ack_button.accessibleName() == CLOSE_ROW_ACTION_NAME


def test_the_late_line_freezes_at_creation(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    late = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([late], FAKE_NOW)
    assert card._rows[0]._late is True
    assert card._rows[0].late_label.text() == "یادآوری برای ساعت\u00a0۰۹:۰۰ بود"
    on_time = _due("0000-07-18", FAKE_TODAY,
                   fire_at=FAKE_NOW - datetime.timedelta(seconds=30))
    card.reconcile([late, on_time], FAKE_NOW)
    assert [row._late for row in card._rows] == [True, False]
    assert [row.late_label.text() != "" for row in card._rows] == [True, False]


def test_the_late_line_adds_its_own_height_and_paints(qtbot):
    """The line sits under the date line and the card grows for it: the row's
    own hint carries it, the fitted viewport holds the whole row (no
    scrollbar), and the line's ink is really on the row."""
    card = ReminderCard()
    qtbot.addWidget(card)
    on_time = _due("0000-07-18", FAKE_TODAY,
                   fire_at=FAKE_NOW - datetime.timedelta(seconds=30))
    late = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    assert ReminderRow(late, FAKE_NOW).sizeHint().height() \
        > ReminderRow(on_time, FAKE_NOW).sizeHint().height()
    card.reconcile([late], FAKE_NOW)
    card.show()
    QApplication.processEvents()
    row = card._rows[0]
    assert card.rows_scroll.verticalScrollBar().maximum() == 0
    assert card.rows_scroll.viewport().height() >= row.sizeHint().height()
    assert row.late_label.height() >= row.late_label.minimumSizeHint().height()
    image = row.late_label.grab().toImage()
    inked = [x for x in range(image.width())
             if any(image.pixelColor(x, y).alpha() > 0
                    for y in range(image.height()))]
    assert len(inked) > 20


def test_card_signals_reach_the_controller_contract(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    item = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([item], FAKE_NOW)
    jumps = []
    acks = []
    card.jump_requested.connect(lambda key, occ: jumps.append((key, occ)))
    card.acknowledge_requested.connect(lambda ids: acks.append(ids))
    card._rows[0].jump_button.click()
    card._rows[0].ack_button.click()
    card.ack_all_button.click()
    assert jumps == [(DUE_KEY, FAKE_TODAY)]
    assert acks == [[item.ids[0]], [item.ids[0]]]


def test_card_window_shape(qtbot):
    """Frameless, non-activating, on top: a reminder must not steal focus
    from whatever the user is doing, and must not live in the taskbar."""
    card = ReminderCard()
    qtbot.addWidget(card)
    assert card.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert card.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert card.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)


def test_card_width_narrows_inside_a_narrow_work_area(qtbot):
    from PySide6.QtWidgets import QApplication
    card = ReminderCard(None, QApplication.primaryScreen())
    qtbot.addWidget(card)
    screen_geo = QApplication.primaryScreen().availableGeometry()
    assert card.width() == min(ReminderCard.CARD_WIDTH, screen_geo.width() - 40)


def test_the_capped_card_scrolls_past_the_cap(qtbot):
    """More reminders than the viewport can hold scroll instead of growing
    the card past the taskbar it anchors above - the rows cap bounds the
    card's height, the viewport sits exactly at the cap and the rail
    carries the overflow."""
    card = ReminderCard()
    qtbot.addWidget(card)
    card.reconcile([_due(f"key{i}", FAKE_TODAY) for i in range(8)], FAKE_NOW)
    card.show()
    assert card.rows_scroll.height() == card.rows_scroll.maximumHeight()
    assert card.rows_scroll.verticalScrollBar().maximum() > 0
    assert card.height() <= (card.rows_scroll.maximumHeight()
                             + ReminderCard.CHROME_RESERVE_PX)
    assert card.ack_all_button.isVisibleTo(card)


def test_a_few_rows_need_no_scroll(qtbot):
    """Below the cap the card is exactly its rows tall - the cap never
    pads a short card."""
    card = ReminderCard()
    qtbot.addWidget(card)
    card.reconcile([_due("key0", FAKE_TODAY), _due("key1", FAKE_TODAY)], FAKE_NOW)
    card.show()
    assert card.rows_scroll.verticalScrollBar().maximum() == 0
    assert card.rows_scroll.height() == card.rows_scroll.widget().sizeHint().height()
    assert card.height() < ReminderCard.ROWS_MAX_HEIGHT_PX


def test_the_card_shrinks_as_its_rows_leave(qtbot):
    """Rows leaving the card take their height with them: the viewport is
    the rows' own content, never the stale height taller rows grew - with
    one row left the card rides it instead of stretching that row to fill
    a viewport three rows had grown (the QScrollArea never shrinks its
    own viewport, so the fit is explicit)."""
    card = ReminderCard()
    qtbot.addWidget(card)
    card.reconcile([_due(f"key{i}", FAKE_TODAY) for i in range(3)], FAKE_NOW)
    card.show()
    tall = card.height()
    chrome = tall - card.rows_scroll.height()
    card.reconcile([_due("key0", FAKE_TODAY)], FAKE_NOW)
    content = card._rows[0].sizeHint().height()
    assert card.rows_scroll.height() == content
    assert card.height() == content + chrome
    assert card.height() < tall
    # The laid-out row settles one event pass later - and keeps its own
    # height instead of stretching to the old viewport.
    row = card._rows[0]
    qtbot.waitUntil(lambda: row.height() == row.sizeHint().height())


def test_the_capped_card_leaves_the_scroll_behind_as_rows_leave(qtbot):
    """A capped card that loses rows leaves the scroll behind too: past
    the cap the viewport sits at the cap with the rail carrying the
    overflow, under it the rail goes quiet and the card rides its rows."""
    card = ReminderCard()
    qtbot.addWidget(card)
    card.reconcile([_due(f"key{i}", FAKE_TODAY) for i in range(8)], FAKE_NOW)
    card.show()
    bar = card.rows_scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    chrome = card.height() - card.rows_scroll.height()
    card.reconcile([_due("key0", FAKE_TODAY)], FAKE_NOW)
    content = card._rows[0].sizeHint().height()
    assert card.rows_scroll.height() == content
    assert card.height() == content + chrome
    qtbot.waitUntil(lambda: bar.maximum() == 0)


def test_membership_transitions_keep_the_card_self_consistent(qtbot):
    """Every membership change in both directions leaves the card at a
    height its layout will never force-grow afterwards - the pending-growth
    race that used to push the positioned card under the taskbar."""
    card = ReminderCard()
    qtbot.addWidget(card)
    items = [_due(f"key{i}", FAKE_TODAY) for i in range(3)]
    card.reconcile(items[:1], FAKE_NOW)
    card.show()
    for count in (2, 3, 2, 1):
        card.reconcile(items[:count], FAKE_NOW)
        assert card.row_count() == count
        assert card.minimumSizeHint().height() <= card.height()


# --- S4: a dropped display entry must leave the visible surface ---------------------------

def _visible_display_entries(card):
    """The visible widgets of the card's rows host - rows and in-place
    confirmation lines, the two things ``_entries`` holds."""
    host = card.rows_scroll.widget()
    return [widget for widget in host.findChildren(QWidget)
            if widget.parentWidget() is host and widget.isVisible()
            and isinstance(widget, (ReminderRow, SnoozeConfirmation))]


def test_a_dropped_row_leaves_the_visible_surface_at_once(qtbot):
    """S4: a row that left ``_entries`` was only scheduled for deletion, so
    until the event loop's deferred delete it stayed a VISIBLE child of the
    rows host - a card showing 3 rows for 2 entries. A drop must hide it in
    the same pass; deletion still rides ``deleteLater``. Add, ack, snooze
    and undo all drop something."""
    card = ReminderCard()
    qtbot.addWidget(card)
    items = [_due(f"key{i}", FAKE_TODAY) for i in range(3)]
    card.reconcile(items[:2], FAKE_NOW)
    card.show()
    QApplication.processEvents()
    assert len(card._entries) == len(_visible_display_entries(card)) == 2

    # ack: one identity leaves the due set
    card.reconcile(items[:1], FAKE_NOW)
    QApplication.processEvents()
    assert len(card._entries) == len(_visible_display_entries(card)) == 1

    # snooze: the snoozed row's slot becomes a line in place, so the row it
    # replaces must leave the surface with it
    card.reconcile(items[:2], FAKE_NOW)
    QApplication.processEvents()
    snoozed = card._rows[0]
    card.begin_snooze_confirmation(FAKE_NOW + datetime.timedelta(minutes=10),
                                   FAKE_NOW, snoozed.ids)
    card.reconcile(items[1:2], FAKE_NOW)
    QApplication.processEvents()
    assert len(card._entries) == 2
    assert len(_visible_display_entries(card)) == 2
    line = next(entry for entry in card._entries
                if isinstance(entry, SnoozeConfirmation))

    # undo: the row walks back into the line's own slot and the line goes
    line.undo_button.click()
    card.reconcile(items[:2], FAKE_NOW)
    QApplication.processEvents()
    assert len(card._entries) == 2
    assert len(_visible_display_entries(card)) == 2
    assert not any(isinstance(entry, SnoozeConfirmation)
                   for entry in card._entries)

    # No geometry change: the card measures exactly as a card that never
    # carried the dropped widgets.
    fresh = ReminderCard()
    qtbot.addWidget(fresh)
    fresh.reconcile(items[:2], FAKE_NOW)
    fresh.show()
    QApplication.processEvents()
    assert card.height() == fresh.height()
    assert card.rows_scroll.height() == fresh.rows_scroll.height()


def test_a_replaced_row_leaves_no_ghost_behind(qtbot):
    """S4 on the id-group change (a chain's shrinking group, or a retimed
    reminder): the same identity is due under new ids, so the card takes
    the fresh item over in place - and the row it replaces must not stay a
    visible child beside its successor."""
    card = ReminderCard()
    qtbot.addWidget(card)
    events = {CHAIN_KEY: {"text": "Doctor", "recurrence": RECURRENCE_NONE,
                          "remove_after_finish": False,
                          "reminder": dict(CHAIN_REMINDER)}}
    now = FAKE_NOW + datetime.timedelta(days=1)
    due = engine.due_reminders(events, now,
                               today=jdatetime.date(1404, 7, 19))
    collapsed = engine.collapse_due(due)
    card.reconcile(collapsed, FAKE_NOW)
    card.show()
    QApplication.processEvents()
    assert len(card._entries) == len(_visible_display_entries(card)) == 1
    # The chain's earlier day is acked: the collapsed row is due under a
    # smaller id group, so the presentation row is replaced in place.
    assert card.reconcile(engine.collapse_due(due[1:]), FAKE_NOW) is True
    QApplication.processEvents()
    assert len(card._entries) == len(_visible_display_entries(card)) == 1
    assert card._rows[0].ids == (due[1].ack_id,)


def test_every_card_control_has_a_name_a_reader_can_announce(qtbot):
    """S5: the same walk over the reminder card - every control that takes
    focus answers a name, through its caption or the explicit name it
    already carries (the glyph buttons have no text a reader could read)."""
    card = ReminderCard()
    qtbot.addWidget(card)
    items = [_due(f"key{i}", FAKE_TODAY) for i in range(2)]
    card.reconcile(items, FAKE_NOW)
    card.show()
    QApplication.processEvents()
    assert unnamed_controls(card) == []
    row = card._rows[0]
    for button in (row.jump_button, row.snooze_button, row.ack_button):
        assert button.accessibleName().strip()


# --- the card and the calendar popup: decoupled ------------------------------------------

class _FakeSignal:
    """A connect-only stand-in for QScreen's geometry signal: the fake
    screen never moves, so nothing is stored to emit."""

    def connect(self, slot):
        pass


class _FakeScreen:
    """Stand-in for a QScreen: the positioning reads one call off it."""

    def __init__(self, geometry):
        self._geometry = geometry
        self.availableGeometryChanged = _FakeSignal()

    def availableGeometry(self):
        return self._geometry


def _boot_card(icon, monkeypatch, work):
    """Bring the card up over a due reminder and anchor it on ``work``."""
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    monkeypatch.setattr(icon, "_tray_screen", lambda: _FakeScreen(work))
    icon._position_reminder_card()
    return card


def test_calendar_geometry_changes_leave_the_card_alone(make_tray, monkeypatch):
    """The card never follows the calendar popup: show, move, resize and
    hide all leave its anchored geometry untouched - it owns the tray
    corner, and the popup opening over it is the popup's business."""
    icon = make_tray({DUE_KEY: _due_event()})
    work = QRect(0, 0, 800, 600)
    card = _boot_card(icon, monkeypatch, work)
    assert card.x() == work.right() - card.width() - REMINDER_CARD_EDGE_GAP_PX
    assert card.y() == work.bottom() - card.height() - REMINDER_CARD_EDGE_GAP_PX
    before = card.frameGeometry()
    popup = icon.calendar_widget
    popup.show()
    popup.setGeometry(440, 260, 340, 330)
    popup.move(100, 100)
    popup.resize(400, 400)
    popup.hide()
    assert card.frameGeometry() == before


class _GeometryWatch(QObject):
    """Every size/position Qt commits on the card, in order.

    Qt reports each geometry commit as a resize and/or a move event; the
    widget's rect read inside one is the state a paint would see. Hides are
    counted too: a card that goes down and comes back flashes on the
    desktop even when its settled geometry is right."""

    def __init__(self, card):
        super().__init__(card)
        self._card = card
        self.states = []
        self.hides = 0

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            self.states.append(self._card.geometry())
        elif event.type() == QEvent.Type.Hide:
            self.hides += 1
        return False


def test_a_growing_round_commits_one_geometry(make_tray, monkeypatch):
    """Q3: the card's size and its anchor move as ONE geometry change.

    Size and position used to be two commits about a millisecond apart, so
    the compositor could sample the new height at the old anchor - measured
    on the real desktop, the card hung 95 px below the work area
    (q3-findings section 2). Every state Qt reports inside the round must
    carry the settled bottom edge instead."""
    icon = make_tray({DUE_KEY: _due_event()})
    work = QRect(0, 0, 800, 600)
    card = _boot_card(icon, monkeypatch, work)
    _watch_pings(monkeypatch)
    one_row_height = card.height()
    watch = _GeometryWatch(card)
    card.installEventFilter(watch)

    first = _due(DUE_KEY, FAKE_TODAY,
                 fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    second = _due("1404-07-19", jdatetime.date(1404, 7, 19), text="Dentist",
                  days_before=1, hhmm="12:00", fire_at=FAKE_NOW,
                  days_remaining=1)
    icon._reconcile_reminder_card([first, second], FAKE_NOW)
    QApplication.processEvents()

    assert card.row_count() == 2
    assert card.height() > one_row_height
    assert card.y() == work.bottom() - card.height() - REMINDER_CARD_EDGE_GAP_PX
    settled_bottom = card.y() + card.height() - 1
    assert watch.states, "a taller card commits its geometry"
    off_anchor = [rect for rect in watch.states
                  if rect.y() + rect.height() - 1 != settled_bottom]
    assert off_anchor == []


def test_the_confirmation_round_trip_commits_only_anchored_geometry(
        make_tray, monkeypatch):
    """Q3: the snooze confirmation shrinks the card and the hold's end grows
    it back - the same one-geometry rule on both crossings.

    Restoring the header, the rows and «باشه» re-activates the card's layout,
    which used to resize the visible window at the old anchor before the
    positioned size landed. The card owns its height, so every state Qt
    commits across the round keeps the settled bottom edge."""
    icon = make_tray({DUE_KEY: _due_event()})
    work = QRect(0, 0, 800, 600)
    card = _boot_card(icon, monkeypatch, work)
    _watch_pings(monkeypatch)
    full_height = card.height()

    icon._snooze_reminder(list(card._rows[0].ids), "10m")
    QApplication.processEvents()
    assert card.confirmation_row.isVisible()
    assert card.height() < full_height
    assert card.y() == work.bottom() - card.height() - REMINDER_CARD_EDGE_GAP_PX

    watch = _GeometryWatch(card)
    card.installEventFilter(watch)
    # A reminder that becomes due while the line holds: it waits for the hold
    # to end, which is the growth back to the full surface.
    icon.event_service.add(jdatetime.date(1404, 7, 19), "Dentist",
                           recurrence=RECURRENCE_NONE,
                           reminder={"days_before": 1, "time": "12:00"})
    QApplication.processEvents()
    card._end_snooze_confirmation()
    QApplication.processEvents()

    assert card.rows_scroll.isVisible()
    settled_bottom = card.y() + card.height() - 1
    assert card.y() == work.bottom() - card.height() - REMINDER_CARD_EDGE_GAP_PX
    assert watch.states, "the grown card commits its geometry"
    off_anchor = [rect for rect in watch.states
                  if rect.y() + rect.height() - 1 != settled_bottom]
    assert off_anchor == []


def _spy_stacking(monkeypatch):
    """Record every ordering/raise the reconcile decides, class-wide."""
    calls = []
    monkeypatch.setattr(ReminderCard, "order_below",
                        lambda self, above: calls.append("under"))
    monkeypatch.setattr(ReminderCard, "raise_", lambda self: calls.append("raise"))
    return calls


def test_a_card_born_over_an_open_calendar_is_ordered_under_it_and_pings(
        make_tray, monkeypatch):
    """A reminder arriving mid-edit must never cover the calendar's own
    controls: the freshly shown card keeps its anchor, stays visible, and is
    ordered directly beneath the open popup - above every other program's
    window. The ping does not wait: the card IS on screen, only behind the
    calendar, and the user can drag the calendar aside."""
    icon = make_tray({DUE_KEY: _due_event()})
    calls = _spy_stacking(monkeypatch)
    pings = _watch_pings(monkeypatch)
    icon.calendar_widget.show()
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    assert icon.reminder_card.row_count() == 1
    assert calls == ["under"]
    assert pings == [1]
    assert icon.reminder_card.isVisible()
    icon.calendar_widget.hide()
    assert calls == ["under", "raise"]
    assert pings == [1]  # nothing was withheld, so nothing is paid twice
    assert icon.reminder_card.isVisible()


def test_the_temporary_band_does_not_stop_the_card_ordering_under_the_calendar(
        make_tray, monkeypatch):
    """P7 holds in both states: the popup's temporary band (F1a) is not the
    user's setting, and a reminder surfacing mid-edit still tucks under the
    calendar instead of covering the controls the user is typing in."""
    icon = make_tray({DUE_KEY: _due_event()})
    calls = _spy_stacking(monkeypatch)
    monkeypatch.setattr(calendar_window_module, "win32_set_topmost",
                        lambda hwnd, enabled: True)
    cal = icon.calendar_widget
    cal.set_always_on_top(False)
    cal.show()
    cal._show_event_input_widget(cal.current_date)
    assert cal.sub_window_topmost is True

    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()

    assert icon.reminder_card.row_count() == 1
    assert calls == ["under"]
    # The band is still the popup's, not the setting's.
    assert cal._always_on_top is False


def test_the_calendar_opening_over_a_live_card_orders_it_under_at_once(
        due_tray, monkeypatch):
    """K7's counterpart: a card ALREADY up when the user opens the calendar
    must be ordered beneath the popup at the popup's own open, not at some
    later surfaced round - the 3 s keep-alive would otherwise climb back
    over the popup, which is the one window that outranks the card."""
    _boot_due(due_tray)
    card = due_tray.reminder_card
    assert card._topmost_timer.isActive()
    due_tray.show_calendar()
    assert due_tray.calendar_widget.isVisible()
    assert card._below_calendar
    assert not card._topmost_timer.isActive()
    # The keep-alive's own tick changes nothing while the ordering stands.
    card._topmost_timer.timeout.emit()
    assert card._below_calendar
    due_tray.calendar_widget.hide()
    assert not card._below_calendar
    assert card._topmost_timer.isActive()


def test_a_row_change_under_an_open_calendar_stays_ordered_under(
        make_tray, monkeypatch):
    """The ordering is not just the birth round: a second reminder surfacing
    while the popup is still open is ordered under it again, never raised."""
    events = {DUE_KEY: _due_event(),
              "1404-07-19": _due_event(reminder={"days_before": 1, "time": "12:30"},
                                       text="Dentist")}
    icon = make_tray(events)
    calls = _spy_stacking(monkeypatch)
    icon.calendar_widget.show()
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    assert icon.reminder_card.row_count() == 1
    assert calls == ["under"]
    later = FAKE_NOW + datetime.timedelta(hours=1)
    monkeypatch.setattr(icon, "_reminder_now", lambda: later)
    icon._evaluate_reminders()
    assert icon.reminder_card.row_count() == 2
    assert calls == ["under", "under"]


def test_the_card_stays_inside_the_work_area_while_rows_come_and_go(make_tray,
                                                                   monkeypatch):
    """No bottom-taskbar assumption: rows arriving and rows being acked both
    leave the card's geometry inside the work area on all four edges."""
    events = {DUE_KEY: _due_event(),
              "0000-07-18": {"text": "yearly", "recurrence": RECURRENCE_YEARLY,
                             "remove_after_finish": False,
                             "reminder": {"days_before": 0, "time": "09:30"}},
              "0000-00-18": {"text": "monthly", "recurrence": RECURRENCE_MONTHLY,
                             "remove_after_finish": False,
                             "reminder": {"days_before": 0, "time": "09:50"}}}
    icon = make_tray(events)
    work = QRect(0, 0, 600, 400)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    monkeypatch.setattr(icon, "_tray_screen", lambda: _FakeScreen(work))
    icon._reminders_ready = True
    icon._evaluate_reminders()
    card = icon.reminder_card
    assert card.row_count() == 3

    def inside():
        frame = card.frameGeometry()
        return (frame.top() >= work.top() and frame.bottom() <= work.bottom()
                and frame.left() >= work.left()
                and frame.right() <= work.right())

    assert inside()
    icon._ack_reminder_ids(card.ack_ids()[:2])
    assert card.row_count() == 1
    assert inside()
    # A fresh session re-offers the acked reminders: the card grows back and
    # re-clamps upward off the same bottom-right anchor.
    icon._write_acked_reminders([])
    icon._evaluate_reminders()
    assert card.row_count() == 3
    assert inside()


# --- the topmost re-assert ------------------------------------------------------------

class _ZSeam:
    """Stands in for the typed Win32 Z seam; no window ever moves."""

    def __init__(self, ok=True, has_style=True):
        self.calls = []
        self.ok = ok
        self.has_style = has_style

    def move(self, hwnd, insert_after, flags):
        self.calls.append((hwnd, insert_after, flags))
        return self.ok

    def style(self, hwnd):
        return self.has_style


def _z_seam(monkeypatch, platform="win32", ok=True, has_style=True,
            covered=True, shell_popups=()):
    """Inject a recording typed-Z seam, the platform verdict and the
    covered-by-another-program verdict (with any shell popups above the
    card)."""
    seam = _ZSeam(ok=ok, has_style=has_style)
    seam.covered = covered
    seam.shell_popups = shell_popups
    seam.cover_calls = []

    def cover_verdict(hwnd):
        seam.cover_calls.append(hwnd)
        return reminder_card_module.CoverVerdict(
            foreign_cover=seam.covered,
            shell_popups=tuple(seam.shell_popups))

    monkeypatch.setattr(reminder_card_module, "win32_z_move", seam.move)
    monkeypatch.setattr(reminder_card_module, "win32_has_topmost_style",
                        seam.style)
    monkeypatch.setattr(reminder_card_module, "win32_cover_verdict",
                        cover_verdict)
    monkeypatch.setattr(reminder_card_module, "sys",
                        types.SimpleNamespace(platform=platform))
    return seam


def _shown_card(qtbot, monkeypatch, **kwargs):
    seam = _z_seam(monkeypatch, **kwargs)
    card = ReminderCard()
    qtbot.addWidget(card)
    item = _due(DUE_KEY, FAKE_TODAY,
                fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([item], FAKE_NOW)
    card.show()
    return card, seam


def _topmost_flags():
    return (reminder_card_module._SWP_NOMOVE
            | reminder_card_module._SWP_NOSIZE
            | reminder_card_module._SWP_NOACTIVATE)


def test_claim_topmost_stands_down_under_the_calendar_and_while_a_popup_is_open(
        qtbot, monkeypatch):
    """The card yields the band to the open calendar, and it must not climb
    over its own «بعداً» popup either: both states make a claim an order
    violation, not a repair."""
    card, seam = _shown_card(qtbot, monkeypatch)
    seam.calls.clear()

    card._below_calendar = True
    card._claim_topmost()
    assert seam.calls == []

    card._below_calendar = False
    card._popup_open = True
    card._claim_topmost()
    assert seam.calls == []

    card._popup_open = False
    card._claim_topmost()
    assert len(seam.calls) == 1
    assert seam.calls[0][1] == reminder_card_module.HWND_TOPMOST


def test_the_card_reasserts_topmost_on_show_and_on_a_new_row(qtbot, monkeypatch):
    """K7: a later always-on-top window can take the top spot. Showing the
    card and each row arriving while it is up re-claim it through the typed
    Win32 call - positionless, never activating."""
    card, seam = _shown_card(qtbot, monkeypatch)
    assert len(seam.calls) == 1
    hwnd, insert_after, flags = seam.calls[0]
    assert insert_after == reminder_card_module.HWND_TOPMOST
    assert flags == _topmost_flags()
    second = _due(AHEAD_KEY, FAKE_TODAY,
                  fire_at=FAKE_NOW - datetime.timedelta(hours=2))
    first = _due(DUE_KEY, FAKE_TODAY,
                 fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first, second], FAKE_NOW)
    assert card.row_count() == 2
    assert len(seam.calls) == 2


def test_a_raise_re_claims_topmost_at_once_and_once_more_from_a_timer(
        qtbot, monkeypatch):
    """The ordering under the calendar leaves the band to the popup, so the
    raise that ends it re-claims the band itself - immediately, and once more
    from a 0 ms child timer because a just-remapped window can refuse the
    style for a frame. The keep-alive's next tick is 3 s away."""
    card, seam = _shown_card(qtbot, monkeypatch)
    calendar = QWidget()
    qtbot.addWidget(calendar)
    card.order_below(calendar)
    seam.calls.clear()
    card.raise_()
    assert len(seam.calls) == 1
    assert seam.calls[0][1] == reminder_card_module.HWND_TOPMOST
    QTest.qWait(20)  # land the 0 ms re-settle
    assert len(seam.calls) == 2
    assert seam.calls[1][1] == reminder_card_module.HWND_TOPMOST


def test_the_tick_warns_once_per_show_when_the_style_stays_missing(
        qtbot, monkeypatch):
    """A card whose WS_EX_TOPMOST never sticks must say so exactly once per
    show - with its state - instead of failing silently; a repeat would only
    spam the log while the same state stands."""
    handler = _LogCapture()
    card_logger = logging.getLogger("ui.widgets.reminder_card")
    card_logger.addHandler(handler)
    try:
        card, seam = _shown_card(qtbot, monkeypatch, has_style=False)
        warnings = [line for line in handler.lines if "WS_EX_TOPMOST" in line]
        assert len(warnings) == 1
        assert "visible=True" in warnings[0]
        for _ in range(3):
            card._topmost_timer.timeout.emit()
        warnings = [line for line in handler.lines if "WS_EX_TOPMOST" in line]
        assert len(warnings) == 1
        card.hide()
        card.show()
        warnings = [line for line in handler.lines if "WS_EX_TOPMOST" in line]
        assert len(warnings) == 2
    finally:
        card_logger.removeHandler(handler)


def test_a_refused_z_move_is_a_debug_line_not_a_silent_no(monkeypatch):
    """The typed call's own verdict is read: a refusal names the Win32 error
    in the DEBUG log instead of vanishing."""
    import utils.ui_helpers as helpers

    if sys.platform != "win32":
        pytest.skip("the typed user32 is Windows-only")

    class _RefusingDll:
        def SetWindowPos(self, *args):
            return 0

    handler = _LogCapture()
    helpers_logger = logging.getLogger("utils.ui_helpers")
    previous_level = helpers_logger.level
    helpers_logger.setLevel(logging.DEBUG)
    helpers_logger.addHandler(handler)
    monkeypatch.setattr(helpers, "_typed_user32", lambda: _RefusingDll())
    try:
        assert helpers.win32_z_move(1234, helpers.HWND_TOPMOST, 0) is False
        assert any("SetWindowPos" in line and "GetLastError" in line
                   for line in handler.lines)
    finally:
        helpers_logger.removeHandler(handler)
        helpers_logger.setLevel(previous_level)


def test_the_ordering_under_the_calendar_rides_the_typed_call(qtbot, monkeypatch):
    """The card's ordering passes the CALENDAR's handle as the window to
    insert after - positionless and never activating - so the card lands in
    the calendar's own band, immediately below it. The ask rides the one
    typed call the raise rides too."""
    card, seam = _shown_card(qtbot, monkeypatch)
    calendar = QWidget()
    qtbot.addWidget(calendar)
    seam.calls.clear()
    card.order_below(calendar)
    assert len(seam.calls) == 1
    hwnd, insert_after, flags = seam.calls[0]
    assert hwnd == int(card.winId())
    assert insert_after == int(calendar.winId())
    assert flags == _topmost_flags()
    assert card._below_calendar
    assert not card._topmost_timer.isActive()


@pytest.mark.skipif(sys.platform != "win32",
                    reason="the declared prototype needs a real user32")
def test_the_typed_call_declares_its_signatures_once():
    """A bare ctypes call passes HWND_TOPMOST as a 32-bit int and loses it:
    the prototype is what makes the ask real. Declared once, reused."""
    import ctypes

    import utils.ui_helpers as helpers

    dll = helpers._typed_user32()
    assert dll is helpers._typed_user32()
    assert dll.SetWindowPos.argtypes == [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    assert dll.SetWindowPos.restype is ctypes.c_bool
    assert dll.GetWindowLongW.argtypes == [ctypes.c_void_p, ctypes.c_int]
    assert dll.GetWindowLongW.restype is ctypes.c_long


def test_the_topmost_timer_runs_only_while_visible_unacked_and_ordered_free(
        qtbot, monkeypatch):
    """The 3 s keep-on-top poll has exactly four conditions: the card is up,
    it has a row, it is not ordered under the calendar, and it owns no open
    popup of its own."""
    card, _ = _shown_card(qtbot, monkeypatch)
    assert card._topmost_timer.isActive()
    assert card._topmost_timer.interval() == ReminderCard.TOPMOST_REASSERT_MS
    calendar = QWidget()
    qtbot.addWidget(calendar)
    card.order_below(calendar)
    assert not card._topmost_timer.isActive()
    card.raise_()
    assert card._topmost_timer.isActive()
    card._begin_card_popup()
    assert not card._topmost_timer.isActive()
    card._end_card_popup()
    assert card._topmost_timer.isActive()
    card.hide()
    assert not card._topmost_timer.isActive()


def test_a_card_ordered_under_the_calendar_never_reclaims_the_top_spot(
        qtbot, monkeypatch):
    """While the card is ordered under the open calendar it must stay there:
    neither the call sites nor a timer tick may put it back on top."""
    card, seam = _shown_card(qtbot, monkeypatch)
    calendar = QWidget()
    qtbot.addWidget(calendar)
    card.order_below(calendar)
    before = len(seam.calls)
    card._reassert_topmost()
    card._topmost_timer.timeout.emit()
    assert len(seam.calls) == before
    card.raise_()
    assert len(seam.calls) > before
    assert all(call[1] == reminder_card_module.HWND_TOPMOST
               for call in seam.calls[before:])


def test_the_reassert_asks_only_when_another_program_covers_the_card(
        qtbot, monkeypatch):
    """The 3 s keep-alive is not a blind climb. Nothing above the card means
    no Win32 call at all; another program's window over it is what earns one
    - and that ask is still positionless."""
    card, seam = _shown_card(qtbot, monkeypatch, covered=False)
    seam.calls.clear()
    card._topmost_timer.timeout.emit()
    assert seam.cover_calls  # the tick asked the question
    assert seam.calls == []  # and asked Win32 for nothing
    seam.covered = True
    card._topmost_timer.timeout.emit()
    assert len(seam.calls) == 1
    assert seam.calls[0][1] == reminder_card_module.HWND_TOPMOST
    assert seam.calls[0][2] == _topmost_flags()


def test_a_card_popup_pauses_the_keep_alive(qtbot, monkeypatch):
    """An open popup of the card's own freezes the keep-alive: a tick during
    it must neither run nor re-assert, and closing the popup resumes both."""
    card, seam = _shown_card(qtbot, monkeypatch)
    assert card._topmost_timer.isActive()
    card._begin_card_popup()
    assert not card._topmost_timer.isActive()
    seam.calls.clear()
    card._reassert_topmost()
    card._topmost_timer.timeout.emit()
    assert seam.calls == []
    card._end_card_popup()
    assert card._topmost_timer.isActive()
    card._topmost_timer.timeout.emit()
    assert len(seam.calls) == 1


def test_the_snooze_menu_pauses_the_keep_alive_while_it_is_open(
        qtbot, monkeypatch):
    """P1's reported shape, through the real click path: the «بعداً» menu's
    own exec loop observes a card that is paused and that cannot re-assert
    even when asked mid-menu. Closing it resumes the keep-alive."""
    card, seam = _shown_card(qtbot, monkeypatch)
    row = card._rows[0]
    observed = {}
    real_build = row._build_snooze_menu

    def build():
        menu = real_build()

        def exec_(*args, **kwargs):
            observed["popup_open"] = card._popup_open
            observed["timer"] = card._topmost_timer.isActive()
            seam.calls.clear()
            card._reassert_topmost()  # the tick's own body, mid-menu
            observed["calls"] = list(seam.calls)
            return None

        menu.exec = exec_
        return menu

    row._build_snooze_menu = build
    row.snooze_button.click()

    assert observed == {"popup_open": True, "timer": False, "calls": []}
    assert card._popup_open is False
    assert card._topmost_timer.isActive()


def test_the_reassert_never_moves_the_card_or_takes_focus(qtbot, monkeypatch):
    """The Win32 ask is positionless: no move, no resize, no activation -
    and the card's own geometry and focus stay exactly as they were."""
    card, seam = _shown_card(qtbot, monkeypatch)
    card.move(120, 80)
    QApplication.processEvents()
    geometry = card.geometry()
    focus = QApplication.focusWidget()
    card._reassert_topmost()
    assert card.geometry() == geometry
    assert QApplication.focusWidget() is focus
    flags = seam.calls[-1][2]
    assert flags & reminder_card_module._SWP_NOMOVE
    assert flags & reminder_card_module._SWP_NOSIZE
    assert flags & reminder_card_module._SWP_NOACTIVATE


def test_a_non_windows_platform_never_calls_win32(qtbot, monkeypatch):
    """Off-Windows there is no topmost band to re-enter: the helper returns
    before touching a native window."""
    seam = _z_seam(monkeypatch, platform="linux")
    card = ReminderCard()
    qtbot.addWidget(card)
    item = _due(DUE_KEY, FAKE_TODAY,
                fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([item], FAKE_NOW)
    card.show()
    card.raise_()
    card._reassert_topmost()
    assert seam.calls == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only Win32 topmost")
def test_the_topmost_reassert_runs_on_windows(qtbot):
    """The real Win32 ask is invisible: no exception, no move, no focus
    change (the offscreen platform's handle may refuse it, which the helper
    swallows)."""
    card = ReminderCard()
    qtbot.addWidget(card)
    item = _due(DUE_KEY, FAKE_TODAY,
                fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([item], FAKE_NOW)
    card.show()
    card.move(40, 30)
    QApplication.processEvents()
    geometry = card.geometry()
    focus = QApplication.focusWidget()
    card._reassert_topmost()
    assert card.isVisible()
    assert card.geometry() == geometry
    assert QApplication.focusWidget() is focus


# --- the ping -------------------------------------------------------------------------------

def _watch_pings(monkeypatch):
    """Swap the controller's sound seam for a counter."""
    import core.app_controller as controller
    pings = []
    monkeypatch.setattr(controller, "play_reminder_sound", lambda: pings.append(1))
    return pings


class _LogCapture(logging.Handler):
    """Collect the controller's formatted records for one test."""

    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@contextlib.contextmanager
def _reminder_log():
    """Capture DEBUG round lines on the controller's own (non-propagating)
    logger; the module logs at INFO by default, so the level is raised for
    the duration and restored after."""
    target = logging.getLogger("core.app_controller")
    capture = _LogCapture()
    previous = target.level
    target.setLevel(logging.DEBUG)
    target.addHandler(capture)
    try:
        yield capture
    finally:
        target.removeHandler(capture)
        target.setLevel(previous)


def _round_line(capture):
    return next(text for text in capture.lines
                if text.startswith("reminder round:"))


def test_boot_prewarms_the_reminder_sound(make_tray, monkeypatch):
    """The start-up warm leaves the first card's ping with no cold registry
    read or wav read on the path that surfaces it."""
    import core.app_controller as controller
    calls = []
    monkeypatch.setattr(controller, "prewarm_reminder_sound",
                        lambda: calls.append(1))
    make_tray()
    assert calls == [1]


def test_boot_skips_the_reminder_sound_prewarm_when_it_is_disabled(
        make_tray, monkeypatch):
    """A muted reminder never warms audio the user turned off."""
    import core.app_controller as controller
    from utils.json_settings import JsonSettings

    calls = []
    monkeypatch.setattr(controller, "prewarm_reminder_sound",
                        lambda: calls.append(1))
    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    settings.setValue(APP_CONFIG.REMINDERS_SOUND_ENABLED_SETTING_KEY, False)
    make_tray()
    assert calls == []


def test_enabling_the_reminder_sound_prewarms_it(make_tray, monkeypatch):
    import core.app_controller as controller

    calls = []
    monkeypatch.setattr(controller, "prewarm_reminder_sound",
                        lambda: calls.append(1))
    icon = make_tray()
    assert calls == [1]
    icon._toggle_reminder_sound(False)
    assert calls == [1]
    icon._toggle_reminder_sound(True)
    assert calls == [1, 1]


def test_a_newly_surfaced_card_pings_once_before_it_is_shown(due_tray, monkeypatch):
    """The card is still hidden while the ping dispatches; it shows only
    after, so async playback overlaps the surface work."""
    ping_card_visible = []

    def ping():
        card = due_tray.reminder_card
        ping_card_visible.append(None if card is None else card.isVisible())

    monkeypatch.setattr("core.app_controller.play_reminder_sound", ping)
    due_tray._on_reminder_startup_check()
    assert ping_card_visible == [False]
    assert due_tray.reminder_card.isVisible()


def test_a_newly_surfaced_card_pings_before_it_is_positioned(due_tray, monkeypatch):
    order = []
    real_position = due_tray._position_reminder_card
    monkeypatch.setattr(due_tray, "_position_reminder_card",
                        lambda: (order.append("position"), real_position()))
    monkeypatch.setattr("core.app_controller.play_reminder_sound",
                        lambda: order.append("ping"))
    due_tray._on_reminder_startup_check()
    assert order == ["ping", "position"]
    assert due_tray.reminder_card.isVisible()


def test_a_failed_ping_still_shows_positions_and_raises_the_card(
        due_tray, monkeypatch):
    """A dispatch failure is logged and swallowed: the card's show, position
    and raise still run in the same round."""
    order = []

    def ping():
        order.append("ping")
        raise RuntimeError("no audio device")

    monkeypatch.setattr("core.app_controller.play_reminder_sound", ping)
    real_show = ReminderCard.show
    real_raise = ReminderCard.raise_
    monkeypatch.setattr(
        ReminderCard, "show",
        lambda self: (order.append("show"), real_show(self)))
    monkeypatch.setattr(
        ReminderCard, "raise_",
        lambda self: (order.append("raise"), real_raise(self)))
    monkeypatch.setattr(
        due_tray, "_position_reminder_card",
        lambda: order.append("position"))
    with _reminder_log() as capture:
        due_tray._on_reminder_startup_check()
    assert order == ["ping", "show", "position", "raise"]
    assert due_tray.reminder_card.isVisible()
    assert due_tray.reminder_card.row_count() == 1
    assert any("Reminder sound dispatch failed: no audio device" in line
               for line in capture.lines)


def test_several_fresh_rows_still_cost_one_ping(make_tray, monkeypatch):
    events = {DUE_KEY: _due_event(),
              "0000-07-18": {"text": "yearly", "recurrence": RECURRENCE_YEARLY,
                             "remove_after_finish": False,
                             "reminder": {"days_before": 0, "time": "10:30"}}}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    pings = _watch_pings(monkeypatch)
    icon._on_reminder_startup_check()
    assert icon.reminder_card.row_count() == 2
    assert pings == [1]


def test_a_relabel_only_round_does_not_ping(due_tray, monkeypatch):
    """Pings belong to newly surfaced rows: the same row kept on the card
    through a later round - a countdown relabel, not a surfacing - is
    silent, or every minute tick would beep."""
    due_tray._on_reminder_startup_check()
    pings = _watch_pings(monkeypatch)
    later = FAKE_NOW + datetime.timedelta(minutes=10)
    monkeypatch.setattr(due_tray, "_reminder_now", lambda: later)
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card.row_count() == 1
    assert pings == []


def test_a_retimed_row_replaces_and_pings(due_tray, monkeypatch):
    """A reminder retimed while its row shows re-arms under a new ack id;
    still inside its grace, the new row is a fresh surfacing and pings."""
    due_tray._on_reminder_startup_check()
    pings = _watch_pings(monkeypatch)
    due_tray.event_service.update_key(DUE_KEY, FAKE_TODAY, "Doctor",
                                      reminder={"days_before": 0, "time": "12:00"})
    row = due_tray.reminder_card._rows[0]
    assert engine.parse_ack_id(row.ids[0])[3] == "12:00"
    assert pings == [1]


def test_the_sound_toggle_silences_the_ping(due_tray, monkeypatch):
    """The tray row is the one off switch: the card still comes up, only
    the ping goes."""
    pings = _watch_pings(monkeypatch)
    due_tray._toggle_reminder_sound(False)
    due_tray._on_reminder_startup_check()
    assert due_tray.reminder_card.isVisible()
    assert pings == []


def test_the_round_log_names_the_popup_as_the_reason(make_tray, monkeypatch):
    """The DEBUG round line answers "it never showed up": a due row under an
    open popup says so, and reports that the ping played anyway."""
    icon = make_tray({DUE_KEY: _due_event()})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    with _reminder_log() as capture:
        icon.calendar_widget.show()
        icon._on_reminder_startup_check()
    line = _round_line(capture)
    assert "popup open" in line
    assert "due=1" in line and "ping=played" in line


def test_a_row_surfacing_under_the_popup_pings_at_once(make_tray, monkeypatch):
    """The card ordered under the open popup is still on screen, so a second
    row that becomes due while the popup is up pings with it - the sound is
    not held back to the popup's close."""
    events = {DUE_KEY: _due_event(),
              "1404-07-19": _due_event(reminder={"days_before": 1, "time": "12:30"},
                                       text="Dentist")}
    icon = make_tray(events)
    pings = _watch_pings(monkeypatch)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    assert pings == [1]
    icon.calendar_widget.show()
    later = FAKE_NOW + datetime.timedelta(hours=1)
    monkeypatch.setattr(icon, "_reminder_now", lambda: later)
    icon._evaluate_reminders()
    assert icon.reminder_card.row_count() == 2
    assert pings == [1, 1]  # the new row pings with the card it surfaced on
    icon.calendar_widget.hide()
    assert pings == [1, 1]  # nothing was withheld, so nothing is paid twice


def test_the_round_log_counts_what_withheld_a_due_row(make_tray, monkeypatch):
    """A due row silenced by the ack store is distinguishable from no
    reminder at all: the line reports the withheld count and "nothing due"."""
    icon = make_tray({DUE_KEY: _due_event()})
    icon.settings.setValue(APP_CONFIG.REMINDERS_ACKED_SETTING_KEY,
                           [engine.ack_id(DUE_KEY, FAKE_TODAY, DUE_REMINDER)])
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    with _reminder_log() as capture:
        icon._on_reminder_startup_check()
    line = _round_line(capture)
    assert "nothing due" in line
    assert "withheld_acked=1" in line


def test_the_round_log_says_no_reminders_for_an_empty_store(clock):
    with _reminder_log() as capture:
        clock._reminders_ready = True
        clock._evaluate_reminders()
    assert _round_line(capture).startswith("reminder round: no reminders")


def test_a_born_ack_is_logged_with_its_own_origin(clock):
    """The round line alone would read as a user ack; the born-ack line
    names the late-created reminder that was pre-acknowledged."""
    with _reminder_log() as capture:
        clock._reminders_ready = True
        clock.event_service.add(FAKE_TODAY, "Late",
                                reminder={"days_before": 0, "time": "11:00"})
    assert any(text.startswith("reminder born-ack: 1")
               for text in capture.lines)
    line = _round_line(capture)
    assert "nothing due" in line and "withheld_acked=1" in line


# --- snooze ------------------------------------------------------------------------

def test_snoozed_row_leaves_the_card_and_returns(due_tray, monkeypatch):
    """A snoozed row is withheld, not dropped: it leaves the card at once,
    stays gone a minute before its resurface time, and walks back in the
    moment the time arrives - without the «گذشته» tag, since the resurface
    was the user's own deferral, not lateness. The row's own fire time
    never moved."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    assert due_tray.reminder_card.row_count() == 0
    assert due_tray._read_snoozes() == {
        row.ids[0]: FAKE_NOW + datetime.timedelta(minutes=10)}
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(minutes=9))
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card.row_count() == 0
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(minutes=10))
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card.row_count() == 1
    assert due_tray.reminder_card._rows[0].ids == (row.ids[0],)
    assert due_tray.reminder_card._rows[0]._late is False
    assert due_tray.reminder_card._rows[0].late_label.text() == ""


def test_the_day_kind_snooze_lands_tomorrow_at_the_row_clock(make_tray,
                                                             monkeypatch):
    """«فردا» is tomorrow at the reminder's own fire clock, not now's: a
    noon lead-1 reminder snoozed late in the evening comes back the next
    noon - on the event day itself."""
    icon = make_tray({AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER)})
    monkeypatch.setattr(icon, "_reminder_now",
                        lambda: FAKE_NOW.replace(hour=23, minute=30))
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    icon._snooze_reminder(list(row.ids), engine.SNOOZE_DAY_KIND)
    assert icon._read_snoozes() == {
        row.ids[0]: datetime.datetime(2025, 10, 11, 12, 0)}


def test_the_card_narrows_the_menu_on_the_event_day(due_tray):
    """The controller pushes the engine's allowed kinds onto every row:
    on the event day at noon «فردا» is already gone, while the custom row
    still has today's remaining clocks."""
    row = _boot_due(due_tray)
    assert row._snooze_kinds == (engine.SNOOZE_MINUTES_KIND,
                                 engine.SNOOZE_HOUR_KIND)
    assert row._snooze_custom
    assert row.snooze_button.isVisibleTo(row)


def test_the_snooze_button_keeps_only_the_custom_row_late_on_the_event_day(
        due_tray, monkeypatch):
    """At 23:50 on the event day every fixed kind crosses midnight, so the
    kinds are gone - but today's last clocks are still ahead, and the
    custom row is exactly the choice that reaches them."""
    _boot_due(due_tray)
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW.replace(hour=23, minute=50))
    due_tray._evaluate_reminders()
    row = due_tray.reminder_card._rows[0]
    assert row._snooze_kinds == ()
    assert row._snooze_custom
    assert row.snooze_button.isVisibleTo(row)
    menu = row._build_snooze_menu()
    try:
        assert [action.text() for action in menu.actions()
                if not action.isSeparator()] == ["\u200f" + SNOOZE_CUSTOM_LABEL]
    finally:
        menu.deleteLater()


def test_the_snooze_button_hides_when_no_choice_survives(due_tray, monkeypatch):
    """At 23:59 the event day has spent its last clock and tomorrow is past
    the event: nothing at all is offered and the button hides outright
    instead of promising an empty menu."""
    _boot_due(due_tray)
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW.replace(hour=23, minute=59))
    due_tray._evaluate_reminders()
    row = due_tray.reminder_card._rows[0]
    assert row._snooze_kinds == ()
    assert not row._snooze_custom
    assert not row.snooze_button.isVisibleTo(row)


def test_the_day_before_the_event_every_kind_survives(make_tray, monkeypatch):
    """A lead-1 row snoozed at 23:55 the day before: even the hour step
    lands 00:55 ON the event day, so all three kinds stay offered."""
    icon = make_tray({AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER)})
    monkeypatch.setattr(icon, "_reminder_now",
                        lambda: FAKE_NOW.replace(hour=23, minute=55))
    icon._on_reminder_startup_check()
    assert icon.reminder_card._rows[0]._snooze_kinds == engine.SNOOZE_KINDS
    assert icon.reminder_card._rows[0]._snooze_custom


def test_a_custom_clock_snoozes_the_row_to_that_time(due_tray, monkeypatch):
    """«زمان دلخواه…» stores the user's own clock: the row leaves the card
    now, returns at that minute, and the confirmation names it - the line's
    wording comes from the two dates, so a custom target reads exactly like
    a kind landing on the same time."""
    row = _boot_due(due_tray)
    target = FAKE_NOW.replace(hour=14, minute=15)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_CUSTOM_KIND, target)
    assert due_tray._read_snoozes() == {row.ids[0]: target}
    card = due_tray.reminder_card
    assert card.row_count() == 0
    assert card.confirmation_label.text() == "تا ۱۴:۱۵ به تعویق افتاد"
    monkeypatch.setattr(due_tray, "_reminder_now", lambda: target)
    due_tray._evaluate_reminders()
    assert card.row_count() == 1
    assert card._rows[0]._late is False


def test_a_custom_clock_past_the_event_day_changes_nothing(due_tray):
    """The card greys an impossible clock, but its event loop can still
    move the minute underneath it: the ask re-checks the engine's honesty
    rule on the way in, so a stored-but-never-surfacing snooze cannot
    happen through this path either."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_CUSTOM_KIND,
                              FAKE_NOW + datetime.timedelta(days=1))
    assert due_tray._read_snoozes() == {}
    assert due_tray.reminder_card.row_count() == 1
    assert due_tray.reminder_card._rows[0].ids == (row.ids[0],)


def test_the_custom_row_turns_the_card_into_the_clock_strip(due_tray, qtbot):
    """The menu's custom row names no span, so the card itself becomes the
    clock strip: the rows, the header and «باشه» leave, one line carries the
    clock and the day it lands on, and «تعویق» stores exactly what the
    sentence named - its prefilled value is a live answer, one Enter away."""
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_custom_menu(row, card, qtbot)
    assert card._custom_active
    assert not card.header_row.isVisible()
    assert not card.rows_scroll.isVisible()
    assert card.custom_row.isVisible()
    # The row's own 09:00 already passed on the event day, so the strip opens
    # on the next live minute instead of a red greeting.
    assert card.custom_clock.time() == "12:01"
    assert card.custom_hint.text() == "امروز، ساعت\u00a0۱۲:۰۱"
    assert card.snooze_confirm_button.isEnabled()
    assert due_tray._read_snoozes() == {}
    QTest.mouseClick(card.snooze_confirm_button, Qt.MouseButton.LeftButton)
    target = FAKE_NOW.replace(minute=1)
    assert due_tray._read_snoozes() == {row.ids[0]: target}
    assert not card._custom_active
    assert card.row_count() == 0
    assert card.confirmation_label.text() == "تا ۱۲:۰۱ به تعویق افتاد"


def test_the_strip_refuses_a_clock_past_the_event_day(due_tray, qtbot):
    """The same honesty rule the menu uses decides on the strip: on the
    event day a clock that already passed can only land tomorrow, so the
    sentence turns red and «تعویق» greys - nothing is ever stored."""
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_custom_menu(row, card, qtbot)
    card.custom_clock._hour_cell.clear()
    QTest.keyClicks(card.custom_clock._hour_cell, "09")
    card.custom_clock._minute_cell.clear()
    QTest.keyClicks(card.custom_clock._minute_cell, "00")
    assert card.custom_clock.time() == "09:00"
    assert card.custom_hint.text() == reminder_card_module.SNOOZE_PAST_TEXT
    assert card.custom_hint.property("refused") is True
    assert not card.snooze_confirm_button.isEnabled()
    assert due_tray._read_snoozes() == {}


def test_a_dismissed_strip_changes_nothing(due_tray, qtbot):
    """«لغو» (or Esc) is no snooze: the row stays up, nothing is stored, and
    the card's own surface comes back."""
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_custom_menu(row, card, qtbot)
    QTest.mouseClick(card.snooze_cancel_button, Qt.MouseButton.LeftButton)
    assert not card._custom_active
    assert not card.custom_row.isVisible()
    assert card.header_row.isVisible()
    assert due_tray._read_snoozes() == {}
    assert card.row_count() == 1
    assert card.confirmation_label.text() == ""
    # Esc is «لغو»'s keyboard twin while the strip is up.
    _snooze_by_custom_menu(card._rows[0], card, qtbot)
    QTest.keyClick(card, Qt.Key.Key_Escape)
    assert not card._custom_active
    assert due_tray._read_snoozes() == {}


def _drain_deletes() -> None:
    """Run the deferred deletes a real event loop would have run.

    ``processEvents`` alone leaves them queued, which is how a widget the
    card had scheduled for deletion still answered on the next call and a
    real click crashed instead."""
    QApplication.processEvents()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    # A re-layout posted during the first pass lands now, so geometry read
    # back by a test is the surface the event loop actually settles on.
    QApplication.processEvents()


def _painted_fill(widget) -> QColor:
    """The colour a widget paints in its own top band, a few pixels in.

    A row's block wears a 1px hairline and a 10px radius, so the sample sits
    on the top edge's middle: past the border, off the corner, above the
    widget's first row of content."""
    pixmap = widget.grab()
    image = pixmap.toImage()
    ratio = pixmap.devicePixelRatio() or 1
    x = image.width() // 2
    y = min(int(round(4 * ratio)), image.height() - 1)
    return image.pixelColor(x, y)


def test_the_strip_takes_the_row_slot_on_a_multi_row_card(make_tray,
                                                          monkeypatch, qtbot):
    """F5 (a): the clock strip is one row's ask, not the whole card.

    A card still holding other rows keeps its header, its rows and «باشه»:
    the strip takes the asked row's own slot at that row's height, exactly
    the place the snooze line takes beside it, so nothing around the ask
    moves while the user picks a clock. Confirming hands the same slot to
    the confirmation line."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    assert card.row_count() == 2
    asked, survivor = card._rows
    asked_top = asked.mapTo(card, QPoint(0, 0)).y()
    survivor_top = survivor.mapTo(card, QPoint(0, 0)).y()
    asked_height = asked.height()
    card_height = card.height()

    _snooze_by_custom_menu(asked, card, qtbot)
    assert card._custom_active and card._custom_inline
    # The chrome and the untouched row stay; the strip replaced the ask.
    assert card.header_glyph.isVisibleTo(card)
    assert card.rows_scroll.isVisibleTo(card)
    assert card.ack_all_button.isVisibleTo(card)
    assert not card.confirmation_row.isVisibleTo(card)
    assert card.row_count() == 1
    assert card._rows == [survivor]
    assert card._entries[0] is card.custom_row
    assert survivor.mapTo(card, QPoint(0, 0)).y() == survivor_top
    assert card.custom_row.mapTo(card, QPoint(0, 0)).y() == asked_top
    assert card.custom_row.height() == asked_height
    # One row swapped for one row: the card itself never re-sized.
    assert card.height() == card_height
    # «تعویق» hands the same slot to the line and stores the clock.
    QTest.mouseClick(card.snooze_confirm_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert not card._custom_active
    assert icon._read_snoozes() != {}
    line = card._entries[0]
    assert isinstance(line, SnoozeConfirmation)
    assert line.mapTo(card, QPoint(0, 0)).y() == asked_top
    assert line.height() == asked_height
    assert card.ack_all_button.isVisibleTo(card)
    assert card.header_glyph.isVisibleTo(card)


@pytest.mark.parametrize("shape", ["lone", "inline"])
@pytest.mark.parametrize("action", ["confirm", "cancel"])
def test_pointer_strip_actions_leave_no_keyboard_focus_ring(
        make_tray, monkeypatch, qtbot, shape, action):
    """A mouse-driven «تعویق»/«لغو» never hands focus to a ringed control.

    Hiding the focused strip button would make Qt advance focus with
    TabFocusReason - outlining «بازگردانی» on the line, or landing on a
    row's «نمایش در تقویم» glyph. Pointer-driven focus is cleared instead."""
    events = {DUE_KEY: _due_event()}
    if shape == "inline":
        events[AHEAD_KEY] = _due_event(reminder=AHEAD_REMINDER,
                                       text="Bank")
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    asked = card._rows[0]
    card.activateWindow()
    QApplication.setActiveWindow(card)
    QApplication.processEvents()
    _snooze_by_custom_menu(asked, card, qtbot)
    card.activateWindow()
    QApplication.setActiveWindow(card)
    QApplication.processEvents()
    button = (card.snooze_confirm_button if action == "confirm"
              else card.snooze_cancel_button)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    if action == "confirm":
        assert icon._read_snoozes() != {}
    else:
        assert not card._custom_active
        assert icon._read_snoozes() == {}
    assert not any(control.hasFocus()
                   for control in card.findChildren(QWidget))
    assert not any(control.property("keyboardFocused") is True
                   for control in card.findChildren(QWidget))


def test_the_strip_wears_the_row_block_it_replaces(make_tray, monkeypatch,
                                                    qtbot):
    """The strip keeps the replaced row's block on screen.

    Its fill, its hairline and its radius are the row's own, so the ask reads
    as that block changing what it asks. A bare container left the row's
    background missing the moment the strip arrived - the click looked like
    it deleted the row's panel and left text floating on the card."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    asked, survivor = card._rows
    _snooze_by_custom_menu(asked, card, qtbot)
    _drain_deletes()
    strip = card.custom_row
    assert strip.inline
    fill = QColor(APP_CONFIG.get_current_palette()["INPUT_BG_COLOR"])
    assert _painted_fill(strip) == fill
    # The surviving row is the reference: one block, one fill.
    assert _painted_fill(survivor) == fill
    assert "border-radius: 10px" in strip.styleSheet()


def test_the_lone_strip_prints_on_the_card_not_in_a_block(due_tray, qtbot):
    """A lone row's strip IS the surface, like the line that follows it.

    There is no sibling row to keep the block's shape, and the card-level
    confirmation line beside it prints on the card's own fill - so the strip
    paints nothing of its own."""
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_custom_menu(row, card, qtbot)
    QApplication.processEvents()
    assert card._custom_active and not card._custom_inline
    assert not card.custom_row.inline
    sheet = card.custom_row.styleSheet()
    assert "background: transparent" in sheet
    assert APP_CONFIG.get_current_palette()["INPUT_BG_COLOR"] not in sheet


def test_a_theme_change_with_the_strip_open_restyles_it(make_tray,
                                                      monkeypatch, qtbot):
    """The strip is one of the card's entries while it holds a slot, so the
    card's own restyle pass must reach it rather than answering a container
    that has no styling of its own."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    asked, _survivor = card._rows
    _snooze_by_custom_menu(asked, card, qtbot)
    _drain_deletes()
    card.update_styles()
    light = APP_CONFIG.SYSTEM_LIGHT_THEME
    APP_CONFIG.set_theme(light)
    try:
        card.update_styles()
        assert QColor(APP_CONFIG.get_current_palette()["INPUT_BG_COLOR"]) \
            == _painted_fill(card.custom_row)
    finally:
        APP_CONFIG.set_theme(APP_CONFIG.Theme.DARK)


def test_cancelling_an_inline_strip_restores_the_row_in_its_slot(
        make_tray, monkeypatch, qtbot):
    """«لغو» on the in-place strip puts the row back where it was, not at the
    end of the list.

    The deferred deletes run between the two clicks, the way a real event
    loop runs them: the strip replaced the row's slot, and the row has to
    survive out of the layout to come back (it used to be scheduled for
    deletion with the slot, so the cancel answered a dead widget)."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    asked, survivor = card._rows
    asked_top = asked.mapTo(card, QPoint(0, 0)).y()
    card_height = card.height()
    _snooze_by_custom_menu(asked, card, qtbot)
    _drain_deletes()
    assert card._custom_active and card._custom_inline
    QTest.mouseClick(card.snooze_cancel_button, Qt.MouseButton.LeftButton)
    _drain_deletes()
    assert not card._custom_active
    assert not card._custom_inline
    assert card.row_count() == 2
    assert card._rows == [asked, survivor]
    assert card._entries == [asked, survivor]
    assert asked.mapTo(card, QPoint(0, 0)).y() == asked_top
    assert card.height() == card_height
    assert icon._read_snoozes() == {}


def test_confirming_a_lone_strip_never_commits_the_full_card_between(
        due_tray, monkeypatch, qtbot):
    """The lone strip hands its surface straight to the line it earned.

    Restoring the rows first sized the window to the full card and then back
    down to the line inside one call - the card jumped under the user's
    hand. The strip's surface is the one size the card commits."""
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_custom_menu(row, card, qtbot)
    QApplication.processEvents()
    strip_height = card.height()
    applied = []
    original = ReminderCard._apply_card_size

    def spy(instance, height):
        applied.append(int(height))
        original(instance, height)

    monkeypatch.setattr(ReminderCard, "_apply_card_size", spy)
    QTest.mouseClick(card.snooze_confirm_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert card._confirmation_active
    assert applied, "the confirmation never committed a size"
    assert set(applied) == {strip_height}
    assert card.height() == strip_height


def test_the_strip_and_the_lone_line_cost_the_same_height(due_tray, qtbot):
    """F5 (b): on a card holding one row, picking a clock and then reading
    the line that confirms it are two states of one window.

    The strip is one row tall and so is the card-level confirmation line;
    they are pinned to each other, because a card that jumped between them
    read as two different windows."""
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_custom_menu(row, card, qtbot)
    QApplication.processEvents()
    assert card._custom_active and not card._custom_inline
    strip_height = card.height()
    assert card.custom_row.height() == card.confirmation_row.sizeHint().height()
    QTest.mouseClick(card.snooze_confirm_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert card._confirmation_active
    assert card.height() == strip_height
    assert card.confirmation_row.height() == strip_height - card.layout().contentsMargins().top() \
        - card.layout().contentsMargins().bottom()


def test_the_strip_sentence_is_never_clipped(due_tray, qtbot):
    """The refusal is the strip's longest sentence, and the strip's width is
    the row's: the label is given the words it needs rather than a rect that
    slices them (the sentence used to run under the buttons).

    The clock's own day wording is measured beside it, since both share the
    one label."""
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_custom_menu(row, card, qtbot)
    QApplication.processEvents()
    _assert_strip_sentence_fits(card)


def test_the_inline_strip_sentence_is_never_clipped(make_tray, monkeypatch,
                                                    qtbot):
    """The same sentence in the narrower shape.

    Inside the rows list the strip loses the list's rail column on top of the
    card's own margins, so the inline strip is the width that actually has to
    hold the refusal - and it is the one the user meets with two reminders
    due."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    asked, _survivor = card._rows
    _snooze_by_custom_menu(asked, card, qtbot)
    _drain_deletes()
    assert card._custom_inline
    _assert_strip_sentence_fits(card)


def _assert_strip_sentence_fits(card):
    """Both the live wording and the refusal, at their own measured widths."""
    hint = card.custom_hint
    for hour, minute in (("09", "00"), ("14", "30")):
        hint.setText("")
        card.custom_clock._hour_cell.clear()
        QTest.keyClicks(card.custom_clock._hour_cell, hour)
        card.custom_clock._minute_cell.clear()
        QTest.keyClicks(card.custom_clock._minute_cell, minute)
        QApplication.processEvents()
        assert hint.text()
        needed = hint.fontMetrics().horizontalAdvance(hint.text())
        widths = {
            "hint": hint.width(), "needed": needed,
            "strip": card.custom_row.width(),
            "glyph": card.custom_glyph.width(),
            "clock": card.custom_clock.width(),
            "confirm": card.snooze_confirm_button.width(),
            "cancel": card.snooze_cancel_button.width(),
            "spacing": card.custom_row.layout().spacing(),
            "inline": card._custom_inline,
        }
        assert hint.width() >= needed, widths


def test_the_ack_button_leaves_when_every_row_is_a_confirmation_line(
        make_tray, monkeypatch):
    """F5 (c): «باشه» acknowledges ROWS, so a card whose every row has been
    snoozed into its own line has nothing left for it to do - the button
    leaves rather than sitting there dead.

    A row walking back in brings it with it."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 2500)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    first, second = card._rows
    icon._snooze_reminder(list(first.ids), engine.SNOOZE_MINUTES_KIND)
    QApplication.processEvents()
    assert card.ack_all_button.isVisibleTo(card)
    icon._snooze_reminder(list(second.ids), engine.SNOOZE_MINUTES_KIND)
    QApplication.processEvents()
    assert card.row_count() == 0
    assert not card.footer_row.isVisibleTo(card)
    assert not card.ack_all_button.isVisibleTo(card)
    assert card.isVisible()  # the lines still need reading
    QTest.mouseClick(card._entries[0].undo_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert card.row_count() == 1
    assert card.footer_row.isVisibleTo(card)
    assert card.ack_all_button.isVisibleTo(card)


def test_a_minute_tick_leaves_an_open_strip_alone(make_tray, monkeypatch,
                                                   qtbot):
    """The clock is open when the minute fires: the card's own round must
    not append the row the strip stands for beside it.

    The strip holds that row's slot, so its identity is spent for the round -
    before this, the tick saw a due row with no entry and appended a second
    copy, growing the card by a row under the user's hands."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    asked, survivor = card._rows
    _snooze_by_custom_menu(asked, card, qtbot)
    QApplication.processEvents()
    height = card.height()
    strip_height = card.custom_row.height()
    icon._evaluate_reminders()
    QApplication.processEvents()
    assert card._custom_active and card._custom_inline
    assert card.row_count() == 1
    assert card._rows == [survivor]
    assert card._entries[0] is card.custom_row
    assert card.custom_row.height() == strip_height
    assert card.height() == height


def test_a_retimed_reminder_retires_its_open_strip(make_tray, monkeypatch,
                                                    qtbot):
    """The reminder changes under the open clock: the ids the strip carries
    can no longer be snoozed, so the strip leaves and the fresh row takes
    over (the controller's stale re-check would refuse the pick anyway).

    A strip whose row left the due set altogether goes with it the same way -
    an ask has nothing to remember once its subject is gone, unlike the
    snooze line standing for an act already performed. Driven from the real
    «بعداً» menu, so the strip's focus has to leave with it."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    card.activateWindow()
    QApplication.setActiveWindow(card)
    QApplication.processEvents()
    asked = next(row for row in card._rows if row.key == DUE_KEY)
    _snooze_by_custom_menu(asked, card, qtbot)
    QApplication.processEvents()
    assert card._custom_active and card._custom_inline
    assert card.custom_clock._hour_cell.hasFocus()
    icon.event_service.update_key(
        DUE_KEY, FAKE_TODAY, "Doctor",
        reminder={"days_before": 0, "time": "11:59"})
    QApplication.processEvents()
    _drain_deletes()
    retimed_id = "1404-07-18|1404-07-18|0|11:59"
    assert not card._custom_active
    assert not card._custom_inline
    assert not card.custom_row.isVisibleTo(card)
    assert card.row_count() == 2
    assert set(card.ack_ids()) == {
        "1404-07-19|1404-07-19|1|12:00", retimed_id}
    # The card is a rows card again, not a strip or a dead surface.
    assert card.rows_scroll.isVisibleTo(card)
    assert card.header_glyph.isVisibleTo(card)
    assert not card.custom_clock._hour_cell.hasFocus()
    # The strip itself survives for the next ask (the card owns it).
    assert card.custom_row.parent() is card
    # Now the identity leaves the due set while its clock is open.
    again = next(row for row in card._rows if row.key == AHEAD_KEY)
    _snooze_by_custom_menu(again, card, qtbot)
    QApplication.processEvents()
    assert card._custom_active
    assert card.custom_clock._hour_cell.hasFocus()
    icon.event_service.delete_key(AHEAD_KEY)
    QApplication.processEvents()
    _drain_deletes()
    assert not card._custom_active
    assert not card.custom_row.isVisibleTo(card)
    assert card.row_count() == 1
    assert card.ack_ids() == [retimed_id]
    assert not card.custom_clock._hour_cell.hasFocus()
    fresh = card._rows[0]
    assert fresh.isVisibleTo(card)
    assert fresh.mapTo(card, QPoint(0, 0)).y() >= 0
    assert fresh.mapTo(card, QPoint(0, 0)).y() + fresh.height() <= card.height()


def test_a_second_custom_ask_restores_the_first_rows_slot(
        make_tray, monkeypatch, qtbot):
    """Opening another row's custom clock while a strip already holds a slot
    puts the first row back and moves the one reusable strip into the new
    slot, so the entries never contain the strip twice and cancelling still
    restores both rows."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    card.activateWindow()
    QApplication.setActiveWindow(card)
    QApplication.processEvents()
    first, second = card._rows
    first_top = first.mapTo(card, QPoint(0, 0)).y()
    second_top = second.mapTo(card, QPoint(0, 0)).y()
    first_height = first.height()
    second_height = second.height()
    card_height = card.height()
    _snooze_by_custom_menu(first, card, qtbot)
    assert card._custom_active and card._custom_inline
    assert card._entries == [card.custom_row, second]
    assert card._rows == [second]
    assert card.custom_clock._hour_cell.hasFocus()
    assert card.custom_row.mapTo(card, QPoint(0, 0)).y() == first_top
    assert card.custom_row.height() == first_height
    assert card.height() == card_height
    _snooze_by_custom_menu(second, card, qtbot)
    QApplication.processEvents()
    assert card._custom_active and card._custom_inline
    assert card._entries == [first, card.custom_row]
    assert card._entries.count(card.custom_row) == 1
    assert card._rows == [first]
    assert card._custom_subject == (second.key, second.occurrence)
    assert card.custom_clock._hour_cell.hasFocus()
    assert card.custom_row.mapTo(card, QPoint(0, 0)).y() == second_top
    assert card.custom_row.height() == second_height
    assert card.height() == card_height
    QTest.mouseClick(card.snooze_cancel_button, Qt.MouseButton.LeftButton)
    _drain_deletes()
    assert not card._custom_active and not card._custom_inline
    assert card._entries == [first, second]
    assert card.row_count() == 2
    assert not card.custom_row.isVisibleTo(card)
    assert first.isVisibleTo(card) and second.isVisibleTo(card)
    assert first.mapTo(card, QPoint(0, 0)).y() == first_top
    assert second.mapTo(card, QPoint(0, 0)).y() == second_top
    assert first.height() == first_height and second.height() == second_height
    assert card.height() == card_height
    assert not card.custom_clock._hour_cell.hasFocus()
    assert not card.custom_clock._minute_cell.hasFocus()


@pytest.mark.parametrize("change", ["removed", "retimed"])
def test_a_changed_subject_retires_a_lone_custom_strip(
        make_tray, monkeypatch, qtbot, change):
    """A lone strip owns the whole surface but leaves its row in entries;
    reconcile still retires the ask when that subject leaves the due set or
    is retimed, so fresh due rows are not hidden behind an obsolete strip.

    Opened from the real «بعداً» menu, so the deferred choice lands the
    keyboard on the clock; retiring it clears that focus before the strip
    hides and leaves the fresh rows card laid out in the surface."""
    icon = make_tray({DUE_KEY: _due_event()})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    card.activateWindow()
    QApplication.setActiveWindow(card)
    QApplication.processEvents()
    row = card._rows[0]
    _snooze_by_custom_menu(row, card, qtbot)
    QApplication.processEvents()
    assert card._custom_active and not card._custom_inline
    assert card.custom_clock._hour_cell.hasFocus()
    assert card.custom_row.isVisibleTo(card)
    assert not card.rows_scroll.isVisibleTo(card)
    if change == "removed":
        icon.event_service.add(jdatetime.date(1404, 7, 19), "Bank",
                               RECURRENCE_NONE, False,
                               reminder=dict(AHEAD_REMINDER))
        icon.event_service.delete_key(DUE_KEY)
        expected_ids = ("1404-07-19|1404-07-19|1|12:00",)
    else:
        icon.event_service.update_key(
            DUE_KEY, FAKE_TODAY, "Doctor",
            reminder={"days_before": 0, "time": "11:59"})
        expected_ids = ("1404-07-18|1404-07-18|0|11:59",)
    QApplication.processEvents()
    _drain_deletes()
    assert not card._custom_active and not card._custom_inline
    assert not card.custom_row.isVisibleTo(card)
    assert card.row_count() == 1
    assert card.ack_ids() == list(expected_ids)
    assert card.rows_scroll.isVisibleTo(card)
    assert card.header_glyph.isVisibleTo(card)
    assert not card.custom_clock._hour_cell.hasFocus()
    fresh = card._rows[0]
    assert fresh.isVisibleTo(card)
    fresh_top = fresh.mapTo(card, QPoint(0, 0)).y()
    assert fresh_top >= 0
    assert fresh_top + fresh.height() <= card.height()


def test_confirming_an_expired_strip_refreshes_before_emitting(due_tray,
                                                               monkeypatch,
                                                               qtbot):
    """The clock the strip was opened against is fixed, so a minute that
    moved under it leaves the stale 'today' sentence and an enabled button.
    Confirmation re-validates against the live controller clock first: the
    entered clock stays, the refusal replaces the sentence, «تعویق» greys
    and nothing is emitted or stored."""
    clock = {"now": FAKE_NOW}
    monkeypatch.setattr(due_tray, "_reminder_now", lambda: clock["now"])
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_custom_menu(row, card, qtbot)
    assert card._custom_active
    assert card.custom_clock.time() == "12:01"
    assert card.custom_hint.text() == "امروز، ساعت\u00a0۱۲:۰۱"
    assert card.snooze_confirm_button.isEnabled()
    clock["now"] = FAKE_NOW.replace(minute=2)
    QTest.mouseClick(card.snooze_confirm_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert card._custom_active
    assert card.custom_clock.time() == "12:01"
    assert card.custom_hint.text() == reminder_card_module.SNOOZE_PAST_TEXT
    assert card.custom_hint.property("refused") is True
    assert not card.snooze_confirm_button.isEnabled()
    assert due_tray._read_snoozes() == {}


def test_a_minute_round_refreshes_an_open_strip_against_the_live_clock(
        due_tray, monkeypatch, qtbot):
    """A reconcile round while the strip is open re-derives its target day,
    hint and button from the controller's current clock, keeping the entered
    clock and leaving no stored snooze behind."""
    clock = {"now": FAKE_NOW}
    monkeypatch.setattr(due_tray, "_reminder_now", lambda: clock["now"])
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_custom_menu(row, card, qtbot)
    assert card._custom_active
    clock["now"] = FAKE_NOW.replace(minute=2)
    due_tray._evaluate_reminders()
    assert card._custom_active
    assert card.custom_clock.time() == "12:01"
    assert card.custom_hint.text() == reminder_card_module.SNOOZE_PAST_TEXT
    assert card.custom_hint.property("refused") is True
    assert not card.snooze_confirm_button.isEnabled()
    assert due_tray._read_snoozes() == {}


def test_a_changed_day_on_confirm_asks_again_before_storing(make_tray,
                                                            monkeypatch, qtbot):
    """A clock that crosses a day boundary between display and «تعویق»
    changes the target the sentence named (today -> tomorrow): the click
    keeps the strip open on the revised sentence and requires a second
    confirmation before that new deferral is stored."""
    start = FAKE_NOW.replace(hour=23, minute=58, second=0, microsecond=0)
    clock = {"now": start}
    icon = make_tray({AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: clock["now"])
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    row = card._rows[0]
    _snooze_by_custom_menu(row, card, qtbot)
    assert card._custom_active
    QTest.keyClicks(card.custom_clock._hour_cell, "23")
    QTest.keyClicks(card.custom_clock._minute_cell, "59")
    assert card.custom_clock.time() == "23:59"
    assert card.custom_hint.text() == "امروز، ساعت\u00a0۲۳:۵۹"
    assert card.snooze_confirm_button.isEnabled()
    emitted = []
    card.custom_snooze_requested.connect(
        lambda ids, target, occurrence: emitted.append((list(ids), target,
                                                        occurrence)))
    clock["now"] = start.replace(minute=59)
    QTest.mouseClick(card.snooze_confirm_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert card._custom_active
    assert card.custom_hint.text() == "فردا، ساعت\u00a0۲۳:۵۹"
    assert card.snooze_confirm_button.isEnabled()
    assert emitted == []
    assert icon._read_snoozes() == {}
    QTest.mouseClick(card.snooze_confirm_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    tomorrow_clock = datetime.datetime(2025, 10, 11, 23, 59)
    assert icon._read_snoozes() == {row.ids[0]: tomorrow_clock}
    assert len(emitted) == 1
    assert emitted[0][1] == tomorrow_clock
    assert not card._custom_active
    assert card.confirmation_label.text() == "تا فردا ۲۳:۵۹ به تعویق افتاد"


def test_retiring_a_focused_strip_ignores_the_focus_commit_refresh(
        make_tray, monkeypatch, qtbot):
    """Retiring a strip clears the clock's focus after its state is gone;
    that focus-out commits a one-digit cell and emits ``changed``. The dead
    ask must ignore it so the strip still hides and the rows card returns."""
    icon = make_tray({DUE_KEY: _due_event()})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    card.activateWindow()
    QApplication.setActiveWindow(card)
    QApplication.processEvents()
    row = card._rows[0]
    _snooze_by_custom_menu(row, card, qtbot)
    assert card._custom_active
    hour_cell = card.custom_clock._hour_cell
    assert hour_cell.hasFocus()
    QTest.keyClicks(hour_cell, "1")
    assert card.custom_clock.time() is None
    assert card.custom_hint.text() == ""
    icon.event_service.update_key(
        DUE_KEY, FAKE_TODAY, "Doctor",
        reminder={"days_before": 0, "time": "11:59"})
    QApplication.processEvents()
    _drain_deletes()
    assert not card._custom_active
    assert card._custom_occurrence is None
    assert card._custom_target is None
    assert not card.custom_row.isVisibleTo(card)
    assert card.row_count() == 1
    assert card.ack_ids() == ["1404-07-18|1404-07-18|0|11:59"]
    assert card.rows_scroll.isVisibleTo(card)
    assert card.header_glyph.isVisibleTo(card)
    assert not hour_cell.hasFocus()


def test_a_stale_inline_undo_leaves_a_newer_snooze_stored(
        make_tray, monkeypatch, qtbot):
    """The line's undo names the exact deferral it confirmed. After its
    target passed and the row was snoozed again under the same ids to a new
    time, the old line's «بازگردانی» closes itself without lifting the
    newer deferral or its confirmation line."""
    clock = {"now": FAKE_NOW}
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: clock["now"])
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 2500)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    due_row = next(row for row in card._rows if row.key == DUE_KEY)
    _snooze_by_menu(due_row, card, qtbot)
    old_line = next(entry for entry in card._entries
                    if isinstance(entry, SnoozeConfirmation)
                    and entry.identity[0] == DUE_KEY)
    old_until = FAKE_NOW + datetime.timedelta(minutes=10)
    assert old_line.until == old_until
    clock["now"] = FAKE_NOW + datetime.timedelta(minutes=11)
    icon._evaluate_reminders()
    QApplication.processEvents()
    returned = next(row for row in card._rows if row.key == DUE_KEY)
    _snooze_by_menu(returned, card, qtbot)
    new_until = FAKE_NOW + datetime.timedelta(minutes=21)
    assert icon._read_snoozes() == {due_row.ids[0]: new_until}
    lines = [entry for entry in card._entries
             if isinstance(entry, SnoozeConfirmation)]
    assert len(lines) == 2
    new_line = next(line for line in lines if line.until == new_until)
    QTest.mouseClick(old_line.undo_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    _drain_deletes()
    assert icon._read_snoozes() == {due_row.ids[0]: new_until}
    assert old_line not in card._entries
    assert new_line in card._entries
    assert new_line.isVisibleTo(card)
    assert card.isVisible()
    assert card.row_count() == 1
    assert card._rows[0].key == AHEAD_KEY


def test_a_stale_lone_undo_keeps_a_newer_snooze_stored(due_tray, qtbot):
    """The card-level line's undo has the same contract: a newer stored
    target under the same ids survives the old line's «بازگردانی», which
    simply closes the emptied card."""
    row = _boot_due(due_tray)
    card = due_tray.reminder_card
    _snooze_by_menu(row, card, qtbot)
    new_until = FAKE_NOW + datetime.timedelta(minutes=21)
    due_tray._write_snoozes({row.ids[0]: new_until})
    QTest.mouseClick(card.undo_snooze_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert due_tray._read_snoozes() == {row.ids[0]: new_until}
    assert not card._confirmation_active
    assert not card.isVisible()


@pytest.mark.parametrize("minute, opened", [(58, True), (59, False)])
def test_custom_row_is_refused_once_today_has_no_minute_left(
        make_tray, monkeypatch, minute, opened):
    """At 23:58 the custom row still has today's last clock (23:59) and opens
    the strip; once 23:59 arrives on the event day no valid custom target
    remains, so a delayed choice is refused before any strip opens."""
    icon = make_tray({DUE_KEY: _due_event()})
    now = FAKE_NOW.replace(hour=23, minute=minute)
    monkeypatch.setattr(icon, "_reminder_now", lambda: now)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    row = card._rows[0]
    icon._snooze_reminder(list(row.ids), engine.SNOOZE_CUSTOM_KIND)
    assert card._custom_active is opened
    if opened:
        assert card.custom_clock.time() == "23:59"
        assert card.snooze_confirm_button.isEnabled()
    else:
        assert not card.custom_row.isVisibleTo(card)
        assert card.row_count() == 1
        assert card.rows_scroll.isVisibleTo(card)
        assert icon._read_snoozes() == {}


def test_snooze_round_trips_through_settings(due_tray):
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    from utils.json_settings import JsonSettings
    stored = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH).value(
        APP_CONFIG.REMINDERS_SNOOZE_SETTING_KEY, None)
    assert stored == {row.ids[0]: (FAKE_NOW
                                   + datetime.timedelta(minutes=10)).isoformat()}


def test_farda_on_a_chain_day_snoozes_the_group_and_tomorrow_is_one_row(
        make_tray, monkeypatch):
    """«فردا» on a chain day is an honest stored snooze now: the collapsed
    row defers its whole id group (today: only the backlog day is due),
    and tomorrow the successor fires at the same clock anyway - the
    snoozed day resurfaces beside it in the one row the days share, its
    deferral the user's own act, so no «گذشته» tag."""
    events = {CHAIN_KEY: {"text": "Doctor", "recurrence": RECURRENCE_NONE,
                          "remove_after_finish": False,
                          "reminder": dict(CHAIN_REMINDER)}}
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    assert row.ids == ("1404-07-20|1404-07-20|2|09:00",)
    icon._snooze_reminder(list(row.ids), engine.SNOOZE_DAY_KIND)
    # The day kind lands tomorrow at the row's own fire clock.
    assert icon._read_snoozes() == {
        row.ids[0]: datetime.datetime(2025, 10, 11, 9, 0)}
    assert icon._read_acked_reminders() == []
    assert icon.reminder_card.row_count() == 0
    # Tomorrow noon the snooze has arrived (it is pruned, not blocked) and
    # the successor fired at 09:00: both days ride one row.
    tomorrow = FAKE_NOW + datetime.timedelta(days=1)
    monkeypatch.setattr(icon, "_reminder_now", lambda: tomorrow)
    icon._evaluate_reminders()
    assert icon.reminder_card.row_count() == 1
    back = icon.reminder_card._rows[0]
    assert back.ids == ("1404-07-20|1404-07-20|2|09:00",
                        "1404-07-20|1404-07-20|1|09:00")
    assert back._late is False  # resurfaced, not late
    assert back.late_label.text() == ""


@pytest.mark.parametrize("activation", ["mouse", "space"])
def test_a_real_menu_click_snoozes_the_row(qtbot, due_tray, activation):
    """The real input path, end to end: a mouse click on the «بعداً» button,
    then a mouse click or Space in the menu's real exec loop. The choice
    must reach the controller through the card's signal and store a
    snooze. The signal once died between the card and the controller (the
    connection was never wired), which direct `_snooze_reminder` calls in
    tests could never catch."""
    icon = due_tray
    icon._reminders_ready = True
    icon._evaluate_reminders()
    card = icon.reminder_card
    assert card is not None and card.row_count() == 1
    row = card._rows[0]

    # The menu is built and exec'd inside the button's own handler, so the
    # action's click is scheduled onto a card-owned timer that fires inside
    # the exec loop - a real press and release on the menu widget itself.
    built = {}
    real_build = row._build_snooze_menu

    def build():
        menu = real_build()
        built["menu"] = menu
        return menu

    row._build_snooze_menu = build

    def click_first_action():
        menu = built.get("menu")
        if menu is None:
            return
        action = next(a for a in menu.actions() if a.text())
        if activation == "mouse":
            QTest.mouseClick(menu, Qt.MouseButton.LeftButton,
                             Qt.KeyboardModifier.NoModifier,
                             menu.actionGeometry(action).center())
        else:
            menu.setActiveAction(action)
            QTest.keyClick(menu, Qt.Key.Key_Space)

    timer = QTimer(card)
    timer.setSingleShot(True)
    timer.timeout.connect(click_first_action)
    timer.start(250)

    QTest.mouseClick(row.snooze_button, Qt.MouseButton.LeftButton)
    qtbot.wait(400)

    assert icon._read_snoozes() == {
        row.ids[0]: FAKE_NOW + datetime.timedelta(minutes=10)}
    assert card.row_count() == 0


def test_farda_on_a_plain_reminder_ahead_snoozes_and_returns(
        make_tray, monkeypatch):
    """«فردا» on a plain reminder whose event is still ahead stores a real
    snooze and returns ON the event day at the reminder's own clock -
    resurfaced, so no «گذشته» tag, and narrowed to what the event day
    still allows."""
    icon = make_tray({AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER)})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    assert row.ids == ("1404-07-19|1404-07-19|1|12:00",)
    assert row._snooze_kinds == engine.SNOOZE_KINDS
    icon._snooze_reminder(list(row.ids), engine.SNOOZE_DAY_KIND)
    assert icon._read_snoozes() == {
        row.ids[0]: FAKE_NOW + datetime.timedelta(days=1)}
    assert icon.reminder_card.row_count() == 0
    monkeypatch.setattr(icon, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(days=1))
    icon._evaluate_reminders()
    assert icon.reminder_card.row_count() == 1
    back = icon.reminder_card._rows[0]
    assert back.ids == (row.ids[0],)
    assert back._late is False
    assert back._snooze_kinds == (engine.SNOOZE_MINUTES_KIND,
                                  engine.SNOOZE_HOUR_KIND)


def test_farda_on_the_event_day_of_a_plain_reminder_is_refused(due_tray):
    """«فردا» on the event day itself would land past the occurrence: the
    menu never offered it and the controller refuses it silently - no
    snooze, no ack, and the row stays up."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_DAY_KIND)
    assert due_tray._read_snoozes() == {}
    assert due_tray._read_acked_reminders() == []
    assert due_tray.reminder_card.row_count() == 1
    assert due_tray.reminder_card._rows[0].ids == (row.ids[0],)


def test_farda_on_a_yearly_reminders_event_day_is_refused(make_tray,
                                                          monkeypatch):
    """The same refusal for a recurring event's day-0 row: the chain-ack
    branch a plain recurrence never takes must not bypass the rule."""
    icon = make_tray(
        {"0000-07-18": dict(_due_event(), recurrence=RECURRENCE_YEARLY)})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    icon._snooze_reminder(list(row.ids), engine.SNOOZE_DAY_KIND)
    assert icon._read_snoozes() == {}
    assert icon._read_acked_reminders() == []
    assert icon.reminder_card.row_count() == 1


def test_farda_on_a_monthly_reminders_event_day_is_refused(make_tray,
                                                           monkeypatch):
    """The same refusal for a monthly event's day-0 row."""
    icon = make_tray(
        {"0000-00-18": dict(_due_event(), recurrence=RECURRENCE_MONTHLY)})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    icon._snooze_reminder(list(row.ids), engine.SNOOZE_DAY_KIND)
    assert icon._read_snoozes() == {}
    assert icon._read_acked_reminders() == []
    assert icon.reminder_card.row_count() == 1


def test_a_snooze_landing_past_the_occurrence_prunes_without_resurfacing(
        due_tray, monkeypatch):
    """A stored entry whose resurface lands past the event day - possible
    from a hand-edited file - never surfaces its row: the prune drops the
    entry at its own time and the passed occurrence keeps the row gone."""
    row = _boot_due(due_tray)
    until = FAKE_NOW + datetime.timedelta(days=1, minutes=30)
    due_tray.settings.setValue(APP_CONFIG.REMINDERS_SNOOZE_SETTING_KEY,
                               {row.ids[0]: until.isoformat()})
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card.row_count() == 0  # withheld while ahead
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(days=1,
                                                              minutes=30))
    due_tray._evaluate_reminders()
    assert due_tray._read_snoozes() == {}
    assert due_tray.reminder_card.row_count() == 0  # the occurrence passed


def test_a_stale_snooze_ask_changes_nothing(due_tray):
    """An ask for an id group matching no row on the card, or an unknown
    kind, stores nothing, acks nothing, and leaves the row up."""
    row = _boot_due(due_tray)
    acked_before = due_tray._read_acked_reminders()
    due_tray._snooze_reminder(["1404-07-18|1404-07-18|0|11:00"],
                              engine.SNOOZE_MINUTES_KIND)
    due_tray._snooze_reminder(["garbage"], engine.SNOOZE_MINUTES_KIND)
    due_tray._snooze_reminder(list(row.ids), "week")
    assert due_tray._read_acked_reminders() == acked_before
    assert due_tray._read_snoozes() == {}
    assert due_tray.reminder_card.row_count() == 1


def test_a_snoozed_row_whose_reminder_is_retimed_never_resurfaces(
        due_tray, monkeypatch):
    """The stored entry is keyed by the ack id: retiming the reminder
    while its row is snoozed orphans the entry, which lingers until its
    own resurface time and is pruned - the old id never resurfaces, and
    the retimed reminder lives on under its own id."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_HOUR_KIND)
    assert due_tray.reminder_card.row_count() == 0
    due_tray.user_events[DUE_KEY] = _due_event(
        reminder={"days_before": 0, "time": "15:00"})
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card.row_count() == 0  # new fire still ahead
    assert due_tray._read_snoozes() == {
        row.ids[0]: FAKE_NOW + datetime.timedelta(hours=1)}
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(hours=1))
    due_tray._evaluate_reminders()
    assert due_tray._read_snoozes() == {}
    assert due_tray.reminder_card.row_count() == 0  # the old id is orphaned
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(hours=3))
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card.row_count() == 1
    assert due_tray.reminder_card._rows[0].ids == \
        ("1404-07-18|1404-07-18|0|15:00",)


def test_the_snooze_map_is_shape_cleaned_on_read(clock):
    good = "1404-07-18|1404-07-18|0|09:00"
    clock.settings.setValue(APP_CONFIG.REMINDERS_SNOOZE_SETTING_KEY, {
        good: "2025-10-10T13:00:00",
        "not-an-id": "2025-10-10T13:00:00",
        "1404-07-18|1404-07-18|0|10:00": 42,
        "1404-07-18|1404-07-18|0|11:00": "not-a-date",
        # A hand-edited aware timestamp cannot be compared with the naive
        # local clock the engine passes, so it is no stored snooze.
        "1404-07-18|1404-07-18|0|12:00": "2025-10-10T13:00:00+00:00",
    })
    assert clock._read_snoozes() == {
        good: datetime.datetime(2025, 10, 10, 13, 0)}


def test_expired_snoozes_are_pruned_on_evaluate(due_tray):
    """An entry whose resurface time already arrived holds nothing back:
    the evaluate prunes it and the row it was holding is due again."""
    row = _boot_due(due_tray)
    until = FAKE_NOW - datetime.timedelta(minutes=5)
    due_tray.settings.setValue(APP_CONFIG.REMINDERS_SNOOZE_SETTING_KEY,
                               {row.ids[0]: until.isoformat()})
    due_tray._evaluate_reminders()
    assert due_tray._read_snoozes() == {}
    assert due_tray.reminder_card.row_count() == 1


def test_snooze_writes_only_on_change(make_tray, monkeypatch):
    icon = make_tray({DUE_KEY: _due_event()})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    writes = []
    real_set = icon.settings.setValue

    def counting_set(key, value):
        if key == APP_CONFIG.REMINDERS_SNOOZE_SETTING_KEY:
            writes.append(value)
        return real_set(key, value)

    monkeypatch.setattr(icon.settings, "setValue", counting_set)
    icon._on_reminder_startup_check()
    icon._evaluate_reminders()
    icon._evaluate_reminders()
    assert writes == []  # nothing to prune; no write at all


def test_a_failed_snooze_write_is_retried_while_the_map_stays_unchanged(
        due_tray, monkeypatch):
    """The snooze map's write-if-changed has the same retry duty as the ack
    store: a failed flush must not be swallowed by the equal-value skip on
    the next evaluate, or the deferral would live only in memory."""
    import os as os_module

    from utils.json_settings import JsonSettings

    row = _boot_due(due_tray)
    key = APP_CONFIG.REMINDERS_SNOOZE_SETTING_KEY
    until = FAKE_NOW + datetime.timedelta(minutes=10)
    snoozes = {row.ids[0]: until}
    real_replace = os_module.replace
    monkeypatch.setattr(
        os_module, "replace",
        lambda a, b: (_ for _ in ()).throw(OSError("disk full")))

    due_tray._write_snoozes(snoozes)
    assert due_tray.settings.has_pending_write(key)
    assert due_tray._read_snoozes() == snoozes

    monkeypatch.setattr(os_module, "replace", real_replace)
    due_tray._write_snoozes(snoozes)      # unchanged: the retry writes
    assert not due_tray.settings.has_pending_write(key)
    assert JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH).value(key, None) == {
        row.ids[0]: until.isoformat()}


def test_the_row_snooze_button_says_what_it_does(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    row = card._rows[0]
    assert row.snooze_button._tooltip_text == SNOOZE_ACTION_NAME
    assert row.snooze_button.accessibleName() == SNOOZE_ACTION_NAME


def test_the_snooze_menu_offers_one_action_per_choice(qtbot, monkeypatch):
    """The «بعداً» menu carries one action per engine kind, in kind order,
    then the «زمان دلخواه…» row, and the popup wears the shared plain-menu
    chrome."""
    import ui.widgets.reminder_card as card_module
    captured = []

    class CapturingExecMenu(QMenu):
        def exec(self, *args, **kwargs):
            captured.append(self)
            return None

    # The construction seam follows the class the code builds: the painted
    # separator menu, so the click exercises the real _open_snooze_menu while
    # the intercepted exec keeps no modal loop open.
    monkeypatch.setattr(card_module, "PaintedSeparatorMenu", CapturingExecMenu)
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    card._rows[0].snooze_button.click()
    assert len(captured) == 1
    menu = captured[0]
    # The display text carries the RLM the bidi pin rides; separators sit
    # between the items (C9), so the wording comparison skips them.
    assert [action.text() for action in menu.actions()
            if not action.isSeparator()] == [
        "\u200f" + label for label in SNOOZE_KIND_LABELS.values()] + [
        "\u200f" + SNOOZE_CUSTOM_LABEL]


def test_a_snooze_menu_whose_row_is_dropped_mid_exec_does_not_raise(
        qtbot, monkeypatch):
    """A reconcile pass during the menu's nested exec loop can delete the
    row - and with it its child menu - before the finally cleanup runs; the
    guard still ends the popup pause and leaves no dead wrapper to delete."""
    card = ReminderCard()
    qtbot.addWidget(card)
    item = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([item], FAKE_NOW)
    row = card._rows[0]
    real_build = row._build_snooze_menu
    dropped = []

    def build():
        menu = real_build()

        def exec_(*_args, **_kwargs):
            card.reconcile([], FAKE_NOW)
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            dropped.append(1)
            return None

        menu.exec = exec_
        return menu

    row._build_snooze_menu = build
    row.snooze_button.click()
    assert dropped == [1]
    assert card._popup_open is False


@pytest.mark.parametrize("key", [Qt.Key.Key_Escape, Qt.Key.Key_Return,
                                  Qt.Key.Key_Enter, Qt.Key.Key_Space])
def test_keyboard_closing_the_snooze_menu_rearms_the_button_ring(
        qtbot, key):
    """Qt restores popup focus with PopupFocusReason, which clears the
    keyboard ring; a real menu closed from the keyboard must leave the snooze
    button visibly keyboard-focused."""
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    card.show()
    card.activateWindow()
    QApplication.processEvents()
    row = card._rows[0]
    button = row.snooze_button
    built = {}
    real_build = row._build_snooze_menu

    def build():
        menu = real_build()
        built["menu"] = menu
        return menu

    row._build_snooze_menu = build

    def close_from_keyboard():
        menu = built.get("menu")
        if menu is None:
            return
        if key == Qt.Key.Key_Escape:
            QTest.keyClick(menu, key)
        else:
            action = next(a for a in menu.actions() if a.text())
            menu.setActiveAction(action)
            QTest.keyClick(menu, key)

    timer = QTimer(card)
    timer.setSingleShot(True)
    timer.timeout.connect(close_from_keyboard)
    timer.start(250)
    button.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert button._keyboard_focused is True
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert "menu" in built
    assert button.hasFocus()
    assert button._keyboard_focused is True
    assert bool(button.property("keyboardFocused")) is True


def test_mouse_closing_the_snooze_menu_leaves_the_ring_unarmed(qtbot):
    """A pointer-closed real menu restores the same popup focus reason, but
    the click did not come from the keyboard: no ring is re-armed."""
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    card.show()
    card.activateWindow()
    QApplication.processEvents()
    row = card._rows[0]
    button = row.snooze_button
    built = {}
    real_build = row._build_snooze_menu

    def build():
        menu = real_build()
        built["menu"] = menu
        return menu

    row._build_snooze_menu = build

    def click_first_action():
        menu = built.get("menu")
        if menu is None:
            return
        action = next(a for a in menu.actions() if a.text())
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier,
                         menu.actionGeometry(action).center())

    timer = QTimer(card)
    timer.setSingleShot(True)
    timer.timeout.connect(click_first_action)
    timer.start(250)
    button.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert "menu" in built
    assert button.hasFocus()
    assert button._keyboard_focused is False
    assert bool(button.property("keyboardFocused")) is False


def test_menu_key_tracker_clears_keyboard_flag_on_pointer_press():
    """A closing key that did not dismiss the menu cannot make a later
    pointer-driven close read as a keyboard close."""
    menu = QMenu()
    tracker = reminder_card_module._MenuKeyTracker(menu)
    menu.installEventFilter(tracker)
    QApplication.sendEvent(
        menu, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space,
                        Qt.KeyboardModifier.NoModifier))
    assert tracker.keyboard_closed is True
    QApplication.sendEvent(
        menu, QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(2, 2),
                          QPointF(2, 2), Qt.MouseButton.LeftButton,
                          Qt.MouseButton.LeftButton,
                          Qt.KeyboardModifier.NoModifier))
    assert tracker.keyboard_closed is False


def test_the_snooze_menu_lists_only_the_offered_kinds(qtbot):
    """The built menu carries one action per kind the row still offers, in
    kind order, and the gate hides the button when nothing is left."""
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    row = card._rows[0]
    row.set_snooze_options((engine.SNOOZE_MINUTES_KIND, engine.SNOOZE_HOUR_KIND),
                           custom=False)
    menu = row._build_snooze_menu()
    try:
        assert [action.text() for action in menu.actions()
                if not action.isSeparator()] == [
            "\u200f" + SNOOZE_KIND_LABELS[engine.SNOOZE_MINUTES_KIND],
            "\u200f" + SNOOZE_KIND_LABELS[engine.SNOOZE_HOUR_KIND]]
    finally:
        menu.deleteLater()
    row.set_snooze_options((), custom=False)
    assert not row.snooze_button.isVisibleTo(row)
    row.set_snooze_options((), custom=True)
    assert row.snooze_button.isVisibleTo(row)
    menu = row._build_snooze_menu()
    try:
        assert [action.text() for action in menu.actions()
                if not action.isSeparator()] == ["\u200f" + SNOOZE_CUSTOM_LABEL]
    finally:
        menu.deleteLater()
    row.set_snooze_options((engine.SNOOZE_DAY_KIND,), custom=True)
    assert row.snooze_button.isVisibleTo(row)


# --- C9: the snooze menu's popup look --------------------------------------------------


def _snooze_menu(qtbot, kinds=None, custom=None):
    """A card's first row's built «بعداً» menu; the caller deletes it.

    A narrowed ``kinds`` also drops the «زمان دلخواه…» row unless the
    caller asks for it, so the single-kind menus keep their no-divider
    shape.

    pytest-qt tracks its widgets weakly, so the card is pinned on the
    menu: a card held only inside this helper dies at return and takes
    the row (the menu's parent) with it."""
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    row = card._rows[0]
    if kinds is not None:
        row.set_snooze_options(kinds, custom=False if custom is None else custom)
    menu = row._build_snooze_menu()
    menu._pinned_card = card
    return menu


def test_the_snooze_menu_wears_the_app_font_and_popup_look(qtbot):
    """C9: the «بعداً» menu reads like the app's other popups - the app
    font at the day menus' 14px bold, the padded row, the rounded hover
    wash, the spacing-only separator rows the tray menu uses (the hairline
    itself is painted by the menu - R6) and the RTL direction."""
    menu = _snooze_menu(qtbot)
    try:
        sheet = menu.styleSheet()
        assert f"font-family: '{APP_CONFIG.FONT_FAMILY}'" in sheet
        assert "QMenu::item { padding: 6px 14px;" in sheet
        assert "QMenu::item:selected" in sheet
        assert "QMenu::separator { height: 11px; background-color: transparent; }" in sheet
        assert menu.layoutDirection() == Qt.LayoutDirection.RightToLeft
    finally:
        menu.deleteLater()


def test_the_snooze_menu_sheet_parses_under_both_themes(qtbot):
    """M1: the «بعداً» menu is the ONE surface whose sheet passes
    ``items=True``, and Qt logged ``Could not parse stylesheet of object
    PaintedSeparatorMenu`` for it - a stray top-level brace in that branch.
    Qt drops the clauses a broken sheet cannot parse, so the parse verdict
    itself is the pin: the real menu is polished and shown under the stock
    dark theme and the stock light one, and Qt must say nothing about its
    stylesheet. (The brace is palette-independent; the two themes are the
    ones whose sheets the round-8 probe caught.)"""
    menu = _snooze_menu(qtbot)
    messages = []
    previous = qInstallMessageHandler(
        lambda mode, context, message: messages.append(message))
    try:
        for key in ("dark", "catppuccin_latte"):
            APP_CONFIG.set_theme(key)
            menu.setStyleSheet(plain_menu_stylesheet(
                APP_CONFIG.get_current_palette(), items=True))
            menu.show()
            QApplication.processEvents()
            menu.hide()
    finally:
        qInstallMessageHandler(previous)
        menu.deleteLater()
    assert [line for line in messages if "stylesheet" in line.lower()] == []


def test_the_snooze_menu_inks_follow_the_active_palette(qtbot):
    """C9, dark and light: the frame border rides the active palette - a
    menu built under the light theme carries the light colours. The item
    ink is painted by the menu (the stylesheet's captions are transparent
    for centering) and is pinned against the palette pixels by the centering
    test below."""
    menu = _snooze_menu(qtbot)
    try:
        dark = APP_CONFIG.get_current_palette()
        assert f"border: 1px solid {dark['MENU_BORDER_COLOR']};" in menu.styleSheet()
    finally:
        menu.deleteLater()
    APP_CONFIG.set_theme("catppuccin_latte")
    menu = _snooze_menu(qtbot)
    try:
        light = APP_CONFIG.get_current_palette()
        assert f"border: 1px solid {light['MENU_BORDER_COLOR']};" in menu.styleSheet()
    finally:
        menu.deleteLater()


def test_the_snooze_menu_is_the_painted_separator_menu(qtbot):
    """The «بعداً» menu is the painting subclass: its separator hairlines
    come from its own paintEvent on the device-pixel grid, not from a QSS
    background the engine draws at a fractional device position."""
    menu = _snooze_menu(qtbot)
    try:
        assert isinstance(menu, PaintedSeparatorMenu)
    finally:
        menu.deleteLater()


def _close_color(a: QColor, b: QColor, tol: int = 8) -> bool:
    return (abs(a.red() - b.red()) <= tol and abs(a.green() - b.green()) <= tol
            and abs(a.blue() - b.blue()) <= tol)


def _grab_menu(menu: QMenu):
    """Render the popup offscreen: grab() paints synchronously, so no
    event-loop wait is needed."""
    menu.popup(QPoint(30, 30))
    pixmap = menu.grab()
    image = pixmap.toImage()
    image.setDevicePixelRatio(pixmap.devicePixelRatio())
    menu.close()
    return image


def _image_point(image, x: float, y: float) -> QColor:
    """Sample the grabbed image at a LOGICAL point.

    A grab under an externally supplied ``QT_SCALE_FACTOR`` carries physical
    pixels while actionGeometry() answers logical coordinates; the ratio maps
    one onto the other."""
    dpr = image.devicePixelRatio() or 1.0
    return image.pixelColor(int(round(x * dpr)), int(round(y * dpr)))


def _ink_bounds(image, rect, ink: QColor, tol: int = 40):
    """The caption ink's bounding box inside one action row, in logical px.

    The row's frame and its 5px menu padding are outside the action rect, so
    the scan sees only the row ground, the (absent) hover wash and the glyphs.
    Antialiased edge pixels are excluded by the colour tolerance; the core
    glyph pixels define the box the centering is judged on. The scan runs in
    the image's physical pixels and converts the bounds back to logical
    coordinates, so it matches actionGeometry() at any scale."""
    dpr = image.devicePixelRatio() or 1.0
    left = int(round((rect.left() + 2) * dpr))
    right = int(round((rect.right() - 2) * dpr))
    top = int(round((rect.top() + 2) * dpr))
    bottom = int(round((rect.bottom() - 2) * dpr))
    xs, ys = [], []
    for y in range(top, bottom + 1):
        for x in range(left, right + 1):
            if _close_color(image.pixelColor(x, y), ink, tol):
                xs.append(x)
                ys.append(y)
    assert xs, f"no caption ink inside row {rect}"
    return (min(xs) / dpr, max(xs) / dpr, min(ys) / dpr, max(ys) / dpr)


@pytest.mark.parametrize("theme", ("dark", "catppuccin_latte"))
def test_the_snooze_menu_items_are_centered_in_their_rows(qtbot, theme):
    """K1: the «بعداً» captions center inside their rows. QSS has no
    ``text-align`` for ``QMenu::item``, so the menu paints them; this renders
    the real popup and reads the caption ink's bounding box per row, in both
    themes. Only this menu centers - the day and tray menus keep their own
    alignment."""
    APP_CONFIG.set_theme(theme)
    menu = _snooze_menu(qtbot)
    try:
        image = _grab_menu(menu)
        ink = QColor(APP_CONFIG.get_current_palette()["TEXT_COLOR"])
        rows = [action for action in menu.actions() if not action.isSeparator()]
        assert len(rows) == 4
        for action in rows:
            rect = menu.actionGeometry(action)
            left, right, _top, _bottom = _ink_bounds(image, rect, ink)
            offset = (left + right) / 2 - rect.center().x()
            assert abs(offset) <= 2, (
                f"{theme}: {action.text()!r} ink centers {offset}px off the "
                f"row center")
    finally:
        menu.deleteLater()


def test_the_snooze_menu_separator_is_a_full_width_painted_hairline(qtbot):
    """R6: the separator row is the menus' shared 11px spacing inset, and
    the hairline rides its vertical center across the row's FULL geometry
    in the divider colour - not the old short QSS line inset 10px from the
    edges. The row around the line stays the frame's own background. The
    ink is read dark, then the menu is rebuilt under the light theme so the
    pixels are shown riding the palette."""
    menu = _snooze_menu(qtbot)
    try:
        separators = [action for action in menu.actions() if action.isSeparator()]
        image = _grab_menu(menu)
        divider = QColor(APP_CONFIG.get_current_palette()['MENU_BORDER_COLOR'])
        background = QColor(APP_CONFIG.get_current_palette()['BACKGROUND_COLOR'])
        for sep in separators:
            rect = menu.actionGeometry(sep)
            assert rect.height() == 11, "separator row lost the shared 11px inset"
            ink_y = rect.top() + round(rect.height() / 2.0 - 0.5)
            for x in (rect.left() + 1, rect.center().x(), rect.right() - 1):
                pixel = _image_point(image, x, ink_y)
                assert _close_color(pixel, divider), \
                    f"separator ink at x={x} is {pixel.name()}, not the divider colour"
            # The transparent spacing row shows the frame's background above
            # the painted line - the line is the row's only ink.
            pixel = _image_point(image, rect.center().x(), rect.top() + 1)
            assert _close_color(pixel, background), \
                f"separator row is not spacing-only: {pixel.name()} above the line"
    finally:
        menu.deleteLater()
    APP_CONFIG.set_theme("catppuccin_latte")
    menu = _snooze_menu(qtbot)
    try:
        separators = [action for action in menu.actions() if action.isSeparator()]
        image = _grab_menu(menu)
        divider = QColor(APP_CONFIG.get_current_palette()['MENU_BORDER_COLOR'])
        for sep in separators:
            rect = menu.actionGeometry(sep)
            ink_y = rect.top() + round(rect.height() / 2.0 - 0.5)
            for x in (rect.left() + 1, rect.center().x(), rect.right() - 1):
                pixel = _image_point(image, x, ink_y)
                assert _close_color(pixel, divider), \
                    f"light separator ink at x={x} is {pixel.name()}, not the divider colour"
    finally:
        menu.deleteLater()


def test_the_snooze_menu_separates_the_items(qtbot):
    """Every row is divided from its neighbour, and a one-item menu has nothing
    to divide."""
    menu = _snooze_menu(qtbot)
    try:
        assert [action.isSeparator() for action in menu.actions()] == [
            False, True, False, True, False, True, False]
        assert [action.text().replace("\u200f", "") for action in menu.actions()
                if not action.isSeparator()] == [
            SNOOZE_KIND_LABELS[engine.SNOOZE_MINUTES_KIND],
            SNOOZE_KIND_LABELS[engine.SNOOZE_HOUR_KIND],
            SNOOZE_KIND_LABELS[engine.SNOOZE_DAY_KIND],
            SNOOZE_CUSTOM_LABEL]
        assert SNOOZE_CUSTOM_LABEL == "زمان دلخواه"  # no ellipsis: a menu row
        # opens a card, and the row itself is the promise
    finally:
        menu.deleteLater()
    menu = _snooze_menu(qtbot, kinds=(engine.SNOOZE_DAY_KIND,))
    try:
        assert not any(action.isSeparator() for action in menu.actions())
    finally:
        menu.deleteLater()
    menu = _snooze_menu(qtbot, kinds=(engine.SNOOZE_DAY_KIND, engine.SNOOZE_HOUR_KIND),
                        custom=False)
    try:
        assert [action.isSeparator() for action in menu.actions()] == [
            False, True, False]
    finally:
        menu.deleteLater()


def test_choosing_a_snooze_kind_emits_after_the_menu_closes(qtbot):
    """The row's deferral: the menu closes first, the (ack id group, kind,
    target) triple is emitted once the 50ms deferral fires - None in the
    target slot for a fixed kind, the user's clock for a custom ask."""
    received = []
    card = ReminderCard()
    qtbot.addWidget(card)
    first = _due(DUE_KEY, FAKE_TODAY, fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([first], FAKE_NOW)
    row = card._rows[0]
    card.snooze_requested.connect(
        lambda ack_ids, kind, target: received.append((ack_ids, kind, target)))

    class FakeMenu:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    menu = FakeMenu()
    row._emit_after_menu_close(menu, engine.SNOOZE_MINUTES_KIND)
    assert menu.closed
    assert received == []  # not emitted synchronously
    qtbot.wait(100)  # let the 50ms singleShot fire
    assert received == [(list(row.ids), engine.SNOOZE_MINUTES_KIND, None)]
    target = FAKE_NOW + datetime.timedelta(hours=2)
    row._emit_after_menu_close(FakeMenu(), engine.SNOOZE_CUSTOM_KIND, target)
    qtbot.wait(100)
    assert received[-1] == (list(row.ids), engine.SNOOZE_CUSTOM_KIND, target)


def test_a_snoozed_row_resurfacing_pings_again(due_tray, monkeypatch):
    """The resurfaced row is a fresh surfacing to the user: it costs one
    ping, like any other first appearance on the card."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    pings = _watch_pings(monkeypatch)
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(minutes=10))
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card.row_count() == 1
    assert pings == [1]


# --- R11: the snooze confirmation -------------------------------------------------------


def test_the_snooze_confirmation_names_the_resurface_time(due_tray):
    """Snoozing answers on the card: the line names the REAL resurface
    time in Persian digits - now plus the kind's span for the relative
    kinds - and the hold keeps the last row's card visible for it. The
    wording helper's other shapes: the hour lands on the same sentence,
    and a target on a later day names that day beside the clock - read
    from the two dates, so a custom ask landing tomorrow words itself
    exactly like «فردا» does."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    card = due_tray.reminder_card
    assert card.isVisible()
    assert card.row_count() == 0
    assert card.confirmation_label.text() == "تا ۱۲:۱۰ به تعویق افتاد"
    assert snooze_confirmation_text(
        FAKE_NOW + datetime.timedelta(hours=1),
        FAKE_NOW) == "تا ۱۳:۰۰ به تعویق افتاد"
    assert snooze_confirmation_text(
        datetime.datetime(2025, 10, 11, 12, 0),
        FAKE_NOW) == "تا فردا ۱۲:۰۰ به تعویق افتاد"
    assert snooze_confirmation_text(
        datetime.datetime(2025, 10, 12, 12, 0),
        FAKE_NOW) == "تا ۲۰ مهر، ساعت\u00a0۱۲:۰۰ به تعویق افتاد"


def test_the_confirmation_owns_the_card_alone(qtbot):
    """S9: while the snooze line shows it is the card's whole content -
    the bell header, the rows and «باشه» leave the surface, the card
    shrinks to the one row, and the row reads clock glyph, sentence, then
    the «بازگردانی» button at its end (the left edge under RTL). Ending
    the hold brings the full surface back at its own height."""
    card = ReminderCard()
    qtbot.addWidget(card)
    item = _due(DUE_KEY, FAKE_TODAY,
                fire_at=FAKE_NOW - datetime.timedelta(hours=3))
    card.reconcile([item], FAKE_NOW)
    card.show()
    QApplication.processEvents()
    full_height = card.height()
    assert card.header_glyph.isVisibleTo(card)
    assert card.ack_all_button.isVisibleTo(card)
    assert card.rows_scroll.isVisibleTo(card)
    card.begin_snooze_confirmation(FAKE_NOW + datetime.timedelta(minutes=10),
                                   FAKE_NOW, item.ids)
    QApplication.processEvents()
    assert card.isVisible()
    assert not card.header_glyph.isVisibleTo(card)
    assert not card.header_label.isVisibleTo(card)
    assert not card.ack_all_button.isVisibleTo(card)
    assert not card.rows_scroll.isVisibleTo(card)
    assert card.confirmation_row.isVisibleTo(card)
    assert card.confirmation_glyph.isVisibleTo(card)
    assert card.confirmation_label.isVisibleTo(card)
    assert card.undo_snooze_button.isVisibleTo(card)
    assert card._confirmation_progress.active
    assert card._confirmation_progress.isVisibleTo(card)
    assert not card._confirmation_progress.inline
    assert card.height() < full_height
    assert card.height() == card.layout().sizeHint().height()
    # The row's reading order: the clock glyph opens it and the button
    # closes it at the row's end (the left edge under RTL).
    assert (card.confirmation_glyph.geometry().left()
            > card.confirmation_label.geometry().right())
    assert (card.undo_snooze_button.geometry().right()
            < card.confirmation_label.geometry().left())
    # A real button in the card's button language: the same height as
    # «باشه», a fill rather than bare text, and a hover state.
    assert (card.undo_snooze_button.sizeHint().height()
            == card.ack_all_button.sizeHint().height())
    assert "background-color:" in card.undo_snooze_button.styleSheet()
    assert "QPushButton:hover" in card.undo_snooze_button.styleSheet()
    card._end_snooze_confirmation()
    QApplication.processEvents()
    assert card.header_glyph.isVisibleTo(card)
    assert card.ack_all_button.isVisibleTo(card)
    assert card.rows_scroll.isVisibleTo(card)
    assert not card.confirmation_row.isVisibleTo(card)
    assert card.height() == full_height


def test_the_farda_confirmation_includes_the_day(make_tray, monkeypatch):
    """«فردا» on the live card names the day AND the reminder's own clock
    it returns at - tomorrow noon, not the snoozing session's clock."""
    icon = make_tray({AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER)})
    monkeypatch.setattr(icon, "_reminder_now",
                        lambda: FAKE_NOW.replace(hour=23, minute=30))
    icon._on_reminder_startup_check()
    row = icon.reminder_card._rows[0]
    icon._snooze_reminder(list(row.ids), engine.SNOOZE_DAY_KIND)
    card = icon.reminder_card
    assert card.isVisible()
    assert card.confirmation_label.text() == "تا فردا ۱۲:۰۰ به تعویق افتاد"


def test_the_confirmation_hold_survives_a_minute_tick_and_expires(
        due_tray, monkeypatch, qtbot):
    """The last row's card stays up for the confirmation: a mid-hold
    evaluate (the minute tick, nothing due) does not close it, and the
    hold's own expiry does."""
    row = _boot_due(due_tray)
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 40)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    card = due_tray.reminder_card
    assert card.isVisible()
    due_tray._evaluate_reminders()
    assert card.isVisible()
    qtbot.waitUntil(lambda: not card.isVisible(), timeout=2000)


def _snooze_by_custom_menu(row, card, qtbot):
    """A real «زمان دلخواه» pick through the row's «بعداً» menu.

    The row's button opens the menu in its exec loop, a timer clicks that
    action while it is up, and the row's own deferred emit then reaches the
    controller - the same path a user drives."""
    built = {}
    real_build = row._build_snooze_menu

    def build():
        menu = real_build()
        built["menu"] = menu
        return menu

    row._build_snooze_menu = build

    def click_custom_action():
        menu = built.get("menu")
        if menu is None:
            return
        action = next(a for a in menu.actions()
                      if a.text().endswith(SNOOZE_CUSTOM_LABEL))
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier,
                         menu.actionGeometry(action).center())

    timer = QTimer(card)
    timer.setSingleShot(True)
    timer.timeout.connect(click_custom_action)
    timer.start(250)
    QTest.mouseClick(row.snooze_button, Qt.MouseButton.LeftButton)
    # Wait for the row's own 50 ms post-menu deferral to reach the
    # controller instead of a fixed guess that a loaded machine can miss.
    qtbot.waitUntil(
        lambda: getattr(row, "_snooze_deferral", ()) is None, timeout=1000)


def _snooze_by_menu(row, card, qtbot):
    """A real «بعداً» pick: a mouse click on the button, the menu's own
    exec loop, then a mouse click on the first action's rect."""
    built = {}
    real_build = row._build_snooze_menu

    def build():
        menu = real_build()
        built["menu"] = menu
        return menu

    row._build_snooze_menu = build

    def click_first_action():
        menu = built.get("menu")
        if menu is None:
            return
        action = next(a for a in menu.actions() if a.text())
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier,
                         menu.actionGeometry(action).center())

    timer = QTimer(card)
    timer.setSingleShot(True)
    timer.timeout.connect(click_first_action)
    timer.start(250)
    QTest.mouseClick(row.snooze_button, Qt.MouseButton.LeftButton)
    # Wait for the row's own 50 ms post-menu deferral to reach the
    # controller instead of a fixed guess that a loaded machine can miss.
    qtbot.waitUntil(
        lambda: getattr(row, "_snooze_deferral", ()) is None, timeout=1000)


def test_the_confirmation_replaces_only_the_snoozed_row(make_tray, monkeypatch,
                                                       qtbot):
    """F4: with more rows still due the snoozed row's SLOT becomes the
    confirmation line in place - the row's chrome at the row's own height,
    so the header, the other row and «باشه» stay up and do not move - and
    the card-level line (the lone row's whole-card note) stays out of it.
    The hold's end removes only the line and the card re-fits."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 40)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    assert card.row_count() == 2
    snoozed, remaining = card._rows
    snoozed_top = snoozed.mapTo(card, QPoint(0, 0)).y()
    remaining_top = remaining.mapTo(card, QPoint(0, 0)).y()
    snoozed_height = snoozed.height()
    icon._snooze_reminder(list(snoozed.ids), engine.SNOOZE_MINUTES_KIND)
    QApplication.processEvents()  # the in-place swap settles like a live round
    # The card's own chrome and the untouched row are still there, the
    # card-level line never appears, and the survivor has not moved.
    assert card.header_glyph.isVisibleTo(card)
    assert card.ack_all_button.isVisibleTo(card)
    assert card.rows_scroll.isVisibleTo(card)
    assert not card.confirmation_row.isVisibleTo(card)
    assert card.row_count() == 1
    assert card._rows[0] is remaining
    assert remaining.mapTo(card, QPoint(0, 0)).y() == remaining_top
    # The line took the snoozed row's exact slot, chrome and height.
    line = card._entries[0]
    assert isinstance(line, SnoozeConfirmation)
    assert line.isVisibleTo(card)
    assert line.progress.active and line.progress.inline
    assert line.progress.geometry() == line.rect()
    assert line.mapTo(card, QPoint(0, 0)).y() == snoozed_top
    assert line.height() == snoozed_height
    assert line.label.text() == "تا ۱۲:۱۰ به تعویق افتاد"
    qtbot.waitUntil(lambda: card._entries == [remaining], timeout=2000)
    assert card.isVisible()
    assert card.row_count() == 1
    assert card.ack_all_button.isVisibleTo(card)
    assert card._entries == [remaining]


def test_two_snoozes_get_independent_confirmations(make_tray, monkeypatch,
                                                   qtbot):
    """F4: each snoozed row keeps its own line. A second snooze never
    replaces the first line, and each «بازگردانی» restores its own row
    while the other line stays - real input throughout: the «بعداً» menus
    and both undo buttons are mouse-clicked."""
    pings = _watch_pings(monkeypatch)
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 2500)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    pings.clear()
    first_row, second_row = card._rows
    _snooze_by_menu(first_row, card, qtbot)
    assert card.row_count() == 1
    assert card.header_glyph.isVisibleTo(card)  # the card is not taken over
    first_line = card._entries[0]
    assert isinstance(first_line, SnoozeConfirmation)
    _snooze_by_menu(card._rows[0], card, qtbot)
    assert card.row_count() == 0
    assert card.isVisible()
    lines = list(card._entries)
    assert len(lines) == 2
    assert all(isinstance(line, SnoozeConfirmation) for line in lines)
    assert {line.identity for line in lines} == {
        (first_row.key, first_row.occurrence),
        (second_row.key, second_row.occurrence),
    }
    # The first line's undo brings its row back into its own leading slot
    # and leaves the second line alone.
    QTest.mouseClick(first_line.undo_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert card.row_count() == 1
    assert card._rows[0].key == first_row.key
    assert card._entries[0] is card._rows[0]
    assert card._entries[1] is lines[1]
    assert card.isVisible()
    # The second line's own undo still restores its row.
    QTest.mouseClick(lines[1].undo_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert card.row_count() == 2
    assert [row.key for row in card._rows] == [first_row.key, second_row.key]
    assert card._entries == list(card._rows)
    assert pings == []


def test_a_row_firing_mid_hold_ends_the_line_at_once(make_tray, monkeypatch):
    """Q3 follow-up (b): a reminder that becomes due while the lone line
    holds ends the hold in that same pass.

    The row used to wait behind the line for the rest of the hold - a
    reminder firing seconds after a snooze stayed invisible for seconds
    while the card said only «تا … به تعویق افتاد». The row now takes the
    surface at once: the snoozed deferral stays stored (it resurfaces when
    it is due), its undo leaves with the line, and the grown card is still
    anchored inside the work area without ever committing the emptied
    chrome's height."""
    events = {DUE_KEY: _due_event(),
              AHEAD_KEY: _due_event(reminder={"days_before": 1,
                                              "time": "12:05"},
                                    text="Bank")}
    icon = make_tray(events)
    work = QRect(0, 0, 800, 600)
    card = _boot_card(icon, monkeypatch, work)
    assert card.row_count() == 1
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 2500)
    icon._snooze_reminder(list(card._rows[0].ids), engine.SNOOZE_MINUTES_KIND)
    QApplication.processEvents()
    assert card.isVisible()
    assert card._confirmation_active
    assert card.row_count() == 0
    snoozes = icon._read_snoozes()
    assert snoozes, "the deferred ids are stored"
    line_height = card.height()
    watch = _GeometryWatch(card)
    card.installEventFilter(watch)

    # A second reminder fires while the line holds (12:05; the snoozed row
    # stays withheld until its own 12:10 resurface).
    later = FAKE_NOW + datetime.timedelta(minutes=6)
    monkeypatch.setattr(icon, "_reminder_now", lambda: later)
    icon._evaluate_reminders()
    QApplication.processEvents()

    assert card.isVisible()
    assert not card._confirmation_active
    assert not card.confirmation_row.isVisibleTo(card)
    assert card.rows_scroll.isVisibleTo(card)
    assert card.row_count() == 1
    assert card._rows[0].key == AHEAD_KEY
    assert icon._read_snoozes() == snoozes
    assert watch.hides == 0
    settled = card.geometry()
    assert settled.height() != line_height
    assert watch.states, "the growth must commit a geometry"
    assert set(watch.states) == {settled}, watch.states
    assert card.geometry().bottom() <= work.bottom()
    assert card.y() >= work.top()


def test_undoing_a_lone_snooze_never_hides_the_card(make_tray, monkeypatch):
    """Q3 follow-up (a): the undo keeps its line up and the returning row
    takes the surface in the same pass.

    Ending the hold first emptied the card, which closed it and re-showed it
    when the row walked back, and the emptied chrome - no rows, no line -
    was a height the window committed in between."""
    icon = make_tray({DUE_KEY: _due_event()})
    work = QRect(0, 0, 800, 600)
    card = _boot_card(icon, monkeypatch, work)
    _watch_pings(monkeypatch)
    full = card.geometry()
    icon._snooze_reminder(list(card._rows[0].ids), engine.SNOOZE_MINUTES_KIND)
    QApplication.processEvents()
    assert card._confirmation_active
    line_height = card.height()
    assert line_height != full.height()

    watch = _GeometryWatch(card)
    card.installEventFilter(watch)
    QTest.mouseClick(card.undo_snooze_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()

    assert card.isVisible()
    assert watch.hides == 0
    assert not card._confirmation_active
    assert card.row_count() == 1
    assert icon._read_snoozes() == {}
    # The walk-back rides the resurfaced presentation, so the returning row
    # carries no «گذشته» line and settles shorter than the card it left.
    settled = card.geometry()
    assert settled.height() != line_height
    assert settled.y() == (work.bottom() - settled.height()
                          - REMINDER_CARD_EDGE_GAP_PX)
    assert watch.states, "the walk-back must commit a geometry"
    assert set(watch.states) == {settled}, watch.states


def _wait_for_card_settle(card, candidates, timeout_s=2.0, step_s=0.02):
    """Poll the card until one of ``candidates`` - (reason, predicate) - holds.

    One ``processEvents`` is not a settle: the in-place line's expiry, its
    height re-fit and the controller's re-anchor each land on their own
    event-loop turn, and a loaded machine can run the line's own 40 ms hold
    before the assertion that looks for it. The poll walks 20 ms steps
    against a 2 s cap and answers WHY it ended, so a card that never showed
    its line fails differently from one that expired early."""
    deadline = time.monotonic() + timeout_s
    while True:
        for reason, predicate in candidates:
            if predicate():
                return reason
        if time.monotonic() >= deadline:
            return "timeout"
        QApplication.processEvents()
        time.sleep(step_s)


def test_the_expired_in_place_confirmation_reanchors_the_card(
        make_tray, monkeypatch, qtbot):
    """D1's other shape: an in-place line leaves the card one row shorter
    when its hold ends, and the re-fit must reach the controller's anchor
    so the card's bottom edge never hangs under the work area through the
    shrink."""
    icon = make_tray({DUE_KEY: _due_event(),
                      AHEAD_KEY: _due_event(reminder=AHEAD_REMINDER,
                                            text="Bank")})
    work = QRect(0, 0, 800, 600)
    card = _boot_card(icon, monkeypatch, work)
    assert card.row_count() == 2
    # Long enough that the settle poll below can see the line even on a
    # loaded machine - the test is about the expiry's re-anchor, not about
    # winning a race against the hold.
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 300)

    def has_line():
        return any(isinstance(entry, SnoozeConfirmation)
                   for entry in card._entries)

    icon._snooze_reminder(list(card._rows[0].ids), engine.SNOOZE_MINUTES_KIND)
    reason = _wait_for_card_settle(card, [
        ("line", has_line),
        ("closed", lambda: not card.isVisible()),
    ])
    assert reason == "line", (
        f"the snoozed row's slot did not settle into its line: {reason}")
    assert card.row_count() == 1
    reason = _wait_for_card_settle(card, [("expired", lambda: not has_line())])
    assert reason == "expired", (
        f"the in-place line's hold did not end: {reason}")
    QApplication.processEvents()
    assert card.isVisible()
    assert card.row_count() == 1
    assert card.geometry().bottom() <= work.bottom()
    assert card.y() >= work.top()


def test_undo_snooze_restores_the_row_without_playing_a_sound(due_tray, monkeypatch):
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    card = due_tray.reminder_card
    pings = _watch_pings(monkeypatch)
    QTest.mouseClick(card.undo_snooze_button, Qt.MouseButton.LeftButton)
    assert card.row_count() == 1
    assert card._rows[0].ids == row.ids
    assert due_tray._read_snoozes() == {}
    assert pings == []


def test_undo_does_not_silence_a_different_new_reminder(make_tray, monkeypatch):
    icon = make_tray({
        DUE_KEY: _due_event(),
        AHEAD_KEY: _due_event(reminder={"days_before": 1, "time": "12:01"},
                              text="Bank"),
    })
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    row = _boot_due(icon)
    icon._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    pings = _watch_pings(monkeypatch)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW + datetime.timedelta(minutes=1))
    QTest.mouseClick(icon.reminder_card.undo_snooze_button, Qt.MouseButton.LeftButton)
    assert icon.reminder_card.row_count() == 2
    assert pings == [1]


def test_the_snooze_undo_restores_the_row_and_clears_the_store(due_tray,
                                                              monkeypatch):
    """«بازگردانی» lifts the deferral: the stored entries leave the
    settings, the row walks back in the same pass - presented as the
    user's own act (no «گذشته» tag), without a sound - and the
    confirmation line ends."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    card = due_tray.reminder_card
    pings = _watch_pings(monkeypatch)
    card.undo_snooze_button.click()
    assert due_tray._read_snoozes() == {}
    assert card.row_count() == 1
    assert card._rows[0].ids == (row.ids[0],)
    assert card._rows[0]._late is False
    assert card._rows[0].late_label.text() == ""
    assert not card.confirmation_row.isVisibleTo(card)
    assert card.isVisible()
    assert pings == []


def test_the_stale_snooze_undo_changes_nothing(due_tray):
    """A stale ask lifts nothing: the ids the line named are already out
    of the store - a second action consumed them while the line showed -
    so the undo writes nothing and the emptied card closes."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    card = due_tray.reminder_card
    due_tray._write_snoozes({})
    card.undo_snooze_button.click()
    assert due_tray._read_snoozes() == {}
    assert card.row_count() == 0
    assert not card.isVisible()


def test_the_confirmation_line_wears_the_card_chrome(due_tray):
    """S9: the confirmation rides the card's own look - the app font and
    the palette's text ink on the line, a muted clock glyph, and
    «بازگردانی» as the card's quiet accent button: the ground washed
    toward the accent, the ink floored against that wash (the raw accent
    is a button fill, not small-text ink on it), and a hover state."""
    from utils.ui_helpers import legible_on, mix_colors
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_MINUTES_KIND)
    card = due_tray.reminder_card
    palette = APP_CONFIG.get_current_palette()
    assert (f"font-family: '{APP_CONFIG.FONT_FAMILY}'"
            in card.confirmation_label.styleSheet())
    assert palette['TEXT_COLOR'] in card.confirmation_label.styleSheet()
    assert (APP_CONFIG.FONT_AWESOME_FAMILY
            in card.confirmation_glyph.styleSheet())
    wash = mix_colors(palette['BACKGROUND_COLOR'],
                      palette['ACCENT_COLOR'], UNDO_BUTTON_WASH)
    ink = legible_on(palette['ACCENT_COLOR'], wash)
    sheet = card.undo_snooze_button.styleSheet()
    assert f"background-color: {wash};" in sheet
    assert f"color: {ink};" in sheet
    assert "QPushButton:hover" in sheet


# --- R12: snooze vs edits (pins; no behavior change) ------------------------------------


def test_retiming_a_snoozed_reminder_rides_the_new_time(due_tray, monkeypatch):
    """R12(a), pinned through the real edit path: retiming a snoozed
    reminder re-arms it under a new ack id, so the stored snooze keyed by
    the old id never withholds the new row and the new time governs. The
    old entry itself is not dropped at edit time - it lingers until its
    own resurface time and is pruned then."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_HOUR_KIND)
    assert due_tray.reminder_card.row_count() == 0
    due_tray.event_service.update_key(DUE_KEY, FAKE_TODAY, "Doctor",
                                      reminder={"days_before": 0, "time": "15:00"})
    assert due_tray._read_snoozes() == {
        row.ids[0]: FAKE_NOW + datetime.timedelta(hours=1)}
    assert due_tray.reminder_card.row_count() == 0  # the new fire is ahead
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(hours=3))
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card.row_count() == 1
    assert due_tray.reminder_card._rows[0].ids == \
        ("1404-07-18|1404-07-18|0|15:00",)


def test_redating_a_snoozed_reminder_rides_the_new_date(due_tray, monkeypatch):
    """R12(b), pinned through the manager's real redate mutation (upsert
    with the old key in replace_keys): the event moves keys, the old
    snooze id is orphaned - it withholds nothing and is pruned at its own
    resurface time without resurfacing - and the new date's reminder
    walks in under the new key's own id."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_HOUR_KIND)
    new_key = "1404-07-25"
    due_tray.event_service.upsert(new_key, {
        "text": "Doctor", "recurrence": RECURRENCE_NONE,
        "remove_after_finish": False,
        "reminder": {"days_before": 0, "time": "09:00"}},
        replace_keys=[DUE_KEY])
    assert DUE_KEY not in due_tray.user_events
    assert due_tray._read_snoozes() == {
        row.ids[0]: FAKE_NOW + datetime.timedelta(hours=1)}
    assert due_tray.reminder_card.row_count() == 0
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(hours=1))
    due_tray._evaluate_reminders()
    assert due_tray._read_snoozes() == {}
    assert due_tray.reminder_card.row_count() == 0  # the orphan never resurfaces
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: datetime.datetime(2025, 10, 17, 9, 0))
    due_tray._evaluate_reminders()
    assert due_tray.reminder_card.row_count() == 1
    assert due_tray.reminder_card._rows[0].ids == \
        ("1404-07-25|1404-07-25|0|09:00",)


def test_a_retimed_past_time_is_born_acked(due_tray, monkeypatch):
    """R12(c): editing a snoozed reminder's time to one already past
    today born-acknowledges the new occurrence - the row never shows,
    and even past the old snooze's resurface the new occurrence stays
    acked."""
    row = _boot_due(due_tray)
    due_tray._snooze_reminder(list(row.ids), engine.SNOOZE_HOUR_KIND)
    due_tray.event_service.update_key(DUE_KEY, FAKE_TODAY, "Doctor",
                                      reminder={"days_before": 0, "time": "11:00"})
    assert "1404-07-18|1404-07-18|0|11:00" in due_tray._read_acked_reminders()
    assert due_tray.reminder_card.row_count() == 0
    monkeypatch.setattr(due_tray, "_reminder_now",
                        lambda: FAKE_NOW + datetime.timedelta(hours=1))
    due_tray._evaluate_reminders()
    assert "1404-07-18|1404-07-18|0|11:00" in due_tray._read_acked_reminders()
    assert due_tray.reminder_card.row_count() == 0

# --- the card follows the screen it anchors on (O8) -----------------------------------


def _add_today_event(icon, reminder, text="Dentist"):
    """Add a second event to the live store the way the app does: an add that
    lands exactly on the frozen noon is due at once and never born-acked."""
    icon.event_service.add(FAKE_TODAY, text, RECURRENCE_NONE, False, dict(reminder))


@pytest.mark.parametrize("signal_name", [
    "screenAdded", "screenRemoved", "primaryScreenChanged"])
def test_a_screen_change_retargets_a_live_card(make_tray, monkeypatch, signal_name):
    """A monitor appearing, leaving or becoming primary re-targets the card:
    its width, its rows cap and its anchor all follow the tray screen, and it
    stays inside that screen's work area."""
    icon = make_tray({DUE_KEY: _due_event()})
    card = _boot_card(icon, monkeypatch, QRect(0, 0, 1600, 900))
    assert card.width() == ReminderCard.CARD_WIDTH
    assert card._rows_cap == ReminderCard.ROWS_MAX_HEIGHT_PX

    small = QRect(1600, 0, 400, 500)
    monkeypatch.setattr(icon, "_tray_screen", lambda: _FakeScreen(small))
    getattr(QApplication.instance(), signal_name).emit(QApplication.primaryScreen())

    assert card.width() == small.width() - 40
    assert card._rows_cap == small.height() - ReminderCard.CHROME_RESERVE_PX
    assert card._rows_cap < ReminderCard.ROWS_MAX_HEIGHT_PX
    assert card.rows_scroll.maximumHeight() <= card._rows_cap
    assert card.x() == small.right() - card.width() - REMINDER_CARD_EDGE_GAP_PX
    assert card.y() == small.bottom() - card.height() - REMINDER_CARD_EDGE_GAP_PX
    assert small.contains(card.frameGeometry())


def test_a_hidden_card_waits_for_its_next_show_to_move(make_tray, monkeypatch):
    """The screen change is a MOVER, not a shover: a card that is down stays
    exactly where it was until the next round surfaces it."""
    icon = make_tray({DUE_KEY: _due_event()})
    card = _boot_card(icon, monkeypatch, QRect(0, 0, 1600, 900))
    icon._ack_reminder_ids(card.ack_ids())
    assert not card.isVisible()
    before = card.frameGeometry()

    small = QRect(1600, 0, 400, 500)
    monkeypatch.setattr(icon, "_tray_screen", lambda: _FakeScreen(small))
    QApplication.instance().primaryScreenChanged.emit(QApplication.primaryScreen())
    assert card.frameGeometry() == before
    assert card.width() == ReminderCard.CARD_WIDTH


def test_the_card_reads_the_screen_again_when_it_surfaces(make_tray, monkeypatch):
    """A card built on one screen and surfaced again after the tray moved to
    a narrower monitor must land in THAT monitor's work area, with its width
    and rows cap re-derived - the mismatch could only be fixed by a restart
    before."""
    icon = make_tray({DUE_KEY: _due_event()})
    card = _boot_card(icon, monkeypatch, QRect(0, 0, 1600, 900))
    assert card.width() == ReminderCard.CARD_WIDTH
    icon._ack_reminder_ids(card.ack_ids())
    assert not card.isVisible()

    small = QRect(1600, 0, 400, 500)
    monkeypatch.setattr(icon, "_tray_screen", lambda: _FakeScreen(small))
    _add_today_event(icon, {"days_before": 0, "time": "12:00"})
    icon._evaluate_reminders()

    assert card.isVisible() and card.row_count() == 1
    assert card.width() == small.width() - 40
    assert card._rows_cap == small.height() - ReminderCard.CHROME_RESERVE_PX
    assert card.x() == small.right() - card.width() - REMINDER_CARD_EDGE_GAP_PX
    assert card.y() == small.bottom() - card.height() - REMINDER_CARD_EDGE_GAP_PX
    assert small.contains(card.frameGeometry())


# --- the minute tick lands on the wall clock ---------------------------------------


@pytest.mark.parametrize("offset_s", [0, 29, 59])
def test_a_reminder_for_the_next_minute_fires_on_the_tick_after_the_boundary(
        make_tray, monkeypatch, offset_s):
    """P2: a reminder due at 12:01 must be evaluated just after 12:01:00, not
    whenever the launch-anchored 60 s interval happens to land. The tick is
    armed to the boundary, so the tick that follows the boundary is the one
    that surfaces the row."""
    icon = make_tray()
    start = datetime.datetime(2025, 10, 10, 12, 0, offset_s)
    holder = {"now": start}
    monkeypatch.setattr(icon, "_reminder_now", lambda: holder["now"])
    icon.schedule_next_minute_tick()
    # Whatever the launch offset, the armed tick is within a second of the
    # boundary it aims at.
    assert icon.minute_timer.remainingTime() <= (60 - offset_s) * 1000 + 1000

    reminder = {"days_before": 0, "time": "12:01"}
    icon.event_service.add(FAKE_TODAY, "دقیقه بعد", RECURRENCE_NONE, False,
                           reminder=reminder)
    icon._on_reminder_startup_check()
    assert icon.reminder_card is None  # 12:01 has not come yet

    holder["now"] = start + datetime.timedelta(seconds=60 - offset_s,
                                               milliseconds=250)
    icon.minute_timer.timeout.emit()

    card = icon.reminder_card
    assert card is not None and card.isVisible()
    assert card.row_count() == 1
    assert card._rows[0].ids == (engine.ack_id(DUE_KEY, FAKE_TODAY, reminder),)
    # And the next tick is a whole minute out: one evaluation per minute.
    assert icon.minute_timer.remainingTime() >= 59000


@pytest.mark.parametrize("daily", [False, True])
@pytest.mark.parametrize("dpr", [1.25, 1.5])
def test_manager_chip_geometry_survives_reminder_state_changes(
        make_tray, monkeypatch, qtbot, daily, dpr):
    """A fire and acknowledgement change ink, never same-content geometry."""
    icon = make_tray()
    today = jdatetime.date.today()
    occurrence = today + datetime.timedelta(days=2)
    clock = [datetime.datetime.combine(today.togregorian(), datetime.time(9, 29))]
    monkeypatch.setattr(icon, "_reminder_now", lambda: clock[0])
    monkeypatch.setattr(icon, "_ping_reminder", lambda: None)
    icon._reminders_ready = True
    reminder = {"days_before": 2, "time": "09:30"}
    if daily:
        reminder["daily"] = True
    assert icon.event_service.add(occurrence, "Same event", reminder=reminder)
    icon._open_event_manager()
    manager = icon.event_manager_window
    qtbot.waitUntil(lambda: bool(manager._rows))

    def measure():
        row = manager._rows[0]
        chip = row._reminder_chip
        assert chip.isVisible()
        pixmap = QPixmap(round(chip.width() * dpr), round(chip.height() * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        chip.render(pixmap)
        labels = (row.bell_label, row.clock_label, row.lead_label)
        return (chip.size(), chip.layout().contentsMargins(), chip.layout().spacing(),
                tuple((label.text(), label.size(), label.font().family(),
                       label.font().pixelSize(), label.font().weight()) for label in labels),
                pixmap.width(), pixmap.height(), chip.styleSheet(),
                tuple(label.styleSheet() for label in labels))

    before = measure()
    clock[0] += datetime.timedelta(minutes=2)
    icon._evaluate_reminders()
    qtbot.waitUntil(lambda: icon.reminder_card is not None
                    and icon.reminder_card.isVisible())
    pending = measure()
    assert pending == before

    qtbot.mouseClick(icon.reminder_card.ack_all_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not icon.reminder_card.isVisible())
    qtbot.waitUntil(lambda: manager._rows[0]._reminder_chip.isVisible())
    after = measure()
    assert after[:6] == before[:6]
    if daily:
        assert after[6] == before[6]
        assert after[7] == before[7]
    else:
        assert after[6] != before[6]
        assert after[7] != before[7]
