"""
App Controller
---------------------------

This module contains the `SystemTrayIcon` class, which serves as the main
controller for the application. It manages:
- The system tray icon itself, including its appearance and tooltip.
- The context menu (right-click menu).
- Loading and saving application settings (theme, auto-start) and user data (events).
- Creating and managing the lifecycle of the main application windows (calendar, converter).
- Handling system events like time changes and application activation.
"""
import os
import sys
import time
import datetime
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional

import jdatetime
from PySide6.QtCore import (QCoreApplication, QEvent, QEventLoop, QRect, QTimer,
                            QUrl, Qt)
from PySide6.QtGui import QCursor, QDesktopServices, QIcon
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from config import APP_CONFIG
from core.event_service import EventService
from core import portable_update
from portable_common import (AutostartBusyError, app_folder_in_temp,
                             autostart_run_lock, normalize_version,
                             version_fits_file_resource)
from core.reminder_engine import (
    SNOOZE_CUSTOM_KIND,
    SNOOZE_KINDS,
    allowed_snooze_kinds,
    collapse_due,
    custom_snooze_available,
    due_reminders,
    newly_armed_past,
    parse_ack_id,
    prune_ack_ids,
    prune_snoozes,
    reminder_map,
    snooze_target_allowed,
    snooze_until,
)
from ui.windows.calendar_window import PersianCalendarWidget
from ui.windows.converter_window import DateConverterWindow
from ui.windows.date_distance_window import DateDistanceWindow
from ui.windows.event_manager_window import EventManagerWindow
from ui.windows.help_window import HelpWindow
from ui.windows.holiday_viewer_window import HolidayViewerWindow
from ui.windows.theme_gallery_window import ThemeGalleryWindow
from ui.widgets.reminder_card import ReminderCard
from ui.widgets.tray_menu import build_tray_menu
from ui.widgets.menu_widgets import restyle_open_menus
from ui.widgets.confirm_dialog import ConfirmDialog, pin_dialog_wrappers
from ui.widgets.download_dialog import (DownloadProgressBubble,
                                        DownloadUpdateDialog, megabyte_text)
from core.update_checker import (
    APP_STATE_CURRENT,
    APP_STATE_FAILED,
    APP_STATE_LIMITED,
    APP_STATE_SKIPPED,
    APP_STATE_UNAVAILABLE,
    APP_STATE_UPDATE_FOUND,
    DAY_MS,
    FAILURE_SERVER,
    FAILURE_SLOW,
    FAILURE_UNREACHABLE,
    HOLIDAYS_STATE_CURRENT,
    HOLIDAYS_STATE_FAILED,
    HOLIDAYS_STATE_UPDATED,
    RELEASE_NOTES_VIEW_LINES,
    UpdateCache,
    UpdateChecker,
    file_sha256,
    should_notify,
    update_download_path,
)
from utils.date_utils import (ms_until_midnight, ms_until_next_minute,
                              persian_month_name, persian_weekday_name,
                              to_persian_digits)
from utils.event_io import (
    RECURRENCE_NONE,
    REMINDER_DAILY_FIELD,
    events_on_date,
    normalize_reminder,
)
from utils.holiday_io import read_version, resolve_holidays_store
from utils.json_settings import JsonSettings
from utils.logger import setup_logging
from utils.native_events import TimeChangeEventFilter
from utils.notification_sound import play_reminder_sound, prewarm_reminder_sound
from utils.startup_registry import RUN_KEY_PATH, StartupRegistry
from utils.windows_theme import WindowsThemeBackend
from utils.ui_helpers import (center_on_screen, create_tray_pixmap,
                              global_scrollbar_stylesheet, legible_on)

if TYPE_CHECKING:
    from ui.windows.tutorial_window import TutorialWindow

logger = setup_logging(__name__)

# A failed AUTO check is retried on this cadence, at most this many times per
# session (reset on any clean check).
AUTO_CHECK_RETRY_DELAY_MS = 10 * 60 * 1000
AUTO_CHECK_MAX_RETRIES = 3

# The 24h gate is enforced by _auto_check_updates itself; this recurring timer is
# what makes the gate REACHED again: a one-shot timer fires once per session, so
# a machine that sleeps instead of rebooting would never check again after launch.
AUTO_CHECK_REARM_INTERVAL_MS = 60 * 60 * 1000

# QTimer takes a 32-bit millisecond interval. A stored GitHub pause is normally
# minutes away, but it comes out of a settings file: a corrupt or absurd stamp
# must cap the wait, not raise out of a timer arm.
MAX_TIMER_INTERVAL_MS = 2_147_483_647


def pause_retry_delay_ms(wait_s: int) -> int:
    """How long to wait before re-asking GitHub after it named a reset.

    The reset IS the delay: retrying sooner is what turns a pause into a ban,
    and the session's hourly horizon is no reason to sit on a shorter one. The
    cap is only QTimer's integer range - a longer wait is re-asked by the
    hourly re-arm anyway, which is refused without a request.
    """
    return min(max(AUTO_CHECK_RETRY_DELAY_MS, int(wait_s) * 1000),
               MAX_TIMER_INTERVAL_MS)

# The session's first automatic check. Armed as the tray's own single-shot (a
# child timer, never a static QTimer.singleShot): the boot grace exists so the
# tray comes up before network work, and the deferral must die with the tray.
AUTO_CHECK_KICKOFF_MS = 30 * 1000

# A failed HOLIDAY fetch is retried quietly on its own cadence, separate from the
# app verdict: it must never re-pop the update popup or stamp "last checked".
HOLIDAY_RETRY_DELAY_MS = 10 * 60 * 1000
HOLIDAY_RETRY_MAX_ATTEMPTS = 3

# Every manual round report shares one replacement key, so a second result
# rewrites the open notice (and raises it) instead of stacking a second window.
# The update popup outranks these notices and dismisses only this key's notice.
UPDATE_CHECK_NOTICE_KEY = "update-check"

# A refused portable apply re-words the notice already on screen rather than
# stacking another window.
PORTABLE_APPLY_NOTICE_KEY = "portable-apply"

# The collapsed download's bubble keeps this much air from the work area's
# bottom-right corner - the tray's own corner, where the icon it collapsed
# from sits.
DOWNLOAD_BUBBLE_EDGE_GAP_PX = 12

# Windows broadcasts WM_TIMECHANGE to every top-level window, and the time
# service can emit a burst of them while re-syncing. Coalescing them makes a
# burst of any length cost one refresh (expiry cleanup + calendar rebuild + tray
# repaint + midnight reschedule), which runs once the burst has gone quiet for
# this long.
TIME_CHANGE_COALESCE_MS = 300

# The minute tick is armed to the wall-clock minute, plus this much air: Qt's
# timer may wake a hair before the delay it was given, and a tick that reads
# the previous minute would leave the reminder waiting for the NEXT one - the
# exact minute-late behavior the alignment exists to remove.
MINUTE_TICK_BUFFER_MS = 250

# How long a prewarm round waits before asking again while one of the app's own
# windows holds the keyboard. The prewarm shows the hidden popup to touch its
# first paint, and a show takes the keyboard, so a round that arrives mid-typing
# stands down (see SystemTrayIcon._prewarm_calendar) and retries on this beat
# instead of taking the caret.
PREWARM_RETRY_MS = 5000

# Windows silently truncates tray tooltips at ~128 characters. Build the tooltip
# by priority (weekday, date, holidays, then the event text) and trim the
# lowest-priority content ourselves instead of losing the tail mid-line.
WINDOWS_TOOLTIP_MAX_CHARS = 127

# A section header only means something with the text under it: the trimmer
# drops a header together with the section's last content line, because a
# dangling «رویداد:» reads as if the event had no text at all.
TOOLTIP_SECTION_HEADERS = ("تعطیلی:", "رویداد:", "رویدادها:")

# The reminder card's inset: its air from the work area's edges at the
# bottom-right anchor.
REMINDER_CARD_EDGE_GAP_PX = 10

# The grounds the tray glyph is actually painted on: the Windows taskbar's own
# tones (the strip's light and dark modes), NOT the app palette's surface,
# which follows a different judgement. Pure #FFF/#000 read on both unaided;
# the palette-borrowed event and holiday inks reach their 3:1 floor through
# legible_on() against whichever ground the backend names.
NOMINAL_TASKBAR_LIGHT_GROUND = "#f3f3f3"
NOMINAL_TASKBAR_DARK_GROUND = "#202020"

# Autostart is OPT-OUT for the installed flavor and OFF for the portable one:
# a flavor-scoped verdict that lives in config (AUTOSTART_FIRST_RUN_DEFAULT)
# next to the Run value name the flavor selects. An existing explicit False
# must never be read as "missing" and re-enabled - the missing-vs-False
# distinction is made with JsonSettings.contains() in _load_settings.

def _startup_executable_value() -> str:
    """The quoted executable path the autostart Run entry should hold.

    Frozen builds point at the running executable; development runs resolve
    ``sys.argv[0]`` to an ABSOLUTE path first - a bare relative name would make
    the Run entry depend on whatever working directory the process happened to
    be launched from, and the entry would not survive a launch from another
    directory.
    """
    if getattr(sys, 'frozen', False):
        return f'"{sys.executable}"'
    return f'"{Path(sys.argv[0]).resolve()}"'


