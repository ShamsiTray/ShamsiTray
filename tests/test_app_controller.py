"""Tests for core.app_controller: the update-flow orchestration, tray icon
rendering, timers, theme/startup settings and the window lifecycle."""
import datetime
import sys

import jdatetime
import pytest
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import core.app_controller as controller_module
import core.event_service as event_service_module
import portable_common as pc
import ui.widgets.confirm_card as confirm_card_module
import ui.widgets.tray_menu as tray_menu_module
from config import APP_CONFIG
from core.app_controller import (AUTO_CHECK_MAX_RETRIES, AUTO_CHECK_RETRY_DELAY_MS,
                                 DEBUG_DATA_VERSION_ENV, HOLIDAY_RETRY_DELAY_MS,
                                 HOLIDAY_RETRY_MAX_ATTEMPTS, SystemTrayIcon,
                                 TIME_CHANGE_COALESCE_MS)
from ui.widgets.checkbox import IconCheckboxActionWidget
from ui.widgets.menu_widgets import MenuActionWidget
from ui.windows.event_manager_window import EventManagerWindow
from utils.event_io import REMINDER_DAILY_FIELD, REMINDER_FIELD


# --- helpers ---------------------------------------------------------------------


def _spy(obj, name):
    """Replace a bound method with a recorder; returns (calls, restore)."""
    calls = []
    original = getattr(obj, name)

    def recorder(*args, **kwargs):
        calls.append((args, kwargs))
        return None

    setattr(obj, name, recorder)
    return calls, original


class _FakeScreen:
    """Stand-in for a QScreen: the update family's centering reads exactly one
    call off it (availableGeometry), so a fabricated work area can prove a
    dialog centered inside it."""
    def __init__(self, geometry):
        self._geometry = geometry

    def availableGeometry(self):
        return self._geometry


# --- boot & settings ---------------------------------------------------------------


def test_boot_reads_stored_theme(tray):
    assert tray.current_theme in (APP_CONFIG.Theme.DARK, APP_CONFIG.SYSTEM_LIGHT_THEME)


def test_boot_detects_dark_theme_off_windows(tray, monkeypatch):
    """Off Windows there is no registry to read, so detection falls back to dark
    instead of raising - a verdict that must not depend on the host's own
    personalization, hence the simulated platform."""
    monkeypatch.setattr(sys, "platform", "linux")

    assert tray._get_windows_theme() == APP_CONFIG.Theme.DARK


def test_saved_theme_preference_wins(user_data, monkeypatch, qtbot, fake_startup_registry):
    from utils.json_settings import JsonSettings

    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    settings.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY,
                      APP_CONFIG.SYSTEM_LIGHT_THEME)
    tray = SystemTrayIcon(settings=settings, startup_registry=fake_startup_registry)
    assert tray.current_theme == APP_CONFIG.SYSTEM_LIGHT_THEME
    APP_CONFIG.set_theme(APP_CONFIG.Theme.DARK)  # restore global palette


def test_legacy_light_preference_resolves_onto_the_light_theme(
        user_data, monkeypatch, qtbot, fake_startup_registry):
    """A "light" saved before the stock light theme retired keeps its intent:
    boot lands on the designated light theme, not the dark fallback."""
    from utils.json_settings import JsonSettings

    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    settings.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY, "light")
    tray = SystemTrayIcon(settings=settings, startup_registry=fake_startup_registry)
    assert tray.current_theme == APP_CONFIG.SYSTEM_LIGHT_THEME
    APP_CONFIG.set_theme(APP_CONFIG.Theme.DARK)  # restore global palette


def test_boot_warns_when_current_year_has_no_holidays(user_data, monkeypatch, fake_startup_registry):
    """A missing current Jalali year is a silent data cliff: Fridays still
    render red while the official holidays quietly vanish, so boot says so."""
    import logging

    from utils.json_settings import JsonSettings

    monkeypatch.setattr(controller_module, "resolve_holidays_store", lambda: {})
    records = []
    capture = logging.Handler()
    capture.emit = lambda record: records.append(record)
    controller_logger = logging.getLogger("core.app_controller")
    old_level = controller_logger.level
    controller_logger.addHandler(capture)
    controller_logger.setLevel(logging.WARNING)
    try:
        SystemTrayIcon(settings=JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH),
                       startup_registry=fake_startup_registry)
    finally:
        controller_logger.removeHandler(capture)
        controller_logger.setLevel(old_level)
    assert any("No holiday data for the current Jalali year" in r.getMessage()
               for r in records)


def test_debug_data_version_override(user_data, monkeypatch, qtbot, fake_startup_registry):
    from utils.json_settings import JsonSettings

    monkeypatch.setenv(DEBUG_DATA_VERSION_ENV, "777")
    tray = SystemTrayIcon(settings=JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH),
                          startup_registry=fake_startup_registry)
    assert tray.update_checker._current_data_version == 777


def test_debug_data_version_invalid_value_is_ignored(user_data, monkeypatch, qtbot, fake_startup_registry):
    from utils.json_settings import JsonSettings

    monkeypatch.setenv(DEBUG_DATA_VERSION_ENV, "not-a-number")
    tray = SystemTrayIcon(settings=JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH),
                          startup_registry=fake_startup_registry)
    assert tray.update_checker._current_data_version != "not-a-number"
    assert isinstance(tray.update_checker._current_data_version, int)


# --- update check scheduling ---------------------------------------------------------


def test_auto_check_disabled_by_setting(tray, monkeypatch):
    tray.settings.setValue(APP_CONFIG.UPDATE_CHECK_ENABLED_SETTING_KEY, False)
    check_calls, _ = _spy(tray.update_checker, "check")
    tray._auto_check_updates()
    assert check_calls == []


def test_auto_check_skipped_within_24h(tray, monkeypatch):
    now_ms = int(datetime.datetime.now().timestamp() * 1000)
    tray.settings.setValue(APP_CONFIG.LAST_UPDATE_CHECK_SETTING_KEY, now_ms)
    check_calls, _ = _spy(tray.update_checker, "check")
    tray._auto_check_updates()
    assert check_calls == []


def test_auto_check_runs_when_last_check_is_old(tray, monkeypatch):
    old_ms = int(datetime.datetime.now().timestamp() * 1000) - 25 * 60 * 60 * 1000
    tray.settings.setValue(APP_CONFIG.LAST_UPDATE_CHECK_SETTING_KEY, old_ms)
    check_calls, _ = _spy(tray.update_checker, "check")
    tray._auto_check_updates()
    assert len(check_calls) == 1


def test_successful_conclusion_stamps_last_check(tray):
    before = int(datetime.datetime.now().timestamp() * 1000)
    tray._on_check_concluded(False)
    stamped = tray.settings.value(APP_CONFIG.LAST_UPDATE_CHECK_SETTING_KEY, 0, type=int)
    assert stamped >= before
    assert tray._auto_check_retries == 0


def test_failed_auto_check_schedules_retry(tray):
    tray._manual_update_check = False
    tray._auto_check_retries = 0
    tray._on_round_finished(controller_module.APP_STATE_FAILED,
                            controller_module.HOLIDAYS_STATE_CURRENT)
    tray._on_check_concluded(True)
    assert tray._auto_check_retries == 1
    retry = tray._auto_check_retry_timer
    assert retry.parent() is tray
    assert retry.isSingleShot() and retry.isActive()
    assert retry.interval() == AUTO_CHECK_RETRY_DELAY_MS


def test_failed_manual_check_does_not_retry(tray, monkeypatch):
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: None))  # modal guard
    tray._manual_update_check = True
    tray._on_round_finished(controller_module.APP_STATE_FAILED,
                            controller_module.HOLIDAYS_STATE_CURRENT)
    tray._on_check_concluded(True)  # reads the snapshot, not the live flag
    assert tray._auto_check_retries == 0
    assert getattr(tray, "_auto_check_retry_timer", None) is None


def test_retries_stop_at_the_cap(tray):
    tray._manual_update_check = False
    tray._auto_check_retries = AUTO_CHECK_MAX_RETRIES
    tray._on_check_concluded(True)
    assert tray._auto_check_retries == AUTO_CHECK_MAX_RETRIES  # no increment
    assert getattr(tray, "_auto_check_retry_timer", None) is None


# --- update notification flow --------------------------------------------------------


def test_auto_notification_respects_ignored_version(tray):
    tray._manual_update_check = False
    tray.settings.setValue(APP_CONFIG.IGNORED_UPDATE_VERSION_SETTING_KEY, "9.9.9")
    popup_calls, _ = _spy(tray, "_show_update_popup")
    tray._on_app_update_available("9.9.9", "http://x", "")
    assert popup_calls == []


def test_auto_notification_fires_for_new_version(tray, qtbot):
    """The popup is deferred out of the checker's signal path (a zero-interval
    timer): _conclude() must be able to finish its check_concluded bookkeeping
    while nobody is blocking inside a modal dialog."""
    tray._manual_update_check = False
    popup_calls, _ = _spy(tray, "_show_update_popup")
    tray._on_app_update_available("9.9.9", "http://x", "")
    qtbot.waitUntil(lambda: len(popup_calls) == 1, timeout=5000)


def test_manual_notification_ignores_ignored_version(tray, qtbot):
    tray._manual_update_check = True
    tray.settings.setValue(APP_CONFIG.IGNORED_UPDATE_VERSION_SETTING_KEY, "9.9.9")
    popup_calls, _ = _spy(tray, "_show_update_popup")
    tray._on_app_update_available("9.9.9", "http://x", "")
    qtbot.waitUntil(lambda: len(popup_calls) == 1, timeout=5000)  # manual always reports


def test_update_popup_pending_blocks_duplicate_schedule(tray, qtbot):
    """Two app_update_available emissions inside one tick (original round +
    a retry that concluded while the first popup was still pending) must
    produce exactly one dialog."""
    tray._manual_update_check = False
    popup_calls, _ = _spy(tray, "_show_update_popup")
    tray._on_app_update_available("9.9.9", "http://x", "")
    tray._on_app_update_available("9.9.9", "http://x", "")
    qtbot.waitUntil(lambda: len(popup_calls) == 1, timeout=5000)
    qtbot.wait(50)  # allow any (wrongly) scheduled second popup to fire
    assert len(popup_calls) == 1
    tray._update_popup_pending = False  # restore for later tests on this tray


def test_check_failed_quiet_while_update_popup_is_open(tray, monkeypatch):
    """A check failing while the update popup is up must never stack the
    offline dialog on top of the user's decision - the exact bug where
    hitting 'remind later' seemed to summon a 'no internet' error."""
    notified = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: notified.append(a)))
    # The offline dialog now lives in the round matrix, so drive the round
    # itself under each guard the old _on_check_failed code honoured.
    tray._manual_update_check = True  # would normally notify
    tray._update_dialog_open = True
    tray._on_round_finished(controller_module.APP_STATE_FAILED,
                            controller_module.HOLIDAYS_STATE_FAILED)
    tray._update_dialog_open = False
    tray._update_popup_pending = True
    tray._on_round_finished(controller_module.APP_STATE_FAILED,
                            controller_module.HOLIDAYS_STATE_FAILED)
    tray._update_popup_pending = False
    assert notified == []


def test_manual_round_notices_share_the_replacement_key(tray, monkeypatch):
    """Every round report is keyed, so a newer result rewrites the open notice."""
    notified = _notify_recorder(monkeypatch)
    _drive_round(tray, controller_module.APP_STATE_CURRENT,
                 controller_module.HOLIDAYS_STATE_CURRENT)
    assert notified[0][1].get("key") == controller_module.UPDATE_CHECK_NOTICE_KEY


def test_manual_round_notice_yields_to_an_open_update_popup(tray, monkeypatch):
    """The popup outranks the round report: ANY manual verdict that would have
    opened a notice instead raises the open popup and stays silent."""
    notified = _notify_recorder(monkeypatch)

    class _Popup:
        def __init__(self):
            self.raised = 0

        def raise_(self):
            self.raised += 1

        def activateWindow(self):
            pass

    popup = _Popup()
    tray._active_update_popup = popup
    tray._update_dialog_open = True
    for app_state in (controller_module.APP_STATE_UNAVAILABLE,
                      controller_module.APP_STATE_CURRENT,
                      controller_module.APP_STATE_FAILED):
        tray._manual_update_check = True
        tray._on_round_finished(app_state, controller_module.HOLIDAYS_STATE_FAILED)
    tray._update_dialog_open = False
    tray._active_update_popup = None
    assert notified == []
    assert popup.raised == 3  # brought forward once per suppressed notice


def test_manual_round_notice_silent_while_popup_pending(tray, monkeypatch):
    """A popup already scheduled is still a decision the notice must not cover."""
    notified = _notify_recorder(monkeypatch)
    tray._active_update_popup = None
    tray._update_popup_pending = True
    tray._manual_update_check = True
    tray._on_round_finished(controller_module.APP_STATE_CURRENT,
                            controller_module.HOLIDAYS_STATE_CURRENT)
    tray._update_popup_pending = False
    assert notified == []


def test_update_popup_dismisses_open_round_notice(tray, monkeypatch):
    """When the popup takes over, the round notice must not sit underneath it."""
    dismissed = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "dismiss_active_notice",
                        staticmethod(lambda key: dismissed.append(key) or True))
    _answer_update_popup(tray, monkeypatch, None)  # popup is dismissed again
    tray._show_update_popup("9.9.9", "http://x", "")
    assert dismissed == [controller_module.UPDATE_CHECK_NOTICE_KEY]


def test_update_popup_dialog_open_guard(tray, monkeypatch):
    tray._update_dialog_open = True
    chosen = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "choose",
                        staticmethod(lambda *a, **k: chosen.append(a) or None))
    tray._show_update_popup("9.9.9", "http://x", "")
    assert chosen == []  # no second dialog while one is open


def _answer_update_popup(tray, monkeypatch, choice):
    """Build the popup's dialog path without a modal loop: exec_centered is the
    shared present-tail the popup ends with."""
    def fake_exec_centered(self, parent=None, screen=None):
        self.choice = choice
        return 0

    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered", fake_exec_centered)


def test_update_popup_download_choice(tray, monkeypatch):
    _answer_update_popup(tray, monkeypatch, "دانلود")
    download_calls, _ = _spy(tray, "_download_update")
    tray._update_dialog_open = False
    tray._show_update_popup("9.9.9", "http://x", "sha")
    assert download_calls == [(("9.9.9", "http://x", "sha"), {})]


def test_update_popup_ignore_choice_persists(tray, monkeypatch):
    _answer_update_popup(tray, monkeypatch, "نادیده گرفتن")
    tray._show_update_popup("9.9.9", "http://x", "")
    assert tray.settings.value(APP_CONFIG.IGNORED_UPDATE_VERSION_SETTING_KEY) == "9.9.9"


def test_update_popup_dismissed_does_nothing(tray, monkeypatch):
    _answer_update_popup(tray, monkeypatch, None)
    download_calls, _ = _spy(tray, "_download_update")
    tray._show_update_popup("9.9.9", "http://x", "")
    assert download_calls == []
    assert tray.settings.value(APP_CONFIG.IGNORED_UPDATE_VERSION_SETTING_KEY) is None


def test_update_popup_keeps_a_reference_while_it_runs(tray, monkeypatch):
    """The reference is what lets a manual arrival RAISE the open popup instead
    of dropping the result silently; it is cleared in the finally block."""
    captured = {}

    def fake_exec_centered(self, parent=None, screen=None):
        captured["dialog"] = tray._active_update_popup
        self.choice = None
        return 0

    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered", fake_exec_centered)
    tray._show_update_popup("9.9.9", "http://x", "")
    assert captured["dialog"] is not None
    assert tray._active_update_popup is None  # released after the round


def test_manual_offer_while_popup_open_raises_it(tray):
    """A manual result arriving while the popup is up must not be dropped -
    the existing dialog is raised instead of re-offered."""

    class FakePopup:
        def __init__(self):
            self.raise_calls = 0
            self.activate_calls = 0

        def raise_(self):
            self.raise_calls += 1

        def activateWindow(self):
            self.activate_calls += 1

    existing = FakePopup()
    tray._active_update_popup = existing
    tray._update_dialog_open = True
    tray._manual_update_check = True
    tray._on_app_update_available("9.9.9", "http://x", "")
    assert existing.raise_calls == 1
    assert existing.activate_calls == 1
    tray._update_dialog_open = False
    tray._active_update_popup = None
    tray._manual_update_check = False


def _capture_popup_dialog(tray, monkeypatch, notes="", size_bytes=0):
    """Build the popup without a modal loop; returns the dialog it constructed.
    The exec call args ride the dialog (_exec_anchor / _exec_screen) so the
    tray-owned geometry pins can assert both."""
    captured = {}

    def fake_exec_centered(self, parent=None, screen=None):
        self._exec_anchor = parent
        self._exec_screen = screen
        captured["dialog"] = self
        self.choice = None
        return 0

    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered", fake_exec_centered)
    tray._show_update_popup("9.9.9", "http://x", "", notes, size_bytes)
    return captured["dialog"]


def test_the_offer_names_the_asset_size_on_its_download_button(tray, monkeypatch):
    """The click's cost is stated where the decision is made. The ANSWER stays
    the bare verb: that is what the download branch compares."""
    dialog = _capture_popup_dialog(tray, monkeypatch, size_bytes=30644236)
    assert dialog._actions[0][0] == "دانلود"
    assert dialog._actions[0][2] == "دانلود (۲۹.۲ مگابایت)"
    assert "۲۹.۲ مگابایت" in dialog.buttons[0].text()


def test_a_release_that_names_no_size_offers_the_bare_download_verb(tray, monkeypatch):
    """0 is "the release did not say", never a zero-byte download."""
    dialog = _capture_popup_dialog(tray, monkeypatch, size_bytes=0)
    assert dialog._actions[0][0] == "دانلود"
    assert dialog._actions[0][2] == "دانلود"
    assert dialog.buttons[0].text() == "دانلود"


def test_update_popup_is_tray_owned_not_parked_in_an_active_window(tray, monkeypatch):
    """(Bug 2) Reported repro: the update ask centered on the ACTIVE window -
    with the calendar popup up, it landed inside its 305px card. The popup is
    tray-owned: parent AND center anchor are None, so whatever window happens
    to be active decides nothing about its geometry - and with no parent
    chain, only ApplicationModal modality blocks anything."""
    from PySide6.QtWidgets import QWidget
    foreign = QWidget()
    foreign.show()
    try:
        dialog = _capture_popup_dialog(tray, monkeypatch)
        assert dialog.parent() is None
        assert dialog._exec_anchor is None
        assert dialog._exec_screen == tray._tray_screen()
        assert dialog.windowModality() == Qt.WindowModality.ApplicationModal
    finally:
        foreign.close()


def test_update_popup_centers_on_the_tray_screen(tray, monkeypatch):
    """Multi-monitor: the “screen” handed to the present-tail is whatever the
    tray icon's own geometry resolves to, so the ask presents on the monitor
    the taskbar actually occupies - not always the primary."""
    fake = _FakeScreen(QRect(2000, 0, 1920, 1040))
    monkeypatch.setattr(tray, "_tray_screen", lambda: fake)
    dialog = _capture_popup_dialog(tray, monkeypatch)
    assert dialog._exec_anchor is None
    assert dialog._exec_screen is fake


def test_manual_popup_with_holiday_refresh_carries_extra_line(tray, monkeypatch):
    """The popup gains one extra line when the same manual round refreshed
    the holiday file - the report covers the whole round. It is the card's own
    Persian sentence, so it rides the message; the detail box is the English
    notes block and stays theirs alone."""
    tray._round_was_manual = True
    tray._round_holidays_state = controller_module.HOLIDAYS_STATE_UPDATED
    dialog = _capture_popup_dialog(tray, monkeypatch)
    assert "فایل تعطیلات هم به‌روزرسانی شد." in dialog.message_label.text()
    assert dialog.detail_label.text() == ""


def test_auto_popup_without_holiday_refresh_has_no_extra_line(tray, monkeypatch):
    tray._round_was_manual = False
    tray._round_holidays_state = controller_module.HOLIDAYS_STATE_UPDATED
    dialog = _capture_popup_dialog(tray, monkeypatch)
    assert dialog.detail_label.text() == ""
    assert "تعطیلات" not in dialog.message_label.text()


def test_update_popup_shows_the_release_notes(tray, monkeypatch):
    """The offer carries the changelog the checker reduced from the release
    body - the download decision is informed before the asset is fetched - and
    the card renders it as its own block rather than printing the excerpt's
    structure marks."""
    dialog = _capture_popup_dialog(tray, monkeypatch,
                                   notes="Added the portable updater\nFixed a typo")
    text = dialog.detail_label.text()
    assert "Added the portable updater" in text and "Fixed a typo" in text
    assert "# " not in text and "- " not in text
    assert dialog.detail_label.textFormat().name == "RichText"


def test_the_release_notes_box_reads_left_to_right(tray, monkeypatch):
    """Changelogs are published in English inside an RTL card: the notes box
    takes its own reading direction, so a bullet stays at the start of its line
    and mixed runs keep their order, and its rail rides the right edge."""
    dialog = _capture_popup_dialog(
        tray, monkeypatch,
        notes="\n".join(f"line {i}" for i in range(14)))
    assert dialog.detail_label.layoutDirection() == Qt.LayoutDirection.LeftToRight
    scroll = dialog._event_preview_scroll
    assert scroll is not None
    assert scroll.layoutDirection() == Qt.LayoutDirection.LeftToRight


