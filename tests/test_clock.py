"""Clock/rollover tests: midnight scheduling, day rollover, time-change filter."""
import datetime

import pytest
from PySide6.QtCore import QTimer

import jdatetime

from utils.event_io import make_event_key
from utils.native_events import TimeChangeEventFilter


def test_schedule_next_midnight_check_plans_until_midnight(tray):
    tray.schedule_next_midnight_check()
    from utils.date_utils import ms_until_midnight
    expected = ms_until_midnight(datetime.datetime.now()) + 500
    timer = tray._midnight_timer
    assert isinstance(timer, QTimer) and timer.isActive()
    assert timer.isSingleShot()
    # Allow a small scheduling slack around the computed instant.
    assert abs(timer.remainingTime() - expected) <= 1500


def test_rescheduling_rearms_the_one_timer(tray):
    """R13-78: a reschedule re-aims the session's one timer - the old arm is
    stopped, not left behind as an orphaned child."""
    tray.schedule_next_midnight_check()
    timer = tray._midnight_timer
    tray.schedule_next_midnight_check()
    assert tray._midnight_timer is timer
    assert timer.isActive()
    assert timer.isSingleShot()


def test_midnight_trigger_updates_icon_and_reschedules(tray, monkeypatch):
    calls = []
    monkeypatch.setattr(tray, "update_tray_icon", lambda force=False: calls.append(force))
    tray.schedule_next_midnight_check()

    tray._on_midnight_timer_triggered()

    assert calls == [True]                       # tray icon refreshed
    assert tray._midnight_timer.isActive()       # next rollover scheduled


def test_midnight_trigger_cleans_expired_events(tray):
    today = jdatetime.date.today()
    # timedelta arithmetic, not replace(day=day-1): on the 1st of a month
    # replace() pins the date to TODAY and the "expired" event never expires.
    yesterday_key = make_event_key(today - datetime.timedelta(days=1), "none")
    tray.user_events[yesterday_key] = {"text": "old", "recurrence": "none", "remove_after_finish": True}
    tray.schedule_next_midnight_check()

    tray._on_midnight_timer_triggered()

    assert yesterday_key not in tray.user_events


def test_system_time_change_refreshes_everything(tray, monkeypatch):
    calls = []
    monkeypatch.setattr(tray, "update_tray_icon", lambda force=False: calls.append(force))
    tray.schedule_next_midnight_check()

    tray._handle_system_time_change()

    assert calls == [True]
    assert tray._midnight_timer.isActive()


def test_minute_tick_skips_when_date_unchanged(tray, monkeypatch):
    """The real wiring: the minute timer's timeout reaches update_tray_icon
    unforced, and an unchanged date ends in its early return - no icon work.
    """
    icons = []
    monkeypatch.setattr(tray, "setIcon", lambda icon: icons.append(icon))

    tray.update_tray_icon(force=True)  # establish the date the tray last drew
    icons.clear()

    tray.minute_timer.timeout.emit()
    assert icons == []  # unchanged date: the tick is a no-op

    # A changed date redraws through the same unpatched path.
    tray._last_tray_date = jdatetime.date.today() - datetime.timedelta(days=1)
    tray.minute_timer.timeout.emit()
    assert len(icons) == 1


def test_time_change_filter_is_inactive_off_windows(qtbot):
    seen = []
    event_filter = TimeChangeEventFilter(lambda: seen.append(1))
    # Non-Windows message streams are ignored; nothing may crash or fire.
    result = event_filter.nativeEventFilter("windows_generic_MSG", None)
    assert result in ((False, 0), False)
    result = event_filter.nativeEventFilter("cocoa_msg_event", None)
    assert result in ((False, 0), False)
    assert seen == []


# --- WM_TIMECHANGE coalescing -------------------------------------------------
#
# Windows broadcasts WM_TIMECHANGE to every top-level window and the time service
# can emit a burst of them while re-syncing. Each message used to cost a full
# refresh (expiry cleanup + calendar rebuild + tray repaint + midnight
# reschedule); a burst now costs exactly one. The coalescing window is patched
# down to 10 ms so these tests stay fast and deterministic.


def _fast_coalesce(monkeypatch):
    import core.app_controller as controller

    monkeypatch.setattr(controller, "TIME_CHANGE_COALESCE_MS", 10)


def test_time_change_burst_coalesces_into_one_refresh(tray, monkeypatch, qtbot):
    """A burst of native messages must cost exactly ONE application refresh."""
    _fast_coalesce(monkeypatch)
    calls = []
    monkeypatch.setattr(tray, "update_tray_icon", lambda force=False: calls.append(force))

    for _ in range(50):
        tray._on_system_time_change()

    assert calls == []                        # nothing ran per message
    assert tray._time_change_messages == 50   # every message was counted

    qtbot.waitUntil(lambda: calls == [True], timeout=2000)
    assert calls == [True]                    # exactly one coalesced refresh
    assert tray._time_change_messages == 0    # counter reset by the refresh


def test_time_change_burst_does_not_touch_the_midnight_timer(tray, monkeypatch):
    """Arming the coalescer must do no refresh work at all (no per-message churn)."""
    _fast_coalesce(monkeypatch)
    calls = []
    monkeypatch.setattr(tray, "update_tray_icon", lambda force=False: calls.append(force))
    before = tray._midnight_timer

    for _ in range(25):
        tray._on_system_time_change()

    assert calls == []
    assert tray._midnight_timer is before  # untouched until the burst settles


