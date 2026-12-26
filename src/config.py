"""
Application Configuration
-------------------------

This module centralizes all static configuration for the ShamsiTray application,
including application info, paths, settings keys, theme registry, and UI constants.

It's designed to be imported by any module that needs access to these settings.
"""
from pathlib import Path
import hashlib
import os
import sys

from themes import THEME_NAMES, THEMES
from portable_common import (PORTABLE_DATA_DIR_NAME, PORTABLE_MARKER_FILE,
                             shared_temp_dir)

# Display-name fixups for the single words that title-casing gets wrong.
_THEME_NAME_OVERRIDES = {
    "oled": "OLED",
    "github": "GitHub",
}


def _theme_display_name(slug: str) -> str:
    """"dracula" -> "Dracula", "nord_light" -> "Nord Light": the exported
    whole-name map first (THEME_NAMES in themes.py carries the brand
    spellings word-splitting cannot produce), then per-word casing fixups."""
    if slug in THEME_NAMES:
        return THEME_NAMES[slug]
    words = [_THEME_NAME_OVERRIDES.get(w, w.capitalize())
             for w in slug.split("_")]
    return " ".join(words)


# --- Portable flavor -------------------------------------------------------
# The flavor (a portable zip vs an installed copy) is read ONCE at import -
# by the class body below - and decides where this copy's data lives plus
# every per-copy behavior scoped to it: the update asset the updater looks
# for, the autostart Run value's name and whether the single-instance lock
# lives beside the data or in the machine's temp dir. The marker file binds
# the decision to what actually shipped, not to a build flag. Its name and
# the Data folder name live in portable_common: the Qt-free updater module
# must not import this one, so the constants belong to the leaf.


def _installed_data_home(app_name: str) -> Path:
    """The per-user data root of an installed copy."""
    return Path(os.environ.get('LOCALAPPDATA',
                               str(Path.home() / 'AppData' / 'Local'))) / app_name


def _frozen_app_dir() -> Path:
    """The directory the running exe lives in, frozen builds only."""
    return Path(sys.executable).resolve().parent


_portable_fallback_reason = ""


def _resolve_flavor_and_data_home(app_name: str) -> tuple[bool, Path]:
    """(is_portable, data home) for the running copy.

    Frozen + marker beside the exe is the honest portable shape. A frozen
    copy whose marker is missing still reads portable while a settings.json
    sits in its Data folder: the silent alternative is a data home that
    comes up empty and reads as vanished preferences, so the fallback is
    taken with a warning naming what was seen. The warning is retained on
    Config.PORTABLE_FALLBACK_REASON and logged by main() AFTER the boot
    recovery and directory creation, because at import time config has no
    file handler and a windowed build has no stderr. Anything else - a
    source-tree dev run above all - is the installed flavor: a checkout
    never reads its data beside the source folder, however conveniently
    a marker file might sit there.
    """
    global _portable_fallback_reason
    _portable_fallback_reason = ""
    if not getattr(sys, 'frozen', False):
        return False, _installed_data_home(app_name)
    app_dir = _frozen_app_dir()
    if (app_dir / PORTABLE_MARKER_FILE).is_file():
        return True, app_dir / PORTABLE_DATA_DIR_NAME
    data_dir = app_dir / PORTABLE_DATA_DIR_NAME
    if (data_dir / 'settings.json').is_file():
        _portable_fallback_reason = (
            f"No {PORTABLE_MARKER_FILE} marker beside {app_dir}, but its "
            f"{PORTABLE_DATA_DIR_NAME} folder exists; treating the copy as "
            f"portable.")
        return True, data_dir
    return False, _installed_data_home(app_name)