def test_update_popup_notes_scroll_instead_of_growing_the_card(tray, monkeypatch):
    """A release's notes are prose of unknown length: the card keeps its height
    and the box scrolls past the notes' visible window instead of walking off
    the work area. The text past the window stays reachable - the label keeps
    its full height inside a shorter viewport, which is what makes the rail
    appear - and the window is the VIEW budget, not the content's bound."""
    notes = "\n".join(f"line {i}" for i in range(40))
    dialog = _capture_popup_dialog(tray, monkeypatch, notes=notes)
    assert dialog._detail_line_cap == controller_module.RELEASE_NOTES_VIEW_LINES
    scroll = dialog._event_preview_scroll
    assert scroll is not None
    assert dialog.detail_label.height() > scroll.height()

    dialog.show()
    QApplication.processEvents()
    bar = scroll.verticalScrollBar()
    try:
        assert bar.maximum() > 0
        assert dialog.height() < 520
        bar.setValue(bar.maximum())
        assert bar.value() == bar.maximum()
    finally:
        dialog.close()


def test_update_popup_notes_box_scrolls_its_text_inside_a_fixed_frame(tray, monkeypatch):
    """The scrolling box's frame belongs to the HOST, not to the text column.

    A label that carries the border scrolls the border away with its text: the
    box loses its bottom edge and its rounded corners the moment the notes run
    past the window, which is the shape that read as "the text is cut off".
    The visible window is also a whole number of lines, so no scroll position
    shows a sliced line at the box's edge."""
    from PySide6.QtGui import QFontMetricsF

    notes = "\n".join(f"line {i}" for i in range(20))
    dialog = _capture_popup_dialog(tray, monkeypatch, notes=notes)
    scroll = dialog._event_preview_scroll
    assert scroll is not None
    dialog.show()
    QApplication.processEvents()
    try:
        sheet = scroll.styleSheet()
        assert "border: 1px solid" in sheet and "border-radius: 10px" in sheet
        label_sheet = dialog.detail_label.styleSheet()
        assert "border: none" in label_sheet and "transparent" in label_sheet
        # The window is exactly the line budget: no half line at either edge.
        pitch = QFontMetricsF(dialog.detail_label.font()).lineSpacing()
        window = scroll.viewport().height()
        assert window == round(window / pitch) * pitch
    finally:
        dialog.close()


def test_update_popup_short_notes_fit_without_a_rail(tray, monkeypatch):
    """Two lines of notes are not a scroll: the box is exactly as tall as the
    text, nothing is scrolled, and the rail's reserved band goes quiet - the
    band is always reserved so the wrapped text never re-flows, but an empty
    range must not paint a handle that promises movement."""
    dialog = _capture_popup_dialog(tray, monkeypatch, notes="One change\nAnother")
    scroll = dialog._event_preview_scroll
    assert scroll is not None
    # The host adds only the frame and its two air bands to the text column.
    assert scroll.height() == (dialog.detail_label.height()
                               + confirm_card_module.EVENT_PREVIEW_BOX_CHROME_PX)

    dialog.show()
    QApplication.processEvents()
    try:
        bar = scroll.verticalScrollBar()
        assert bar.maximum() == 0
        # Transparent sheet: the band is there, the ink is not.
        assert "background: transparent" in bar.styleSheet()
    finally:
        dialog.close()


def test_update_popup_notes_and_holiday_line_share_the_round(tray, monkeypatch):
    """One manual round can bring both: the English notes in their own box and
    the holiday refresh on the card's own Persian message line."""
    tray._round_was_manual = True
    tray._round_holidays_state = controller_module.HOLIDAYS_STATE_UPDATED
    dialog = _capture_popup_dialog(tray, monkeypatch, notes="Changes")
    assert "Changes" in dialog.detail_label.text()
    assert "فایل تعطیلات هم به‌روزرسانی شد." in dialog.message_label.text()


def test_popup_without_notes_keeps_the_plain_detail_box(tray, monkeypatch):
    dialog = _capture_popup_dialog(tray, monkeypatch)
    assert dialog._event_preview_scroll is None
    assert dialog._detail_line_cap is None


# --- the first-run tutorial outranks an automatic offer ---------------------------


class _VisibleTutorial:
    def __init__(self):
        self.visible = True

    def isVisible(self):
        return self.visible


def test_an_automatic_offer_waits_for_the_first_run_tutorial(tray, monkeypatch):
    """A fresh install opens the tutorial, and its first automatic check lands
    half a minute later: that offer must not be the first thing the app says.
    It is parked, and presented once the window closes."""
    tray._round_was_manual = False
    tray.tutorial_window = _VisibleTutorial()
    execs = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered",
                        lambda *a, **k: execs.append(a) or 0)

    tray._show_update_popup("9.9.9", "http://x", "", "", 30644236)

    assert execs == []
    # The held offer must carry the size to the presentation it is parked for -
    # otherwise the button loses the fact the user was told while waiting.
    assert tray._deferred_update_offer == ("9.9.9", "http://x", "", "", 30644236)
    assert not tray._update_popup_pending  # the guard is released for the later run


def test_closing_the_tutorial_presents_the_held_offer(tray, monkeypatch, qtbot):
    tray._round_was_manual = False
    tutorial = _VisibleTutorial()
    tray.tutorial_window = tutorial
    presented = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered",
                        lambda self, *a, **k: presented.append(self) or 0)

    tray._show_update_popup("9.9.9", "http://x", "")
    tutorial.visible = False
    tray.release_deferred_update_offer()

    qtbot.waitUntil(lambda: len(presented) == 1, timeout=2000)
    assert "نسخه جدید" in presented[0].message_label.text()
    assert tray._deferred_update_offer is None


def test_a_manual_round_is_not_held_by_the_tutorial(tray, monkeypatch):
    """The user pressed «بررسی بروزرسانی» themselves; that answer is theirs to
    see at once, tutorial or not."""
    tray._round_was_manual = True
    tray.tutorial_window = _VisibleTutorial()
    presented = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered",
                        lambda self, *a, **k: presented.append(self) or 0)

    tray._show_update_popup("9.9.9", "http://x", "")

    assert len(presented) == 1
    assert tray._deferred_update_offer is None


def test_download_update_wires_dialog_and_installer(tray, monkeypatch):
    """The dialog cancel signal must be wired to cancel_download and the
    download must target the asset's own release name (the offer URL's
    basename) - a reused copy is the file the release shipped, never a
    renamed stand-in."""
    canceled_slots = []
    hide_slots = []

    class FakeDialog:
        def __init__(self, version, parent=None, screen=None):
            self.version = version
            self.screen = screen
            self.shown = False
            self.dismissed = False
            self.size = (340, 120)  # what adjustSize() would measure on the card
            # The tray-owned card sizes itself (adjustSize) then centers on the
            # screen before show - no parent, no active-window placement.
            self.geometry_calls = []
            self.canceled = type("Signal", (), {
                "connect": staticmethod(lambda slot: canceled_slots.append(slot))})()
            self.hide_requested = type("Signal", (), {
                "connect": staticmethod(lambda slot: hide_slots.append(slot))})()

        def adjustSize(self):
            self.geometry_calls.append("adjustSize")

        def width(self):
            return self.size[0]

        def height(self):
            return self.size[1]

        def move(self, x, y):
            self.geometry_calls.append("move")
            self.last_move = (x, y)

        def show(self):
            self.shown = True
            # Recorded so an edit cannot slide show() past the centering move.
            self.geometry_calls.append("show")

        def dismiss(self):
            self.dismissed = True

        def deleteLater(self):
            self.deleted = True

    monkeypatch.setattr(controller_module, "DownloadUpdateDialog", FakeDialog)
    fake_geo = QRect(2000, 0, 1920, 1040)
    fake_screen = _FakeScreen(fake_geo)
    screen_calls = []

    def _counted_screen():
        screen_calls.append(1)
        return fake_screen

    monkeypatch.setattr(tray, "_tray_screen", _counted_screen)
    download_calls = []
    monkeypatch.setattr(tray.update_checker, "download_update",
                        lambda url, dest, sha, ver:
                        download_calls.append((url, dest, sha, ver)) or True)

    tray._download_update("1.4.1", "http://x/ShamsiTraySetup-1.4.1.exe", "sha")

    assert len(download_calls) == 1
    url, dest, sha, ver = download_calls[0]
    assert ver == "1.4.1"
    assert dest.name == "ShamsiTraySetup-1.4.1.exe"
    # The payload belongs where Windows already sweeps: the machine's temp
    # dir, never the user's own Downloads.
    assert dest == controller_module.update_download_path(
        "http://x/ShamsiTraySetup-1.4.1.exe")
    assert dest.parent != APP_CONFIG.USER_DATA_DIR
    assert canceled_slots == [tray.update_checker.cancel_download]
    # A collapse is a different act from a cancel: Esc and «ادامه در پسزمینه»
    # hide the card, they never abort the transfer behind it.
    assert hide_slots == [tray._collapse_download_dialog]
    # size-truth first: adjustSize, then centered on the tray's screen, shown last.
    assert tray._download_dialog.geometry_calls == ["adjustSize", "move", "show"]
    assert tray._download_dialog.last_move == (fake_geo.center().x() - 340 // 2,
                                               fake_geo.center().y() - 120 // 2)
    assert tray._download_dialog is not None  # dialog kept for progress updates
    # The card received the tray's screen so it can narrow itself to it -
    # and one round makes one screen decision, so narrowing and centering
    # can never disagree about which work area they serve.
    assert screen_calls == [1]
    assert tray._download_dialog.screen == fake_screen
    card = tray._download_dialog
    tray._close_download_dialog()
    assert tray._download_dialog is None
    assert card.deleted  # the closed card's widgets are released at its end


def test_download_progress_forwards_to_dialog(tray):
    class FakeDialog:
        def __init__(self):
            self.updates = []

        def set_progress(self, received, total):
            self.updates.append((received, total))

    tray._download_dialog = FakeDialog()
    tray._on_download_progress(25, 100)
    assert tray._download_dialog.updates == [(25, 100)]


# --- collapsing a running download into the tray corner ----------------------------


def _start_a_running_download(tray, monkeypatch, geometry=QRect(0, 0, 1920, 1040)):
    """Wire the real card the way a tray flow does, with no network behind it."""
    fake_screen = _FakeScreen(geometry)
    monkeypatch.setattr(tray, "_tray_screen", lambda: fake_screen)
    monkeypatch.setattr(tray.update_checker, "download_update", lambda *a: True)
    tray._download_update("1.4.1", "http://x/ShamsiTraySetup-1.4.1.exe", "sha")
    return tray._download_dialog, fake_screen


def test_esc_collapses_a_running_download_into_the_tray_corner(tray, monkeypatch):
    """Esc gets the card out of the way without killing the transfer.

    The card is hidden, a compact bubble appears at the work area's
    bottom-right, and the bubble already says how far the transfer got - the
    collapse lands mid-download, not at zero.
    """
    dialog, screen = _start_a_running_download(tray, monkeypatch)
    work = screen.availableGeometry()
    tray._on_download_progress(30, 100)

    QTest.keyClick(dialog, Qt.Key.Key_Escape)

    assert not dialog.isVisible()
    assert tray._download_dialog is dialog  # hidden, not closed
    bubble = tray._download_bubble
    assert bubble is not None and bubble.isVisible()
    assert bubble.percent_label.text() == "۳۰٪"
    assert bubble.size_label.text().endswith("مگابایت")
    # The tray's own corner of that screen, with the card's air from the edge.
    assert bubble.x() == work.right() - bubble.width() - \
        controller_module.DOWNLOAD_BUBBLE_EDGE_GAP_PX
    assert bubble.y() == work.bottom() - bubble.height() - \
        controller_module.DOWNLOAD_BUBBLE_EDGE_GAP_PX
    tray._close_download_dialog()


def test_the_collapse_button_is_the_same_collapse(tray, monkeypatch):
    """«ادامه در پسزمینه» is the visible half of the Esc path."""
    dialog, _screen = _start_a_running_download(tray, monkeypatch)
    tray._on_download_progress(10, 100)

    dialog.hide_button.click()

    assert not dialog.isVisible()
    assert tray._download_bubble is not None and tray._download_bubble.isVisible()
    tray._close_download_dialog()


def test_the_bubble_is_the_way_back_to_the_card(tray, monkeypatch):
    """A click on the bubble restores the card with its progress intact."""
    dialog, _screen = _start_a_running_download(tray, monkeypatch)
    tray._on_download_progress(45, 100)
    QTest.keyClick(dialog, Qt.Key.Key_Escape)

    tray._download_bubble.clicked.emit()

    assert dialog.isVisible()
    assert not tray._download_bubble.isVisible()
    # The card kept streaming while collapsed: it still shows where it got to.
    assert dialog.progress.value() == 45
    tray._close_download_dialog()


def test_a_collapsed_download_still_shows_its_progress(tray, monkeypatch):
    """The bubble is not a static badge: it follows the transfer."""
    dialog, _screen = _start_a_running_download(tray, monkeypatch)
    tray._on_download_progress(0, 100)
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    bubble = tray._download_bubble
    assert bubble.percent_label.text() == "۰٪"

    tray._on_download_progress(62, 100)

    assert bubble.percent_label.text() == "۶۲٪"
    tray._close_download_dialog()


def test_completion_closes_the_bubble_and_goes_straight_to_the_apply_ask(
        tray, monkeypatch):
    """A transfer that finishes while collapsed owes the user the ask, not a
    stray bubble over a download that is already over."""
    asked = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: asked.append(a) or False))
    dialog, _screen = _start_a_running_download(tray, monkeypatch)
    QTest.keyClick(dialog, Qt.Key.Key_Escape)

    tray._on_update_downloaded(r"C:\Temp\ShamsiTraySetup-1.4.1.exe", "1.4.1")

    assert tray._download_bubble is None
    assert not dialog.isVisible()
    assert len(asked) == 1


def test_a_failure_closes_the_bubble_before_its_retry_notice(tray, monkeypatch):
    """The failure path offers the three-way retry card; a bubble left behind
    would point at a card that is already gone."""
    monkeypatch.setattr(controller_module.ConfirmDialog, "choose",
                        staticmethod(lambda *a, **k: "باشه"))
    dialog, _screen = _start_a_running_download(tray, monkeypatch)
    QTest.keyClick(dialog, Qt.Key.Key_Escape)

    tray._on_download_failed("timeout")

    assert tray._download_bubble is None
    assert not dialog.isVisible()
    assert tray._download_dialog is None


def test_a_synchronous_failure_retry_keeps_the_new_card(tray, monkeypatch):
    """download_update can fail before it returns False; the retry the user
    picks inside the failure notice owns a fresh card, and the outer call's
    cleanup must not close that card behind the download it started."""
    fake_screen = _FakeScreen(QRect(0, 0, 1920, 1040))
    monkeypatch.setattr(tray, "_tray_screen", lambda: fake_screen)
    calls = []

    def download_update(*args):
        calls.append(args)
        if len(calls) == 1:
            tray.update_checker.download_failed.emit("disk full")
            return False
        return True

    monkeypatch.setattr(tray.update_checker, "download_update", download_update)
    monkeypatch.setattr(controller_module.ConfirmDialog, "choose",
                        staticmethod(lambda *a, **k: "دوباره تلاش کن"))
    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered",
                        lambda *a, **k: 0)

    tray._download_update("1.4.1", "http://x/ShamsiTraySetup-1.4.1.exe", "sha")

    assert len(calls) == 2
    retry_dialog = tray._download_dialog
    assert retry_dialog is not None and retry_dialog.isVisible()
    tray._close_download_dialog()


@pytest.mark.parametrize("trigger", ["esc", "background"])
def test_a_collapse_with_no_screen_keeps_the_card_up(tray, monkeypatch, trigger):
    """Never hide the card without the bubble: a download the user cannot see
    is a download they cannot stop. Both real collapse inputs must leave the
    card visible when the controller cannot place a bubble."""
    dialog, _screen = _start_a_running_download(tray, monkeypatch)
    monkeypatch.setattr(tray, "_tray_screen", lambda: None)

    if trigger == "esc":
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    else:
        dialog.hide_button.click()

    assert dialog.isVisible()
    assert tray._download_bubble is None
    tray._close_download_dialog()


def test_a_second_collapse_is_a_no_op(tray, monkeypatch):
    """A collapse on an already-collapsed download must not disturb the
    bubble it left (or the transfer behind it)."""
    dialog, _screen = _start_a_running_download(tray, monkeypatch)
    tray._on_download_progress(70, 100)
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    bubble = tray._download_bubble

    tray._collapse_download_dialog()

    assert not dialog.isVisible()
    assert tray._download_bubble is bubble and bubble.isVisible()
    assert bubble.percent_label.text() == "۷۰٪"
    tray._close_download_dialog()


def test_update_downloaded_runs_installer_on_confirm(tray, monkeypatch):
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: True))
    opened = []
    monkeypatch.setattr(controller_module.QDesktopServices, "openUrl",
                        staticmethod(lambda url: opened.append(url)))
    tray._download_dialog = None
    tray._on_update_downloaded("/tmp/ShamsiTraySetup-9.9.9.exe", "9.9.9")
    assert len(opened) == 1
    assert opened[0].toString().endswith("ShamsiTraySetup-9.9.9.exe")
    assert tray._download_dialog is None


def test_the_installer_is_remembered_for_the_boot_that_proves_it_ran(
        tray, monkeypatch):
    """The setup file is written to the record BEFORE the run ask, so the
    first boot already running that version deletes it - including the case
    where the user declines now and runs the setup from Explorer later."""
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: False))
    tray._on_update_downloaded(r"C:\Temp\ShamsiTraySetup-9.9.9.exe", "9.9.9")

    assert tray.settings.value(
        APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY) == \
        r"C:\Temp\ShamsiTraySetup-9.9.9.exe"
    assert tray.settings.value(
        APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY) == "9.9.9"


def test_a_portable_apply_records_no_installer(tray, monkeypatch):
    """The portable path's payload is the updater's to remove; the installed
    flavor's record must never be written for it."""
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: False))
    tray._on_update_downloaded(r"C:\Temp\ShamsiTrayPortable-9.9.9.zip",
                               "9.9.9")

    assert not tray.settings.value(
        APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not tray.settings.value(
        APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


def test_update_downloaded_deferred_on_decline(tray, monkeypatch):
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: False))
    opened = []
    monkeypatch.setattr(controller_module.QDesktopServices, "openUrl",
                        staticmethod(lambda url: opened.append(url)))
    tray._on_update_downloaded("/tmp/installer.exe", "9.9.9")
    assert opened == []  # installer NOT launched without consent


# --- portable flavor: the downloaded zip stages through the updater --------------


def test_update_downloaded_portable_stages_and_quits_after_launch(
        tray, monkeypatch):
    """The portable fork renames the file to its identity: quit is the LAST
    step, after stage_and_launch returned - i.e. only once the OS accepted
    the updater launch. The order here is the whole safety property."""
    order = []
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: True))
    monkeypatch.setattr(controller_module.portable_update,
                        "stage_and_launch",
                        lambda app_dir, zip_path, version, sha256, from_version: order.append(
                            ("stage", str(app_dir), str(zip_path), version,
                             sha256, from_version)))
    monkeypatch.setattr(controller_module.QApplication, "quit",
                        staticmethod(lambda: order.append("quit")))
    tray._on_update_downloaded(
        r"C:\Downloads\ShamsiTrayPortable-9.9.9.zip", "9.9.9", "ab" * 32)

    # The note the update confirmation is built from needs BOTH ends: the
    # running version is what tells the next boot the swap ran.
    assert order == [("stage", r"D:\ShamsiTrayPortable",
                      r"C:\Downloads\ShamsiTrayPortable-9.9.9.zip", "9.9.9.0",
                      "ab" * 32, APP_CONFIG.APP_VERSION),
                     "quit"]


def test_update_downloaded_portable_keeps_release_label_for_ask(
        tray, monkeypatch):
    """The user sees the release label; staging gets the numeric bundle target."""
    asked, staged = [], []
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    monkeypatch.setattr(
        controller_module.ConfirmDialog, "ask",
        staticmethod(lambda *a, **k: asked.append(a) or True))
    monkeypatch.setattr(
        controller_module.portable_update, "stage_and_launch",
        lambda app_dir, zip_path, version, sha256, from_version: staged.append(version))
    monkeypatch.setattr(controller_module.QApplication, "quit",
                        staticmethod(lambda: None))

    tray._on_update_downloaded(r"C:\Downloads\bundle.zip", "1.4.2")

    assert "1.4.2" in asked[0][2]
    assert staged == ["1.4.2.0"]


def test_update_downloaded_portable_derives_numeric_target_from_suffixed_label(
        tray, monkeypatch):
    """A stable release with a suffix still applies: the prompt shows the
    release label and staging receives its numeric base's version resource."""
    asked, staged = [], []
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    monkeypatch.setattr(
        controller_module.ConfirmDialog, "ask",
        staticmethod(lambda *a, **k: asked.append(a) or True))
    monkeypatch.setattr(
        controller_module.portable_update, "stage_and_launch",
        lambda app_dir, zip_path, version, sha256, from_version: staged.append(version))
    monkeypatch.setattr(controller_module.QApplication, "quit",
                        staticmethod(lambda: None))

    tray._on_update_downloaded(r"C:\Downloads\bundle.zip", "v1.4.2-hotfix")

    assert "v1.4.2-hotfix" in asked[0][2]
    assert staged == ["1.4.2.0"]


