"""F9: release what a rebuild replaces (G5) - R13-16, 29, 55, 67, 78.

Every surface here builds a fresh tree on a repeatable act (a day menu, a tray
menu rebuild, a gallery session, a midnight reschedule, an update retry). Each
test drives the real act and then counts what is left behind, so a tree that
outlives the thing it replaced fails on the count - not on an implementation
detail.
"""
import gc
import weakref
from collections import Counter

import jdatetime
import pytest
from PySide6.QtCore import QEvent, QPoint, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import QApplication, QMenu, QWidgetAction
from shiboken6 import isValid

import core.app_controller as controller_module
import ui.widgets.calendar_day_cell as day_cell_module
from ui.windows import calendar_window as calendar_window_module
from ui.widgets.calendar_day_cell import CenteredTextMenu, ClickableLabel


def _flush_deletes(qtbot, ms=10):
    """Land every deferred delete, then let a queued child timer fire."""
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qtbot.wait(ms)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _day_menu_event(cell):
    return QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5),
                             cell.mapToGlobal(QPoint(5, 5)))


class _StubExecMenu(CenteredTextMenu):
    """Non-blocking exec: PySide honours a subclass override, never a patched
    method on the native QMenu class."""

    def exec(self, *args, **kwargs):
        return None


class _StubQMenu(QMenu):
    def exec(self, *args, **kwargs):
        return None


@pytest.fixture
def cell(qtbot):
    label = ClickableLabel()
    qtbot.addWidget(label)
    label.jalali_date = jdatetime.date(1404, 5, 2)
    label.setText("۲")
    return label


@pytest.fixture
def open_calendar(qtbot):
    widget = calendar_window_module.PersianCalendarWidget({}, {})
    qtbot.addWidget(widget)
    widget.show()
    return widget


# --- R13-16: the day menu and the header menu --------------------------------------


def test_a_day_menu_is_released_when_it_closes(qtbot, cell, monkeypatch):
    """R13-16: every right-click used to leave the whole menu object tree
    parented on the cell - a day's worth of menus after a day's worth of
    right-clicks."""
    monkeypatch.setattr(day_cell_module, "CenteredTextMenu", _StubExecMenu)

    for _ in range(20):
        cell.contextMenuEvent(_day_menu_event(cell))
    _flush_deletes(qtbot)

    assert cell.findChildren(QMenu) == []
    assert cell.findChildren(QWidgetAction) == []


def test_the_go_to_date_menu_is_released_when_it_closes(qtbot, open_calendar,
                                                       monkeypatch):
    """R13-16: the header's «برو به تاریخ» menu leaked the menu and a
    QWidgetAction parented on the calendar itself, once per open."""
    monkeypatch.setattr(calendar_window_module, "PlainMenu", _StubQMenu)

    for _ in range(20):
        open_calendar._show_go_to_date_menu(QPoint(5, 5))
    _flush_deletes(qtbot)

    assert open_calendar.findChildren(QMenu) == []
    assert open_calendar.findChildren(QWidgetAction) == []


# --- R13-29: the tray menu rebuild -------------------------------------------------


def test_a_tray_menu_rebuild_releases_what_it_replaced(tray, qtbot):
    """R13-29: each rebuild built a new menu whose eleven widget rows were
    parented to the TRAY, so nothing was ever collected."""
    first = tray.contextMenu()
    assert first is not None

    for _ in range(20):
        tray._setup_context_menu()
    _flush_deletes(qtbot)

    current = tray.contextMenu()
    assert current is not first
    assert len(current.actions()) == 23
    assert len([a for a in current.actions() if isinstance(a, QWidgetAction)]) == 12
    assert tray.findChildren(QWidgetAction) == []
    assert not isValid(first)  # the replaced menu died with its rows


# --- R13-55: the theme gallery session ---------------------------------------------


