"""
Reminder Card
-------------

The frameless card that surfaces due event reminders over the tray. The
controller owns the lifecycle (it shows, positions and hides the card from
its evaluate step); this module owns the presentation: one row per due
reminder with the event text, the occurrence date and its countdown, a jump
button that asks the calendar to show the occurrence, a «بعداً» button whose
menu defers the row to one of the engine's snooze kinds (the controller
stores the snooze; the row only names its choice), and an ✕ (shown only
when more than one row shares the card - with one row the «باشه» footer is
the whole job, and a per-row glyph there would be a second way to do the
same thing) that closes its row. The «باشه» footer closes every row at once.
A snooze answers with a confirmation line for a few seconds. On a card
holding only that row the whole surface becomes the line - the header, the
rows and the footer leave, and the card either brings them back or closes.
On a card still holding other rows only the snoozed row's slot becomes the
line, at the row's own height, so the header, the other rows and «باشه»
stay up; each line keeps its own hold and «بازگردانی».

The card anchors above the taskbar and grows upward from that anchor, so an
unbounded row list once pushed its own footer under the glass: past the cap
(``_rows_max_height``) the rows scroll inside the card. Below it the
viewport is sized to the entries' content explicitly - a QScrollArea never
shrinks its own viewport on its own, so rows leaving the card once left
their height behind and the survivor stretched to fill it.

Row identity is ``(key, occurrence)`` and membership rides the ack id:
``reconcile`` keeps a row whose ack id is still due (relabeling its
countdown - a midnight can move it), replaces one whose reminder settings
changed while it was showing (same identity, new ack id), and drops
everything else - acked, deleted, or stripped of its reminder. An in-place snooze confirmation keeps its own slot (the due set no longer holds the row it stands for; only its hold's end or its undo removes it, and an undone row returns to the slot its line held). Kept rows are
relabeled in place and only a membership change re-attaches rows, so a
relabel-only round never reflows the card (the per-tick teardown is what
made it twitch). A row's text and its late line are frozen at creation: the
line is a statement about the moment the reminder surfaced, not a live clock.
"""
import os
import sys
import time
import weakref
from datetime import datetime, timedelta
from typing import List, Optional, Sequence

import jdatetime
from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QPainter
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QLayout, QMenu, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from config import APP_CONFIG
from core.reminder_engine import (SNOOZE_CUSTOM_KIND, SNOOZE_DAY_KIND,
                                  SNOOZE_HOUR_KIND, SNOOZE_MINUTES_KIND,
                                  SNOOZE_KINDS, CollapsedDue, is_late,
                                  snooze_target_allowed,
                                  snooze_target_for_clock)
from ui.widgets.arrow_navigation import (NO_TARGET, ArrowMember, ArrowRow,
                                         install_arrow_rows)
from ui.widgets.menu_widgets import PaintedSeparatorMenu
from ui.widgets.reminder_controls import TimeField, reminder_span_color
from ui.widgets.snooze_progress import SnoozeProgress
from ui.widgets.tooltip import FocusTooltipButton
from utils.date_utils import (format_jalali_day_month, format_jalali_long,
                              to_persian_digits)
from utils.display_text import RLM
from utils.event_io import anchored, truncate_preview
from utils.logger import setup_logging
from utils.ui_helpers import (CoverVerdict, FocusRingButton, HWND_TOPMOST,
                              HoverDriverMixin, KEYBOARD_FOCUS_PROPERTY,
                              accent_button_stylesheet, error_color,
                              focus_ring_ink, ghost_button_stylesheet,
                              keyboard_focus_ring_css, legible_on, mix_colors,
                              muted_ink, paint_rounded_card, process_exe_name,
                              scrollbar_stylesheet, win32_cover_verdict,
                              win32_has_topmost_style, win32_z_move)

logger = setup_logging(__name__)

# The keys that close the «بعداً» menu from the keyboard: Escape dismisses it,
# Return/Space/Enter trigger the active action. Watching only these keeps a
# menu closed by mouse unarmed when the popup's focus restore lands on the
# snooze button with PopupFocusReason.
_MENU_CLOSING_KEYS = frozenset((Qt.Key.Key_Escape, Qt.Key.Key_Return,
                                Qt.Key.Key_Enter, Qt.Key.Key_Space))


class _MenuKeyTracker(QObject):
    """Record whether a keypress on the menu closed it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.keyboard_closed = False

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            # A later pointer action closes the menu: that close is not a
            # keyboard close, whatever key was pressed while it was open.
            self.keyboard_closed = False
        elif (event.type() == QEvent.Type.KeyPress
              and event.key() in _MENU_CLOSING_KEYS):
            self.keyboard_closed = True
        return False

# The opt-in Z-order probe: with this variable set, every keep-alive decision
# dumps the windows above the card (class, process, rect, flags) to the log.
# The log a user sends when a flyout or a tray menu still ends up under the
# card: %LOCALAPPDATA%\ShamsiTray\logs\shamsitray.log.
ZORDER_TRACE_ENV = "SHAMSITRAY_ZORDER_TRACE"

# The positionless flags the re-assert rides: no move, no resize, no
# activation - the card asks to be seen, never to be focused or shifted.
_SWP_NOMOVE = 0x2
_SWP_NOSIZE = 0x1
_SWP_NOACTIVATE = 0x10

# The countdown wording for the day count to the occurrence: the same
# «امروز/فردا/پس‌فردا» ladder the holiday viewer uses, then plain days -
# a reminder lead is at most 30 days, so calendar units never apply here.
COUNTDOWN_WORDS = {0: "امروز", 1: "فردا", 2: "پس‌فردا"}
JUMP_ACTION_NAME = "نمایش در تقویم"
CLOSE_ROW_ACTION_NAME = "بستن این یادآوری"
SNOOZE_ACTION_NAME = "بعداً"
# The «بعداً» menu's one label per engine kind; the kinds themselves are the
# engine's stable ids and the wording lives here, beside the other captions.
SNOOZE_KIND_LABELS = {
    SNOOZE_MINUTES_KIND: "۱۰ دقیقه دیگر",
    SNOOZE_HOUR_KIND: "۱ ساعت دیگر",
    SNOOZE_DAY_KIND: "فردا",
}
# The menu's last row: the clock is the user's to name, so it is not a kind
# (no fixed resurface rule) and the choice turns the card into the clock
# strip instead of deferring at once.
SNOOZE_CUSTOM_LABEL = "زمان دلخواه"
UNDO_SNOOZE_ACTION_NAME = "بازگردانی"

# The clock strip's own wording: the two answers, the clock field's reader
# name, and the refusal the confirm blocks on (the picked clock can only
# land after the event day, so the snooze could never bring the row back).
SNOOZE_CONFIRM_CAPTION = "تعویق"
SNOOZE_CANCEL_CAPTION = "لغو"
CLOCK_ACCESSIBLE_NAME = "ساعت بازگشت یادآوری"
SNOOZE_PAST_TEXT = "بعد از روز رویداد است."
# The strip's one row is the clock field's own height (the editor's chips),
# so the whole surface is the card's margins plus this row: 380x50.
SNOOZE_STRIP_ROW_HEIGHT = 26


def snooze_target_text(target: datetime, now: datetime) -> str:
    """The strip's sentence: which day the picked clock lands on.

    Today and tomorrow say their word beside the clock; anything further
    names its Jalali day, the row's own late-line shape. The sentence opens
    on a strong RTL word, so the digit run renders correctly without a
    bidi mark.
    """
    clock = to_persian_digits(target.strftime("%H:%M"))
    days = (target.date() - now.date()).days
    if days == 0:
        return f"امروز، ساعت\u00a0{clock}"
    if days == 1:
        return f"فردا، ساعت\u00a0{clock}"
    day = jdatetime.date.fromgregorian(date=target.date())
    return f"{format_jalali_day_month(day)}، ساعت\u00a0{clock}"


def countdown_text(days_remaining: int) -> str:
    if days_remaining in COUNTDOWN_WORDS:
        return COUNTDOWN_WORDS[days_remaining]
    return f"{to_persian_digits(days_remaining)} روز دیگر"


def late_reminder_text(fire_at: datetime, now: datetime) -> str:
    """The late row's own line: which reminder fired late, and at what time.

    A late row used to carry a «گذشته» tag on the event's date line, which
    read as if the EVENT's date had passed. This line names the reminder
    instead: a fire earlier today reads «یادآوری برای ساعت ۰۹:۳۰ بود», an
    earlier day names its own day («یادآوری برای ۲۳ آبان، ساعت ۰۹:۳۰ بود»).
    The clock joins with the app's «، ساعت» and its no-break space, the
    editor's own summary joiner. A collapsed daily row passes the newest due
    chain day's fire time, so the line names the fire the row stands for."""
    clock = to_persian_digits(fire_at.strftime("%H:%M"))
    if fire_at.date() == now.date():
        return f"یادآوری برای ساعت\u00a0{clock} بود"
    fire_date = jdatetime.date.fromgregorian(date=fire_at.date())
    return (f"یادآوری برای {format_jalali_day_month(fire_date)}،"
            f" ساعت\u00a0{clock} بود")


def _zorder_trace_enabled() -> bool:
    """Whether ``SHAMSITRAY_ZORDER_TRACE`` asks for the Z-order dump."""
    value = os.environ.get(ZORDER_TRACE_ENV, "").strip().casefold()
    return value not in ("", "0", "false", "no", "off")


def snooze_confirmation_text(until: datetime, now: datetime) -> str:
    """The snooze confirmation's wording: the real resurface time in
    Persian digits. A target on a later day names that day beside the clock -
    a «فردا» resurface is tomorrow at the reminder's own time, not this
    session's clock.

    The wording opens on the strong RTL «تا», so the paragraph base is
    RTL and the digit run renders left-to-right inside it - correct
    placement without a bidi mark. The day comes from the two dates, not
    from the menu choice that produced the target: the clock alone is
    ambiguous for anything landing after midnight, whichever row picked it.
    """
    clock = to_persian_digits(until.strftime("%H:%M"))
    days = (until.date() - now.date()).days
    if days == 1:
        when = f"فردا {clock}"
    elif days > 1:
        day = jdatetime.date.fromgregorian(date=until.date())
        when = f"{format_jalali_day_month(day)}، ساعت\u00a0{clock}"
    else:
        when = clock
    return f"تا {when} به تعویق افتاد"


# The «بازگردانی» button's accent wash, per state: the card's own ground
# blended toward the accent, so the button reads as part of the row rather
# than a second primary action (the solid accent belongs to «باشه»).
UNDO_BUTTON_WASH = 0.16
UNDO_BUTTON_HOVER_WASH = 0.26
UNDO_BUTTON_PRESSED_WASH = 0.34


def undo_button_stylesheet(palette: dict) -> str:
    """The confirmation row's «بازگردانی»: a quiet accent button.

    The shape and height match the card's «باشه» - the same padding, border
    and weight - while the fill is the card's ground washed toward the
    accent and the ink is floored against that wash (the raw accent is a
    button fill, not small-text ink)."""
    font = APP_CONFIG.FONT_FAMILY
    wash = mix_colors(palette['BACKGROUND_COLOR'],
                      palette['ACCENT_COLOR'], UNDO_BUTTON_WASH)
    hover = mix_colors(palette['BACKGROUND_COLOR'],
                       palette['ACCENT_COLOR'], UNDO_BUTTON_HOVER_WASH)
    pressed = mix_colors(palette['BACKGROUND_COLOR'],
                         palette['ACCENT_COLOR'], UNDO_BUTTON_PRESSED_WASH)
    ink = legible_on(palette['ACCENT_COLOR'], wash)
    return (
        f"QPushButton {{ background-color: {wash}; color: {ink}; "
        "border: 2px solid transparent; border-radius: 8px; "
        f"padding: 8px 18px; font-family: '{font}'; font-weight: bold; }}"
        f"QPushButton:hover {{ background-color: {hover}; }}"
        f"QPushButton:pressed {{ background-color: {pressed}; }}"
        + keyboard_focus_ring_css(
            "QPushButton", palette,
            color=focus_ring_ink(wash, palette['BACKGROUND_COLOR'])))