def test_update_downloaded_portable_refuses_a_non_numeric_target(
        tray, monkeypatch):
    """A label with no numeric base has no version resource target: staging
    would make the updater refuse after the tray quit, so refuse here."""
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    monkeypatch.setattr(
        controller_module.ConfirmDialog, "ask",
        staticmethod(lambda *a, **k: pytest.fail("must not ask")))
    monkeypatch.setattr(
        controller_module.portable_update, "stage_and_launch",
        lambda *a, **k: pytest.fail("must not stage"))
    notices = []
    monkeypatch.setattr(
        controller_module.ConfirmDialog, "notify",
        staticmethod(lambda parent, title, msg, detail='', **k:
                     notices.append((msg, detail, k))))
    quits = []
    monkeypatch.setattr(controller_module.QApplication, "quit",
                        staticmethod(lambda: quits.append(True)))

    tray._on_update_downloaded(r"C:\Downloads\bundle.zip", "nightly")

    assert len(notices) == 1
    msg, detail, kwargs = notices[0]
    assert msg == "بروزرسانی اعمال نشد."
    assert "nightly" in detail
    assert kwargs.get("danger") is True
    assert quits == []


def test_update_downloaded_portable_refuses_components_above_16_bits(
        tray, monkeypatch):
    """A target with any component above 65535 can never match a Windows
    VERSIONINFO resource; refuse before asking/staging/quit."""
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    monkeypatch.setattr(
        controller_module.ConfirmDialog, "ask",
        staticmethod(lambda *a, **k: pytest.fail("must not ask")))
    monkeypatch.setattr(
        controller_module.portable_update, "stage_and_launch",
        lambda *a, **k: pytest.fail("must not stage"))
    notices = []
    monkeypatch.setattr(
        controller_module.ConfirmDialog, "notify",
        staticmethod(lambda parent, title, msg, detail='', **k:
                     notices.append((msg, detail, k))))
    quits = []
    monkeypatch.setattr(controller_module.QApplication, "quit",
                        staticmethod(lambda: quits.append(True)))

    tray._on_update_downloaded(r"C:\Downloads\bundle.zip", "1.65536.0")

    assert len(notices) == 1
    msg, detail, kwargs = notices[0]
    assert msg == "بروزرسانی اعمال نشد."
    assert "1.65536.0" in detail
    assert kwargs.get("danger") is True
    assert quits == []


def test_update_downloaded_portable_decline_never_stages(tray, monkeypatch):
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: False))

    def must_not_stage(*a, **k):
        raise AssertionError("a declined apply must never stage anything")

    monkeypatch.setattr(controller_module.portable_update, "stage_and_launch",
                        must_not_stage)
    quits = []
    monkeypatch.setattr(controller_module.QApplication, "quit",
                        staticmethod(lambda: quits.append(True)))
    tray._on_update_downloaded(
        r"C:\Downloads\ShamsiTrayPortable-9.9.9.zip", "9.9.9")

    assert quits == []


def test_update_downloaded_portable_failure_notifies_and_stays(
        tray, monkeypatch):
    """A refused staging never kills the app: the themed notice carries the
    reason and quit is never reached. The user hears the module's Persian
    sentence; the technical fact (paths, errno text) stays in the log."""
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: True))
    user_message = "پوشه موقت سیستم پیدا نشد. بروزرسانی آغاز نشد."
    technical = "temp updater copy could not be staged (locked file)"
    refusal = controller_module.portable_update.PortableApplyError(
        user_message, technical)
    assert str(refusal) == technical
    monkeypatch.setattr(
        controller_module.portable_update, "stage_and_launch",
        lambda *a, **k: (_ for _ in ()).throw(refusal))

    notices = []
    monkeypatch.setattr(
        controller_module.ConfirmDialog, "notify",
        staticmethod(
            lambda parent, title, msg, detail='', **k:
            notices.append((title, msg, detail, k))))

    quits = []
    monkeypatch.setattr(controller_module.QApplication, "quit",
                        staticmethod(lambda: quits.append(True)))
    tray._on_update_downloaded(
        r"C:\Downloads\ShamsiTrayPortable-9.9.9.zip", "9.9.9")

    assert len(notices) == 1
    title, msg, detail, kwargs = notices[0]
    assert msg == "بروزرسانی اعمال نشد."
    assert detail == user_message
    assert "locked file" not in detail
    assert kwargs.get("danger") is True
    assert kwargs.get("key") == controller_module.PORTABLE_APPLY_NOTICE_KEY
    assert quits == []


def test_download_failed_canceled_is_quiet(tray, monkeypatch):
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: pytest.fail("must not notify")))
    opened = []
    monkeypatch.setattr(controller_module.QDesktopServices, "openUrl",
                        staticmethod(lambda url: opened.append(url)))
    tray._on_download_failed("canceled")
    assert opened == []


def test_download_failed_offers_a_retry_and_the_releases_page(tray, monkeypatch):
    """UPD-8: the failure card offers what the transfer actually needs.

    Retrying the same release and reaching the releases page are the user's
    presses; nothing opens on its own - a checksum mismatch deserves their
    attention, not a browser window quietly opening."""
    chosen = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "choose",
                        staticmethod(lambda *a, **k: chosen.append((a, k))))
    opened = []
    monkeypatch.setattr(controller_module.QDesktopServices, "openUrl",
                        staticmethod(lambda url: opened.append(url)))
    tray._on_download_failed("network exploded")

    assert len(chosen) == 1
    _args, kwargs = chosen[0]
    captions = [caption for caption, _kind in kwargs["actions"]]
    assert captions[:2] == ["دوباره تلاش کن", "صفحه Releases"]
    assert opened == []  # the release page is never auto-opened


def test_the_failure_card_retry_reruns_the_same_release(tray, monkeypatch):
    """The retry asks no question the round already answered: the parked
    request is the version, URL and digest the failed attempt carried."""
    digest = "a" * 64
    monkeypatch.setattr(controller_module.ConfirmDialog, "choose",
                        staticmethod(lambda *a, **k: "دوباره تلاش کن"))
    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered",
                        lambda *a, **k: 0)
    retried = []
    monkeypatch.setattr(tray, "_download_update",
                        lambda *a: retried.append(a))
    tray._update_download_request = ("9.9.9", "http://x/asset.zip", digest)

    tray._on_download_failed("timeout")

    assert retried == [("9.9.9", "http://x/asset.zip", digest)]


def test_the_failure_card_can_open_the_releases_page(tray, monkeypatch):
    monkeypatch.setattr(controller_module.ConfirmDialog, "choose",
                        staticmethod(lambda *a, **k: "صفحه Releases"))
    opened = []
    monkeypatch.setattr(controller_module.QDesktopServices, "openUrl",
                        staticmethod(lambda url: opened.append(url)))

    tray._on_download_failed("timeout")

    assert [url.toString() for url in opened] == [APP_CONFIG.APP_RELEASES_PAGE_URL]


def test_holidays_updated_refreshes_calendar_and_tray(tray, monkeypatch):
    set_calls, _ = _spy(tray.calendar_widget, "set_holidays")
    icon_calls, _ = _spy(tray, "update_tray_icon")
    tray._on_holidays_updated()
    assert len(set_calls) == 1
    assert len(icon_calls) == 1
    assert tray.holidays_cache  # re-resolved from the (seeded) store


def test_holidays_updated_reappear_in_the_open_gallery(tray, qtbot):
    """A holiday store swap re-renders an OPEN gallery's preview the way a
    fresh show starts: the renderer re-reads its stores and the current
    preview re-presents in place (a cold gallery starts a fresh session on
    its next show, so only a visible one is asked)."""
    tray._open_theme_gallery()
    window = tray.theme_gallery_window
    qtbot.addWidget(window)
    renders, _ = _spy(window.calendar_panel.shot_view, "set_render")
    assert len(renders) == 0  # the builder's own render predates the spy
    tray._on_holidays_updated()
    assert len(renders) == 1


def test_store_commit_reappears_in_the_open_gallery(tray, qtbot):
    """An event commit rides the store hook into the open gallery: the panel
    was already painted from the old store, so the settled store must
    re-render it without waiting for another card click."""
    tray._open_theme_gallery()
    window = tray.theme_gallery_window
    qtbot.addWidget(window)
    renders, _ = _spy(window.calendar_panel.shot_view, "set_render")
    tray.add_user_event(jdatetime.date.today(), "یک رویداد گالری")
    assert len(renders) == 1


def _notify_recorder(monkeypatch):
    notified = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: notified.append((a, k))))
    return notified


def _notice(notified):
    """First notify() body: (parent, title, message, **kw)."""
    return notified[0][0][2]


def _drive_round(tray, app_state, holidays_state, manual=True):
    """End one round exactly as the checker does: round_finished, then the
    conclusion signal."""
    tray._manual_update_check = manual
    tray._on_round_finished(app_state, holidays_state)
    tray._on_check_concluded(app_state in (controller_module.APP_STATE_FAILED,
                                           controller_module.APP_STATE_UNAVAILABLE,
                                           controller_module.APP_STATE_LIMITED))


def test_manual_round_current_updated_notifies_holiday_refresh(tray, monkeypatch):
    notified = _notify_recorder(monkeypatch)
    _drive_round(tray, controller_module.APP_STATE_CURRENT,
                 controller_module.HOLIDAYS_STATE_UPDATED)
    assert len(notified) == 1
    assert "فایل تعطیلات به‌روزرسانی شد." in _notice(notified)


def test_manual_round_current_current_reports_both_current(tray, monkeypatch):
    notified = _notify_recorder(monkeypatch)
    _drive_round(tray, controller_module.APP_STATE_CURRENT,
                 controller_module.HOLIDAYS_STATE_CURRENT)
    assert len(notified) == 1
    assert "برنامه و فایل تعطیلات بروز است." in _notice(notified)


def test_manual_round_current_failed_says_holiday_check_failed(tray, monkeypatch):
    """The false "up to date": a failed holiday fetch must not be reported as
    the app AND holiday file being current."""
    notified = _notify_recorder(monkeypatch)
    _drive_round(tray, controller_module.APP_STATE_CURRENT,
                 controller_module.HOLIDAYS_STATE_FAILED)
    assert len(notified) == 1
    assert "بررسی فایل تعطیلات ناموفق بود" in _notice(notified)


def test_manual_round_unavailable_says_download_impossible(tray, monkeypatch):
    notified = _notify_recorder(monkeypatch)
    _drive_round(tray, controller_module.APP_STATE_UNAVAILABLE,
                 controller_module.HOLIDAYS_STATE_CURRENT)
    assert len(notified) == 1
    assert "دانلود امن آن ممکن نیست" in _notice(notified)
    assert notified[0][1].get("danger") is True


def test_manual_round_failed_updated_reports_both_halves(tray, monkeypatch):
    notified = _notify_recorder(monkeypatch)
    _drive_round(tray, controller_module.APP_STATE_FAILED,
                 controller_module.HOLIDAYS_STATE_UPDATED)
    assert len(notified) == 1
    assert "فایل تعطیلات به‌روزرسانی شد، اما بررسی برنامه ناموفق بود." in _notice(notified)


def test_manual_round_failed_failed_names_no_internet_it_does_not_know(tray, monkeypatch):
    """A round with no recorded cause gets the bare sentence: the old text told
    every failure to «اتصال اینترنت را بررسی کنید», which is a claim the app can
    only make when the transport actually reports it."""
    notified = _notify_recorder(monkeypatch)
    monkeypatch.setattr(tray.update_checker, "app_failure_reason", lambda: "")
    _drive_round(tray, controller_module.APP_STATE_FAILED,
                 controller_module.HOLIDAYS_STATE_FAILED)
    assert len(notified) == 1
    assert "بررسی بروزرسانی ناموفق بود." in _notice(notified)
    assert "اینترنت" not in _notice(notified)


@pytest.mark.parametrize("cause, wording", [
    (controller_module.FAILURE_UNREACHABLE, "اتصال به GitHub برقرار نشد."),
    (controller_module.FAILURE_SLOW, "GitHub در زمان مقرر پاسخ نداد."),
    (controller_module.FAILURE_SERVER, "پاسخ GitHub قابل استفاده نبود."),
])
def test_each_failure_cause_keeps_its_own_wording(tray, monkeypatch, cause, wording):
    """Three different facts, three sentences: a slow answer and a refused
    payload have nothing to do with the user's connection."""
    notified = _notify_recorder(monkeypatch)
    monkeypatch.setattr(tray.update_checker, "app_failure_reason", lambda: cause)
    _drive_round(tray, controller_module.APP_STATE_FAILED,
                 controller_module.HOLIDAYS_STATE_FAILED)
    assert len(notified) == 1
    assert wording in _notice(notified)


def test_a_limited_round_reports_the_pause_not_a_failure(tray, monkeypatch):
    """The user's own report: repeated presses ended in «اتصال اینترنت را بررسی
    کنید». A refusal is neither a failure nor a broken connection, and the wait
    the server named is the useful part of the answer."""
    notified = _notify_recorder(monkeypatch)
    monkeypatch.setattr(tray.update_checker, "limit_wait_seconds", lambda: 300)
    _drive_round(tray, controller_module.APP_STATE_LIMITED,
                 controller_module.HOLIDAYS_STATE_CURRENT)
    assert len(notified) == 1
    message = _notice(notified)
    assert "محدود کرده است" in message
    assert "۵ دقیقه دیگر" in message
    assert "ناموفق" not in message
    assert notified[0][1].get("danger") in (None, False)


def test_a_limited_round_still_reports_a_holiday_refresh(tray, monkeypatch):
    notified = _notify_recorder(monkeypatch)
    monkeypatch.setattr(tray.update_checker, "limit_wait_seconds", lambda: 30)
    _drive_round(tray, controller_module.APP_STATE_LIMITED,
                 controller_module.HOLIDAYS_STATE_UPDATED)
    message = _notice(notified)
    assert "به‌زودی" in message          # under a minute: no invented deadline
    assert "فایل تعطیلات به‌روزرسانی شد." in message


def test_the_limited_notice_never_stacks_over_the_update_popup(tray, monkeypatch):
    notified = _notify_recorder(monkeypatch)
    monkeypatch.setattr(tray.update_checker, "limit_wait_seconds", lambda: 300)
    tray._update_popup_pending = True
    _drive_round(tray, controller_module.APP_STATE_LIMITED,
                 controller_module.HOLIDAYS_STATE_CURRENT)
    assert notified == []


def test_a_manual_press_is_never_refused_before_the_round_starts(tray, monkeypatch):
    """The pause governs GitHub's API, not the round.

    The feed is a plain file download that the hourly allowance never touches,
    so a stored pause cannot be a reason to refuse the user's press: the round
    starts, and the pause is honoured at the API fallback instead.
    """
    started = []
    monkeypatch.setattr(tray.update_checker, "check",
                        lambda: started.append(True) or True)
    tray._manual_update_check = False
    tray._check_for_updates(manual=True)
    assert started == [True]
    assert tray._manual_update_check is True   # the round started and reports


def test_a_limited_round_backs_off_to_the_servers_own_reset(tray, monkeypatch):
    """Retrying sooner than the server allows is what turns a pause into a ban:
    the retry is armed at the reset, not at the ordinary ten minutes."""
    tray._manual_update_check = False
    tray._auto_check_retries = 0
    monkeypatch.setattr(tray.update_checker, "is_rate_limited", lambda: True)
    monkeypatch.setattr(tray.update_checker, "limit_wait_seconds", lambda: 1200)
    tray._on_round_finished(controller_module.APP_STATE_LIMITED,
                            controller_module.HOLIDAYS_STATE_CURRENT)
    tray._on_check_concluded(True)
    assert tray._auto_check_retries == 1
    assert tray._auto_check_retry_timer.interval() == 20 * 60 * 1000


def test_a_long_pause_is_retried_at_the_reset_not_the_sessions_horizon(tray, monkeypatch):
    """The session's hourly re-arm is not a reason to sit on a shorter wait: the
    retry goes to the server's own reset, because asking inside the pause is
    what escalates it (and a refused retry costs no request)."""
    tray._manual_update_check = False
    tray._auto_check_retries = 0
    monkeypatch.setattr(tray.update_checker, "is_rate_limited", lambda: True)
    monkeypatch.setattr(tray.update_checker, "limit_wait_seconds", lambda: 5400)
    tray._on_round_finished(controller_module.APP_STATE_LIMITED,
                            controller_module.HOLIDAYS_STATE_CURRENT)
    tray._on_check_concluded(True)
    assert tray._auto_check_retry_timer.interval() == 5400 * 1000


def test_an_absurd_stored_pause_caps_the_timer_instead_of_raising(tray, monkeypatch):
    """The wait comes out of a settings file; QTimer takes a 32-bit interval, so
    a corrupt stamp caps it rather than raising out of a timer arm."""
    tray._manual_update_check = False
    tray._auto_check_retries = 0
    monkeypatch.setattr(tray.update_checker, "is_rate_limited", lambda: True)
    monkeypatch.setattr(tray.update_checker, "limit_wait_seconds",
                        lambda: 2 ** 40)
    tray._on_round_finished(controller_module.APP_STATE_LIMITED,
                            controller_module.HOLIDAYS_STATE_CURRENT)
    tray._on_check_concluded(True)
    assert tray._auto_check_retry_timer.interval() == controller_module.MAX_TIMER_INTERVAL_MS


def test_the_trays_checker_stores_its_pause_in_the_settings(tray):
    """The wiring, not the cache's own logic: the checker the tray builds must
    be the cached one, or a restart forgets the pause GitHub asked for."""
    cache = tray.update_checker._cache
    assert cache is not None
    cache.save_pause(datetime.datetime.now() + datetime.timedelta(seconds=300))
    assert tray.settings.value(APP_CONFIG.UPDATE_RATE_LIMIT_SETTING_KEY, "")


def test_automatic_round_is_silent_whatever_happens(tray, monkeypatch):
    notified = _notify_recorder(monkeypatch)
    for holidays in (controller_module.HOLIDAYS_STATE_UPDATED,
                     controller_module.HOLIDAYS_STATE_CURRENT,
                     controller_module.HOLIDAYS_STATE_FAILED):
        _drive_round(tray, controller_module.APP_STATE_CURRENT, holidays, manual=False)
    assert notified == []


def test_update_found_round_defers_to_the_popup(tray, monkeypatch):
    """The popup itself carries the report - the round must not message twice."""
    notified = _notify_recorder(monkeypatch)
    _drive_round(tray, controller_module.APP_STATE_UPDATE_FOUND,
                 controller_module.HOLIDAYS_STATE_UPDATED)
    assert notified == []


def test_skipped_round_never_messages(tray, monkeypatch):
    """A quiet holidays-only refresh is background traffic: no report, ever."""
    notified = _notify_recorder(monkeypatch)
    _drive_round(tray, controller_module.APP_STATE_SKIPPED,
                 controller_module.HOLIDAYS_STATE_FAILED)
    assert notified == []


def test_manual_press_behind_a_quiet_refresh_is_queued_then_runs(tray, monkeypatch):
    """Pressing «بررسی بروزرسانی» during the holidays-only refresh must not be
    swallowed: the full check starts (and is flagged manual) the moment the
    refresh concludes."""
    monkeypatch.setattr(type(tray.update_checker), "round_kind",
                        property(lambda self: "holidays"))
    monkeypatch.setattr(tray.update_checker, "check", lambda: False)
    tray._manual_update_check = False
    tray._check_for_updates(manual=True)
    assert tray._manual_update_check is False       # never marked manual
    assert tray._queued_full_check_after_holidays is True
    # The busy round is over: the queued press now starts a full round.
    monkeypatch.setattr(type(tray.update_checker), "round_kind",
                        property(lambda self: "full"))
    monkeypatch.setattr(tray.update_checker, "check", lambda: True)
    tray._on_round_finished(controller_module.APP_STATE_SKIPPED,
                            controller_module.HOLIDAYS_STATE_CURRENT)
    assert tray._queued_full_check_after_holidays is False
    assert tray._manual_update_check is True        # the queued press is honoured


def test_press_during_a_full_round_marks_that_round_manual(tray, monkeypatch):
    """The first minute after launch used to be a dead click: the scheduled
    round was running, so the press did nothing and the button looked broken."""
    monkeypatch.setattr(type(tray.update_checker), "round_kind",
                        property(lambda self: "full"))
    monkeypatch.setattr(tray.update_checker, "check", lambda: False)
    tray._manual_update_check = False
    tray._check_for_updates(manual=True)
    assert tray._manual_update_check is True


def test_no_updates_auto_is_silent(tray, monkeypatch):
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: pytest.fail("must not notify")))
    tray._on_no_updates()


def test_check_failed_auto_is_silent(tray, monkeypatch):
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: pytest.fail("must not notify")))
    tray._on_check_failed("network")


