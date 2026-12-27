"""
Event Manager Window
--------------------

`EventManagerWindow` is a full management surface for user events, opened
from the tray menu («مدیریت رویدادها»). It complements the day-cell context
menu in the calendar: every event in the store is listed with its date and
recurrence, and can be searched, filtered, edited, deleted, imported and
exported.

The window operates on the controller's live ``user_events`` dict (single
source of truth) and persists through the EventService's transactional save;
every committed save refreshes the calendar, tray and manager through the
service's ``on_store_changed`` hook, and ``events_changed`` is then emitted
for listeners that want the store-moved moment itself.

Editing rules:
- The manager is its OWN replacement flow: saving an event onto a date that
  already holds another event replaces that event, after a confirmation naming
  it. The calendar's day editor is keyed instead and edits one event at a time,
  so this stricter date-level rule is deliberately not shared with it.
- The date of an existing event can be changed from the edit overlay: the
  date selector opens prefilled with the event's anchor (for recurring
  events with their next occurrence), and saving re-anchors the store key
  accordingly. Switching an event's recurrence keeps the month/day anchor
  shown in the selector; one-time events keep their full date. Monthly
  events ignore month/year (they repeat every month), yearly ones ignore
  the year.
- Saving without touching either the date or the recurrence leaves the
  stored key alone, so an event opened on a clamped occurrence (a day-31
  monthly event shown on the 30th) never drifts off its anchor.
- New events added here pick their date from the editor's year/month/day
  selector.
"""
from typing import Dict, Optional

import math

import jdatetime
from pathlib import Path
from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QLabel,
                              QLineEdit, QStackedWidget, QVBoxLayout,
                              QWidget)

from config import APP_CONFIG
from core.reminder_engine import occurrence_acked
from ui.widgets.checkbox import CustomCheckbox
from ui.widgets.arrow_navigation import ArrowRow, install_arrow_rows
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.widgets.event_input import (EventInputWidget, _ElidingLabel,
                                    delete_confirmation_message, recurrence_label,
                                    reminder_lead_label)
from ui.widgets.reminder_card import countdown_text
from ui.widgets.reminder_controls import (REMINDER_DAILY_TEXT,
                                          reminder_chip_sentence)
from ui.widgets.overlay_blocker import OverlayBlocker
from ui.widgets.menu_widgets import paint_device_snapped_hairline
from ui.widgets.tooltip import (CustomTooltip, FocusTooltipButton, HoverTooltipMixin,
                                TooltipLabel)
from ui.widgets.window_chrome import WindowTitleBar, apply_windows_styles
from utils.ui_helpers import hover_border_color, mix_colors, muted_ink
from utils.date_utils import (days_in_jalali_month, normalize_search_text,
                              persian_month_name, to_persian_digits)
from utils.display_text import RLM
from utils.event_io import (RECURRENCE_MONTHLY, RECURRENCE_NONE,
                            RECURRENCE_YEARLY, REMINDER_DAILY_FIELD,
                            REMINDER_FIELD, ask_is_stale,
                            breakable, events_sorted_by_next_occurrence,
                            export_events_to_file, import_events_from_file,
                            is_expired_one_time, keys_share_visible_date,
                            make_event_key, next_occurrence_jdate, normalize_reminder,
                            parse_event_key, recurrence_of_key,
                            truncate_preview)
from utils.logger import setup_logging
from utils.ui_helpers import (FocusRingButton, ReservedRailScrollArea, SCROLL_BOTTOM_PAD_PX, WorkAreaCombo,
                              accent_button_stylesheet, center_combo_items,
                              combo_stylesheet, fit_combo_width, focus_next_within,
                              ghost_button_stylesheet, legible_on, line_edit_stylesheet,
                              scrollbar_stylesheet, set_popup_pixel_scroll,
                              window_height_for_screen)
from .base_window import BaseFramelessWindow

logger = setup_logging(__name__)

_MONTH_ANY = 0  # «همه ماه‌ها» filter value
_TYPE_PAST = "past"  # «گذشته» filter value: only already-passed one-time events

# How long the scroll handler waits after the last scrollbar step before the
# next scroll counts as a new gesture. Wheel scrolling arrives as a burst of
# valueChanged ticks (a fast flick: dozens per second); the per-row tooltip
# dismissal costs O(rows) Python per call, measured ~9 ms at 150 rows - spent
# per tick that was ~the whole budget of fast scrolling and the list lurched.
# The dismissal runs once when a gesture starts; ticks inside one gesture only
# restart this timer, O(1) each. Pending tooltips need no per-tick cancel
# anyway: _show_custom_tooltip refuses to pop when the cursor is no longer
# inside its widget, so a timer firing mid-scroll guards itself.
SCROLL_SETTLE_MS = 200

# The search box settles for this long before it rebuilds the list. Every
# matching event costs one row widget, so rebuilding per keystroke froze input
# for about two seconds at 1,000 events; a burst of typing now costs one
# rebuild, on the pause.
SEARCH_DEBOUNCE_MS = 150

# The chosen fade applies to the whole spent chip against its row.
SPENT_REMINDER_OPACITY = 0.55

# Marker on rows whose one-time event is flagged to delete itself once its
# date has passed (the «حذف پس از گذشت تاریخ» checkbox in the editor).
AUTO_DELETE_MARKER = "حذف خودکار"
AUTO_DELETE_TOOLTIP = "این رویداد پس از گذشت تاریخ به‌صورت خودکار حذف می‌شود"


# recurrence_of_key() in event_io owns this: the key model stays in one module,
# next to make_event_key/parse_event_key.


def _event_date_label(key: str) -> str:
    """Short Persian label for an event key ('1404-05-05', '0000-05-05', '0000-00-05')."""
    parsed = parse_event_key(key)
    if parsed is None:
        return str(key)
    year, month, day = parsed
    if year is None and month is None:
        return f"هر ماه - روز {to_persian_digits(day)}"
    if year is None:
        return f"هر سال - {to_persian_digits(day)} {persian_month_name(month)}"
    return to_persian_digits(f"{year:04d}/{month:02d}/{day:02d}")


def _event_anchor_month(key: str) -> Optional[int]:
    """Anchor month used by the month filter; monthly events match every month."""
    parsed = parse_event_key(key)
    if parsed is None:
        return None
    return parsed[1]  # None for monthly events -> they match any month filter


def _row_countdown_text(key: str, today: jdatetime.date) -> str:
    """The manager row's muted day counter: the reminder card's countdown
    ladder toward the event's date, «N روز پیش» behind it.

    A one-time event counts from its stored date even when that is past -
    exactly the negative case the card never meets (its reminders never
    fire behind the clock). A recurring event counts to
    ``next_occurrence_jdate``'s next round, which is never behind today.
    Unparseable keys (not a store shape) answer empty."""
    target = next_occurrence_jdate(key, today)
    if target is None:
        return ""
    days = (target - today).days
    if days >= 0:
        return countdown_text(days)
    return f"{to_persian_digits(-days)} روز پیش"


class _CountdownLabel(_ElidingLabel):
    """The row's day counter: the paint-time elision caption under the
    meta row's yield rule.

    The elision keeps the layout's arithmetic on the full wording (the
    size hint still answers the whole text), while the tiny minimum is
    what makes the counter the meta row's one yielder: under squeeze the
    layout spends this label's slack first, so the date line and the
    reminder chip - whose labels hold their own widths - never move at
    125% DPI. The direction is pinned RTL: the counter is a Persian run
    in an RTL row, and its digits-led wording must never let a stray
    direction decide the paragraph base (the paint carries the mark).
    """

    # The width the counter can be squeezed to: one elided «…» plus air.
    # The height stays the line's own.
    _MIN_WIDTH_PX = 14

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(self._MIN_WIDTH_PX, hint.height())


def _divider_slot_width(dpr: float) -> int:
    """Logical width of the reminder chip's divider spacer: room for the
    snapped ink, one device column (the chip's hairline - ``rows=1`` to the
    shared snapper - is ``1/dpr`` logical px, rounded up)."""
    return max(1, math.ceil(1.0 / dpr))