def confirmation_glyph_stylesheet(palette: dict) -> str:
    """The confirmation line's clock glyph: the muted span grey (an accent
    glyph would compete with the button), floored against the card."""
    return (f"color: {reminder_span_color(palette)}; font-family: "
            f"'{APP_CONFIG.FONT_AWESOME_FAMILY}'; font-size: 13px; "
            "background: transparent; border: none;")


def confirmation_label_stylesheet(palette: dict) -> str:
    """The confirmation line's sentence: the app font and primary ink."""
    return (f"color: {palette['TEXT_COLOR']}; font-family: "
            f"'{APP_CONFIG.FONT_FAMILY}'; font-size: 13px; "
            "background: transparent; border: none;")


class _StripRow(QFrame):
    """The clock strip's container, whose height the card sets on purpose.

    On a multi-row card the strip holds the snoozed row's own slot and wears
    that row's height, so the header, the other rows and «باشه» do not move -
    the rule the in-place snooze line beside it follows. A plain container
    answers its layout's hint (the 26px controls), and the rows list measures
    the entries themselves, so the list would shrink by the difference the
    moment the strip arrived. While the card sets one fixed height, that
    height IS the hint.

    Standing in a row's slot the strip also wears that row's block - its
    field fill, hairline and radius, with the row's own inner padding - so
    the ask reads as the block changing what it asks, not as the block
    disappearing. A lone row's strip is the card's whole surface instead,
    where it prints on the card's ground like the confirmation line beside
    it.
    """

    # The replaced row's own inner padding, worn while the strip holds its
    # slot (``ReminderRow``'s layout margins).
    SLOT_MARGINS = (10, 8, 8, 8)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ReminderStrip")
        self.inline = False

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        if self.minimumHeight() == self.maximumHeight():
            return QSize(hint.width(), self.minimumHeight())
        return hint

    def set_inline(self, inline: bool) -> None:
        """Take the row's chrome (and padding) or give it back."""
        inline = bool(inline)
        if inline == self.inline:
            return
        self.inline = inline
        left, top, right, bottom = self.SLOT_MARGINS if inline else (0, 0, 0, 0)
        self.layout().setContentsMargins(left, top, right, bottom)
        self.update_styles()

    def update_styles(self) -> None:
        palette = APP_CONFIG.get_current_palette()
        kids = ("QFrame#ReminderStrip QLabel { border: none; "
                "background: transparent; }")
        if self.inline:
            self.setStyleSheet(
                f"QFrame#ReminderStrip {{ background-color: "
                f"{palette['INPUT_BG_COLOR']}; border: 1px solid "
                f"{palette['CALENDAR_BORDER_COLOR']}; border-radius: 10px; }}"
                + kids)
            return
        self.setStyleSheet(
            "QFrame#ReminderStrip { background: transparent; border: none; }"
            + kids)


class SnoozeConfirmation(QFrame):
    """The snoozed row's in-place stand-in on a card that still holds rows.

    A row snoozed on a multi-row card leaves one line behind in its own
    slot, not the whole card: the line wears the row's chrome at the row's
    own height, so the header, the other rows and «باشه» stay exactly
    where they were. The card-level line (``ReminderCard.confirmation_row``)
    remains the lone row's presentation, where there is no other copy to
    keep. Each confirmation owns its hold timer and its undo ask - two
    snoozes never share a line - and only names its ids; the controller
    decides what the undo means."""

    undo_requested = Signal(object)  # this confirmation
    expired = Signal(object)         # this confirmation

    def __init__(self, until: datetime, now: datetime, ids: Sequence[str],
                 identity, height: int, parent=None):
        super().__init__(parent)
        self.setObjectName("SnoozeConfirmation")
        self.ids = tuple(ids)
        # The deferral this line confirms: an undo lifts only entries still
        # holding this exact resurface time, never a newer snooze stored
        # under the same id group after the line's facts changed.
        self.until = until
        # The (key, occurrence) the line stands for: the row it replaced,
        # so an undo can hand the returning row the same slot back.
        self.identity = identity
        # The replaced row's height, pinned: the line must cost exactly
        # what the row cost so nothing around it moves while it shows.
        self.pinned_height = max(1, int(height))
        self.setFixedHeight(self.pinned_height)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 8, 8)
        layout.setSpacing(6)
        self.glyph = QLabel(APP_CONFIG.FAS.FA_CLOCK)
        layout.addWidget(self.glyph)
        self.label = QLabel(snooze_confirmation_text(until, now))
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.label)
        layout.addStretch(1)
        self.undo_button = FocusRingButton(UNDO_SNOOZE_ACTION_NAME)
        self.undo_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_button.clicked.connect(self._undo)
        layout.addWidget(self.undo_button)
        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.setTimerType(Qt.TimerType.PreciseTimer)
        self._hold.timeout.connect(lambda: self.expired.emit(self))
        self.progress = SnoozeProgress(self, self._hold, inline=True,
                                       undo_button=self.undo_button)
        self.update_styles()

    def start_hold(self, ms: int) -> None:
        self.progress.start(ms)

    def stop_hold(self) -> None:
        self.progress.stop()

    def _undo(self) -> None:
        self.stop_hold()
        self.undo_requested.emit(self)

    def sizeHint(self) -> QSize:
        """The row's own height, never the layout's: the line must cost
        exactly what the row it replaced cost."""
        hint = super().sizeHint()
        return QSize(hint.width(), self.pinned_height)

    def update_styles(self) -> None:
        """Re-theme the line for the current palette: the row's own chrome
        (so it reads as the row it replaced) around the same sentence,
        glyph and quiet accent button the card-level line uses."""
        palette = APP_CONFIG.get_current_palette()
        self.setStyleSheet(
            f"QFrame#SnoozeConfirmation {{ background-color: "
            f"{palette['INPUT_BG_COLOR']}; border: 1px solid "
            f"{palette['CALENDAR_BORDER_COLOR']}; border-radius: 10px; }}"
            "QFrame#SnoozeConfirmation QLabel { border: none; "
            "background: transparent; }")
        self.glyph.setStyleSheet(confirmation_glyph_stylesheet(palette))
        self.label.setStyleSheet(confirmation_label_stylesheet(palette))
        self.undo_button.setStyleSheet(undo_button_stylesheet(palette))


