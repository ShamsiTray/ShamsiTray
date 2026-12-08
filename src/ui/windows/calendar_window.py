"""
Persian Calendar Widget
-----------------------

This module defines `PersianCalendarWidget`, the main calendar view of the
application. It displays a month grid of Jalali dates and handles user
interaction for navigation, date selection, and event management.
"""
import datetime
import time
from dataclasses import dataclass
from html import escape
from typing import Callable, Dict, List, Optional, Tuple

import jdatetime
from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QKeyEvent
from PySide6.QtWidgets import (QApplication, QBoxLayout, QGridLayout,
                               QHBoxLayout, QLabel, QSizePolicy, QWidgetAction,
                               QVBoxLayout, QWidget)

from config import APP_CONFIG
from utils.date_utils import (describe_date_distance, days_in_jalali_month,
                              format_distance_breakdown, format_distance_total,
                              format_jalali_long, persian_month_name,
                              to_persian_digits)
from utils.event_io import (RECURRENCE_MODES, RECURRENCE_NONE, REMINDER_FIELD,
                            ask_is_stale, events_for_date, events_for_key,
                            events_on_date, keys_matching_date,
                            recurrence_of_key, recurrences_on_date,
                            target_key_for, truncate_preview)
from utils.logger import setup_logging
from utils.ui_helpers import (FocusRingButton, clamp_popup_to_work_area,
                              contrast_ratio, focus_next_within, legible_on,
                              mix_colors, nav_button_stylesheet,
                              rgba_string, win32_set_topmost)
from ui.widgets.arrow_navigation import (ArrowMember, ArrowRow,
                                         install_arrow_rows)
from ui.widgets.calendar_day_cell import (CalendarDateAction, CalendarDayCell,
                                          CalendarGrid, CalendarHeaderAction,
                                          ClickableLabel, recurrence_suffix)
from ui.widgets.tooltip import FocusTooltipButton
from ui.widgets.confirm_card import EVENT_PREVIEW_MARGIN_PX
from ui.widgets.confirm_overlay import ConfirmOverlay
from ui.widgets.overlay_blocker import OverlayBlocker
from ui.widgets.go_to_date import GoToDateWindow
from ui.widgets.event_input import (EventInputWidget, delete_confirmation_message,
                                   recurrence_label)
from ui.widgets.menu_widgets import MenuActionWidget, PlainMenu
from .base_window import BaseFramelessWindow

logger = setup_logging(__name__)


# The calendar editor's unsaved input survives its popup in memory only, and
# only for the session: half an hour after the popup took it away, the user has
# moved on and a card reopening old work would be in the way.
EVENT_EDITOR_DRAFT_TTL_MS = 30 * 60 * 1000


@dataclass
class DayStyle:
    """A data class to hold styling properties for a calendar day label."""
    text_color: str
    background_color: str = "transparent"
    hover_background_color: str = "transparent"
    border_style: str = "none"
    font_size: int = APP_CONFIG.FONT_SIZE_LABEL
    tooltip: str = ""
    hover_text_color: Optional[str] = None


class _InputModalityFilter(QObject):
    """Remember whether the calendar's last input came from keyboard or pointer.

    Overlays and their return-focus restore happen after either a key press
    (Delete on a focused day, Escape in a card) or a pointer click (a menu row,
    a button), and the focus-ring machinery distinguishes the two by focus
    reason. The watcher sees every input event in the calendar's own tree -
    including the popup menus and the go-to-date child window - so the focus
    handoff keeps the user's input modality without the ring painting on
    mouse-only paths."""

    def __init__(self, calendar: "PersianCalendarWidget"):
        super().__init__(calendar)
        self._calendar = calendar
        self._keyboard = False

    def reset(self) -> None:
        self._keyboard = False

    def keyboard_driven(self) -> bool:
        return self._keyboard

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype == QEvent.Type.KeyPress:
            if self._belongs_to_calendar(obj):
                self._keyboard = True
        elif etype in (QEvent.Type.MouseButtonPress,
                       QEvent.Type.MouseButtonDblClick,
                       QEvent.Type.Wheel):
            if self._belongs_to_calendar(obj):
                self._keyboard = False
        return False

    def _belongs_to_calendar(self, obj) -> bool:
        # Popup menus and child windows are separate native windows, so
        # isAncestorOf() answers False for them; their Qt parent chain still
        # walks back to the calendar.
        widget = obj if isinstance(obj, QWidget) else None
        while widget is not None:
            if widget is self._calendar:
                return True
            widget = widget.parentWidget()
        return False