def test_single_time_change_is_not_lost_to_the_debounce(tray, monkeypatch, qtbot):
    """A genuine one-off change still refreshes (just after the quiet window)."""
    _fast_coalesce(monkeypatch)
    calls = []
    monkeypatch.setattr(tray, "update_tray_icon", lambda force=False: calls.append(force))

    tray._on_system_time_change()

    qtbot.waitUntil(lambda: calls == [True], timeout=2000)
    assert tray._midnight_timer.isActive()  # rollover still scheduled


def test_time_change_filter_feeds_the_coalescer(tray):
    """The installed filter must feed the coalescer, never the work directly."""
    assert tray.event_filter.on_time_change_callback == tray._on_system_time_change


# --- the minute tick on the wall clock -------------------------------------------
#
# A fixed 60 000 ms interval counts from launch, so a reminder due at HH:MM
# could be evaluated up to a minute late. The tick is a single shot re-armed
# from the clock after every fire: it lands just past the boundary and no
# drift can accumulate.

MINUTE_TICK_BUFFER_MS = 250


def _freeze_clock(tray, monkeypatch, now):
    """Freeze the controller's one clock seam on a mutable holder."""
    holder = {"now": now}
    monkeypatch.setattr(tray, "_reminder_now", lambda: holder["now"])
    return holder


@pytest.mark.parametrize("offset_s", [0, 29, 59])
def test_the_minute_tick_is_armed_to_the_next_wall_clock_minute(
        tray, monkeypatch, offset_s):
    """For a launch at :00, :29 and :59 past the minute, the armed delay is
    the real gap to the boundary - so the evaluate lands within a second of
    HH:MM:00 whatever the launch offset was."""
    _freeze_clock(tray, monkeypatch,
                  datetime.datetime(2025, 10, 10, 9, 41, offset_s))
    tray.schedule_next_minute_tick()
    to_boundary = (60 - offset_s) * 1000
    assert tray.minute_timer.isSingleShot()
    assert abs(tray.minute_timer.remainingTime()
               - (to_boundary + MINUTE_TICK_BUFFER_MS)) <= 100
    # The lateness the old launch-anchored interval allowed, gone.
    assert tray.minute_timer.remainingTime() - to_boundary <= 1000


def test_the_tick_rearms_to_the_next_boundary_after_a_time_jump(
        tray, monkeypatch):
    """No fixed interval: every arm reads the clock, so a jump back or forward
    lands on the boundary that follows the new time."""
    holder = _freeze_clock(tray, monkeypatch,
                           datetime.datetime(2025, 10, 10, 10, 0, 0))
    tray.schedule_next_minute_tick()
    assert abs(tray.minute_timer.remainingTime() - 60250) <= 100
    tray.minute_timer.timeout.emit()  # the tick re-arms itself
    assert abs(tray.minute_timer.remainingTime() - 60250) <= 100
    holder["now"] = datetime.datetime(2025, 10, 10, 9, 30, 0)  # jumped back
    tray.schedule_next_minute_tick()
    assert abs(tray.minute_timer.remainingTime() - 60250) <= 100
    holder["now"] = datetime.datetime(2025, 10, 10, 12, 34, 56, 500000)
    tray.schedule_next_minute_tick()
    assert abs(tray.minute_timer.remainingTime() - 3750) <= 100


def test_a_system_time_change_realigns_the_minute_tick(tray, monkeypatch):
    """A manual or DST clock change moves the boundary the tick is aimed at."""
    holder = _freeze_clock(tray, monkeypatch,
                           datetime.datetime(2025, 10, 10, 9, 0, 0))
    tray.schedule_next_minute_tick()
    holder["now"] = datetime.datetime(2025, 10, 10, 9, 0, 40, 250000)
    tray._handle_system_time_change()
    assert abs(tray.minute_timer.remainingTime() - 20000) <= 100


def test_the_midnight_handler_realigns_the_minute_tick(tray, monkeypatch):
    """The midnight handler fires 500 ms past the boundary - after the minute
    tick of that same minute - and must leave the next tick on the boundary."""
    holder = _freeze_clock(tray, monkeypatch,
                           datetime.datetime(2025, 10, 11, 0, 0, 0, 500000))
    tray.schedule_next_minute_tick()
    holder["now"] = datetime.datetime(2025, 10, 11, 0, 0, 0, 600000)
    tray._on_midnight_timer_triggered()
    assert abs(tray.minute_timer.remainingTime() - 59650) <= 100


def test_one_tick_evaluates_the_reminders_once_and_arms_a_full_minute(
        tray, monkeypatch):
    """The re-arm must not let a second tick land inside the same minute, and
    one tick is one evaluate."""
    _freeze_clock(tray, monkeypatch,
                  datetime.datetime(2025, 10, 10, 10, 0, 0))
    tray.schedule_next_minute_tick()
    calls = []
    monkeypatch.setattr(tray, "_evaluate_reminders", lambda: calls.append(1))
    tray.minute_timer.timeout.emit()
    assert calls == [1]
    assert tray.minute_timer.remainingTime() >= 59000