class ReminderRow(QFrame):
    """One due event: text over its date line, the jump, «بعداً» and ✕
    glyphs.

    The row stands for a collapsed id group (one presentation row per
    ``(key, occurrence)``): a chain's accumulated days share the row, and
    every ask the row makes - ack, snooze, jump - carries the whole group
    or the identity, never one hidden day."""

    jump_requested = Signal(str, object)  # key, occurrence
    ack_requested = Signal(list)          # the row's ack id group
    # ack id group, snooze kind (SNOOZE_CUSTOM_KIND for the «زمان دلخواه…»
    # row), and the explicit resurface time a custom ask named (None for a
    # kind, whose resurface the engine computes).
    snooze_requested = Signal(list, str, object)

    def __init__(self, item: CollapsedDue, now: datetime, parent=None,
                 resurfaced: bool = False):
        super().__init__(parent)
        self.setObjectName("ReminderRow")
        self.ids = tuple(item.ids)
        self.key = item.key
        self.occurrence = item.occurrence
        self.days_remaining = item.days_remaining
        # The controller's day-kind snooze lands tomorrow at this row's own
        # fire clock, so the row carries the fire time it surfaced with -
        # the newest due day's, whose clock every chain day of the group
        # shares.
        self.fire_at = item.fire_at
        # The «بعداً» kinds this row may offer; the controller narrows them
        # to the ones whose resurface is still an honest target for the
        # occurrence, and says whether the «زمان دلخواه…» row has one left.
        self._snooze_kinds = SNOOZE_KINDS
        self._snooze_custom = True
        # Frozen at first display: the line says the reminder surfaced late,
        # not that it is late right now - a later reconcile never re-judges.
        # A resurfaced row carries no line: its resurface was the user's own
        # deferral, so a lateness note would scold a punctual reminder.
        self._late = False if resurfaced else is_late(item.fire_at, now)
        self._late_text = (late_reminder_text(item.fire_at, now)
                           if self._late else "")
        # The text is frozen too: an edited event re-enters the card through
        # the store-change path as a fresh row, never as a reworded one. The
        # display form is anchored per line for the RTL label; the accessible
        # name carries the raw text - the marks are for the renderer only.
        self._text = anchored(truncate_preview(item.text))
        self.raw_text = item.text

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 8, 8)
        layout.setSpacing(6)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(2)
        self.text_label = QLabel(self._text)
        self.text_label.setTextFormat(Qt.TextFormat.PlainText)
        self.text_label.setWordWrap(True)
        self.text_label.setAccessibleName(item.text)
        text_box.addWidget(self.text_label)
        self.meta_label = QLabel()
        self.meta_label.setTextFormat(Qt.TextFormat.RichText)
        text_box.addWidget(self.meta_label)
        # The late line sits under the date/countdown line and names the
        # REMINDER's own fire time. It is a container widget, so hiding it
        # leaves no layout slot behind - a punctual row keeps the shape it
        # always had, and the card's fitted height follows the line when it
        # is there.
        self.late_row = QWidget(self)
        late_layout = QHBoxLayout(self.late_row)
        late_layout.setContentsMargins(0, 0, 0, 0)
        late_layout.setSpacing(4)
        self.late_glyph = QLabel(APP_CONFIG.FAS.FA_BELL)
        late_layout.addWidget(self.late_glyph)
        self.late_label = QLabel(self._late_text)
        late_layout.addWidget(self.late_label, 1)
        self.late_row.setVisible(self._late)
        text_box.addWidget(self.late_row)
        if self._late:
            # The glyph is a private-use character and says nothing on its
            # own: the row's accessible description is the sentence.
            self.setAccessibleDescription(self._late_text)
        layout.addLayout(text_box, 1)

        self.jump_button = FocusTooltipButton(APP_CONFIG.FAS.FA_CALENDAR_DAY)
        self.jump_button.setToolTip(JUMP_ACTION_NAME)
        self.snooze_button = FocusTooltipButton(APP_CONFIG.FAS.FA_CLOCK)
        self.snooze_button.setToolTip(SNOOZE_ACTION_NAME)
        self.ack_button = FocusTooltipButton(APP_CONFIG.FAS.FA_XMARK)
        self.ack_button.setToolTip(CLOSE_ROW_ACTION_NAME)
        for button in (self.jump_button, self.snooze_button, self.ack_button):
            button.setFixedSize(34, 34)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            layout.addWidget(button)
        # The buttons' own text is a private-use glyph, which is all a screen
        # reader could make of it; the name says what the icon means.
        self.jump_button.setAccessibleName(JUMP_ACTION_NAME)
        self.snooze_button.setAccessibleName(SNOOZE_ACTION_NAME)
        self.ack_button.setAccessibleName(CLOSE_ROW_ACTION_NAME)
        # The card owns the gate: the ✕ means «this one, not the others», and
        # with a single row the «باشه» footer already says exactly that.
        self.ack_button.hide()

        self.jump_button.clicked.connect(
            lambda: self.jump_requested.emit(self.key, self.occurrence))
        self.ack_button.clicked.connect(
            lambda: self.ack_requested.emit(list(self.ids)))
        self.snooze_button.clicked.connect(self._open_snooze_menu)
        self.update_styles()

    def set_days_remaining(self, days_remaining: int) -> None:
        """Relabel the countdown after a midnight moved the day count."""
        if days_remaining != self.days_remaining:
            self.days_remaining = days_remaining
            self._refresh_meta()

    def set_ack_visible(self, visible: bool) -> None:
        """The per-row ✕ only while more than one row shares the card.

        The card calls this with the row count on every round: with one row
        the footer is the whole job, and a second row is what makes per-row
        closing a choice worth having."""
        self.ack_button.setVisible(visible)

    def set_snooze_options(self, kinds: Sequence[str], *,
                           custom: bool) -> None:
        """Narrow the «بعداً» menu to the choices still honest for this row.

        A kind whose resurface would not be an honest target is not offered;
        ``custom`` says whether the «زمان دلخواه…» row still has a clock that
        could be. With nothing left at all the button hides outright. Hiding
        costs no height (the two text lines dominate the row's hint) and
        never promises a menu the controller would refuse."""
        self._snooze_kinds = tuple(kinds)
        self._snooze_custom = bool(custom)
        self.snooze_button.setVisible(
            bool(self._snooze_kinds) or self._snooze_custom)

    def _build_snooze_menu(self) -> QMenu:
        """The «بعداً» menu: one action per kind this row still offers, then
        the «زمان دلخواه» row - the shared popup chrome dressed for plain
        actions (the app font, the padded hover row, separators painted by the
        menu itself - full menu width, device-snapped, the tray and day menus'
        own divider recipe).

        Every row is divided from its neighbour, the tray menu's own reading:
        four answers of equal weight are a list, and a list whose rows sit
        flush against each other reads as one paragraph.

        Each label leads with an RLM: the digits are weak, and a popup whose
        paragraph base resolves LTR strands «۱۰» at the far end («دقیقه دیگر
        ۱۰») - the mark pins the base RTL the way the label helpers do. The
        wording itself stays SNOOZE_KIND_LABELS'. The menu direction is RTL
        as well - the mark is what survives whatever the platform does to a
        popup's direction."""
        menu = PaintedSeparatorMenu(self)
        menu.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        choices = [(kind, SNOOZE_KIND_LABELS[kind]) for kind in self._snooze_kinds]
        if self._snooze_custom:
            choices.append((SNOOZE_CUSTOM_KIND, SNOOZE_CUSTOM_LABEL))
        for index, (kind, caption) in enumerate(choices):
            if index:
                menu.addSeparator()
            action = menu.addAction(RLM + caption)
            action.triggered.connect(
                lambda _checked=False, kind=kind:
                self._emit_after_menu_close(menu, kind))
        return menu

    def _open_snooze_menu(self) -> None:
        if not self._snooze_kinds and not self._snooze_custom:
            return
        menu = self._build_snooze_menu()
        card = self.window()
        begin = getattr(card, "_begin_card_popup", None)
        end = getattr(card, "_end_card_popup", None)
        if begin is not None:
            begin()
        menu.aboutToShow.connect(lambda: self._place_menu_above_the_card(menu))
        menu.aboutToHide.connect(lambda: end() if end is not None else None)
        key_tracker = _MenuKeyTracker(menu)
        menu.installEventFilter(key_tracker)
        try:
            menu.exec(self.snooze_button.mapToGlobal(
                self.snooze_button.rect().center()))
            # Escape and keyboard activation restore focus to the snooze
            # button with PopupFocusReason, which the keyboard-ring mixin
            # excludes; re-arm the ring for a keyboard close only.
            if key_tracker.keyboard_closed:
                try:
                    if self.snooze_button.hasFocus():
                        self.snooze_button.arm_keyboard_ring()
                except RuntimeError:
                    # A reconcile pass during the exec loop can drop this row
                    # and its button before the menu loop returns.
                    pass
        finally:
            # Both the hide signal and this guard end the pause; the card's
            # ``_end_card_popup`` is idempotent, so the second one is a no-op.
            if end is not None:
                end()
            try:
                menu.deleteLater()
            except RuntimeError:
                # A reconcile pass during the nested exec loop can drop this
                # row and delete its child menu before this finally runs; the
                # wrapper is already gone, so there is nothing left to defer.
                pass

    def _place_menu_above_the_card(self, menu: QMenu) -> None:
        """(Windows) Put the popup at the top of the topmost band.

        Pausing the card's keep-alive stops it climbing, but the menu's own
        place in the band is what decides who covers whom: Qt gives a popup
        ``WS_EX_TOPMOST`` without promising it is the topmost one. The ask is
        the card's own typed call, made once the popup has a real handle."""
        if sys.platform != "win32":
            return
        timer = QTimer(menu)
        timer.setSingleShot(True)
        timer.timeout.connect(
            lambda: win32_z_move(int(menu.winId()), HWND_TOPMOST,
                                 _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE))
        timer.start(0)

    def _emit_after_menu_close(self, menu: QMenu, kind: str,
                               target: Optional[datetime] = None) -> None:
        """Close the menu first, then emit: the evaluate the choice triggers
        may drop this very row (a snoozed row leaves the card), and a row
        torn down while its menu still holds the grab is the sequencing
        hazard the day cell's deferral documents.

        A child timer, never a static singleShot: the deferral dies with this
        row - the timer and the payload are both parked on it."""
        menu.close()
        self._snooze_deferral = (list(self.ids), kind, target)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._emit_deferred_snooze)
        self._snooze_deferral_timer = timer
        timer.start(50)

    def _emit_deferred_snooze(self) -> None:
        ack_ids, kind, target = self._snooze_deferral
        self._snooze_deferral = None
        self.snooze_requested.emit(ack_ids, kind, target)

    def _refresh_meta(self) -> None:
        palette = APP_CONFIG.get_current_palette()
        sep = f"<span style='color:{palette['GREY_COLOR']}'> · </span>"
        # The date span is the row's muted ink, floored against the row's
        # field fill - the ground it prints on.
        date_ink = muted_ink(palette, palette["INPUT_BG_COLOR"])
        parts = [
            f"<span style='color:{date_ink}'>"
            f"{format_jalali_long(self.occurrence, with_weekday=False)}</span>",
            f"<span style='color:{palette['ACCENT_COLOR']}; font-weight:bold'>"
            f"{countdown_text(self.days_remaining)}</span>",
        ]
        self.meta_label.setText(sep.join(parts))

    def update_styles(self) -> None:
        """Re-theme the row for the current palette."""
        palette = APP_CONFIG.get_current_palette()
        font = APP_CONFIG.FONT_FAMILY
        self.setStyleSheet(
            f"QFrame#ReminderRow {{ background-color: {palette['INPUT_BG_COLOR']}; "
            f"border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; border-radius: 10px; }}"
            f"QFrame#ReminderRow QLabel {{ border: none; background: transparent; }}")
        self.text_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{font}'; "
            "font-size: 13px; font-weight: bold;")
        self._refresh_meta()
        self.meta_label.setStyleSheet(f"font-family: '{font}'; font-size: 12px;")
        # The late line is information, not an error: the row's muted ink,
        # floored against the same field fill the date span prints on.
        late_ink = muted_ink(palette, palette["INPUT_BG_COLOR"])
        self.late_glyph.setStyleSheet(
            f"color: {late_ink}; font-family: '{APP_CONFIG.FONT_AWESOME_FAMILY}'; "
            "font-size: 11px; background: transparent; border: none;")
        self.late_label.setStyleSheet(
            f"color: {late_ink}; font-family: '{font}'; font-size: 12px; "
            "background: transparent; border: none;")
        icon_base = (f"font-family: '{APP_CONFIG.FONT_AWESOME_FAMILY}'; font-size: 14px; "
                     "border: 1px solid transparent; border-radius: 17px; background: transparent;")
        for button in (self.jump_button, self.snooze_button, self.ack_button):
            button.setStyleSheet(
                f"QPushButton {{ color: {palette['GREY_COLOR']}; {icon_base} }}"
                f"QPushButton:hover {{ color: {palette['TEXT_COLOR']}; "
                f"background-color: {palette['HOVER_BG']}; }}"
                + keyboard_focus_ring_css(
                    "QPushButton", palette,
                    color=focus_ring_ink(palette['INPUT_BG_COLOR'],
                                         palette['INPUT_BG_COLOR'])))