def test_manual_check_flag_not_set_when_check_is_noop(tray, monkeypatch):
    """An AUTO call landing on a no-op check() must never flag the in-flight
    round as manual - a silent round would then report like a pressed one."""
    monkeypatch.setattr(tray.update_checker, "check", lambda: False)
    tray._manual_update_check = False
    tray._check_for_updates(manual=False)
    assert tray._manual_update_check is False


# --- quiet holiday retry and round bookkeeping --------------------------------------


def _armed_deferrals(tray):
    """The tray's own deferral timers that are counting down right now.

    The retries ride ``_defer`` (a single-shot CHILD timer parked on the
    tray), so a round that schedules nothing leaves this empty - a static
    ``QTimer.singleShot`` would leave nothing to look at at all."""
    names = ("_auto_check_retry_timer", "_holiday_retry_timer")
    timers = {name: getattr(tray, name, None) for name in names}
    return {name: timer for name, timer in timers.items()
            if timer is not None and timer.isActive()}


def test_round_finished_holiday_failure_schedules_quiet_retry(tray):
    """A failed holiday fetch arms its own quiet retry (holidays only - it
    never re-runs the app check, re-pops the popup or stamps)."""
    tray._manual_update_check = False
    tray._holiday_retries = 0
    tray._on_round_finished(controller_module.APP_STATE_CURRENT,
                            controller_module.HOLIDAYS_STATE_FAILED)
    assert tray._holiday_retries == 1
    quiet = tray._holiday_retry_timer
    assert quiet.parent() is tray
    assert quiet.isSingleShot() and quiet.isActive()
    assert quiet.interval() == HOLIDAY_RETRY_DELAY_MS


def test_holiday_retry_cap_is_respected(tray):
    tray._manual_update_check = False
    tray._holiday_retries = HOLIDAY_RETRY_MAX_ATTEMPTS
    tray._on_round_finished(controller_module.APP_STATE_FAILED,
                            controller_module.HOLIDAYS_STATE_FAILED)
    assert tray._holiday_retries == HOLIDAY_RETRY_MAX_ATTEMPTS
    assert _armed_deferrals(tray) == {}


def test_holiday_retry_not_armed_after_manual_round(tray, monkeypatch):
    """The user already saw the «ناموفق بود» message and can press again; no
    quiet retry runs behind their back."""
    notified = _notify_recorder(monkeypatch)
    tray._manual_update_check = True
    tray._holiday_retries = 0
    tray._on_round_finished(controller_module.APP_STATE_CURRENT,
                            controller_module.HOLIDAYS_STATE_FAILED)
    assert tray._holiday_retries == 0
    assert _armed_deferrals(tray) == {}
    assert len(notified) == 1  # the failure was reported as usual


def test_holiday_retry_success_resets_counter(tray):
    tray._holiday_retries = 2
    tray._on_round_finished(controller_module.APP_STATE_SKIPPED,
                            controller_module.HOLIDAYS_STATE_UPDATED)
    assert tray._holiday_retries == 0


def test_holiday_retry_suppressed_when_auto_check_disabled(tray):
    """The quiet retry is background network traffic - a user who switched
    «بررسی خودکار بروزرسانی» off must not get up to three retries per session
    behind their back."""
    tray.settings.setValue(APP_CONFIG.UPDATE_CHECK_ENABLED_SETTING_KEY, False)
    tray._manual_update_check = False
    tray._holiday_retries = 0
    tray._on_round_finished(controller_module.APP_STATE_SKIPPED,
                            controller_module.HOLIDAYS_STATE_FAILED)
    assert tray._holiday_retries == 0
    assert _armed_deferrals(tray) == {}


def test_retry_holiday_check_dropped_when_auto_check_disabled(tray, monkeypatch):
    """A retry armed BEFORE the toggle changed is dropped when it fires,
    instead of firing background traffic anyway."""
    tray.settings.setValue(APP_CONFIG.UPDATE_CHECK_ENABLED_SETTING_KEY, False)
    calls, _ = _spy(tray.update_checker, "check_holidays")
    tray._retry_holiday_check()
    assert calls == []


def test_retry_holiday_check_starts_a_holidays_only_round(tray):
    calls, _ = _spy(tray.update_checker, "check_holidays")
    tray._retry_holiday_check()
    assert len(calls) == 1


def test_skipped_round_without_queued_manual_starts_nothing(tray):
    """The quiet refresh only releases a queued full check when a manual press
    actually queued one; ordinary retry rounds end without side effects."""
    check_calls, _ = _spy(tray.update_checker, "check")
    tray._on_round_finished(controller_module.APP_STATE_SKIPPED,
                            controller_module.HOLIDAYS_STATE_UPDATED)
    assert check_calls == []


def test_unavailable_round_never_stamps_last_check(tray):
    """An UNAVAILABLE round concludes as failed for bookkeeping: no clean
    «last checked» stamp, so the release is re-checked instead of waiting out
    the 24h gate."""
    tray._auto_check_retries = 0
    _drive_round(tray, controller_module.APP_STATE_UNAVAILABLE,
                 controller_module.HOLIDAYS_STATE_CURRENT, manual=False)
    stamped = tray.settings.value(APP_CONFIG.LAST_UPDATE_CHECK_SETTING_KEY, 0, type=int)
    assert stamped == 0
    assert tray._auto_check_retries == 1  # bounded retry, like a failed round
    assert tray._auto_check_retry_timer.isActive()
    assert tray._auto_check_retry_timer.interval() == AUTO_CHECK_RETRY_DELAY_MS


# --- tray icon rendering --------------------------------------------------------------


def test_update_tray_icon_force_sets_icon_and_tooltip(tray):
    tray.update_tray_icon(force=True)
    assert not tray.icon().isNull()
    tooltip = tray.toolTip()
    assert tooltip  # weekday + date + Persian month line


def test_update_tray_icon_without_force_skips_same_day(tray):
    tray.update_tray_icon(force=True)
    tray.calendar_widget.current_date = jdatetime.date.today()
    icon_calls, _ = _spy(tray, "setIcon")
    tray.update_tray_icon(force=False)
    assert icon_calls == []


def _pin_tray_day(tray, monkeypatch, *, with_event=False, with_holiday=False):
    """Freeze the tray's date to a weekday-fixed day and dress (or strip) its
    events and holidays, so the glyph-color branch under test is the only
    thing the repaint can see. Monday keeps the inline Friday clause inert:
    instead of depending on which weekday the host runs on."""
    today = jdatetime.date(1405, 8, 4)  # 2026-10-26, a Monday
    monkeypatch.setattr(controller_module.jdatetime.date, "today",
                        staticmethod(lambda: today))
    monkeypatch.setattr(controller_module, "events_on_date",
                        (lambda _events, _date: [("k", {"text": "تست"})])
                        if with_event else (lambda _events, _date: []))
    tray.holidays_cache = ({today.year: {(today.month, today.day): ["دست‌ساز"]}}
                           if with_holiday else {})
    return today


def _record_tray_color(monkeypatch):
    """Record the color each tray repaint hands the pixmap helper, while the
    real pixmap is still produced so the icon stays real."""
    calls = []
    real = controller_module.create_tray_pixmap

    def recorder(day_str, color):
        calls.append(color)
        return real(day_str, color)

    monkeypatch.setattr(controller_module, "create_tray_pixmap", recorder)
    return calls


def test_tray_glyph_polarity_follows_the_taskbar_not_the_palette(tray, monkeypatch):
    """The strip below the glyph decides its polarity. A light theme with a
    dark taskbar keeps the white glyph - the old palette-descended rule gave
    it black on the dark strip it cannot read on. This is «خودکار», the
    default pick; the gallery can name another ink instead."""
    _pin_tray_day(tray, monkeypatch)
    colors = _record_tray_color(monkeypatch)

    monkeypatch.setattr(tray.theme_backend, "taskbar_uses_light", lambda: False)
    tray.update_tray_icon(force=True)
    assert colors[-1].lower() == APP_CONFIG.TRAY_ICON_DARK_COLOR.lower()

    APP_CONFIG.set_theme(APP_CONFIG.SYSTEM_LIGHT_THEME)  # palette no longer consulted
    try:
        monkeypatch.setattr(tray.theme_backend, "taskbar_uses_light", lambda: True)
        tray.update_tray_icon(force=True)
        assert colors[-1].lower() == APP_CONFIG.TRAY_ICON_LIGHT_COLOR.lower()
    finally:
        APP_CONFIG.set_theme(APP_CONFIG.Theme.DARK)


def test_tray_glyph_wears_the_ink_the_gallery_picked(tray, monkeypatch):
    """A named ink («سفید»/«سیاه»/«دلخواه») is honoured EXACTLY, even where it
    nearly vanishes - the user named that colour, and the gallery's caution
    line is where the app says it is faint. The derived picks are floored:
    «تم» wears the applied accent nudged until it reads on the strip."""
    from utils.ui_helpers import (NOMINAL_TASKBAR_DARK_GROUND,
                                  TRAY_INK_MIN_CONTRAST, legible_on)

    _pin_tray_day(tray, monkeypatch)
    colors = _record_tray_color(monkeypatch)
    monkeypatch.setattr(tray.theme_backend, "taskbar_uses_light", lambda: False)
    ink_key = APP_CONFIG.TRAY_INK_SETTING_KEY
    custom_key = APP_CONFIG.TRAY_INK_CUSTOM_SETTING_KEY

    tray.settings.setValue(ink_key, "black")
    tray.update_tray_icon(force=True)
    assert colors[-1].lower() == "#000000", "a named ink is never nudged"

    tray.settings.setValue(custom_key, "#FF00AA")
    tray.settings.setValue(ink_key, "custom")
    tray.update_tray_icon(force=True)
    assert colors[-1].lower() == "#ff00aa"

    tray.settings.setValue(ink_key, "theme")
    tray.update_tray_icon(force=True)
    assert colors[-1] == legible_on(APP_CONFIG.current_palette["ACCENT_COLOR"],
                                    NOMINAL_TASKBAR_DARK_GROUND,
                                    TRAY_INK_MIN_CONTRAST)


def test_semantic_tray_days_keep_their_own_ink(tray, monkeypatch):
    """An event or holiday day means something in its colour, so the gallery's
    pick never overrides it: those days keep the palette's ink, floored on the
    strip."""
    from utils.ui_helpers import NOMINAL_TASKBAR_DARK_GROUND, legible_on

    _pin_tray_day(tray, monkeypatch, with_holiday=True)
    colors = _record_tray_color(monkeypatch)
    monkeypatch.setattr(tray.theme_backend, "taskbar_uses_light", lambda: False)
    tray.settings.setValue(APP_CONFIG.TRAY_INK_SETTING_KEY, "black")

    tray.update_tray_icon(force=True)
    assert colors[-1] == legible_on(APP_CONFIG.current_palette["HOLIDAY_COLOR"],
                                    NOMINAL_TASKBAR_DARK_GROUND)


def test_tray_ink_setting_survives_junk(tray):
    """A hand-edited or corrupt pair reads as the default, never raises: an
    unknown choice is «خودکار», and an unusable custom hex is the default
    one."""
    tray.settings.setValue(APP_CONFIG.TRAY_INK_SETTING_KEY, "purple")
    tray.settings.setValue(APP_CONFIG.TRAY_INK_CUSTOM_SETTING_KEY, "not-a-colour")
    assert tray._tray_ink() == ("auto", APP_CONFIG.TRAY_INK_CUSTOM_DEFAULT)
    tray.settings.setValue(APP_CONFIG.TRAY_INK_CUSTOM_SETTING_KEY, None)
    assert tray._tray_ink() == ("auto", APP_CONFIG.TRAY_INK_CUSTOM_DEFAULT)


def test_gallery_ink_pick_is_stored_and_painted_at_once(tray, monkeypatch):
    """The tray icon IS the ink's preview, so the pick is no session: it is
    persisted and repainted the moment it is made, and closing the gallery
    never reverts it. An unknown choice is refused outright."""
    painted = []
    monkeypatch.setattr(tray, "update_tray_icon",
                        lambda *a, **k: painted.append(k.get("force")))
    ink_key = APP_CONFIG.TRAY_INK_SETTING_KEY
    custom_key = APP_CONFIG.TRAY_INK_CUSTOM_SETTING_KEY

    tray._gallery_save_tray_ink("custom", "#ff9800")
    assert tray._tray_ink() == ("custom", "#ff9800")
    assert painted == [True], "the tray was repainted at once"

    tray._gallery_save_tray_ink("purple", "#ff9800")
    assert tray._tray_ink() == ("custom", "#ff9800"), "an unknown choice is refused"
    assert painted == [True]

    tray._gallery_save_tray_ink("white", "not-a-colour")
    assert tray._tray_ink() == ("white", APP_CONFIG.TRAY_INK_CUSTOM_DEFAULT)
    assert tray.settings.value(ink_key) == "white"
    assert tray.settings.value(custom_key) == APP_CONFIG.TRAY_INK_CUSTOM_DEFAULT


@pytest.mark.parametrize("state_kwargs,palette_key", [
    (dict(with_event=True), "ACCENT_COLOR"),
    (dict(with_holiday=True), "HOLIDAY_COLOR"),
], ids=["event ink", "holiday ink"])
def test_tray_borrowed_ink_clears_the_taskbar_ground(
        tray, monkeypatch, state_kwargs, palette_key):
    """Event and holiday days borrow the palette's ink, but the glyph is
    drawn on the TASKBAR: the ink is nudged through legible_on() against the
    nominal ground the verdict named, instead of landing pastel-on-pastel on
    a light strip."""
    from core.app_controller import (NOMINAL_TASKBAR_DARK_GROUND,
                                     NOMINAL_TASKBAR_LIGHT_GROUND)
    from utils.ui_helpers import legible_on

    _pin_tray_day(tray, monkeypatch, **state_kwargs)
    colors = _record_tray_color(monkeypatch)

    monkeypatch.setattr(tray.theme_backend, "taskbar_uses_light", lambda: False)
    tray.update_tray_icon(force=True)
    assert colors[-1] == legible_on(APP_CONFIG.current_palette[palette_key],
                                    NOMINAL_TASKBAR_DARK_GROUND)

    monkeypatch.setattr(tray.theme_backend, "taskbar_uses_light", lambda: True)
    tray.update_tray_icon(force=True)
    assert colors[-1] == legible_on(APP_CONFIG.current_palette[palette_key],
                                    NOMINAL_TASKBAR_LIGHT_GROUND)


def test_tray_repaint_asks_the_backend_for_the_ground(tray, monkeypatch):
    """The tray asks its own backend on every forced repaint, so a live mode
    change is picked up without any extra wiring."""
    from tests.fake_theme import FakeThemeBackend

    _pin_tray_day(tray, monkeypatch)
    monkeypatch.setattr(tray, "theme_backend", FakeThemeBackend())
    tray.update_tray_icon(force=True)
    assert tray.theme_backend.taskbar_reads == 1


def test_tray_date_is_logged_not_blank(tray):
    """jdatetime renders itself as "" under an empty format spec, so the refresh
    used to log «new date: » with nothing after it — once a minute, forever.

    The record is captured on the module logger itself, the way the other
    logging tests in the suite do, instead of filtering every logger's output
    by message text.
    """
    import logging

    messages = []

    class Capture(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    module_logger = logging.getLogger("core.app_controller")
    capture = Capture()
    module_logger.addHandler(capture)
    try:
        tray.update_tray_icon(force=True)
    finally:
        module_logger.removeHandler(capture)

    logged = [m for m in messages if "Updating tray icon for new date" in m]
    assert logged
    assert all(m.rstrip().endswith(str(jdatetime.date.today())) for m in logged)


def test_tray_tooltip_includes_user_event(tray):
    today = jdatetime.date.today()
    tray.add_user_event(today, "doctor appointment", "none", False)
    tray.update_tray_icon(force=True)
    assert "doctor appointment" in tray.toolTip()
    assert "رویداد:" in tray.toolTip()
    # cleanup
    tray.remove_user_event(today)


def test_tray_tooltip_lists_every_event_on_the_day(tray):
    """A one-time and a monthly event on the same date are both listed.

    Only the priority winner used to be shown, so the monthly one looked absent
    even though it was stored and editable."""
    today = jdatetime.date.today()
    # Two adds of DIFFERENT recurrences on one date: they coexist, which is the
    # case the tooltip has to survive.
    tray.add_user_event(today, "doctor appointment", "none", False)
    tray.add_user_event(today, "monthly bill", "monthly", False)
    tray.update_tray_icon(force=True)
    tooltip = tray.toolTip()
    assert "doctor appointment" in tooltip
    assert "monthly bill" in tooltip
    assert "رویدادها:" in tooltip


def test_tray_tooltip_stays_singular_for_one_event(tray):
    """The plural header is for 2+ only; a single event keeps «رویداد:»."""
    today = jdatetime.date.today()
    tray.add_user_event(today, "lunch", "none", False)
    tray.update_tray_icon(force=True)
    tooltip = tray.toolTip()
    assert "رویداد:" in tooltip
    assert "رویدادها:" not in tooltip


def test_tray_tooltip_includes_holiday_reason(tray, monkeypatch):
    """Pick a real holiday date from the cache; the tooltip lists its reasons."""
    holiday_date, reasons = None, None
    for year, entries in tray.holidays_cache.items():
        for (month, day), texts in entries.items():
            if texts:
                holiday_date = jdatetime.date(year, month, day)
                reasons = texts
                break
        if holiday_date:
            break
    assert holiday_date is not None

    real_today = jdatetime.date.today
    monkeypatch.setattr(controller_module.jdatetime.date, "today",
                        staticmethod(lambda: holiday_date))
    try:
        tray.update_tray_icon(force=True)
    finally:
        monkeypatch.setattr(controller_module.jdatetime.date, "today",
                            staticmethod(real_today))
    tooltip = tray.toolTip()
    assert "تعطیلی:" in tooltip
    assert reasons[0] in tooltip


def test_tray_tooltip_plain_day_has_no_sections(tray, monkeypatch):
    """A day with no event/holiday/friday must not carry special sections."""
    plain = None
    for day in range(1, 28):
        candidate = jdatetime.date(1405, 7, day)
        matched_holiday = tray.holidays_cache.get(1405, {}).get((7, day))
        if not matched_holiday and candidate.weekday() != 6:
            plain = candidate
            break
    assert plain is not None
    real_today = jdatetime.date.today
    monkeypatch.setattr(controller_module.jdatetime.date, "today",
                        staticmethod(lambda: plain))
    try:
        tray.update_tray_icon(force=True)
    finally:
        monkeypatch.setattr(controller_module.jdatetime.date, "today",
                            staticmethod(real_today))
    tooltip = tray.toolTip()
    assert "تعطیلی:" not in tooltip
    assert "رویداد:" not in tooltip


# --- timers & system events ------------------------------------------------------------


def test_midnight_timer_scheduled_and_rescheduled(tray):
    tray.schedule_next_midnight_check()
    timer = tray._midnight_timer
    assert timer.isActive()
    assert timer.isSingleShot()
    tray.schedule_next_midnight_check()
    assert tray._midnight_timer is timer  # re-aimed, never replaced
    assert timer.isActive()


def test_midnight_trigger_refreshes_everything(tray):
    go_calls, _ = _spy(tray.calendar_widget, "go_to_today")
    icon_calls, _ = _spy(tray, "update_tray_icon")
    tray._on_midnight_timer_triggered()
    assert len(go_calls) == 1
    assert len(icon_calls) == 1
    assert tray._midnight_timer.isActive()  # next midnight scheduled


def test_midnight_trigger_refreshes_the_manager(tray):
    """R2: the manager's expired/spent verdicts were decided against the
    previous day, so midnight asks an open manager to rebuild its rows even
    when the cleanup above found nothing to remove."""
    calls, _ = _spy(tray, "_refresh_event_manager")
    tray._on_midnight_timer_triggered()
    assert len(calls) == 1


def test_system_time_change_refreshes_and_reschedules(tray):
    go_calls, _ = _spy(tray.calendar_widget, "go_to_today")
    icon_calls, _ = _spy(tray, "update_tray_icon")
    tray._handle_system_time_change()
    assert len(go_calls) == 1
    assert len(icon_calls) == 1
    assert tray._midnight_timer.isActive()


def test_system_time_change_refreshes_the_open_manager(tray):
    """A jumped clock moves the manager's day verdicts (the countdown and
    the expired/spent greying) even when no reminder changed, so the
    coalesced refresh rebuilds its rows beside the calendar and tray."""
    calls, _ = _spy(tray, "_refresh_event_manager")
    tray._handle_system_time_change()
    assert len(calls) == 1


def test_minute_timer_exists(tray):
    """A single shot aimed at the next wall-clock minute, not a 60 s interval:
    the interval counted from launch and left a reminder up to a minute late
    (the alignment itself is pinned in test_clock)."""
    assert tray.minute_timer.isActive()
    assert tray.minute_timer.isSingleShot()
    assert tray.minute_timer.remainingTime() <= 60 * 1000 + 250


# --- theme & startup settings -----------------------------------------------------------


def test_theme_follows_system_when_no_preference_saved(tray, monkeypatch):
    monkeypatch.setattr(controller_module.sys, "platform", "win32")
    monkeypatch.setattr(tray.theme_backend, "theme",
                        lambda: APP_CONFIG.SYSTEM_LIGHT_THEME, raising=True)
    applied = []
    monkeypatch.setattr(tray, "_apply_theme", lambda: applied.append(1))
    tray.current_theme = APP_CONFIG.Theme.DARK
    # Fresh boot: no Appearance/ThemeChoice saved yet.
    assert not tray.settings.contains(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY)

    tray._handle_system_theme_change()

    assert tray.current_theme == APP_CONFIG.SYSTEM_LIGHT_THEME
    assert applied == [1]


def test_theme_follow_ignores_saved_user_choice(tray, monkeypatch):
    monkeypatch.setattr(controller_module.sys, "platform", "win32")
    monkeypatch.setattr(tray.theme_backend, "theme",
                        lambda: APP_CONFIG.SYSTEM_LIGHT_THEME, raising=True)
    applied = []
    monkeypatch.setattr(tray, "_apply_theme", lambda: applied.append(1))
    tray.current_theme = APP_CONFIG.Theme.DARK
    tray.settings.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY, APP_CONFIG.Theme.DARK)

    tray._handle_system_theme_change()

    assert tray.current_theme == APP_CONFIG.Theme.DARK
    assert applied == []