def test_the_gallery_releases_a_closed_window(tray, qtbot):
    """R13-55: every open/close cycle leaked the whole window (181 widgets)
    because its two lambdas sat in a signal cycle only Python could see."""
    tray._open_theme_gallery()
    first = tray.theme_gallery_window
    assert first is not None and first.isVisible()
    first_ref = weakref.ref(first)
    first.close()
    _flush_deletes(qtbot)

    # One warm-up cycle: the tray keeps the window it last built, so the
    # steady state is that window plus nothing else. The test's own reference
    # to the first one is dropped here - holding it would be the test leaking,
    # not the app.
    tray._open_theme_gallery()
    tray.theme_gallery_window.close()
    _flush_deletes(qtbot)
    del first

    def census():
        return Counter((type(w).__name__, w.objectName())
                       for w in QApplication.allWidgets())

    # The whole-app census sees whatever another test left behind as well, and
    # the interpreter decides when a collectable cycle goes: a collect landing
    # inside the measurement reads exactly like this surface leaking. Land that
    # debris before the baseline, then keep the collector quiet across the
    # cycles so anything THIS surface leaves stays visible at the final count.
    gc.collect()
    baseline = census()
    gc.disable()
    try:
        for _ in range(20):
            tray._open_theme_gallery()
            window = tray.theme_gallery_window
            window.close()
            _flush_deletes(qtbot)
    finally:
        gc.enable()

    final = census()
    assert final == baseline
    assert first_ref() is None or not isValid(first_ref())

    # The live window carries exactly one of each connection on every cycle;
    # the closed windows' own connections died with the census above.
    live = tray.theme_gallery_window
    assert live.filter_control.receivers("2filterChanged(QString)") == 1
    assert live.grid.receivers("2itemDoubleClicked(QListWidgetItem*)") == 1

    tray.theme_gallery_window.deleteLater()
    _flush_deletes(qtbot)


# --- R13-78: the midnight reschedule -----------------------------------------------


def test_a_midnight_reschedule_reuses_the_one_timer(tray):
    """R13-78: stopping the armed timer then ``del``-ing the Python name left
    the QTimer child alive, so one clock change plus one resume left three."""
    before = len(tray.findChildren(QTimer))
    tray.schedule_next_midnight_check()
    timer = tray._midnight_timer

    for _ in range(20):
        tray.schedule_next_midnight_check()
    tray._handle_system_time_change()

    assert tray._midnight_timer is timer
    assert len(tray.findChildren(QTimer)) == before
    assert timer.isActive()


# --- R13-67: the update flow's deferrals -------------------------------------------


def test_the_first_update_check_is_the_trays_own_timer(tray, monkeypatch):
    """R13-67: the boot kickoff used a static singleShot, which outlives the
    tray it reports to."""
    monkeypatch.setattr(controller_module, "AUTO_CHECK_KICKOFF_MS", 12000)
    tray._schedule_auto_check_kickoff()

    timer = getattr(tray, "_auto_check_kickoff_timer", None)
    assert isinstance(timer, QTimer)
    assert timer.parent() is tray
    assert timer.isSingleShot() and timer.isActive()
    assert timer.interval() == 12000


def test_the_update_retries_are_the_trays_own_timers(tray, monkeypatch):
    """R13-67: both retries were static singleShots. Each now arms the tray's
    own timer, and a re-arm replaces the previous attempt instead of stacking
    a second one."""
    monkeypatch.setattr(controller_module, "AUTO_CHECK_RETRY_DELAY_MS", 9000)
    tray._round_was_manual = False
    tray._auto_check_retries = 0

    tray._on_check_concluded(True)
    retry = getattr(tray, "_auto_check_retry_timer", None)
    assert isinstance(retry, QTimer) and retry.parent() is tray
    assert retry.isSingleShot() and retry.isActive()
    assert retry.interval() == 9000

    tray._on_check_concluded(True)
    assert tray._auto_check_retry_timer is not retry
    assert not retry.isActive()

    monkeypatch.setattr(controller_module, "HOLIDAY_RETRY_DELAY_MS", 7000)
    tray._round_was_manual = False
    tray._holiday_retries = 0
    tray._on_round_finished(controller_module.APP_STATE_CURRENT,
                            controller_module.HOLIDAYS_STATE_FAILED)
    quiet = getattr(tray, "_holiday_retry_timer", None)
    assert isinstance(quiet, QTimer) and quiet.parent() is tray
    assert quiet.isSingleShot() and quiet.isActive()
    assert quiet.interval() == 7000


def test_a_deferral_dies_with_the_tray(tray, qtbot, monkeypatch):
    """The receiver-aware half: the timer is a child of the tray, so disposing
    the tray disposes the deferral - a static singleShot would fire anyway."""
    monkeypatch.setattr(controller_module, "AUTO_CHECK_KICKOFF_MS", 60000)
    tray._schedule_auto_check_kickoff()
    timer = tray._auto_check_kickoff_timer

    tray.deleteLater()
    qtbot.wait(20)

    assert not isValid(timer)