class PersianCalendarWidget(BaseFramelessWindow):
    """Main calendar widget displaying a month of Persian (Jalali) dates."""
    ROWS, COLS = 6, 7
    # Opened from the tray, this is a flyout rather than a form: with
    # always-on-top switched off, a click outside it dismisses it.
    CLOSE_ON_OUTSIDE_CLICK_WHEN_UNPINNED = True
    # The editor overlay lives inside the popup's own fixed footprint - the
    # window never re-sizes for it. Its top edge clears the drag strip and
    # the sides split the leftover evenly; the card floats over the dimmed
    # grid within this margin band.
    EDITOR_SIDE_PAD_PX = 20
    EDITOR_TOP_PAD_PX = APP_CONFIG.DRAGGABLE_AREA_HEIGHT
    EDITOR_BOTTOM_PAD_PX = 8
    event_added = Signal(object, str, str, bool, object)  # jdate, text, recurrence, remove_after_finish, reminder
    # key-scoped edit: key, jdate, text, recurrence, remove_after_finish, merge_into, reminder
    # (merge_into is empty unless the user confirmed folding this edit into the
    # event already living on the key the edit would land on; reminder is the
    # canonical dict or None - the save's reminder always wins)
    event_updated_by_key = Signal(str, object, str, str, bool, str, object)
    event_removed = Signal(object)
    event_removed_by_key = Signal(str)
    # The popup is gone: the reminder card it was hiding can come back up.
    # Emitted from hideEvent, the one path every dismissal (close, outside
    # click, programmatic hide) funnels through.
    popup_hidden = Signal()

    def __init__(self, holidays_cache: dict, user_events: dict,
                 reminder_prefill: Optional[Callable[[], Optional[dict]]] = None):
        super().__init__()
        # The popup body is the keyboard's seat while it is open (see
        # showEvent), but it must not TAKE focus on a click inside one of its
        # overlays: a ClickFocus ancestor would steal the keyboard from the
        # editor's text box when its title or a label is clicked. Programmatic
        # focus still works on NoFocus.
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._modality_watcher = _InputModalityFilter(self)
        self._modality_filter_installed = False
        self.holidays_cache = holidays_cache
        self.user_events = user_events
        # The editor's add-mode prefill provider, handed to the widget in
        # _setup_ui; read fresh at each editor open.
        self._reminder_prefill = reminder_prefill

        self.current_date = jdatetime.date.today()
        self.display_date = self.current_date
        self.selected_date = self.current_date
        self.editing_date: Optional[jdatetime.date] = None
        self.go_to_window: Optional[GoToDateWindow] = None
        # Qt emits this object's destroyed() before it deletes the children, so this
        # flag lets the go-to handler tell "that window died" from "we are all going
        # away". It is a lambda on purpose: a bound method whose receiver is the
        # object being destroyed is not called, a free function is.
        self._is_being_destroyed = False
        self.destroyed.connect(lambda *_: setattr(self, "_is_being_destroyed", True))

        self.day_labels: List[List[ClickableLabel]] = []
        self._show_gregorian_mdy = True
        # Whether this popup currently holds the topmost band for an open
        # sub-window it claimed itself (always-on-top is off). See
        # ``_sync_sub_window_topmost``.
        self._band_applied = False
        # Set while ``set_always_on_top`` flips the native flags: the child
        # hide/show reports that produces are not user actions.
        self._in_setting_change = False
        # The editor's unsaved input, kept for this session only when the popup
        # goes away under it (see ``_capture_editor_draft``). The clock is a
        # seam so the expiry is testable without waiting for it.
        self._editor_draft: Optional[dict] = None
        self._draft_clock: Callable[[], float] = time.monotonic
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.setInterval(EVENT_EDITOR_DRAFT_TTL_MS)
        self._draft_timer.timeout.connect(self._expire_editor_draft)

        self._setup_ui()
        QWidget.setTabOrder(self, self.right_arrow_btn)
        QWidget.setTabOrder(self.right_arrow_btn, self.month_year_control)
        QWidget.setTabOrder(self.month_year_control, self.left_arrow_btn)
        QWidget.setTabOrder(self.left_arrow_btn, self.today_btn)
        QWidget.setTabOrder(self.today_btn, self.gregorian_date_label)
        self._install_arrow_maps()
        self.update_styles()
        self.fill_calendar_grid()
        self.add_keyboard_shortcut("Ctrl+G", self._go_to_shortcut)
        self.add_keyboard_shortcut("Ctrl+PgUp", self._previous_year_shortcut)
        self.add_keyboard_shortcut("Ctrl+PgDown", self._next_year_shortcut)

    def _install_arrow_maps(self) -> None:
        """The popup's declared lines: the header and
        the sub-bar each walk as one line, and the vertical edges are pinned
        to the control the map names instead of a nearest-centre guess. The
        date grid keeps its own day/week walk and is in neither line."""
        self._arrow_group = install_arrow_rows(self, [
            ArrowRow(self.left_arrow_btn,
                     ArrowMember(self.month_year_control, down=self.today_btn),
                     ArrowMember(self.right_arrow_btn, down=self.today_btn)),
            ArrowRow(ArrowMember(self.gregorian_date_label,
                                 up=self.left_arrow_btn),
                     ArrowMember(self.today_btn, up=self.right_arrow_btn)),
        ])

    def _go_to_shortcut(self):
        if not self.has_open_sub_window():
            self._open_go_to_date_window()

    def _previous_year_shortcut(self):
        self._year_shortcut(Qt.Key.Key_PageUp)

    def _next_year_shortcut(self):
        self._year_shortcut(Qt.Key.Key_PageDown)

    def _year_shortcut(self, key):
        if self.has_open_sub_window():
            return
        cell = next((cell for row in self.day_labels for cell in row
                     if cell.focusPolicy() & Qt.FocusPolicy.TabFocus), None)
        if cell is not None:
            self.navigate_day_focus(cell, QKeyEvent(
                QEvent.Type.KeyPress, key, Qt.KeyboardModifier.ControlModifier))

    def has_open_sub_window(self) -> bool:
        """The popup's own editing surfaces are unfinished work, not lost focus.

        The event editor and the confirm cards are child widgets and the
        go-to-date window is this popup's dialog, so none of them can dismiss
        the calendar on an outside click: that would close the calendar under
        the user's half-written event or pending answer. The hook ends the
        protection with the sub-window (``BaseFramelessWindow.changeEvent``).
        """
        return (self.event_input_widget.isVisible()
                or (self.go_to_window is not None
                    and self.go_to_window.isVisible())
                or (self._active_overlay is not None
                    and self._active_overlay.isVisible()))

    # --- the band an open sub-window needs -----------------------------------------

    @property
    def sub_window_topmost(self) -> bool:
        """Whether the popup holds the temporary topmost band itself.

        True only while an open sub-window needs the popup to stay above other
        windows AND the user's setting is off (a pinned popup's band comes from
        its own window flag)."""
        return self._band_applied

    def _sync_sub_window_topmost(self) -> None:
        """Keep the popup above other programs while its sub-window is open.

        An unpinned popup is a flyout: another window covering it reads as
        "it closed", and the tray click that follows closes it for real -
        taking the editor's half-written event with it. While one of its own
        sub-windows is open the popup therefore joins the topmost band for as
        long as that surface lives, and leaves the band exactly when the last
        one closes (the user's setting is never touched). Pinned, the popup is
        already there through its own flag and nothing here runs.

        Called from the sub-windows' own Show/Hide events (one filter, so no
        open/close path can forget it), from ``showEvent`` (a restored draft
        opens its editor over a window that is only now visible), and from
        ``set_always_on_top`` (which hands the band back to Qt's flag).
        """
        wanted = self.has_open_sub_window() and not self._always_on_top
        if self._in_setting_change:
            return
        if wanted and not self._band_applied and self.isVisible():
            self._band_applied = True
            win32_set_topmost(int(self.winId()), True)
        elif not wanted and self._band_applied:
            self._band_applied = False
            win32_set_topmost(int(self.winId()), False)

    def _watch_sub_windows(self, *widgets) -> None:
        """Route a sub-window's show/hide through ``_sync_sub_window_topmost``."""
        for widget in widgets:
            widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            self._sync_sub_window_topmost()
        return super().eventFilter(obj, event)

    # --- the editor's session draft ------------------------------------------------

    def _capture_editor_draft(self) -> None:
        """Keep the editor's unsaved input when the popup goes away under it.

        The popup is a flyout: a tray click, a window covering it or a setting
        flip closes it and the editor inside it, and losing the typed event
        there is the user's complaint. Anything typed is kept for this session
        only (never written to disk) and handed back on the next open. The
        explicit save and cancel mean "done with this" and clear it instead
        (``_hide_event_input_widget``), so this runs only where the popup tore
        the editor down. One slot: the newest unsaved editor wins it."""
        editor = self.event_input_widget
        if not editor.isVisible() or self.editing_date is None:
            return
        state = editor.editor_state()
        if not str(state.get("text", "")).strip():
            # An empty editor holds nothing to lose, and reopening it would
            # greet the user with a blank card they never asked for.
            return
        self._editor_draft = {
            "date": self.editing_date,
            "key": self._editing_event_key,
            "state": state,
            "saved_at": self._draft_clock(),
        }
        self._draft_timer.start()

    def _restore_editor_draft(self) -> None:
        """Reopen the editor on the draft the last open's popup took away.

        Runs from ``showEvent``: the draft is the whole point of the next open,
        so it is restored before the user can start anything else. The editor
        loads through its normal open flow, so every gate - the past-date
        verdict for a day that went by overnight, the late-reminder block, the
        modes the date has since spent - re-derives exactly as for a hand-made
        pick. A draft is consumed here: what happens next is the editor's own
        state, and a fresh capture (or a save/cancel) owns the slot again."""
        draft, self._editor_draft = self._editor_draft, None
        self._draft_timer.stop()
        if draft is None:
            return
        age_ms = (self._draft_clock() - draft["saved_at"]) * 1000.0
        if age_ms >= EVENT_EDITOR_DRAFT_TTL_MS:
            self._draft_timer.stop()
            return
        if self.event_input_widget.isVisible():
            # Something newer is already open (the host opened an editor over
            # its own show): the draft must never replace live work.
            self._editor_draft = draft
            return
        date, key = draft["date"], draft["key"]
        if key is not None:
            entry = self.user_events.get(key)
            if not isinstance(entry, dict):
                # The event the draft was editing is gone; an edit with no
                # subject would save onto a key nobody owns.
                self._draft_timer.stop()
                return
            self._show_event_input_for_specific(date, key, entry)
        else:
            self._show_event_input_widget(date)
        if not self.event_input_widget.isVisible():
            # The add gate refused (the date now holds every recurrence): the
            # draft has nowhere to land, and keeping it would resurrect it on
            # some later open.
            self._draft_timer.stop()
            return
        self.event_input_widget.apply_editor_state(draft["state"])
        self.editing_date = date
        self._editing_event_key = key
        self._fit_event_editor()
        # The restore keeps the card's own entry point: the text comes back,
        # but the caret waits for the user to Tab into the box like any other
        # open.
        self.event_input_widget.focus_entry()

    def _expire_editor_draft(self) -> None:
        """The session draft's half hour is up: drop it and say nothing."""
        if self._editor_draft is None:
            return
        self._editor_draft = None

    def _clear_editor_draft(self) -> None:
        """A finished edit (save or the user's cancel) leaves nothing behind."""
        self._editor_draft = None
        self._draft_timer.stop()

    def set_always_on_top(self, enabled: bool) -> None:
        # The flag change hides and re-shows the native window, and Qt reports
        # every child as hidden/shown with it: those reports are not the user
        # opening or closing a surface, so they must not move the band.
        self._in_setting_change = True
        try:
            super().set_always_on_top(enabled)
        finally:
            self._in_setting_change = False
        # Qt's own flag now owns the band: forget the temporary claim without
        # taking away what the user just asked for, then re-derive it.
        self._band_applied = False
        self._sync_sub_window_topmost()

    def showEvent(self, event):
        super().showEvent(event)
        self._modality_watcher.reset()
        app = QApplication.instance()
        if app is not None and not self._modality_filter_installed:
            app.installEventFilter(self._modality_watcher)
            self._modality_filter_installed = True
        # Nothing is ringed when the popup opens: the body takes the
        # keyboard, so a surface that closes returns it here rather than
        # to the month arrow Qt would have focused.
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        # A draft restored on open shows its editor right after this window, and
        # a popup that was hidden while it held the band comes back without it.
        self._sync_sub_window_topmost()
        self._restore_editor_draft()

    def hideEvent(self, event):
        """Override hideEvent to also close the 'Go To Date' window and its overlay,
        so a stale overlay can never eat mouse input after the calendar reopens.
        Any open event editor and the custom tooltip are dismissed as well:
        both outlive their parent window otherwise (the tooltip is a separate
        top-level window and would keep floating over other applications)."""
        app = QApplication.instance()
        if app is not None and self._modality_filter_installed:
            app.removeEventFilter(self._modality_watcher)
            self._modality_filter_installed = False
        # First, while the editor is still up: whatever tore this popup down
        # (a tray click, a covered window, the setting flip) must not take the
        # user's half-written event with it.
        self._capture_editor_draft()
        if self.go_to_window and self.go_to_window.isVisible():
            self.go_to_window.close()
        if self.event_input_widget.isVisible():
            self.event_input_widget.hide()
            self.editing_date = None
            # The key decides which event a save touches, so it must not outlive
            # the editor it belongs to.
            self._editing_event_key = None
        # A confirmation in flight dies with the popup, and its pending deletion
        # with it: leaving the date set would let a later choice remove an event
        # the user was no longer looking at.
        self._dismiss_active_overlay()
        self.overlay_blocker.hide()
        # Nothing is left to hand the keyboard back to on the next open.
        self._surface_return_focus = None
        # A hidden popup must not keep the temporary band its sub-window had.
        self._sync_sub_window_topmost()
        self._cancel_day_tooltips()
        super().hideEvent(event)
        # Last: every teardown above has settled, so a listener that raises
        # another window cannot race a half-hidden popup.
        self.popup_hidden.emit()

    def _dismiss_active_overlay(self):
        """Hide whichever confirm overlay is up and forget any pending action.

        Idempotent, and the single teardown path: a hidden calendar must never
        come back with a dimmed grid or a confirmation waiting for an answer.
        Relies on an overlay being the only thing that dims the grid, so the
        blocker goes down with it.
        """
        overlay, self._active_overlay = self._active_overlay, None
        previous, self._overlay_return_focus = self._overlay_return_focus, None
        self._pending_remove = None
        self._pending_remove_key = None
        self._pending_remove_subjects = {}
        self._pending_merge = None
        if overlay is not None:
            overlay.hide()
            self.overlay_blocker.hide()
            self._restore_popup_focus(previous)
        # Re-derive after clearing the pointer: an already-hidden overlay
        # fires no Hide event, and the band must not outlive the surface.
        self._sync_sub_window_topmost()

    def _remember_surface_focus(self):
        """Remember the control a surface is about to cover.

        Only the outermost surface captures: an ask the editor raises (the
        replace/merge card) keeps its own slot, so the keyboard still ends up
        where the user was before the first surface opened.
        """
        if self._surface_return_focus is None:
            self._surface_return_focus = self.focusWidget()

    def _restore_popup_focus(self, previous):
        """Settle the keyboard where a closed surface found it.

        Qt hands focus to the next widget in the tab chain whenever the
        focused child is hidden, and reports that move as a Tab walk - the
        ring then paints on whatever it picked (the month arrow after a
        mouse-only close). Re-setting an ALREADY focused widget changes
        nothing, so the restore clears first: the focus-in that follows is a
        real one and carries the non-keyboard reason.
        """
        if not self.isVisible():
            return
        try:
            usable = (previous is not None and previous.isVisible()
                      and previous.isEnabled())
        except RuntimeError:
            usable = False
        target = previous if usable else self
        target.clearFocus()
        target.setFocus(self._focus_reason_for_input())

    def _focus_reason_for_input(self) -> Qt.FocusReason:
        """Keyboard-driven focus shows its ring; pointer-driven stays quiet."""
        if self._modality_watcher.keyboard_driven():
            return Qt.FocusReason.ShortcutFocusReason
        return Qt.FocusReason.OtherFocusReason

    def _present_overlay(self, overlay: ConfirmOverlay):
        """Dim the grid and raise ``overlay`` in the middle of the popup."""
        self._overlay_return_focus = self.focusWidget()
        self._active_overlay = overlay
        self.overlay_blocker.present()
        overlay.center_in(self)
        overlay.show()
        overlay.raise_()
        # The keyboard starts on the card's leading action so Enter agrees -
        # the user opened this card on purpose (the Delete key, a row's trash
        # action). Esc still declines, and so does Tab -> «انصراف».
        (overlay.confirm_button or overlay.cancel_button).setFocus(
            self._focus_reason_for_input())

    def focusNextPrevChild(self, forward):
        root = self._active_overlay
        if root is None and self.go_to_window is not None and self.go_to_window.isVisible():
            root = self.go_to_window
        if root is None and self.event_input_widget.isVisible():
            root = self.event_input_widget
        if root is not None and root.isVisible():
            return focus_next_within(root, forward)
        leaving_grid = isinstance(self.focusWidget(), CalendarDayCell)
        moved = super().focusNextPrevChild(forward)
        if leaving_grid and not isinstance(self.focusWidget(), CalendarDayCell):
            dates = {cell.jalali_date: cell for row in self.day_labels for cell in row}
            preferred = (self.selected_date if self.selected_date in dates else
                         self.current_date if self.current_date in dates else
                         self.display_date)
            self._set_grid_tab_stop(dates[preferred])
        return moved

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if self._active_overlay is not None:
                overlay = self._active_overlay
                (overlay.cancel_button or overlay.confirm_button).click()
            elif self.go_to_window is not None and self.go_to_window.isVisible():
                self.go_to_window.close()
            elif self.event_input_widget.isVisible():
                self.event_input_widget.canceled.emit()
            else:
                self.hide()
            event.accept()
            return
        super().keyPressEvent(event)

    def _present_notice(self, title: str, message: str = "", *, detail: str = "",
                        danger: bool = False, glyph: Optional[str] = None):
        """Show a read-only notice in the popup, re-worded for this use.

        Both callers - the distance readout and a confirmation that had to be
        dropped - are things the user can only acknowledge, and keeping the card
        inside the popup matters: a top-level dialog would take the activation an
        unpinned calendar closes on. Pending day tooltips are cancelled here
        because the tooltip is its own top-level window and would float over the
        card.
        """
        self._cancel_day_tooltips()
        self._notice_overlay.apply_notice(title, message, detail=detail,
                                          danger=danger, glyph=glyph)
        self._present_overlay(self._notice_overlay)

    def _cancel_day_tooltips(self):
        """Kill every pending cell tooltip (and hide the shared tooltip window).

        Closing a day-cell context menu re-arms the cell under the cursor, and a
        hover delay later its tooltip pops on top of whatever opened in between
        - reported floating over the event editor (holiday reason over the
        add-event panel) and over the delete confirmation alike. Called whenever
        a modal surface opens over the grid and when the window itself hides."""
        for row in self.day_labels:
            for cell in row:
                cell.cancel_pending_tooltip()

    def set_user_events(self, user_events: dict):
        self.user_events = user_events
        self.fill_calendar_grid()

    def set_holidays(self, holidays_cache: dict):
        self.holidays_cache = holidays_cache
        self.fill_calendar_grid()

    def _setup_ui(self):
        self.setFixedSize(APP_CONFIG.CALENDAR_WIDTH, APP_CONFIG.CALENDAR_HEIGHT)
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(15, 10, 15, 10)
        main_layout.setSpacing(0)
        main_layout.addLayout(self._create_header())
        main_layout.addLayout(self._create_gregorian_bar())
        self.weekdays_layout = self._create_weekdays_header()
        main_layout.addLayout(self.weekdays_layout)
        self.calendar_grid = CalendarGrid()
        self.calendar_grid.setAccessibleName("تقویم")
        self.calendar_grid.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.calendar_grid_layout = self._create_calendar_grid()
        self.calendar_grid.setLayout(self.calendar_grid_layout)
        main_layout.addWidget(self.calendar_grid)

        self.overlay_blocker = OverlayBlocker(self)

        # Confirmation surfaces are part of the popup, not windows over it: no
        # drag, no separate top-level card, and the dimmed blocker behind them.
        # One persistent instance per shape (single-button notice, two-button
        # ask), shown and hidden, so nothing has to track a destroyed widget.
        self._active_overlay: Optional[ConfirmOverlay] = None
        self._overlay_return_focus = None
        self._surface_return_focus = None
        self._editing_event_key: Optional[str] = None
        self._pending_remove: Optional[jdatetime.date] = None
        self._pending_remove_key: Optional[str] = None
        # The keys the parked ask would remove, with the text each carried when
        # the card was shown: the answer is revalidated against the store before
        # it is allowed to delete.
        self._pending_remove_subjects: Dict[str, str] = {}
        # key, jdate, target_key, text, recurrence, remove_after_finish,
        # source_text - the entry text the ask previewed, so the answer can be
        # re-validated against the store when it finally arrives
        self._pending_merge: Optional[Tuple[str, jdatetime.date, str, str, str, bool,
                                            str, Optional[dict]]] = None
        # The read-only notice surface, re-worded per use with apply_notice: the
        # distance readout and the report of a dropped confirmation share it,
        # because both are things the user can only acknowledge and only one can
        # be up at a time.
        self._notice_overlay = ConfirmOverlay(
            self, "فاصله تا امروز", danger=False,
            glyph=APP_CONFIG.FAS.FA_CLOCK, notice=True)
        # Both overlays must answer back: an overlay only hides itself, so without
        # this the dimmer would stay up over a notice that is already gone and the
        # grid would refuse every click.
        self._notice_overlay.chosen.connect(self._on_notice_choice)
        self._notice_overlay.hide()
        self._remove_overlay = ConfirmOverlay(
            self, "حذف رویداد", confirm_text="حذف", cancel_text="انصراف",
            danger=True)
        self._remove_overlay.chosen.connect(self._on_remove_choice)
        self._remove_overlay.hide()
        self._merge_overlay = ConfirmOverlay(
            self, "ادغام رویداد", confirm_text="ادغام", cancel_text="انصراف",
            danger=False)
        self._merge_overlay.chosen.connect(self._on_merge_choice)
        self._merge_overlay.hide()

        # Every surface that keeps the popup open reports its own show/hide, so
        # the temporary topmost band is derived from the real state
        # instead of from each open/close path remembering to ask.
        self._watch_sub_windows(self._notice_overlay, self._remove_overlay,
                                self._merge_overlay)

        self.event_input_widget = EventInputWidget(self, reminder_prefill=self._reminder_prefill)
        self.event_input_widget.saved.connect(self._handle_event_saved)
        self.event_input_widget.canceled.connect(self._handle_event_canceled)
        # Every reminder-block shape change re-fits the overlay inside the
        # popup's fixed footprint - the toggle's own feedback is the card
        # growing (and shrinking back) over the dimmed grid.
        self.event_input_widget.reminder_shape_changed.connect(
            self._fit_event_editor)
        self.event_input_widget.hide()
        self._watch_sub_windows(self.event_input_widget)

    def _create_header(self) -> QHBoxLayout:
        self.right_arrow_btn = FocusTooltipButton("❯")
        self.right_arrow_btn.setAccessibleName("ماه قبل")
        self.right_arrow_btn.setToolTip("ماه قبل")
        self.right_arrow_btn.clicked.connect(self.prev_month)
        self.left_arrow_btn = FocusTooltipButton("❮")
        self.left_arrow_btn.setAccessibleName("ماه بعد")
        self.left_arrow_btn.setToolTip("ماه بعد")
        self.left_arrow_btn.clicked.connect(self.next_month)
        self.year_label = QLabel()
        self.month_label = QLabel()
        month_year_layout = QHBoxLayout()
        month_year_layout.setSpacing(5)
        month_year_layout.setContentsMargins(0, 0, 0, 0)
        month_year_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        month_year_layout.addWidget(self.year_label)
        month_year_layout.addWidget(self.month_label)

        month_year_container = CalendarHeaderAction()
        self.month_year_control = month_year_container
        month_year_container.setAccessibleName("برو به تاریخ")
        month_year_container.activated.connect(self._open_go_to_date_window)
        month_year_container.setLayout(month_year_layout)
        month_year_container.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        month_year_container.customContextMenuRequested.connect(self._show_go_to_date_menu)

        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, -5)
        header_layout.setSpacing(10)
        header_layout.addWidget(self.left_arrow_btn)
        header_layout.addStretch(1)
        header_layout.addWidget(month_year_container)
        header_layout.addStretch(1)
        header_layout.addWidget(self.right_arrow_btn)
        return header_layout

    def _create_gregorian_bar(self) -> QHBoxLayout:
        self.gregorian_date_label = CalendarDateAction()
        self.gregorian_date_label.setAccessibleName("تغییر قالب تاریخ میلادی")
        self.gregorian_date_label.clicked.connect(self._toggle_gregorian_format)
        self.today_btn = FocusRingButton("امروز")
        self.today_btn.clicked.connect(self.go_to_today)
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 10)
        layout.addWidget(self.gregorian_date_label)
        layout.addStretch()
        layout.addWidget(self.today_btn)
        return layout

    def _create_weekdays_header(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        layout.setSpacing(5)
        layout.setContentsMargins(0, 0, 0, 10)
        layout.setDirection(QBoxLayout.Direction.RightToLeft)
        for day_name in APP_CONFIG.PERSIAN_WEEKDAYS_SHORT:
            label = QLabel(day_name)
            label.setObjectName("WeekdayLabel")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setFixedSize(APP_CONFIG.DAY_LABEL_SIZE, APP_CONFIG.DAY_LABEL_SIZE)
            layout.addWidget(label)
        return layout

    def _create_calendar_grid(self):
        grid_layout = QGridLayout()
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.setSpacing(5)
        grid_layout.setOriginCorner(Qt.Corner.TopRightCorner)
        for row in range(self.ROWS):
            week_labels = []
            for col in range(self.COLS):
                label = CalendarDayCell()
                label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                label.setFixedSize(APP_CONFIG.DAY_LABEL_SIZE, APP_CONFIG.DAY_LABEL_SIZE)
                label.clicked.connect(self._on_day_clicked)
                label.add_event_requested.connect(self._show_event_input_widget)
                label.remove_event_requested.connect(self._remove_event)
                label.edit_event_requested_specific.connect(self._show_event_input_for_specific)
                label.remove_event_requested_specific.connect(self._remove_event_by_key)
                label.distance_requested.connect(self._show_date_distance)
                grid_layout.addWidget(label, row, col)
                week_labels.append(label)
            self.day_labels.append(week_labels)
        return grid_layout

    def resizeEvent(self, event):
        self.overlay_blocker.resize(self.size())
        super().resizeEvent(event)

    def normalize_day_hover(self):
        """Re-align every day cell's hover flag with the real cursor position.

        Popup menus and overlay panels interrupt Qt's enter/leave chain, so a
        cell can keep its under-mouse flag - and with it the QSS :hover look -
        long after the cursor moved behind the editor (the report: hover stuck
        on the right-clicked date after cancelling the add-event panel, cleared
        only by hovering the cell again). :hover resolves from that flag at
        paint time, so clearing it for cells the cursor is genuinely not inside
        and repainting puts the grid back in sync once an overlay is gone.
        """
        cursor = QCursor.pos()
        for row in self.day_labels:
            for cell in row:
                if cell.underMouse() and not cell.rect().contains(cell.mapFromGlobal(cursor)):
                    cell.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                    cell.update()

    def update_styles(self):
        """Re-theme the popup for the current palette - chrome, nav and today
        buttons, header labels, weekday headers (Friday in the holiday red),
        the three persistent confirm overlays - and refill the grid so the
        freshly styled cells carry this month's holidays and events."""
        palette = APP_CONFIG.get_current_palette()
        text_color, accent_color = palette['TEXT_COLOR'], palette['ACCENT_COLOR']
        nav_button_font = QFont(APP_CONFIG.FONT_FAMILY, 12, QFont.Weight.Bold)
        today_button_font = QFont(APP_CONFIG.FONT_FAMILY, 12, QFont.Weight.Bold)
        self.left_arrow_btn.setFont(nav_button_font)
        self.right_arrow_btn.setFont(nav_button_font)
        self.left_arrow_btn.setStyleSheet(nav_button_stylesheet(APP_CONFIG.get_current_palette(), "transparent"))
        self.right_arrow_btn.setStyleSheet(nav_button_stylesheet(APP_CONFIG.get_current_palette(), "transparent"))
        for button in (self.left_arrow_btn, self.right_arrow_btn):
            metrics = button.fontMetrics()
            button.setFixedSize(max(30, metrics.horizontalAdvance(button.text()) + 2),
                                max(30, metrics.height()))
        self.today_btn.setFont(today_button_font)
        self.today_btn.setStyleSheet(nav_button_stylesheet(APP_CONFIG.get_current_palette(), accent_color, is_today_button=True))
        metrics = self.today_btn.fontMetrics()
        self.today_btn.setFixedSize(max(60, metrics.horizontalAdvance(self.today_btn.text()) + 2),
                                    max(30, metrics.height()))
        header_style = f"color: {text_color}; font-size: {APP_CONFIG.FONT_SIZE_HEADER}px; font-weight: bold; font-family: '{APP_CONFIG.FONT_FAMILY}';"
        self.year_label.setStyleSheet(header_style)
        self.month_label.setStyleSheet(header_style)
        self.gregorian_date_label.setStyleSheet(f"QLabel {{ color: {text_color}; font-size: {APP_CONFIG.FONT_SIZE_LABEL}px; background-color: {palette['HOVER_BG']}; font-family: '{APP_CONFIG.GREGORIAN_FONT_FAMILY}'; font-weight: bold; border-radius: 8px; padding: 3px 6px; }} QLabel:hover {{ background-color: {palette['GREGORIAN_DATE_HOVER_BG']}; }}")
        for i in range(self.weekdays_layout.count()):
            day_label = self.weekdays_layout.itemAt(i).widget()
            if isinstance(day_label, QLabel):
                is_friday = day_label.text() == 'ج'
                color = palette['HOLIDAY_COLOR'] if is_friday else palette['WEEKDAY_NAMES_COLOR']
                day_label.setStyleSheet(f"color: {color}; font-weight: bold; font-size: 16px; background: transparent; font-family: '{APP_CONFIG.FONT_FAMILY}';")

        if self.event_input_widget:
            self.event_input_widget.update_styles()
        if self.go_to_window:
            self.go_to_window.update_styles()
        # The three confirm overlays are persistent children built once at
        # construction: they keep their QSS in palette colors, so a theme
        # switch must restyle them as everything else here does - otherwise
        # the delete dialog repaints stale colors until the calendar is
        # rebuilt.
        self._notice_overlay.update_styles()
        self._remove_overlay.update_styles()
        self._merge_overlay.update_styles()
        self.fill_calendar_grid()

    def fill_calendar_grid(self):
        focused = self.focusWidget()
        focused_date = (focused.jalali_date
                        if isinstance(focused, CalendarDayCell) else None)
        keyboard_focused = bool(focused_date and focused._keyboard_focused)
        self._update_header()
        self._fill_grid_cells()
        all_cells = [cell for row in self.day_labels for cell in row]
        dates = {cell.jalali_date: cell for cell in all_cells}
        preferred = (focused_date if focused_date in dates else
                     self.selected_date if self.selected_date in dates else
                     self.current_date if self.current_date in dates else
                     self.display_date)
        target = dates[preferred]
        self._set_grid_tab_stop(target)
        if focused_date is not None and target is not focused:
            target.setFocus(Qt.FocusReason.ShortcutFocusReason if keyboard_focused
                            else Qt.FocusReason.OtherFocusReason)

    def _set_grid_tab_stop(self, target):
        target.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        for row in self.day_labels:
            for cell in row:
                if cell is not target:
                    cell.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        QWidget.setTabOrder(self.gregorian_date_label, target)

    def navigate_day_focus(self, cell, event):
        key = event.key()
        day = cell.jalali_date
        if day is None:
            return False
        if key == Qt.Key.Key_Home and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            target = self.current_date
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            step = 1 if key == Qt.Key.Key_PageDown else -1
            yearly = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            month = day.month if yearly else day.month + step
            year = day.year + step if yearly else day.year
            if month == 13:
                year, month = year + 1, 1
            elif month == 0:
                year, month = year - 1, 12
            if not APP_CONFIG.SUPPORTED_MIN_YEAR <= year <= APP_CONFIG.SUPPORTED_MAX_YEAR:
                return True
            target = jdatetime.date(year, month, min(day.day, days_in_jalali_month(year, month)))
            self.display_date = target
            self.fill_calendar_grid()
        else:
            offsets = {
                Qt.Key.Key_Right: -1, Qt.Key.Key_Left: 1,
                Qt.Key.Key_Up: -7, Qt.Key.Key_Down: 7,
                Qt.Key.Key_Home: -day.weekday(),
                Qt.Key.Key_End: 6 - day.weekday(),
            }
            if key not in offsets:
                return False
            target = day + datetime.timedelta(days=offsets[key])
        if not APP_CONFIG.SUPPORTED_MIN_YEAR <= target.year <= APP_CONFIG.SUPPORTED_MAX_YEAR:
            return True
        target_cell = next((item for row in self.day_labels for item in row
                            if item.jalali_date == target), None)
        if target_cell is None:
            self.display_date = target
            self.fill_calendar_grid()
            target_cell = next(item for row in self.day_labels for item in row
                               if item.jalali_date == target)
        self._set_grid_tab_stop(target_cell)
        target_cell.setFocus(Qt.FocusReason.ShortcutFocusReason)
        return True

    def _fill_grid_cells(self):
        first_day = self.display_date.replace(day=1)
        start_day_of_week = first_day.weekday()

        current_day = first_day - datetime.timedelta(days=start_day_of_week)
        for row in range(self.ROWS):
            for col in range(self.COLS):
                label = self.day_labels[row][col]
                label.jalali_date = current_day
                label.setText(to_persian_digits(current_day.day))

                matched = events_for_date(self.user_events, current_day)
                label.has_user_event = bool(matched is not None and matched[1].get("text"))
                entries = events_on_date(self.user_events, current_day)
                holidays = self.holidays_cache.get(current_day.year, {}).get(
                    (current_day.month, current_day.day), [])
                name = format_jalali_long(current_day)
                if entries:
                    name += f"، {to_persian_digits(len(entries))} رویداد"
                if holidays:
                    name += "، تعطیل: " + "، ".join(holidays)
                label.setAccessibleName(name)
                is_in_display_month = ((current_day.year, current_day.month) ==
                                       (self.display_date.year, self.display_date.month))
                label.set_day_dots(
                    events=len(entries),
                    holiday=bool(holidays) and (current_day.weekday() == 6 or bool(entries)),
                    muted=not is_in_display_month)
                stylesheet, tooltip = self._get_day_style(current_day, is_in_display_month)
                label.setStyleSheet(stylesheet)
                label.setToolTip(tooltip)
                current_day += datetime.timedelta(days=1)

    def _update_header(self):
        # Two different questions, on purpose: the title names the month being
        # browsed, while the Gregorian line reports the SELECTED cell. They
        # diverge the moment the user pages away without picking a day, and
        # that is the intended reading - the title is the page, the date line
        # is the cursor.
        month = persian_month_name(self.display_date.month)
        year = to_persian_digits(self.display_date.year)
        if self.month_label.text() != month or self.year_label.text() != year:
            self.month_label.setText(month)
            self.year_label.setText(year)
            header = self.month_label.parentWidget()
            header.layout().invalidate()
            header.updateGeometry()
            self.layout().invalidate()
            self.layout().activate()
            header.layout().activate()
        greg_date = self.selected_date.togregorian()
        self.gregorian_date_label.setText(greg_date.strftime("%m/%d/%Y") if self._show_gregorian_mdy else greg_date.strftime("%b %d, %Y"))
        self.gregorian_date_label.setAccessibleDescription(self.gregorian_date_label.text())

    def _determine_day_style(self, jdate: jdatetime.date, is_in_month: bool) -> DayStyle:
        """Determines visual styling for a calendar cell based on: current day, selected day,
        holidays (official + Fridays), user-defined events and whether the day belongs to the displayed month
        his function intentionally centralizes all day-state logic to keep rendering consistent across the grid.
        """
        palette = APP_CONFIG.get_current_palette()
        style = DayStyle(text_color=palette['TEXT_COLOR'], hover_background_color=palette['HOVER_BG'])

        # Every event occurring on the day, not just the one the grid highlights: the
        # tooltip is where a user reads what is scheduled, so listing only the
        # priority winner hid a monthly event behind a one-time one on the same
        # date. The single winner still drives the cell's colour and indicator.
        day_events = events_on_date(self.user_events, jdate)
        is_user_event = bool(day_events)
        is_today = (jdate == self.current_date)
        is_selected = (jdate == self.selected_date)
        is_friday = jdate.weekday() == 6

        year_holidays = self.holidays_cache.get(jdate.year, {})
        holiday_reasons = year_holidays.get((jdate.month, jdate.day))
        is_holiday = bool(holiday_reasons)
        is_special_day = is_user_event or is_holiday or is_friday

        tooltip_parts = []
        if holiday_reasons:
            html_reasons = "<br>".join(escape(r) for r in holiday_reasons)
            tooltip_parts.append(f'<span style="white-space: nowrap; color:{palette["HOLIDAY_COLOR"]};">{html_reasons}</span>')
        for _key, entry in day_events:
            html_event_text = escape(str(entry.get("text", ""))).replace('\n', '<br>')
            # Same mark the day menu's rows carry: two events with one text on
            # one date would otherwise print as two identical lines.
            html_event_text += escape(recurrence_suffix(entry.get("recurrence", "none")))
            tooltip_parts.append(f'<span style="color:{palette["ACCENT_COLOR"]};">{html_event_text}</span>')
        if tooltip_parts:
            style.tooltip = f"<qt>{'<br>'.join(tooltip_parts)}</qt>"

        base_color_hex = palette['TEXT_COLOR']
        if is_in_month:
            if is_user_event:
                base_color_hex = palette['ACCENT_COLOR']
            elif is_holiday or is_friday:
                base_color_hex = palette['HOLIDAY_COLOR']
            style.text_color = base_color_hex

            if is_today and is_selected:
                alpha = 0.6 if is_special_day else 0.35
                style.background_color = rgba_string(base_color_hex, alpha)
                style.hover_background_color = rgba_string(base_color_hex, alpha + 0.1)
            elif is_selected:
                if is_special_day:
                    style.background_color = rgba_string(base_color_hex, 0.45)
                    style.hover_background_color = rgba_string(base_color_hex, 0.55)
                else:
                    style.background_color = palette['CALENDAR_SELECTED_BG_COLOR']
                    style.hover_background_color = palette['CALENDAR_SELECTED_HOVER_BG_COLOR']
            elif is_today:
                alpha = 0.35 if is_special_day else 1.0
                bg_hex = base_color_hex if alpha != 1.0 else palette['CALENDAR_TODAY_BG_COLOR']
                style.background_color = rgba_string(bg_hex, alpha) if alpha != 1.0 else bg_hex
                style.hover_background_color = rgba_string(base_color_hex, alpha + 0.1) if alpha != 1.0 else palette['CALENDAR_TODAY_HOVER_BG_COLOR']
            elif is_special_day:
                style.background_color = rgba_string(base_color_hex, 0.15)
                style.hover_background_color = rgba_string(base_color_hex, 0.3)

            if is_today and is_special_day:
                # The chosen V1 treatment keeps the palette ink, accepting
                # reduced contrast on some packs instead of changing its hue.
                if is_holiday:
                    base_color_hex = palette['HOLIDAY_COLOR']
                style.text_color = style.hover_text_color = base_color_hex
                wash = 0.30 if is_selected else 0.15
                style.background_color = mix_colors(palette['BACKGROUND_COLOR'], base_color_hex, wash)
                style.hover_background_color = style.background_color

            if is_today or is_selected:
                style.border_style = f"1px solid {base_color_hex}"
            if is_today:
                style.font_size = 17
        else:
            style.text_color = palette['GREY_COLOR']
            if is_user_event:
                style.text_color = rgba_string(palette['ACCENT_COLOR'], 0.45)
                style.background_color = rgba_string(palette['ACCENT_COLOR'], 0.05)
                style.hover_background_color = rgba_string(palette['ACCENT_COLOR'], 0.10)
            elif is_holiday or is_friday:
                style.text_color = rgba_string(palette['HOLIDAY_COLOR'], 0.45)
                style.background_color = rgba_string(palette['HOLIDAY_COLOR'], 0.05)
                style.hover_background_color = rgba_string(palette['HOLIDAY_COLOR'], 0.10)

        return style

    def _get_day_style(self, jdate: jdatetime.date, is_in_month: bool) -> Tuple[str, str]:
        style = self._determine_day_style(jdate, is_in_month)

        base_style = (f"background-color: {style.background_color}; color: {style.text_color}; border: {style.border_style}; border-radius: 8px; font-size: {style.font_size}px; font-weight: bold; font-family: '{APP_CONFIG.FONT_FAMILY}';")

        hover_ink = (f" color: {style.hover_text_color};"
                     if style.hover_text_color else "")
        stylesheet = f"QLabel {{ {base_style} }} QLabel:hover {{ background-color: {style.hover_background_color};{hover_ink} }}"
        return stylesheet, style.tooltip

    def day_focus_ring_color(self, cell: CalendarDayCell) -> str:
        palette = APP_CONFIG.get_current_palette()
        day = cell.jalali_date
        style = self._determine_day_style(day, (day.year, day.month) ==
                                          (self.display_date.year, self.display_date.month))
        fill = style.hover_background_color if cell.underMouse() else style.background_color
        ground = palette["BACKGROUND_COLOR"]
        if fill.startswith("rgba("):
            red, green, blue, alpha = (float(value.strip())
                                       for value in fill[5:-1].split(","))
            color = QColor(int(red), int(green), int(blue)).name()
            ground = mix_colors(ground, color, alpha if alpha <= 1 else alpha / 255)
        elif fill != "transparent":
            ground = fill
        neutral = QColor.fromHsl(0, 0, QColor(palette["TEXT_COLOR"]).lightness()).name()
        ink = legible_on(neutral, ground, 4.0)
        if contrast_ratio(QColor(ink), QColor(ground)) >= 4.0:
            return ink
        return max(("#000000", "#ffffff"),
                   key=lambda candidate: contrast_ratio(QColor(candidate), QColor(ground)))

    def _navigate(self, months: int):
        year = self.display_date.year
        month = self.display_date.month + months
        while month < 1:
                month += 12
                year -= 1
        while month > 12:
                month -= 12
                year += 1

        # Navigation stops at the app's supported year range, the same clamp
        # go-to-date and the event editor already enforce, instead of drifting
        # below year 1200 where the rest of the UI cannot follow.
        if not APP_CONFIG.SUPPORTED_MIN_YEAR <= year <= APP_CONFIG.SUPPORTED_MAX_YEAR:
            return

        day = min(self.display_date.day, days_in_jalali_month(year, month))
        self.display_date = jdatetime.date(year, month, day)
        self.fill_calendar_grid()

    def prev_month(self): self._navigate(-1)
    def next_month(self): self._navigate(1)

    def go_to_today(self):
        self.current_date = jdatetime.date.today()
        self.display_date = self.current_date
        self.selected_date = self.current_date
        self.fill_calendar_grid()

    def go_to_date(self, year, month, day=None):
        """Navigate to a month; an explicit day also becomes the selection.

        The go-to-date menu navigates only - the selection stays the user's
        own click state - while the reminder jump names the day it wants
        shown, and the calendar opens with that day selected, the same
        render a click would leave."""
        try:
            length = days_in_jalali_month(year, month)
            picked = min(self.display_date.day, length) if day is None \
                else min(day, length)
            self.display_date = jdatetime.date(year, month, picked)
            if day is not None:
                self.selected_date = self.display_date
            self.fill_calendar_grid()
        except (ValueError, TypeError):
            pass
        # Only the go-to-date dialog's dimmer belongs to this navigation: a
        # reminder jump can land while the event editor or a confirm card
        # still owns the blocker, and it must stay up with its surface.
        if not self.event_input_widget.isVisible() and self._active_overlay is None:
            self.overlay_blocker.hide()

    def _on_day_clicked(self, jdate: Optional[jdatetime.date]):
        # A trailing cell of month 12 belongs to the following year, so a click
        # there used to walk the view out of the range that navigation and
        # go-to-date are clamped to; out-of-range clicks are ignored, the same
        # refusal navigation makes.
        if (jdate and not self.event_input_widget.isVisible()
                and APP_CONFIG.SUPPORTED_MIN_YEAR <= jdate.year <= APP_CONFIG.SUPPORTED_MAX_YEAR):
            self.selected_date = jdate
            if jdate.month != self.display_date.month:
                self.display_date = jdate
            self.fill_calendar_grid()

    def _toggle_gregorian_format(self, _):
        self._show_gregorian_mdy = not self._show_gregorian_mdy
        self._update_header()

    def _show_go_to_date_menu(self, pos):
        # A PlainMenu, not a stock QMenu: the class signs on to the same
        # restyle hook the day and tray menus use, so a theme flip with this
        # menu open re-dresses its frame and caption instead of leaving them
        # on the old pack.
        menu = PlainMenu(self)
        go_to_action = MenuActionWidget("برو به تاریخ", menu)

        def _open_after_menu_close():
            # Close the menu first and open the popup once it has fully
            # dismissed - the same sequencing the tray menu uses, avoiding
            # focus/platform weirdness of dialogs over open menus.
            menu.close()
            # A child timer, not a static singleShot: the deferral dies with
            # this calendar instead of opening a popup in some later loop.
            # Stored here and slotted to a bound method - the receiver-aware
            # deferral shape (CalendarDayCell._emit_after_menu_close).
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._open_go_to_date_window)
            self._goto_deferral_timer = timer
            timer.start(50)

        go_to_action.triggered.connect(_open_after_menu_close)
        # The row rides the menu, not the calendar: a QWidgetAction parented
        # on the calendar outlived every one of these menus.
        action = QWidgetAction(menu)
        action.setDefaultWidget(go_to_action)
        menu.addAction(action)
        menu.exec(clamp_popup_to_work_area(menu, self.mapToGlobal(pos)))
        menu.deleteLater()

    def _open_go_to_date_window(self):
        if not self.isVisible():
            # The calendar can be dismissed while this deferred creator is still
            # queued (menu close, activation loss); building the go-to window
            # over a hidden calendar would orphan its overlay blocker and show a
            # popup nobody asked for.
            return
        if self.go_to_window is not None and not self.go_to_window.isVisible():
            # Stale hidden instance from a previous open - discard it.
            self.go_to_window.deleteLater()
            self.go_to_window = None
        if self.go_to_window is None:
            self._remember_surface_focus()
            self.overlay_blocker.setGeometry(self.rect())
            self.overlay_blocker.show()
            self.overlay_blocker.raise_()
            window = GoToDateWindow(self)
            self.go_to_window = window
            self._watch_sub_windows(window)
            # Delete on close so the destroyed signal always tears the overlay down,
            # no matter which close path (cancel, confirm, calendar hidden) is taken.
            window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            window.date_selected.connect(self.go_to_date)
            # By the time destroyed fires, sender() is a fresh wrapper for the dying
            # object, so it can never be identity-checked against the stored window.
            # Capture the window here instead: a stale instance that died after being
            # replaced still cannot clear the current one.
            window.destroyed.connect(
                lambda *_, dying=window: self._on_go_to_window_destroyed(dying)
            )
            window.cancel_button.clicked.connect(self.overlay_blocker.hide)
            parent_size = self.size()
            child_size = window.size()
            x = (parent_size.width() - child_size.width()) // 2
            y = (parent_size.height() - child_size.height()) // 2
            window.move(x, y)
            window.show()
            window.raise_()
            window.entry_focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_go_to_window_destroyed(self, window: GoToDateWindow):
        if window is not self.go_to_window:
            # A stale instance finished dying after a newer one replaced it.
            return
        self.go_to_window = None
        if self._is_being_destroyed:
            # Qt is already deleting the siblings (the overlay and the day cells), so
            # there is nothing left to hide or restyle - and touching them here would
            # raise out of a slot, which PyQt turns into a fatal abort.
            return
        self.overlay_blocker.hide()
        self.normalize_day_hover()
        # The dialog's protection ends with it: an outside click while it was
        # up left the popup inactive, and the next click-away must land.
        self._restore_popup_activation()
        previous, self._surface_return_focus = self._surface_return_focus, None
        self._restore_popup_focus(previous)

    def _fit_event_editor(self):
        """Size the editor overlay inside the popup's own fixed footprint.

        The window never changes size: the card floats over the dimmed
        grid and takes the editor's size hint, capped to the band below
        the drag strip. Inside the card the text box is the flexing row -
        the reminder block growing with «یادآوری» takes its room from the
        text box, down to its two-line floor. The card anchors below the
        drag strip and the leftover band sits under it: a centered float
        once re-centered the card on every reminder toggle, dragging the
        «یادآوری» row ~34px out from under the cursor mid-click. Idempotent
        by construction - a re-fit to the same hint lands on the same
        geometry, which is what keeps toggle on/off cycles drift-free."""
        if not self.isVisible():
            # The popup is closed (or still off-screen prewarming): a fit
            # now would size an overlay nobody is looking at, and the
            # next open fits from its own content anyway.
            return
        editor = self.event_input_widget
        width = self.width() - 2 * self.EDITOR_SIDE_PAD_PX
        band = (self.height() - self.EDITOR_TOP_PAD_PX
                - self.EDITOR_BOTTOM_PAD_PX)
        height = min(editor.fitted_height(width), band)
        x = (self.width() - width) // 2
        editor.setGeometry(x, self.EDITOR_TOP_PAD_PX, width, int(height))

    def _show_event_input_for_specific(self, jdate: jdatetime.date, key: str, entry: dict):
        if not jdate or self.event_input_widget.isVisible():
            return
        self._cancel_day_tooltips()
        self.editing_date = jdate
        self._editing_event_key = key
        self._remember_surface_focus()
        existing_text = entry.get("text", "")
        recurrence = entry.get("recurrence", RECURRENCE_NONE)
        remove_after_finish = entry.get("remove_after_finish", False)
        # Editing may change the recurrence, so nothing is greyed out here; the
        # widget is shared with the add path and would keep its disabled rows.
        self.event_input_widget.set_disabled_recurrences(())
        self.event_input_widget.set_data(existing_text, recurrence, remove_after_finish,
                                         reminder=entry.get(REMINDER_FIELD),
                                         anchor=jdate)
        self.overlay_blocker.resize(self.size())
        self.overlay_blocker.show()
        self.overlay_blocker.raise_()
        self._fit_event_editor()
        self.event_input_widget.show()
        self.event_input_widget.raise_()
        self.event_input_widget.focus_entry()

    def _show_event_input_widget(self, jdate: jdatetime.date):
        if not jdate or self.event_input_widget.isVisible():
            return
        # This row means "add a new event". The modes already used on the date
        # are greyed out rather than silently replacing what is there, and a
        # date holding all three modes has nothing left to add - the day menu
        # drops the row, and this guard keeps the editor unreachable anyway.
        taken = recurrences_on_date(self.user_events, jdate)
        if len(taken) == len(RECURRENCE_MODES):
            return
        # The tooltip is a top-level window; without an explicit hide it can
        # keep floating above the editor overlay (right-click opens the menu
        # without ever leaving the cell, so nothing else dismisses it).
        # Pending cell timers are cancelled too: the menu close re-armed one,
        # and it would pop the holiday tooltip over this editor a hover delay
        # later.
        self._cancel_day_tooltips()
        self.editing_date = jdate
        self._editing_event_key = None
        self._remember_surface_focus()
        self.event_input_widget.set_disabled_recurrences(taken)
        # Add mode: the editor asks for the last saved reminder itself, so the
        # next reminder starts where the last one ended. The hint measures the
        # day being added to (the picker row is hidden in this flow).
        self.event_input_widget.set_data("", RECURRENCE_NONE, False,
                                         prefill_last_reminder=True, anchor=jdate)
        self.overlay_blocker.resize(self.size())
        self.overlay_blocker.show()
        self.overlay_blocker.raise_()
        self._fit_event_editor()
        self.event_input_widget.show()
        self.event_input_widget.raise_()
        self.event_input_widget.focus_entry()

    def _handle_event_saved(self, text: str, recurrence: str, remove_after_finish: bool,
                            reminder: Optional[dict]):
        # Save is disabled while the text is empty, so an empty text here is impossible;
        # event deletion goes through the context menu (_remove_event) instead.
        jdate, key = self.editing_date, self._editing_event_key
        if not jdate:
            self._hide_event_input_widget()
            return
        # An edit that would move the event onto a key another event already owns
        # is not applied: the store refuses such an overwrite, and merging two
        # events is a decision only the user can make.
        target_key = self._edited_target_key(jdate, key, recurrence)
        collision = (key is not None and target_key != key
                     and target_key in self.user_events)
        if collision:
            self._pending_merge = (key, jdate, target_key, text, recurrence,
                                   remove_after_finish,
                                   str(self.user_events.get(key, {}).get("text", "")),
                                   reminder)
        elif key is not None:
            self.event_updated_by_key.emit(key, jdate, text, recurrence,
                                           remove_after_finish, "", reminder)
        else:
            self.event_added.emit(jdate, text, recurrence, remove_after_finish, reminder)
        # Teardown first: hiding the editor takes the blocker down with it, so the
        # merge overlay has to be presented after, not before.
        self._hide_event_input_widget()
        if collision:
            self._present_merge_confirmation(target_key, recurrence)

    def _edited_target_key(self, jdate: jdatetime.date, key: Optional[str],
                           recurrence: str) -> Optional[str]:
        """Where an edit of ``key`` would land, by the store's own anchor rule.

        Asked of the shared rule in ``utils.event_io`` rather than mirrored
        here, because the collision has to be known BEFORE the store is touched:
        an unchanged recurrence keeps the entry's own key (a clamped occurrence
        must not walk a recurring event's anchor), and anything else is
        re-derived by the same rule the service's ``target_key()`` applies. A
        local copy of that rule silently disagrees on a clamped day, so the
        collision goes undetected, the merge ask never appears and the store
        then refuses the save in silence - the user's edit does nothing.
        """
        if key is None or recurrence_of_key(key) == recurrence:
            return key
        return target_key_for(self.user_events, jdate, recurrence)

    def _present_merge_confirmation(self, target_key: str, recurrence: str):
        """Ask before folding the edited event into the one already on ``target_key``.

        A recurrence change can land an event on a key another event owns, and
        overwriting it would silently destroy that event. The ask names the
        recurrence and previews the text that would be kept, as the delete card
        splits question and event text.
        """
        self._cancel_day_tooltips()
        existing = str(self.user_events.get(target_key, {}).get("text", ""))
        preview = truncate_preview(existing)
        self._merge_overlay.set_message(
            f"رویدادی با تکرار {recurrence_label(recurrence)} از قبل روی این تاریخ وجود دارد؛ ادغام شود؟")
        self._merge_overlay.set_detail(preview)
        self._present_overlay(self._merge_overlay)

    def _on_merge_choice(self, text: str):
        """Apply or drop the parked merge.

        The pending request is cleared *before* anything else, exactly like the
        delete ask, so cancel and confirm share this path and the overlay can
        never be answered twice.
        """
        pending, self._pending_merge = self._pending_merge, None
        self._dismiss_active_overlay()
        self.normalize_day_hover()
        # The card's protection ends with its answer: the next click-away must
        # land even if the outside click that did not dismiss us happened while
        # the card was up.
        self._restore_popup_activation()
        if pending is None or text != self._merge_overlay.confirm_button.text():
            return
        (key, jdate, target_key, merged_text, recurrence, remove_after_finish,
         source_text, reminder) = pending
        # The ask bound consent to the KEY, not to the entry the user saw: while
        # the overlay was up the shared store could change under it. The merge
        # folds into the target's CURRENT text, but the source is replaced by the
        # parked edit - an entry re-worded under the same key in the meantime
        # would have that change discarded, so drop the ask instead of applying
        # consent to different content. Reported inside the popup: a top-level
        # dialog would take the activation the unpinned calendar closes on.
        if str(self.user_events.get(key, {}).get("text", "")) != source_text:
            logger.info(f"Dropping the merge ask for {key!r}: the entry changed while the ask was pending.")
            self._present_notice("ادغام انجام نشد",
                                 "رویداد از زمان پرسش تغییر کرده است؛ ادغام اعمال نشد.")
            return
        self.event_updated_by_key.emit(key, jdate, merged_text, recurrence,
                                       remove_after_finish, target_key, reminder)

    def _handle_event_canceled(self):
        self._hide_event_input_widget()

    def _hide_event_input_widget(self):
        self.editing_date = None
        self._editing_event_key = None
        self._clear_editor_draft()
        self.event_input_widget.hide()
        self.overlay_blocker.hide()
        # Both the tooltip (top-level window) and a stale hover flag would
        # outlive the editor otherwise - the former floats above the grid,
        # the latter leaves a cell lit as if the cursor were still on it.
        self._cancel_day_tooltips()
        self.normalize_day_hover()
        # The editor's protection ends here: an outside click while it was up
        # left the popup inactive, and the next click-away must land.
        self._restore_popup_activation()
        previous, self._surface_return_focus = self._surface_return_focus, None
        self._restore_popup_focus(previous)

    def _ask_to_remove(self, *, jdate: Optional[jdatetime.date] = None,
                       key: Optional[str] = None):
        """Ask to delete ``key``, or whatever the day holds, from the live store.

        A context-menu click must never delete silently, and the ask is the only
        place that builds it - including when the answer found the store changed
        and has to ask again, so the question, the preview and the parked subject
        are always recomputed together instead of reusing what the user just
        answered.

        It stays in the popup rather than a top-level dialog: it cannot be dragged
        away, dims the grid like the editor and Go-To-Date do, and disappears with
        the calendar, unlike a modal ask that answered inline. Pending day-cell
        tooltips are cancelled because the tooltip is its own top-level window and
        would float over the card.
        """
        subjects = self._remove_subject(jdate, key)
        self._cancel_day_tooltips()
        if key is not None:
            entry = events_for_key(self.user_events, key)
        else:
            best = events_for_date(self.user_events, jdate)
            entry = best[1] if best else None
        text = str(entry.get("text", "")) if entry else ""
        self._pending_remove = jdate
        self._pending_remove_key = key
        self._pending_remove_subjects = subjects
        # The question is the card's description line, the event text is what the
        # box is for - the same split the event manager's dialog uses. An event
        # with no text simply has no box. The wording follows the KEYS the answer
        # removes rather than the one event the box previews, so a recurring
        # event's other occurrences are named before they go.
        self._remove_overlay.set_message(
            delete_confirmation_message(sorted(subjects)))
        self._remove_overlay.set_event_preview(
            text, self.height() - 2 * EVENT_PREVIEW_MARGIN_PX)
        self._present_overlay(self._remove_overlay)

    def _on_remove_choice(self, text: str):
        """Act on the delete overlay's answer, rechecking the store first.

        The pending request is cleared *before* anything else, so cancel and
        confirm share this path, the overlay can never be answered twice, and a
        re-entrant emit cannot see a stale request. A yes is then put back to the
        live store: the card named one event, but the removal covers every entry
        sharing that visible date, and the ask waited while the rest of the app
        kept writing. Deleting on the snapshot would destroy an event that was
        added or re-worded beside the one the user saw, so when the subject
        changed the question is asked again from the store instead.
        """
        target, self._pending_remove = self._pending_remove, None
        target_key, self._pending_remove_key = self._pending_remove_key, None
        subjects, self._pending_remove_subjects = self._pending_remove_subjects, {}
        self._dismiss_active_overlay()
        self.normalize_day_hover()
        # The card's protection ends with its answer (see _on_merge_choice).
        self._restore_popup_activation()
        if text != self._remove_overlay.confirm_button.text():
            return
        live_subjects = self._remove_subject(target, target_key)
        if ask_is_stale(live_subjects, subjects):
            if not live_subjects:
                # The event went away while the card waited: a yes could only
                # delete nothing, so the request is dropped instead of asked
                # about again with an empty box.
                logger.info("The delete ask was answered after its event disappeared; dropping it.")
                return
            logger.info("The delete ask outlived its snapshot; asking again from the live store.")
            self._ask_to_remove(jdate=target, key=target_key)
            return
        if target_key is not None:
            self.event_removed_by_key.emit(target_key)
        elif target is not None:
            self.event_removed.emit(target)

    def _remove_subject(self, jdate: Optional[jdatetime.date],
                        key: Optional[str]) -> Dict[str, str]:
        """The keys a delete would remove, with the text each carries right now.

        The card previews ONE event, but a date-level delete removes every entry
        sharing that visible date (``remove_for_date``). Binding the ask to the
        whole set is what lets the answer notice an event added, re-worded or
        deleted alongside the one the card named.
        """
        if key is not None:
            keys = [key] if events_for_key(self.user_events, key) else []
        else:
            keys = keys_matching_date(self.user_events, jdate) if jdate else []
        return {k: str(self.user_events.get(k, {}).get("text", "")) for k in keys}

    def _on_notice_choice(self, text: str):
        """Dismiss the read-only notice.

        There is nothing to answer, so this only tears the surface down: the
        overlay already hid itself, and the dimmer is the calendar's to lower.
        Hover is re-synced for the same reason the delete path does it - the
        blocker was swallowing enter/leave for as long as it was up.
        """
        self._dismiss_active_overlay()
        self.normalize_day_hover()
        # The notice's protection ends with it (see _on_merge_choice).
        self._restore_popup_activation()

    def _remove_event_by_key(self, key: str):
        """Ask to delete the single event under ``key`` (a per-event day row)."""
        if not key or self._active_overlay is not None:
            return
        self._ask_to_remove(key=key)

    def _remove_event(self, jdate: jdatetime.date):
        """Ask to delete the day's event(s) (the date-level day row)."""
        if not jdate:
            return
        # A second request while a confirmation is up would overwrite the pending
        # request, so the first one owns the answer.
        if self._active_overlay is not None:
            return
        self._ask_to_remove(jdate=jdate)

    def _show_date_distance(self, jdate: jdatetime.date):
        """Show how far the clicked day sits from today, in the popup.

        The distance is measured from ``current_date`` rather than a fresh
        ``date.today()``, so it cannot disagree with the ring the calendar drew
        around today.

        Everything lives in the card's box rather than splitting across a
        headline and a detail line: the day total leads, the breakdown follows
        only when it adds something, and the day's own date closes the box. Under
        a month the breakdown *is* the total in different words - same days, same
        direction word - so ``has_calendar_units`` suppresses it instead of
        printing one line twice. Today keeps its own literal, since there is no
        distance to state and both formatters are undefined for it.

        Pending day-cell tooltips are cancelled because the tooltip is a separate
        top-level window and would otherwise draw over this overlay.
        """
        if not jdate:
            return
        # The blocker already covers the grid, so this only guards programmatic
        # callers: a second request would orphan the pending state of whatever is
        # already up.
        if self._active_overlay is not None:
            return
        distance = describe_date_distance(jdate, today=self.current_date)
        # The shared long formatter, also used by the copy menu and the converter.
        date_line = format_jalali_long(jdate)
        if distance.is_today:
            lines = ["تاریخ امروز است.", date_line]
        else:
            lines = [format_distance_total(distance)]
            if distance.has_calendar_units:
                lines.append(format_distance_breakdown(distance))
            lines.append(date_line)
        # Re-worded, not just refilled: the notice card is shared with the report
        # of a dropped confirmation, so title and badge are set per use.
        self._present_notice("فاصله تا امروز", detail="\n".join(lines),
                             glyph=APP_CONFIG.FAS.FA_CLOCK)