def test_theme_follow_ignores_same_theme(tray, monkeypatch):
    monkeypatch.setattr(controller_module.sys, "platform", "win32")
    monkeypatch.setattr(tray.theme_backend, "theme",
                        lambda: APP_CONFIG.Theme.DARK, raising=True)
    applied = []
    monkeypatch.setattr(tray, "_apply_theme", lambda: applied.append(1))
    tray.current_theme = APP_CONFIG.Theme.DARK
    tray.settings._data.pop(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY, None)

    tray._handle_system_theme_change()

    assert applied == []


def test_setting_change_debounces_only_the_theme_broadcast(tray, monkeypatch):
    started = []
    monkeypatch.setattr(tray._theme_change_timer, "start",
                        lambda ms: started.append(ms), raising=True)
    tray._on_system_setting_change("Environment")
    assert started == []
    tray._on_system_setting_change("ImmersiveColorSet")
    assert started == [TIME_CHANGE_COALESCE_MS]


def test_explicit_system_choice_still_follows_windows(tray, monkeypatch):
    """An explicit «هماهنگ با سیستم» value keeps following Windows - only a
    pinned theme choice stops the broadcast from applying."""
    monkeypatch.setattr(controller_module.sys, "platform", "win32")
    monkeypatch.setattr(tray.theme_backend, "theme",
                        lambda: APP_CONFIG.SYSTEM_LIGHT_THEME, raising=True)
    applied = []
    monkeypatch.setattr(tray, "_apply_theme", lambda: applied.append(1))
    tray.current_theme = APP_CONFIG.Theme.DARK
    tray.settings.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY, APP_CONFIG.Theme.SYSTEM)

    tray._handle_system_theme_change()

    assert tray.current_theme == APP_CONFIG.SYSTEM_LIGHT_THEME
    assert applied == [1]


def test_gallery_cancel_reverts_onto_the_flipped_windows_verdict(tray, monkeypatch):
    """A session anchored on «هماهنگ با سیستم» reverts onto the WINDOWS verdict
    itself, not the key it resolved to when the gallery opened: a Windows flip
    while the gallery was up lands the app on the flip (the captured key stays
    yesterday's answer forever)."""
    from tests.fake_theme import FakeThemeBackend

    tray.theme_backend = FakeThemeBackend(APP_CONFIG.SYSTEM_LIGHT_THEME)
    tray.settings.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY,
                           APP_CONFIG.Theme.SYSTEM)
    tray._load_settings()
    assert tray.current_theme == APP_CONFIG.SYSTEM_LIGHT_THEME
    tray._open_theme_gallery()
    window = tray.theme_gallery_window
    assert window.isVisible()
    # Windows flips dark while the user browses the gallery.
    tray.theme_backend.value = APP_CONFIG.Theme.DARK
    applied = []
    monkeypatch.setattr(tray, "_apply_theme", lambda: applied.append(1))
    window.close()  # closeEvent -> on_cancel(anchor) -> _gallery_restore_theme

    assert tray.current_theme == APP_CONFIG.Theme.DARK, (
        "a system anchor reverts onto the flip, not the captured light key")
    assert applied == [1]


def test_theme_change_repaints_the_glyph_even_when_the_choice_is_pinned(tray, monkeypatch):
    """A light/dark broadcast repaints the tray icon before the follow gates:
    the glyph's ground is the taskbar strip (the shell mode), which moves on
    the same broadcast even when a pinned theme choice stops the app theme
    from following it."""
    from tests.fake_theme import FakeThemeBackend

    monkeypatch.setattr(controller_module.sys, "platform", "win32")
    backend = FakeThemeBackend(value=APP_CONFIG.Theme.DARK)
    backend.taskbar_light = True
    monkeypatch.setattr(tray, "theme_backend", backend)
    tray.current_theme = APP_CONFIG.Theme.DARK
    tray.settings.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY,
                           APP_CONFIG.Theme.DARK)
    applied = []
    monkeypatch.setattr(tray, "_apply_theme", lambda: applied.append(1))
    backend.reset()  # forget the boot's own reads; count only this handler's

    tray._handle_system_theme_change()

    assert backend.taskbar_reads == 1  # the repaint judged the flipped strip
    assert applied == []


def test_theme_change_repaints_the_glyph_when_the_verdict_is_unchanged(tray, monkeypatch):
    """The follow gate only argues about the app verdict; a taskbar-mode
    (shell-mode) switch that leaves it unchanged must still repaint the tray
    glyph instead of being skipped by that early-out."""
    monkeypatch.setattr(controller_module.sys, "platform", "win32")
    monkeypatch.setattr(tray.theme_backend, "theme",
                        lambda: APP_CONFIG.Theme.DARK, raising=True)
    tray.current_theme = APP_CONFIG.Theme.DARK
    tray.settings._data.pop(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY, None)
    paints = []
    monkeypatch.setattr(tray, "update_tray_icon",
                        lambda *, force=True: paints.append(force), raising=True)
    applied = []
    monkeypatch.setattr(tray, "_apply_theme", lambda: applied.append(1))

    tray._handle_system_theme_change()

    assert paints == [True]
    assert applied == []


def test_saved_theme_preference_wins_over_cycle_detection(tray):
    """A user pinned by the gallery keeps the pin on boot."""
    tray.settings.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY, APP_CONFIG.Theme.DARK)
    assert tray._theme_choice() == APP_CONFIG.Theme.DARK


def test_unknown_saved_theme_value_falls_back_to_system(tray):
    tray.settings.setValue(APP_CONFIG.CURRENT_THEME_CHOICE_SETTING_KEY, "sepia")
    assert tray._theme_choice() == APP_CONFIG.Theme.SYSTEM


def test_toggle_open_at_boot_persists_setting(tray, fake_startup_registry, monkeypatch):
    """Enabling writes the Run entry and only then persists the preference."""
    _patch_windows(monkeypatch)
    tray.settings.setValue(APP_CONFIG.AUTO_START_SETTING_KEY, False)
    tray.is_open_at_login = False
    fake_startup_registry.reset()  # the boot's first-run write is not under test

    tray._toggle_open_at_boot(True)

    assert tray.is_open_at_login is True
    assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, False, type=bool) is True
    assert fake_startup_registry.writes == [controller_module._startup_executable_value()]
    assert fake_startup_registry.entry_exists is True


def test_toggle_open_at_boot_failure_keeps_setting(tray, fake_startup_registry, monkeypatch):
    """WIN-2: a failed registry write must not flip the application setting."""
    _patch_windows(monkeypatch)
    # Explicit preconditions: booting the tray persists the first-run autostart
    # default whenever the temp settings file starts empty, so neither the stored
    # preference nor the Run entry is guaranteed to be empty by the time the test
    # runs. This test is about what the TOGGLE writes, not what the boot left.
    tray.settings.setValue(APP_CONFIG.AUTO_START_SETTING_KEY, False)
    tray.is_open_at_login = False
    fake_startup_registry.value = None
    fake_startup_registry.reset()
    fake_startup_registry.fail_writes = True

    tray._toggle_open_at_boot(True)

    assert tray.is_open_at_login is False
    assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, False, type=bool) is False
    assert fake_startup_registry.entry_exists is False


def test_toggle_open_at_boot_delete_failure_keeps_setting_on(tray, fake_startup_registry, monkeypatch):
    """A failed delete must leave the preference ON, so the checkbox never claims
    a startup state that Windows does not actually have."""
    _patch_windows(monkeypatch)
    fake_startup_registry.value = controller_module._startup_executable_value()
    fake_startup_registry.reset()
    tray.settings.setValue(APP_CONFIG.AUTO_START_SETTING_KEY, True)
    tray.is_open_at_login = True
    fake_startup_registry.fail_deletes = True

    tray._toggle_open_at_boot(False)

    assert tray.is_open_at_login is True
    assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, False, type=bool) is True
    assert fake_startup_registry.entry_exists is True


def test_startup_registry_skipped_off_windows(tray, fake_startup_registry, monkeypatch):
    """The platform guard must short-circuit before any registry access.

    sys.platform is forced rather than assumed, so this exercises the real guard
    on every OS - including the Windows dev boxes where it used to fall through
    to the live registry.
    """
    fake_startup_registry.reset()  # ignore the boot's own first-run write
    monkeypatch.setattr(controller_module.sys, "platform", "linux")

    assert tray._set_startup_registry(True) is False
    assert tray._set_startup_registry(False) is False

    assert fake_startup_registry.writes == []
    assert fake_startup_registry.deletes == 0
    assert fake_startup_registry.reads == 0


def test_validate_startup_setting_early_return_off_windows(tray, fake_startup_registry, monkeypatch):
    """Off Windows the whole validation is skipped, with no registry access."""
    fake_startup_registry.reset()
    monkeypatch.setattr(controller_module.sys, "platform", "linux")

    tray._validate_and_apply_startup_setting()  # must not raise

    assert fake_startup_registry.reads == 0


# --- autostart opt-out default (fresh install = ON) --------------------------------------

def _boot_tray(user_data, settings_overrides=None, registry=None,
               launched_by_updater=False):
    """Boot a tray with a fresh (or pre-seeded) settings store.

    Always boots against an in-memory autostart registry: the boot runs the real
    ``_validate_and_apply_startup_setting()`` path, which would otherwise write to
    the developer's real HKCU Run key whenever the platform guard is faked.
    """
    from tests.fake_registry import FakeStartupRegistry
    from utils.json_settings import JsonSettings

    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    for key, value in (settings_overrides or {}).items():
        settings.setValue(key, value)
    return SystemTrayIcon(
        settings=settings,
        startup_registry=registry if registry is not None else FakeStartupRegistry(),
        launched_by_updater=launched_by_updater)


def _patch_windows(monkeypatch):
    """Fake the win32 platform guard so the Windows autostart path runs on any OS.

    The registry behind it is the in-memory fake, so faking the platform can
    never reach the developer's real hive.
    """
    monkeypatch.setattr(controller_module.sys, "platform", "win32")


def _patch_portable_flavor(monkeypatch, on=True):
    """Drive the flavor verdicts the autostart policy reads at call time.

    The policy asks config for the Run value name and the first-run default
    (and the migration keys off IS_PORTABLE_BUILD), so the portable shape
    needs no module reload - flipping the attrs before the boot is enough.
    """
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", on)
    monkeypatch.setattr(APP_CONFIG, "AUTOSTART_RUN_VALUE_NAME",
                        "ShamsiTray Portable" if on else APP_CONFIG.APP_NAME)
    monkeypatch.setattr(APP_CONFIG, "AUTOSTART_FIRST_RUN_DEFAULT", not on)


def _executable_value():
    return controller_module._startup_executable_value()


def test_fresh_install_defaults_autostart_on(user_data, qtbot, monkeypatch, fake_startup_registry):
    """Test A — brand-new install: no saved preference → Run entry written
    first, preference persisted ON, checkbox state ON."""
    _patch_windows(monkeypatch)

    tray = _boot_tray(user_data, registry=fake_startup_registry)

    assert tray._autostart_pref_exists is False
    assert fake_startup_registry.writes == [_executable_value()]
    assert fake_startup_registry.entry_exists is True
    assert tray.is_open_at_login is True
    assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, False, type=bool) is True


def test_fresh_install_registry_failure_leaves_preference_unset(user_data, qtbot, monkeypatch, fake_startup_registry):
    """Test D — a failed registry write must not produce a false success:
    the preference stays unset (next launch retries) and the in-memory state
    is honestly OFF so the checkbox can never claim a startup Windows won't do."""
    _patch_windows(monkeypatch)
    fake_startup_registry.fail_writes = True

    tray = _boot_tray(user_data, registry=fake_startup_registry)

    assert tray.is_open_at_login is False
    assert not tray.settings.contains(APP_CONFIG.AUTO_START_SETTING_KEY)
    assert fake_startup_registry.entry_exists is False


def test_portable_first_run_defaults_autostart_off(user_data, qtbot, monkeypatch, fake_startup_registry):
    """Portable flavor, fresh data: the first-run default is OFF - nothing is
    ever written to the Run key (a stick must not silently turn itself on on
    every machine it meets) and the OFF verdict is persisted so later boots
    take the explicit-OFF path instead of re-deriving the default."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)

    tray = _boot_tray(user_data, registry=fake_startup_registry)

    assert tray.is_open_at_login is False
    assert fake_startup_registry.writes == []
    assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, True, type=bool) is False


def test_portable_default_off_failed_delete_leaves_preference_unset(user_data, qtbot, monkeypatch, fake_startup_registry):
    """The failing-op symmetry of the portable default: a delete that cannot
    complete keeps the preference unset (next launch retries the default)
    instead of persisting an OP whose outcome the registry disowns."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    fake_startup_registry.fail_deletes = True

    tray = _boot_tray(user_data, registry=fake_startup_registry)

    assert tray.is_open_at_login is False
    assert not tray.settings.contains(APP_CONFIG.AUTO_START_SETTING_KEY)


def test_portable_preference_off_heals_only_its_own_stale_entry(user_data, qtbot, monkeypatch, fake_startup_registry):
    """An explicit OFF on a portable copy heals a stale Run entry naming this
    copy under the portable value name and never re-enables - the portable
    copy's whole relationship with the hive goes through its own name."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    fake_startup_registry.value = _executable_value()  # own stale entry

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: False},
                      registry=fake_startup_registry)

    assert tray.is_open_at_login is False
    assert fake_startup_registry.deletes == 1
    assert fake_startup_registry.writes == []


def test_portable_explicit_off_preserves_another_copys_entry(
        user_data, qtbot, monkeypatch, fake_startup_registry):
    """The shared portable Run value name may point at a different portable
    copy; this copy's explicit OFF must leave that entry alone."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    foreign = r'"C:\portable\ShamsiTray.exe"'
    fake_startup_registry.value = foreign

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: False},
                      registry=fake_startup_registry)

    assert tray.is_open_at_login is False
    assert fake_startup_registry.deletes == 0
    assert fake_startup_registry.writes == []
    assert fake_startup_registry.value == foreign


def test_portable_default_off_removes_its_own_stale_entry(
        user_data, qtbot, monkeypatch, fake_startup_registry):
    """The portable first-run default OFF still heals a stale entry that
    belongs to this copy, then persists the explicit OFF preference."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    fake_startup_registry.value = _executable_value()

    tray = _boot_tray(user_data, registry=fake_startup_registry)

    assert tray.is_open_at_login is False
    assert fake_startup_registry.deletes == 1
    assert fake_startup_registry.writes == []
    assert fake_startup_registry.entry_exists is False
    assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, True, type=bool) is False


def test_portable_default_off_preserves_another_copys_entry(
        user_data, qtbot, monkeypatch, fake_startup_registry):
    """The portable first-run default OFF must not delete a Run entry owned
    by a different portable copy sharing the same value name."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    foreign = r'"C:\portable\ShamsiTray.exe"'
    fake_startup_registry.value = foreign

    tray = _boot_tray(user_data, registry=fake_startup_registry)

    assert tray.is_open_at_login is False
    assert fake_startup_registry.deletes == 0
    assert fake_startup_registry.writes == []
    assert fake_startup_registry.value == foreign
    assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, True, type=bool) is False


def test_existing_disabled_preference_stays_off(user_data, qtbot, monkeypatch, fake_startup_registry):
    """Test E — an explicit OFF must survive the opt-out default untouched."""
    _patch_windows(monkeypatch)

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: False},
                      registry=fake_startup_registry)

    assert tray._autostart_pref_exists is True
    assert tray.is_open_at_login is False
    # No Run entry, so nothing to heal and nothing to write.
    assert fake_startup_registry.writes == []
    assert fake_startup_registry.deletes == 0


def test_existing_disabled_preference_heals_stale_run_entry(user_data, qtbot, monkeypatch, fake_startup_registry):
    """Test E (self-heal) — a leftover Run entry despite an OFF preference is
    removed; the OFF preference is never re-enabled."""
    _patch_windows(monkeypatch)
    fake_startup_registry.value = _executable_value()  # stale entry

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: False},
                      registry=fake_startup_registry)

    assert tray.is_open_at_login is False
    assert fake_startup_registry.deletes == 1
    assert fake_startup_registry.entry_exists is False
    assert fake_startup_registry.writes == []  # only a delete - never a re-enable
    assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, True, type=bool) is False


def test_existing_enabled_preference_reapplies_missing_entry(user_data, qtbot, monkeypatch, fake_startup_registry):
    """Existing ON with the Run entry gone (e.g. wiped externally) is repaired."""
    _patch_windows(monkeypatch)
    fake_startup_registry.value = None  # entry missing

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: True},
                      registry=fake_startup_registry)

    assert tray.is_open_at_login is True
    assert fake_startup_registry.writes == [_executable_value()]


def test_existing_enabled_preference_with_correct_entry_is_left_alone(user_data, qtbot, monkeypatch, fake_startup_registry):
    """Existing ON with the Run entry already correct: no registry writes."""
    _patch_windows(monkeypatch)
    fake_startup_registry.value = _executable_value()

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: True},
                      registry=fake_startup_registry)

    assert tray.is_open_at_login is True
    assert fake_startup_registry.writes == []
    assert fake_startup_registry.deletes == 0


def test_existing_enabled_preference_with_drifted_entry_is_repaired(user_data, qtbot, monkeypatch, fake_startup_registry):
    """Existing ON whose Run value points somewhere else is re-applied."""
    _patch_windows(monkeypatch)
    fake_startup_registry.value = '"C:\\Elsewhere\\Other.exe"'

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: True},
                      registry=fake_startup_registry)

    assert tray.is_open_at_login is True
    assert fake_startup_registry.writes == [_executable_value()]
    assert fake_startup_registry.read() == _executable_value()


def test_portable_explicit_toggle_reassigns_another_copys_entry(
        user_data, qtbot, monkeypatch, fake_startup_registry, tmp_path):
    """The explicit toggle is the user's reassignment choice: it overwrites
    another portable copy's live Run entry."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    other = tmp_path / "OtherCopy" / "ShamsiTray.exe"
    other.parent.mkdir()
    other.write_bytes(b"MZ")
    fake_startup_registry.value = f'"{other}"'

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: False},
                      registry=fake_startup_registry)
    fake_startup_registry.reset()
    tray._toggle_open_at_boot(True)

    assert fake_startup_registry.writes == [_executable_value()]
    assert fake_startup_registry.read() == _executable_value()
    assert tray.is_open_at_login is True


def test_portable_enabled_preference_leaves_another_live_copys_entry(
        user_data, qtbot, monkeypatch, fake_startup_registry, tmp_path):
    """Automatic ON reconciliation must not steal the shared Run entry from
    another portable copy whose executable still exists."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    other = tmp_path / "OtherCopy" / "ShamsiTray.exe"
    other.parent.mkdir()
    other.write_bytes(b"MZ")
    foreign = f'"{other}"'
    fake_startup_registry.value = foreign

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: True},
                      registry=fake_startup_registry)

    assert tray.is_open_at_login is True
    assert fake_startup_registry.writes == []
    assert fake_startup_registry.value == foreign