class _ReminderChip(HoverTooltipMixin, QFrame):
    """The reminder chip's frame: the QSS fill plus the divider's ink.

    The divider's ink is painted here, over a transparent spacer slot, rather
    than by the slot widget's own background: a 1-logical-px widget's fill
    lands on fractional device positions at Windows scale factors like 125%
    (its ink is aliased out across one or two physical columns depending on
    its x), which is what made some chip dividers look thicker than others.
    ``paint_device_snapped_hairline`` answers that, but assumes its painter's
    origin sits on the global integer device grid - true for a top-level
    menu's own paint pass, not for a nested widget's. The chip re-grounds its
    painter onto that grid first, so the snapped columns land on true
    physical pixels and every row's divider renders identically. The ink is
    ONE device column (``rows=1`` to the snapper): the hairline weight of the
    old 1px intent, but guaranteed - the snapper's native ``ceil(dpr)`` weight
    (two solid columns at 125%) reads bolder than the chip wants, and the
    grid ratio stays real either way, so the column snaps and is identical on
    every row.

    The chip is also the reminder's one tooltip target (the hover mixin):
    hovering anywhere on it - the padding included - says the reminder
    sentence, while the segments and the date line carry none.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_hover_tooltip()
        self._divider_slot = None
        self._divider_color = QColor("#000000")

    def paintEvent(self, event):
        super().paintEvent(event)
        slot = self._divider_slot
        if slot is None:
            return
        painter = QPainter(self)
        painter.save()
        device = painter.deviceTransform()
        # Cancel only the fractional part of the origin: the offset is
        # affine, so cancelling it whole would walk the ink off the slot.
        painter.translate(-(device.dx() - round(device.dx())) / device.m11(),
                          -(device.dy() - round(device.dy())) / device.m22())
        paint_device_snapped_hairline(painter, slot.geometry(), self._divider_color,
                                      self.devicePixelRatioF(), horizontal=False,
                                      rows=1)
        painter.restore()


class EventRow(QFrame):
    """One event inside the manager list: title, date line, icon actions."""
    edit_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(self, key: str, entry: dict, is_expired_one_time: bool,
                 reminder_acked: bool = False,
                 today: Optional[jdatetime.date] = None, parent=None):
        """Build one manager row from a store entry: the text raw (Plain
        format, long tokens made breakable, whole content kept in the
        accessible name), the date line spelled from the key - carrying the
        auto-delete marker only when a one-time event is flagged, since a
        silently self-deleting row must say so - the reminder segments
        inside one filled chip, and the FontAwesome edit / delete
        glyphs, named for screen readers with the trash toned danger as
        the row's one destructive action. ``reminder_acked`` is the
        controller's verdict that the reminder's current occurrence is
        already acknowledged: the segments read spent (grey) until the
        occurrence passes. ``today`` is the day the muted counter after
        the date counts from («امروز/فردا/N روز دیگر», «N روز پیش»
        behind): refresh_list passes its own build day, so the counter
        re-decides on every rebuild like the expired verdict beside it."""
        super().__init__(parent)
        self.key = key
        self._expired = is_expired_one_time
        self._reminder_acked = reminder_acked
        # Only a one-time event can carry the flag (the editor drops it for a
        # recurring one), so the marker below has exactly one meaning.
        self._auto_delete = (recurrence_of_key(key) == RECURRENCE_NONE
                             and bool(entry.get("remove_after_finish", False)))
        self.setObjectName("EventRow")
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        # The stored reminder, normalized here so the row never has to trust
        # the entry's shape: the date line shows the bell + clock + lead and
        # the tooltip says what they mean.
        self._reminder = normalize_reminder(entry.get(REMINDER_FIELD))
        # The day counter's wording is derived per build from the key, so a
        # refresh (re-run on every day move) is what re-decides it. Parented
        # here so a wording-less key can never leave it a stray top-level.
        self._today = today if today is not None else jdatetime.date.today()
        countdown = _row_countdown_text(key, self._today)
        self.countdown_label = _CountdownLabel(self)
        self.countdown_label.setText(f"· {countdown}" if countdown else "")
        self.countdown_label.setAccessibleName(countdown)
        if not countdown:
            self.countdown_label.hide()

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 10, 10)
        row.setSpacing(6)

        # Pin to the right regardless of the text's own direction (an English
        # title would otherwise jump to the left in this RTL row).
        right = (Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute
                 | Qt.AlignmentFlag.AlignVCenter)

        text_box = QVBoxLayout()
        text_box.setSpacing(2)
        raw_text = str(entry.get("text", ""))
        # Plain text: the row displays the user's stored content, so a
        # "<b>…</b>" must read as written, never render as markup. The
        # accessible name carries the raw text: breakable()'s zero-width
        # spaces are a word-wrap aid, not readable content.
        self.text_label = QLabel(breakable(raw_text))
        self.text_label.setTextFormat(Qt.TextFormat.PlainText)
        self.text_label.setAccessibleName(raw_text)
        self.text_label.setWordWrap(True)
        self.text_label.setObjectName("EventTextLabel")
        self.text_label.setAlignment(right)
        text_box.addWidget(self.text_label)

        # The date line spells the recurrence out («هر سال - ۵ مهر»), so the row
        # carries no second badge repeating it. Only the auto-delete marker has
        # nowhere else to live - without it the row looks like any other
        # one-time event until it silently disappears. The reminder's segments
        # are separate labels: in one rich-text line the runs reordered across
        # the span boundaries - the lead's digit stranded beside the date and
        # «۲ روز قبل» read at the far end, with the auto-delete marker in the
        # line it scrambled again - while one label per segment keeps every
        # paragraph a single directional story.
        self.date_label = TooltipLabel()
        self.date_label.setTextFormat(Qt.TextFormat.RichText)
        self.date_label.setObjectName("EventDateLabel")
        self.date_label.setAlignment(right)
        # Tooltips are per target: hovering the auto-delete tag says the
        # auto-delete sentence, hovering the chip says the reminder
        # sentence, and the date line - which displays itself - carries
        # neither. The tag therefore leaves the date label's rich text
        # and becomes its own label (still one dot-plus-marker run in
        # one paragraph, its own directional story), which is also what
        # gives it a surface to hover.
        self.tag_label = None
        if self._auto_delete:
            self.tag_label = TooltipLabel()
            self.tag_label.setTextFormat(Qt.TextFormat.RichText)
            self.tag_label.setToolTip(AUTO_DELETE_TOOLTIP)
        if self._reminder is not None:
            clock = str(self._reminder.get("time", ""))
            days = int(self._reminder.get("days_before", 0))
            # A same-day chain is one fire identical to the plain reminder,
            # so the mark only means something from one day before on.
            daily = days > 0 and bool(self._reminder.get(REMINDER_DAILY_FIELD))
            lead = reminder_lead_label(days)
            if daily:
                lead += f" · {REMINDER_DAILY_TEXT}"
            # The chip says one fact, so its tooltip and the segments'
            # accessible names carry one full sentence built by the shared
            # owner: the row never assembles wording of its own, so a
            # re-word reaches every surface at once.
            reminder_tooltip = reminder_chip_sentence(self._reminder)
            self.bell_label = TooltipLabel(APP_CONFIG.FAS.FA_BELL)
            self.clock_label = TooltipLabel(to_persian_digits(clock))
            self.lead_label = TooltipLabel(lead)
            self.bell_label.setAccessibleName(reminder_tooltip)
            self.clock_label.setAccessibleName(reminder_tooltip)
            self.lead_label.setAccessibleName(reminder_tooltip)
        self.date_label.setAccessibleName(_event_date_label(self.key))
        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(4)
        # The row is RTL, so the first-added label reads first from the right.
        # The day counter rides directly after the date - it qualifies the
        # date - and carries its own separator dot inside its text, the way
        # the tag does; the paint-time elision makes it the meta row's one
        # yielder under squeeze (_CountdownLabel owns the why).
        self.meta_row = meta_row
        meta_row.addWidget(self.date_label, 0, Qt.AlignmentFlag.AlignVCenter)
        meta_row.addWidget(self.countdown_label, 0, Qt.AlignmentFlag.AlignVCenter)
        if self.tag_label is not None:
            meta_row.addWidget(self.tag_label, 0, Qt.AlignmentFlag.AlignVCenter)
        if self._reminder is not None:
            # The reminder segments live in one filled chip: a quiet
            # rounded rect marks the bell+clock+lead run as one
            # machine-made fact. Each segment keeps its own label (one
            # rich-text line reordered its runs across the span
            # boundaries) AND a pinned direction: the clock is a
            # digits-only run that must read left to right whatever sits
            # beside it, the bell's glyph is strong LTR text that must
            # never anchor a shared paragraph, and the lead is plain
            # Persian. The chip's one separator - the hairline between
            # the clock and the lead - is painted by the chip itself
            # (_ReminderChip owns the why); the spacer here only
            # reserves its slot in the layout.
            self._reminder_chip = _ReminderChip()
            self._reminder_chip.setObjectName("ReminderChip")
            self._reminder_chip.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            chip_row = QHBoxLayout(self._reminder_chip)
            chip_row.setContentsMargins(8, 2, 8, 2)
            chip_row.setSpacing(4)
            self.bell_label.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            self.clock_label.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            self.lead_label.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            self.reminder_divider = QWidget()
            self.reminder_divider.setFixedSize(
                _divider_slot_width(self.devicePixelRatioF()), 12)
            self._reminder_chip._divider_slot = self.reminder_divider
            self._reminder_chip.setToolTip(reminder_tooltip)
            chip_row.addWidget(self.bell_label, 0, Qt.AlignmentFlag.AlignVCenter)
            chip_row.addWidget(self.clock_label, 0, Qt.AlignmentFlag.AlignVCenter)
            chip_row.addWidget(self.reminder_divider, 0,
                               Qt.AlignmentFlag.AlignVCenter)
            chip_row.addWidget(self.lead_label, 0, Qt.AlignmentFlag.AlignVCenter)
            # The separator dot rides between the (tag or date) and the
            # chip: with an auto-delete tag it reads date tag · chip,
            # without one date · chip. A decorative separator - no
            # tooltip, no accessible name.
            self.meta_dot = QLabel("·")
            meta_row.addWidget(self.meta_dot, 0, Qt.AlignmentFlag.AlignVCenter)
            meta_row.addWidget(self._reminder_chip, 0,
                               Qt.AlignmentFlag.AlignVCenter)
        meta_row.addStretch(1)
        text_box.addLayout(meta_row)
        row.addLayout(text_box, 1)

        self.edit_button = FocusTooltipButton(APP_CONFIG.FAS.FA_PEN)
        self.edit_button.setToolTip("ویرایش")
        self.delete_button = FocusTooltipButton(APP_CONFIG.FAS.FA_TRASH)
        self.delete_button.setToolTip("حذف")
        for button in (self.edit_button, self.delete_button):
            button.setFixedSize(34, 34)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.installEventFilter(self)
            row.addWidget(button)
        # The buttons' own text is a private-use glyph, which is all a screen
        # reader could make of it; the name says what the icon means. The themed
        # tooltip is what shows it here.
        self.edit_button.setAccessibleName("ویرایش")
        self.delete_button.setAccessibleName("حذف")
        # The trash glyph is red, so the tooltip that explains it uses the same
        # colour: this is the row's only destructive action, and the warning
        # should land before the click does. Edit changes nothing on its own and
        # stays neutral.
        self.delete_button.TOOLTIP_TONE = "danger"

        # Exactly the row's tooltip-bearing surfaces: the scroll
        # dismissal and the press/hide cancels walk this list.
        self._tooltip_widgets = []
        if self.tag_label is not None:
            self._tooltip_widgets.append(self.tag_label)
        if self._reminder is not None:
            self._tooltip_widgets.append(self._reminder_chip)
        self._tooltip_widgets += [self.edit_button, self.delete_button]
        self._tooltip_widgets = tuple(self._tooltip_widgets)

        self.edit_button.clicked.connect(lambda: self.edit_requested.emit(self.key))
        self.delete_button.clicked.connect(lambda: self.delete_requested.emit(self.key))
        self.update_styles()

    def eventFilter(self, watched, event):
        if (watched in (self.edit_button, self.delete_button)
                and event.type() == QEvent.Type.KeyPress
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and event.key() == Qt.Key.Key_Delete):
            self.delete_requested.emit(self.key)
            return True
        return super().eventFilter(watched, event)

    def cancel_pending_tooltip(self):
        """Drop this row's tooltips; the list calls it whenever it scrolls."""
        for widget in self._tooltip_widgets:
            widget.cancel_pending_tooltip()

    def update_styles(self):
        """Re-theme the row for the current palette: an expired row greys both
        lines, and an expired or acknowledged reminder fades the whole chip.
        A live one keeps the date span accented (plus the
        auto-delete marker in the holiday tone), the hover border derives
        from this pack's own colours, and the delete glyph rides its
        matching red wash while the edit glyph stays neutral."""
        palette = APP_CONFIG.get_current_palette()
        font = APP_CONFIG.FONT_FAMILY
        self.setStyleSheet(
            f"QFrame#EventRow {{ background-color: {palette['INPUT_BG_COLOR']}; border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; border-radius: 10px; }}"
            f"QFrame#EventRow:hover {{ border-color: {hover_border_color(palette)}; }}"
            f"QFrame#EventRow QLabel {{ border: none; background: transparent; }}")

        self.text_label.setStyleSheet(
            f"color: {palette['GREY_COLOR'] if self._expired else palette['TEXT_COLOR']}; "
            f"font-family: '{font}'; font-size: 14px; font-weight: bold;")

        # An expired row's date span, and the day counter in every state,
        # are the row's muted ink: the pack's grey floored against the
        # row's own field fill, the ground they actually print on.
        row_fill = palette['INPUT_BG_COLOR']
        date_color = muted_ink(palette, row_fill) if self._expired else palette['ACCENT_COLOR']
        # The mark leads the date span: a digits-only date carries no strong
        # character of its own, so it pins the label's paragraph to the RTL
        # reading instead of leaving it to the platform default.
        self.date_label.setText(
            f"<span style='color:{date_color}; font-weight:bold'>{RLM}"
            f"{_event_date_label(self.key)}</span>")
        if self.tag_label is not None:
            # One dot-plus-marker run in the tag's own paragraph: the dot
            # separates it from the date, the marker rides the holiday
            # tone in every state (it is a warning, not a muted fact).
            self.tag_label.setText(
                f"<span style='color:{palette['GREY_COLOR']}'> · </span>"
                f"<span style='color:{palette['HOLIDAY_COLOR']}'>{AUTO_DELETE_MARKER}</span>")
        if self._reminder is not None:
            if self._expired:
                fill = mix_colors(palette['INPUT_BG_COLOR'],
                                  palette['GREY_COLOR'], 0.12)
            else:
                fill = mix_colors(palette['INPUT_BG_COLOR'],
                                  palette['TEXT_COLOR'], 0.07)
            spent = self._expired or self._reminder_acked
            bell_color = (muted_ink(palette, fill, minimum=3.0) if spent
                          else palette['ACCENT_COLOR'])
            text_color = (muted_ink(palette, fill) if spent
                          else palette['TEXT_COLOR'])
            divider_color = palette['GREY_COLOR']
            if spent:
                fill = mix_colors(row_fill, fill, SPENT_REMINDER_OPACITY)
                bell_color = mix_colors(row_fill, bell_color, SPENT_REMINDER_OPACITY)
                text_color = mix_colors(row_fill, text_color, SPENT_REMINDER_OPACITY)
                divider_color = mix_colors(row_fill, divider_color, SPENT_REMINDER_OPACITY)
            self.bell_label.setStyleSheet(
                f"font-family: '{APP_CONFIG.FONT_AWESOME_FAMILY}'; font-size: 12px; color: {bell_color};")
            self.clock_label.setStyleSheet(
                f"font-family: '{font}'; font-size: 12px; font-weight: bold; color: {text_color};")
            self.lead_label.setStyleSheet(
                f"font-family: '{font}'; font-size: 12px; color: {text_color};")
            self.meta_dot.setStyleSheet(
                f"font-family: '{font}'; font-size: 12px; color: {palette['GREY_COLOR']};")
            self._reminder_chip._divider_color = QColor(divider_color)
            self._reminder_chip.update()
            self._reminder_chip.setStyleSheet(
                f"QFrame#ReminderChip {{ border: none;"
                f" border-radius: 6px; background-color: {fill}; }}")
        self.date_label.setStyleSheet(f"font-family: '{font}'; font-size: 12px;")
        # The day counter: muted grey in every state (the date line already
        # carries the accent; an expired row is grey through and through).
        # The ink and the ruler ride the paint: the elision must be measured
        # with the font the QSS spells, and the colour cannot ride a span
        # because the label paints its own elided ink.
        self.countdown_label.setStyleSheet(f"font-family: '{font}'; font-size: 12px;")
        countdown_font = QFont(font)
        countdown_font.setPixelSize(12)
        self.countdown_label.set_measure_font(countdown_font)
        self.countdown_label.set_ink(QColor(muted_ink(palette, row_fill)))
        if self.tag_label is not None:
            # The dot/marker colours ride the rich-text spans (set in the
            # text above); the label itself only carries the font.
            self.tag_label.setStyleSheet(f"font-family: '{font}'; font-size: 12px;")

        red = QColor(palette['HOLIDAY_COLOR'])
        red_hover = f"rgba({red.red()}, {red.green()}, {red.blue()}, 40)"
        focus_ink = legible_on(palette['ACCENT_COLOR'], palette['INPUT_BG_COLOR'], 3.0)
        icon_base = (f"font-family: '{APP_CONFIG.FONT_AWESOME_FAMILY}'; font-size: 14px; "
                     "border: 1px solid transparent; border-radius: 17px; background: transparent;")
        self.edit_button.setStyleSheet(
            f"QPushButton {{ color: {palette['GREY_COLOR']}; {icon_base} }}"
            f"QPushButton:hover {{ color: {palette['TEXT_COLOR']}; background-color: {palette['HOVER_BG']}; }}"
            f'QPushButton[keyboardFocused="true"]:focus {{ color: {palette["TEXT_COLOR"]}; '
            f'background-color: {palette["HOVER_BG"]}; border-color: {focus_ink}; outline: none; }}')
        self.delete_button.setStyleSheet(
            f"QPushButton {{ color: {palette['HOLIDAY_COLOR']}; {icon_base} }}"
            f"QPushButton:hover {{ background-color: {red_hover}; }}"
            f'QPushButton[keyboardFocused="true"]:focus {{ background-color: {red_hover}; '
            f'border-color: {focus_ink}; outline: none; }}')