def _unquote_run_value(value: object) -> str:
    """A Run value with its surrounding quotes removed (or '' if not a string)."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    return text


def _same_startup_executable(entry: object, expected: str) -> bool:
    """Whether two Run values name the same executable path.

    Quoting, case, separator and 8.3-vs-long spelling are irrelevant on
    Windows; the portable Run value name is shared by every portable copy, so
    an entry naming a different path belongs to another copy. A path whose
    identity cannot be established compares as different (conservative: an
    unknown entry is never deleted as "ours").
    """
    if not isinstance(entry, str):
        return False

    left, right = _unquote_run_value(entry), _unquote_run_value(expected)
    if not left or not right:
        return False
    if os.path.normcase(os.path.normpath(left)) == \
            os.path.normcase(os.path.normpath(right)):
        return True
    # Resolving realpath turns a 16-bit 8.3 spelling into its long form when
    # the file exists; it never raises, so a missing path just stays unequal.
    try:
        if os.path.normcase(os.path.realpath(left)) == \
                os.path.normcase(os.path.realpath(right)):
            return True
    except OSError:
        pass
    # Same file identity when both exist IN THE SAME FOLDER (case/8.3
    # aliases); a hard link in another folder names that copy's path, not ours.
    try:
        if os.path.normcase(os.path.realpath(os.path.dirname(left))) != \
                os.path.normcase(os.path.realpath(os.path.dirname(right))):
            return False
        return os.path.samefile(left, right)
    except OSError:
        return False


def _startup_entry_names_a_live_copy(entry: object, expected: str) -> bool:
    """Whether a shared portable Run entry points at another existing copy.

    Automatic ON reconciliation may repair this copy's own entry (spelling
    drift) or a stale path (a moved stick), but must not reassign an entry
    that names a live executable of a different copy - only the user's
    explicit toggle does that. A missing path is stale, not another owner.
    """
    if _same_startup_executable(entry, expected):
        return False
    target = _unquote_run_value(entry)
    if not target:
        return False
    try:
        return os.path.isfile(target)
    except OSError:
        return False

# Test hook for the holiday updater: pretend the local store has this data
# version instead of the real one. Set to 0 to force the updater to see the
# remote file (currently version 140500) as newer and apply it.
DEBUG_DATA_VERSION_ENV = "SHAMSITRAY_DEBUG_DATA_VERSION"

class SystemTrayIcon(QSystemTrayIcon):
    """The main application controller, managing the tray icon, windows, and settings."""

    def __init__(self, settings: Optional[JsonSettings] = None,
                 startup_registry: Optional[StartupRegistry] = None,
                 theme_backend: Optional[WindowsThemeBackend] = None,
                 launched_by_updater: bool = False):
        super().__init__()
        self.settings = settings if settings is not None else JsonSettings()
        # An updater-launched successor has a bounded readiness deadline; its
        # boot reconciliation must not wait on another copy's autostart lock.
        self._launched_by_updater = launched_by_updater
        # Every autostart registry operation goes through this seam, so the
        # policy below can be driven against an in-memory backend in tests
        # without touching the real HKCU hive.
        self.startup_registry = startup_registry if startup_registry is not None else StartupRegistry()
        # The 'system' theme mode's winreg read works the same way: a backend
        # that can stand in for the real unreadable host in tests.
        self.theme_backend = theme_backend if theme_backend is not None else WindowsThemeBackend()
        self.holidays_cache = resolve_holidays_store()
        # The bundled data covers a limited year range, and a missing current
        # year is a silent cliff - Fridays still render red while official
        # holidays quietly vanish. Say so in the log.
        _current_year = jdatetime.date.today().year
        if not self.holidays_cache.get(_current_year):
            logger.warning(
                f"No holiday data for the current Jalali year {_current_year}; "
                f"official holidays will be missing until the holiday data is updated.")
        # The store is owned by the EventService, named here as the public
        # attribute the UI layers reach: every mutation and every save goes
        # through it, so the calendar, the tray and the disk can never
        # disagree. ``user_events`` below is a live view of its dict.
        self.event_service = EventService()
        # The service stays Qt-free; the application supplies the themed failure
        # dialog for interactive saves (background cleanup passes notify=False
        # inside the service and never calls this) and the one post-save refresh
        # for the calendar, tray and manager.
        self.event_service.on_save_error = self._notify_save_failed
        self.event_service.on_store_changed = self._refresh_after_events_changed
        # Window references are created lazily; they must exist (as None) before
        # _clean_expired_events can run, because it refreshes the calendar when
        # events expire.
        self.calendar_widget: Optional[PersianCalendarWidget] = None
        self.converter_window: Optional[DateConverterWindow] = None
        self.distance_window: Optional[DateDistanceWindow] = None
        self.event_manager_window: Optional[EventManagerWindow] = None
        self.holiday_viewer_window: Optional[HolidayViewerWindow] = None
        self.tutorial_window: Optional["TutorialWindow"] = None
        self.help_window: Optional[HelpWindow] = None
        self.theme_gallery_window: Optional[ThemeGalleryWindow] = None
        # Built lazily on the first evaluate that has rows; declared here so
        # _apply_theme (which re-styles it when visible) can run before the
        # reminder block at the end of __init__ seeds the rest.
        self.reminder_card: Optional[ReminderCard] = None
        # The screen the card's work-area mover is wired to: the card follows
        # the tray's screen, and the mover connection moves with it.
        self._reminder_card_screen = None
        # The theme the gallery session is anchored on: previews revert to it
        # on any gallery close that is not an apply. «اعمال» re-anchors it onto
        # the applied theme, so nothing un-applied can ever be lost. None until
        # a fresh session starts (a visible gallery keeps its anchor).
        self._gallery_original_theme: Optional[str] = None
        # The gallery's in-flight preview - the pick the user is currently
        # eyeing. The gallery previews inside its own calendar panel (nothing
        # else repaints), so this is only the session's memory of it; it rides
        # along to the window's next show and is never persisted.
        self._gallery_pending_theme: Optional[str] = None

        self._clean_expired_events()

        self.calendar_widget = PersianCalendarWidget(self.holidays_cache, self.user_events,
                                                     reminder_prefill=self.reminder_prefill)
        # Evaluated when the calendar records an outside-click dismissal, so
        # the tray click that follows can tell its own press from a separate
        # tray click inside the marker's age window.
        self.calendar_widget.cursor_over_tray_probe = self._cursor_is_over_tray
        self.calendar_widget.event_added.connect(self.add_user_event)
        self.calendar_widget.event_removed.connect(self.remove_user_event)
        self.calendar_widget.event_removed_by_key.connect(self.remove_user_event_by_key)
        self.calendar_widget.event_updated_by_key.connect(self.update_user_event_by_key)
        # The card's ordering under the popup ends with it: the popup leaving
        # is what raises the card back over whatever it left on top.
        self.calendar_widget.popup_hidden.connect(self._on_calendar_popup_hidden)

        # F1 works from anywhere in the app - the popup, a tool window, the
        # manager's editor - and from a cold start, before the popup has ever
        # been shown. A QShortcut cannot do that: one parented to a widget
        # whose window has never been shown is not in Qt's shortcut map yet,
        # and the calendar is a popup that arrives on the first tray click.
        # So the key is watched on the application instead. F1 is unbound in
        # every field, so nothing is taken from a control that owns it.
        QApplication.instance().installEventFilter(self)

        # A static singleShot holds the bound method - and with it the whole
        # controller - until it fires, so a controller with no other references
        # is kept alive (and its prewarm then fires inside some later event
        # loop). A child timer dies with the controller: the prewarm can never
        # outlive its owner.
        self._prewarm_timer = QTimer(self)
        self._prewarm_timer.setSingleShot(True)
        self._prewarm_timer.setInterval(1000)
        self._prewarm_timer.timeout.connect(self._prewarm_calendar)
        self._prewarm_timer.start()

        # Parked here by tray_menu.close_menu_then; see _run_menu_deferral.
        self._menu_deferral = None
        self._menu_deferral_payload = None

        # A collapsed download's tray-corner bubble, and the last progress the
        # controller saw: the bubble is created on the first collapse, so it
        # has to be seeded from what the card already showed. Declared before
        # the first _apply_theme() pass, which reaches an open bubble.
        self._download_bubble = None
        self._download_progress = (0, 0)

        self._load_settings()
        self._validate_and_apply_startup_setting()
        self._apply_theme()
        self.activated.connect(self.on_tray_icon_activated)
        self._setup_timers()
        self._setup_update_checker()
        self.update_tray_icon(force=True)

        # --- reminders --------------------------------------------------------------
        # Warm the reminder ping's registry plan and wav samples now, so the
        # first card's sound starts without a cold registry or disk read on
        # the path that surfaces it. The prewarm runs off the GUI thread; a
        # disabled sound setting skips it entirely.
        if self._reminder_sound_enabled():
            prewarm_reminder_sound()
        # The born-ack snapshot starts None and the store hook ignores reminder
        # work while it is None, so the seed below (after the startup cleanup
        # that opened __init__) anchors the diff on the settled store and the
        # cleanup's own commits cannot arm anything.
        self._reminder_rows_snapshot: Optional[Dict[str, Optional[dict]]] = None
        self._reminders_ready = False
        self._reminder_rows_snapshot = reminder_map(self.user_events)
        # The first evaluate waits a few seconds past boot: a card popping
        # over the desktop the instant the tray appears reads as an
        # intrusion, and a child timer dies with the controller like every
        # other deferral here.
        self._reminder_startup_timer = QTimer(self)
        self._reminder_startup_timer.setSingleShot(True)
        self._reminder_startup_timer.setInterval(5000)
        self._reminder_startup_timer.timeout.connect(self._on_reminder_startup_check)
        self._reminder_startup_timer.start()

    # --- user-event store (live view of the EventService state) -----------------

    @property
    def user_events(self) -> Dict[str, dict]:
        """The live event store (the EventService's own dict object).

        A property, not a plain attribute: rebinding it would orphan the
        reference the calendar widget holds. The setter syncs IN PLACE for the
        same reason, so external holders always read current state.
        """
        return self.event_service.events

    @user_events.setter
    def user_events(self, value: Dict[str, dict]):
        # Snapshot first: ``value`` may be the live store itself, and
        # clear-then-update against that same dict leaves it empty - which the
        # next save would then persist.
        snapshot = dict(value)
        self.event_service.events.clear()
        self.event_service.events.update(snapshot)

    def _get_windows_theme(self) -> str:
        """Detects if Windows is in light or dark mode. Defaults to dark if detection fails.

        The read goes through the injectable ``theme_backend`` (the backend
        owns the rule: off Windows too, the verdict is dark).
        """
        return self.theme_backend.theme()

    def _theme_choice(self) -> str:
        """The stored appearance preference: "system" or a pinned theme key.

        A missing key reads as "system" (follow Windows) - the behaviour a
        fresh install has always had - and an unknown value falls back to
        "system" instead of breaking theme resolution. A legacy "light" save
        (the retired stock light theme) maps onto the designated light theme,
        so the preference's intent survives the theme's retirement. Read live
        like the other preference gates: the gallery writes the key behind
        this method's back.
        """
        saved = self.settings.value(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY, None)
        if saved == "light":
            saved = APP_CONFIG.SYSTEM_LIGHT_THEME
        return saved if saved in APP_CONFIG.THEME_CHOICES else APP_CONFIG.Theme.SYSTEM

    def _load_settings(self):
        # contains(), not a value() default: a missing preference is not an
        # explicit "off" (see AUTOSTART_FIRST_RUN_DEFAULT).
        self._autostart_pref_exists = self.settings.contains(APP_CONFIG.AUTO_START_SETTING_KEY)
        if self._autostart_pref_exists:
            self.is_open_at_login = self.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, False, type=bool)
        else:
            self.is_open_at_login = APP_CONFIG.AUTOSTART_FIRST_RUN_DEFAULT

        self.always_on_top = self.settings.value(APP_CONFIG.ALWAYS_ON_TOP_SETTING_KEY, False, type=bool)
        self.calendar_widget.set_always_on_top(self.always_on_top)

        choice = self._theme_choice()
        if choice == APP_CONFIG.Theme.SYSTEM:
            self.current_theme = self._get_windows_theme()
            logger.info(f"No pinned theme; following the system theme: {self.current_theme}")
        else:
            self.current_theme = choice
            logger.info(f"Loaded user-preferred theme: {self.current_theme}")

    def _apply_theme(self):
        APP_CONFIG.set_theme(self.current_theme)
        QApplication.instance().setStyleSheet(self._build_global_stylesheet())
        self.update_tray_icon(force=True)
        self._setup_context_menu()
        if self.calendar_widget:
            self.calendar_widget.update_styles()
        for window in (self.converter_window, self.distance_window,
                       self.event_manager_window, self.theme_gallery_window,
                       self.holiday_viewer_window, self.help_window,
                       self.tutorial_window):
            if window and window.isVisible():
                window.update_styles()
        if self.reminder_card is not None:
            self.reminder_card.update_styles()
        if self._download_bubble is not None and self._download_bubble.isVisible():
            self._download_bubble.update_styles()
        for dialog in QApplication.topLevelWidgets():
            if isinstance(dialog, (ConfirmDialog, DownloadUpdateDialog)) and dialog.isVisible():
                dialog.update_styles()
        # The tray menu and the day menus are built and styled per open, so the
        # window sweep above never sees one that is still on screen: a flip
        # with a menu open used to repaint only what the menu paints itself.
        restyle_open_menus()

    def _setup_timers(self):
        self.minute_timer = QTimer(self)
        # A single shot re-armed from the clock after every fire, not a fixed
        # 60 s interval: an interval counts from launch, so a reminder due at
        # HH:MM could wait almost a whole minute for the tick to reach it. The
        # precise type never wakes early, which is what makes the buffer above
        # the only lateness left.
        self.minute_timer.setSingleShot(True)
        self.minute_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.minute_timer.timeout.connect(self.schedule_next_minute_tick)
        # A bound method, not a lambda: timeout passes no arguments, and
        # update_tray_icon's default is exactly the False the lambda applied.
        self.minute_timer.timeout.connect(self.update_tray_icon)
        # The reminder evaluation rides the same tick as its own slot:
        # update_tray_icon early-returns on an unchanged date, but a
        # reminder's fire time lives inside the day (HH:MM, not midnight),
        # so the reminder step must run every minute regardless.
        self.minute_timer.timeout.connect(self._on_minute_tick_reminders)
        self.schedule_next_minute_tick()
        self._time_change_messages = 0
        self._time_change_timer = QTimer(self)
        self._time_change_timer.setSingleShot(True)
        self._time_change_timer.timeout.connect(self._handle_system_time_change)
        # Windows theme changes (WM_SETTINGCHANGE / ImmersiveColorSet) get the
        # same coalescing treatment - they can also arrive as bursts.
        self._theme_change_timer = QTimer(self)
        self._theme_change_timer.setSingleShot(True)
        self._theme_change_timer.timeout.connect(self._handle_system_theme_change)
        self.event_filter = TimeChangeEventFilter(
            self._on_system_time_change,
            on_setting_change_callback=self._on_system_setting_change)
        QCoreApplication.instance().installNativeEventFilter(self.event_filter)
        # A monitor appearing, leaving or becoming primary moves the tray (and
        # the work area the reminder card anchors on): the app-level signals
        # re-target it. Per-screen work-area moves ride the card's own screen
        # connection, which is rewired with it.
        app = QApplication.instance()
        if app is not None:
            for screen_signal in (app.screenAdded, app.screenRemoved,
                                  app.primaryScreenChanged):
                screen_signal.connect(self._on_screens_changed)
        self.schedule_next_midnight_check()

    def _on_midnight_timer_triggered(self):
        logger.info("Midnight timer triggered. Updating tray icon for new day.")
        self._clean_expired_events()
        # The day boundary moves every reminder's countdown and can move a
        # not-yet-fired reminder's fire date itself, so the evaluate runs on
        # the new date, not on the next minute tick's.
        self._evaluate_reminders()
        # The manager's expired/spent verdicts were decided against the
        # previous day: an open window must rebuild its rows even when the
        # cleanup above found nothing to remove.
        self._refresh_event_manager()
        # The viewer's tags, its past dimming and its nearest holiday are the
        # same kind of verdict, so an open one re-derives them on the new day.
        self._refresh_holiday_viewer()
        if self.calendar_widget:
            self.calendar_widget.go_to_today()
        self.update_tray_icon(force=True)
        self.schedule_next_midnight_check()
        # The boundary this tick aimed at has just been crossed by the day
        # rollover: re-aim from the clock rather than let the old arm stand.
        self.schedule_next_minute_tick()

    def schedule_next_midnight_check(self):
        millis_until_midnight = ms_until_midnight(datetime.datetime.now())
        buffer_ms = 500 # Small buffer to ensure we pass midnight even if the timer fires slightly early
        # One timer for the session, re-aimed here: stop-then-del left the
        # QTimer child alive on every reschedule, so a clock change plus a
        # resume piled up orphaned timers.
        if not hasattr(self, '_midnight_timer'):
            self._midnight_timer = QTimer(self)
            self._midnight_timer.setSingleShot(True)
            self._midnight_timer.timeout.connect(self._on_midnight_timer_triggered)
        else:
            self._midnight_timer.stop()
        self._midnight_timer.start(millis_until_midnight + buffer_ms)
        logger.debug(f"Next midnight check scheduled in {millis_until_midnight + buffer_ms} ms.")

    def schedule_next_minute_tick(self):
        """Arm the minute tick at the next wall-clock minute.

        Read from the clock on every arm (the same seam every reminder verdict
        reads), so no drift accumulates and a system time change lands on the
        boundary that follows it. Both halves of the tick - the tray repaint
        and the reminder evaluation - ride this one timer.
        """
        delay = ms_until_next_minute(self._reminder_now()) + MINUTE_TICK_BUFFER_MS
        self.minute_timer.start(delay)

    def _on_system_time_change(self):
        """A WM_TIMECHANGE arrived: (re)arm the coalescing timer.

        Windows broadcasts this message to every top-level window and the time
        service can emit a burst while re-syncing, so the refresh is debounced
        instead of run once per message. Restarting the single-shot timer on each
        message means a burst of ANY length costs exactly one refresh, and that
        refresh runs after the burst has gone quiet - so it reads the settled
        clock value rather than an intermediate one, and a genuine one-off change
        is never lost (it just lands a fraction of a second later).
        """
        self._time_change_messages += 1
        self._time_change_timer.start(TIME_CHANGE_COALESCE_MS)

    def _handle_system_time_change(self):
        """The coalesced refresh for a system-clock change (manual, DST, sync).

        Reached once per burst via the coalescing timer, and directly by tests.
        System time changes can invalidate the current date and the scheduled
        midnight timer, so this forces a full refresh and reschedules.
        """
        coalesced = self._time_change_messages
        self._time_change_messages = 0
        logger.info(f"System time change detected ({coalesced} message(s) coalesced); "
                    f"refreshing tray icon and midnight schedule.")
        self._clean_expired_events()
        # A clock jump can cross a fire time in either direction: the
        # evaluate re-reads the clock through the same seam the firing and
        # born-ack verdicts use, so all three agree on the new time.
        self._evaluate_reminders()
        # A jumped clock also moves the row-level day verdicts (countdown,
        # expired/spent) an open manager shows, and an ack/snooze write only
        # refreshes on change.
        self._refresh_event_manager()
        if self.calendar_widget:
            self.calendar_widget.go_to_today()
        self.update_tray_icon(force=True)
        self.schedule_next_midnight_check()
        # A jumped clock moves the boundary the minute tick aims at, and a
        # jump over a fire time must be evaluated now, not on the old arm.
        self.schedule_next_minute_tick()

    def _on_system_setting_change(self, section: str):
        """A WM_SETTINGCHANGE arrived: debounce by section."""
        if section == "ImmersiveColorSet":
            self._theme_change_timer.start(TIME_CHANGE_COALESCE_MS)

    def _handle_system_theme_change(self):
        """Re-read the Windows theme after a light/dark switch.

        Applies while the stored preference is "system" (or absent) - an
        explicit "light"/"dark" choice always wins, and the tray menu's theme
        row is what sets either. The tray icon repaints before both gates
        regardless: its colors are judged against the taskbar strip
        (``taskbar_uses_light``, the shell mode), which arrives on the same
        broadcast but can shift while the app theme - the only thing the
        gates argue about - does not, so a pinned choice or an unchanged
        verdict is not evidence the strip kept its side.
        """
        if not sys.platform == 'win32':
            return
        self.update_tray_icon(force=True)
        if self._theme_choice() != APP_CONFIG.Theme.SYSTEM:
            return
        detected = self._get_windows_theme()
        if detected == self.current_theme:
            return
        logger.info(f"Windows theme changed to {detected}; the theme "
                    f"preference is \"system\", following it.")
        self.current_theme = detected
        self._apply_theme()

    # --- Update checks ---

    def _setup_update_checker(self):
        self._manual_update_check = False
        # Round bookkeeping consumed by the popup and the end-of-round message:
        # set in _on_round_finished (which always fires before the deferred
        # popup opens), so the popup knows whether the round was manual and
        # whether holidays were refreshed during it.
        self._round_was_manual = False
        self._round_holidays_state = HOLIDAYS_STATE_CURRENT
        # A manual press that lands during the quiet holidays-only refresh
        # cannot mark THAT round manual (a skipped round never messages), so the
        # full check is queued here and released by _on_round_finished when the
        # refresh concludes.
        self._queued_full_check_after_holidays = False
        self._update_dialog_open = False
        # The open update popup itself, so a manual check that lands while it is
        # up can RAISE it instead of dropping the result silently.
        self._active_update_popup = None
        # True between the scheduling of a deferred popup and the popup actually
        # opening; closes the one-tick window in which a second
        # app_update_available could schedule a duplicate dialog.
        self._update_popup_pending = False
        # The deferred popup's payload, parked here by the scheduling path and
        # consumed by _show_deferred_update_popup.
        self._popup_payload = None
        # An automatic offer an open first-run tutorial held back; presented by
        # release_deferred_update_offer the moment that window closes.
        self._deferred_update_offer = None
        # The release a running (or just failed) download belongs to, so the
        # failure card's retry needs no second lookup.
        self._update_download_request = None
        self._download_dialog = None
        self._auto_check_retries = 0
        # Quiet holiday-refetch retries; reset whenever a holiday fetch succeeds.
        self._holiday_retries = 0
        data_version = read_version(APP_CONFIG.HOLIDAYS_STORE_PATH)
        # The debug override is a development/test hook: frozen (installed)
        # builds ignore it.
        debug_version = ""
        if not getattr(sys, 'frozen', False):
            debug_version = os.environ.get(DEBUG_DATA_VERSION_ENV, "").strip()
        if debug_version:
            try:
                data_version = int(debug_version)
                logger.info(f"Debug holiday data version override active: {data_version}")
            except ValueError:
                logger.warning(f"Ignoring invalid {DEBUG_DATA_VERSION_ENV}={debug_version!r}.")
        self.update_checker = UpdateChecker(
            current_data_version=data_version, parent=self,
            # GitHub's pause and the release answer outlive this process: a
            # boot inside a stored pause must not ask again, and a stored ETag
            # lets the first check re-read the same answer for free.
            cache=UpdateCache(self.settings))
        self.update_checker.app_update_available.connect(self._on_app_update_available)
        self.update_checker.holidays_updated.connect(self._on_holidays_updated)
        self.update_checker.no_updates.connect(self._on_no_updates)
        self.update_checker.check_failed.connect(self._on_check_failed)
        self.update_checker.round_finished.connect(self._on_round_finished)
        self.update_checker.check_concluded.connect(self._on_check_concluded)
        self.update_checker.download_progress.connect(self._on_download_progress)
        self.update_checker.update_downloaded.connect(self._on_update_downloaded)
        self.update_checker.download_failed.connect(self._on_download_failed)
        self._schedule_auto_check_kickoff()
        # Re-arm the auto check hourly. The method still enforces the enabled
        # flag and the 24h gate itself, and check() refuses to overlap a running
        # round, so the timer only ever re-ASKS the gate.
        self._auto_check_timer = QTimer(self)
        self._auto_check_timer.setInterval(AUTO_CHECK_REARM_INTERVAL_MS)
        self._auto_check_timer.timeout.connect(self._auto_check_updates)
        self._auto_check_timer.start()

    def _auto_check_enabled(self) -> bool:
        """The Updates/CheckEnabled preference; default ON when never set."""
        return self.settings.value(APP_CONFIG.UPDATE_CHECK_ENABLED_SETTING_KEY, True, type=bool)

    def _defer(self, attr: str, delay_ms: int, slot) -> QTimer:
        """Arm one receiver-aware deferral and park it under ``attr``.

        A single-shot CHILD timer slotted to a bound method of this tray: it
        dies with the tray, and a re-arm replaces the previous attempt instead
        of stacking a second one. A static ``QTimer.singleShot`` has no owner
        and fires inside some later event loop.
        """
        previous = getattr(self, attr, None)
        if previous is not None:
            previous.stop()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(slot)
        setattr(self, attr, timer)
        timer.start(delay_ms)
        return timer

    def _schedule_auto_check_kickoff(self):
        self._defer("_auto_check_kickoff_timer", AUTO_CHECK_KICKOFF_MS,
                    self._auto_check_updates)

    def _auto_check_updates(self):
        if not self._auto_check_enabled():
            return
        last_check_ms = self.settings.value(APP_CONFIG.LAST_UPDATE_CHECK_SETTING_KEY, 0, type=int) or 0
        now_ms = int(datetime.datetime.now().timestamp() * 1000)
        if now_ms - last_check_ms < DAY_MS:
            logger.debug("Skipping automatic update check (last check was less than 24h ago).")
            return
        self._check_for_updates(manual=False)

    def _check_for_updates(self, manual: bool):
        # No "last checked" stamp here: only _on_check_concluded writes it, after
        # a round reached a real answer. The manual flag follows check()'s return
        # value for the same reason - it must never mark an AUTO round as manual.
        started = self.update_checker.check()
        if started:
            self._manual_update_check = manual
            logger.info(f"Checking for updates ({'manual' if manual else 'automatic'}).")
            return
        if manual:
            # A manual press during a running round marks that round as manual,
            # so it reports to the user when it concludes - UNLESS the busy
            # round is the quiet holidays-only refresh, which must never
            # message: there the full check is queued and starts the moment
            # the refresh concludes.
            if self.update_checker.round_kind == "holidays":
                self._queued_full_check_after_holidays = True
                logger.info("Manual update check requested during the quiet "
                            "holiday refresh; a full check will run when it concludes.")
            else:
                self._manual_update_check = True
                logger.info("Manual update check requested while a round is already "
                            "running; the running round will report to the user.")

    def _on_check_concluded(self, failed: bool):
        """End of one check round: stamp success, schedule retries on failure."""
        if not failed:
            self._auto_check_retries = 0
            now_ms = int(datetime.datetime.now().timestamp() * 1000)
            self.settings.setValue(APP_CONFIG.LAST_UPDATE_CHECK_SETTING_KEY, now_ms)
            return
        # Manual-ness is read from the round snapshot, not the live flag: the
        # checker emits round_finished BEFORE check_concluded, and
        # _on_round_finished has already consumed _manual_update_check into
        # _round_was_manual by the time this runs, so the live flag is always
        # False here.
        if self._round_was_manual or self._auto_check_retries >= AUTO_CHECK_MAX_RETRIES:
            return
        self._auto_check_retries += 1
        delay_ms = AUTO_CHECK_RETRY_DELAY_MS
        if self.update_checker.is_rate_limited():
            # The wait the reset names IS the retry delay: asking sooner is what
            # escalates a rate limit into a ban, and the round resumes the
            # moment it can actually succeed.
            delay_ms = pause_retry_delay_ms(
                self.update_checker.limit_wait_seconds())
        logger.warning(
            f"Automatic update check failed; retry "
            f"{self._auto_check_retries}/{AUTO_CHECK_MAX_RETRIES} in "
            f"{max(1, delay_ms // 60000)} minutes.")
        self._defer("_auto_check_retry_timer", delay_ms,
                    self._auto_check_updates)

    def _on_app_update_available(self, version: str, asset_url: str, sha256: str,
                                 notes: str = "", size_bytes: int = 0):
        if not self._manual_update_check:
            ignored = self.settings.value(APP_CONFIG.IGNORED_UPDATE_VERSION_SETTING_KEY, None)
            if not should_notify(version, ignored):
                logger.info(f"Skipping update notification for ignored version {version}.")
                return
        # Defer the popup out of the checker's signal path: _conclude() must still
        # emit check_concluded after this signal, and a modal dialog in between
        # blocks that conclusion while a concurrent check resets the round state.
        if self._update_dialog_open or self._update_popup_pending:
            if self._manual_update_check and self._active_update_popup is not None:
                # A manual result arriving while the popup is already up must
                # not vanish - bring the popup forward. (The popup is showing
                # the same /releases/latest answer in every realistic race;
                # re-offering a second modal would stack.)
                logger.info("Manual update offer arrived while the popup is already open; raising it.")
                self._active_update_popup.raise_()
                self._active_update_popup.activateWindow()
            return
        self._update_popup_pending = True
        # The deferral must never outlive this controller: a static singleShot
        # holds the callback - and with it the controller - until it fires, so
        # a controller that dies first leaves the popup deferral behind, and
        # its modal exec then opens inside some later event loop's dispatch
        # (the shape that access-violated the suite). A child timer is
        # destroyed with its controller, so the deferral dies with its owner.
        # The payload rides the controller and the slot is its own bound
        # method - the receiver-aware deferral shape
        # (CalendarDayCell._emit_after_menu_close documents the rule).
        self._popup_payload = (version, asset_url, sha256, notes, size_bytes)
        self._popup_timer = QTimer(self)
        self._popup_timer.setSingleShot(True)
        self._popup_timer.timeout.connect(self._show_deferred_update_popup)
        self._popup_timer.start()

    def _tray_screen(self):
        """The tray icon's screen: ``QSystemTrayIcon.geometry`` reports the
        icon's own bounds, so the tray-owned update family presents on the
        taskbar's monitor instead of always the primary. Empty geometry (no
        tray arranged yet - the offscreen test boot) answers None, and every
        caller falls back to the primary work area."""
        geometry = self.geometry()
        if geometry.isEmpty():
            return None
        return QApplication.screenAt(geometry.center())

    def _show_deferred_update_popup(self):
        version, asset_url, sha256, notes, size_bytes = self._popup_payload
        self._popup_payload = None
        self._show_update_popup(version, asset_url, sha256, notes, size_bytes)

    def _tutorial_is_up(self) -> bool:
        tutorial = self.tutorial_window
        return tutorial is not None and tutorial.isVisible()

    def _hold_offer_for_tutorial(self, version: str) -> bool:
        """Whether this round's offer must wait until the tutorial closes.

        A fresh install runs its first automatic check half a minute after
        launch, and the tutorial is what the user is reading then - an update
        ask on top of it would be the first thing the app ever says. Only an
        automatic round waits: a manual press is the user's own doing.
        """
        if self._round_was_manual or not self._tutorial_is_up():
            return False
        logger.info("Update offer for %s held back: the tutorial window is open.",
                    version)
        return True

    def release_deferred_update_offer(self):
        """Present the offer an open tutorial held back, once it closes.

        Deferred one turn out of the tutorial's own hide: that event is where
        the window finishes closing, and a modal card opened inside it would
        stack on a window still tearing down.
        """
        if not self._deferred_update_offer or self._tutorial_is_up():
            return
        self._defer("_deferred_offer_timer", 0,
                    self._present_deferred_update_offer)

    def _present_deferred_update_offer(self):
        offer = self._deferred_update_offer
        self._deferred_update_offer = None
        if not offer or self._tutorial_is_up():
            return
        self._show_update_popup(*offer)

    @staticmethod
    def _download_caption(size_bytes: int) -> str:
        """What the download row says: the verb plus what it will cost.

        0 is "the release named no size", so the row stays the bare verb rather
        than promising a zero-byte download. This is the DISPLAY half of the
        action only - the answer stays «دانلود», which is what the download
        branch compares (see ConfirmCard's action triples).
        """
        if size_bytes <= 0:
            return "دانلود"
        return f"دانلود ({megabyte_text(size_bytes)} مگابایت)"

    def _show_update_popup(self, version: str, asset_url: str, sha256: str,
                           notes: str = "", size_bytes: int = 0):
        """Present the release as a tray-owned three-way ask (download /
        ignore / remind later), built by hand so a manual round landing
        mid-popup can raise it instead of stacking a second window.

        A payload an earlier round already downloaded and verified skips both
        halves of that story: asking for a download that would immediately
        answer "already here" is a click that buys nothing, so that round
        presents the apply decision alone.

        The popup outranks the round notices: an open update-check notice is
        dismissed before the ask appears, and the re-entrancy guard answers
        any second arrival while one is up. The chosen download begins the
        verified asset download; the chose-ignore persists the version so
        automatic checks stop announcing it; remind-later only closes. An
        automatic round's offer waits while the first-run tutorial is open -
        see ``_hold_offer_for_tutorial``.
        """
        self._update_popup_pending = False
        if self._hold_offer_for_tutorial(version):
            self._deferred_update_offer = (version, asset_url, sha256, notes,
                                           size_bytes)
            return
        # Presenting supersedes anything still parked: a manual press while
        # the tutorial was up has just answered this same release, and the
        # held copy must not ask again when the window closes.
        self._deferred_update_offer = None
        # The popup outranks the round notices: any open update-check notice is
        # answered by the popup now, so it must not sit underneath it.
        ConfirmDialog.dismiss_active_notice(UPDATE_CHECK_NOTICE_KEY)
        if self._update_dialog_open:
            return
        self._update_dialog_open = True
        try:
            blocked = self._temp_folder_refusal()
            if blocked:
                logger.info(
                    "Update %s offered to a copy running from the machine's "
                    "temp dir (%s); no offer presented.",
                    version, APP_CONFIG.APP_DIR)
                self._notify_temp_folder_refusal(blocked, UPDATE_CHECK_NOTICE_KEY)
                return
            ready_payload = self._verified_payload(asset_url, sha256)
            if ready_payload:
                logger.info(
                    f"Update {version} is already downloaded and verified; "
                    f"offering the apply alone.")
                self._offer_apply(ready_payload, version,
                          expected_sha256=sha256)
                return
            # Themed three-way ask (the stock QMessageBox ignored the palette):
            # download = accent, ignore = red (it silences this version),
            # remind later = quiet ghost. Rotate glyph marks it as an update.
            # The offer carries the release's own notes, which the checker
            # already shaped into sections and rows - the download decision is
            # informed BEFORE the asset is fetched. The box is a WINDOW on the
            # whole changelog (a fixed number of lines, scrolling past it), so
            # nothing a release says is silently dropped to fit the card.
            # Changelogs are written in English, so the box is rendered as an
            # English block: its own reading direction (bullets, punctuation
            # and the mixed-in Persian names keep their order) with the rail on
            # the right. A manual round's holiday sentence is the card's own
            # Persian wording, so it rides the message line instead.
            message = f"نسخه جدید {APP_CONFIG.APP_NAME} ({version}) موجود است."
            if (self._round_was_manual
                    and self._round_holidays_state == HOLIDAYS_STATE_UPDATED):
                message += "\nفایل تعطیلات هم به‌روزرسانی شد."
            # Built directly (not via ConfirmDialog.choose) so the reference is
            # retained and a manual arrival can raise the open popup.
            # Parent AND center anchor are deliberately None: this is a
            # tray-owned surface with no owner window - centering it over the
            # active window would, whenever that window is the calendar popup,
            # drop the ask inside the 305px calendar (its own reported bug).
            # The work area is the tray icon's screen, so a tray on a secondary
            # monitor presents there too.
            dialog = ConfirmDialog(
                None, "بروزرسانی جدید", message,
                detail=notes, detail_ltr=True, detail_rich=bool(notes),
                glyph=APP_CONFIG.FAS.FA_ARROWS_ROTATE,
                detail_max_lines=RELEASE_NOTES_VIEW_LINES if notes else None,
                # The badge takes the accent: this is an offer, not a warning.
                # «نادیده گرفتن» stays the one red button on the card.
                danger=False,
                actions=[("دانلود", "accent", self._download_caption(size_bytes)),
                         ("نادیده گرفتن", "danger"),
                         ("فردا دوباره بپرس", "ghost")])
            pin_dialog_wrappers(dialog)
            self._active_update_popup = dialog
            # The shared present-tail; the reference above is what lets a
            # manual arrival raise the open popup while it runs.
            dialog.exec_centered(None, screen=self._tray_screen())
            choice = dialog.choice
        finally:
            self._update_dialog_open = False
            self._active_update_popup = None
        if choice == "دانلود":
            self._download_update(version, asset_url, sha256)
        elif choice == "نادیده گرفتن":
            self.settings.setValue(APP_CONFIG.IGNORED_UPDATE_VERSION_SETTING_KEY, version)
            logger.info(f"Update to {version} will no longer be announced automatically.")

    # --- update payloads ---------------------------------------------------------

    def _verified_payload(self, asset_url: str, sha256: str) -> str:
        """The release's asset already sitting in temp, digest-matched, or "".

        One owner for the reuse rule: a copy on disk is only the shipped file
        when the release's own digest says so, and without a digest there is
        nothing to verify against, so the safe answer is a fresh download.
        """
        if not asset_url or not sha256:
            return ""
        destination = update_download_path(asset_url)
        if not destination.exists():
            return ""
        existing_digest = file_sha256(destination)
        if existing_digest is None or existing_digest.lower() != sha256.lower():
            return ""
        return str(destination)

    def _temp_folder_refusal(self) -> str:
        """The explanation for a copy that must not update itself, or "".

        A portable copy launched from inside the zip runs from the folder
        Explorer unpacked into temp, and it carries the bundle's own
        ``portable.flag``, so it resolves as portable and would swap that
        throwaway tree: the app reports success, Windows deletes the folder
        later, and the zip the user actually holds was never touched. Asked at
        the offer (before a download is spent on an update that cannot land)
        and again at the apply (a payload an earlier round fetched reaches it
        without passing the offer).
        """
        if not APP_CONFIG.IS_PORTABLE_BUILD:
            return ""
        if not app_folder_in_temp(APP_CONFIG.APP_DIR):
            return ""
        return ("فایل zip را در یک پوشه معمولی استخراج کنید و برنامه را از "
                "همان‌جا اجرا کنید؛ بروزرسانی روی پوشه موقت از بین می‌رود.")

    def _notify_temp_folder_refusal(self, detail: str, key: str):
        ConfirmDialog.notify(
            None, "بروزرسانی ممکن نیست",
            "این نسخه از داخل فایل zip اجرا شده است.",
            detail=detail, danger=False,
            glyph=APP_CONFIG.FAS.FA_CIRCLE_INFO,
            key=key, screen=self._tray_screen())

    def _download_update(self, version: str, asset_url: str, sha256: str):
        """Start the verified update download for a release, or land on
        an existing copy of it.

        A request arriving while another download runs is refused before any
        dialog is built: the live card owns the real progress and a second
        one would sit frozen. A previous copy under the asset's own name in
        the temp dir whose digest still matches the release is reused as-is;
        otherwise the progress card (narrowed and centered from one screen
        decision on the tray's screen) opens and the download streams to the
        temp dir - the payload's only consumer is the apply, so it never
        lands in the user's own folders.
        """
        # A download request arriving while ANOTHER download runs must not build
        # a second progress card: the live dialog owns the real progress, and a
        # second one would sit frozen forever (its request rejected). Check
        # BEFORE creating the dialog at all.
        if self.update_checker.is_downloading():
            logger.warning("Download request ignored: a download is already in progress.")
            return
        # The asset lands under its own release name - the name the offer URL
        # already carries - so a reused copy is the file GitHub shipped, never
        # a renamed stand-in.
        destination = update_download_path(asset_url)
        reused = self._verified_payload(asset_url, sha256)
        if reused:
            logger.info(f"Update for {version} already downloaded and verified: {reused}")
            self._on_update_downloaded(reused, version, sha256)
            return
        # Parked for the failure card's retry: the same release, its URL and
        # digest, so a retry asks no question the round has already answered.
        self._update_download_request = (version, asset_url, sha256)
        # Same ruler as the popup above: no owner window, so the progress card
        # decides its own geometry - centered on the tray's screen, never
        # inside the active popup. The card also narrows itself to that screen
        # (its 340px design width cannot fit a narrower work area), and
        # adjustSize runs after: the layout's real height only exists then,
        # and centering on the default 100px card would park it too high.
        # One screen decision feeds both the card's narrowing and its
        # centering: a tray that moved screens between the two lines would
        # otherwise pair a width fixed for one work area with a centering on
        # another - the exact overflow the narrowing exists to avoid.
        screen = self._tray_screen()
        dialog = DownloadUpdateDialog(version, screen=screen)
        pin_dialog_wrappers(dialog)
        dialog.adjustSize()
        center_on_screen(dialog, screen)
        dialog.canceled.connect(self.update_checker.cancel_download)
        dialog.hide_requested.connect(self._collapse_download_dialog)
        self._download_dialog = dialog
        self._download_progress = (0, 0)
        # No bubble may outlive the transfer it described: a fresh card owns
        # the corner now, and a leftover pill would point at the old one.
        self._hide_download_bubble()
        dialog.show()
        logger.info(f"Downloading update {version} to {destination}")
        if not self.update_checker.download_update(asset_url, destination, sha256, version):
            # Defense in depth: the dialog opened here has no download behind it
            # and would freeze on screen if the guard ever races, so it is never
            # left orphaned. A synchronous failure may already have replaced it
            # with a retry's new card, so close only the card this call opened.
            logger.warning("Update download request rejected; a download is already in progress.")
            if self._download_dialog is dialog:
                self._close_download_dialog()

    def _on_download_progress(self, received: int, total: int):
        self._download_progress = (received, total)
        if self._download_dialog is not None:
            self._download_dialog.set_progress(received, total)
        if self._download_bubble is not None and self._download_bubble.isVisible():
            self._download_bubble.set_progress(received, total)
            # The progress tick is the bubble's cheapest screen-change check:
            # a taskbar or monitor move would otherwise leave the one way back
            # to the card parked on a work area that no longer exists.
            self._position_download_bubble()

    def _collapse_download_dialog(self):
        """Move the running download out of the way, leaving its bubble.

        The card is hidden, not closed: the transfer keeps streaming and the
        bubble in the tray corner is the way back to «توقف». A collapse with no
        card on screen is a no-op (a second Esc while collapsed has nothing to
        hide), and a collapse that cannot place the bubble is refused outright
        - a hidden card with no bubble would be a download the user can no
        longer see, let alone stop.
        """
        dialog = self._download_dialog
        if dialog is None or not dialog.isVisible():
            return
        if not self._show_download_bubble():
            return
        dialog.hide()

    def _show_download_bubble(self) -> bool:
        """Park the collapsed download's bubble at the tray screen's corner.

        Returns whether the bubble is up; the caller hides the card only when
        it is."""
        screen = self._tray_screen()
        if screen is None:
            logger.error("No screen available; leaving the download card on screen.")
            return False
        bubble = self._download_bubble
        if bubble is None:
            bubble = DownloadProgressBubble()
            bubble.clicked.connect(self._restore_download_dialog)
            self._download_bubble = bubble
        bubble.set_progress(*self._download_progress)
        self._position_download_bubble()
        bubble.show()
        bubble.raise_()
        return True

    def _position_download_bubble(self) -> None:
        """Anchor the bubble at the tray screen's bottom-right corner.

        Bottom-right is where Windows itself puts notifications and where the
        tray icon the download collapsed from sits. The clamps keep the pill
        inside the work area on all four edges - never assuming a bottom
        taskbar - so a small or unusual desktop cannot park it off-screen,
        where the only way back to the card would be invisible."""
        bubble = self._download_bubble
        if bubble is None:
            return
        screen = self._tray_screen()
        if screen is None:
            logger.error("No screen available; leaving the download bubble unpositioned.")
            return
        work = screen.availableGeometry()
        x = max(work.left(), work.right() - bubble.width() - DOWNLOAD_BUBBLE_EDGE_GAP_PX)
        x = min(x, work.right() - bubble.width())
        y = max(work.top(), work.bottom() - bubble.height() - DOWNLOAD_BUBBLE_EDGE_GAP_PX)
        y = min(y, work.bottom() - bubble.height())
        bubble.move(int(x), int(y))

    def _restore_download_dialog(self):
        """Bring the collapsed download back: the bubble's whole job."""
        if self._download_bubble is not None:
            self._download_bubble.hide()
        dialog = self._download_dialog
        if dialog is None:
            return
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _close_download_dialog(self):
        self._hide_download_bubble()
        self._download_progress = (0, 0)
        if self._download_dialog is not None:
            dialog = self._download_dialog
            self._download_dialog = None  # clear first: close() re-enters reject paths
            # dismiss() skips the overridden reject(), so closing after a SUCCESS
            # or a failure neither re-emits `canceled` nor asks for a bubble.
            dialog.dismiss()
            # Every end of the card (success, failure, user cancel) funnels
            # here, so its native widgets are released at the next event-loop
            # turn - the pinned wrapper stays behind as the inert shell
            # pin_dialog_wrappers keeps for the teardown sweep.
            dialog.deleteLater()

    def _hide_download_bubble(self):
        """Take the collapsed download's bubble down for good."""
        bubble = self._download_bubble
        if bubble is None:
            return
        self._download_bubble = None
        bubble.hide()
        bubble.deleteLater()

    def _on_update_downloaded(self, path: str, version: str,
                              expected_sha256: str = ""):
        """Close the progress card and hand the verified file to its flavor.

        An installed copy asks before running the installer, and the
        installer is never executed without the user's consent; declining
        leaves the verified file where it stands (logged), so a later run is
        still possible. A portable copy never takes the installer path at
        all - the zip opened as an "installer" is just a viewer over an
        archive - and offers the updater staging instead. The release's
        expected sha256 travels with the file so staging compares the zip
        against the trusted offer digest rather than trusting the file.
        """
        self._close_download_dialog()
        self._offer_apply(path, version,
                          expected_sha256=expected_sha256)

    def _offer_apply(self, path: str, version: str,
                     expected_sha256: str = ""):
        """The flavor's apply ask, and the act it guards.

        One wording for both arrivals: the card names the version and asks
        whether to apply it. Whether the payload was fetched a second ago or
        an earlier round already had it changes nothing the user needs to
        read - it is the same verified file either way.
        """
        if APP_CONFIG.IS_PORTABLE_BUILD:
            self._offer_portable_apply(path, version, expected_sha256)
            return
        # Remember what this file is FOR before asking: the first boot
        # already running that version is the install's proof and deletes
        # it, including the case where the user declines now and runs the
        # setup from Explorer later.
        self.settings.setValue(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY, path)
        self.settings.setValue(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY, version)
        # The installer is never run unless the user asks for it here.
        run_requested = ConfirmDialog.ask(
            None, "بروزرسانی آماده است",
            f"نصب‌کننده نسخه {version} اجرا شود؟",
            glyph=APP_CONFIG.FAS.FA_ARROWS_ROTATE, danger=False,
            confirm_text="اجرا", cancel_text="بعداً",
            screen=self._tray_screen())
        if run_requested:
            logger.info(f"Launching installer {path}")
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        else:
            logger.info(f"Installer saved to {path}")

    def _offer_portable_apply(self, zip_path: str, version: str,
                              expected_sha256: str = ""):
        """The portable half of a verified payload: user ask, stage, launch,
        quit - in that order, and only that far.

        The ask names the version so a declined apply is an informed no; the
        zip stays where the download left it and a later offer re-verifies it
        by digest. The release label may carry a suffix; the bundle target
        recorded for the updater must be the numeric version resource, so the
        numeric base is derived and validated before the ask.
        Staging failures (missing updater exe, locked temp copy, record write,
        launch refusal) surface here and the app STAYS running: quitting is
        step four, after the OS accepted the launch - from then on the updater
        owns the swap and this process only dies.
        """
        blocked = self._temp_folder_refusal()
        if blocked:
            logger.warning(
                "Portable update refused: the app folder (%s) sits in the "
                "machine's temp dir, so a swap there would be thrown away.",
                APP_CONFIG.APP_DIR)
            self._notify_temp_folder_refusal(blocked, PORTABLE_APPLY_NOTICE_KEY)
            return
        numeric_base = str(version).strip().lstrip("vV ").split("-", 1)[0]
        target_version = normalize_version(numeric_base)
        if target_version is None:
            detail = f"نسخه بسته قابل تشخیص نیست: {version}"
        elif not version_fits_file_resource(target_version):
            # Every component of a Windows version resource is a 16-bit
            # word; a target with a larger part can never match the staged
            # exe's resource, so refuse before asking/staging/quit.
            detail = f"نسخه بسته قابل پشتیبانی نیست: {version}"
        else:
            detail = None
        if detail is not None:
            logger.error(
                "Portable update refused: release label %r has no usable "
                "numeric bundle version (%s).", version, target_version)
            ConfirmDialog.notify(
                None, "بروزرسانی", "بروزرسانی اعمال نشد.",
                detail=detail,
                danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION,
                screen=self._tray_screen())
            return
        apply_requested = ConfirmDialog.ask(
            None, "بروزرسانی آماده است",
            f"بروزرسانی به نسخه {version} اعمال شود؟",
            glyph=APP_CONFIG.FAS.FA_ARROWS_ROTATE, danger=False,
            confirm_text="اعمال", cancel_text="بعداً",
            screen=self._tray_screen())
        if not apply_requested:
            logger.info(f"Update zip kept at {zip_path} for a later apply.")
            return
        try:
            portable_update.stage_and_launch(
                Path(APP_CONFIG.APP_DIR), Path(zip_path), target_version,
                expected_sha256, APP_CONFIG.APP_VERSION)
        except portable_update.PortableApplyError as e:
            # The log keeps the technical fact (paths, errno text); the user
            # hears only the Persian sentence the module owns.
            logger.error(f"Portable update apply refused: {e.technical}")
            ConfirmDialog.notify(
                None, "بروزرسانی", "بروزرسانی اعمال نشد.",
                detail=e.user_message, danger=True,
                glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION,
                key=PORTABLE_APPLY_NOTICE_KEY,
                screen=self._tray_screen())
            return
        logger.info("Update staged and updater launched; quitting this copy.")
        QApplication.quit()

    def _on_download_failed(self, reason: str):
        """Close the progress card and report a failed download - silently
        for a user stop, as a themed card otherwise, with the partial file
        kept for the next attempt's automatic resume.

        The card carries the two things a failed transfer actually needs: a
        retry of the same release and a way to the releases page. Nothing
        opens on its own - a checksum mismatch deserves the user's attention,
        not a browser window quietly opening - and the retry is their press,
        never the app's.
        """
        self._close_download_dialog()
        if reason == "canceled":
            logger.info("Update download canceled.")
            return
        logger.error(f"Update download failed: {reason}")
        choice = ConfirmDialog.choose(
            None, "دانلود بروزرسانی", "دانلود بروزرسانی ناموفق بود.",
            detail="اتصال را بررسی کنید و دوباره تلاش کنید، یا فایل را دستی از "
                   "صفحه Releases بگیرید.",
            danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION,
            actions=[("دوباره تلاش کن", "accent"),
                     ("صفحه Releases", "ghost"),
                     ("باشه", "ghost")],
            screen=self._tray_screen())
        if choice == "دوباره تلاش کن" and self._update_download_request:
            logger.info("Retrying the failed update download.")
            self._download_update(*self._update_download_request)
        elif choice == "صفحه Releases":
            QDesktopServices.openUrl(QUrl(APP_CONFIG.APP_RELEASES_PAGE_URL))

    def _on_holidays_updated(self):
        logger.info("Holiday data updated; refreshing calendar and tray icon.")
        self.holidays_cache = resolve_holidays_store()
        self.calendar_widget.set_holidays(self.holidays_cache)
        # Refresh an open Holiday Viewer too, so it never keeps showing the
        # previous holiday cache.
        if self.holiday_viewer_window is not None and self.holiday_viewer_window.isVisible():
            self.holiday_viewer_window.set_holidays(self.holidays_cache)
        self.update_tray_icon(force=True)
        self._refresh_open_gallery()

    def _on_no_updates(self):
        # Manual-check messages live in _on_round_finished, so one end-of-round
        # handler can cover every app/holidays combination; this signal only
        # logs.
        logger.info("No updates available (app and holiday data current).")

    def _on_check_failed(self, reason: str):
        # Only bookkeeping here: the offline dialog lives in _on_round_finished
        # so the holiday outcome can choose the right wording.
        logger.warning(f"Update check failed: {reason}")

    def _on_round_finished(self, app_state: str, holidays_state: str):
        """End-of-round reporting.

        Automatic rounds stay quiet and only log. Manual rounds get exactly ONE
        message covering both outcomes, from the matrix:

        | app          | holidays | message                                        |
        |--------------|----------|------------------------------------------------|
        | current      | updated  | holiday file refreshed                         |
        | current      | current  | both up to date                                |
        | current      | failed   | app current, holiday check failed              |
        | unavailable  | any      | newer release exists, safe download impossible |
        | limited      | any      | GitHub asked for a pause; names when it resumes |
        | failed       | updated  | holidays refreshed, app check failed           |
        | failed       | other    | app check failed, worded by its own cause      |
        | update found | any      | the update popup (+ line if holidays new)      |

        A failed holiday fetch also arms the quiet holidays-only retry for
        automatic rounds while the auto-check toggle is on - it never touches the
        app verdict.
        """
        self._round_was_manual = self._manual_update_check
        self._manual_update_check = False  # consumed: the round is over
        self._round_holidays_state = holidays_state

        if app_state == APP_STATE_SKIPPED:
            # A quiet holidays-only refresh (the retry path): never message.
            self._handle_holidays_round_bookkeeping(holidays_state)
            # A manual press that arrived DURING this refresh queued a full
            # check - release it now, with the manual flag set, so it reports
            # to the user like any manual round.
            if self._queued_full_check_after_holidays:
                self._queued_full_check_after_holidays = False
                logger.info("Running the full update check queued behind the holiday refresh.")
                self._check_for_updates(manual=True)
            return

        if holidays_state == HOLIDAYS_STATE_UPDATED:
            self._holiday_retries = 0
        else:
            self._handle_holidays_round_bookkeeping(holidays_state)

        if not self._round_was_manual:
            return
        if app_state == APP_STATE_UPDATE_FOUND:
            # The deferred popup carries the report (and the extra holiday line).
            return
        # The update popup outranks every notice: a manual result arriving while
        # the popup is open (or already scheduled) must never stack a notice on
        # top of the user's decision. Bring the popup forward instead. This
        # guards UNAVAILABLE, every CURRENT wording and both FAILED wordings.
        if self._update_dialog_open or self._update_popup_pending:
            if self._active_update_popup is not None:
                self._active_update_popup.raise_()
                self._active_update_popup.activateWindow()
            return
        # Every notice below is a tray-owned surface (same ruler as the update
        # popup): parent and center anchor stay None so a query can never
        # center inside an open tool window.
        if app_state == APP_STATE_UNAVAILABLE:
            # A newer release EXISTS but cannot be offered safely (no installer
            # asset, no valid sha256 digest, untrusted URL). Answering «بروز
            # است» would be false; the release needs fixing upstream, and no
            # clean "last checked" is stamped so it is re-checked instead of
            # waiting out the 24h gate.
            ConfirmDialog.notify(
                None, "بررسی بروزرسانی",
                "نسخه جدید موجود است اما دانلود امن آن ممکن نیست.",
                danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION,
                key=UPDATE_CHECK_NOTICE_KEY,
                screen=self._tray_screen())
            return
        if app_state == APP_STATE_CURRENT:
            if holidays_state == HOLIDAYS_STATE_UPDATED:
                ConfirmDialog.notify(
                    None, "بررسی بروزرسانی",
                    "فایل تعطیلات به‌روزرسانی شد.",
                    glyph=APP_CONFIG.FAS.FA_ARROWS_ROTATE,
                    key=UPDATE_CHECK_NOTICE_KEY,
                    screen=self._tray_screen())
            elif holidays_state == HOLIDAYS_STATE_CURRENT:
                ConfirmDialog.notify(
                    None, "بررسی بروزرسانی",
                    "برنامه و فایل تعطیلات بروز است.",
                    glyph=APP_CONFIG.FAS.FA_ARROWS_ROTATE,
                    key=UPDATE_CHECK_NOTICE_KEY,
                    screen=self._tray_screen())
            else:
                ConfirmDialog.notify(
                    None, "بررسی بروزرسانی",
                    "برنامه بروز است؛ بررسی فایل تعطیلات ناموفق بود.",
                    glyph=APP_CONFIG.FAS.FA_ARROWS_ROTATE,
                    key=UPDATE_CHECK_NOTICE_KEY,
                    screen=self._tray_screen())
        elif app_state == APP_STATE_LIMITED:
            # GitHub refused the round and said when it will accept again. That
            # is not a failure and not the user's network: saying so is the
            # whole point, and the wait it names is what the message must carry.
            self._notify_update_limited(self.update_checker.limit_wait_seconds(),
                                        holidays_state)
        elif app_state == APP_STATE_FAILED:
            # Each failure cause keeps its own wording: a slow answer or a
            # refused payload has nothing to do with the user's connection, and
            # blaming it there is what made an ordinary slow round read as
            # "no internet".
            cause = self.update_checker.app_failure_reason()
            reason = {
                FAILURE_UNREACHABLE: "اتصال به GitHub برقرار نشد.",
                FAILURE_SLOW: "GitHub در زمان مقرر پاسخ نداد.",
                FAILURE_SERVER: "پاسخ GitHub قابل استفاده نبود.",
            }.get(cause, "")
            detail_line = (f"بررسی بروزرسانی ناموفق بود؛ {reason}"
                           if reason else "بررسی بروزرسانی ناموفق بود.")
            if holidays_state == HOLIDAYS_STATE_UPDATED:
                ConfirmDialog.notify(
                    None, "بررسی بروزرسانی",
                    "فایل تعطیلات به‌روزرسانی شد، اما بررسی برنامه ناموفق بود.",
                    danger=True, glyph=APP_CONFIG.FAS.FA_WIFI,
                    key=UPDATE_CHECK_NOTICE_KEY,
                    screen=self._tray_screen())
            else:
                ConfirmDialog.notify(
                    None, "بررسی بروزرسانی", detail_line,
                    danger=True,
                    glyph=(APP_CONFIG.FAS.FA_WIFI
                           if cause == FAILURE_UNREACHABLE
                           else APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION),
                    key=UPDATE_CHECK_NOTICE_KEY,
                    screen=self._tray_screen())

    def _notify_update_limited(self, wait_s: int, holidays_state: str = ""):
        """Report GitHub's own pause, with the wait it named.

        A refusal is not a failure: the round simply could not ask yet, and the
        truth is both calmer and more useful than «بررسی ناموفق بود». The wait
        is rounded up to whole minutes (a 40-second pause reads worse as «۴۰
        ثانیه»), with a short form for anything under a minute.
        """
        # Same ruler as every other round notice: the update popup outranks it,
        # so a press that lands while the popup is up must not stack a notice.
        if self._update_dialog_open or self._update_popup_pending:
            return
        if wait_s < 60:
            when = "به‌زودی"
        else:
            minutes = max(1, (wait_s + 59) // 60)
            when = f"تا {to_persian_digits(str(minutes))} دقیقه دیگر"
        message = ("GitHub فعلاً درخواست‌های بررسی بروزرسانی را محدود کرده است؛ "
                   f"بررسی بعدی {when} انجام می‌شود.")
        if holidays_state == HOLIDAYS_STATE_UPDATED:
            message += "\nفایل تعطیلات به‌روزرسانی شد."
        ConfirmDialog.notify(
            None, "بررسی بروزرسانی", message,
            glyph=APP_CONFIG.FAS.FA_CLOCK,
            key=UPDATE_CHECK_NOTICE_KEY,
            screen=self._tray_screen())

    def _handle_holidays_round_bookkeeping(self, holidays_state: str):
        """Retry bookkeeping for the quiet holiday fetch.

        A quiet retry is BACKGROUND network traffic, so it is armed only after
        an AUTOMATIC round while the auto-check toggle is on. A manual round
        already reported the failure to the user (they can press again), and a
        user who switched «بررسی خودکار بروزرسانی» off opted out of background
        checks entirely. Skipped rounds are themselves automatic retry rounds,
        so they can re-arm the next attempt up to the session cap.
        """
        if holidays_state != HOLIDAYS_STATE_FAILED:
            self._holiday_retries = 0
            return
        if self._round_was_manual:
            return
        if not self._auto_check_enabled():
            logger.info("Holiday refresh failed; quiet retry suppressed "
                        "(automatic checks are disabled).")
            return
        if self._holiday_retries >= HOLIDAY_RETRY_MAX_ATTEMPTS:
            logger.warning(
                f"Holiday refresh failed; retry cap "
                f"({HOLIDAY_RETRY_MAX_ATTEMPTS}) reached for this session.")
            return
        self._holiday_retries += 1
        delay_min = HOLIDAY_RETRY_DELAY_MS // 60000
        logger.warning(
            f"Holiday refresh failed; quiet retry "
            f"{self._holiday_retries}/{HOLIDAY_RETRY_MAX_ATTEMPTS} in {delay_min} minutes.")
        self._defer("_holiday_retry_timer", HOLIDAY_RETRY_DELAY_MS,
                    self._retry_holiday_check)

    def _retry_holiday_check(self):
        """The quiet holidays-only refetch; reports via round_finished(skipped).

        The toggle is re-checked here too, so a retry armed before the user
        switched «بررسی خودکار بروزرسانی» off is dropped instead of firing
        background traffic anyway.
        """
        if not self._auto_check_enabled():
            logger.info("Holiday retry dropped: automatic checks are disabled.")
            return
        if not self.update_checker.check_holidays():
            logger.info("Holiday retry skipped: another check round is in flight.")

    @staticmethod
    def _build_global_stylesheet() -> str:
        return global_scrollbar_stylesheet(APP_CONFIG.get_current_palette())

    def _notify_save_failed(self):
        """Themed failure notice for interactive event saves.

        The EventService calls this via ``on_save_error`` after restoring the
        in-memory state, so the message can honestly claim the current data was
        kept.
        """
        ConfirmDialog.notify(
            QApplication.activeWindow(), "ذخیره رویدادها",
            "ذخیره رویدادها ناموفق بود؛ تغییرات فعلی حفظ شده است.",
            danger=True, glyph=APP_CONFIG.FAS.FA_SAVE)

    def _refresh_after_events_changed(self):
        """Push a committed store change to the calendar, tray and manager.

        Subscribed as the service's ``on_store_changed`` hook, so this one
        composition refreshes every mutation path: the wrappers below, the
        event manager's own edit/delete/import, the calendar's context menu.
        A committed save can itself introduce an expired event (a past-dated
        auto-delete add), so the expiry cleanup rides along quietly first;
        the commit it makes is announced by this already-running composition
        (the service swallows re-entrant announcements), and the steps below
        run once on the settled store."""
        if self.calendar_widget is None:
            # The store is built and cleaned before the calendar exists: the
            # calendar reads the settled store straight from its constructor
            # and the tray refreshes on its own init path.
            return
        self.event_service.clean_expired(notify=False)
        # The reminder step rides the one composition: born-ack diff first
        # (the settled store is what the snapshot diffs against - the expiry
        # cleanup above already folded its own commit into it), then the
        # evaluate that matches the card to what is due.
        self._reminder_store_changed()
        self.calendar_widget.set_user_events(self.user_events)
        self.update_tray_icon(force=True)
        self._refresh_event_manager()
        self._refresh_open_gallery()

    def _refresh_open_gallery(self):
        """Surf committed data into an open gallery's preview the way a show
        does: the renderer re-reads its stores and the current preview
        re-renders in place. A cold gallery needs nothing - its next show
        starts a fresh session - so only a visible one is asked."""
        window = self.theme_gallery_window
        if window is not None and window.isVisible():
            window.refresh_data()

    def add_user_event(self, jdate: jdatetime.date, text: str, recurrence: str = RECURRENCE_NONE,
                       remove_after_finish: bool = False, reminder: Optional[dict] = None):
        """Add an event on ``jdate``; an event of the same recurrence is replaced.

        Keyed, not date-scoped: a date may show several events with different
        recurrences, and adding one never removes the others. All store rules,
        the transactional save and the post-save refresh live in the service
        and its ``on_store_changed`` hook; this is only the request API the
        calendar's signals and tests call. A committed reminder seeds the
        editor's next add prefill (:meth:`note_reminder_prefill`).
        """
        if self.event_service.add(jdate, text, recurrence, remove_after_finish,
                                  reminder=reminder) and reminder is not None:
            self.note_reminder_prefill(reminder)

    def update_user_event_by_key(self, key: str, jdate: jdatetime.date, text: str,
                                 recurrence: str = RECURRENCE_NONE,
                                 remove_after_finish: bool = False,
                                 merge_into: str = "", reminder: Optional[dict] = None):
        """Edit the event stored under ``key``, leaving every other event alone.

        The by-key path exists because a day can hold several events with
        different keys, and editing one of them must not touch the rest. A
        non-empty ``merge_into`` carries the key the user confirmed folding this
        edit into, for the case where the new recurrence would otherwise land on
        an event that already exists. The store's own save transaction decides
        the outcome, so there is no second (fallible) path to roll back. A
        committed reminder seeds the editor's next add prefill.
        """
        if self.event_service.update_key(key, jdate, text, recurrence, remove_after_finish,
                                         merge_into or None,
                                         reminder=reminder) and reminder is not None:
            self.note_reminder_prefill(reminder)

    # --- reminder editor prefill -------------------------------------------------

    def reminder_prefill(self) -> Optional[dict]:
        """The last reminder the user saved, for the editor's add prefill.

        Read with no type like the favorites precedent; the pair must both be
        present, and the one normalizer decides the verdict - a hand-edited
        or half-written pair answers None rather than a half reminder. The
        daily flag rides beside the pair; an absent key is the old format
        and a junk value reads as plain rather than killing the pair."""
        time_raw = self.settings.value(APP_CONFIG.REMINDERS_LAST_TIME_SETTING_KEY, None)
        lead_raw = self.settings.value(APP_CONFIG.REMINDERS_LAST_LEAD_SETTING_KEY, None)
        if time_raw is None or lead_raw is None:
            return None
        pair = {"days_before": lead_raw, "time": time_raw}
        if self.settings.value(APP_CONFIG.REMINDERS_LAST_DAILY_SETTING_KEY,
                               None) is True:
            pair[REMINDER_DAILY_FIELD] = True
        return normalize_reminder(pair)

    def note_reminder_prefill(self, reminder: dict) -> None:
        """Remember the reminder the user just saved, for the editor's prefill.

        One writer: the calendar's add/edit path and the manager's own save
        path both land here, so the two editors cannot disagree about what
        the last reminder used. JsonSettings' equal-value shortcut keeps an
        unchanged repeat free. The daily flag always writes beside the pair
        (True or False), so a plain save after a chain one clears it."""
        days_before = reminder.get("days_before")
        clock = reminder.get("time")
        if type(days_before) is not int or not isinstance(clock, str):
            return
        self.settings.setValue(APP_CONFIG.REMINDERS_LAST_TIME_SETTING_KEY, clock)
        self.settings.setValue(APP_CONFIG.REMINDERS_LAST_LEAD_SETTING_KEY, days_before)
        self.settings.setValue(APP_CONFIG.REMINDERS_LAST_DAILY_SETTING_KEY,
                               bool(reminder.get(REMINDER_DAILY_FIELD)))

    def remove_user_event_by_key(self, key: str):
        """Remove one store entry by its key.

        The by-key path exists because a day can hold several events with
        DIFFERENT keys: deleting by date would take the whole day's set with
        the one the user pointed at. The store's own save transaction decides
        the outcome, so there is no second (fallible) path to roll back.
        """
        self.event_service.delete_key(key)

    def remove_user_event(self, jdate: jdatetime.date, save: bool = True):
        """Remove every event variant matching ``jdate`` (specific, yearly, monthly)."""
        self.event_service.remove_for_date(jdate, commit=save)

    # --- reminders -------------------------------------------------------------------

    def _reminder_card_clock(self) -> datetime.datetime:
        """Trampoline the card's custom-snooze strip reads per validation.

        Calls the one ``_reminder_now`` seam on every read instead of binding
        it once, so an injected or patched clock moves an open strip's
        verdict with the app clock."""
        return self._reminder_now()

    def _reminder_now(self) -> datetime.datetime:
        """The naive local clock the reminder engine reads.

        One seam: the firing verdict, the born-ack diff and the card's late
        tags all read this one clock, so they can never disagree about what
        time it is - and a test injects a single value for all of them."""
        return datetime.datetime.now()

    def _on_minute_tick_reminders(self):
        """The reminder half of the minute tick, in its own slot.

        ``update_tray_icon`` early-returns when the date has not changed;
        the reminder step must run every minute regardless, because a fire
        time lives inside the day."""
        self._evaluate_reminders()

    def _on_reminder_startup_check(self):
        """The delayed first reminder evaluation: opens the gate.

        The born-ack snapshot has tracked every store change since the
        seed, so a reminder that arrived and was born-acked during the
        delay was handled by the hook; this evaluate answers 'what is due
        right now' for what survived it."""
        self._reminders_ready = True
        self._evaluate_reminders()

    def _reminder_store_changed(self):
        """The reminder half of a committed store change.

        Runs inside the one ``on_store_changed`` composition, right after
        the expiry cleanup, so it always reads the settled store: the
        born-ack diff first (a reminder added or retimed after its fire
        time passed is born acknowledged - the user caused it just now and
        must not be greeted by it), then the evaluate that matches the
        card to what is due. The store is never mutated here.
        """
        now = self._reminder_now()
        new_map = reminder_map(self.user_events)
        snapshot = self._reminder_rows_snapshot
        if snapshot is not None:
            born = newly_armed_past(
                snapshot, new_map, now,
                today=jdatetime.date.fromgregorian(date=now.date()))
            if born:
                # The round line counts these as withheld_acked; this line
                # names their origin so the log can tell a late-created
                # reminder from one the user acknowledged.
                logger.debug(
                    "reminder born-ack: %d late id(s) pre-acknowledged",
                    len(born))
            self._add_acked_ids(born)
        self._reminder_rows_snapshot = new_map
        self._evaluate_reminders()

    def _evaluate_reminders(self, *, silent_ids=()):
        """The one idempotent reminder step: prune the acks, prune the
        snoozes, match the card.

        Called from the minute tick, the store-change hook, the midnight
        and time-change handlers and the delayed startup check - every
        caller gets the same verdict against the same facts, and no caller
        can double-fire a row. The gate keeps the pre-boot rounds silent:
        the delayed startup check opens it once, and the born-ack work in
        the store hook is deliberately NOT gated by it (an acked reminder
        must stay acked even before the first card round). A snoozed row is
        withheld by the due computation and walks back in on the evaluate
        that finds its resurface time arrived; the ids the snooze prune
        released are handed to the card as resurfaced rows, so the
        walk-back is presented as the user's own deferral, not a late fire."""
        if not self._reminders_ready:
            return
        now = self._reminder_now()
        today = jdatetime.date.fromgregorian(date=now.date())
        stored = self._read_acked_reminders()
        pruned = prune_ack_ids(stored, today=today)
        self._write_acked_reminders(pruned)
        read_snoozes = self._read_snoozes()
        snoozed = prune_snoozes(read_snoozes, now)
        self._write_snoozes(snoozed)
        resurfaced = set(read_snoozes) - set(snoozed)
        due = due_reminders(self.user_events, now, acked=pruned,
                            snoozed=snoozed, today=today)
        # The card sees one row per event: the per-day truth above feeds the
        # stores and the re-checks, the fold below is presentation only.
        new_rows, ping = self._reconcile_reminder_card(
            collapse_due(due), now, resurfaced, silent_ids=silent_ids)
        if logger.isEnabledFor(logging.DEBUG):
            self._log_reminder_round(due, pruned, snoozed, resurfaced, now,
                                     today, new_rows, ping)

    def _log_reminder_round(self, due, acked, snoozed, resurfaced, now, today,
                            new_rows, ping) -> None:
        """One DEBUG line per evaluate round: why the due set did or did not
        become a visible card.

        A "it never showed up" report is answerable from the log alone: how
        many reminders the store holds, how many rows are due, how many the
        ack list and the snooze map withheld (a born-ack is folded into the
        ack list before its round, so it lands in the acked count), whether
        the calendar popup was in the way, and what the round did with the
        ping. The two unfiltered passes run only while DEBUG is on - the
        evaluate itself ticks every minute."""
        reminders = len(reminder_map(self.user_events))
        unfiltered = due_reminders(self.user_events, now, today=today)
        unacked = due_reminders(self.user_events, now, acked=acked,
                                today=today)
        popup_open = (self.calendar_widget is not None
                      and self.calendar_widget.isVisible())
        card = self.reminder_card
        rows = card.row_count() if card is not None else 0
        if reminders == 0:
            why = "no reminders"
        elif not due:
            why = "nothing due"
        elif popup_open:
            why = "popup open"
        elif card is not None and card.isVisible():
            why = "card visible"
        else:
            why = "card hidden"
        logger.debug(
            "reminder round: %s (reminders=%d, due=%d, withheld_acked=%d, "
            "withheld_snoozed=%d, resurfaced=%d, rows=%d, new_rows=%d, "
            "ping=%s)", why, reminders, len(due),
            len(unfiltered) - len(unacked), len(unacked) - len(due),
            len(resurfaced), rows, new_rows, ping)

    def _read_acked_reminders(self) -> List[str]:
        """The stored ack ids, shape-cleaned on read.

        The favorites precedent: ``value()`` with no type (a ``type=list``
        would be a no-op - the coercion has no list branch), an
        isinstance list/tuple check, non-strings and malformed ids dropped
        (a hand-edited file), duplicates collapsed. This list is also what
        write-if-changed compares against, so the stored list only ever
        converges to this shape."""
        stored = self.settings.value(APP_CONFIG.REMINDERS_ACKED_SETTING_KEY, None)
        if not isinstance(stored, (list, tuple)):
            return []
        cleaned: List[str] = []
        for value in stored:
            if isinstance(value, str) and value not in cleaned \
                    and parse_ack_id(value) is not None:
                cleaned.append(value)
        return cleaned

    def _write_acked_reminders(self, acked: List[str]) -> None:
        """Persist the ack list, but only on a real change.

        The evaluate runs every minute and prunes first, so an
        unconditional write would reach the disk every minute - and a dirty
        key bypasses JsonSettings' equal-value shortcut, so an unchanged
        write is not free either. A real change is also what surfaces that
        read the store reflect: the manager row's greying rides this list,
        so an ack or a prune re-renders an open manager the same way a
        store change would."""
        key = APP_CONFIG.REMINDERS_ACKED_SETTING_KEY
        changed = acked != self._read_acked_reminders()
        if not changed and not self.settings.has_pending_write(key):
            return
        self.settings.setValue(key, acked)
        if changed:
            self._refresh_event_manager()

    def reminder_acked_ids(self) -> List[str]:
        """The stored ack ids for surfaces that read them (the manager
        row's spent verdict); the same shape-cleaned list the evaluate
        prunes."""
        return self._read_acked_reminders()

    def _add_acked_ids(self, ack_ids: List[str]) -> None:
        """Fold ack ids into the store without the due re-check.

        The born-ack path: the ids were computed against this exact store
        and clock, so they are by construction not currently due - the
        user-ack intersection in :meth:`_ack_reminder_ids` would refuse
        them."""
        stored = self._read_acked_reminders()
        additions = [value for value in ack_ids if value not in stored]
        if additions:
            self._write_acked_reminders(stored + additions)

    def _ack_reminder_ids(self, ack_ids: list) -> None:
        """Acknowledge reminder occurrences by id (the card's ✕ and «باشه»).

        The ids are re-checked against a fresh due computation before they
        enter the store: a row may describe a reminder that was edited or
        removed since the card drew it, and acking such an id would store a
        suppression for a reminder the user never saw. The evaluate at the
        end is what drops the acked rows off the card."""
        if not ack_ids:
            return
        now = self._reminder_now()
        today = jdatetime.date.fromgregorian(date=now.date())
        stored = self._read_acked_reminders()
        due = {item.ack_id for item in
               due_reminders(self.user_events, now, acked=stored, today=today)}
        additions = [value for value in ack_ids if value in due and value not in stored]
        if additions:
            self._write_acked_reminders(stored + additions)
        self._evaluate_reminders()

    def _read_snoozes(self) -> Dict[str, datetime.datetime]:
        """The stored snooze map, shape-cleaned on read: {ack id: resurface}.

        The acked-list precedent: ``value()`` with no type, a dict check,
        non-string ids and unparseable timestamps dropped (a hand-edited
        file). Time pruning is the evaluate's job (:func:`prune_snoozes`),
        so a read answers exactly what was stored."""
        stored = self.settings.value(APP_CONFIG.REMINDERS_SNOOZE_SETTING_KEY, None)
        if not isinstance(stored, dict):
            return {}
        cleaned: Dict[str, datetime.datetime] = {}
        for id_text, raw_until in stored.items():
            if not isinstance(id_text, str) or not isinstance(raw_until, str):
                continue
            if parse_ack_id(id_text) is None:
                continue
            try:
                until = datetime.datetime.fromisoformat(raw_until)
            except ValueError:
                continue
            if until.tzinfo is not None:
                # Reminder clocks are naive local datetimes; an aware value
                # (a hand-edited file) cannot be compared with ``now``.
                continue
            cleaned[id_text] = until
        return cleaned

    def _write_snoozes(self, snoozes: Dict[str, datetime.datetime]) -> None:
        """Persist the snooze map, but only on a real change.

        The evaluate runs every minute and prunes first, so an
        unconditional write would reach the disk every minute - the acked
        list's reason verbatim. The comparison is against the same
        shape-cleaned read the map came from, so a pristine store stays
        silent and a dirty one converges with its first real change."""
        key = APP_CONFIG.REMINDERS_SNOOZE_SETTING_KEY
        if snoozes == self._read_snoozes() \
                and not self.settings.has_pending_write(key):
            return
        self.settings.setValue(
            key,
            {value: until.isoformat() for value, until in snoozes.items()})

    def _snooze_reminder(self, ack_ids: list, kind: str,
                         target: Optional[datetime.datetime] = None) -> None:
        """Snooze one card row's id group: the rows leave the card now and
        return at the choice's resurface time.

        A collapsed row stands for every accumulated due day of its event
        (the row's ``ids``), so the ask carries the whole group and each day
        is deferred by its own stored entry - tomorrow the successor fires
        at the same clock anyway, and the collapse merges both back into the
        one row they already share, which is why a «فردا» on a chain day is
        now an honest stored snooze rather than the acknowledgment it used
        to be.

        ``kind`` is one of the engine's fixed spans, or ``SNOOZE_CUSTOM_KIND``
        for the «زمان دلخواه» row: that ask names no span, so the card turns
        into its clock strip (``begin_custom_snooze``) with ``target`` None,
        and the clock the user commits comes back through
        ``_apply_custom_snooze`` - a fresh re-check, since the minute can
        move while the strip sits open.

        The ask re-checks the facts it was shown against the live store
        (the ``ask_is_stale`` rule): the row must still be on the card and
        each id still due before anything is stored - stale ids are dropped
        from the group, and a group with nothing left changes nothing. A
        resurface that is not an honest target is refused the same way: the
        menu never offered an impossible kind, but it runs its own event loop
        and the minute can move under it, so a target that stopped being
        honest is never stored (:func:`snooze_target_allowed`)."""
        is_custom = kind == SNOOZE_CUSTOM_KIND
        if not is_custom and kind not in SNOOZE_KINDS:
            return
        if self.reminder_card is None:
            return
        row = next((item for item in self.reminder_card._rows
                    if list(item.ids) == list(ack_ids)), None)
        if row is None:
            return
        now = self._reminder_now()
        today = jdatetime.date.fromgregorian(date=now.date())
        stored = self._read_acked_reminders()
        due = {item.ack_id for item in
               due_reminders(self.user_events, now, acked=stored, today=today)}
        ids = [value for value in row.ids if value in due]
        if not ids:
            return
        if is_custom:
            if target is None:
                # The clock is the user's to name, so the card itself turns
                # into the strip - no dialog, no second surface to find. The
                # menu defers its signal, so the minute can cross the last
                # clock the occurrence allows while the menu closes; refuse
                # that stale choice instead of opening a refused strip.
                if not custom_snooze_available(row.occurrence, now):
                    return
                self.reminder_card.begin_custom_snooze(
                    ids, row.occurrence, now, row.fire_at.strftime("%H:%M"))
                return
            if not snooze_target_allowed(row.occurrence, target, now):
                return
            until = target
        else:
            if kind not in allowed_snooze_kinds(row.occurrence, row.fire_at, now):
                return
            until = snooze_until(kind, now, row.fire_at)
        self._store_snooze(ids, until, now)

    def _apply_custom_snooze(self, ack_ids: list, target,
                             occurrence) -> None:
        """The strip's clock was committed: store the explicit target.

        The strip runs no event loop of its own (it is the card's surface),
        but a minute tick can still fire while it sits open, so both of its
        verdicts are re-read against a fresh clock: the honesty rule first
        (a target now past the event day is refused) and then the stale-ask
        rule (an id that stopped being due is dropped from the group). A
        group with nothing left changes nothing."""
        if target is None or self.reminder_card is None:
            return
        now = self._reminder_now()
        if not snooze_target_allowed(occurrence, target, now):
            return
        today = jdatetime.date.fromgregorian(date=now.date())
        stored = self._read_acked_reminders()
        due = {item.ack_id for item in
               due_reminders(self.user_events, now, acked=stored, today=today)}
        ids = [value for value in ack_ids if value in due]
        if not ids:
            return
        self._store_snooze(ids, target, now)

    def _store_snooze(self, ids: list, until: datetime.datetime,
                      now: datetime.datetime) -> None:
        """Write one snooze round and let the card answer for it."""
        snoozed = self._read_snoozes()
        for value in ids:
            snoozed[value] = until
        self._write_snoozes(snoozed)
        # The confirmation rides in BEFORE the evaluate: the reconcile that
        # drops the row then finds the hold already set and keeps the card
        # up for the line even when this was the last row.
        self.reminder_card.begin_snooze_confirmation(until, now, ids)
        self._evaluate_reminders()

    def _undo_snooze(self, ack_ids: list,
                     until: Optional[datetime.datetime] = None) -> None:
        """The confirmation line's «بازگردانی»: lift the deferral the ask
        named and let the row walk back in now.

        The ask re-checks the store against the exact resurface time the
        line confirmed (the ``ask_is_stale`` rule): only ids still snoozed
        to that same ``until`` are lifted - an edit, a newer snooze under
        the same ids, or its own resurface while the line showed leaves
        nothing matching, and the stale line closes instead of clearing a
        newer deferral. Nothing to lift changes nothing, the card already
        empty and closed. Lifting writes the resurface time AS now: the
        evaluate's own prune then releases the ids and hands them to the
        card as resurfaced rows, so the walk-back is the same user's-own-act
        presentation a spent snooze gets - no «گذشته» tag. The restored row
        is silent because the user asked for it; other newly due rows still
        ping. A deleted event's lift is pure cleanup: the entry leaves the
        store and no row walks back."""
        if not ack_ids or until is None or self.reminder_card is None:
            return
        stored = self._read_snoozes()
        liftable = [value for value in ack_ids
                    if value in stored and stored[value] == until]
        if not liftable:
            # Nothing to lift: the line's facts were consumed while it
            # showed, so it closes instead of carrying a dead link.
            self.reminder_card.finish_snooze_undo()
            return
        now = self._reminder_now()
        for value in liftable:
            stored[value] = now
        self._write_snoozes(stored)
        self._evaluate_reminders(silent_ids=liftable)
        # The live case ends the line inside the reconcile (the returning row
        # is the card's content again); this only closes a line whose event
        # the walk-back found gone.
        self.reminder_card.finish_snooze_undo()

    def _tray_screen(self):
        """The screen hosting the tray icon, or the best stand-in.

        The same resolution ``show_calendar`` applies: the monitor that
        actually hosts the tray icon, then the primary, then any screen at
        all (an RDP disconnect can leave none)."""
        tray_geom = self.geometry()
        screen = QApplication.screenAt(tray_geom.center()) if tray_geom.isValid() else None
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            screens = QApplication.screens()
            screen = screens[0] if screens else None
        return screen

    def _build_reminder_card(self) -> ReminderCard:
        """Build the reminder card on the tray's screen and wire its asks."""
        card = ReminderCard(None, self._tray_screen())
        # The anchor is the controller's: the card's own height fit lands
        # through the same one-geometry call the repositioning uses.
        card.set_anchor(self._apply_reminder_card_geometry)
        # The open custom-snooze strip re-validates against the app's live
        # reminder clock rather than the minute it was opened in.
        card.set_clock_provider(self._reminder_card_clock)
        card.jump_requested.connect(self._jump_to_reminder_date)
        card.acknowledge_requested.connect(self._ack_reminder_ids)
        card.snooze_requested.connect(self._snooze_reminder)
        card.custom_snooze_requested.connect(self._apply_custom_snooze)
        card.snooze_undo_requested.connect(self._undo_snooze)
        # An in-place confirmation leaving re-fits the card's height on its
        # own timer; the anchor belongs to the controller's positioning, so
        # it is re-applied through the same reposition-only path the
        # screen's work-area mover uses.
        card.layout_changed.connect(self._reposition_reminder_card)
        # The work area moving under the card (taskbar, monitor change) is the
        # one mover: the card never follows the calendar popup.
        self._wire_reminder_card_screen(self._tray_screen())
        return card

    def _on_screens_changed(self, *_args) -> None:
        """A monitor appeared, left, or became primary: re-target the card.

        Only a card that is up moves; a hidden one re-reads the screen when
        the next round surfaces it (a mismatch nobody could see anyway)."""
        self._retarget_reminder_card()
        if self._download_bubble is not None and self._download_bubble.isVisible():
            self._position_download_bubble()

    def _wire_reminder_card_screen(self, screen) -> None:
        """Point the card's work-area mover at ``screen``, the one it anchors on.

        Bound-method connections: they die with this controller instead of
        pinning it to a screen's signal forever."""
        previous = self._reminder_card_screen
        if previous is screen:
            return
        if previous is not None:
            try:
                previous.availableGeometryChanged.disconnect(
                    self._reposition_reminder_card)
            except (RuntimeError, TypeError, AttributeError):
                pass
        self._reminder_card_screen = screen
        if screen is not None:
            screen.availableGeometryChanged.connect(
                self._reposition_reminder_card)

    def _retarget_reminder_card(self) -> None:
        """Re-read the tray's screen and re-anchor a card that is up."""
        card = self.reminder_card
        if card is None or not card.isVisible():
            return
        screen = self._tray_screen()
        card.retarget_screen(screen)
        self._wire_reminder_card_screen(screen)
        self._position_reminder_card()

    def _reposition_reminder_card(self) -> None:
        """Follow the card's one mover: reposition only, never re-raise.

        Raising belongs to the card's own appearance and row changes; a mover
        only moves an already-surfaced card."""
        if self.reminder_card is not None and self.reminder_card.isVisible():
            self._position_reminder_card()

    def _reconcile_reminder_card(self, due, now, resurfaced_ids=(), *, silent_ids=()) -> None:
        """Match the card to ``due``; build it on the first rows it holds.

        Positioning re-runs whenever the card appeared or its row list
        changed - both change the card's height, and the bottom-right
        anchor makes the growth go upward, which a stale position would
        not survive. A relabel-only round (a countdown at midnight) leaves
        the geometry alone. Rows the card had not surfaced before this
        round are the fresh ones; they cost one ping, dispatched just before
        the show/position/raise work so async playback overlaps the card's
        mapping instead of trailing it by a worker thread. The ping does
        not wait for the calendar: a card ordered beneath the open popup is
        still visible (the user can drag the popup aside), so withholding
        the sound would only delay it past the row it announces.
        ``resurfaced_ids`` ride into the reconcile so a walk-back from a
        stored snooze is not dressed up as a late fire. Each row's «بعداً»
        menu is narrowed to the kinds whose resurface still lands on or
        before the event day; the row's occurrence and fire time are the
        identity the ack id pins, so they are the facts the narrowed menu
        was shown against.

        Returns this round's fresh id count and its ping verdict - one of
        ``"played"``, ``"none"`` - for the round log."""
        if self.reminder_card is None:
            if not due:
                return 0, "none"
            self.reminder_card = self._build_reminder_card()
        timer_start = time.perf_counter()
        was_hidden = not self.reminder_card.isVisible()
        before_ids = {id_text for row in self.reminder_card._rows
                      for id_text in row.ids}
        changed = self.reminder_card.reconcile(due, now,
                                               resurfaced_ids=resurfaced_ids)
        timer_reconciled = time.perf_counter()
        items = {(item.key, item.occurrence): item for item in due}
        for row in self.reminder_card._rows:
            item = items.get((row.key, row.occurrence))
            if item is not None:
                row.set_snooze_options(
                    allowed_snooze_kinds(item.occurrence, item.fire_at, now),
                    custom=custom_snooze_available(item.occurrence, now))
        after_ids = {id_text for row in self.reminder_card._rows
                     for id_text in row.ids}
        new_ids = after_ids - before_ids
        ping = "none"
        timer_ping_start = timer_ping_done = None
        if new_ids - set(silent_ids):
            timer_ping_start = time.perf_counter()
            self._ping_reminder()
            timer_ping_done = time.perf_counter()
            ping = "played"
        timer_before_show = time.perf_counter()
        if was_hidden and self.reminder_card.row_count():
            # A card that was down re-reads the tray's screen before it
            # surfaces: the monitor may have moved under it while hidden.
            screen = self._tray_screen()
            self.reminder_card.retarget_screen(screen)
            self._wire_reminder_card_screen(screen)
            self.reminder_card.show()
        timer_shown = time.perf_counter()
        timer_positioned = timer_raised = None
        popup_open = (self.calendar_widget is not None
                      and self.calendar_widget.isVisible())
        if (changed or was_hidden) and self.reminder_card.isVisible():
            self._position_reminder_card()
            timer_positioned = time.perf_counter()
            if popup_open:
                # The card keeps its anchor and stays visible: it is ordered
                # directly beneath the calendar, which keeps it above every
                # other program's window while the calendar stays above it.
                self.reminder_card.order_below(self.calendar_widget)
            else:
                self.reminder_card.raise_()
            timer_raised = time.perf_counter()
        timer_end = time.perf_counter()
        ping_ms = (timer_ping_done - timer_ping_start) * 1000.0 \
            if timer_ping_done is not None else 0.0
        show_ms = (timer_shown - timer_before_show) * 1000.0
        position_ms = ((timer_positioned - timer_shown) * 1000.0
                       if timer_positioned is not None else 0.0)
        raise_ms = ((timer_raised - timer_positioned) * 1000.0
                    if timer_raised is not None else 0.0)
        timing_format = (
            "reminder card timing: reconcile=%.2fms ping=%.2fms (%s) "
            "show=%.2fms position=%.2fms raise=%.2fms total=%.2fms")
        timing_args = (
            (timer_reconciled - timer_start) * 1000.0, ping_ms, ping,
            show_ms, position_ms, raise_ms, (timer_end - timer_start) * 1000.0)
        if ping != "none":
            logger.info(timing_format, *timing_args)
        elif logger.isEnabledFor(logging.DEBUG):
            logger.debug(timing_format, *timing_args)
        return len(new_ids), ping

    def _yield_reminder_card_to_calendar(self) -> None:
        """The popup opening is the card's ordering moment.

        A card already up when the calendar opens would otherwise keep its
        topmost keep-alive running and climb back over the popup seconds
        later - the calendar is the one window that outranks the card. So
        the card keeps its anchor and stays visible, ordered directly
        beneath the calendar's own window; the popup leaving raises it again
        (``_on_calendar_popup_hidden``).
        """
        card = self.reminder_card
        if card is not None and card.isVisible():
            card.order_below(self.calendar_widget)

    def _on_calendar_popup_hidden(self) -> None:
        """The popup left: the card surfaces above what the popup left over it.

        The card was ordered under the calendar rather than sunk, so it never
        left the topmost band: the raise is what resumes its keep-alive and
        settles it above whatever the ordered round left over it. Its rows
        pinged when they surfaced, so nothing is owed here."""
        card = self.reminder_card
        if card is not None and card.isVisible():
            card.raise_()

    def _ping_reminder(self) -> None:
        """One ping for a card round that surfaced something new.

        Several fresh rows in one round still cost one ping - the card
        already lists them all. The setting is the only off switch, so the
        check lives here where the play decision is made. A dispatch failure
        is logged and swallowed so the card's show, position and raise still
        run in the same round."""
        if not self._reminder_sound_enabled():
            return
        try:
            play_reminder_sound()
        except Exception as exc:
            logger.debug("Reminder sound dispatch failed: %s", exc)

    def _reminder_sound_enabled(self) -> bool:
        """The Reminders/SoundEnabled preference; default ON when never set."""
        return self.settings.value(APP_CONFIG.REMINDERS_SOUND_ENABLED_SETTING_KEY,
                                   True, type=bool)

    def _position_reminder_card(self):
        """Anchor the card at the tray screen's bottom-right.

        Bottom-right is where Windows itself puts notifications, so the card
        reads as one rather than as a window; the clamps keep the card inside
        the work area on all four edges - never assuming a bottom taskbar -
        and the rows' height cap keeps the card short enough for the anchor.
        The card never steps aside for the calendar popup: it owns
        this anchor, and a popup opening over it stacks above it (the card
        yields instead of raising while the popup is visible)."""
        card = self.reminder_card
        if card is None:
            return
        self._apply_reminder_card_geometry(card.width(), card.height())

    def _apply_reminder_card_geometry(self, width: int, height: int) -> None:
        """Give the card this size and its anchored position in ONE change.

        The card's own content fit calls this through ``set_anchor``, so a
        round that changes its height never commits the new height at the old
        anchor: one ``setGeometry`` reaches Windows as one ``SetWindowPos``
        carrying both, where a ``resize`` and a later ``move`` left a
        one-millisecond window in which the card was painted below the work
        area. An unchanged rect costs nothing."""
        card = self.reminder_card
        if card is None:
            return
        screen = self._tray_screen()
        if screen is None:
            logger.error("No screen available; leaving the reminder card unpositioned.")
            return
        work = screen.availableGeometry()
        x = max(work.left(), work.right() - width - REMINDER_CARD_EDGE_GAP_PX)
        x = min(x, work.right() - width)
        y = max(work.top(), work.bottom() - height - REMINDER_CARD_EDGE_GAP_PX)
        y = min(y, work.bottom() - height)
        rect = QRect(int(x), int(y), int(width), int(height))
        if card.geometry() != rect:
            card.setGeometry(rect)

    def _jump_to_reminder_date(self, key: str, occurrence) -> None:
        """Show the reminder's occurrence month in the calendar.

        No acknowledgment: the user asked to see the day, not to dismiss
        the reminder, so the card stays up. The year is clamped to the
        calendar's browsable range first - an imported event can carry an
        occurrence the calendar cannot navigate to, and ``go_to_date``
        would silently do nothing on an out-of-range year. The occurrence's
        day is passed through, so the calendar opens with that day selected
        the same way a click on it would leave it."""
        if self.calendar_widget is None:
            return
        year = min(max(occurrence.year, APP_CONFIG.SUPPORTED_MIN_YEAR),
                   APP_CONFIG.SUPPORTED_MAX_YEAR)
        if not self.calendar_widget.isVisible():
            self.show_calendar()
        self.calendar_widget.go_to_date(year, occurrence.month, occurrence.day)

    def _clean_expired_events(self):
        # Background cleanup (startup / midnight / time-change / minute tick):
        # the service logs quietly instead of raising a modal from a timer, and
        # any committed cleanup refreshes the surfaces through the store hook.
        self.event_service.clean_expired(notify=False)

    def _refresh_event_manager(self):
        """Keep an open event-manager window in sync with facts that changed
        elsewhere (store mutations, the midnight day boundary - its rows'
        expired/spent verdicts were decided against the previous day)."""
        if self.event_manager_window is not None and self.event_manager_window.isVisible():
            self.event_manager_window.refresh_list()

    def _refresh_holiday_viewer(self):
        """Re-derive an open holiday viewer's day verdicts at the rollover.

        Only a visible viewer is rebuilt: a closed one re-reads the day when it
        is next opened, and rebuilding it behind the user's back would only
        discard the scroll position it is not showing."""
        viewer = self.holiday_viewer_window
        if viewer is not None and viewer.isVisible():
            viewer.refresh_day_verdicts()

    def update_tray_icon(self, force: bool = False):
        new_date = jdatetime.date.today()
        last_date = getattr(self, '_last_tray_date', None)
        if not force and new_date == last_date:
            return
        date_changed = new_date != last_date
        # The tray tracks its own date rather than reading it back from the
        # calendar widget, so the icon never depends on widget state.
        self._last_tray_date = new_date

        if date_changed and self.calendar_widget is not None:
            # The minute tick notices a date change too, so a sleep across
            # midnight still cleans expired events (no WM_TIMECHANGE involved).
            self._clean_expired_events()

        # jdatetime renders itself as an empty string under an empty format
        # spec, so the date is stringified explicitly instead of logged blank.
        logger.info(f"Updating tray icon for new date: {str(new_date)}")
        self.calendar_widget.current_date = new_date
        if self.calendar_widget.isVisible():
            self.calendar_widget.fill_calendar_grid()

        day_str_persian = to_persian_digits(new_date.day)

        # Every event occurring today, not just the winner: the tray tooltip is the
        # only always-visible surface for a day with several events, and silently
        # dropping the monthly one behind a one-time entry made it look absent.
        day_events = events_on_date(self.user_events, new_date)
        is_user_event = bool(day_events)
        is_holiday = bool(new_date.weekday() == 6 or self.holidays_cache.get(new_date.year, {}).get((new_date.month, new_date.day)))

        # The glyph is judged against the TASKBAR it sits on, not the app
        # palette: the shell mode answers what the strip below renders. The
        # plain day takes the polarity-matched white/black pair; an event or
        # holiday borrows the palette's ink and is nudged until it reads on
        # the nominal ground (a light-theme accent on a light strip would
        # otherwise be pastel-on-pastel).
        taskbar_light = self.theme_backend.taskbar_uses_light()
        ground = (NOMINAL_TASKBAR_LIGHT_GROUND if taskbar_light
                  else NOMINAL_TASKBAR_DARK_GROUND)
        color = (APP_CONFIG.TRAY_ICON_LIGHT_COLOR if taskbar_light
                 else APP_CONFIG.TRAY_ICON_DARK_COLOR)
        if is_user_event:
            color = legible_on(APP_CONFIG.current_palette['ACCENT_COLOR'], ground)
        elif is_holiday:
            color = legible_on(APP_CONFIG.current_palette['HOLIDAY_COLOR'], ground)

        pixmap = create_tray_pixmap(day_str_persian, color)
        self.setIcon(QIcon(pixmap))

        weekday_name = persian_weekday_name(new_date.weekday())
        month_name = persian_month_name(new_date.month)

        date_str = f"{new_date.year}/{new_date.month:02d}/{new_date.day:02d}"
        month_written_persian = f"\u200F{new_date.day:02d} {month_name} {new_date.year}"

        tooltip_lines = [weekday_name, date_str, month_written_persian]

        if is_holiday:
            holiday_reasons = self.holidays_cache.get(new_date.year, {}).get((new_date.month, new_date.day), [])
            if holiday_reasons:
                tooltip_lines.append("تعطیلی:")
                tooltip_lines.extend(holiday_reasons)
        if is_user_event:
            # The header is plural once more than one event occurs today, so the
            # plural form reads as a section rather than a label on one line.
            tooltip_lines.append("رویدادها:" if len(day_events) > 1 else "رویداد:")
            for _key, entry in day_events:
                tooltip_lines.extend(str(entry.get("text", "")).split('\n'))

        self.setToolTip(self._fit_tooltip(tooltip_lines))

    @staticmethod
    def _fit_tooltip(lines: list) -> str:
        """Trim a tooltip to Windows' ~128-char cap, lowest priority first.

        Lines are already built highest-priority-first (weekday, date, holiday
        reasons, then the event text), so dropping from the end sacrifices the
        event before it ever touches the identity lines; a section header is
        dropped with the last content line it owned, so no dangling «رویداد:»
        survives. If even the identity lines overflow, the last one is
        ellipsis-trimmed instead - and if even THAT cannot shrink the total
        (pathological first lines), the joined text is hard-cut rather than
        looping forever: the fallback branch only ever trims the last line, so
        overflow coming from the earlier lines alone would otherwise never
        terminate.
        """
        while len("\n".join(lines)) > WINDOWS_TOOLTIP_MAX_CHARS:
            if len(lines) > 3:
                lines.pop()
                if len(lines) > 3 and lines[-1] in TOOLTIP_SECTION_HEADERS:
                    lines.pop()
            else:
                trimmed = lines[-1][:max(WINDOWS_TOOLTIP_MAX_CHARS - 1, 0)].rstrip() + "…"
                if trimmed == lines[-1]:
                    # The last line cannot shrink further and the total still
                    # overflows: the earlier identity lines are the problem.
                    return "\n".join(lines)[:WINDOWS_TOOLTIP_MAX_CHARS]
                lines[-1] = trimmed
        return "\n".join(lines)

    def _setup_context_menu(self):
        # The menu's composition lives beside the menu widgets (tray_menu.py);
        # the state its rows drive stays owned here (the _toggle_* callbacks).
        # The tray does not own the menu it is handed, so replacing it retires
        # the previous one explicitly rather than leaving a whole menu tree
        # alive; a menu still open is deleted only after it closes,
        # never out from under its own loop.
        previous = self.contextMenu()
        self.setContextMenu(build_tray_menu(self))
        if previous is not None:
            if previous.isVisible():
                previous.aboutToHide.connect(previous.deleteLater)
            else:
                previous.deleteLater()

    def _toggle_always_on_top(self, checked: bool):
        self.always_on_top = checked
        self.settings.setValue(APP_CONFIG.ALWAYS_ON_TOP_SETTING_KEY, checked)
        self.calendar_widget.set_always_on_top(checked)
        logger.info(f"Calendar always-on-top {'enabled' if checked else 'disabled'}.")

    def _toggle_auto_update_check(self, checked: bool):
        self.settings.setValue(APP_CONFIG.UPDATE_CHECK_ENABLED_SETTING_KEY, checked)
        logger.info(f"Automatic update check {'enabled' if checked else 'disabled'}.")
        # No timer stop/start: the recurring auto-check timer consults this
        # setting on every firing, so the next hourly tick simply obeys it.

    def _toggle_reminder_sound(self, checked: bool):
        self.settings.setValue(APP_CONFIG.REMINDERS_SOUND_ENABLED_SETTING_KEY, checked)
        logger.info(f"Reminder sound {'enabled' if checked else 'disabled'}.")
        if checked:
            prewarm_reminder_sound()

    def on_tray_icon_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            # Toggle the whole calendar. Any open event editor is a child of
            # the calendar (and hideEvent dismisses it), so a tray click must
            # never just close the editor and leave the calendar up.
            if self.calendar_widget.isVisible():
                if self.calendar_widget.is_covered_by_another_program():
                    # A popup behind another program reads as closed, and the
                    # click that follows is the user looking for it: bring it
                    # back instead of throwing away what it holds.
                    self.calendar_widget.bring_to_front()
                    return
                self.calendar_widget.hide()
            elif self._tray_click_dismissed_the_popup():
                # The press half of this very click already dismissed the
                # unpinned popup; its release completes the toggle instead of
                # reopening what the same click just closed.
                pass
            else:
                self.show_calendar()

    def _cursor_is_over_tray(self) -> bool:
        """Whether the cursor is over the tray icon right now - an unknown tray
        geometry counts as over the icon, the way it always has."""
        tray_geometry = self.geometry()
        return not tray_geometry.isValid() or tray_geometry.contains(QCursor.pos())

    def _tray_click_dismissed_the_popup(self) -> bool:
        """True when this tray click's own press dismissed the unpinned popup.

        The verdict comes from the dismissal itself, not from a cursor check at
        click time: the press hides the popup and the icon's click is only
        delivered on the release, up to a second later, so a separate tray
        click inside that window has the cursor over the icon just the same.
        A dismissal recorded away from the icon leaves the marker False, so
        dismissing the popup elsewhere and then clicking the icon still opens.
        A tray icon in the hidden-icons overflow is reached through that flyout,
        whose own press is the dismissal - the marker knows that reach and
        holds long enough for it (base_window's two marker windows).
        """
        return self.calendar_widget.consume_outside_click_dismissal()

    def show_calendar(self):
        # Every open starts on today. The month a previous open was browsing is
        # not a preference: the popup is a flyout that a stray click elsewhere
        # closes, so reopening where the user left off looks like the calendar
        # opened on the wrong month. Deliberate browsing keeps its own tools
        # («امروز», go-to-date, the month arrows).
        self.calendar_widget.go_to_today()
        self.calendar_widget.update_styles()

        # Position on the monitor that actually hosts the tray icon (not blindly
        # the primary), and guard the no-screen case (RDP disconnect).
        tray_geom = self.geometry()
        screen = QApplication.screenAt(tray_geom.center()) if tray_geom.isValid() else None
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            screens = QApplication.screens()
            screen = screens[0] if screens else None
        if screen is None:
            logger.error("No screen available; showing the calendar without positioning.")
            self.calendar_widget.show()
            self._yield_reminder_card_to_calendar()
            return
        screen_geo = screen.availableGeometry()
        widget_size = self.calendar_widget.size()
        x = screen_geo.right() - widget_size.width() - 10 # Small gap so the widget doesn't touch the tray icon
        y = screen_geo.bottom() - widget_size.height() - 45 # Fallback offset to keep widget above taskbar
        if tray_geom.isValid():
            x = tray_geom.center().x() - widget_size.width() // 2
            y = tray_geom.top() - widget_size.height() - 5
            x = max(screen_geo.left(), min(x, screen_geo.right() - widget_size.width()))
            y = max(screen_geo.top(), min(y, screen_geo.bottom() - widget_size.height()))
        self.calendar_widget.move(int(x), int(y))
        self.calendar_widget.show()
        self.calendar_widget.activateWindow()
        self._yield_reminder_card_to_calendar()

    def _prewarm_calendar(self):
        # Prewarming prepares a HIDDEN window for its first real open; if the
        # user beat the 1s timer to it, the calendar is legitimately visible and
        # must not be yanked off-screen.
        if self.calendar_widget.isVisible():
            return
        popup = self.calendar_widget
        # Prewarming is an OPTIMIZATION: it needs the popup shown to touch its
        # first paint, and a show takes the keyboard (the popup's showEvent
        # makes the body the date view's seat). A round that lands while one of
        # the app's own windows holds the caret - the manager's editor a second
        # after launch - would take the focus from the user's own typing, and
        # hiding an activated window leaves the app with no active window at
        # all. So the round waits instead.
        owner = QApplication.focusWidget()
        if owner is not None and owner.window() is not popup:
            self._prewarm_timer.start(PREWARM_RETRY_MS)
            return
        # Idle app, but the show still must not take the foreground from
        # whatever other program the user is working in.
        without_activating = Qt.WidgetAttribute.WA_ShowWithoutActivating
        was_set = popup.testAttribute(without_activating)
        with popup.suspend_outside_dismissal():
            popup.setAttribute(without_activating, True)
            try:
                popup.move(-10000, -10000)
                popup.show()
                # A bare processEvents() dispatches USER INPUT too, so a tray click
                # landing inside this tick saw the (hidden, off-screen) calendar as
                # visible and only hid it again - the first click after launch was
                # swallowed. Excluding input events keeps the prewarm to paint/layout
                # delivery; the click is handled after the calendar is hidden and the
                # toggle logic sees the real state.
                QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            finally:
                popup.hide()
                popup.setAttribute(without_activating, was_set)

    def _set_startup_registry(self, enable: bool,
                              wait_s: Optional[float] = None,
                              preserve_other_copy: bool = False) -> bool:
        """Write/remove the autostart Run key; True only when the registry now
        matches ``enable`` (the UI setting is only updated after this succeeds).

        Every portable copy on the host shares one Run value name, so the
        read-check-write/delete sequence runs under a host-wide lock keyed by
        that name: two copies must never interleave an ownership read with
        each other's write or delete. A lock that cannot be acquired (busy
        past the bounded wait, or unusable) refuses the operation honestly
        (False); a registry error inside the lock still propagates.
        ``preserve_other_copy`` is the automatic ON reconciliation: the
        ownership check and conditional write happen inside the lock, so an
        entry another copy published after an earlier read is still kept.
        """
        if not sys.platform.startswith('win'):
            logger.warning("Auto-start is only supported on Windows.")
            return False
        try:
            with autostart_run_lock(APP_CONFIG.AUTOSTART_RUN_VALUE_NAME,
                                    wait_s=wait_s):
                return self._apply_startup_registry(enable,
                                                    preserve_other_copy)
        except AutostartBusyError as e:
            logger.warning("Autostart Run-entry operation refused (%s); "
                           "leaving the registry unchanged.", e)
            return False

    def _apply_startup_registry(self, enable: bool,
                                preserve_other_copy: bool = False) -> bool:
        executable_path = _startup_executable_value()
        if enable:
            if preserve_other_copy and APP_CONFIG.IS_PORTABLE_BUILD:
                current_value = self.startup_registry.read()
                if (current_value is not None
                        and _startup_entry_names_a_live_copy(
                            current_value, executable_path)):
                    logger.info("Startup Run entry belongs to another "
                                "portable copy; leaving it in place (toggle "
                                "this copy's autostart to reassign it).")
                    return True
            # The path must be quoted to support spaces when the app is frozen
            # or installed in Program Files.
            if not self.startup_registry.write(executable_path):
                logger.error(f"Could not write the startup registry key ({RUN_KEY_PATH}).")
                return False
            logger.info(f"Set startup registry key to: {executable_path}")
            return True
        if APP_CONFIG.IS_PORTABLE_BUILD:
            current_value = self.startup_registry.read()
            if (current_value is not None
                    and not _same_startup_executable(
                        current_value, _startup_executable_value())):
                # The portable Run value name is shared by every portable
                # copy; an entry pointing at another copy belongs to it, so
                # this copy's OFF must leave the entry alone. The registry
                # already agrees for this copy.
                logger.info("Startup Run entry belongs to another portable copy; leaving it in place.")
                return True
        if not self.startup_registry.delete():
            logger.warning("Could not remove startup key (it may not exist).")
            return False
        # delete() also reports success for an already-absent value, so the log
        # says both: a stale entry left by a failed delete is still healable.
        logger.info("Startup registry key removed (or already absent).")
        return True

    def _toggle_open_at_boot(self, checked: bool):
        # The application setting and the menu checkbox may only claim the new
        # state AFTER the registry write is known to have succeeded; otherwise a
        # failed write left settings.json saying "enabled" while Windows never
        # started the app.
        if not self._set_startup_registry(checked):
            # The menu row is still on screen (the click that asked for this
            # lives in its own loop) and re-reads the unchanged setting after
            # this returns - rebuilding the menu would retire the very row the
            # user is looking at, and could only ever show the same tick.
            logger.error("Autostart registry update failed; application setting left unchanged.")
            return
        self.is_open_at_login = checked
        self.settings.setValue(APP_CONFIG.AUTO_START_SETTING_KEY, checked)
        logger.info(f"Setting 'Open at Login' to {checked}.")

    def _validate_and_apply_startup_setting(self):
        """Align the Windows Run entry with the autostart preference.

        Opt-out behaviour, three states:
        - Missing preference (first initialization of the setting / fresh
          install): the Run entry is created FIRST and the preference is
          persisted only after the registry write succeeded. A failed write
          leaves the preference unset (next launch retries the default) and the
          in-memory state honestly OFF, so the checkbox can never claim a
          startup that Windows will not do.
        - Existing preference OFF: stays OFF - never re-enabled - and a stale Run
          entry (e.g. left behind by a failed delete once) is healed away so
          Windows and the app agree.
        - Existing preference ON: the Run value is validated to point at this
          executable and re-applied when it drifted. On a portable copy an
          entry naming another copy's LIVE executable is left in place (only
          the user's explicit toggle reassigns the shared value name); a
          missing entry or a stale path of a moved copy is repaired.
        """
        if not sys.platform.startswith('win'):
            return
        # An updater-launched successor must reach its readiness signal before
        # the updater's launch-confirm window closes, so its reconciliation
        # never waits on another copy's autostart lock; a busy lock defers the
        # reconcile to the next launch.
        wait_s = 0.0 if self._launched_by_updater else None
        if not self._autostart_pref_exists:
            # The first-run default is flavor-scoped: an installed copy opens
            # the Run entry ON, a portable copy stays OFF (see config). The
            # preference is persisted only after the registry op behind the
            # default is known to have succeeded - a failed write leaves the
            # preference unset (next launch retries the default) and the
            # in-memory state honest for the checkbox.
            default = APP_CONFIG.AUTOSTART_FIRST_RUN_DEFAULT
            logger.info(f"No autostart preference saved yet; applying the "
                        f"first-run default ({'enabled' if default else 'disabled'}).")
            if self._set_startup_registry(default, wait_s=wait_s):
                self.is_open_at_login = default
                self.settings.setValue(APP_CONFIG.AUTO_START_SETTING_KEY, default)
            else:
                # Do not pretend the preference was applied: keep the app state
                # consistent with the registry result and leave the setting unset
                # so the next launch retries the default.
                self.is_open_at_login = False
                logger.error("Autostart registry update failed; preference left unset and shown as disabled.")
            return
        if not self.is_open_at_login:
            # Existing explicit OFF: remain OFF. Only heal a stale Run entry;
            # for a portable copy the shared value name means another copy's
            # entry is not ours to delete - only an entry naming this copy.
            current_value = self.startup_registry.read()
            if current_value is not None and (
                    not APP_CONFIG.IS_PORTABLE_BUILD
                    or _same_startup_executable(
                        current_value, _startup_executable_value())):
                logger.warning("Startup Run entry exists despite a disabled preference; removing it.")
                self._set_startup_registry(False, wait_s=wait_s)
            return
        logger.info("Validating startup registry key...")
        expected_value = _startup_executable_value()
        current_value = self.startup_registry.read()
        if current_value == expected_value:
            logger.info("Startup registry key is correct.")
            return
        if current_value is None:
            logger.warning("Startup registry key not found.")
        else:
            logger.warning(f"Startup registry key is incorrect. Found: '{current_value}', Expected: '{expected_value}'")
        logger.info("Re-applying startup registry key.")
        # The ownership check and conditional write run together under the
        # autostart mutation lock, so an entry another portable copy
        # published after the read above is never overwritten. An explicit
        # toggle still reassigns the shared entry.
        self._set_startup_registry(True, wait_s=wait_s,
                                   preserve_other_copy=True)

    def _run_menu_deferral(self):
        """Run the callback the tray menu's close-then-open deferral parked
        here (see tray_menu.close_menu_then)."""
        timer, self._menu_deferral = self._menu_deferral, None
        callback, self._menu_deferral_payload = self._menu_deferral_payload, None
        timer.deleteLater()
        callback()

    def _show_or_raise(self, window_attr: str, factory):
        """Shared window-opener: create+show the window stored on ``window_attr``,
        or raise/activate the existing one. Returns the window."""
        window = getattr(self, window_attr)
        if window is None or not window.isVisible():
            window = factory()
            setattr(self, window_attr, window)
            window.show()
        elif window.windowState() & Qt.WindowState.WindowMinimized:
            # A minimized window still reports visible; activateWindow alone
            # never restores it on Windows.
            window.showNormal()
        window.raise_()
        window.activateWindow()
        return window

    def _open_theme_gallery(self):
        # A fresh session (no visible gallery) remembers the theme to revert
        # to and drops any stale in-flight preview.
        current = self.theme_gallery_window
        if current is None or not current.isVisible():
            self._gallery_original_theme = self.current_theme
            self._gallery_pending_theme = None
        self._show_or_raise("theme_gallery_window", self._build_gallery_window)

    def _build_gallery_window(self):
        """The gallery window: the real calendar preview beside the theme
        picker. It reports three intents (preview / commit / cancel) and reads
        the same live stores the calendar reads, so the preview panel shows
        exactly what the tray's popup would show in the previewed theme -
        while the application itself keeps the theme it already has."""
        return ThemeGalleryWindow(
            on_preview=self._gallery_preview_theme,
            on_commit=self._gallery_commit_theme,
            on_cancel=self._gallery_restore_theme,
            current_key_provider=lambda: (self._gallery_pending_theme
                                          or self.current_theme),
            session_original_provider=lambda: (self._gallery_original_theme
                                               or self.current_theme),
            holidays=lambda: self.holidays_cache,
            events=lambda: self.user_events,
            favorites_provider=self._favorite_themes,
            on_favorites_changed=self._gallery_save_favorites,
        )

    def _favorite_themes(self) -> list:
        """The stored favorite theme keys, validated: anything that is not a
        known gallery theme (a hand-edited file, a theme removed in an update)
        is dropped, and duplicates collapse."""
        stored = self.settings.value(APP_CONFIG.FAVORITE_THEMES_SETTING_KEY, None)
        if not isinstance(stored, (list, tuple)):
            return []
        known = {key for key, _name, _palette in APP_CONFIG.theme_catalog()}
        favorites = []
        for key in stored:
            if isinstance(key, str) and key in known and key not in favorites:
                favorites.append(key)
        return favorites

    def _gallery_save_favorites(self, favorites):
        """Persist the gallery's favorites the moment a star is toggled. They
        are bookmarks, so unlike the theme pick they never wait for «اعمال»
        and a close never discards them."""
        known = {key for key, _name, _palette in APP_CONFIG.theme_catalog()}
        cleaned = [key for key in dict.fromkeys(favorites) if key in known]
        self.settings.setValue(APP_CONFIG.FAVORITE_THEMES_SETTING_KEY, cleaned)

    def _gallery_preview_theme(self, theme_key: str):
        """Record the gallery's in-flight pick; apply nothing.

        The gallery previews inside its own calendar panel - the app keeps
        the theme it has, and «اعمال» is what changes it - so there is nothing
        to apply here; the recorded pick simply rides along to the window's
        next show. The stored preference is only ever written on commit, and
        a close or cancel puts the session's baseline back
        (see _gallery_restore_theme).
        """
        if theme_key not in APP_CONFIG._theme_map:
            logger.warning(f"Gallery asked to preview unknown theme '{theme_key}'.")
            return
        self._gallery_pending_theme = theme_key

    def _gallery_commit_theme(self, theme_key: str):
        """Persist a gallery pick under Appearance/ThemeChoice - the same key
        the light/dark pin has always used - then apply it.

        The pick also becomes the session's new baseline: the gallery's
        «اعمال» deliberately leaves the window open for further browsing, so
        a later close must revert to THIS theme, not to whatever
        the session opened on - a committed theme can never be un-applied by
        a cancel.
        """
        if theme_key not in APP_CONFIG._theme_map:
            logger.warning(f"Gallery asked to commit unknown theme '{theme_key}'.")
            return
        self.settings.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY, theme_key)
        self.current_theme = theme_key
        self._gallery_original_theme = theme_key
        self._gallery_pending_theme = None
        logger.info(f"Theme preference set to {theme_key} (gallery).")
        self._apply_theme()

    def _gallery_restore_theme(self, theme_key: str):
        """The gallery's cancel path: put back the palette the session is
        anchored on. Previews never wrote the preference, so this stays
        memory-only - the stored choice is exactly what it always was. A
        system choice anchors on the Windows verdict itself, not the key it
        resolved to when the session opened, so the cancel re-reads the
        backend: a Windows flip while the gallery was up reverts onto the
        flip instead of yesterday's answer.

        A preview paints only the gallery's own panel, so the app already
        wears the baseline and there is usually nothing to put back: the
        apply sweep (the global stylesheet, the tray icon and menu, every
        visible window's restyle) is skipped rather than re-applied to the
        theme it would land on, and a close of an unpicked session stays
        invisible. The sweep still runs when the resolved target really
        moved - the system flip above."""
        self._gallery_pending_theme = None
        choice = self._theme_choice()
        if choice == APP_CONFIG.Theme.SYSTEM:
            theme_key = self._get_windows_theme()
        elif theme_key not in APP_CONFIG._theme_map:
            logger.warning(f"Gallery revert target '{theme_key}' is unknown; "
                           f"re-resolving the stored preference instead.")
            theme_key = choice
        if theme_key == self.current_theme:
            return
        self.current_theme = theme_key
        self._apply_theme()

    def _open_date_converter(self):
        self._show_or_raise("converter_window", DateConverterWindow)

    def _open_date_distance(self):
        self._show_or_raise("distance_window", DateDistanceWindow)

    def _open_event_manager(self):
        self._show_or_raise("event_manager_window",
                            lambda: EventManagerWindow(self))

    def _open_holiday_viewer(self):
        self._show_or_raise("holiday_viewer_window",
                            lambda: HolidayViewerWindow(self.holidays_cache))

    def _open_help(self):
        self._show_or_raise("help_window", HelpWindow)

    def eventFilter(self, obj, event):
        """The app-wide F1 door (see ``__init__`` for why it is a filter and
        not a QShortcut).

        A modal ask is exempt: the help window is not its child, so a card
        someone is still answering would block the manual behind it and read
        as a frozen window.
        """
        if (event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_F1
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and QApplication.activeModalWidget() is None):
            self._open_help()
            event.accept()
            return True
        return super().eventFilter(obj, event)