def test_portable_automatic_reconcile_rechecks_ownership_under_the_lock(
        user_data, qtbot, monkeypatch, fake_startup_registry, tmp_path):
    """Automatic ON reconciliation that read a missing entry before taking the
    shared lock must re-check inside it: another portable copy may have
    published its live Run entry in between, and that entry is still kept."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    other = tmp_path / "OtherCopy" / "ShamsiTray.exe"
    other.parent.mkdir()
    other.write_bytes(b"MZ")
    foreign = f'"{other}"'

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: True},
                      registry=fake_startup_registry)
    fake_startup_registry.reset()
    fake_startup_registry.value = foreign
    reads = []
    real_read = fake_startup_registry.read

    def read_with_stale_first_look():
        reads.append(None)
        return None if len(reads) == 1 else real_read()

    monkeypatch.setattr(fake_startup_registry, "read",
                        read_with_stale_first_look)

    tray._validate_and_apply_startup_setting()

    assert len(reads) >= 2
    assert fake_startup_registry.writes == []
    assert fake_startup_registry.value == foreign


def test_portable_enabled_preference_repairs_a_stale_entry(
        user_data, qtbot, monkeypatch, fake_startup_registry, tmp_path):
    """A moved stick left the entry pointing at a missing path: automatic ON
    reconciliation repairs that stale entry to this copy."""
    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    gone = tmp_path / "Gone" / "ShamsiTray.exe"
    fake_startup_registry.value = f'"{gone}"'

    tray = _boot_tray(user_data, {APP_CONFIG.AUTO_START_SETTING_KEY: True},
                      registry=fake_startup_registry)

    assert tray.is_open_at_login is True
    assert fake_startup_registry.writes == [_executable_value()]
    assert fake_startup_registry.read() == _executable_value()


def test_toggle_then_restart_keeps_disabled_state(user_data, qtbot, monkeypatch, fake_startup_registry):
    """Test B/C — disable via the toggle, then reboot: the preference must
    persist and the boot path must keep it OFF (never re-default it)."""
    _patch_windows(monkeypatch)
    fake_startup_registry.value = _executable_value()

    tray = _boot_tray(user_data, registry=fake_startup_registry)
    assert tray.is_open_at_login is True  # first run defaulted it ON

    tray._toggle_open_at_boot(False)
    assert fake_startup_registry.entry_exists is False
    assert tray.settings.value(APP_CONFIG.AUTO_START_SETTING_KEY, True, type=bool) is False

    writes_before_reboot = list(fake_startup_registry.writes)
    rebooted = _boot_tray(user_data, registry=fake_startup_registry)

    assert rebooted.is_open_at_login is False
    assert fake_startup_registry.writes == writes_before_reboot  # no re-default write


# --- startup executable value ----------------------------------------------------------


def test_startup_executable_value_is_absolute_and_quoted():
    from pathlib import Path

    value = controller_module._startup_executable_value()
    assert value.startswith('"') and value.endswith('"')
    assert Path(value[1:-1]).is_absolute()


def test_startup_executable_value_frozen_uses_executable(monkeypatch):
    monkeypatch.setattr(controller_module.sys, "frozen", True, raising=False)
    monkeypatch.setattr(controller_module.sys, "executable", r"C:\Program Files\ShamsiTray\ShamsiTray.exe")
    assert controller_module._startup_executable_value() == '"C:\\Program Files\\ShamsiTray\\ShamsiTray.exe"'


def _win_short_path(path):
    """The 8.3 spelling of `path`, or None when the volume has none."""
    import ctypes
    import os

    if os.name != "nt":
        return None
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(
        str(path), buf, len(buf))
    if not n:
        return None
    short = buf.value
    if os.path.normcase(short) == os.path.normcase(str(path)):
        return None
    return short


def test_same_startup_executable_accepts_spelling_variants():
    import os

    exe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "x.exe")
    expected = f'"{exe}"'
    assert controller_module._same_startup_executable(f'"{exe}"', expected)
    assert controller_module._same_startup_executable(
        str(exe).upper() if os.name == "nt" else exe, expected)
    assert controller_module._same_startup_executable(
        str(exe).replace("\\", "/"), expected)


def test_same_startup_executable_resolves_short_and_long_spellings(tmp_path):
    """An 8.3 spelling of this copy's exe is still this copy's entry."""
    exe = tmp_path / "ShamsiTray.exe"
    exe.write_bytes(b"MZ")
    short = _win_short_path(exe)
    if short is None:
        pytest.skip("this volume has no 8.3 short names")

    assert controller_module._same_startup_executable(f'"{short}"', f'"{exe}"')
    assert controller_module._same_startup_executable(f'"{exe}"', f'"{short}"')


def test_same_startup_executable_rejects_a_different_existing_copy(tmp_path):
    one = tmp_path / "One" / "ShamsiTray.exe"
    two = tmp_path / "Two" / "ShamsiTray.exe"
    for exe in (one, two):
        exe.parent.mkdir()
        exe.write_bytes(b"MZ")

    assert not controller_module._same_startup_executable(
        f'"{one}"', f'"{two}"')


def test_same_startup_executable_rejects_a_hard_link_in_another_folder(
        tmp_path):
    """Same file identity in a different folder is still another copy's path;
    identity alone must not authorize deleting its Run entry."""
    import os

    one = tmp_path / "One" / "ShamsiTray.exe"
    two = tmp_path / "Two" / "ShamsiTray.exe"
    one.parent.mkdir()
    two.parent.mkdir()
    one.write_bytes(b"MZ")
    try:
        os.link(one, two)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    assert os.path.samefile(one, two)

    assert not controller_module._same_startup_executable(
        f'"{two}"', f'"{one}"')


def test_same_startup_executable_is_conservative_for_missing_paths(tmp_path):
    """An entry whose identity cannot be established is never treated as ours
    (the portable OFF must not delete another copy's unknown entry)."""
    missing_one = tmp_path / "Gone" / "ShamsiTray.exe"
    missing_two = tmp_path / "Other" / "ShamsiTray.exe"

    assert not controller_module._same_startup_executable(
        f'"{missing_one}"', f'"{missing_two}"')
    assert controller_module._same_startup_executable(
        f'"{missing_one}"', f'"{missing_one}"')


def test_portable_autostart_op_refuses_while_the_shared_lock_is_held(
        tray, fake_startup_registry, monkeypatch):
    """The host-wide autostart lock serializes Run-value reads/writes across
    copies; while another holder keeps it past the bounded wait the op
    refuses (False) and touches neither the registry nor the value."""
    import portable_common as pc

    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    monkeypatch.setattr(pc, "AUTOSTART_LOCK_WAIT_S", 0.05)
    fake_startup_registry.value = _executable_value()
    fake_startup_registry.reset()

    with pc.autostart_run_lock(APP_CONFIG.AUTOSTART_RUN_VALUE_NAME):
        assert tray._set_startup_registry(False) is False
        assert tray._set_startup_registry(True) is False

    assert fake_startup_registry.value == _executable_value()
    assert fake_startup_registry.deletes == 0
    assert fake_startup_registry.writes == []
    assert fake_startup_registry.reads == 0


def test_portable_autostart_op_refuses_when_the_lock_cannot_be_opened(
        tray, fake_startup_registry, monkeypatch, tmp_path):
    """A lock-setup OSError is a refused op (False), never a startup crash;
    the registry is left untouched."""
    import portable_common as pc

    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    monkeypatch.setattr(
        pc, "autostart_lock_path",
        lambda value_name: tmp_path / "missing" / "autostart.lock")
    fake_startup_registry.value = _executable_value()
    fake_startup_registry.reset()

    assert tray._set_startup_registry(True) is False
    assert tray._set_startup_registry(False) is False

    assert fake_startup_registry.value == _executable_value()
    assert fake_startup_registry.reads == 0
    assert fake_startup_registry.deletes == 0
    assert fake_startup_registry.writes == []


def test_autostart_registry_oserror_is_not_swallowed(
        tray, fake_startup_registry, monkeypatch):
    """Only lock setup/acquisition is refused; an OSError from the registry
    operation itself propagates and the lock is released on the way out."""
    import portable_common as pc

    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)

    def fail_write(value):
        raise OSError("registry exploded")

    monkeypatch.setattr(fake_startup_registry, "write", fail_write)
    with pytest.raises(OSError, match="registry exploded"):
        tray._set_startup_registry(True)
    with pc.autostart_run_lock(APP_CONFIG.AUTOSTART_RUN_VALUE_NAME):
        pass


def test_updater_launched_boot_reconciles_with_a_nonblocking_lock(
        user_data, qtbot, monkeypatch, fake_startup_registry):
    """Updater-launched startup reconciliation tries the autostart lock
    non-blockingly; a lock held by another copy defers reconciliation instead
    of pushing the boot past the updater's readiness window."""
    import contextlib

    import portable_common as pc

    _patch_windows(monkeypatch)
    _patch_portable_flavor(monkeypatch)
    monkeypatch.setattr(pc, "AUTOSTART_LOCK_WAIT_S", 0.05)
    monkeypatch.setattr(pc, "_autostart_lock_dir", lambda: user_data)
    wait_calls = []
    real_lock = pc.autostart_run_lock

    @contextlib.contextmanager
    def recording_lock(value_name, wait_s=None):
        wait_calls.append(wait_s)
        with real_lock(value_name, wait_s) as path:
            yield path

    monkeypatch.setattr(controller_module, "autostart_run_lock",
                        recording_lock)
    fake_startup_registry.reset()
    with pc.autostart_run_lock(APP_CONFIG.AUTOSTART_RUN_VALUE_NAME):
        tray = _boot_tray(user_data, registry=fake_startup_registry,
                          launched_by_updater=True)

    assert wait_calls == [0.0]
    assert fake_startup_registry.reads == 0
    assert fake_startup_registry.writes == []
    assert fake_startup_registry.deletes == 0
    assert tray._autostart_pref_exists is False
    assert tray.is_open_at_login is False


# --- windows lifecycle --------------------------------------------------------------------


def test_open_date_converter_reuses_window(tray, qtbot):
    tray._open_date_converter()
    window = tray.converter_window
    qtbot.addWidget(window)
    assert window.isVisible()
    tray._open_date_converter()
    assert tray.converter_window is window  # activated, not recreated
    window.close()


def test_open_date_distance_reuses_window(tray, qtbot):
    tray._open_date_distance()
    window = tray.distance_window
    qtbot.addWidget(window)
    assert window.isVisible()
    tray._open_date_distance()
    assert tray.distance_window is window  # activated, not recreated
    window.close()


def test_open_date_converter_recreates_after_close(tray, qtbot):
    tray._open_date_converter()
    first = tray.converter_window
    qtbot.addWidget(first)
    first.close()
    tray._open_date_converter()
    qtbot.addWidget(tray.converter_window)
    assert tray.converter_window is not first
    tray.converter_window.close()


def test_open_event_manager_reuses_window(tray, qtbot):
    tray._open_event_manager()
    window = tray.event_manager_window
    qtbot.addWidget(window)
    assert window.isVisible()
    tray._open_event_manager()
    assert tray.event_manager_window is window
    window.close()


def test_reopening_the_event_manager_builds_the_list_once(tray, qtbot, monkeypatch):
    """Each open of the manager runs exactly one build, the construction-time
    one: a second build on show of an unchanged store used to collapse the
    scrollbar range for a frame - the rail flash on every reopen."""
    calls = []
    original = EventManagerWindow.refresh_list

    def counting_refresh(self):
        calls.append(1)
        original(self)

    monkeypatch.setattr(EventManagerWindow, "refresh_list", counting_refresh)

    tray._open_event_manager()
    first = tray.event_manager_window
    qtbot.addWidget(first)
    assert len(calls) == 1
    first.close()

    tray._open_event_manager()
    second = tray.event_manager_window
    qtbot.addWidget(second)
    assert second is not first
    assert len(calls) == 2  # the reopen built exactly once, not twice
    second.close()


def test_open_holiday_viewer_reuses_window(tray, qtbot):
    tray._open_holiday_viewer()
    window = tray.holiday_viewer_window
    qtbot.addWidget(window)
    assert window.isVisible()
    tray._open_holiday_viewer()
    assert tray.holiday_viewer_window is window
    window.close()


def test_open_restores_a_minimized_window(tray, qtbot):
    """A minimized tool window still reports visible, so re-opening it must
    restore it instead of leaving it in the taskbar."""
    tray._open_event_manager()
    window = tray.event_manager_window
    qtbot.addWidget(window)
    window.showMinimized()
    tray._open_event_manager()
    assert not (window.windowState() & Qt.WindowState.WindowMinimized)
    assert window.isVisible()
    window.close()


def test_open_activates_a_background_window(tray, qtbot, monkeypatch):
    """Opening a window that is already up re-raises and re-activates it
    instead of doing nothing (the offscreen platform cannot observe real
    focus, so the opener's calls are spied)."""
    tray._open_holiday_viewer()
    window = tray.holiday_viewer_window
    qtbot.addWidget(window)
    calls = []
    monkeypatch.setattr(window, "raise_", lambda: calls.append("raise"))
    monkeypatch.setattr(window, "activateWindow", lambda: calls.append("activate"))
    tray._open_holiday_viewer()
    assert calls == ["raise", "activate"]
    window.close()

def test_refresh_event_manager_when_visible(tray):
    class FakeManager:
        def __init__(self):
            self.refreshed = 0
            self._visible = True

        def isVisible(self):
            return self._visible

        def refresh_list(self):
            self.refreshed += 1

    manager = FakeManager()
    tray.event_manager_window = manager
    tray._refresh_event_manager()
    assert manager.refreshed == 1
    manager._visible = False
    tray._refresh_event_manager()
    assert manager.refreshed == 1  # hidden manager is not refreshed
    tray.event_manager_window = None


def test_refresh_after_events_changed_refreshes_calendar_and_tray(tray):
    set_calls, _ = _spy(tray.calendar_widget, "set_user_events")
    icon_calls, _ = _spy(tray, "update_tray_icon")
    tray._refresh_after_events_changed()
    assert len(set_calls) == 1
    assert len(icon_calls) == 1


def test_a_committed_store_save_refreshes_every_surface_once(tray, qtbot):
    """The service's on_store_changed hook owns the post-save refresh: one
    committed save (the manager's own upsert route included) reaches the
    calendar, tray and manager through this one composition - nobody drives a
    second rebuild of the same state."""
    from ui.windows.event_manager_window import EventManagerWindow
    manager = EventManagerWindow(tray)
    qtbot.addWidget(manager)
    manager.show()
    tray.event_manager_window = manager
    refreshes, _ = _spy(manager, "refresh_list")
    set_calls, _ = _spy(tray.calendar_widget, "set_user_events")
    icon_calls, _ = _spy(tray, "update_tray_icon")

    tray.event_service.upsert("1405-05-05",
                              {"text": "شرایط سرویس", "recurrence": "yearly",
                               "remove_after_finish": False})

    assert len(refreshes) == 1  # built once: the hook's pass, not the manager's duplicate
    assert len(set_calls) == 1
    assert len(icon_calls) >= 1  # each hook pass forces the tray redraw
    tray.event_manager_window = None


def test_expiry_cleanup_inside_the_composition_keeps_one_pass(tray, monkeypatch):
    """The ride-along cleanup's own commit is announced by the composition
    already running: the surfaces see one pass on the settled store, not a
    full refresh nested inside another."""
    monkeypatch.setattr("core.event_service.save_user_events", lambda events: True)
    tray.event_service.events["1400-01-01"] = {
        "text": "expired", "recurrence": "none", "remove_after_finish": True}
    set_calls, _ = _spy(tray.calendar_widget, "set_user_events")
    icon_calls, _ = _spy(tray, "update_tray_icon")

    tray.event_service.upsert("1405-06-06",
                              {"text": "باقی می‌ماند", "recurrence": "monthly",
                               "remove_after_finish": False})

    assert len(set_calls) == 1  # the cleanup's commit re-announced nothing
    assert "1400-01-01" not in tray.event_service.events  # cleaned, pass rendered once


def test_close_menu_then_closes_and_defers(tray, qtbot, monkeypatch):
    menu = tray.contextMenu()
    closed = []
    monkeypatch.setattr(menu, "close", lambda: closed.append(1))
    marker = []
    tray_menu_module.close_menu_then(tray, lambda: marker.append(1))
    assert closed == [1]
    assert marker == []          # deferred, never synchronous
    qtbot.wait(100)              # let the 50ms deferral fire
    assert marker == [1]


def test_menu_deferral_dies_with_the_tray(tray, qtbot):
    """A deferral must never open a dialog inside some later event loop: the
    timer is the tray's child and the callback rides the tray, so once the
    tray is disposed the parked callback stays parked - a static
    QTimer.singleShot would have kept and fired it."""
    marker = []
    tray_menu_module.close_menu_then(tray, lambda: marker.append(1))
    tray.deleteLater()
    qtbot.wait(100)              # long past the 50ms deferral window
    assert marker == []


def _tray_menu_row_texts(menu):
    """The row captions in display order, dividers skipped. A caption is
    where its row keeps it: MenuActionWidget.label on opener rows,
    IconCheckboxActionWidget.text_label on the checkbox rows."""
    texts = []
    for action in menu.actions():
        if action.isSeparator():
            continue
        widget = action.defaultWidget()
        if isinstance(widget, MenuActionWidget):
            texts.append(widget.label.text())
        else:
            texts.append(widget.text_label.text())
    return texts


def test_tray_menu_rows_read_actions_before_settings(tray):
    """The menu reads top-to-bottom as one opener run - converter, distance,
    events, holidays, themes - then the settings block with the auto-check row
    still right above the manual check it complements, then the manual's own
    door beside exit. The order is deliberate and pinned verbatim so a later
    edit cannot shuffle it."""
    # The autostart row exists only where the app adds it (tray_menu.py gates
    # the Run key on Windows), so the verbatim pin carries the same gate.
    autostart_row = (["راه اندازی همراه با سیستم"]
                     if sys.platform.startswith("win") else [])
    assert _tray_menu_row_texts(tray.contextMenu()) == [
        "تبدیل تاریخ",
        "فاصله دو تاریخ",
        "مدیریت رویدادها",
        "مشاهده تعطیلات",
        "تم‌ها",
        *autostart_row,
        "تقویم همیشه در بالا",
        "صدای یادآوری",
        "بررسی خودکار بروزرسانی",
        "بررسی بروزرسانی",
        "راهنما",
        "خروج",
    ]


# --- always-on-top toggle -------------------------------------------------------------------

def test_calendar_is_unpinned_by_default(tray):
    """A fresh install starts unpinned: the popup is a flyout that closes on
    focus loss, and pinning it over the user's work is the surprising start
    state. A stored True still pins (the test below)."""
    assert tray.always_on_top is False
    assert not tray.calendar_widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint


def test_toggle_always_on_top_applies_and_persists(tray):
    tray._toggle_always_on_top(False)
    assert tray.always_on_top is False
    assert not tray.calendar_widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert tray.settings.value(APP_CONFIG.ALWAYS_ON_TOP_SETTING_KEY, None, type=bool) is False

    tray._toggle_always_on_top(True)
    assert tray.calendar_widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert tray.settings.value(APP_CONFIG.ALWAYS_ON_TOP_SETTING_KEY, None, type=bool) is True


def test_a_hidden_popup_re_pins_its_own_window_record(tray):
    """The band is recorded on the widget, not only on the native window.

    A hidden popup can still own the handle its last show created, and that
    handle keeps the bit its last show had - so reading it back let an
    unpin-then-pin cycle end with the widget's own record unpinned, the stale
    state the next show and every later reader would have acted on.
    """
    calendar = tray.calendar_widget
    calendar.winId()  # the handle exists while the popup stays hidden
    tray._toggle_always_on_top(False)
    tray._toggle_always_on_top(True)

    assert not calendar.isVisible()
    assert calendar.windowFlags() & Qt.WindowType.WindowStaysOnTopHint


def test_saved_unpinned_preference_applies_on_boot(user_data, qtbot, fake_startup_registry):
    from utils.json_settings import JsonSettings

    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    settings.setValue(APP_CONFIG.ALWAYS_ON_TOP_SETTING_KEY, False)
    tray = SystemTrayIcon(settings=settings, startup_registry=fake_startup_registry)

    assert tray.always_on_top is False
    assert not tray.calendar_widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint


def test_saved_pinned_preference_applies_on_boot(user_data, qtbot, fake_startup_registry):
    """The new default never overrides a choice already made."""
    from utils.json_settings import JsonSettings

    settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
    settings.setValue(APP_CONFIG.ALWAYS_ON_TOP_SETTING_KEY, True)
    tray = SystemTrayIcon(settings=settings, startup_registry=fake_startup_registry)

    assert tray.always_on_top is True
    assert tray.calendar_widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint


def _always_on_top_widget(tray):
    menu = tray.contextMenu()
    return next(w for w in menu.findChildren(IconCheckboxActionWidget)
                if w.text_label.text() == "تقویم همیشه در بالا")


def test_menu_row_shows_the_current_state(tray):
    assert _always_on_top_widget(tray).isChecked() is False

    tray._toggle_always_on_top(True)
    tray._setup_context_menu()

    assert _always_on_top_widget(tray).isChecked() is True


def test_clicking_the_menu_row_pins_and_unpins_the_calendar(tray):
    widget = _always_on_top_widget(tray)
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)

    assert tray.always_on_top is True
    assert tray.settings.value(APP_CONFIG.ALWAYS_ON_TOP_SETTING_KEY, None, type=bool) is True
    assert tray.calendar_widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint

    tray._setup_context_menu()
    QTest.mouseClick(_always_on_top_widget(tray), Qt.MouseButton.LeftButton)

    assert tray.always_on_top is False
    assert tray.settings.value(APP_CONFIG.ALWAYS_ON_TOP_SETTING_KEY, None, type=bool) is False
    assert not tray.calendar_widget.windowFlags() & Qt.WindowType.WindowStaysOnTopHint


# --- auto-update-check toggle row --------------------------------------------------


_AUTO_CHECK_ROW_TEXT = "بررسی خودکار بروزرسانی"


def _auto_check_widget(tray):
    menu = tray.contextMenu()
    return next(w for w in menu.findChildren(IconCheckboxActionWidget)
                if w.text_label.text() == _AUTO_CHECK_ROW_TEXT)