class EventManagerWindow(BaseFramelessWindow):
    """List/search/filter/edit/delete window for all stored user events."""
    events_changed = Signal()
    TASKBAR_ICON = True  # taskbar entry so a minimized manager can be reopened

    WIDTH, HEIGHT = 580, 528
    # The editor overlay keeps this much air on the window's edges even in
    # its tallest honest state: that state (reminder on, the custom lead
    # row open, the daily row visible) hints taller than the window itself,
    # and an edge-to-edge overlay would cover the window's drag strip and
    # read as a replacement window rather than a card. 8 is the thinnest
    # margin that state allows: its fitted hint overflows the cap (whose
    # reserved limit line this margin once paid for) while the editor's own
    # minimum stays below it.
    EDITOR_OVERLAY_MARGIN_PX = 8
    # The card's resting anchor: the 40px drag strip plus the overlay's own
    # 8 px margin, so its top sits one margin below the strip. It is also the
    # highest anchor the basic reminder state can grow down from inside the
    # fixed frame - a 56 px inset lifted the card 7 px the moment the panel
    # opened, moving the toggle out from under the cursor.
    EDITOR_PREFERRED_TOP_PX = 48

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self._editing_key: Optional[str] = None
        # Where a close hands the keyboard back: the row a keyboard open came
        # from, and the button a keyboard add came from (see
        # _restore_edit_focus).
        self._edit_return_focus = None
        self._return_focus_widget = None
        # Date/recurrence the editor opened with, so a save that changed neither
        # can keep the stored key (and with it the recurring anchor).
        self._edit_initial: Optional[tuple] = None
        # Snapshot of the store the current rows were built from; showEvent
        # skips its rebuild while it still matches. Sound as a shallow copy
        # because store entries are replaced, never mutated in place.
        self._built_from: Optional[Dict[str, dict]] = None
        # The ack-store half of the same freshness snapshot (the rows' spent
        # verdicts read it); recorded by refresh_list beside _built_from.
        self._built_acked: Optional[tuple] = None
        # The build date completes the same snapshot: the rows' expired/spent
        # verdicts are decided per refresh against today, so a manager that
        # sat open (or minimized) across midnight must rebuild on its next
        # show even though neither store moved.
        self._built_today: Optional[jdatetime.date] = None
        # The rows refresh_list built, in list order. The scroll handler reads
        # this instead of findChildren per tick - a recursive tree scan plus
        # fresh Python wrappers on every wheel step was most of the dismissal's
        # per-tick cost (see SCROLL_SETTLE_MS).
        self._rows: list = []
        # What each built row was built from, so a settle can tell a row that
        # still fits from one whose event or verdict moved under it.
        self._row_states: dict = {}
        self._scrolling = False
        self._scroll_settle_timer = QTimer(self)
        self._scroll_settle_timer.setSingleShot(True)
        self._scroll_settle_timer.setInterval(SCROLL_SETTLE_MS)
        self._scroll_settle_timer.timeout.connect(self._on_scroll_settled)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self.refresh_list)
        self.setWindowTitle("مدیریت رویدادها")
        self.setFixedSize(self.WIDTH, window_height_for_screen(self, self.HEIGHT))
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

        self._setup_ui()
        self._install_arrow_maps()
        self.update_styles()
        self.refresh_list()
        apply_windows_styles(self)
        self.set_keyboard_entry_seat(self.add_button)
        self.add_keyboard_shortcut("Ctrl+F", self._focus_search_shortcut)
        self.add_keyboard_shortcut("Ctrl+N", self._on_add_requested)

    def _focus_search_shortcut(self):
        if not self.event_input_widget.isVisible():
            self.search_input.setFocus(Qt.FocusReason.ShortcutFocusReason)

    # --- UI construction ---

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        # The scrollbar's rail hangs in the left padding band instead of the
        # margin line the header rows keep: 8px off the glass, matching the
        # 8px gutter it keeps from the rows on its other side. Content rows
        # that must stay on the old 18px line compensate with a trailing
        # addSpacing (under RTL that pads the row's LEFT end).
        main_layout.setContentsMargins(8, 14, 18, 14)
        main_layout.setSpacing(10)

        self.title_bar = WindowTitleBar(self.close, self.showMinimized)
        # The caption bar IS the header row: its far edge carries the event
        # counter and the add button, so the content needs no repeated name of
        # its own (the window is titled in the taskbar and the tray menu row).
        self.count_label = QLabel("")
        self.add_button = FocusRingButton("افزودن رویداد")
        self.add_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_button.clicked.connect(self._on_add_requested)
        self.title_bar.addWidget(self.count_label)
        self.title_bar.addSpacing(10)
        self.title_bar.addWidget(self.add_button)
        # The window's left band is the rail's 8px strip; this pad brings the
        # controls to the 18px content margin the rows keep on the other side.
        self.title_bar.addSpacing(10)
        main_layout.addLayout(self.title_bar)
        main_layout.addSpacing(2)

        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setAccessibleName("جستجوی رویدادها")
        # Short placeholder: the bar shares the row with two combos and the
        # past-events checkbox, so the long caption got elided to a stub.
        self.search_input.setPlaceholderText("جستجو…")
        self.search_input.setClearButtonEnabled(True)
        # An empty RTL line edit puts the caret on its visual left edge, so the
        # caret is pinned right, where typing starts. AlignAbsolute matters: in an
        # RTL window bare AlignRight reads as "trailing" and lands on the visual
        # LEFT, taking the placeholder with it.
        self.search_input.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute)
        self.search_input.textChanged.connect(self._on_search_text_changed)
        filter_row.addWidget(self.search_input, 1)

        self.month_combo = WorkAreaCombo()
        self.month_combo.setAccessibleName("فیلتر ماه")
        self.month_combo.addItem("همه ماه‌ها", _MONTH_ANY)
        for i, name in enumerate(APP_CONFIG.PERSIAN_MONTHS, start=1):
            self.month_combo.addItem(name, i)
        center_combo_items(self.month_combo)
        self.month_combo.currentIndexChanged.connect(self.refresh_list)
        filter_row.addWidget(self.month_combo)

        self.type_combo = WorkAreaCombo()
        self.type_combo.setAccessibleName("فیلتر نوع رویداد")
        self.type_combo.addItem("همه انواع", None)
        self.type_combo.addItem(recurrence_label(RECURRENCE_NONE), RECURRENCE_NONE)
        self.type_combo.addItem(recurrence_label(RECURRENCE_MONTHLY), RECURRENCE_MONTHLY)
        self.type_combo.addItem(recurrence_label(RECURRENCE_YEARLY), RECURRENCE_YEARLY)
        # «گذشته» narrows the list to one-time events whose date has already
        # passed - the complement of hiding past events.
        self.type_combo.addItem("گذشته", _TYPE_PAST)
        center_combo_items(self.type_combo)
        self.type_combo.currentIndexChanged.connect(self.refresh_list)
        filter_row.addWidget(self.type_combo)

        # Unticking hides one-time events whose date has already passed;
        # recurring events never "pass" so they are always listed. The tick is
        # the user's preference, so it survives the reopen; an unreadable
        # stored value reads as the True default rather than a half state.
        stored_show_past = self.controller.settings.value(
            APP_CONFIG.EVENTS_SHOW_PAST_SETTING_KEY, None)
        self.past_checkbox = CustomCheckbox(
            "نمایش رویدادهای گذشته",
            is_checked=(stored_show_past if isinstance(stored_show_past, bool)
                        else True))
        self.past_checkbox.toggled.connect(self._on_show_past_toggled)
        filter_row.addSpacing(6)
        filter_row.addWidget(self.past_checkbox)
        filter_row.addSpacing(10)           # back to the header's 18px margin line
        main_layout.addLayout(filter_row)

        self.list_container = QWidget()
        self.rows_layout = QVBoxLayout(self.list_container)
        # The scrollbar track hangs in the window's left padding band (8px
        # off the glass, matching the gutter on its other side — see the
        # main_layout comment) rather than on the margin line the rows'
        # headers keep. The gutter is the row column's only horizontal
        # inset, and the right edge stays flush with the header's margin
        # line (a mirrored inset misaligned the list with the header for
        # its whole height). The bottom pad and the track's matching margin
        # both come from SCROLL_BOTTOM_PAD_PX.
        self.rows_layout.setContentsMargins(8, 0, 0, SCROLL_BOTTOM_PAD_PX)
        self.rows_layout.setSpacing(8)
        self.rows_layout.addStretch(1)

        self.scroll_area = ReservedRailScrollArea()
        # The list is a container, not a control: with focusable row buttons
        # inside it, a Tab stop here would land on empty chrome.
        self.scroll_area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setWidget(self.list_container)
        self.scroll_area.verticalScrollBar().valueChanged.connect(self._on_list_scrolled)

        self.empty_label = QLabel("رویدادی یافت نشد.")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # One slot for the list and the «nothing found» label. Two siblings
        # toggled independently would collapse the hidden one to zero height,
        # and with nothing else asking for the stretch Qt hands the freed space
        # to the title row - the header moves whenever a filter empties the
        # list. A QStackedWidget reports a constant size whichever page is
        # current.
        self.content_stack = QStackedWidget()
        self.content_stack.addWidget(self.scroll_area)
        self.content_stack.addWidget(self.empty_label)
        main_layout.addWidget(self.content_stack, 1)

        footer_row = QHBoxLayout()
        # Deliberately text-only buttons: icon attempts here looked bad on
        # Windows, and the labels say everything.
        self.export_button = FocusRingButton("خروجی گرفتن")
        self.import_button = FocusRingButton("وارد کردن")
        self.import_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_button.clicked.connect(self._on_import)
        self.export_button.clicked.connect(self._on_export)
        footer_row.addWidget(self.export_button)
        footer_row.addWidget(self.import_button)
        footer_row.addStretch()
        main_layout.addLayout(footer_row)

        # Wide reminder block: «یادآوری» labels the checkbox + lead-picker
        # row, «ساعت:» the clock row with its presets, and the «هر روز»
        # switch plus the live summary align under the content column.
        self.event_input_widget = EventInputWidget(self,
                                                   reminder_prefill=self.controller.reminder_prefill,
                                                   reminder_single_line=True)
        self.event_input_widget.saved.connect(self._on_edit_saved)
        self.event_input_widget.canceled.connect(self._hide_event_input_widget)
        # Every reminder-block shape change re-fits the overlay from the
        # editor's size hint - the toggle's own feedback is the editor
        # growing (and shrinking back) inside the window.
        self.event_input_widget.reminder_shape_changed.connect(
            self._fit_event_editor_overlay)
        self.event_input_widget.hide()

        # Click-blocking scrim behind the editor, mirroring the calendar
        # popup: while «افزودن رویداد» is open the manager behind it must not
        # react to clicks; the translucent fill also signals the modal state.
        self.overlay_blocker = OverlayBlocker(self)

    def hideEvent(self, event):
        """Hiding the window must also tear down the editor overlay, so a
        stale scrim can never eat clicks after the manager reopens - but a
        minimize also lands here (Qt hides the window for it), and the
        draft must survive the restore exactly as left: the editor, its
        text and the scrim stay, only a real hide or a close tears down."""
        if self.isMinimized():
            super().hideEvent(event)
            return
        if self.event_input_widget.isVisible():
            self.event_input_widget.hide()
        self._editing_key = None
        self._edit_return_focus = None
        self._return_focus_widget = None
        self.overlay_blocker.hide()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        # An unchanged store is already on screen from the construction-time
        # build; a redundant rebuild's deferred layout collapses the scrollbar
        # range to (0,0) for a frame - the rail vanishing and returning, the
        # reopen twitch - so only a store, ack-store or DATE change since
        # that build reopens one: the rows' expired/spent verdicts were
        # decided against the build day, and midnight invalidates them
        # without touching either store.
        if (self.user_events != self._built_from
                or tuple(self.controller.reminder_acked_ids())
                != self._built_acked
                or jdatetime.date.today() != self._built_today):
            self.refresh_list()

    # --- data plumbing ---

    @property
    def user_events(self) -> Dict[str, dict]:
        return self.controller.user_events

    @property
    def event_store(self):
        """The EventService owning the store.

        The manager requests operations (delete/upsert) from the service instead
        of mutating persistence itself: transactional saves, rollback and the
        save-failure dialog are handled in one place.
        """
        return self.controller.event_service

    def _on_show_past_toggled(self, checked: bool):
        """Persist the filter, then rebuild the list the way any filter does."""
        self.controller.settings.setValue(
            APP_CONFIG.EVENTS_SHOW_PAST_SETTING_KEY, checked)
        self.refresh_list()

    def _on_search_text_changed(self, _text: str = ""):
        """Wait for the typing to pause; the settle does the one rebuild."""
        self._search_timer.start()

    def refresh_list(self):
        """Bring the rows in line with the live store, the filters and the query."""
        self._search_timer.stop()
        # The rows about to leave may be the ones a hover tooltip belongs to; a
        # row that is deleted would otherwise leave its tooltip floating.
        self._dismiss_row_tooltips()
        # Both sides of the comparison are normalized: pasting Arabic-Indic digits or
        # typing Arabic yeh/kaf must find the stored Persian text instead of
        # silently matching nothing.
        search_text = normalize_search_text(self.search_input.text().strip())
        selected_month = self.month_combo.currentData()
        selected_type = self.type_combo.currentData()

        today = jdatetime.date.today()
        acked_ids = self.controller.reminder_acked_ids()
        show_past = self.past_checkbox.isChecked()
        target = []
        states = {}
        for key in events_sorted_by_next_occurrence(self.user_events):
            entry = self.user_events[key]
            recurrence = recurrence_of_key(key)
            parsed = parse_event_key(key)
            is_expired = is_expired_one_time(self.user_events, key, today)
            if selected_type == _TYPE_PAST:
                # «گذشته»: only one-time events whose date has passed; the
                # show-past checkbox is irrelevant here and never hides them.
                if not is_expired:
                    continue
            elif selected_type is not None and recurrence != selected_type:
                continue
            if selected_month != _MONTH_ANY:
                anchor = _event_anchor_month(key)
                if anchor is not None and anchor != selected_month:
                    continue
            if search_text:
                # The haystack carries the displayed label PLUS the anchor
                # month's name, normalized as one raw string so the whitespace
                # fold spans the date/month gap: typing «۱۴۰۵/۰۷/۰۱ مهر» finds
                # an event whose numeric label (۱۴۰۵/۰۷/۰۱) names no month.
                text_haystack = normalize_search_text(str(entry.get("text", "")))
                raw_date = _event_date_label(key)
                if parsed is not None and parsed[1] is not None:
                    raw_date += " " + persian_month_name(parsed[1])
                date_haystack = normalize_search_text(raw_date)
                if search_text not in text_haystack and search_text not in date_haystack:
                    continue
            if is_expired and not show_past and selected_type != _TYPE_PAST:
                continue
            target.append(key)
            states[key] = (entry, is_expired,
                           occurrence_acked(key, entry, acked_ids, today=today),
                           today)

        restore_focus = self._sync_rows(target, states, today)
        shown = len(target)

        self._chain_row_actions()
        self._refresh_arrow_rows()

        total = len(self.user_events)
        # An unchecked show-past filter DOES hide rows, so it counts as narrowing -
        # except under the «گذشته» type filter, where the checkbox is
        # irrelevant and never hides anything. Without that exception the
        # counter read «۲ رویداد» while one row was on screen.
        filtered = (bool(search_text)
                    or selected_month != _MONTH_ANY
                    or selected_type is not None
                    or (not show_past and selected_type != _TYPE_PAST))
        if total and filtered:
            # While a filter narrows the list, show "X of Y" so the counter
            # cannot contradict the rows below it.
            self.count_label.setText(
                f"{to_persian_digits(shown)} از {to_persian_digits(total)} رویداد")
        else:
            self.count_label.setText(f"{to_persian_digits(total)} رویداد" if total else "")
        self.content_stack.setCurrentWidget(self.empty_label if shown == 0 else self.scroll_area)
        self._restyle_dynamic_children()
        self._built_from = dict(self.user_events)
        # The freshness check covers the ack store too: a row's spent state
        # reads it per refresh, so a minimized manager (its rebuild skipped
        # while hidden) must not reopen showing yesterday's acks.
        self._built_acked = tuple(acked_ids)
        # ... and the day the verdicts were decided on - midnight turns an
        # in-date row expired and a spent row's chip grey with no store
        # change, so the snapshot must carry the date beside the stores.
        self._built_today = today
        self._restore_synced_row_focus(restore_focus)

    def _sync_rows(self, target, states, today):
        """Bring the row widgets in line with ``target``, reusing what still fits.

        The target is a subsequence of the store's sorted keys, so the new list
        keeps the old order: a row whose event and verdict did not change is
        moved to its index instead of being destroyed and rebuilt. Rebuilding
        every match is what made typing in the search box freeze - one widget
        per event, per keystroke.

        Returns the focused row action to hand the keyboard back to after the
        rebuild (see ``_relocate_row_focus``/``_restore_synced_row_focus``).
        """
        existing = {row.key: row for row in self._rows}
        previous = self._row_states
        kept_ids = {
            id(existing[key]) for key in target
            if key in existing and previous.get(key) == states[key]}
        detaching = [row for row in self._rows if id(row) not in kept_ids]
        restore_focus = self._relocate_row_focus(detaching)
        rows = []
        for key in target:
            state = states[key]
            row = existing.get(key)
            if row is not None and previous.get(key) == state:
                rows.append(row)
                continue
            if row is not None:
                self._detach_row(row)
            row = EventRow(key, state[0], state[1], reminder_acked=state[2],
                           today=today)
            row.edit_requested.connect(self._on_edit_requested)
            row.delete_requested.connect(self._on_delete_requested)
            rows.append(row)
        for key, row in existing.items():
            if key not in states:
                self._detach_row(row)
        for index, row in enumerate(rows):
            item = self.rows_layout.itemAt(index)
            if item is not None and item.widget() is row:
                continue
            self.rows_layout.removeWidget(row)
            self.rows_layout.insertWidget(index, row)
        self._rows = rows
        self._row_states = {key: states[key] for key in target}
        return restore_focus

    def _relocate_row_focus(self, detaching):
        """Lift focus off a row being detached before Qt's own tab walk.

        Hiding a focused child makes Qt hand focus to the next widget in the
        tab chain with a Tab reason, which arms that control's keyboard ring
        after a pointer action. Seat focus on the window deliberately; the
        captured action is restored after the rebuild for a keyboard hold.
        """
        if not detaching or not self.isVisible():
            return None
        focused = self.focusWidget()
        if focused is None:
            return None
        detaching_ids = {id(row) for row in detaching}
        for index, row in enumerate(self._rows):
            if id(row) not in detaching_ids:
                continue
            if focused is not row and not row.isAncestorOf(focused):
                continue
            action = None
            if focused is row.edit_button:
                action = "edit"
            elif focused is row.delete_button:
                action = "delete"
            keyboard = bool(action and focused._keyboard_focused)
            self._seat_window_focus()
            return (row.key, index, action, keyboard)
        return None

    def _restore_synced_row_focus(self, restore) -> None:
        if restore is None or not self.isVisible():
            return
        key, index, action, keyboard = restore
        if not keyboard:
            return
        row = next((row for row in self._rows if row.key == key), None)
        if row is not None:
            button = row.delete_button if action == "delete" else row.edit_button
        elif self._rows:
            row = self._rows[min(index, len(self._rows) - 1)]
            button = row.edit_button
        else:
            self._seat_window_focus()
            return
        if not self._widget_can_take_focus(button):
            self._seat_window_focus()
            return
        self.scroll_area.ensureWidgetVisible(row)
        button.clearFocus()
        button.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _seat_window_focus(self) -> None:
        self.clearFocus()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _detach_row(self, row) -> None:
        # The same immediate-leave rule as the viewer's rebuild keeps stale
        # rows out of the child list: PySide6 holds a deleteLater() widget
        # parented a full loop turn longer than PyQt6.
        row.hide()
        self.rows_layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()

    def _install_arrow_maps(self) -> None:
        """The manager's declared lines.

        The caption bar is one line («افزودن رویداد» · minimize · close) and the
        footer another (اimport · export). Each event row contributes its own
        two-button line, rebuilt with the list, so ↑/↓ walk the rows by their
        buttons while ←/→ stay inside one event.
        """
        self._arrow_group = install_arrow_rows(self, [])
        self._refresh_arrow_rows()

    def _refresh_arrow_rows(self) -> None:
        """Re-declare the rows after a rebuild.

        The group is one filter on the host, so a rebuilt list updates the
        declared members rather than growing a filter per refresh.
        """
        rows = [ArrowRow(self.add_button, self.title_bar.minimize_button,
                         self.title_bar.exit_button)]
        rows.extend(ArrowRow(row.delete_button, row.edit_button)
                    for row in self._rows)
        rows.append(ArrowRow(self.import_button, self.export_button))
        self._arrow_group.set_rows(rows)

    def _chain_row_actions(self) -> None:
        """Keep import/export reachable before a potentially long list of actions."""
        self.chain_tab_order(self.add_button, self.search_input, self.month_combo,
                             self.type_combo, self.past_checkbox, self.scroll_area,
                             self.export_button, self.import_button)
        previous = self.import_button
        for row in self._rows:
            for button in (row.edit_button, row.delete_button):
                QWidget.setTabOrder(previous, button)
                previous = button
        self.chain_tab_order(previous, self.title_bar.minimize_button,
                             self.title_bar.exit_button)

    def _on_list_scrolled(self):
        """Run the row-tooltip dismissal once per scroll gesture.

        Every wheel tick lands here, so the per-tick work is a flag check and
        a timer restart; the full per-row dismissal runs when a gesture starts
        (see SCROLL_SETTLE_MS for the measurement behind the shape). A hover
        that arms DURING the gesture pops between ticks, where the first-tick
        sweep cannot have seen it: every later tick drops a visible one by its
        owner - a read off the shared tooltip, not another per-row sweep. The
        owner is one of a row's child widgets, so the guard checks the row
        tree as well as the row list.
        """
        if not self._scrolling:
            self._scrolling = True
            self._dismiss_row_tooltips()
        else:
            tooltip = CustomTooltip.instance()
            owner = tooltip.current_owner()
            if owner is not None and (owner in self._rows
                                      or self.scroll_area.isAncestorOf(owner)):
                tooltip.hide_if_owned_by(owner)
        self._scroll_settle_timer.start()

    def _on_scroll_settled(self):
        self._scrolling = False

    def _dismiss_row_tooltips(self):
        """Drop the rows' hover tooltips when the list moves under them.

        A wheel scroll slides a row out from under a stationary cursor without
        an enter/leave pair, so nothing else would tell the row (or its pending
        timer) that the cursor is no longer pointing at it. Each row drops only
        what it owns, leaving a «کپی شد» flash alone - the shared tooltip has one
        window for the whole app.
        """
        for row in self._rows:
            row.cancel_pending_tooltip()

    # --- mutations ---

    def _confirm_delete(self, key: str) -> bool:
        """Ask before deleting; red must never delete without a question.

        Themed in-app dialog: the stock QMessageBox ignored the palette and
        its wording was long-winded for a yes/no ask. The question is built
        from the key, so a recurring event is asked about as its whole series
        rather than as the single row it was reached from."""
        text = str(self.user_events[key].get("text", ""))
        return ConfirmDialog.ask(
            self, "حذف رویداد", delete_confirmation_message([key]), detail=text,
            event_preview=True,
            confirm_text="حذف", cancel_text="انصراف", danger=True)

    def _focused_row_action(self, key: str):
        """Whether the keyboard held the row action a delete ask will cover."""
        focused = self.focusWidget()
        if focused is None:
            return None
        for index, row in enumerate(self._rows):
            if row.key != key:
                continue
            if focused is not row and not row.isAncestorOf(focused):
                return None
            keyboard = bool(
                (focused is row.edit_button or focused is row.delete_button)
                and focused._keyboard_focused)
            return index, keyboard
        return None

    def _on_delete_requested(self, key: str):
        if key not in self.user_events:
            return
        # The modal ask takes focus itself and may return it with an
        # activation reason, forgetting whether a keyboard user held the row
        # action. Snapshot the verdict before the ask opens.
        focused_action = self._focused_row_action(key)
        if not self._confirm_delete(key):
            return
        # Through the service: the save is transactional, and on failure the
        # store rolls back while the themed error dialog fires via the service's
        # on_save_error hook - so no refresh happens here and the list still
        # matches what was persisted.
        if self.event_store.delete_key(key):
            logger.info(f"Event {key!r} deleted from the event manager.")
            self.events_changed.emit()
            if focused_action is not None:
                index, keyboard = focused_action
                if keyboard:
                    self._restore_edit_focus((key, index))
                else:
                    self._restore_edit_focus(None)

    def _on_add_requested(self):
        """Open the same editor the calendar uses, plus a date picker row."""
        if self.event_input_widget.isVisible():
            return
        self._edit_return_focus = None
        # Only a keyboard open owes the button its ring back; a pointer open
        # settles on the window's own seat (see _restore_edit_focus).
        self._return_focus_widget = (
            self.add_button
            if self.add_button._keyboard_focused and self.add_button.hasFocus()
            else None)
        self._editing_key = None
        self._edit_initial = None
        self.event_input_widget.set_title("افزودن رویداد جدید")
        # Add mode: the editor asks for the last saved reminder itself, so the
        # next reminder starts where the last one ended.
        self.event_input_widget.set_data("", RECURRENCE_NONE, False,
                                         prefill_last_reminder=True)
        self.event_input_widget.set_date_selector_visible(True)
        self._show_event_input_overlay()

    def _show_event_input_overlay(self):
        """Center the editor overlay over the window, fitted to its hint."""
        self.overlay_blocker.present()
        self._fit_event_editor_overlay()
        self.event_input_widget.show()
        self.event_input_widget.raise_()
        self.event_input_widget.focus_entry()

    def focusNextPrevChild(self, forward):
        if self.event_input_widget.isVisible():
            return focus_next_within(self.event_input_widget, forward)
        return super().focusNextPrevChild(forward)

    def _fit_event_editor_overlay(self):
        """Prefer the lower anchor, moving up only when the content needs room."""
        editor = self.event_input_widget
        width = self.width() - 60
        margin = self.EDITOR_OVERLAY_MARGIN_PX
        cap = self.height() - 2 * margin
        editor.constrain_wide_text_box(cap)
        height = min(cap, editor.fitted_height(width))
        x = (self.width() - width) // 2
        y = min(self.EDITOR_PREFERRED_TOP_PX, self.height() - margin - height)
        editor.setGeometry(x, y, width, int(height))

    def _on_edit_requested(self, key: str):
        if key not in self.user_events or self.event_input_widget.isVisible():
            return
        # Only a keyboard open owes the row its focus back: the pointer is
        # still where the user left it, so a pointer close settles on the
        # window's own seat instead of arming a control offscreen.
        self._edit_return_focus = next(
            ((key, index) for index, row in enumerate(self._rows)
             if row.key == key and row.edit_button._keyboard_focused
             and row.edit_button.hasFocus()), None)
        self._return_focus_widget = None
        self._editing_key = key
        self._edit_initial = None
        entry = self.user_events[key]
        recurrence = entry.get("recurrence", RECURRENCE_NONE)
        # The event's own anchor: one-time events keep their full date;
        # recurring ones open on their next occurrence (today or later), so
        # switching them to one-time lands on a sensible, already-visible
        # date. It is the editor's hint occurrence too, and the late-reminder
        # gate's baseline needs it before the load settles.
        today = jdatetime.date.today()
        if recurrence == RECURRENCE_NONE:
            parsed = parse_event_key(key)
            if parsed is not None:
                year, month, day = parsed
                try:
                    initial = jdatetime.date(year, month, day)
                except ValueError:
                    # A stored key that no longer forms a valid date (calendar
                    # data changed) - clamp instead of crashing the editor.
                    safe_day = min(day, days_in_jalali_month(year, month))
                    initial = jdatetime.date(year, month, safe_day)
            else:
                initial = today
        else:
            initial = next_occurrence_jdate(key) or today
        self.event_input_widget.set_title("ویرایش رویداد")
        # Edit mode: the event's own reminder (or none) is the truth - no
        # last-used prefill can surprise a pre-checked checkbox onto an event
        # that never had one.
        self.event_input_widget.set_data(
            entry.get("text", ""), recurrence,
            entry.get("remove_after_finish", False),
            reminder=entry.get(REMINDER_FIELD), anchor=initial)
        # The date selector is visible in edit mode too, prefilled with the
        # event's own anchor.
        self.event_input_widget.set_date_selector_visible(True, initial)
        self._edit_initial = (initial, recurrence)
        self._show_event_input_overlay()

    def _on_edit_saved(self, text: str, recurrence: str, remove_after_finish: bool,
                       reminder: Optional[dict]):
        editing_key = self._editing_key
        picked_date = self.event_input_widget.event_date()
        if recurrence != RECURRENCE_NONE:
            remove_after_finish = False

        # Snapshot for the guard below: the replace ask runs a nested event loop
        # over a store the rest of the app shares.
        store_at_ask = dict(self.user_events)
        collisions = []
        if editing_key is None:
            if picked_date is None:
                return
            # The store owns the verdict on which key this add lands on, exactly
            # as EventService.add() does: an event of ANOTHER recurrence on the
            # same visible date is a different logical event and stays where it
            # is. Only landing on the key that is already there is a duplicate,
            # and that still asks first.
            new_key = self.event_store.target_key(picked_date, recurrence)
            if new_key in self.user_events:
                if not self._confirm_replace([new_key]):
                    return
                collisions = [new_key]
        else:
            if editing_key not in self.user_events:
                return
            # The date selector is visible while editing, so its picked date
            # (prefilled with the old anchor) decides the new store key -
            # that is how the event's date gets changed from the manager.
            # make_event_key drops the dimensions a recurring key ignores
            # (year for yearly, year+month for monthly), matching the
            # greyed-out fields in the editor.
            if picked_date is None:
                picked_date = next_occurrence_jdate(editing_key) or jdatetime.date.today()
            if self._edit_initial == (picked_date, recurrence):
                # Date and recurrence are both untouched. The selector may be
                # showing a clamped occurrence (day 31 of a 30-day month, 30
                # Esfand of a non-leap year), so re-deriving the key here would
                # silently move the anchor the user never meant to move.
                new_key = editing_key
            else:
                new_key = make_event_key(picked_date, recurrence)
            # Moving onto a date that already holds another event replaces it; ask.
            if new_key != editing_key:
                collisions = self._colliding_keys(new_key, exclude=editing_key)
                if collisions and not self._confirm_replace(collisions):
                    return

        # The confirmation above waited inside a nested event loop, and the
        # store is shared: the background expiry pass can delete an event while
        # the dialog is up. ``collisions``, ``editing_key`` and ``new_key`` all
        # describe the snapshot the user was shown, so acting on them now would
        # replace or drop an event that changed under the dialog. The save bails
        # and the editor stays up, so the next press works from the live store.
        if ask_is_stale(self.user_events, store_at_ask):
            logger.info("Event store changed while the replace confirmation was open; "
                        "not saving the edit.")
            return

        return_focus, return_widget = self._take_return_focus()
        self._hide_event_input_widget(restore_focus=False)
        replace_keys = list(collisions)
        if editing_key is not None and new_key != editing_key:
            replace_keys.append(editing_key)
        entry = {"text": text, "recurrence": recurrence, "remove_after_finish": remove_after_finish}
        # The editor already saved a canonical dict; the one normalizer still
        # guards this direct path so a junk reminder can never reach the store
        # around the service's own normalize.
        normalized = normalize_reminder(reminder)
        if normalized is not None:
            entry[REMINDER_FIELD] = normalized
        # Through the service: one transactional save, so a failed save rolls the
        # store back here too. Writing the store dict directly would keep the
        # mutated state that never reached the disk.
        if self.event_store.upsert(new_key, entry, replace_keys=replace_keys):
            action = "added" if editing_key is None else "updated"
            logger.info(f"Event {new_key!r} {action} via the event manager.")
            if normalized is not None:
                self.controller.note_reminder_prefill(normalized)
            self.events_changed.emit()
            if return_focus:
                # A save that re-keys the event still lands on the same row.
                return_focus = (new_key, return_focus[1])
        self._restore_edit_focus(return_focus, return_widget)

    def _colliding_keys(self, new_key: str, exclude: Optional[str] = None) -> list:
        """Stored keys other than ``exclude`` that show on a date ``new_key`` shows on."""
        return [key for key in self.user_events
                if key != exclude and keys_share_visible_date(new_key, key)]

    def _confirm_replace(self, keys: list) -> bool:
        """Adding onto a date that already holds events replaces them; ask first.

        The save removes EVERY key the answer covers, so the ask has to name
        all of them: a dialog that previewed one event while the save deleted
        two would replace an event the user never saw.
        """
        texts = [str(self.user_events[key].get("text", "")) for key in keys]
        if len(keys) == 1:
            message = "برای این تاریخ از قبل رویدادی ثبت شده است؛ جایگزین شود؟"
        else:
            message = f"برای این تاریخ از قبل {len(keys)} رویداد ثبت شده است؛ همه جایگزین شوند؟"
        return ConfirmDialog.ask(
            self, "رویداد تکراری", message, detail="\n".join(texts),
            confirm_text="جایگزینی", cancel_text="انصراف", danger=False)

    def _take_return_focus(self):
        """Take what the close owes the keyboard, clearing the slots."""
        target = self._edit_return_focus
        widget = self._return_focus_widget
        self._edit_return_focus = None
        self._return_focus_widget = None
        return target, widget

    def _hide_event_input_widget(self, restore_focus=True):
        target, widget = self._take_return_focus()
        self._editing_key = None
        self._edit_initial = None
        self.event_input_widget.hide()
        self.overlay_blocker.hide()
        if restore_focus:
            self._restore_edit_focus(target, widget)

    def _restore_edit_focus(self, target, widget=None):
        """Hand the keyboard back where a closed editor found it.

        A keyboard open owes its control the ring back - the rebuilt row it
        came from, or the «افزودن رویداد» button a keyboard add started at.
        A pointer open owes nothing: it settles on the window's own seat, the
        state the manager opens in, so nothing is ringed and no control sits
        armed to reopen the editor from a stray Return. Qt's own move when the
        focused child hides walks the tab chain with a Tab reason, which
        painted the add button's ring after a mouse-only close.

        Re-setting an ALREADY focused widget changes nothing, so the restore
        clears first: the focus-in that follows is a real one and carries the
        reason above.
        """
        if not self.isVisible():
            return
        focus = self
        reason = Qt.FocusReason.OtherFocusReason
        if target and self._rows:
            key, index = target
            row = next((row for row in self._rows if row.key == key),
                       self._rows[min(index, len(self._rows) - 1)])
            self.scroll_area.ensureWidgetVisible(row)
            focus = row.edit_button
            reason = Qt.FocusReason.ShortcutFocusReason
        elif widget is not None and self._widget_can_take_focus(widget):
            focus = widget
            reason = Qt.FocusReason.ShortcutFocusReason
        focus.clearFocus()
        focus.setFocus(reason)

    @staticmethod
    def _widget_can_take_focus(widget) -> bool:
        try:
            return (widget.isVisible() and widget.isEnabled()
                    and widget.focusPolicy() != Qt.FocusPolicy.NoFocus)
        except RuntimeError:  # a rebuilt list may have deleted the button
            return False

    def _on_import(self):
        if self._import_events_from_dialog(parent=self):
            self.events_changed.emit()

    def _on_export(self):
        self._export_events_to_dialog(parent=self)

    def _import_events_from_dialog(self, parent=None) -> bool:
        """Import flow behind the manager's «وارد کردن» button; returns True when events changed.

        The import is reconciled against the store by *visible date* before
        anything is applied. When it would replace existing events (exact-key
        overwrites, or same-date collisions across recurrence forms - e.g. an
        imported yearly «0000-08-01» taking over a stored one-time
        «1405-08-01»), a themed confirm lists the count first. Entries the
        store already holds identically (same key, same content) count as
        skips, not replacements: they never reach the confirmation. A
        reminder a surviving entry carried malformed is dropped by the
        normalizer and counted into the summary.

        The whole new state (merge + replaced-event removal + expiry cleanup) is
        computed in memory and saved EXACTLY ONCE, so a failed save can never
        leave a half-imported file on disk.
        """
        path, _ = QFileDialog.getOpenFileName(parent, "وارد کردن رویدادها", "", "JSON (*.json)")
        if not path:
            return False
        result = import_events_from_file(path)
        if result is None:
            ConfirmDialog.notify(parent, "وارد کردن رویدادها",
                                 "خواندن فایل رویدادها ناموفق بود.",
                                 danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION)
            return False
        imported, skipped, dropped = result
        plan = self.event_store.plan_import(imported)
        if plan.replaced_existing:
            detail = self._import_collision_detail(plan)
            count = to_persian_digits(len(plan.replaced_existing))
            confirmed = ConfirmDialog.ask(
                parent, "وارد کردن رویدادها",
                f"این فایل {count} رویداد موجود را جایگزین می‌کند.",
                detail=detail, confirm_text="جایگزینی", cancel_text="انصراف",
                danger=True, glyph=APP_CONFIG.FAS.FA_DOWNLOAD)
            if not confirmed:
                logger.info("Import canceled at the collision confirmation.")
                return False
        if not self.event_store.apply_import(plan):
            # The themed failure notice fires via the service's on_save_error;
            # in-memory state was rolled back to the pre-import store.
            return False
        if plan.internal_replaced:
            logger.info(f"Import folded {plan.internal_replaced} same-date duplicate "
                        f"entr{'y' if plan.internal_replaced == 1 else 'ies'} from the file (later entry won).")
        summary = f"{to_persian_digits(len(plan.applied))} رویداد وارد شد."
        if plan.replaced_existing:
            summary += f"\n{to_persian_digits(len(plan.replaced_existing))} رویداد جایگزین شد."
        if plan.unchanged:
            summary += f"\n{to_persian_digits(len(plan.unchanged))} مورد تکراری نادیده گرفته شد."
        if skipped:
            summary += f"\n{to_persian_digits(skipped)} ورودی نامعتبر نادیده گرفته شد."
        if dropped:
            summary += f"\n{to_persian_digits(dropped)} یادآوری نامعتبر نادیده گرفته شد."
        ConfirmDialog.notify(parent, "وارد کردن رویدادها", summary,
                             glyph=APP_CONFIG.FAS.FA_DOWNLOAD)
        return True

    @staticmethod
    def _import_collision_detail(plan) -> str:
        """Preview of the existing events the import would replace.

        Text-only lines (the same style the delete confirmation uses), capped so
        a bulk import cannot build an endless dialog.
        """
        lines = []
        for _key, entry in list(plan.replaced_existing.items())[:6]:
            text = str(entry.get("text", ""))
            preview = truncate_preview(text)
            lines.append(preview)
        remaining = len(plan.replaced_existing) - len(lines)
        if remaining > 0:
            lines.append(f"… و {to_persian_digits(remaining)} مورد دیگر")
        return "\n".join(lines)

    def _export_events_to_dialog(self, parent=None) -> bool:
        """Export flow behind the manager's «خروجی گرفتن» button; returns True on success."""
        if not self.user_events:
            ConfirmDialog.notify(parent, "خروجی گرفتن از رویدادها",
                                 "هیچ رویدادی برای خروجی گرفتن وجود ندارد.",
                                 glyph=APP_CONFIG.FAS.FA_UPLOAD)
            return False
        default_name = f"ShamsiTrayEvents-{jdatetime.date.today().strftime('%Y-%m-%d')}.json"
        path, _ = QFileDialog.getSaveFileName(parent, "خروجی گرفتن از رویدادها", default_name, "JSON (*.json)")
        if not path:
            return False
        if export_events_to_file(self.user_events, Path(path)):
            logger.info(f"Exported {len(self.user_events)} user events to {path}")
            ConfirmDialog.notify(parent, "خروجی گرفتن از رویدادها",
                                 "رویدادها با موفقیت خروجی گرفته شدند.",
                                 glyph=APP_CONFIG.FAS.FA_UPLOAD)
            return True
        ConfirmDialog.notify(parent, "خروجی گرفتن از رویدادها",
                             "خروجی گرفتن از رویدادها ناموفق بود.",
                             danger=True, glyph=APP_CONFIG.FAS.FA_CIRCLE_EXCLAMATION)
        return False

    # --- styling ---

    def _restyle_dynamic_children(self):
        palette = APP_CONFIG.get_current_palette()
        for row in self.list_container.findChildren(EventRow):
            row.update_styles()
        self.empty_label.setStyleSheet(
            f"color: {palette['GREY_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: 15px; font-weight: bold; background: transparent;")

    def update_styles(self):
        palette = APP_CONFIG.get_current_palette()
        self.title_bar.update_styles()
        self.count_label.setStyleSheet(
            f"color: {palette['GREY_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: 13px; font-weight: bold; background: transparent; border: none;")
        self.add_button.setStyleSheet(accent_button_stylesheet(palette, padding="6px 14px"))
        self.search_input.setStyleSheet(line_edit_stylesheet(palette))
        self.search_input.setFixedHeight(38)
        combo_style = combo_stylesheet(palette, padding="4px 8px", center_text=True)
        for combo in (self.month_combo, self.type_combo):
            combo.setStyleSheet(combo_style)
            combo.setFixedHeight(38)
            # Width must be measured against the QSS font, not the default
            # widget font, or «همه ماه‌ها» / «همه انواع» end up elided.
            fit_combo_width(combo)
            set_popup_pixel_scroll(combo)
        self.past_checkbox.update_visuals()
        # Import/export are ordinary actions, not destructive ones: the neutral
        # outline style keeps red reserved for delete/cancel (bad UX to imply
        # "look at me" on export with a warning colour).
        ghost_style = ghost_button_stylesheet(palette)
        self.import_button.setStyleSheet(ghost_style)
        self.export_button.setStyleSheet(ghost_style)
        # Opaque in the window's own fill (see the viewer's scroll area): a
        # transparent viewport redraws the translucent glass under every
        # scrolled row and the motion ghosts.
        self.scroll_area.setStyleSheet(
            f"QScrollArea {{ background: {palette['BACKGROUND_COLOR']}; }}"
            + scrollbar_stylesheet(palette,
                                   bottom_margin=SCROLL_BOTTOM_PAD_PX))
        self.list_container.setStyleSheet("background: transparent;")
        self._restyle_dynamic_children()
        self.event_input_widget.update_styles()