class Config:
    """Central configuration for the ShamsiTray app."""

    # --- App Info ---
    APP_NAME = "ShamsiTray"
    COMPANY_NAME = "ShamsiTray"
    # Must match build/SetupScript.iss and build/details.txt; run
    # `python build/check_versions.py` before tagging a release.
    APP_VERSION = "1.4.0"

    # --- Paths (dynamically calculated) ---
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        PROJECT_ROOT = Path(sys._MEIPASS)
    else:
        PROJECT_ROOT = Path(__file__).resolve().parent.parent
    ASSETS_DIR = PROJECT_ROOT / 'assets'
    ICON_PATH = ASSETS_DIR / 'images' / 'icons' / 'icon.ico'
    FONT_DIR = ASSETS_DIR / 'fonts'
    TUTORIAL_GIF_PATH = ASSETS_DIR / 'images' / 'welcome.gif'
    HOLIDAYS_FILE_PATH = ASSETS_DIR / 'data' / 'holidays.json'

    # --- User Data Paths (%LOCALAPPDATA%/'APP_NAME' installed; beside the exe
    # in a Data folder when resolved portable) ---
    IS_PORTABLE_BUILD, USER_DATA_DIR = _resolve_flavor_and_data_home(APP_NAME)
    # Retained missing-marker warning: main() logs it once the boot recovery
    # and the user-data dirs exist, so the windowed build's log receives it.
    PORTABLE_FALLBACK_REASON = _portable_fallback_reason
    APP_DIR = _frozen_app_dir() if getattr(sys, 'frozen', False) else None
    USER_LOG_DIR = USER_DATA_DIR / 'logs'
    LOG_FILE_PATH = USER_LOG_DIR / 'shamsitray.log'
    SETTINGS_FILE_PATH = USER_DATA_DIR / 'settings.json'
    USER_EVENTS_FILE_PATH = USER_DATA_DIR / 'user_events.json'
    HOLIDAYS_STORE_PATH = USER_DATA_DIR / 'holidays.json'
    # Written by the uninstaller when the user keeps their data, and consumed
    # by the next install's first boot: retained data must seed a fresh
    # installation's update baseline rather than announce an update the old
    # install never ran. SetupScript.iss writes the same filename.
    UNINSTALLED_MARKER_NAME = 'uninstalled.flag'

    def ensure_user_data_dirs(self) -> bool:
        """Create the user data directories if missing. Returns True when present."""
        try:
            self.USER_LOG_DIR.mkdir(parents=True, exist_ok=True)
            return True
        except OSError:
            return False

    def instance_lock_path(self) -> Path:
        """The single-instance lock file for this copy.

        An installed copy locks inside the user-data dir, as it always has.
        A portable copy locks per-app-folder in the shared temp dir instead:
        QLockFile proves a dead owner by pid only on the same host, and the
        lock is held with stale-expiry disabled - a stick carried between
        machines would otherwise find every later host reading its leftover
        lock as "already running". Hashing the machine-local name keeps one
        folder to one lock; the identity is realpath-then-normcase normalized
        first, so 8.3-spelled and case-different spellings of one folder hash
        the same. The shared known-folder temp (not a process TEMP override)
        keeps the updater, its child and a manual boot on one lock.
        """
        if not self.IS_PORTABLE_BUILD:
            return self.USER_DATA_DIR / "app.lock"
        identity = os.path.normcase(os.path.realpath(str(self.APP_DIR)))
        digest = hashlib.sha1(identity.encode('utf-8', 'surrogatepass')).hexdigest()[:16]
        return shared_temp_dir() / f"{self.APP_NAME}-{digest}.lock"

    # --- Settings Keys (for QSettings / JsonSettings) ---
    AUTO_START_SETTING_KEY = "General/OpenAtLogin"
    # Flavor-scoped autostart policy, read per-call by every consumer (the
    # controller, the settings migration) so an injected flavor verdict drives
    # them in tests. A portable copy registers under its own Run value name -
    # an installed copy on the same machine owns plain APP_NAME, and neither
    # flavor may heal the other's entry - and a portable copy's first run does
    # NOT turn autostart on: silently writing a Run key on every machine a
    # stick is plugged into is exactly what a portable distribution must not
    # do. The contains()-over-value() missing-vs-False distinction the
    # controller applies to the preference keeps its home in app_controller.
    AUTOSTART_RUN_VALUE_NAME = "ShamsiTray Portable" if IS_PORTABLE_BUILD else APP_NAME
    AUTOSTART_FIRST_RUN_DEFAULT = not IS_PORTABLE_BUILD
    CURRENT_THEME_CHOICE_SETTING_KEY = "Appearance/ThemeChoice"
    # The gallery's favorite themes: a JSON list of theme keys, written the
    # moment a star is toggled (a favorite is a bookmark, not part of the
    # apply/cancel session).
    FAVORITE_THEMES_SETTING_KEY = "Appearance/FavoriteThemes"
    TUTORIAL_SHOWN_SETTING_KEY = "Tutorial/HasShown"
    # The legacy "UserData/Events" registry key is only read during the one-time
    # migration; it lives in utils.settings_migration now.
    # Whether the calendar popup is kept above other windows. Read with a False
    # default: the popup is a flyout that closes when it loses focus, and a
    # pinned flyout on top of the user's real work is the more surprising
    # start state. The tray row is one click away, and a stored True keeps
    # pinning - an existing preference is never overridden.
    ALWAYS_ON_TOP_SETTING_KEY = "Calendar/AlwaysOnTop"
    # The event manager's «نمایش رویدادهای گذشته» filter. Read with a True
    # default and written the moment the box is ticked: listing everything is
    # the start state, and hiding passed one-time events is the user's own act.
    EVENTS_SHOW_PAST_SETTING_KEY = "Events/ShowPast"
    UPDATE_CHECK_ENABLED_SETTING_KEY = "Updates/CheckEnabled"
    LAST_UPDATE_CHECK_SETTING_KEY = "Updates/LastCheckMs"
    IGNORED_UPDATE_VERSION_SETTING_KEY = "Updates/IgnoredVersion"
    # The version this store last booted. A boot that finds a different one is
    # an update whose proof no app-driven flow carries - a setup the user ran by
    # hand writes no installer record, and a portable tree copied into place
    # writes no handoff note - so the boot itself is the only witness. Absent
    # (a first run, or a store predating this key) says nothing.
    LAST_RUN_VERSION_SETTING_KEY = "Updates/LastRunVersion"
    # Signature of the retained-data uninstall marker this store already reset
    # update bookkeeping for. A marker whose deletion failed is retried without
    # repeating that reset; a later uninstall writes a fresh file with its own
    # signature and gets its own reset.
    UNINSTALLED_MARKER_HANDLED_SETTING_KEY = "Updates/UninstalledMarkerHandled"
    # Facts that must outlive a restart. GitHub's pause is the one that bit: a
    # refusal held only in memory let the next boot ask again inside it, which
    # is the shape that escalates a pause into a ban. The ETag and the release
    # answer it names are the other half of staying inside the hourly allowance -
    # a conditional request that answers 304 costs nothing, and a 304 carries no
    # body, so the answer has to be stored beside the ETag. The fourth key names
    # WHICH source that pair came from: an ETag is only meaningful to the host
    # that issued it, so the feed's must never be sent to the API (or the
    # reverse). An absent source is the API - the only source that existed when
    # the key was added.
    UPDATE_RATE_LIMIT_SETTING_KEY = "Updates/RateLimitUntil"
    UPDATE_RELEASE_ETAG_SETTING_KEY = "Updates/ReleaseETag"
    UPDATE_RELEASE_ANSWER_SETTING_KEY = "Updates/ReleaseAnswer"
    UPDATE_RELEASE_SOURCE_SETTING_KEY = "Updates/ReleaseSource"
    # The setup file an installed copy downloaded and the version it installs:
    # the first boot already running that version is the install's proof, and
    # deletes the file. Written before the run ask, so a declined-then-run-later
    # installer is still cleaned up; both keys clear together.
    PENDING_INSTALLER_PATH_SETTING_KEY = "Updates/PendingInstallerPath"
    PENDING_INSTALLER_TARGET_SETTING_KEY = "Updates/PendingInstallerTarget"
    # Dismissed reminder occurrences, a list of the engine's ack-id strings.
    # Read through value() with no type, like the favorites precedent - the
    # caller cleans the list, JsonSettings only stores it.
    REMINDERS_ACKED_SETTING_KEY = "Reminders/Acked"
    # Snoozed reminder rows: a map of ack id -> the ISO datetime the row
    # resurfaces at. Read through value() with no type, like the acked list -
    # the caller cleans and prunes the map, JsonSettings only stores it.
    REMINDERS_SNOOZE_SETTING_KEY = "Reminders/Snoozes"
    # The editor's prefills: the last clock and lead the user saved a reminder
    # with, so the next reminder starts where the last one ended.
    REMINDERS_LAST_TIME_SETTING_KEY = "Reminders/LastTime"
    REMINDERS_LAST_LEAD_SETTING_KEY = "Reminders/LastLead"
    # The «هر روز» flag the last saved reminder carried, so a chain habit
    # survives into the next add's prefill. Read through value() with no type
    # like the pair beside it; an absent key is the old format and reads as
    # plain, and a truthy-but-not-True value reads as plain rather than
    # killing the pair.
    REMINDERS_LAST_DAILY_SETTING_KEY = "Reminders/LastDaily"
    # The reminder card's ping. Default ON: a reminder the user never saw is
    # the failure the whole feature guards against, so sound is the start
    # state and turning it off is the deliberate act.
    REMINDERS_SOUND_ENABLED_SETTING_KEY = "Reminders/SoundEnabled"

    # --- Update Check Endpoints ---
    # One owner for the repository every update URL points at. Every endpoint
    # is derived from this slug so a build can never half-move to another repo -
    # the needless failure that shape produces is an update check asking one
    # host for the release and another for the holiday file.
    # build/make_update_test_repo.py rewrites exactly this line.
    UPDATE_REPO_SLUG = "ShamsiTray/ShamsiTray"
    # The PRIMARY app-update source: a file the release step commits beside the
    # release it describes, so a check spends none of GitHub's 60-an-hour API
    # allowance - one address can be shared by a whole mobile carrier's users
    # (CGNAT), which is 60 requests an hour for all of them. It lives in the
    # repository rather than on the release so recording it is never counted as
    # an asset download.
    APP_UPDATE_FEED_URL = (
        f"https://raw.githubusercontent.com/{UPDATE_REPO_SLUG}/main/update.json")
    # The fallback: what a release published without a feed still answers
    # through, and the only source the 1.4.0-era builds know.
    APP_RELEASES_API_URL = (
        f"https://api.github.com/repos/{UPDATE_REPO_SLUG}/releases/latest")
    APP_RELEASES_PAGE_URL = f"https://github.com/{UPDATE_REPO_SLUG}/releases/latest"
    HOLIDAYS_UPDATE_URL = (
        f"https://raw.githubusercontent.com/{UPDATE_REPO_SLUG}/main/assets/data/holidays.json")

    # --- Font Families ---
    FONT_FAMILY = "Vazirmatn"
    GREGORIAN_FONT_FAMILY = "Inter"
    # Font Awesome Free (SIL OFL 1.1) — the Pro font must never ship in this
    # MIT-licensed repo. Qt reports the bundled OTF's typographic family.
    FONT_AWESOME_FAMILY = "Font Awesome 7 Free"

    # --- Theme registry ---------------------------------------------------------
    # Every palette lives in ``themes.py`` (the stock dark theme included);
    # this class only reads the registry and names the resolution rules.
    class Theme:
        SYSTEM = "system"
        DARK = "dark"

    # The light theme the 'system' (follow Windows) mode resolves to when
    # Windows is light. The original stock light palette was retired from the
    # selectable set - the packs carry better-designed light themes - so the
    # system mode needs a designated light gear, and a legacy "light" saved
    # preference maps onto the same theme (see SystemTrayIcon._theme_choice).
    SYSTEM_LIGHT_THEME = "catppuccin_latte"

    # The stock dark theme ("Default" in the gallery), kept addressable by
    # name for every reader that predates the registry.
    DARK_PALETTE = THEMES[Theme.DARK]

    _theme_map = dict(THEMES)
    current_palette = DARK_PALETTE  # Default to dark

    # The plain day's glyph colors, named by the ground they must read on:
    # DARK_COLOR is the white for a dark taskbar strip, LIGHT_COLOR the black
    # for a light one. Which ground holds is the taskbar verdict
    # (WindowsThemeBackend.taskbar_uses_light through app_controller), not the
    # app palette's.
    TRAY_ICON_DARK_COLOR = "#FFFFFF"
    TRAY_ICON_LIGHT_COLOR = "#000000"

    # --- Theme gallery registry -------------------------------------------
    # Every gallery theme from ``themes.py`` joins the stock dark theme in the
    # selectable set. Every slug is persisted under Appearance/ThemeChoice
    # like "dark" always was, so an old settings.json keeps working and a
    # gallery pick survives restarts.
    EXTRA_THEMES = dict(THEMES)
    EXTRA_THEMES.pop(Theme.DARK)

    # The appearance preference stored under Appearance/ThemeChoice: "system"
    # follows Windows light/dark live, anything else pins that theme key. The
    # key's ABSENCE reads as "system" too - the behaviour a fresh install has
    # always had. The gallery writes into this namespace and _theme_choice
    # validates the persisted value against this tuple on load.
    THEME_CHOICES = (Theme.SYSTEM, Theme.DARK) + tuple(EXTRA_THEMES)

    @staticmethod
    def _relative_luminance(hex_color: str) -> float:
        """WCAG relative luminance of an opaque #rrggbb color (pure Python, so
        this module stays Qt-free)."""
        c = hex_color.lstrip("#")

        def channel(value: float) -> float:
            value /= 255.0
            return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        return (0.2126 * channel(int(c[0:2], 16))
                + 0.7152 * channel(int(c[2:4], 16))
                + 0.0722 * channel(int(c[4:6], 16)))

    @classmethod
    def palette_is_dark(cls, palette: dict | None = None) -> bool:
        """True when the palette's background is a dark surface.

        Reads the given palette or the active one. The gallery's dark/light
        grouping keys off this - the catalog order and the picker's filter
        both run on it. The tray digit's polarity does NOT: the ground it
        prints on is the taskbar strip, judged by
        WindowsThemeBackend.taskbar_uses_light (see TRAY_ICON_*_COLOR).
        """
        if palette is None:
            palette = cls.current_palette
        return cls._relative_luminance(palette["BACKGROUND_COLOR"]) < 0.5

    @classmethod
    def theme_catalog(cls) -> list:
        """The selectable themes in gallery order: (key, display name, palette).

        The stock dark theme leads - named "Default", the one the app ships
        wearing - then the gallery themes grouped dark-then-light in the
        themes module's file order, so the recognizable themes the picker
        opens on and the app's own custom sets at the tail are placed in
        source, not by name."""
        entries = [(cls.Theme.DARK, "Default", cls.DARK_PALETTE)]
        darks, lights = [], []
        for slug, palette in cls.EXTRA_THEMES.items():
            (darks if cls.palette_is_dark(palette) else lights).append((slug, palette))
        for group in (darks, lights):
            entries.extend((slug, _theme_display_name(slug), palette)
                           for slug, palette in group)
        return entries

    @classmethod
    def theme_display_name(cls, theme_key: str) -> str:
        """Human-facing name for a theme key; unknown keys name themselves."""
        if theme_key == cls.Theme.DARK:
            return "Default"
        return _theme_display_name(theme_key)

    @classmethod
    def set_theme(cls, theme_name: str):
        """Set app theme and update the current_palette."""
        from utils.logger import setup_logging
        logger = setup_logging(__name__)
        cls.current_palette = cls._theme_map.get(theme_name, cls.DARK_PALETTE)
        if theme_name not in cls._theme_map:
            logger.warning(f"Unknown theme '{theme_name}'. Defaulting to Dark.")
        logger.info(f"Theme set to {theme_name}.")

    @classmethod
    def get_current_palette(cls):
        """Get the current theme palette."""
        return cls.current_palette

    # --- UI Constants ---
    FONT_SIZE_LABEL = 15
    FONT_SIZE_HEADER = 28
    DAY_LABEL_SIZE = 35
    CALENDAR_WIDTH = 305
    CALENDAR_HEIGHT = 395
    CALENDAR_BORDER_RADIUS_PX = 25
    DRAGGABLE_AREA_HEIGHT = 40

    # --- Supported calendar range ---
    # Single source for every surface: go-to-date, the event editor and the
    # month navigation arrows all clamp to this window.
    SUPPORTED_MIN_YEAR = 1200
    SUPPORTED_MAX_YEAR = 1600

    # --- Date & Time Data ---
    PERSIAN_DIGITS = ['۰', '۱', '۲', '۳', '۴', '۵', '۶', '۷', '۸', '۹']
    _ENGLISH_DIGITS_MAP = {ord(p): str(e) for e, p in enumerate(PERSIAN_DIGITS)}

    PERSIAN_MONTHS = [
        "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
        "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"
    ]
    GREGORIAN_MONTHS = [
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December"
    ]
    PERSIAN_WEEKDAYS_SHORT = ["ش", "ی", "د", "س", "چ", "پ", "ج"]
    PERSIAN_WEEKDAY_NAMES = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه"]
    # Monday-first to match datetime.date.weekday(); the Persian list above is
    # Saturday-first to match jdatetime. Reading a date's weekday without
    # knowing which convention a table uses is exactly the bug this avoids.
    GREGORIAN_WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday",
                               "Friday", "Saturday", "Sunday"]

    # --- FontAwesome Icon Characters ---
    # Every glyph below is covered by the bundled FA7 Free Solid cmap; the
    # coverage is asserted by tests/test_config.py.
    class FAS:
        FA_SQUARE_REGULAR = '\uf096'
        FA_SQUARE_CHECK_SOLID = '\uf14a'
        FA_XMARK = '\uf00d'
        FA_MINUS = '\uf068'
        FA_PLUS = '\uf067'
        FA_TRASH = '\uf1f8'
        FA_PEN = '\uf304'
        FA_ARROWS_ROTATE = '\uf021'  # f2f1 is the one-arrow arrow-rotate-right
        FA_PALETTE = '\uf53f'  # the theme picker row's glyph
        FA_DOWNLOAD = '\uf019'
        FA_UPLOAD = '\uf093'
        FA_CIRCLE_EXCLAMATION = '\uf06a'
        FA_CIRCLE_INFO = '\uf05a'
        FA_WIFI = '\uf1eb'
        FA_SAVE = '\uf0c7'
        FA_COPY = '\uf0c5'  # copy-all control on the distance card
        FA_CLOCK = '\uf017'
        FA_BELL = '\uf0f3'  # the reminder card's header and the manager's bell
        FA_CALENDAR_DAY = '\uf073'  # the reminder row's jump-to-date glyph
        FA_CHEVRON_LEFT = '\uf053'  # the reminder pill's open-sub-page chevron
        FA_MAGNIFYING_GLASS = '\uf002'  # the help window's search field

APP_CONFIG = Config()