def test_menu_has_the_auto_check_toggle_row(tray):
    widgets = [w for w in tray.contextMenu().findChildren(IconCheckboxActionWidget)
               if w.text_label.text() == _AUTO_CHECK_ROW_TEXT]
    assert len(widgets) == 1
    assert widgets[0].isChecked() is True  # default when never set


def test_menu_auto_check_row_reflects_disabled_preference(tray):
    tray.settings.setValue(APP_CONFIG.UPDATE_CHECK_ENABLED_SETTING_KEY, False)
    tray._setup_context_menu()
    assert _auto_check_widget(tray).isChecked() is False


def test_clicking_the_menu_row_disables_auto_check(tray):
    tray._setup_context_menu()
    widget = _auto_check_widget(tray)
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
    assert tray.settings.value(APP_CONFIG.UPDATE_CHECK_ENABLED_SETTING_KEY, True, type=bool) is False


def test_auto_check_toggle_persists_check_enabled(tray):
    assert tray._auto_check_enabled() is True  # default when never set
    tray._toggle_auto_update_check(False)
    assert tray.settings.value(APP_CONFIG.UPDATE_CHECK_ENABLED_SETTING_KEY, True, type=bool) is False
    assert tray._auto_check_enabled() is False
    tray._toggle_auto_update_check(True)
    assert tray._auto_check_enabled() is True


def test_auto_check_timer_is_recurring_and_hourly(tray):
    """The daily gate is re-asked by an hourly timer, so a machine that sleeps
    instead of rebooting still checks again after launch."""
    timer = tray._auto_check_timer
    assert timer.isActive()
    assert not timer.isSingleShot()
    assert timer.interval() == 60 * 60 * 1000


# --- reminder-sound toggle -------------------------------------------------------------------

def test_reminder_sound_defaults_on(tray):
    """A reminder the user never saw is the failure the feature guards
    against, so sound is the start state and muting is the deliberate act."""
    assert tray._reminder_sound_enabled() is True


def test_reminder_sound_toggle_persists(tray):
    tray._toggle_reminder_sound(False)
    assert tray._reminder_sound_enabled() is False
    assert tray.settings.value(APP_CONFIG.REMINDERS_SOUND_ENABLED_SETTING_KEY,
                               None, type=bool) is False
    tray._toggle_reminder_sound(True)
    assert tray._reminder_sound_enabled() is True


def test_menu_has_the_reminder_sound_toggle_row(tray):
    widgets = [w for w in tray.contextMenu().findChildren(IconCheckboxActionWidget)
               if w.text_label.text() == "صدای یادآوری"]
    assert len(widgets) == 1
    assert widgets[0].isChecked() is True  # default when never set


def test_menu_reminder_sound_row_reflects_disabled_preference(tray):
    tray.settings.setValue(APP_CONFIG.REMINDERS_SOUND_ENABLED_SETTING_KEY, False)
    tray._setup_context_menu()
    widget = next(w for w in tray.contextMenu().findChildren(IconCheckboxActionWidget)
                  if w.text_label.text() == "صدای یادآوری")
    assert widget.isChecked() is False


def test_clicking_the_menu_row_mutes_the_reminder_sound(tray):
    tray._setup_context_menu()
    widget = next(w for w in tray.contextMenu().findChildren(IconCheckboxActionWidget)
                  if w.text_label.text() == "صدای یادآوری")
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
    assert tray.settings.value(APP_CONFIG.REMINDERS_SOUND_ENABLED_SETTING_KEY,
                               True, type=bool) is False


# --- tray activation ------------------------------------------------------------------------


def test_tray_click_shows_hidden_calendar(tray, monkeypatch):
    tray.calendar_widget.hide()
    shown = []
    monkeypatch.setattr(tray, "show_calendar", lambda: shown.append(1))
    from PySide6.QtWidgets import QSystemTrayIcon

    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert shown == [1]


def test_tray_click_hides_visible_calendar(tray, monkeypatch):
    tray.calendar_widget.show()
    from PySide6.QtWidgets import QSystemTrayIcon

    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert not tray.calendar_widget.isVisible()


def test_tray_click_brings_a_covered_popup_forward_instead_of_closing_it(
        tray, monkeypatch):
    """F1a: a popup behind another program is not an idle flyout. The click asks
    for it back - closing it there is what threw away the editor's input."""
    from PySide6.QtWidgets import QSystemTrayIcon

    cal = tray.calendar_widget
    cal.show()
    monkeypatch.setattr(cal, "is_covered_by_another_program", lambda: True)
    raised = []
    monkeypatch.setattr(cal, "bring_to_front", lambda: raised.append(1))

    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)

    assert raised == [1]
    assert cal.isVisible()


def test_tray_click_still_closes_an_uncovered_popup(tray, monkeypatch):
    from PySide6.QtWidgets import QSystemTrayIcon

    cal = tray.calendar_widget
    cal.show()
    monkeypatch.setattr(cal, "is_covered_by_another_program", lambda: False)
    raised = []
    monkeypatch.setattr(cal, "bring_to_front", lambda: raised.append(1))

    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)

    assert raised == []
    assert not cal.isVisible()


def test_a_calendar_opened_from_the_hidden_icons_flyout_still_closes(
        tray, monkeypatch):
    """The reported bug: with the tray icon in the overflow, reaching for it
    meant opening the hidden-icons flyout first, and that press dismissed the
    unpinned popup while the cursor sat on the flyout's chevron. The icon's own
    click then read as "open", so the calendar could never be closed."""
    import ui.windows.base_window as base_window_module
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QSystemTrayIcon

    cal = tray.calendar_widget
    cal.set_always_on_top(False)   # hidden: only the band is recorded
    cal.show()
    # The cursor is on the flyout's chevron, nowhere near the hidden icon...
    monkeypatch.setattr(tray, "geometry",
                        lambda: QRect(QCursor.pos() + QPoint(400, 400), QSize(8, 8)))
    # ...and the flyout is what the press handed the foreground to.
    monkeypatch.setattr(base_window_module, "win32_foreground_is_tray_flyout",
                        lambda: True)
    shown = []
    monkeypatch.setattr(tray, "show_calendar", lambda: shown.append(1))

    class _NoActiveWindow:
        @staticmethod
        def activeWindow():
            return None

    with monkeypatch.context() as scoped:
        scoped.setattr(base_window_module, "QApplication", _NoActiveWindow)
        scoped.setattr(cal, "isActiveWindow", lambda: False)
        cal.changeEvent(QEvent(QEvent.Type.ActivationChange))

    assert not cal.isVisible()

    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)

    assert shown == []   # the icon's click completes the toggle, no reopen


def test_the_hidden_icons_flyout_above_the_popup_is_not_a_cover(tray, monkeypatch):
    """A pinned popup never loses activation, so the flyout simply sits above it.
    That is not another program covering the calendar: the tray click closes it
    instead of raising the popup over the flyout the user is standing in."""
    import utils.ui_helpers as ui_helpers_module
    from PySide6.QtWidgets import QSystemTrayIcon
    from utils.ui_helpers import CoverVerdict

    cal = tray.calendar_widget
    cal.show()
    monkeypatch.setattr(
        ui_helpers_module, "win32_cover_verdict",
        lambda hwnd: CoverVerdict(
            foreign_cover=True,
            shell_popups=("TopLevelWindowForOverflowXamlIsland",)))
    raised = []
    monkeypatch.setattr(cal, "bring_to_front", lambda: raised.append(1))

    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)

    assert raised == []
    assert not cal.isVisible()


def test_tray_click_completes_a_just_dismissed_popup(tray, monkeypatch):
    """Unpinned: the press half of a tray click already dismissed the popup, so
    the release must finish the toggle instead of reopening it."""
    from PySide6.QtWidgets import QSystemTrayIcon

    cal = tray.calendar_widget
    shown = []
    monkeypatch.setattr(tray, "show_calendar", lambda: shown.append(1))
    monkeypatch.setattr(tray, "geometry",
                        lambda: QRect(QCursor.pos() - QPoint(4, 4), QSize(8, 8)))

    # The probe reads the tray geometry: this dismissal happened over the icon.
    cal._record_outside_dismissal()
    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert shown == []

    # One-shot marker: the following click opens the calendar again.
    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert shown == [1]


def test_dismissal_far_from_the_tray_icon_still_opens(tray, monkeypatch):
    """The overlap with the icon is judged when the dismissal is recorded: a
    popup dismissed elsewhere must still let the next tray click open it, even
    though the cursor is over the icon by the time that click arrives."""
    from PySide6.QtWidgets import QSystemTrayIcon

    shown = []
    monkeypatch.setattr(tray, "show_calendar", lambda: shown.append(1))
    monkeypatch.setattr(tray, "geometry",
                        lambda: QRect(QCursor.pos() + QPoint(400, 400), QSize(8, 8)))

    # Away from the icon when the dismissal is recorded...
    tray.calendar_widget._record_outside_dismissal()
    # ... and over it by the time the icon delivers its click. The verdict has
    # to come from the dismissal, or this click would be swallowed.
    monkeypatch.setattr(tray, "geometry",
                        lambda: QRect(QCursor.pos() - QPoint(4, 4), QSize(8, 8)))

    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert shown == [1]


def test_other_activation_reasons_ignored(tray, monkeypatch):
    from PySide6.QtWidgets import QSystemTrayIcon

    shown = []
    monkeypatch.setattr(tray, "show_calendar", lambda: shown.append(1))
    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Context)
    assert shown == []


# --- the calendar opens on today -----------------------------------------------------------


def test_reopening_the_calendar_lands_on_today(tray):
    """The popup is a flyout a stray click closes, so the month a previous open
    was browsing must not survive: reopening where the user left off reads as
    the calendar opening on the wrong month."""
    tray.show_calendar()
    tray.calendar_widget.go_to_date(1402, 3, 5)
    assert tray.calendar_widget.display_date != jdatetime.date.today()

    tray.calendar_widget.hide()
    tray.show_calendar()

    today = jdatetime.date.today()
    assert tray.calendar_widget.display_date == today
    assert tray.calendar_widget.selected_date == today


def test_the_reminder_jump_still_lands_on_its_own_day(tray):
    """The reopen reset runs before the jump's own navigation, so a reminder
    opened from a hidden calendar still shows the occurrence it names."""
    occurrence = jdatetime.date.fromgregorian(
        date=datetime.date.today() + datetime.timedelta(days=40))
    tray._jump_to_reminder_date("1404-01-01", occurrence)

    assert (tray.calendar_widget.display_date.year,
            tray.calendar_widget.display_date.month) == (occurrence.year, occurrence.month)
    assert tray.calendar_widget.selected_date == occurrence


# --- import / export flows -----------------------------------------------------------------


# --- prewarm / tray date tracking --------------------------------------------------------


def test_prewarm_skips_when_calendar_is_visible(tray, qtbot):
    """UI-1: prewarming prepares a HIDDEN window; a calendar the user opened
    within the first second must not be yanked off-screen by the timer."""
    tray.show_calendar()
    assert tray.calendar_widget.isVisible()
    position_before = tray.calendar_widget.pos()

    tray._prewarm_calendar()

    assert tray.calendar_widget.isVisible(), "the open calendar must stay open"
    assert tray.calendar_widget.pos() == position_before


def test_prewarm_runs_when_calendar_is_hidden(tray, qtbot):
    assert not tray.calendar_widget.isVisible()
    tray._prewarm_calendar()
    assert not tray.calendar_widget.isVisible()  # parked off-screen again


def test_prewarm_does_not_swallow_the_next_tray_click(tray, monkeypatch):
    """The off-screen warm-up show is not a user dismissal: its activation
    change must not arm the tray-click marker and consume the first click."""
    from PySide6.QtWidgets import QSystemTrayIcon

    tray._prewarm_calendar()
    shown = []
    monkeypatch.setattr(tray, "show_calendar", lambda: shown.append(1))

    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)

    assert shown == [1]


def test_prewarm_waits_while_one_of_our_windows_holds_the_keyboard(tray, qtbot):
    """The prewarm shows the hidden popup so its first open is cheap, and that
    show takes the keyboard (the popup's showEvent seats the date view). A
    round that arrives while the user is typing in one of the app's own
    windows - the manager's editor a second after launch - must not take the
    caret; hiding an activated window would even leave the app with no active
    window at all."""
    tray._open_event_manager()
    manager = tray.event_manager_window
    manager.activateWindow()
    qtbot.wait(20)
    if (QApplication.platformName() == "offscreen"
            and QApplication.activeWindow() is not manager):
        QApplication.setActiveWindow(manager)
    qtbot.wait(20)
    QTest.mouseClick(manager.add_button, Qt.MouseButton.LeftButton)
    qtbot.wait(20)
    editor = manager.event_input_widget
    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor.text_edit, "milk")
    qtbot.wait(10)
    assert editor.text_edit.hasFocus()

    tray._prewarm_timer.stop()
    tray._prewarm_calendar()
    qtbot.wait(20)

    assert not tray.calendar_widget.isVisible(), "nothing was shown over the user"
    assert QApplication.focusWidget() is editor.text_edit
    assert tray._prewarm_timer.isActive(), "the round asks again once it is idle"


def test_update_tray_icon_tracks_last_tray_date_and_cleans_expiry(tray):
    """TRAY-4/EVT-9: the tray keeps its own date and a real date change runs
    the expired-event cleanup, so a sleep across midnight self-heals."""
    clean_calls, _ = _spy(tray, "_clean_expired_events")
    tray.update_tray_icon(force=True)
    first_date = tray._last_tray_date
    assert first_date is not None

    # Simulate a day change without force (the minute-tick path).
    tray._last_tray_date = jdatetime.date(first_date.year - 1, 1, 1)
    tray.update_tray_icon(force=False)
    assert len(clean_calls) == 1

    # Same date again: no repeat cleanup, no repaint work.
    tray.update_tray_icon(force=False)
    assert len(clean_calls) == 1


def test_fit_tooltip_caps_at_windows_limit(tray):
    """TRAY-3: the tooltip never exceeds Windows' ~128-char cap."""
    lines = ["شنبه", "1404/05/05", "۵ مرداد ۱۴۰۴"]
    event_text = "رویداد طولانی " * 20
    fitted = tray._fit_tooltip(lines + ["رویداد:"] + event_text.split("\n"))
    assert len(fitted) <= 127
    assert fitted.startswith("شنبه")  # priority lines survive


def test_fit_tooltip_trims_lowest_priority_first(tray):
    lines = ["شنبه", "1404/05/05", "۵ مرداد ۱۴۰۴", "تعطیلی:", "جشن بزرگ"]
    event_text = "y" * 200
    fitted = tray._fit_tooltip(lines + ["رویداد:"] + [event_text])
    assert "جشن بزرگ" in fitted  # holiday reasons outrank the event text
    assert event_text not in fitted  # the oversized event text was trimmed


def test_fit_tooltip_hard_cuts_when_identity_lines_alone_overflow():
    """The fallback branch only trimmed the LAST line; if the first three
    (identity) lines alone exceed the cap the loop could never end."""
    fat_identity = ["ش" * 200, "ش" * 200, "ش" * 200]
    fitted = SystemTrayIcon._fit_tooltip(list(fat_identity))
    assert len(fitted) <= 127


# --- persistence-failure handling (EVT-7) -------------------------------------------------


def test_add_user_event_rolls_back_on_save_failure(tray, monkeypatch):
    # The EventService owns the save (EVT-6), so patch it there.
    monkeypatch.setattr(event_service_module, "save_user_events", lambda events: False)
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: None))

    date = jdatetime.date(1405, 3, 3)
    tray.user_events = {"1405-03-01": {"text": "keep me", "recurrence": "none",
                                       "remove_after_finish": False}}
    snapshot = dict(tray.user_events)

    tray.add_user_event(date, "will fail to persist")

    assert tray.user_events == snapshot, "in-memory state must roll back"


def test_remove_user_event_rolls_back_on_save_failure(tray, monkeypatch):
    monkeypatch.setattr(event_service_module, "save_user_events", lambda events: False)
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: None))

    key = "1405-03-01"
    tray.user_events = {key: {"text": "keep me", "recurrence": "none",
                              "remove_after_finish": False}}
    snapshot = dict(tray.user_events)

    tray.remove_user_event(jdatetime.date(1405, 3, 1))

    assert tray.user_events == snapshot


def test_background_cleanup_save_failure_stays_quiet(tray, monkeypatch):
    """EVT-7 revisited: expired-event cleanup runs from timers (startup,
    midnight, time-change, minute tick). A failed save there must roll the
    in-memory state back and LOG, never fire a modal - a modal per minute
    while the disk is down was dialog spam, not UX."""
    monkeypatch.setattr(event_service_module, "save_user_events", lambda events: False)
    notified = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: notified.append(a)))

    expired_key = "1400-01-01"
    tray.user_events = {expired_key: {"text": "old one-shot", "recurrence": "none",
                                      "remove_after_finish": True}}
    snapshot = dict(tray.user_events)

    tray._clean_expired_events()

    assert notified == [], "background cleanup must not raise a modal dialog"
    assert tray.user_events == snapshot  # rolled back, still consistent


def test_interactive_save_failure_notifies(tray, monkeypatch):
    """Interactive mutations keep the themed failure dialog: the save result
    and the UI notification are separated, not removed."""
    monkeypatch.setattr(event_service_module, "save_user_events", lambda events: False)
    notified = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: notified.append(a)))

    tray.add_user_event(jdatetime.date(1405, 3, 3), "interactive add")

    assert len(notified) == 1
    title = notified[0][1]
    assert title == "ذخیره رویدادها"


# --- UPD-6 / UPD-9 controller wiring ------------------------------------------------------


def test_noop_press_does_not_start_a_second_round(tray, monkeypatch):
    """The press lands on a busy checker: no second round starts (the _pending
    guard), but the press is still honoured by marking/queueing - see
    test_press_during_a_full_round_marks_that_round_manual."""
    monkeypatch.setattr(tray.update_checker, "check", lambda: False)
    tray._manual_update_check = False
    started, _ = _spy(tray.update_checker, "check")
    tray._check_for_updates(manual=True)
    assert started == [((), {})]  # check() was called once, and refused


def test_download_update_reuses_verified_existing_installer(tray, monkeypatch, tmp_path):
    """UPD-9: an existing, digest-verified installer skips the download."""
    import hashlib

    # Pin the payload's landing spot to the tmp tree so the reuse check is
    # deterministic (the real one is the machine's temp dir).
    monkeypatch.setattr(controller_module, "update_download_path",
                        lambda url: tmp_path / "ShamsiTraySetup-1.4.1.exe")
    destination = tmp_path / "ShamsiTraySetup-1.4.1.exe"
    payload = b"installer-bytes"
    destination.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()

    download_calls = []
    monkeypatch.setattr(tray.update_checker, "download_update",
                        lambda url, dest, sha, ver:
                        download_calls.append((url, dest, sha, ver)))
    reuse_offers = []
    monkeypatch.setattr(tray, "_on_update_downloaded",
                        lambda path, ver, sha: reuse_offers.append(path))

    tray._download_update("1.4.1", "http://x/ShamsiTraySetup-1.4.1.exe", digest)

    assert download_calls == []            # no re-download
    assert reuse_offers == [str(destination)]


def test_download_update_redownloads_on_digest_mismatch(tray, monkeypatch, tmp_path):
    import hashlib

    monkeypatch.setattr(controller_module, "update_download_path",
                        lambda url: tmp_path / "ShamsiTraySetup-1.4.1.exe")
    destination = tmp_path / "ShamsiTraySetup-1.4.1.exe"
    destination.write_bytes(b"stale bytes")

    download_calls = []
    monkeypatch.setattr(tray.update_checker, "download_update",
                        lambda *a, **k: download_calls.append(a))

    tray._download_update("1.4.1", "http://x/ShamsiTraySetup-1.4.1.exe",
                          hashlib.sha256(b"fresh").hexdigest())

    assert len(download_calls) == 1        # stale file: re-download


# --- the payload an earlier round already fetched --------------------------------------


def _seed_payload(monkeypatch, tmp_path, name: str = "ShamsiTrayPortable-9.9.9.zip"):
    """Pin the payload's landing spot to the tmp tree, with its real digest."""
    import hashlib

    payload = tmp_path / name
    payload.write_bytes(b"release bytes")
    monkeypatch.setattr(controller_module, "update_download_path", lambda url: payload)
    return payload, hashlib.sha256(b"release bytes").hexdigest()


def test_a_downloaded_payload_offers_the_apply_alone(tray, monkeypatch, tmp_path):
    """The check's two halves collapse into one card.

    Offering a download whose click would immediately answer "already here"
    costs the user a round trip through a progress card that never appears -
    and a second modal that repeats the first. The stored payload's round
    presents the apply decision alone, worded as what it is."""
    payload, digest = _seed_payload(monkeypatch, tmp_path)
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    asked = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: asked.append(a) or False))
    offer_built = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered",
                        lambda *a, **k: offer_built.append(a) or 0)

    tray._show_update_popup("9.9.9", "http://x/ShamsiTrayPortable-9.9.9.zip",
                            digest)

    assert offer_built == []                 # no three-way offer
    assert len(asked) == 1                   # one card, not the offer + apply
    title, message = asked[0][1], asked[0][2]
    assert title == "بروزرسانی آماده است"
    assert message == "بروزرسانی به نسخه 9.9.9 اعمال شود؟"
    assert not tray._update_dialog_open      # the guard is released