class ReminderCard(HoverDriverMixin, QWidget):
    """The reminder surface: bell header, one row per due event, «باشه».

    A non-activating top-level window: it never steals focus when it shows
    and stays up until the controller hides it - outside clicks do not
    dismiss it, because an unacknowledged reminder that a stray click eats
    is a reminder the user never saw. ``screen`` is the tray's screen; the
    controller positions the card after showing it. Snoozing rides the same
    re-emit wiring as the jump and the ack: a row only names its choice,
    the controller decides what it means. A row's asks carry its whole id
    group (the chain days it stands for), never one hidden day.
    """

    jump_requested = Signal(str, object)  # key, occurrence
    acknowledge_requested = Signal(list)  # ack ids
    snooze_requested = Signal(list, str, object)  # ack ids, kind, target
    snooze_undo_requested = Signal(list, object)  # id group, committed until
    # The strip's own answer: the id group it was opened for, the clock the
    # user committed (the exact target a snooze stores) and the occurrence
    # whose event day that target has to stay on or before.
    custom_snooze_requested = Signal(list, object, object)
    # The card re-fitted its own height outside a controller round (an
    # in-place line left or returned its row): the controller's positioning
    # owns the screen anchor, so it must be re-applied.
    layout_changed = Signal()

    CARD_WIDTH = 380

    # How long the snooze confirmation line stays on the card; the hold
    # also keeps an emptied card visible for it before the close.
    SNOOZE_CONFIRMATION_MS = 5000

    # How often a visible card re-claims the topmost spot. A later
    # always-on-top window shown after the card covers it until something
    # puts the card back; one Win32 call (~0.16 ms) every few seconds makes
    # that self-healing without polling the window list.
    TOPMOST_REASSERT_MS = 3000

    # The rows' viewport never grows past this design cap; more reminders
    # scroll instead of pushing the anchored card under the taskbar.
    ROWS_MAX_HEIGHT_PX = 360
    SCROLLBAR_GAP_PX = 4
    # On a tiny work area the cap yields, but never below this: two-ish rows
    # must stay reachable even there.
    ROWS_MIN_HEIGHT_PX = 120
    # One number owning the screen-fit reserve: header, footer, margins and
    # spacings - the card's everything except its rows' viewport.
    CHROME_RESERVE_PX = 170

    @staticmethod
    def _card_width(screen) -> int:
        """The fixed width: the designed 380px, narrowed on a work area
        narrower than the card so the rows never ride outside it."""
        if screen is None:
            return ReminderCard.CARD_WIDTH
        available = screen.availableGeometry().width()
        return max(1, min(ReminderCard.CARD_WIDTH, available - 40))

    @staticmethod
    def _rows_max_height(screen) -> int:
        """The rows viewport's cap on this screen: the design cap, yielded
        so the capped card (plus its chrome and the anchor's edge gaps) still
        fits the work area, floored so a tiny screen keeps two rows
        reachable."""
        if screen is None:
            return ReminderCard.ROWS_MAX_HEIGHT_PX
        available = screen.availableGeometry().height()
        return max(ReminderCard.ROWS_MIN_HEIGHT_PX,
                   min(ReminderCard.ROWS_MAX_HEIGHT_PX,
                       available - ReminderCard.CHROME_RESERVE_PX))

    def __init__(self, parent=None, screen=None):
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        # WindowStaysOnTopHint must ride the flag set after construction: a
        # Tool window that never activates still has to sit above the other
        # apps the user is working in.
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowTitle("یادآوری رویدادها")
        if APP_CONFIG.ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(APP_CONFIG.ICON_PATH)))
        self.setFixedWidth(self._card_width(screen))
        # The width the fit applies with its height: the anchor takes both in
        # ONE geometry change, so a screen retarget never resizes at the old
        # place before the anchored rect lands.
        self._target_width = self.width()

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(14, 12, 14, 12)
        main_layout.setSpacing(8)
        # The card owns its own height (see _apply_card_size); the layout must
        # never resize the window behind its back. Without this, showing the
        # confirmation's regions back one at a time re-activated the layout
        # and grew the visible card three times at the OLD anchor before the
        # anchored size landed.
        main_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)

        # The regions the snooze confirmation takes off the surface live in
        # container widgets: hiding one leaves no layout slot or gap behind
        # (the few extra pixels the old addSpacing items carried are these
        # containers' margins now, hidden with them).
        self.header_row = QWidget()
        header = QHBoxLayout(self.header_row)
        header.setContentsMargins(0, 0, 0, 2)
        header.setSpacing(6)
        self.header_glyph = QLabel(APP_CONFIG.FAS.FA_BELL)
        header.addWidget(self.header_glyph)
        self.header_label = QLabel("یادآوری")
        header.addWidget(self.header_label)
        header.addStretch()
        main_layout.addWidget(self.header_row)

        self.rows_layout = QVBoxLayout()
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(6)
        rows_host = QWidget()
        rows_host.setLayout(self.rows_layout)
        # The rows scroll instead of growing the card past the screen: an
        # unbounded card once pushed its own «باشه» under the taskbar it
        # anchors above. maximumHeight is the pre-fit guard for the hint
        # path; the real sizing is _fit_rows_height, which sizes the
        # viewport to the rows' content on every membership change - a
        # QScrollArea never shrinks its own viewport on its own.
        self._rows_cap = self._rows_max_height(screen)
        self.rows_scroll = QScrollArea(self)
        self.rows_scroll.setWidgetResizable(True)
        self.rows_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.rows_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rows_scroll.setMaximumHeight(self._rows_cap)
        self.rows_scroll.setWidget(rows_host)
        self.rows_scroll.viewport().installEventFilter(self)
        self.rows_scroll.verticalScrollBar().installEventFilter(self)
        self.rows_scroll.verticalScrollBar().rangeChanged.connect(self._sync_scrollbar_gap)
        main_layout.addWidget(self.rows_scroll)

        self.footer_row = QWidget()
        footer = QHBoxLayout(self.footer_row)
        footer.setContentsMargins(0, 4, 0, 0)
        self.ack_all_button = FocusRingButton("باشه")
        self.ack_all_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ack_all_button.clicked.connect(self._ack_all)
        footer.addStretch()
        footer.addWidget(self.ack_all_button)
        footer.addStretch()
        main_layout.addWidget(self.footer_row)

        # The snooze confirmation: while it shows it owns the card alone
        # (the header, the rows and «باشه» leave the surface), so the card
        # shrinks to this one row for the seconds it stays up. The clock
        # glyph opens the line at the reading edge, and «بازگردانی» closes
        # it as a real button at the row's end.
        self.confirmation_row = QWidget()
        confirm_layout = QHBoxLayout(self.confirmation_row)
        confirm_layout.setContentsMargins(0, 0, 0, 0)
        confirm_layout.setSpacing(6)
        self.confirmation_glyph = QLabel(APP_CONFIG.FAS.FA_CLOCK)
        confirm_layout.addWidget(self.confirmation_glyph)
        self.confirmation_label = QLabel()
        self.confirmation_label.setTextFormat(Qt.TextFormat.PlainText)
        self.confirmation_label.setWordWrap(True)
        confirm_layout.addWidget(self.confirmation_label)
        confirm_layout.addStretch(1)
        self.undo_snooze_button = FocusRingButton(UNDO_SNOOZE_ACTION_NAME)
        self.undo_snooze_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_snooze_button.clicked.connect(self._undo_clicked)
        confirm_layout.addWidget(self.undo_snooze_button)
        main_layout.addWidget(self.confirmation_row)
        self.confirmation_row.hide()

        # The custom-snooze strip: the «زمان دلخواه» answer turns the whole
        # card into ONE row - the clock, the day it lands on, «تعویق» and
        # «لغو» - the confirmation shape's sibling. The clock opens on the
        # row's own fire time, so naming that time again is one Enter away;
        # the prefilled value is a real answer (there is no "not picked yet"
        # state here, unlike the dialog this replaced). The strip is its own
        # container so hiding it leaves no slot behind.
        self.custom_row = _StripRow()
        strip = QHBoxLayout(self.custom_row)
        strip.setContentsMargins(0, 0, 0, 0)
        # The confirmation line's own rhythm: the strip and the line are the
        # same row read in the same place, so they share one spacing. It is
        # also what gives the refusal sentence its room on a card narrow
        # enough to need it (the rows list's rail takes a column of the
        # strip's width there).
        strip.setSpacing(6)
        self.custom_glyph = QLabel(APP_CONFIG.FAS.FA_CLOCK)
        strip.addWidget(self.custom_glyph)
        self.custom_clock = TimeField()
        self.custom_clock.setAccessibleName(CLOCK_ACCESSIBLE_NAME)
        strip.addWidget(self.custom_clock)
        self.custom_hint = QLabel("")
        self.custom_hint.setTextFormat(Qt.TextFormat.PlainText)
        # The sentence owns the row's slack instead of a spacer beside it:
        # the refused wording is the strip's longest, and a fixed hint rect
        # (the label's own size hint, which measures a hair under the glyphs)
        # was the shape that clipped its last words. Right-aligned in RTL, the
        # text still hugs the clock; only the room around it grows.
        self.custom_hint.setSizePolicy(QSizePolicy.Policy.Expanding,
                                       QSizePolicy.Policy.Preferred)
        strip.addWidget(self.custom_hint)
        self.snooze_confirm_button = FocusRingButton(SNOOZE_CONFIRM_CAPTION)
        self.snooze_confirm_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snooze_confirm_button.clicked.connect(self._confirm_custom_snooze)
        self.snooze_cancel_button = FocusRingButton(SNOOZE_CANCEL_CAPTION)
        self.snooze_cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snooze_cancel_button.clicked.connect(self._cancel_custom_snooze)
        for button in (self.snooze_confirm_button,
                       self.snooze_cancel_button):
            button.setFixedHeight(SNOOZE_STRIP_ROW_HEIGHT)
            strip.addWidget(button)
        main_layout.addWidget(self.custom_row)
        self.custom_row.hide()
        self.custom_clock.changed.connect(self._refresh_custom)
        # The strip's facts: the id group it was opened for, the occurrence
        # its target may not pass, the clock seam it judges against and the
        # target the user's clock resolves to right now (None while the
        # clock is torn or the target is refused).
        self._custom_active = False
        # True while the strip holds a row's own slot inside the rows list
        # (a card that still has other rows), False when it is the whole
        # surface (the lone row's card).
        self._custom_inline = False
        self._custom_slot_row: Optional[ReminderRow] = None
        self._custom_ids: tuple = ()
        self._custom_occurrence = None
        # The row identity and full id group the ask was opened for; the
        # reconcile validates the ask against the fresh due set through
        # these regardless of inline or lone presentation.
        self._custom_subject = None
        self._custom_original_ids: tuple = ()
        self._custom_now = None
        self._custom_target: Optional[datetime] = None
        # The live clock the open strip re-validates against; held weakly
        # like the anchor, and absent in direct card use (the clock it
        # opened with then stands).
        self._clock_provider = None

        # The hold: set while the confirmation shows, it keeps the empty
        # card visible for the line - the reconcile the snoozing evaluate
        # runs would otherwise close the card before the line is read.
        self._confirmation_timer = QTimer(self)
        self._confirmation_timer.setSingleShot(True)
        self._confirmation_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._confirmation_timer.timeout.connect(self._end_snooze_confirmation)
        self._confirmation_progress = SnoozeProgress(
            self, self._confirmation_timer, inline=False, undo_button=self.undo_snooze_button)
        self._confirmation_active = False
        self._confirmation_ids: tuple = ()
        self._confirmation_until: Optional[datetime] = None

        # The display order: due rows and the in-place snooze lines that
        # stand in a snoozed row's slot. ``_rows`` is the rows-only view the
        # controller iterates.
        self._entries: List = []
        # The slot a returning row goes back to after an inline undo:
        # (identity, index), consumed by the next reconcile.
        self._pending_return = None
        # The in-place line an undo is waiting on: it keeps its slot until
        # the walk-back lands the row in it (or closes it, when nothing
        # walks back).
        self._undoing_line = None

        # The topmost keep-alive: runs only while the card is up, has a row,
        # is not ordered under the calendar (``order_below``) and owns no
        # open popup of its own. A hidden or empty card has nothing to keep
        # on top; a card whose «بعداً» menu is open must not climb over that
        # menu, which is a window of this same process, and a card ordered
        # under the calendar must not climb back over it either.
        self._below_calendar = False
        self._popup_open = False
        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(self.TOPMOST_REASSERT_MS)
        self._topmost_timer.timeout.connect(self._reassert_topmost)
        # One style-loss warning per show: a repeat would only spam the log
        # while the state that caused the first one still stands.
        self._topmost_style_warned = False
        # Timing probe: the first paint after a show says how long the card
        # took from shown to pixels, beside the controller's round timing.
        self._shown_at = None
        self._painted_since_show = False
        # The raise's second ask: a just-remapped window can refuse the style
        # for a frame, and the keep-alive's next tick is 3 s away.
        self._resettle_timer = QTimer(self)
        self._resettle_timer.setSingleShot(True)
        self._resettle_timer.timeout.connect(self._claim_topmost)
        # The owner of the card's screen anchor (the controller), held weakly
        # so a parentless top-level window never keeps its owner alive; see
        # set_anchor.
        self._anchor = None
        self._install_arrow_maps()
        self.update_styles()

    def _install_arrow_maps(self) -> None:
        """The card's declared lines.

        Each entry is one line - «✕» · «بعداً» · «نمایش در تقویم» for a due row,
        a lone «بازگردانی» for an in-place snooze line - and «باشه» sits in a
        line of its own under the rows, so ↑ from it reaches the nearest
        control of the last row and ↓ has nowhere to go. The custom-snooze
        strip is one line too: «لغو» · «تعویق» · the hour cell · the minute
        cell (read left to right; the clock is left-to-right inside the RTL
        strip). Rows are re-declared from ``_entries`` after every rebuild.
        """
        self._arrow_group = install_arrow_rows(self, [])
        self._refresh_arrow_rows()

    def _refresh_arrow_rows(self) -> None:
        rows = []
        for entry in self._entries:
            if entry is self.custom_row:
                # The strip's one line, in place of the row it took over.
                rows.append(ArrowRow(self.snooze_cancel_button,
                                     self.snooze_confirm_button,
                                     *self.custom_clock.arrow_members()))
            elif isinstance(entry, SnoozeConfirmation):
                rows.append(ArrowRow(entry.undo_button))
            else:
                rows.append(ArrowRow(entry.ack_button, entry.snooze_button,
                                     entry.jump_button))
        rows.append(ArrowRow(self.ack_all_button))
        # The lone confirmation's «بازگردانی» owns the whole card when it shows
        # (the rows and footer are hidden), so it is a dead end in both
        # directions; while hidden the map skips it.
        rows.append(ArrowRow(ArrowMember(self.undo_snooze_button,
                                         up=NO_TARGET, down=NO_TARGET)))
        # The strip's one line when it owns the whole surface: «لغو»,
        # «تعویق», then the clock's own pair (its members already read left
        # to right). Holding a row's slot it was declared with the entries.
        if not self._custom_inline:
            rows.append(ArrowRow(self.snooze_cancel_button,
                                 self.snooze_confirm_button,
                                 *self.custom_clock.arrow_members()))
        self._arrow_group.set_rows(rows)

    # --- geometry ----------------------------------------------------------------

    def set_anchor(self, anchor) -> None:
        """Install the owner of the card's screen anchor, or clear it.

        The card sizes itself to its content; where that size lands belongs
        to the controller, which owns the tray screen. With an anchor
        installed the card hands it ``(width, height)`` and the anchor
        applies size and position as one ``setGeometry`` - a resize followed
        by a separate move lets the compositor paint the new height at the
        old anchor, hanging the card past the work area's bottom. Without
        one (a bare card) the card can only size itself.

        Held weakly: the card outlives nothing, but a parentless top-level
        window holding a strong bound method would pin the whole controller
        (and its timers) for as long as the widget exists."""
        if anchor is None:
            self._anchor = None
            return
        try:
            self._anchor = weakref.WeakMethod(anchor)
        except TypeError:
            self._anchor = lambda: anchor

    def set_clock_provider(self, provider=None) -> None:
        """Install the live local clock an open custom-snooze strip re-validates
        against, or clear it.

        Held weakly like the anchor above, so the controller's trampoline
        cannot be pinned by the card; without one (direct card use) the strip
        judges against the clock value it was opened with."""
        if provider is None:
            self._clock_provider = None
            return
        try:
            self._clock_provider = weakref.WeakMethod(provider)
        except TypeError:
            self._clock_provider = lambda: provider

    def _live_custom_now(self, fallback: Optional[datetime] = None) -> Optional[datetime]:
        """The clock the strip validates against: the live provider when
        installed, otherwise the round's ``fallback`` or the stored value."""
        provider = (self._clock_provider() if self._clock_provider is not None
                    else None)
        if provider is not None:
            current = provider()
            if isinstance(current, datetime):
                return current
        return fallback if fallback is not None else self._custom_now

    def _apply_card_size(self, height: int) -> None:
        """Give the card its content height, anchored when one is installed."""
        width = self._target_width
        anchor = self._anchor() if self._anchor is not None else None
        if anchor is not None:
            anchor(width, height)
            return
        self.setFixedWidth(width)
        self.setFixedHeight(height)

    # --- window stacking -----------------------------------------------------------

    def _trace_zorder(self, verdict: CoverVerdict) -> None:
        """Dump the keep-alive's whole view of the Z order above the card.

        Opt-in through ``SHAMSITRAY_ZORDER_TRACE=1``: the trace only exists
        while that variable is set, and it logs at INFO because the app's
        default level is INFO - a user reproducing a flyout or tray-menu cover
        can send the log without turning on debug logging."""
        if not _zorder_trace_enabled():
            return
        if verdict.shell_popups:
            action = "stand down (shell popup above: %s)" % ", ".join(
                verdict.shell_popups)
        elif verdict.foreign_cover:
            action = "re-assert (ordinary window covers the card)"
        else:
            action = "nothing above the card"
        logger.info("Z-ORDER TRACE: card hwnd=0x%x windows_above=%d verdict=%s",
                    int(self.winId()), len(verdict.above), action)
        for window in verdict.above:
            logger.info(
                "Z-ORDER TRACE:   hwnd=0x%x class=%s pid=%d exe=%s rect=%s "
                "visible=%d cloaked=%d foreground=%d topmost=%d tool=%d "
                "owner=%d",
                window.hwnd, window.class_name, window.pid,
                process_exe_name(window.pid), window.rect, window.visible,
                window.cloaked, window.foreground, window.topmost,
                window.tool_window, window.has_owner)

    def _claim_topmost(self, verdict: CoverVerdict | None = None) -> None:
        """(Windows) Put the card back at the top of the topmost band.

        Positionless: ``SWP_NOMOVE``/``SWP_NOSIZE``/``SWP_NOACTIVATE`` keep
        the call invisible - the card neither moves, resizes nor takes focus.
        A refused handle is a debug line, not a dialog: a card under something
        is still better than a crash.

        Stands down while a menu or a shell flyout is above the card
        (``CoverVerdict.shell_popups``): the ask would put the card on top of
        the menu the user just opened. The keep-alive keeps ticking, and the
        first tick after the popup closes claims the band again.

        The ask rides the ONE typed ``SetWindowPos`` the ordering under the
        calendar rides too - a bare ctypes call passes ``HWND_TOPMOST`` as a
        32-bit int and loses it, which is exactly how the card stopped
        returning to its band. A style that is still missing afterwards is
        reported once per show with the card's state, so a regression is
        visible from the plain log.
        """
        if self._below_calendar or self._popup_open:
            return
        if sys.platform != "win32" or not self.isVisible():
            return
        if verdict is None:
            verdict = win32_cover_verdict(int(self.winId()))
        self._trace_zorder(verdict)
        if verdict.shell_popups:
            logger.debug(
                "Reminder card did not re-claim the band: a shell popup or "
                "menu is above it (%s)", ", ".join(verdict.shell_popups))
            return
        hwnd = int(self.winId())
        moved = win32_z_move(hwnd, HWND_TOPMOST,
                             _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE)
        if self._topmost_style_warned:
            return
        if win32_has_topmost_style(hwnd) is not False:
            return
        self._topmost_style_warned = True
        logger.warning(
            "Reminder card did not keep WS_EX_TOPMOST after a re-assert "
            "(visible=%s, below_calendar=%s, rows=%d, timer=%s, call_ok=%s, "
            "hwnd=%s): another window can cover it - check what moves the "
            "window.",
            self.isVisible(), self._below_calendar, self.row_count(),
            self._topmost_timer.isActive(), moved, hwnd)

    def _reassert_topmost(self) -> None:
        """(Windows) Re-claim the band, but only when something covers us.

        A later always-on-top window can take the top spot, and Qt's own
        ``raise_()`` cannot win it back because the card already is raised -
        but asking Win32 unconditionally, every three seconds, is what put the
        card on top of its OWN «بعداً» menu. So the tick asks a narrower
        question first: is any other program's visible window above the card
        and over its rect (``win32_cover_verdict``)? Only then is there a band
        worth re-claiming.

        A menu or one of the shell's flyouts above the card stands the tick
        down even though it covers the card: climbing would put the card on
        top of the menu the user just opened (the hidden-icons panel and
        another app's tray menu are the reported cases). The skip names the
        classes at DEBUG, and the next tick after they close resumes.

        Never while the card is ordered under the calendar
        (``order_below``) and never while a popup of the card's own is
        open: both are deliberate stacking the keep-alive must not undo.
        """
        if (sys.platform != "win32" or self._below_calendar or self._popup_open
                or not self.isVisible()):
            return
        verdict = win32_cover_verdict(int(self.winId()))
        if verdict.shell_popups:
            self._trace_zorder(verdict)
            logger.debug(
                "Reminder card keep-alive skipped: a shell popup or menu is "
                "above it (%s)", ", ".join(verdict.shell_popups))
            return
        if not verdict.foreign_cover:
            self._trace_zorder(verdict)
            return
        self._claim_topmost(verdict)

    def _begin_card_popup(self) -> None:
        """Freeze the keep-alive while a popup of the card's own is open.

        The snooze menu is a top-level popup of this process, and the card's
        unconditional re-assert used to climb over it whenever a tick landed
        mid-menu - the menu was there, the card simply covered it."""
        self._popup_open = True
        self._topmost_timer.stop()

    def _end_card_popup(self) -> None:
        """The popup closed: the keep-alive may run again (idempotent)."""
        if not self._popup_open:
            return
        self._popup_open = False
        self._sync_topmost_timer()

    def _sync_topmost_timer(self) -> None:
        active = (self.isVisible() and not self._below_calendar
                  and not self._popup_open and self.row_count() > 0)
        if active and not self._topmost_timer.isActive():
            self._topmost_timer.start()
        elif not active and self._topmost_timer.isActive():
            self._topmost_timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # A fresh show is a fresh budget for the style-loss warning: the
        # previous show's verdict no longer describes this one.
        self._topmost_style_warned = False
        self._shown_at = time.perf_counter()
        self._painted_since_show = False
        self._claim_topmost()
        self._sync_topmost_timer()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._topmost_timer.stop()
        # A hidden card is ordered under nothing; the next show decides
        # afresh.
        self._below_calendar = False
        self._popup_open = False

    def raise_(self) -> None:  # noqa: N802 - Qt's own spelling
        """Surface the card and resume the topmost keep-alive.

        The controller raises the card exactly when the calendar popup
        leaves - the one moment a card ordered under the popup may surface -
        so the raise is also what clears that state and restarts the timer.
        It re-claims the band itself: once immediately, and once more from a
        0 ms child timer - a just-remapped window can refuse the style for a
        frame, and the keep-alive's next tick is 3 s away."""
        super().raise_()
        self._below_calendar = False
        self._claim_topmost()
        self._resettle_timer.start(0)
        self._sync_topmost_timer()

    def order_below(self, above) -> None:
        """Order the card directly beneath ``above``'s window (the calendar).

        The card's stacking rule for an open calendar popup: it stays where
        it is anchored and stays visible, ordered in the SAME band as the
        calendar, immediately below it - above every other program's window,
        below the calendar. ``SetWindowPos`` takes the window to insert
        AFTER, which is why the ask passes the calendar's handle rather than
        a band constant.

        This deliberately replaces the old ``HWND_BOTTOM`` sink: that call
        also strips ``WS_EX_TOPMOST``, so the card dropped beneath every
        ordinary window and looked as if it had vanished for as long as the
        calendar was open. A calendar that is not topmost drags the card
        into the normal band with it, which is still correct - the card then
        sits above nothing it should not.

        The keep-alive pauses here: a re-assert would climb back over the
        calendar, which is the one window that outranks the card."""
        self._below_calendar = True
        self._topmost_timer.stop()
        if sys.platform != "win32" or not self.isVisible() or above is None:
            return
        win32_z_move(int(self.winId()), int(above.winId()),
                     _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE)

    # --- rows --------------------------------------------------------------------

    @property
    def _rows(self) -> List[ReminderRow]:
        """The due rows in display order - the card's rows-only view.

        The card may also hold an in-place snooze confirmation in a
        snoozed row's slot; that line is not a row, so every reader that
        works with due rows (the controller's snooze lookup, the ack
        surface, the round's ping diff) sees only this view."""
        return [entry for entry in self._entries
                if isinstance(entry, ReminderRow)]

    def row_count(self) -> int:
        return len(self._rows)

    def ack_ids(self) -> List[str]:
        """Every ack id the card's rows stand for, in row order - a row
        contributes its whole collapsed group, not one day."""
        return [id_text for row in self._rows for id_text in row.ids]

    def reconcile(self, due_items: Sequence[CollapsedDue], now: datetime,
                  resurfaced_ids: Sequence[str] = ()) -> bool:
        """Match the card's rows to ``due_items`` in place.

        ``due_items`` arrive collapsed - one item per ``(key,
        occurrence)``, whose ``ids`` name every due chain day the event
        has accumulated. A row whose identity is still due under the same
        id group keeps its widget and is relabeled (a midnight can move
        the countdown); the same identity due under a different group (its
        reminder settings changed while it was showing) is replaced in
        place; an identity gone from the due set drops its row (acked,
        deleted, or its reminder was removed). Fresh identities append in
        due order. An in-place snooze confirmation keeps its own slot: the
        due set no longer holds the row it stands for, and only its hold's
        end or its undo takes it out. The clock strip holding a row's slot
        keeps it the same way - and its identity is spent for the round, so
        no fresh row is appended beside it; a round that finds the reminder
        retimed under it retires the strip instead (its ids could no longer
        be snoozed). An undone row returns to the slot
        its line held (the pending return), never to the end. An empty
        display list hides the card - the controller decides when to show
        it again. ``resurfaced_ids`` are the ack ids walking back in from
        a stored snooze this round: a row standing for one of them is
        created without the «گذشته» tag, since the deferral was the
        user's own act. Returns whether the display list changed
        (appended, replaced or dropped); a relabel-only round reports
        False so the controller does not re-raise or re-position the card
        for it.
        """
        due_by_identity = {(item.key, item.occurrence): item
                           for item in due_items}
        resurfaced = set(resurfaced_ids)
        previous_entries = list(self._entries)
        custom_kept = False
        if self._custom_active:
            fresh = (due_by_identity.get(self._custom_subject)
                     if self._custom_subject is not None else None)
            if fresh is None or fresh.ids != self._custom_original_ids:
                # The row the ask was opened for was acked, retimed or
                # removed while the clock was open, so the ids it carries
                # can no longer be snoozed: retire the ask in either
                # presentation and let the fresh due rows take the card.
                self._discard_custom_ask()
            else:
                custom_kept = True
                self._refresh_custom(now=now)
        entries: List = []
        seen = set()
        for entry in self._entries:
            if entry is self.custom_row:
                # The strip holding a row's slot: its facts are the ask the
                # user is still answering, and only the answer (or «لغو»)
                # takes it out. Its slot's identity is spent, so a round
                # never appends the row it stands for beside it.
                slot = self._custom_slot_row
                if not custom_kept or not self._custom_active or slot is None:
                    continue
                entries.append(entry)
                seen.add((slot.key, slot.occurrence))
                continue
            if isinstance(entry, SnoozeConfirmation):
                entries.append(entry)
                continue
            fresh = due_by_identity.get((entry.key, entry.occurrence))
            if fresh is None:
                continue
            if fresh.ids == entry.ids and fresh.text == entry.raw_text:
                entry.set_days_remaining(fresh.days_remaining)
                row = entry
            else:
                # The row's reminder settings or event text changed while it
                # was showing: the same identity is due under a new id group
                # or reworded text - take the fresh item over in place.
                row = ReminderRow(
                    fresh, now,
                    resurfaced=any(i in resurfaced for i in fresh.ids))
            entries.append(row)
            seen.add((row.key, row.occurrence))
        fresh_rows: List[ReminderRow] = []
        for item in due_items:
            identity = (item.key, item.occurrence)
            if identity in seen:
                continue
            seen.add(identity)
            fresh_rows.append(ReminderRow(
                item, now,
                resurfaced=any(i in resurfaced for i in item.ids)))
        pending, self._pending_return = self._pending_return, None
        if pending is not None:
            identity, index = pending
            returning = next((row for row in fresh_rows
                              if (row.key, row.occurrence) == identity), None)
            if returning is not None:
                fresh_rows.remove(returning)
                line, self._undoing_line = self._undoing_line, None
                if line is not None and line in entries:
                    # The undone row takes its line's slot back, so the card
                    # never shows both and never dips through a card holding
                    # one entry less.
                    index = entries.index(line)
                    entries.remove(line)
                entries.insert(min(index, len(entries)), returning)
        entries.extend(fresh_rows)
        changed = entries != previous_entries
        self._entries = entries
        hold_yields = self._confirmation_active and bool(entries)
        if hold_yields:
            # A row is on the card again: the lone line's hold ends in this
            # same pass, so the surface goes from the line straight to the
            # rows - never through an emptied chrome-only card - and the
            # earlier snooze's undo leaves with the line (the snooze itself
            # stays stored and resurfaces when it is due).
            self._end_hold_for_rows()
        rows = self._rows
        for row in rows:
            row.set_ack_visible(len(rows) >= 2)
        self._relayout(changed or hold_yields)
        if changed and self._entries and self.isVisible():
            # A row arriving while the card is up re-claims the top spot:
            # the window that covered the card may be gone by now, and the
            # new row is the moment the user needs to see it.
            self._reassert_topmost()
        # The snooze confirmation's hold and the custom-snooze strip both
        # keep an emptied card up on purpose: the first for its line, the
        # second because the user is mid-ask and a card vanishing under the
        # clock would throw the pick away.
        if (not self._entries and self.isVisible()
                and not self._confirmation_active and not self._custom_active):
            self.hide()
        self._sync_topmost_timer()
        return changed

    def _relayout(self, membership_changed: bool) -> None:
        if not membership_changed:
            # A relabel-only round: the rows are already attached and their
            # countdowns were rewritten in place above. Re-running the
            # teardown/re-add below on every minute tick is what twitched
            # the card - the layout churns, the height re-rounds, and the
            # rows re-connect their signals on top of the old wirings.
            return
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            widget = item.widget()
            if widget is None:
                continue
            if widget in self._entries:
                # The widget moves back into the layout below; the takeAt
                # released it, so strip the parent first or Qt warns.
                self._drop_pointer_focus(widget)
                widget.setParent(None)
            else:
                # A dropped entry leaves the layout in this pass, but its
                # widget outlives the pass until the deferred delete runs -
                # and it was never hidden, so it kept painting over the rows
                # host (a card showing three rows for two entries).
                self._drop_pointer_focus(widget)
                widget.hide()
                widget.deleteLater()
        for entry in self._entries:
            self.rows_layout.addWidget(entry)
            entry.show()
            self._wire_entry(entry)
        self._sync_regions()
        self._refresh_arrow_rows()
        self._fit_rows_height()

    def _wire_entry(self, entry) -> None:
        """Connect a fresh entry's asks to the card exactly once.

        Rows survive membership changes, so connecting them again on every
        one would stack a second wiring on the first and double every ask
        they forward; an in-place line owns its own hold and undo, which
        the card routes to the line it came from."""
        if getattr(entry, "_wired_to_card", False):
            return
        entry._wired_to_card = True
        if entry is self.custom_row:
            # The strip's answers are wired once at construction; it never
            # forwards an ask the way a row does.
            return
        if isinstance(entry, SnoozeConfirmation):
            entry.undo_requested.connect(self._undo_inline)
            entry.expired.connect(self._expire_inline)
            return
        entry.jump_requested.connect(self.jump_requested)
        entry.ack_requested.connect(self._row_acked)
        entry.snooze_requested.connect(self.snooze_requested)

    def retarget_screen(self, screen) -> None:
        """Re-derive the screen-dependent size and re-fit the rows.

        The width and the rows cap are read once, at construction, off the
        tray's screen; a monitor appearing, leaving or becoming primary moves
        the work area under a card that is already up, so the controller
        re-reads it through here. The rows are re-fitted because a narrower
        card wraps every row taller - the viewport follows the content, and
        the new cap only bounds it."""
        width = self._card_width(screen)
        self.setFixedWidth(width)
        self._target_width = width
        self._rows_cap = self._rows_max_height(screen)
        self._fit_rows_height()

    def _fit_rows_height(self) -> None:
        """Size the viewport to the entries' content, capped by the screen.

        ``adjustSize`` could not do this: a QScrollArea's hint follows its
        current viewport, so once tall the card stayed tall - with one row
        left it stretched that row to fill the viewport three rows had
        grown. The content height is measured off the entries themselves,
        not the host's layout hint: a widget re-added through
        ``setParent`` / ``addWidget`` still reads as hidden to its layout
        item until the pending events settle, and an empty layout item
        contributes zero. Past the cap the viewport sits at the cap and
        the entries scroll.
        """
        content = self._rows_content_height()
        self.rows_scroll.setFixedHeight(min(self._rows_cap, content))
        self._apply_card_size(self.layout().sizeHint().height())
        self._fit_rows_width(content)

    def _rows_content_height(self) -> int:
        """The rows' own height, spacing included, measured off the entries.

        Not the host's layout hint: a widget re-added through ``setParent`` /
        ``addWidget`` still reads as hidden to its layout item until the
        pending events settle, and an empty layout item contributes zero.
        """
        content = 0
        for i, entry in enumerate(self._entries):
            if i:
                content += self.rows_layout.spacing()
            content += entry.sizeHint().height()
        return content

    def _sync_scrollbar_gap(self, _minimum: int, maximum: int) -> None:
        gap = self.SCROLLBAR_GAP_PX if maximum > 0 else 0
        self.rows_scroll.setViewportMargins(gap, 0, 0, 0)
        self._fit_rows_width()

    def _fit_rows_width(self, content_height: Optional[int] = None) -> None:
        """Correct Qt's stale RTL content offset and row widths in this pass.

        The host is sized to the measured content too. Leaving that to the
        scroll area's own pass let a row swap lag one layout behind: the
        content height then disagreed with the rows by that row's delta, and
        the anchor a row list keeps through the swap jumped by it.
        """
        host = self.rows_scroll.widget()
        if content_height is None:
            content_height = self._rows_content_height()
        height = max(content_height, self.rows_scroll.viewport().height())
        host.resize(self.rows_scroll.viewport().width(), height)
        host.move(0, host.y())
        self.rows_layout.invalidate()
        self.rows_layout.activate()
        self.rows_layout.setGeometry(QRect(0, 0, self.rows_scroll.viewport().width(),
                                           height))

    def eventFilter(self, watched, event):
        if ((watched is self.rows_scroll.viewport() and event.type() == QEvent.Type.Resize)
                or (watched is self.rows_scroll.verticalScrollBar()
                    and event.type() in (QEvent.Type.Show, QEvent.Type.Hide))):
            self._fit_rows_width()
        return super().eventFilter(watched, event)

    def _row_acked(self, ack_ids: list) -> None:
        # The user's own ack owns the card now: the snooze line's hold must
        # not keep a card the user is closing open past it. A no-op while
        # the line is not showing.
        self._end_snooze_confirmation()
        self.acknowledge_requested.emit(ack_ids)

    def _ack_all(self) -> None:
        if self._rows:
            self._end_snooze_confirmation()
            self.acknowledge_requested.emit(self.ack_ids())

    # --- snooze confirmation -------------------------------------------------------

    def _set_confirmation_mode(self, active: bool) -> None:
        """Hand the card's surface to the confirmation and back.

        While the line shows it is the card's whole content: the header,
        the rows and «باشه» leave the surface, so the card shrinks to the
        one row instead of keeping the chrome of a reminder list it no
        longer shows. The hold's end brings the regions back (an emptied
        card closes instead) and the height re-fits from the live layout."""
        self._apply_confirmation_regions(active)
        layout = self.layout()
        layout.invalidate()
        layout.activate()
        self._apply_card_size(layout.sizeHint().height())

    def _apply_confirmation_regions(self, active: bool) -> None:
        """Show the surface the confirmation owns and hide the other one.

        Split from ``_set_confirmation_mode`` because the hold can also end
        with rows arriving: that path restores the regions and lets the
        reconcile's one relayout fit the card, so the emptied chrome is
        never a size the window commits."""
        self._confirmation_active = active
        self._sync_regions()

    def _drop_pointer_focus(self, *containers) -> None:
        """Drop pointer-driven focus inside a surface about to leave.

        Hiding the focused widget makes Qt advance focus to the next
        focusable control with TabFocusReason, which arms a keyboard ring
        on a control the pointer never touched - and lands focus on a
        row's jump glyph when the strip closes. A pointer-driven focus is
        cleared first; a keyboard-driven one keeps Qt's advance, so Tab
        continuity and its ring stay.
        """
        focus = QApplication.focusWidget()
        if focus is None:
            return
        if not any(container is focus or container.isAncestorOf(focus)
                   for container in containers):
            return
        if focus.property(KEYBOARD_FOCUS_PROPERTY):
            return
        focus.clearFocus()

    def _sync_regions(self) -> None:
        """Show the one surface the card owes right now.

        Three states decide it: a whole-surface ask (the lone row's
        confirmation line or its clock strip) leaves the header, the rows
        and «باشه» off the card; the strip holding a row's slot sits
        inside the rows instead, so only the line takes the surface; and a
        plain card shows its chrome. «باشه» follows the ROWS as well: with
        every due row deferring into its own line there is nothing left to
        acknowledge, so the button leaves rather than sitting there dead.
        """
        whole_surface = (self._confirmation_active
                         or (self._custom_active and not self._custom_inline))
        for widget, shown in (
                (self.header_row, not whole_surface),
                (self.rows_scroll, not whole_surface),
                (self.footer_row, not whole_surface and bool(self._rows)),
                (self.confirmation_row, self._confirmation_active),
                (self.custom_row, self._custom_active)):
            if not shown:
                self._drop_pointer_focus(widget)
        self.header_row.setVisible(not whole_surface)
        self.rows_scroll.setVisible(not whole_surface)
        self.footer_row.setVisible(not whole_surface and bool(self._rows))
        self.confirmation_row.setVisible(self._confirmation_active)
        self.custom_row.setVisible(self._custom_active)

    def _end_hold_for_rows(self) -> None:
        """End the lone line's hold because a row needs the surface.

        The height is deliberately not applied here: the reconcile that
        found the row re-fits the card in the same pass, so the card goes
        from the line straight to its rows."""
        self._confirmation_active = False
        self._confirmation_ids = ()
        self._confirmation_until = None
        self._confirmation_progress.stop()
        self._apply_confirmation_regions(False)

    def begin_snooze_confirmation(self, until: datetime, now: datetime,
                                  ids: Sequence[str]) -> None:
        """Show the snooze confirmation and hold the card open for it.

        The controller calls this BEFORE the evaluate that drops the
        snoozed row. On a card still holding other rows the snoozed row's
        own slot becomes an in-place line at the row's exact height, so
        the header, the other rows and «باشه» stay where they are; each
        line keeps its own hold and «بازگردانی». On a card whose only row
        is this one the whole surface becomes the card-level line, and the
        hold is what keeps the emptied card visible for it - that
        evaluate's reconcile would otherwise close it before the line is
        read. The undo carries the whole id group the line confirms - a
        collapsed row stands for every due chain day, so the undo must
        lift the deferral of every day it deferred. A repeat ask inside
        the lone-row window re-words the line and restarts the hold.

        A clock strip still up when the answer lands gives its slot back
        first, so the line takes exactly the place (and height) the strip
        stood in - the ask is what the strip was for."""
        ids = tuple(ids)
        if self._custom_active:
            # The strip that asked this holds the surface: only its
            # bookkeeping comes back, so the line replaces it in one frame
            # instead of the card sizing itself twice inside this call.
            self._leave_custom_mode(apply_frame=False)
        row = next((item for item in self._rows
                    if set(item.ids) & set(ids)), None)
        if row is not None and len(self._entries) > 1:
            self._begin_inline_confirmation(row, until, now, ids)
            return
        self._confirmation_ids = ids
        self._confirmation_until = until
        self._confirmation_active = True
        self.confirmation_label.setText(snooze_confirmation_text(until, now))
        self._set_confirmation_mode(True)
        self._confirmation_progress.start(self.SNOOZE_CONFIRMATION_MS)

    def _begin_inline_confirmation(self, row: ReminderRow, until: datetime,
                                   now: datetime, ids: Sequence[str]) -> None:
        """Turn one row's slot into its own confirmation line, in place."""
        index = self._entries.index(row)
        line = SnoozeConfirmation(
            until, now, ids, (row.key, row.occurrence),
            row.height() or row.sizeHint().height(),
            parent=self.rows_scroll.widget())
        self._entries[index] = line
        self._relayout(True)
        line.show()
        line.start_hold(self.SNOOZE_CONFIRMATION_MS)

    def _expire_inline(self, line: "SnoozeConfirmation") -> None:
        """An in-place line's hold ended: remove it and re-fit the card.

        The card shrank by the line's height, so the controller's anchor
        is re-applied (the positioning belongs to the controller); an
        empty card closes as the lone-row hold's expiry does."""
        if line not in self._entries:
            return
        self._entries.remove(line)
        self._relayout(True)
        if not self._entries:
            if self.isVisible():
                self.hide()
            return
        self.layout_changed.emit()

    def _undo_inline(self, line: "SnoozeConfirmation") -> None:
        """An in-place line's «بازگردانی»: give the row its slot back.

        The line keeps its slot until the walk-back lands: the controller's
        lift is synchronous, and the reconcile that brings the row in
        replaces the line with it at the line's own index. The card's height
        therefore never dips through a card holding one entry fewer. A stale
        ask (nothing left to lift) closes the line through
        ``finish_snooze_undo`` - the row never walks back, so the slot simply
        closes."""
        if line not in self._entries:
            return
        self._pending_return = (line.identity, self._entries.index(line))
        self._undoing_line = line
        self.snooze_undo_requested.emit(list(line.ids), line.until)

    def _end_snooze_confirmation(self) -> None:
        """The hold ends: the line goes, and an empty card with it.

        A card still holding rows keeps them - the line was a per-snooze
        note, not part of the card's content - and the full surface comes
        back with the height re-fitted to it. A no-op while the line is
        not showing, so the ack paths can call it without paying a
        re-fit."""
        if not self._confirmation_active:
            return
        self._confirmation_active = False
        self._confirmation_ids = ()
        self._confirmation_until = None
        self._confirmation_progress.stop()
        self._set_confirmation_mode(False)
        if not self._entries and self.isVisible():
            self.hide()
            return
        if self.isVisible():
            # The surface came back with the full height (and any rows that
            # arrived while the line held): the controller's bottom-right
            # anchor has to move the grown card back inside the work area.
            self.layout_changed.emit()

    def _undo_clicked(self) -> None:
        """The «بازگردانی» ask: hand the ids up while the line keeps holding.

        The line stays on the surface through the ask - the controller's
        lift and its evaluate run synchronously inside this call, and the
        reconcile that brings the row in is what ends the hold. So the card
        goes from the line straight to the row: it never hides, never
        re-shows, and never commits the emptied chrome's height in between.
        An undo with nothing left to lift comes back through
        ``finish_snooze_undo``, which closes the line instead."""
        ids = list(self._confirmation_ids)
        if ids:
            self.snooze_undo_requested.emit(ids, self._confirmation_until)

    def finish_snooze_undo(self) -> None:
        """The undo's walk-back produced nothing: close what is waiting on it.

        The live case already ended the hold inside ``reconcile`` (the
        returning row is the card's content again). This is the ask whose
        facts were consumed while the line showed - a snooze lifted or
        pruned elsewhere, its event deleted - where no row walks back and a
        dead line must not sit there until its own expiry."""
        line, self._undoing_line = self._undoing_line, None
        if line is not None:
            self._expire_inline(line)
            return
        if self._confirmation_active:
            self._end_snooze_confirmation()

    # --- custom snooze strip -------------------------------------------------------

    def begin_custom_snooze(self, ids: Sequence[str], occurrence,
                            now: datetime, clock: str) -> None:
        """Open the clock strip for one row's id group.

        The controller calls this from the «بعداً» menu's custom row; nothing
        is stored yet - the strip IS the ask, and its «تعویق» is what answers.
        ``clock`` is the row's own fire time, so the strip opens on a real
        value and naming that time again is one Enter away. On the event day
        a clock already behind the wall lands tomorrow - past the occurrence
        and therefore refused - so that case opens on the next live minute
        instead; the prefilled value is always a live answer, never a red
        greeting. The strip takes the row's OWN slot when the card still
        holds another row (``_begin_inline_custom``): the header, the other
        rows and «باشه» stay exactly where they were, which is the shape a
        snooze leaves behind. On a card holding only this row the whole
        surface becomes the strip and collapses to one row. The keyboard
        lands on the hour cell either way: the card was already active - the
        menu was opened from it - so typing works at once.
        """
        row = next((item for item in self._rows
                    if set(item.ids) & set(ids)), None)
        if row is None:
            return
        if self._custom_active:
            # A second ask replaces the first without touching the card's
            # size: the current ask's row goes back to its slot first so the
            # one reusable strip can take the new row's slot cleanly.
            self._leave_custom_mode(apply_frame=False)
        # The row identity and full id group the ask is opened for, kept so
        # a reconcile can retire the ask when the subject changes in either
        # its inline or lone shape.
        self._custom_ids = tuple(ids)
        self._custom_occurrence = occurrence
        self._custom_subject = (row.key, row.occurrence)
        self._custom_original_ids = tuple(row.ids)
        self._custom_now = now
        self._custom_active = True
        self.custom_clock.set_time(
            self._live_custom_clock(clock, occurrence, now))
        self._refresh_custom()
        if len(self._entries) > 1:
            self._begin_inline_custom(row)
        else:
            self._set_custom_mode(True)
        self.custom_clock.focus()

    @staticmethod
    def _live_custom_clock(clock: str, occurrence, now: datetime) -> str:
        """The clock the strip opens on: the row's own, unless that one can
        only land past the event day (then the next live minute)."""
        target = snooze_target_for_clock(clock, now)
        if (target is not None
                and snooze_target_allowed(occurrence, target, now)):
            return clock
        return (now + timedelta(minutes=1)).strftime("%H:%M")

    def _custom_ground(self) -> str:
        """The ground the strip's sentence prints on.

        The row's own field fill while the strip holds a row's slot, the
        card's fill when it is the lone row's whole surface - the muted ink
        is floored against the ground it actually prints on."""
        palette = APP_CONFIG.get_current_palette()
        return (palette["INPUT_BG_COLOR"] if self._custom_inline
                else palette["BACKGROUND_COLOR"])

    def _strip_surface_height(self) -> int:
        """The lone-row strip's row height: the confirmation line's own.

        The two shapes follow one another on a single-row card (pick a clock,
        then read the line confirming it), so they must cost the same height
        - a card that jumped between them read as two windows. The line's
        natural row is the taller of the two (its «بازگردانی» wears «باشه»'s
        padding), so the strip takes that height and centres its clocks in
        it."""
        return max(SNOOZE_STRIP_ROW_HEIGHT,
                   self.confirmation_row.sizeHint().height())

    def _begin_inline_custom(self, row: ReminderRow) -> None:
        """Give the strip the row's own slot, in place.

        The card keeps its chrome and its other rows, and the strip wears the
        replaced row's height so nothing around it moves - the same rule the
        snooze line beside it follows. The replaced row leaves the rows'
        layout before the relayout below: that pass hides and deletes every
        widget in there that is no longer an entry, and this row has to come
        back whole on «لغو» (it is the row the ask is about)."""
        self._custom_slot_row = row
        self.custom_row.setFixedHeight(
            max(1, int(row.height() or row.sizeHint().height())))
        self._drop_pointer_focus(row)
        self.layout().removeWidget(self.custom_row)
        self.rows_layout.removeWidget(row)
        row.hide()
        self._custom_inline = True
        self._entries[self._entries.index(row)] = self.custom_row
        self._set_custom_mode(True, relayout=True)

    def _set_custom_mode(self, active: bool, *, relayout: bool = False) -> None:
        """Hand the card's surface to the strip and back.

        The strip and the confirmation's line are two shapes of the same
        takeover, so each hides the other: the card is never asked to lay out
        two answers at once. The strip's own placement is already decided
        when it takes a row's slot (``_begin_inline_custom``): there the
        whole card does not re-fit, only the rows list is laid out again
        around it."""
        self._custom_active = active
        # The shape decides the chrome: a strip holding a row's slot wears
        # that row's block, a lone row's strip the card's own ground.
        self.custom_row.set_inline(active and self._custom_inline)
        if active and not self._custom_inline:
            self.custom_row.setFixedHeight(self._strip_surface_height())
        self._sync_regions()
        if relayout:
            self._relayout(True)
            return
        layout = self.layout()
        layout.invalidate()
        layout.activate()
        self._apply_card_size(layout.sizeHint().height())
        self._refresh_arrow_rows()

    def _refresh_custom(self, *_args, now: Optional[datetime] = None) -> None:
        """Re-read the clock, the day it lands on, and the two answers.

        The engine's one honesty rule decides: a target past the event day
        could never surface its row again, so the sentence turns red and
        «تعویق» greys. A half-typed clock is no time at all - the confirm
        stays grey and the sentence stays empty, rather than naming a day
        the user has not finished choosing. The controller's live clock (or
        the reconcile round's ``now``) refreshes the verdict while the strip
        stays open; the entered clock itself is never rewritten.
        """
        if not self._custom_active or self._custom_occurrence is None:
            return
        current = self._live_custom_now(fallback=now)
        if current is not None:
            self._custom_now = current
        now_value = self._custom_now
        clock = self.custom_clock.time()
        target = (snooze_target_for_clock(clock, now_value)
                  if clock and now_value is not None else None)
        allowed = (target is not None and now_value is not None
                   and snooze_target_allowed(self._custom_occurrence,
                                             target, now_value))
        self._custom_target = target if allowed else None
        if target is None:
            text = ""
        elif allowed:
            text = snooze_target_text(target, now_value)
        else:
            text = SNOOZE_PAST_TEXT
        self.custom_hint.setText(text)
        self.custom_hint.setProperty("refused", bool(target) and not allowed)
        self.custom_hint.style().unpolish(self.custom_hint)
        self.custom_hint.style().polish(self.custom_hint)
        self.snooze_confirm_button.setEnabled(allowed)

    def _confirm_custom_snooze(self) -> None:
        """The strip's «تعویق»: hand the clock up and give the card back.

        The strip's surface is kept through the ask. The controller answers
        synchronously - the snooze line takes the strip's place, at the same
        height - so the surface that follows is the one frame the card
        commits; restoring the rows in between sized the window twice inside
        one call, and on a lone row it jumped to the full card and back (the
        twitch a pick read as the card misbehaving). An ask the controller
        refuses (a target now past the event day, ids no longer due) changes
        nothing, so the rows are restored after the emit instead."""
        if not self._custom_active:
            return
        # Re-validate against the current clock before emitting. The
        # displayed sentence is the target the user agreed to: if the
        # refresh still names that same target, emit it; if the clock moved
        # and re-worded the strip, keep it open on the updated verdict and
        # require a fresh confirmation so a changed day is never committed
        # unseen.
        shown_target = self._custom_target
        shown_text = self.custom_hint.text()
        self._refresh_custom()
        if (self._custom_target is None
                or self._custom_target != shown_target
                or self.custom_hint.text() != shown_text):
            return
        ids = list(self._custom_ids)
        target = self._custom_target
        occurrence = self._custom_occurrence
        self.custom_snooze_requested.emit(ids, target, occurrence)
        if self._custom_active:
            # Nothing consumed the ask: the strip named facts that no longer
            # hold, and the card is the user's again.
            self._leave_custom_mode()

    def _cancel_custom_snooze(self) -> None:
        """«لغو» (or Esc): no snooze, no stored fact, the card as it was."""
        if not self._custom_active:
            return
        self._leave_custom_mode()

    def _leave_custom_mode(self, *, apply_frame: bool = True) -> None:
        """Restore the card's normal surface and re-fit its height.

        ``apply_frame=False`` hands the surface over to the answer that is
        arriving (the controller's snooze line): only the bookkeeping and the
        widgets' whereabouts are restored, and that surface's own fit is the
        one size the card commits. Applying the rows card first sized the
        window twice inside one call - the jump from the strip to the full
        card and back to the line."""
        inline = self._custom_inline
        slot_row, self._custom_slot_row = self._custom_slot_row, None
        self._custom_inline = False
        self._custom_active = False
        self.custom_row.set_inline(False)
        self._custom_ids = ()
        self._custom_occurrence = None
        self._custom_subject = None
        self._custom_original_ids = ()
        self._custom_now = None
        self._custom_target = None
        if inline:
            self._restore_custom_slot(slot_row, relayout=apply_frame)
        elif apply_frame:
            self._set_custom_mode(False)
        if not apply_frame:
            return
        if not self._entries and self.isVisible():
            # The row went away while the ask was open: nothing is left to
            # show, so the card closes rather than standing as bare chrome.
            self.hide()
            return
        if self.isVisible():
            # The card grew back to its rows: where that height lands is the
            # controller's anchor.
            self.layout_changed.emit()

    def _discard_custom_ask(self) -> None:
        """Retire the strip because the facts it was opened for are gone.

        The row was retimed or acked while the clock was open, so the ids the
        ask carries can no longer be snoozed (the controller's stale re-check
        would refuse the pick). Unlike «لغو» there is no row to put back: the
        reconcile that called this is rebuilding the list, and the row the
        strip stood for is retired with it. An inline strip leaves the rows'
        layout and the entry list; a lone strip already lives in the card's
        main layout and only hides."""
        inline = self._custom_inline
        slot_row, self._custom_slot_row = self._custom_slot_row, None
        self._custom_active = False
        self._custom_inline = False
        self.custom_row.set_inline(False)
        self._custom_ids = ()
        self._custom_occurrence = None
        self._custom_subject = None
        self._custom_original_ids = ()
        self._custom_now = None
        self._custom_target = None
        self._drop_pointer_focus(self.custom_row)
        if inline:
            if self.custom_row in self._entries:
                self._entries.remove(self.custom_row)
            self.rows_layout.removeWidget(self.custom_row)
            self.layout().addWidget(self.custom_row)
        self.custom_row.hide()
        if slot_row is not None and slot_row not in self._entries:
            # Its slot's row is not coming back either: the strip kept it
            # alive out of the layout while the ask was open.
            self._drop_pointer_focus(slot_row)
            slot_row.hide()
            slot_row.deleteLater()

    def _restore_custom_slot(self, row: Optional[ReminderRow],
                             *, relayout: bool = True) -> None:
        """Give the row its slot back and hand the strip to the card again.

        The row is put back in place rather than re-appended, so the answer
        that follows (a snooze line, or nothing at all) lands where the user
        was working. The strip leaves the rows' layout before that relayout
        runs: a widget in there that is no longer an entry is hidden and
        deleted by the relayout's own teardown. ``relayout=False`` is the
        hand-over - the row is back in ``_entries`` and the strip is parked,
        and the surface answering the ask lays the list out itself."""
        try:
            index = self._entries.index(self.custom_row)
        except ValueError:
            index = None
        if index is not None and row is not None:
            self._entries[index] = row
        elif index is not None:
            self._entries.pop(index)
        self._drop_pointer_focus(self.custom_row)
        self.rows_layout.removeWidget(self.custom_row)
        self.layout().addWidget(self.custom_row)
        self.custom_row.hide()
        if relayout:
            self._relayout(True)

    def keyPressEvent(self, event) -> None:
        """Esc dismisses the strip; otherwise the card has no keys of its own.

        The strip is not modal, so this is the way out for a keyboard user
        besides «لغو» - the same pairing every other card of the app uses.
        A card showing rows deliberately ignores Esc: an unacknowledged
        reminder must not be dismissed by a stray key."""
        if (event.key() == Qt.Key.Key_Escape and self._custom_active):
            self._cancel_custom_snooze()
            event.accept()
            return
        super().keyPressEvent(event)

    # --- look --------------------------------------------------------------------

    def paintEvent(self, event):
        if self._shown_at is not None and not self._painted_since_show:
            self._painted_since_show = True
            logger.debug("reminder card first paint at +%.2f ms after show",
                         (time.perf_counter() - self._shown_at) * 1000.0)
        painter = QPainter(self)
        paint_rounded_card(painter, self.rect(),
                           APP_CONFIG.current_palette['BACKGROUND_COLOR'],
                           APP_CONFIG.current_palette['MENU_BORDER_COLOR'], 15)

    def update_styles(self) -> None:
        """Re-theme the card and its rows for the current palette."""
        palette = APP_CONFIG.get_current_palette()
        font = APP_CONFIG.FONT_FAMILY
        self.header_glyph.setStyleSheet(
            f"color: {palette['ACCENT_COLOR']}; font-family: "
            f"'{APP_CONFIG.FONT_AWESOME_FAMILY}'; font-size: 14px; "
            "background: transparent; border: none;")
        self.header_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{font}'; "
            "font-size: 15px; font-weight: bold; background: transparent; border: none;")
        self.ack_all_button.setStyleSheet(accent_button_stylesheet(palette))
        # The confirmation row: the app font and primary ink for the line,
        # a muted clock glyph (the daily span's floored grey - an accent
        # glyph would compete with the button), and the undo as the card's
        # quiet accent button (same shape and height as «باشه»).
        self.confirmation_glyph.setStyleSheet(
            f"color: {reminder_span_color(palette)}; font-family: "
            f"'{APP_CONFIG.FONT_AWESOME_FAMILY}'; font-size: 13px; "
            "background: transparent; border: none;")
        self.confirmation_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{font}'; "
            "font-size: 13px; background: transparent; border: none;")
        self.undo_snooze_button.setStyleSheet(undo_button_stylesheet(palette))
        # The custom-snooze strip: an accent clock glyph, the app font for
        # the sentence (the muted ink, floored against the card - the ground
        # it prints on - and the error red while the clock is refused), and
        # the two answers in the card's own button languages. The ghost
        # recipe carries no size knob, so its rule is appended: the pair must
        # read as one row of answers, not two captions. Their side padding is
        # the tightest the pair still reads at, because the strip's width is
        # a row's own inside the rows list and the refusal sentence beside
        # them needs every pixel of it.
        self.custom_glyph.setStyleSheet(
            f"color: {palette['ACCENT_COLOR']}; font-family: "
            f"'{APP_CONFIG.FONT_AWESOME_FAMILY}'; font-size: 13px; "
            "background: transparent; border: none;")
        self.custom_hint.setStyleSheet(
            f"QLabel {{ color: {muted_ink(palette, self._custom_ground())}; "
            f"font-family: '{font}'; font-size: 12px; "
            "background: transparent; border: none; }"
            f"QLabel[refused=\"true\"] {{ color: {error_color(palette)}; }}")
        self.custom_row.set_inline(self._custom_active and self._custom_inline)
        self.custom_row.update_styles()
        self.snooze_confirm_button.setStyleSheet(
            accent_button_stylesheet(palette, padding="2px 10px",
                                     font_size=12))
        self.snooze_cancel_button.setStyleSheet(
            ghost_button_stylesheet(palette, padding="2px 10px")
            + "QPushButton { font-size: 12px; }")
        self.custom_clock.refresh_styles()
        # The scroll chrome vanishes into the card: a transparent viewport
        # over the painted glass, the shared thin rail for the capped rows.
        chrome = "background: transparent; border: none;"
        self.rows_scroll.setStyleSheet(chrome)
        self.rows_scroll.viewport().setStyleSheet(chrome)
        self.rows_scroll.verticalScrollBar().setStyleSheet(
            scrollbar_stylesheet(palette))
        for entry in self._entries:
            entry.update_styles()
        self.update()