def test_the_ready_card_applies_the_stored_payload(tray, monkeypatch, tmp_path):
    """Applying from that one card stages the payload that is already on disk -
    quit stays the last step, after the OS accepted the updater launch."""
    payload, digest = _seed_payload(monkeypatch, tmp_path)
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", r"D:\ShamsiTrayPortable")
    order = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: True))
    monkeypatch.setattr(controller_module.portable_update, "stage_and_launch",
                        lambda app_dir, zip_path, version, sha256, from_version:
                        order.append(("stage", str(zip_path), version,
                                      sha256, from_version)))
    monkeypatch.setattr(controller_module.QApplication, "quit",
                        staticmethod(lambda: order.append("quit")))

    tray._show_update_popup("9.9.9", "http://x/ShamsiTrayPortable-9.9.9.zip",
                            digest)

    assert order == [("stage", str(payload), "9.9.9.0", digest,
                      APP_CONFIG.APP_VERSION), "quit"]


def test_the_ready_card_words_the_installer_ask_for_a_stored_setup(
        tray, monkeypatch, tmp_path):
    """An installed copy's stored setup takes the one apply ask, and the run
    record is still written before it."""
    payload, digest = _seed_payload(monkeypatch, tmp_path,
                                    "ShamsiTraySetup-9.9.9.exe")
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", False)
    asked = []
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: asked.append(a) or False))

    tray._show_update_popup("9.9.9", "http://x/ShamsiTraySetup-9.9.9.exe", digest)

    assert len(asked) == 1
    assert asked[0][1] == "بروزرسانی آماده است"
    assert asked[0][2] == "نصب‌کننده نسخه 9.9.9 اجرا شود؟"
    assert tray.settings.value(
        APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY) == str(payload)
    assert tray.settings.value(
        APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY) == "9.9.9"


def test_a_tampered_payload_is_not_reused(tray, monkeypatch, tmp_path):
    """The reuse rule is the digest, and only the digest: bytes that no longer
    match - and a release that published none - both mean a fresh download."""
    payload, digest = _seed_payload(monkeypatch, tmp_path)
    payload.write_bytes(b"tampered")
    assert tray._verified_payload(
        "http://x/ShamsiTrayPortable-9.9.9.zip", digest) == ""
    assert tray._verified_payload(
        "http://x/ShamsiTrayPortable-9.9.9.zip", "") == ""
    payload.write_bytes(b"release bytes")
    assert tray._verified_payload(
        "http://x/ShamsiTrayPortable-9.9.9.zip", digest) == str(payload)


# --- the copy that runs from a temp folder -----------------------------------------------


def test_a_copy_running_from_temp_is_not_offered_an_update(
        tray, monkeypatch, tmp_path):
    """The zip-launch case, refused where it costs nothing.

    Explorer unpacks a bundle into temp before running it, and the bundle
    carries its own portable marker, so that copy resolves as portable and
    would swap a folder Windows may delete: the app would report success
    while the zip the user actually holds never changed. The offer is the
    first seat that can answer that - and it answers before a download is
    paid for."""
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", str(tmp_path))
    notices, offered, downloads = [], [], []
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: notices.append((a, k))))
    monkeypatch.setattr(controller_module.ConfirmDialog, "exec_centered",
                        lambda *a, **k: offered.append(a) or 0)
    monkeypatch.setattr(tray, "_download_update",
                        lambda *a, **k: downloads.append(a))

    tray._show_update_popup("9.9.9", "http://x/ShamsiTrayPortable-9.9.9.zip", "sha")

    assert offered == []        # no three-way offer
    assert downloads == []      # and no bandwidth spent on it
    assert len(notices) == 1
    parent, title, message = notices[0][0]
    assert parent is None
    assert title == "بروزرسانی ممکن نیست"
    assert "zip" in message
    assert notices[0][1]["key"] == controller_module.UPDATE_CHECK_NOTICE_KEY
    assert not tray._update_dialog_open          # the guard is released


def test_the_temp_copy_apply_refuses_before_anything_is_staged(
        tray, monkeypatch, tmp_path):
    """The apply's own gate: a payload an earlier round fetched reaches the
    apply without passing the offer, and there nothing is written, launched
    or quit - the ask is not even shown."""
    payload = tmp_path / "ShamsiTrayPortable-9.9.9.zip"
    payload.write_bytes(b"release bytes")
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", str(tmp_path))
    notices = _notify_recorder(monkeypatch)
    staged, asked = [], []
    monkeypatch.setattr(controller_module.portable_update, "stage_and_launch",
                        lambda *a, **k: staged.append(a))
    monkeypatch.setattr(controller_module.ConfirmDialog, "ask",
                        staticmethod(lambda *a, **k: asked.append(a) or True))

    tray._offer_portable_apply(str(payload), "9.9.9")

    assert asked == []          # the ask is not reached
    assert staged == []         # no record, no updater launch
    assert len(notices) == 1
    assert notices[0][0][1] == "بروزرسانی ممکن نیست"
    assert notices[0][1]["key"] == controller_module.PORTABLE_APPLY_NOTICE_KEY


def test_an_extracted_copy_keeps_the_ordinary_offer(
        tray, monkeypatch, tmp_path):
    """Only a folder under temp is refused - the same tree in a normal folder
    (and every installed copy) keeps the offer it always had."""
    fake_temp = tmp_path / "fake-temp"
    fake_temp.mkdir()
    monkeypatch.setattr(pc, "temp_roots", lambda: (fake_temp,))
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    extracted = tmp_path / "ShamsiTrayPortable-9.9.9"
    extracted.mkdir()
    monkeypatch.setattr(APP_CONFIG, "APP_DIR", str(extracted))
    notices = _notify_recorder(monkeypatch)
    _answer_update_popup(tray, monkeypatch, None)

    tray._show_update_popup("9.9.9", "http://x/ShamsiTrayPortable-9.9.9.zip", "")

    assert notices == []
    assert not tray._update_dialog_open


# --- event add/remove guards -----------------------------------------------------------


def test_add_user_event_rejects_empty_text(tray):
    today = jdatetime.date.today()
    before = dict(tray.user_events)
    tray.add_user_event(today, "   ", "none", False)
    assert tray.user_events == before


def test_add_user_event_rejects_none_date(tray):
    tray.add_user_event(None, "text", "none", False)  # must not raise


def test_remove_user_event_with_no_match_is_safe(tray):
    tray.remove_user_event(jdatetime.date(1500, 1, 1))  # no matching events


# --- keyed edits through the calendar's own signals ------------------------------------


def _two_events_today(tray):
    """Today's date carrying a one-time and a monthly event, added the way the app does."""
    today = jdatetime.date.today()
    tray.add_user_event(today, "Doctor", "none", True)
    tray.add_user_event(today, "Pay bills", "monthly", False)
    return today, f"{today.year:04d}-{today.month:02d}-{today.day:02d}", f"0000-00-{today.day:02d}"


def test_editing_one_of_two_events_leaves_the_other_alone(tray):
    """End to end through the calendar: the per-event menu edits ONE of the day's
    events, so the other one must be untouched."""
    today, one_time_key, monthly_key = _two_events_today(tray)

    tray.calendar_widget.event_updated_by_key.emit(monthly_key, today, "Pay bills later",
                                                   "monthly", False, "", None)

    assert tray.user_events[monthly_key]["text"] == "Pay bills later"
    assert tray.user_events[one_time_key]["text"] == "Doctor"


def test_editing_the_one_time_event_leaves_the_monthly_one_alone(tray):
    """The same edit in the other direction. A one-time event keeps its own key on
    a recurrence-free edit, so it must not disturb the monthly event sharing the
    date - the two are separate entries, not one date-level slot."""
    today, one_time_key, monthly_key = _two_events_today(tray)
    monthly_before = dict(tray.user_events[monthly_key])

    tray.calendar_widget.event_updated_by_key.emit(one_time_key, today, "Doctor checkup",
                                                   "none", False, "", None)

    assert tray.user_events[one_time_key]["text"] == "Doctor checkup"
    assert tray.user_events[one_time_key]["recurrence"] == "none"
    assert tray.user_events[monthly_key] == monthly_before
    assert set(tray.user_events) == {one_time_key, monthly_key}


def test_an_unconfirmed_merge_leaves_both_events_alone(tray):
    """The user said no, so the calendar emits no merge target at all. The edit
    would land on the monthly event's key, and must be refused rather than
    silently overwriting it."""
    today, one_time_key, monthly_key = _two_events_today(tray)
    before = {key: dict(entry) for key, entry in tray.user_events.items()}

    tray.calendar_widget.event_updated_by_key.emit(one_time_key, today, "Doctor",
                                                   "monthly", False, "", None)

    assert tray.user_events == before
    assert set(tray.user_events) == {one_time_key, monthly_key}


def test_deleting_one_of_two_events_leaves_the_other_alone(tray):
    _today, one_time_key, monthly_key = _two_events_today(tray)

    tray.calendar_widget.event_removed_by_key.emit(monthly_key)

    assert monthly_key not in tray.user_events
    assert one_time_key in tray.user_events


def test_a_confirmed_merge_lands_as_one_entry(tray):
    """The calendar's merge ask resolves to a single entry carrying both texts."""
    today, one_time_key, monthly_key = _two_events_today(tray)

    tray.calendar_widget.event_updated_by_key.emit(one_time_key, today, "Doctor",
                                                   "monthly", False, monthly_key, None)

    assert set(tray.user_events) == {monthly_key}
    assert tray.user_events[monthly_key]["text"] == "Pay bills\nDoctor"
    assert tray.user_events[monthly_key]["recurrence"] == "monthly"


def test_a_merge_of_identical_text_never_repeats_the_line(tray):
    """Both events already carry the same text: the merge must land on that one
    line, not on the line twice."""
    today, one_time_key, monthly_key = _two_events_today(tray)
    tray.user_events[one_time_key]["text"] = "Pay bills"

    tray.calendar_widget.event_updated_by_key.emit(one_time_key, today, "Pay bills",
                                                   "monthly", False, monthly_key, None)

    assert set(tray.user_events) == {monthly_key}
    assert tray.user_events[monthly_key]["text"] == "Pay bills"
    assert "Pay bills\nPay bills" not in tray.user_events[monthly_key]["text"]


def test_a_merge_onto_a_yearly_event_keeps_the_yearly_one(tray):
    """The other reachable merge: a monthly event moved onto a yearly one on the
    same date. The event already sitting on the date survives as the entry, with
    its own recurrence, and the two texts combine."""
    today, one_time_key, monthly_key = _two_events_today(tray)
    tray.add_user_event(today, "Dentist", "yearly", False)
    yearly_key = f"0000-{today.month:02d}-{today.day:02d}"

    tray.calendar_widget.event_updated_by_key.emit(monthly_key, today, "Pay bills + pharmacy",
                                                   "yearly", False, yearly_key, None)

    assert set(tray.user_events) == {one_time_key, yearly_key}
    assert tray.user_events[yearly_key]["text"] == "Dentist\nPay bills + pharmacy"
    assert tray.user_events[yearly_key]["recurrence"] == "yearly"


def test_update_user_event_by_key_is_safe_for_an_unknown_key(tray):
    """An expired or already-removed key must not raise, and must not refresh."""
    tray.user_events = {}
    tray.update_user_event_by_key("1405-01-01", jdatetime.date(1405, 1, 1), "ghost")
    assert tray.user_events == {}


def test_user_events_setter_survives_assigning_the_store_itself(tray):
    """The setter's contract invites ``tray.user_events = tray.user_events`` -
    the getter hands back the live store - so clearing before updating from that
    same dict would wipe it, and the next save would persist the wipe."""
    tray.user_events = {"1405-01-01": {"text": "keep me", "recurrence": "none",
                                       "remove_after_finish": False}}
    live_store = tray.user_events

    tray.user_events = tray.user_events

    assert tray.user_events is live_store
    assert tray.user_events == {"1405-01-01": {"text": "keep me", "recurrence": "none",
                                               "remove_after_finish": False}}


def test_update_user_event_by_key_rolls_back_on_save_failure(tray, monkeypatch):
    monkeypatch.setattr(event_service_module, "save_user_events", lambda events: False)
    monkeypatch.setattr(controller_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: None))
    today, _one_time_key, monthly_key = _two_events_today(tray)
    snapshot = dict(tray.user_events)

    tray.calendar_widget.event_updated_by_key.emit(monthly_key, today, "will fail",
                                                   "monthly", False, "", None)

    assert tray.user_events == snapshot


# --- reminder editor prefill (the settings-backed reader/writer pair) -----------------

def test_reminder_prefill_reads_only_a_complete_valid_pair(tray):
    """Half a pair answers None, and a junk pair answers None - never a half
    reminder for the editor to pre-check."""
    assert tray.reminder_prefill() is None
    tray.settings.setValue(APP_CONFIG.REMINDERS_LAST_TIME_SETTING_KEY, "09:00")
    assert tray.reminder_prefill() is None          # the lead is missing
    tray.settings.setValue(APP_CONFIG.REMINDERS_LAST_LEAD_SETTING_KEY, 1)
    assert tray.reminder_prefill() == {"days_before": 1, "time": "09:00"}
    tray.settings.setValue(APP_CONFIG.REMINDERS_LAST_TIME_SETTING_KEY, "9:70")
    assert tray.reminder_prefill() is None          # the clock is unusable


def test_note_reminder_prefill_ignores_a_junk_shape(tray):
    tray.note_reminder_prefill({"days_before": "1", "time": "09:00"})
    assert tray.reminder_prefill() is None
    tray.note_reminder_prefill({"days_before": 1, "time": 900})
    assert tray.reminder_prefill() is None


def test_note_reminder_prefill_roundtrips_through_the_settings(tray):
    tray.note_reminder_prefill({"days_before": 3, "time": "07:15"})
    assert tray.settings.value(APP_CONFIG.REMINDERS_LAST_TIME_SETTING_KEY) == "07:15"
    assert tray.settings.value(APP_CONFIG.REMINDERS_LAST_LEAD_SETTING_KEY) == 3


def test_note_reminder_prefill_carries_the_daily_flag(tray):
    """A chain habit survives into the next add's prefill: the flag rides
    beside the pair, and a plain save after a chain one clears it."""
    tray.note_reminder_prefill({"days_before": 14, "time": "09:00",
                                REMINDER_DAILY_FIELD: True})
    assert tray.reminder_prefill() == {"days_before": 14, "time": "09:00",
                                       REMINDER_DAILY_FIELD: True}
    tray.note_reminder_prefill({"days_before": 2, "time": "08:00"})
    assert tray.reminder_prefill() == {"days_before": 2, "time": "08:00"}


def test_reminder_prefill_tolerates_the_old_format_and_a_junk_flag(tray):
    """Settings written before the daily key existed (or by hand with junk in
    it) read as a plain pair - the prefill degrades, it never dies."""
    tray.settings.setValue(APP_CONFIG.REMINDERS_LAST_TIME_SETTING_KEY, "09:00")
    tray.settings.setValue(APP_CONFIG.REMINDERS_LAST_LEAD_SETTING_KEY, 14)
    assert tray.reminder_prefill() == {"days_before": 14, "time": "09:00"}
    tray.settings.setValue(APP_CONFIG.REMINDERS_LAST_DAILY_SETTING_KEY, "yes")
    assert tray.reminder_prefill() == {"days_before": 14, "time": "09:00"}


def test_a_saved_reminder_rides_into_the_store_and_the_prefill(tray):
    today = jdatetime.date.today()
    key = f"{today.year:04d}-{today.month:02d}-{today.day:02d}"
    tray.add_user_event(today, "با یادآوری", "none", False,
                        reminder={"days_before": 1, "time": "09:00"})
    assert tray.user_events[key][REMINDER_FIELD] == {"days_before": 1, "time": "09:00"}
    assert tray.reminder_prefill() == {"days_before": 1, "time": "09:00"}


def test_a_keyed_edit_with_a_reminder_notes_the_prefill(tray):
    today = jdatetime.date.today()
    key = f"{today.year:04d}-{today.month:02d}-{today.day:02d}"
    tray.add_user_event(today, "Doctor", "none", False)
    tray.update_user_event_by_key(key, today, "Doctor", "none", False,
                                  reminder={"days_before": 0, "time": "08:30"})
    assert tray.reminder_prefill() == {"days_before": 0, "time": "08:30"}


def test_a_reminderless_save_leaves_the_last_prefill_alone(tray):
    """The prefill remembers the last reminder USED, not the last save: adding
    a plain event must not wipe what the previous reminder seeded."""
    today = jdatetime.date.today()
    tray.add_user_event(today, "با یادآوری", "none", False,
                        reminder={"days_before": 1, "time": "09:00"})
    tray.add_user_event(today - datetime.timedelta(days=1), "ساده", "none", False)
    assert tray.reminder_prefill() == {"days_before": 1, "time": "09:00"}


def test_a_merge_lands_with_the_edited_reminder_and_notes_it(tray):
    """The merge folds the edited entry into the target: the EDITED event's
    reminder wins, like remove_after_finish, and the prefill follows it."""
    today, one_time_key, monthly_key = _two_events_today(tray)
    tray.calendar_widget.event_updated_by_key.emit(one_time_key, today, "Doctor",
                                                   "monthly", False, monthly_key,
                                                   {"days_before": 2, "time": "07:45"})
    assert tray.user_events[monthly_key][REMINDER_FIELD] == \
        {"days_before": 2, "time": "07:45"}
    assert tray.reminder_prefill() == {"days_before": 2, "time": "07:45"}


def test_a_merge_without_a_reminder_drops_the_target_one(tray):
    """The merged entry is rebuilt from the edit: a target that carried a
    reminder of its own loses it when the edit has none."""
    today, one_time_key, monthly_key = _two_events_today(tray)
    tray.user_events[monthly_key][REMINDER_FIELD] = {"days_before": 1, "time": "09:00"}
    tray.calendar_widget.event_updated_by_key.emit(one_time_key, today, "Doctor",
                                                   "monthly", False, monthly_key, None)
    assert REMINDER_FIELD not in tray.user_events[monthly_key]


# --- import collision confirmation (EVT-5 / #1) -----------------------------------------


def _entry(text, recurrence="none", remove_after_finish=False):
    return {"text": text, "recurrence": recurrence, "remove_after_finish": remove_after_finish}


# --- download dialog duplicate guard (#3) ------------------------------------------------


def test_download_update_ignored_while_download_in_progress(tray, monkeypatch):
    """(#3) A second download request must not even CREATE a progress dialog:
    the live one owns the progress, and a second card would freeze forever."""
    monkeypatch.setattr(tray.update_checker, "is_downloading", lambda: True)

    class MustNotBuild:
        def __init__(self, *a, **k):
            raise AssertionError("dialog must not be created while a download runs")

    monkeypatch.setattr(controller_module, "DownloadUpdateDialog", MustNotBuild)
    calls = []
    monkeypatch.setattr(tray.update_checker, "download_update",
                        lambda *a, **k: calls.append(a))

    tray._download_update("1.4.1", "http://x/ShamsiTraySetup-1.4.1.exe", "a" * 64)

    assert calls == []


def test_download_update_rejected_request_closes_dialog(tray, monkeypatch):
    """Defense in depth: if the request is ever rejected after the dialog was
    built, the freshly opened dialog is dismissed instead of orphaned."""
    canceled_slots = []

    class FakeDialog:
        def __init__(self, version, parent=None, screen=None):
            self.screen = screen
            self.shown = False
            self.dismissed = False
            self.size = (340, 120)  # what adjustSize() would measure on the card
            self.pos = None
            self.canceled = type("Signal", (), {
                "connect": staticmethod(lambda slot: canceled_slots.append(slot))})()
            self.hide_requested = type("Signal", (), {
                "connect": staticmethod(lambda slot: None)})()

        def adjustSize(self):
            pass

        def width(self):
            return self.size[0]

        def height(self):
            return self.size[1]

        def move(self, x, y):
            # The tray-owned card centers itself with no parent: the recorded
            # move must sit on the work area of the screen the tray hands over.
            self.pos = (x, y)

        def show(self):
            self.shown = True

        def dismiss(self):
            self.dismissed = True

        def deleteLater(self):
            self.deleted = True

    dialog = FakeDialog("1.4.1")
    fake_geo = QRect(2000, 0, 1920, 1040)
    fake_screen = _FakeScreen(fake_geo)

    def _build_dialog(version, parent=None, screen=None):
        dialog.screen = screen
        return dialog

    monkeypatch.setattr(controller_module, "DownloadUpdateDialog", _build_dialog)
    monkeypatch.setattr(tray, "_tray_screen", lambda: fake_screen)
    monkeypatch.setattr(tray.update_checker, "is_downloading", lambda: False)
    monkeypatch.setattr(tray.update_checker, "download_update", lambda *a, **k: False)

    tray._download_update("1.4.1", "http://x/ShamsiTraySetup-1.4.1.exe", "a" * 64)

    # The recorded move is the real centering: on the work area of the screen
    # the tray hands over.
    assert dialog.pos == (fake_geo.center().x() - 340 // 2,
                          fake_geo.center().y() - 120 // 2)
    assert dialog.shown and dialog.dismissed
    assert dialog.deleted  # the closed card's widgets are released at its end
    assert dialog.screen == tray._tray_screen()
    assert tray._download_dialog is None
