"""
Event Input Widget
------------------

This module provides `EventInputWidget`, an overlay panel used within the
calendar window and the event manager for adding or editing user events.
It includes a text area, a recurrence selector (one-time / monthly / yearly),
an auto-delete checkbox for one-time events, an optional per-event reminder
(«یادآوری»: one row of lead chips - preset leads plus a «…» chip whose
stepper covers any lead the presets do not - one ``HH:MM`` time field with
meaning-caption presets, an optional «هر روز» daily chain row, and a live
«یادآوری» summary of when the reminder will actually fire), plus
save/cancel buttons.

The two hosts give the editor two shapes: the event manager's wide editor
puts one shared label column («تاریخ» / «تکرار:» / «یادآوری») beside its
rows and the shared reminder panel in the control column, while the
calendar's compact card — which lives inside the popup's own fixed
footprint — folds everything above the buttons into two stack pages and
opens the reminder panel through a summary pill on an in-card sub-page.
The card's height follows state (the checkbox and the two pages) with the
top edge anchored, so only the bottom edge ever moves.

The event's date is picked through `DateSelectorRow`, the shared
year/month/day row the module owns: the event manager's «افزودن رویداد»
flow shows it (where the event date is not inherited from a clicked
calendar cell) and so does its edit flow, prefilled with the event's real
anchor date. It is hidden for the calendar so that flow behaves exactly
as before. The year is a text input (Persian or Latin digits) rather than
a bounded dropdown, so the flow keeps working no matter how far ahead the
user plans.

The module also owns the shared recurrence wording: ``recurrence_label`` and
the ``delete_confirmation_message`` built from it, which the calendar's
date-level card and the event manager's per-row dialog both ask.
"""
import datetime
import jdatetime
import unicodedata
from typing import Callable, Iterable, Optional

from PySide6.QtCore import QEvent, QSize, Qt, Signal, QRegularExpression, QTimer
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QKeyEvent, QKeySequence,
                           QPainter, QRegularExpressionValidator, QTextOption)
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QScrollArea,
                               QStackedWidget, QStyle, QTextEdit, QVBoxLayout,
                               QWidget)

from config import APP_CONFIG
from core.reminder_engine import (chain_last_fire_at, daily_chain_span,
                                  fire_minute_passed, minute_floor,
                                  next_future_fire_at, reminder_fire_at)
from utils.date_utils import (days_in_gregorian_month, days_in_jalali_month,
                              format_jalali_day_month, format_jalali_long,
                              from_persian_digits, to_persian_digits,
                              year_range_hint)
from utils.display_text import LRM, direction_mark
from utils.event_io import (RECURRENCE_MONTHLY, RECURRENCE_NONE, RECURRENCE_YEARLY,
                            REMINDER_DAILY_FIELD, REMINDER_MAX_DAYS_BEFORE,
                            make_event_key, normalize_reminder,
                            recurrence_of_key)
from utils.ui_helpers import (DigitsFirstCombo, FittingCombo, KEYBOARD_FOCUS_PROPERTY,
                              KeyboardFocusRingMixin,
                              YearRangeValidationMixin,
                              accent_button_stylesheet, center_combo_items,
                              combo_stylesheet, danger_button_stylesheet,
                              error_color, fit_combo_width,
                              keyboard_focus_ring_css,
                              palette_on_accent_text, set_popup_pixel_scroll)
from .arrow_navigation import ArrowRow, install_arrow_rows
from .checkbox import CustomCheckbox
# The reminder panel and its wording: the panel owns the block's rows
# (lead chips, clock field, presets, daily row, summary) and this module
# re-exports the wording owners - the manager's import path (and every
# test's) keeps working.
from .reminder_controls import (LEAD_CAP_ALL, LEAD_PRESETS, REMINDER_DAILY_TEXT,
                                REMINDER_SUMMARY_PREFIX, ReminderPanel,
                                SECTION_GAP_PX, reminder_summary_short_text,
                                reminder_summary_text)
# A pure re-export: the manager's rows word their leads through this name.
from .reminder_controls import reminder_lead_label  # noqa: F401

# Combo index <-> recurrence mode mapping (kept explicit for signal safety).
_RECURRENCE_VALUES = (RECURRENCE_NONE, RECURRENCE_MONTHLY, RECURRENCE_YEARLY)
_RECURRENCE_LABELS = ("بدون تکرار", "ماهانه", "سالانه")

# One-time events are only useful inside the range the calendar UI can reach
# (the go-to-date popup allows the same span, read from APP_CONFIG like this
# module), so the typed year is bounded to that range instead of accepting
# unreachable outliers like 3213.
MIN_EVENT_YEAR = APP_CONFIG.SUPPORTED_MIN_YEAR
MAX_EVENT_YEAR = APP_CONFIG.SUPPORTED_MAX_YEAR
# The wide editor's form grid: the «تاریخ»/«تکرار:» captions share one
# measured column, and every field starts the same distance past it, so the
# date row's three fields and the combo line up on one edge. The two captions
# carry no colon of their own - the gap is the separator, and each control
# sits one full advance past its caption - while «تکرار:» keeps the one the
# compact card's own row already spells. The toggles are not part of that
# column: a checkbox carries its own caption (see the reminder gate below).
LABEL_CONTROL_GAP_PX = 12
# The chip flow's reference width before the editor has one: the compact
# card's own content width (the 305px popup card less its 2×12 margins).
# Every fitted_height call re-settles at the real width; this only answers
# the constructor's first measurement.
_STACK_WIDTH_FALLBACK_PX = 241
# The editor hint for a reminder whose fire time is already behind the
# clock: it says only that the time passed, never that anything fired.
REMINDER_PAST_HINT = "زمان یادآوری گذشته است."
# Shown next to the year field whenever the typed year leaves that range:
# the red border says "wrong", this label says what "right" is (one shared
# template lives in date_utils so the surfaces cannot drift apart).
YEAR_RANGE_HINT = year_range_hint(MIN_EVENT_YEAR, MAX_EVENT_YEAR)
# The reader's name of the controls that have no visible caption of their
# own: a screen reader announces a text box's or a combo's VALUE, never its
# purpose, and the placeholder/caption belongs to the layout. One owner per
# control, so the wide manager editor, the compact calendar card and the
# distance window's date rows name the same control the same way.
EVENT_TEXT_ACCESSIBLE_NAME = "متن رویداد"
RECURRENCE_ACCESSIBLE_NAME = "تکرار"
YEAR_ACCESSIBLE_NAME = "سال"
MONTH_ACCESSIBLE_NAME = "ماه"
DAY_ACCESSIBLE_NAME = "روز"
# The card's entry seat (``EventInputWidget.entry_focus``): the editor opens
# with the keyboard here instead of in the text box (the first typed character
# moves it there), and a reader must be able to say where it landed - an
# unnamed focusable pane announces as nothing.
CARD_ACCESSIBLE_NAME = "کارت رویداد"
# Modifiers that usually turn a press into a command rather than text: such
# a key stays the opening seat's own, except the AltGr shape that types a
# character and the standard edit commands forwarded to the text box.
_TEXT_ENTERING_MODIFIERS = (Qt.KeyboardModifier.ControlModifier
                            | Qt.KeyboardModifier.AltModifier
                            | Qt.KeyboardModifier.MetaModifier)
# The standard edit commands the opening seat hands to the text box so
# Ctrl+A / Ctrl+V / Ctrl+Z and friends work before the caret is armed.
_EDIT_COMMANDS = (QKeySequence.StandardKey.Copy,
                  QKeySequence.StandardKey.Cut,
                  QKeySequence.StandardKey.Paste,
                  QKeySequence.StandardKey.Undo,
                  QKeySequence.StandardKey.Redo,
                  QKeySequence.StandardKey.SelectAll,
                  QKeySequence.StandardKey.Delete)
# ``str.isprintable()`` rejects a space and the zero-width joiners a Persian
# event types as text; only these categories are not typed characters.
_NON_TEXT_CATEGORIES = ("Cc", "Cs", "Co", "Cn", "Zl", "Zp")
# The reminder sub-page's own seat, one page in: opening the page lands the
# keyboard here so the first Tab enters the picker at its selection, and a
# reader hears the page rather than an unnamed pane.
REMINDER_PAGE_ACCESSIBLE_NAME = "تنظیم یادآوری"
# A Jalali year starts in the Gregorian year this much later (1405 begins in
# 2026), so the Gregorian row spans the same supported stretch of history.
JALALI_TO_GREGORIAN_YEAR_OFFSET = 621


def _jalali_day_month(jdate) -> str:
    """«۸ دی» - a short date: the long form's own day and month building
    blocks, without the year (the daily summary's chain span)."""
    return format_jalali_day_month(jdate)


def recurrence_label(mode: str) -> str:
    """Persian label for a recurrence mode."""
    return _RECURRENCE_LABELS[_RECURRENCE_VALUES.index(mode)] if mode in _RECURRENCE_VALUES else _RECURRENCE_LABELS[0]


def _join_fa(items: list) -> str:
    """Persian list wording: «الف، ب و ج» (no separator before the last item)."""
    if len(items) <= 1:
        return items[0] if items else ""
    return "، ".join(items[:-1]) + " و " + items[-1]


def delete_confirmation_message(keys: Iterable[str]) -> str:
    """The delete ask for ``keys`` - every key the answer would remove.

    A date-level delete covers every entry sharing that visible date and a
    recurring key covers every occurrence of its series, so the wording cannot
    be read off the single event the card previews: a monthly event would ask
    like a one-off deletion and its other occurrences would go unmentioned.
    Both surfaces ask from the same key model here (beside the recurrence
    labels it reuses), so the calendar's date-level card and the event
    manager's per-row card cannot drift into saying different things.
    """
    keys = list(keys)
    modes = [recurrence_of_key(key) for key in keys]
    if len(modes) <= 1:
        if not modes or modes[0] == RECURRENCE_NONE:
            return "این رویداد حذف شود؟"
        return (f"این رویداد تکرارشونده {recurrence_label(modes[0])} است و تمام "
                "تکرارهای آن حذف خواهند شد. آیا مطمئن هستید؟")
    # Kinds in use, told apart by recurrence: a date holds at most one event per
    # mode, so the list is what the user is about to lose rather than a count
    # they cannot check.
    labels = _join_fa(list(dict.fromkeys(
        recurrence_label(mode) for mode in modes)))
    return (f"این روز {to_persian_digits(len(keys))} رویداد دارد ({labels})؛ "
            "همه حذف میشوند و تکرارهای رویدادهای تکرارشونده هم پاک میشود. "
            "آیا مطمئن هستید؟")


class _RingButton(KeyboardFocusRingMixin, QPushButton):
    """The editor's dialog buttons: the accent/danger recipes' keyboard-only
    focus ring reads this class's focus-reason property, so a click never
    outlines the button."""

    activate_on_return = True

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.activate_on_return and not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class RTLTextEdit(QTextEdit):
    """A QTextEdit with right-to-left layout and placeholder text support."""
    def __init__(self, placeholder_text=""):
        super().__init__()
        self.placeholder_text = placeholder_text
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        # Tab is the keyboard's way out of the card; QTextEdit's default
        # inserts a tab character and traps focus in the box.
        self.setTabChangesFocus(True)

        self.textChanged.connect(self.viewport().update)

    def paintEvent(self, event):
        super().paintEvent(event)
        # QTextEdit does not support placeholders in RTL reliably, so we manually draw it when the document is empty.
        if not self.toPlainText() and self.placeholder_text:
            painter = QPainter(self.viewport())
            painter.setPen(QColor(128, 128, 128))
            rect = self.viewport().rect()
            rect.adjust(5, 5, -5, -5)
            painter.drawText(rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop, self.placeholder_text)

class DateSelectorRow(YearRangeValidationMixin, QWidget):
    """The Jalali year/month/day picking row, as its own widget.

    The build, the day refill and the picked-date reading live here once so
    every surface with a date selector composes the same row - and inherits
    the shared red-border year validation with it. The recurrence answers
    (which dimensions an event's key actually drops) stay with the editor;
    a surface without that layer takes the row exactly as built. When the
    red border should come with its explanation, the caller hands the mixin
    its own hint label through ``set_hint_label``: the editor keeps its
    label as a layout row of its own, and a row-owned placement would
    re-shape that overlay. ``label_text`` relabels the leading caption
    (the distance window splits two rows into «از تاریخ» / «تا تاریخ»).
    """

    changed = Signal()  # any dimension moved; the picked date may differ

    ROW_LABEL = "تاریخ"
    # Geometry of the ``ltr_date_order`` row (the distance window): the
    # caption is fixed and the day field's width is a floor, so the day and
    # month fields share the row's remaining slack in a balanced row.
    LTR_LABEL_WIDTH_PX = 56
    LTR_DAY_WIDTH_PX = 68

    # Field metrics a composing window can tune for its own look. The defaults
    # are the editor's: the converter's 40px field with its 14px regular
    # caption, and a day field narrow enough to read as a day - the month
    # keeps the width its own longest label needs.
    FIELD_HEIGHT_PX = 40
    YEAR_WIDTH_PX = 92
    DAY_WIDTH_PX = 70
    ROW_LABEL_SIZE_PX = 14
    ROW_LABEL_BOLD = False

    # What differs between the Jalali row and its Gregorian subclass; the
    # build, the refill and the reading above these hooks are shared.
    YEAR_MIN = MIN_EVENT_YEAR
    YEAR_MAX = MAX_EVENT_YEAR
    MONTH_NAMES = APP_CONFIG.PERSIAN_MONTHS

    def __init__(self, parent=None, label_text: Optional[str] = None, *,
                 ltr_date_order: bool = False, numbered_months: bool = False,
                 flag_empty_year: bool = False, editor_ltr_order: bool = False):
        super().__init__(parent)
        # ``ltr_date_order`` lays the fields out the way a numeric date reads,
        # year, month, day from the left edge. The default keeps the editor's
        # historical order (the row mirrors under RTL, so adding order is the
        # reverse of what shows). ``editor_ltr_order`` is the wide editor's
        # reading of the same arrangement.
        self.ltr_date_order = ltr_date_order
        # ``numbered_months`` labels the months «۰۶ - شهریور» like the converter
        # and go-to-date do; the default keeps them bare.
        self.numbered_months = numbered_months
        # ``flag_empty_year`` gives an EMPTY year the same red border and hint as
        # a wrong one. The shared mixin treats empty as "not out of range" (a
        # form still being filled in); a surface that measures live answers
        # nothing for an empty year, so it must say why.
        self.flag_empty_year = flag_empty_year
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        row_layout = QHBoxLayout(self)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(6)
        self.row_label = QLabel(self.ROW_LABEL if label_text is None else label_text)
        self.row_label.setObjectName("DateRowLabel")
        row_layout.addWidget(self.row_label)
        # Text input rather than a dropdown: no artificial year cap.
        self.year_input = QLineEdit(self)
        self.year_input.setValidator(QRegularExpressionValidator(QRegularExpression("^[0-9۰-۹٠-٩]{0,4}$")))
        self.year_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.month_combo = (DigitsFirstCombo(self) if numbered_months
                            else FittingCombo(self))
        self.day_combo = FittingCombo(self)
        # A combo and a year field read their VALUE to a reader, never their
        # purpose; the row's own caption names the group, so each field
        # answers for its own dimension.
        self.year_input.setAccessibleName(YEAR_ACCESSIBLE_NAME)
        self.month_combo.setAccessibleName(MONTH_ACCESSIBLE_NAME)
        self.day_combo.setAccessibleName(DAY_ACCESSIBLE_NAME)
        # The fields fill the row: the month takes the spare width (it is the
        # one field whose own label needs room) while the year keeps a year's
        # width and the day a day's. Parked air at the trailing end read as a
        # form that had run out of fields. The distance window's row shares
        # that slack between its two variable fields instead, so its pair
        # reads as one measure.
        if ltr_date_order:
            row_layout.addWidget(self.day_combo, 1)
            row_layout.addWidget(self.month_combo, 1)
            row_layout.addWidget(self.year_input)
        elif editor_ltr_order:
            row_layout.addWidget(self.day_combo, 1)
            row_layout.addWidget(self.month_combo, 1)
            row_layout.addWidget(self.year_input, 1)
        else:
            row_layout.addWidget(self.year_input, 1)
            row_layout.addWidget(self.month_combo, 1)
            row_layout.addWidget(self.day_combo, 1)
        if ltr_date_order or editor_ltr_order:
            QWidget.setTabOrder(self.day_combo, self.month_combo)
            QWidget.setTabOrder(self.month_combo, self.year_input)

        # Only set_date turns the announcement guard off: its field writes
        # are setup, not selections (see set_date).
        self._announce = True
        # Maintenance before announcement: an emit always finds the day combo
        # refilled for the new anchor, so a listener never reads a stale day.
        self.year_input.textChanged.connect(self._on_anchor_changed)
        self.year_input.textChanged.connect(self._update_year_error_state)
        self.month_combo.currentIndexChanged.connect(self._on_anchor_changed)
        self.year_input.textChanged.connect(self._emit_changed)
        self.month_combo.currentIndexChanged.connect(self._emit_changed)
        self.day_combo.currentIndexChanged.connect(self._emit_changed)

    def _emit_changed(self, *_args):
        if self._announce:
            self.changed.emit()

    def set_date(self, anchor) -> None:
        """Show ``anchor`` as one completed selection.

        The intermediate field writes stay silent: the year lands before the
        month and day catch up, so a mid-write emission hands a listener an
        incomplete date and the later writes never announce the finished
        one. ``changed`` fires exactly once here, after the row holds the
        whole anchor.
        """
        self._announce = False
        try:
            self.year_input.setText(self._digits(anchor.year))
            self.month_combo.blockSignals(True)
            self.month_combo.clear()
            for number in range(1, 13):
                self.month_combo.addItem(self._month_label(number), number)
            center_combo_items(self.month_combo)
            # The month items exist only from this refill on (the ctor-time
            # fit in update_styles measures none), so the pill is fitted
            # here; update_styles keeps it fitted on later theme passes.
            fit_combo_width(self.month_combo)
            self._fit_field_widths()
            self.month_combo.setCurrentIndex(anchor.month - 1)
            self.month_combo.blockSignals(False)
            self._repopulate_days(anchor.year, anchor.month, anchor.day)
        finally:
            self._announce = True
        self.changed.emit()

    def _repopulate_days(self, year: int, month: int, keep_day: int):
        """Fill the day combo with valid days for the year/month, clamping ``keep_day``."""
        max_day = self._days_in_month(year, month)
        self.day_combo.blockSignals(True)
        self.day_combo.clear()
        for day in range(1, max_day + 1):
            self.day_combo.addItem(self._digits(day), day)
        center_combo_items(self.day_combo)
        self.day_combo.setCurrentIndex(min(max(keep_day, 1), max_day) - 1)
        self.day_combo.blockSignals(False)

    def _picked_year(self) -> "int | None":
        """The typed year as an int inside the supported range, or None while
        the text is empty/incomplete/out of range."""
        text = self.year_input.text().strip()
        if not text:
            return None
        try:
            year = int(from_persian_digits(text))
        except (ValueError, TypeError):
            return None
        lo, hi = self._year_bounds()
        return year if lo <= year <= hi else None

    def picked(self):
        """The picked date, or None while any dimension is missing or invalid.

        The editor layers its own fallbacks on top (a recurring key drops the
        year, a hidden row means "no picker at all"); a whole-row consumer
        wants the strict answer.
        """
        year, month, day = (self._picked_year(), self.month_combo.currentData(), self.day_combo.currentData())
        if None in (year, month, day):
            return None
        try:
            return self._make_date(year, month, day)
        except ValueError:
            return None

    def set_hint_label(self, label) -> None:
        """Route the mixin's error explanation to a caller-owned label (its
        visibility and text still follow the red border)."""
        self.year_hint_label = label

    # --- YearRangeValidationMixin host hooks ---

    def _year_bounds(self):
        return self.YEAR_MIN, self.YEAR_MAX

    def _year_is_out_of_range(self) -> bool:
        if self.flag_empty_year and not self.year_input.text().strip():
            return True
        return super()._year_is_out_of_range()

    def _year_style_kwargs(self, errored: bool) -> dict:
        return {"padding": "4px 8px", "center_text": True}

    # --- calendar hooks (the Gregorian subclass overrides these) ---

    def _digits(self, value) -> str:
        return to_persian_digits(value)

    def _month_label(self, number: int) -> str:
        name = self.MONTH_NAMES[number - 1]
        if self.numbered_months:
            return f"{self._digits(str(number).zfill(2))} - {name}"
        return name

    def _days_in_month(self, year: int, month: int) -> int:
        return days_in_jalali_month(year, month)

    def _make_date(self, year: int, month: int, day: int):
        return jdatetime.date(year, month, day)

    def _on_anchor_changed(self, *_args):
        year = self._picked_year()
        month = self.month_combo.currentData()
        if year is None or month is None:
            return
        keep_day = self.day_combo.currentData() or 1
        self._repopulate_days(year, month, keep_day)

    def update_styles(self):
        palette = APP_CONFIG.get_current_palette()
        label_weight = "bold" if self.ROW_LABEL_BOLD else "normal"
        self.row_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
            f"font-size: {self.ROW_LABEL_SIZE_PX}px; font-weight: {label_weight}; "
            f"border: none; background: transparent;")
        self.year_input.setFixedHeight(self.FIELD_HEIGHT_PX)
        # The editor's row splits its width between the three fields, so the
        # year keeps a floor rather than a pin; the distance row leaves the
        # year at its own width and flexes the other two instead.
        if self.ltr_date_order:
            self.year_input.setFixedWidth(self.YEAR_WIDTH_PX)
        else:
            self.year_input.setMinimumWidth(self.YEAR_WIDTH_PX)
        # _apply_year_style keeps the red error border when the typed year is
        # out of range, so the shared style goes through it instead of QSS.
        self._apply_year_style()
        for combo in (self.month_combo, self.day_combo):
            combo.setStyleSheet(combo_stylesheet(palette, padding="4px 8px", center_text=True))
            combo.setFixedHeight(self.FIELD_HEIGHT_PX)
            combo.view().setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            center_combo_items(combo)
            set_popup_pixel_scroll(combo)
        fit_combo_width(self.month_combo)
        self._fit_field_widths()
        if self.ltr_date_order:
            self.row_label.setFixedWidth(self.LTR_LABEL_WIDTH_PX)
            # A floor, not a pin: the day field flexes next to the month
            # dropdown, so the row reads balanced - a fixed day beside the
            # month that swallowed all slack left the month's pill twice wide.
            self.day_combo.setMinimumWidth(self.LTR_DAY_WIDTH_PX)

    def _fit_field_widths(self) -> None:
        """Settle the editor row's field widths.

        The three fields split the row's width between them, so none of them
        claims a width of its own: the month's fitted minimum (from
        ``fit_combo_width``) keeps every month label whole, and the year and
        the day keep a floor - four digits' and one day's worth. The row then
        reaches the caption column instead of parking dead air at the far
        end, where a form that had run out of fields used to read. The
        distance row opts out: it pins the year and lets its two variable
        fields share the slack.
        """
        if self.ltr_date_order:
            return
        self.day_combo.setMinimumWidth(self.DAY_WIDTH_PX)


class GregorianDateSelectorRow(DateSelectorRow):
    """The same row for Gregorian dates: English month names, Latin digits,
    Gregorian month lengths, ``datetime.date`` out, and the Gregorian span of
    the app's supported years."""
    YEAR_MIN = MIN_EVENT_YEAR + JALALI_TO_GREGORIAN_YEAR_OFFSET
    YEAR_MAX = MAX_EVENT_YEAR + JALALI_TO_GREGORIAN_YEAR_OFFSET
    MONTH_NAMES = APP_CONFIG.GREGORIAN_MONTHS

    def _digits(self, value) -> str:
        return str(value)

    def _month_label(self, number: int) -> str:
        # A numbered label is «08 - August»; the combos paint it under an RTL
        # base, which would reorder it to «August - 08». A leading left-to-right
        # mark makes the whole label one LTR run, so it reads as written.
        label = super()._month_label(number)
        return LRM + label if self.numbered_months else label

    def _days_in_month(self, year: int, month: int) -> int:
        return days_in_gregorian_month(year, month)

    def _make_date(self, year: int, month: int, day: int):
        return datetime.date(year, month, day)


class _ElidingLabel(QLabel):
    """A single-line label that paints its text elided to the width it got.

    Paint-time elision keeps the layout's arithmetic on the full caption -
    the size hint still answers the whole wording, so the pill row is
    squeezed exactly as it always was - while ``text()`` keeps the full
    string for the tooltip and the accessible name. The ink and the ruler
    are handed in by the styling pass: a label's own font metrics answer
    the app font, not the QSS one (the measured-column lesson), so the
    elision must be measured with the explicit font the QSS spells.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._measure_font = QFont()
        self._ink = QColor(0, 0, 0)

    def set_measure_font(self, font: QFont) -> None:
        self._measure_font = QFont(font)
        self.update()

    def set_ink(self, color) -> None:
        self._ink = QColor(color)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        text = QFontMetrics(self._measure_font).elidedText(
            self.text(), Qt.TextElideMode.ElideRight, self.width())
        painter.setFont(self._measure_font)
        painter.setPen(self._ink)
        # AlignLeft is the reading edge, mirrored the way the RTL row does
        # it - a raw AlignRight would pin the caption to the visual left
        # and strand it at the wrong end of the pill.
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        alignment = QStyle.visualAlignment(self.layoutDirection(),
                                           Qt.AlignmentFlag.AlignLeft)
        # The paragraph base is the mark's, never the first strong
        # character's: a digits-led counter («· ۲۸ روز دیگر») leaves the
        # resolution to the platform otherwise, and the wrong base puts the
        # words before the number and the separator dot at the far end.
        # The mark is zero-width and display-only, so text() and the
        # accessible name stay clean.
        mark = direction_mark(rtl)
        painter.drawText(self.rect(),
                         alignment | Qt.AlignmentFlag.AlignVCenter,
                         mark + text)


class _ReminderPill(KeyboardFocusRingMixin, QFrame):
    """The compact card's reminder summary pill: bell, summary, chevron.

    The pill is the compact editor's door to the reminder sub-page: it
    shows what the reminder currently says («۲ روز قبل، ۰۹:۰۰», owned by
    ``reminder_summary_text``; a daily chain rides the short form a fixed
    width cannot clip) and opens the pickers page on click, in place —
    the card's footprint never moves. A QFrame so the QSS fill and
    hover wash paint like the manager's reminder chip, and children
    (QLabels) pass clicks through to the frame. It carries no tooltip:
    the summary line it sits beside already words the same fact, so a
    hover would only repeat it (the manager's chip, which has no summary
    line, keeps its informative sentence).

    It takes focus: the pill is the only way into the reminder page, so a
    keyboard user must be able to reach it (Space and Enter open it).
    """

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ReminderPill")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(28)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 3, 10, 3)
        layout.setSpacing(6)
        # Bell at the reading edge, summary, then the chevron at the far end:
        # in the RTL row the chevron points the way the sub-page opens
        # (left), and the FA glyphs are private-use characters no bidi
        # mirroring can flip.
        self.bell_label = QLabel(APP_CONFIG.FAS.FA_BELL)
        self.caption_label = _ElidingLabel()
        layout.addWidget(self.bell_label)
        layout.addWidget(self.caption_label)
        layout.addStretch()
        self.chevron_label = QLabel(APP_CONFIG.FAS.FA_CHEVRON_LEFT)
        layout.addWidget(self.chevron_label)

    def set_summary(self, caption: str, full: Optional[str] = None) -> None:
        """Show ``caption`` as the summary and keep ``full`` (the
        summary's own wording, given when the caption is a short form) as
        the accessible name - the hover is deliberately silent."""
        self.caption_label.setText(caption)
        wording = full if full is not None else caption
        self.setAccessibleName(f"یادآوری: {wording}" if wording else "یادآوری")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return,
                           Qt.Key.Key_Enter):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


def _invalidate_layout_tree(layout) -> None:
    """Clear every cached size in ``layout`` and the layouts nested in it.

    ``QWidget.updateGeometry()`` invalidates only the layout the widget's
    parent owns - a section layout nested inside that parent's layout
    (the reminder panel's heading groups) keeps the size it cached from a
    transient state. The picker's stepper row made that visible: opening
    the stepper and stepping to another lead left the section cache at
    the two-row height when the row had settled back to one, and the
    page's minimum hint then carried a blank 30px line under the summary.
    Both measures read through these caches, so the whole tree is cleared
    before either asks."""
    if layout is None:
        return
    layout.invalidate()
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            # ``updateGeometry`` refreshes the widget's cached item hint
            # in its parent layout (Qt's QWidgetItemV2 keeps the hint the
            # widget answered before a child width changed) and clears the
            # widget's own layout; the walk below then covers the layouts
            # nested inside that widget.
            widget.updateGeometry()
            _invalidate_layout_tree(widget.layout())
            continue
        _invalidate_layout_tree(item.layout())


class _PinnedStack(QStackedWidget):
    """The compact card's two pages under one height, settled per state.

    The stacked default answers the current page's own raw hint - but the
    honest answer needs the settle's forcing first (the sub-page's content
    state, the home page's live one), so ``sizeHint`` answers the
    PIN, and the settle pins the current page's settled need (the home
    page follows the reminder checkbox's state, the sub-page holds its
    own content height). The override must sit on the WIDGET: a
    layout subclass's override dispatches on a direct query but the
    parent layout's item cache never re-reads it. The minimum stays the
    stack's natural one, clamped to the pin at most, so a squeeze - an
    overlay capped to a band smaller than the pin - compresses the stack
    and the sub-page's scroll absorbs the difference instead of clipping
    rows.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pinned_height = 0

    def pin_height(self, height: int) -> None:
        self._pinned_height = max(0, int(height))
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        if self._pinned_height:
            hint.setHeight(self._pinned_height)
        return hint

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        if self._pinned_height and hint.height() > 0:
            hint.setHeight(min(hint.height(), self._pinned_height))
        return hint


def _is_altgr_text(modifiers) -> bool:
    """True for the modifier shape an AltGr key delivers.

    Windows reports AltGr as Ctrl+Alt (and X11 can set GroupSwitchModifier);
    those carry a typed character and must not be read as a command."""
    if modifiers & Qt.KeyboardModifier.GroupSwitchModifier:
        return True
    ctrl_alt = (Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.AltModifier)
    return ((modifiers & ctrl_alt) == ctrl_alt
            and not (modifiers & Qt.KeyboardModifier.MetaModifier))


def _is_edit_command(event) -> bool:
    return any(event.matches(command) for command in _EDIT_COMMANDS)


def _is_text_character(event) -> bool:
    text = event.text()
    return bool(text) and all(
        unicodedata.category(ch) not in _NON_TEXT_CATEGORIES for ch in text)


class _EntrySeat(QWidget):
    """The editor's opening seat: focus lands here, and the first typed
    character - or standard edit command - moves the keyboard to the text box.

    The seat keeps the opening state free of an armed caret: an edit opens
    with the event's own text already in the box, and a caret parked at its
    start would let the first keystroke silently rewrite an event the user
    only opened to read. A user who opened the editor to write, though,
    starts writing at once - no Tab and no click on the box first.

    Bare text-entry keys (including spaces, the Persian half-space and
    AltGr-produced characters) travel with their character so the first
    keystroke lands in the box. The standard edit commands (copy, cut, paste,
    undo, redo, select-all, delete) also travel there, so they work before
    the caret is armed. Every other modified key - the window's and editor's
    own shortcuts (Ctrl+W, Ctrl+F, Ctrl+N, Ctrl+G, Ctrl+PgUp/PgDown, ...) -
    and every non-printing key (Tab, the arrows, Esc) stay the seat's own,
    so the walk and the editor's key handling are unchanged.
    """

    def __init__(self, editor: "EventInputWidget"):
        super().__init__(editor)
        self._editor = editor

    def keyPressEvent(self, event):
        if _is_edit_command(event):
            self._type_into_text_box(event)
            return
        if (_is_text_character(event)
                and (not (event.modifiers() & _TEXT_ENTERING_MODIFIERS)
                     or _is_altgr_text(event.modifiers()))):
            self._type_into_text_box(event)
            return
        super().keyPressEvent(event)

    def _type_into_text_box(self, event) -> None:
        box = self._editor.text_edit
        box.setFocus(Qt.FocusReason.OtherFocusReason)
        # A copy: the box owns the press it acts on, and the seat's own is
        # spent the moment the keyboard moved.
        QApplication.sendEvent(box, QKeyEvent(
            QEvent.Type.KeyPress, event.key(), event.modifiers(),
            event.text()))


class EventInputWidget(QWidget):
    """An integrated widget for adding or editing a user event."""
    saved = Signal(str, str, bool, object)  # text, recurrence, remove_after_finish, reminder-or-None
    canceled = Signal()
    # The reminder block's visible shape moved (checkbox toggle, hint line
    # in or out): the hosts re-fit their geometry from the editor's size
    # hint. Fired liberally - a refresh that changed nothing re-fits to the
    # same numbers, which is a no-op.
    reminder_shape_changed = Signal()

    # The compact overlay's rhythm: the ~265px calendar card must hold the
    # same rows as the 520px manager editor but inside the popup's own
    # fixed footprint, so it runs a tighter margin/spacing budget than the
    # wide editor's 15px/10px. The row gap is the panel's own SECTION_GAP_PX
    # - one shared value between all rows on both pages and the manager's
    # reminder block, never two constants that can drift apart.
    COMPACT_MARGINS = (12, 11, 12, 12)
    COMPACT_SPACING = SECTION_GAP_PX
    # The manager's text box is capped at four lines; its floor yields when
    # the tallest reminder state needs the space (constrain_wide_text_box).
    WIDE_TEXT_MIN_LINES = 4
    # The text box's one height: the compact card is a constant size across
    # the checkbox states and the two stack pages, so the box is pinned
    # instead of capped. The floor above stays the shared squeeze guard.
    COMPACT_TEXT_MAX_HEIGHT_PX = 73

    def __init__(self, parent=None, reminder_prefill: Optional[Callable[[], Optional[dict]]] = None,
                 reminder_single_line: bool = False):
        """``reminder_prefill`` is a provider returning the last saved
        reminder (canonical dict or None), read fresh at each add-editor
        open; both hosts hand the controller's settings-backed reader in.

        ``reminder_single_line`` lays the reminder controls on labeled rows
        (the shared «تاریخ»/«تکرار:»/«یادآوری» label column) - the wide
        manager editor. The default folds everything above the buttons into
        two stack pages:
        the editor's home page, and a reminder sub-page the summary pill
        opens - the calendar's fixed card cannot hold the pickers inline.
        Each page measures at its own live content state, so the card's
        height follows the reminder state with the top edge anchored."""
        super().__init__(parent)
        self._reminder_single_line = reminder_single_line
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        # The keyboard's seat when the editor opens: focus lands HERE, not in
        # the text box, so nothing starts blinking a caret or reading as the
        # active control - and the first typed character hands the keyboard
        # (with that character) to the box, so opening an editor to write
        # still starts at the first keystroke. Deliberately a seat of its own
        # rather than the card's focus policy: Qt hands focus to the nearest
        # focusable ANCESTOR of whatever is clicked, so a focusable card would
        # pull the caret out of the box on every click that lands on a chip,
        # the pill or a label.
        self.entry_focus = _EntrySeat(self)
        self.entry_focus.setFixedSize(0, 0)
        self.entry_focus.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.entry_focus.setAccessibleName(CARD_ACCESSIBLE_NAME)
        self.entry_focus.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(15, 15, 15, 15)
        main_layout.setSpacing(10)

        # --- widgets both shapes share (placed by the fork below) ---
        self.title_label = QLabel("افزودن/ویرایش رویداد")

        # Optional date selector (event manager "add" flow); hidden by default.
        self.date_row = DateSelectorRow(parent=self, editor_ltr_order=reminder_single_line,
                                        numbered_months=True)
        # The row owns the picked widgets; the editor keeps them under the
        # names its interface has always had, so every reader (tests included)
        # reaches the same widgets it always did.
        self.year_input = self.date_row.year_input
        self.month_combo = self.date_row.month_combo
        self.day_combo = self.date_row.day_combo
        self.date_row.hide()

        # Inline explanation for the red year border: "3213 is invalid" is
        # only useful once the user knows which years are valid.
        self.year_hint_label = QLabel(YEAR_RANGE_HINT)
        self.year_hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.year_hint_label.hide()

        self.text_edit = RTLTextEdit("رویداد خود را وارد کنید")
        self.text_edit.setAccessibleName(EVENT_TEXT_ACCESSIBLE_NAME)
        text_option = QTextOption()
        text_option.setTextDirection(Qt.LayoutDirection.RightToLeft)
        self.text_edit.document().setDefaultTextOption(text_option)
        # The host bounds the wide shape through constrain_wide_text_box(); the
        # compact shape keeps its own fixed height.
        self.text_edit.setMinimumHeight(44)

        recurrence_row = QHBoxLayout()
        recurrence_label_widget = self._make_row_label("تکرار:")
        self._row_labels = [recurrence_label_widget]
        self.recurrence_combo = FittingCombo()
        self.recurrence_combo.setAccessibleName(RECURRENCE_ACCESSIBLE_NAME)
        for label in _RECURRENCE_LABELS:
            self.recurrence_combo.addItem(label)
        center_combo_items(self.recurrence_combo)
        # Modes this widget must not offer; empty until a caller says otherwise.
        self._disabled_recurrences: set[str] = set()
        recurrence_row.addWidget(recurrence_label_widget)
        recurrence_row.addWidget(self.recurrence_combo)
        recurrence_row.addStretch()

        self.remove_after_finish_checkbox = CustomCheckbox("حذف پس از گذشت تاریخ")

        # --- reminder widgets ---
        # The checkbox gates the pickers; an unchecked reminder saves as None
        # and the stored entry omits the field entirely. The pickers live in
        # one shared ReminderPanel (reminder_controls): the «چند روز قبل؟»
        # heading over the lead chips (preset leads plus a «…» chip whose
        # stepper covers any lead the presets do not), the «چه ساعتی؟»
        # heading over the HH:MM field and its meaning presets, the «هر روز»
        # chain row, and the live summary line. The editor's gate lives in
        # _refresh_reminder_gating (the daily row exists only while the lead
        # gives the chain days to repeat over).
        self.reminder_checkbox = CustomCheckbox("یادآوری")
        self.lead_panel = ReminderPanel(wide=reminder_single_line)
        self.lead_picker = self.lead_panel.lead_picker
        self.time_field = self.lead_panel.time_field
        self.time_presets = self.lead_panel.time_presets
        self.daily_row = self.lead_panel.daily_row
        self.daily_checkbox = self.daily_row.checkbox

        # --- shape placement ---
        # The date selector and its hint are direct rows of both shapes
        # (hidden until a flow shows them); the wide editor keeps its
        # historical order from the title down, while the compact card
        # folds everything above the buttons into its two stack pages.
        main_layout.addWidget(self.date_row)
        main_layout.addWidget(self.year_hint_label)
        self.date_row.set_hint_label(self.year_hint_label)
        if reminder_single_line:
            main_layout.insertWidget(0, self.title_label)
            main_layout.addWidget(self.text_edit, 1)
            main_layout.addLayout(recurrence_row)
            # The form's label column: «تاریخ» and «تکرار:» share one
            # measured width, so their right edges align on every raster and
            # every field starts the same beat past it. Box layouts only: a
            # QGridLayout caches every cell's size hint at insertion and
            # never re-asks it, and the panel's rows must follow the
            # controls' live shape.
            label_width = self._label_column_width()
            for label in self._row_labels:
                label.setFixedWidth(label_width)
                # Every caption hugs its own control. The column stays
                # one width (the controls share one edge), but the text is
                # aligned to that column's control side, so each caption's
                # ink sits exactly LABEL_CONTROL_GAP_PX off its control and
                # the shorter one leaves its slack at the reading-start
                # end (trailing alignment = the left edge under RTL).
                label.setAlignment(Qt.AlignmentFlag.AlignTrailing
                                   | Qt.AlignmentFlag.AlignVCenter)
            # The date row's caption stays inside its own row; only its
            # width joins the column.
            self.date_row.row_label.setFixedWidth(label_width)
            self.date_row.row_label.setAlignment(Qt.AlignmentFlag.AlignTrailing
                                                 | Qt.AlignmentFlag.AlignVCenter)
            # The date row spaces its fields at the same beat as the rows
            # below it, so the year field starts where every control does.
            self.date_row.layout().setSpacing(LABEL_CONTROL_GAP_PX)
            recurrence_row.setSpacing(LABEL_CONTROL_GAP_PX)
            # The two toggles are one control in this shape: caption and box
            # inside the widget, ink on the editor's content edge, the way
            # the compact card reads both of them. Only the field rows are
            # captioned in the column above - a checkbox that names itself
            # needs no column, and splitting the two kinds of gate across two
            # layouts made the same control look like two.
            main_layout.addWidget(self.remove_after_finish_checkbox)
            reminder_block = QVBoxLayout()
            reminder_block.setContentsMargins(0, 0, 0, 0)
            # The «یادآوری» row and the panel under it separate at the one
            # shared reminder gap - the compact pages' COMPACT_SPACING.
            reminder_block.setSpacing(SECTION_GAP_PX)
            reminder_block.addWidget(self.reminder_checkbox)
            # The panel is a bare block like the toggles: it rides the same
            # content edge.
            reminder_block.addWidget(self.lead_panel)
            main_layout.addLayout(reminder_block)
            self._reminder_stack: Optional[QStackedWidget] = None
            # The wide editor's summary IS the panel's own label; the
            # compact shape keeps a home-page copy and aliases the panel's
            # under the sub-page's name.
            self.reminder_hint_label = self.lead_panel.summary_label
            self._subpage_summary_label: Optional[QLabel] = None
        else:
            self._build_compact_pages(main_layout, recurrence_row)
            main_layout.setContentsMargins(*self.COMPACT_MARGINS)
            main_layout.setSpacing(self.COMPACT_SPACING)
            # The resting text box stays capped at its own limit: the
            # card's height follows state, the text's does not.
            self.text_edit.setFixedHeight(self.COMPACT_TEXT_MAX_HEIGHT_PX)
        self._row_labels = tuple(self._row_labels)
        self._hint_anchor: Optional[jdatetime.date] = None
        # The reminder sub-page's entry snapshot (lead, clock, daily):
        # «بازگشت» and Esc restore it, «تأیید» replaces it with the picks.
        self._reminder_page_snapshot: Optional[tuple] = None
        # The past-date gate: while a one-time date sits behind today the
        # reminder box is off and disabled, and this snapshot holds what the
        # user had chosen so a move back to a live day restores it exactly
        # (the daily row's remembered-intent precedent). The busy flag keeps
        # the gate's own checkbox writes from re-entering it through the
        # hint refresh they trigger.
        self._past_gate_active = False
        self._past_gate_busy = False
        self._past_gate_snapshot: Optional[bool] = None
        # The auto-delete box's ONE remembered intent, shared by the two
        # gates that can take the tick down - the recurrence flip and the
        # past-date verdict. The box shows it only where it can act; the
        # busy flag keeps the gates' own writes from overwriting it.
        self._auto_delete_intent = False
        self._auto_delete_busy = False
        self._reminder_prefill = reminder_prefill
        # The add flow's inherited prefill: alive while the pickers still hold
        # exactly what the last save left, dead once the user picks a value of
        # their own or a dead end dissolves it. ``_living_pair`` is the pair
        # itself - the checkbox stays unticked until the user ticks it, so
        # the visible ``reminder()`` is None while the pair is still living.
        self._living_prefill = False
        self._living_pair: Optional[dict] = None
        # The reminder verdicts' clock seam: a host or a test can inject a
        # fixed minute, while the default resolves the module's ``datetime``
        # at call time so a frozen module clock reaches it too.
        self._now: Callable[[], datetime.datetime] = (
            lambda: datetime.datetime.now())
        # The late-reminder gate's baseline: the (shown date, recurrence,
        # reminder) triple this load opened with. A spent reminder only
        # blocks when the user changed one of the three; the event's own
        # late reminder must still save, since its text may be the whole
        # edit. An add flow has no baseline - every pick is new intent.
        self._reminder_baseline: Optional[tuple] = None
        # The summary line's verdict: the past-time wording paints the
        # error red, every live wording paints the primary text color -
        # tracked so a re-wording that flips the verdict re-themes the
        # line exactly once, and a refresh that does not touch the style
        # at all.
        self._summary_errored = False
        # The wide editor's last LIVE summary wording. A torn clock is
        # no reminder value (``reminder()`` answers None), but hiding the
        # line mid-typing would collapse its row and grow the text box
        # under the user's hands - the wide shape keeps the last wording
        # standing in the reserved one-line slot instead.
        self._last_summary_text: Optional[str] = None
        # The compact stack's last settled width: the settle re-runs before
        # every host measurement and this remembers the real one between
        # them (the ctor's first run has no width to ask).
        self._stack_width = 0
        # The summary boxes' measuring twin - a throwaway label holding the
        # summary's QSS face as an explicit QFont (an unpolished widget
        # answers no stylesheet font), used to measure a wording's wrap
        # without touching the pinned copies.
        self._summary_measure: Optional[QLabel] = None

        button_layout = QHBoxLayout()
        self.save_button = _RingButton("ذخیره")
        self.cancel_button = _RingButton("لغو")
        button_layout.addWidget(self.save_button)
        button_layout.addWidget(self.cancel_button)
        main_layout.addLayout(button_layout)

        self.save_button.clicked.connect(self._on_save_button)
        self.cancel_button.clicked.connect(self._on_cancel_button)
        self.recurrence_combo.currentIndexChanged.connect(self._on_recurrence_changed)
        self.text_edit.textChanged.connect(self._update_save_button_state)
        self.reminder_checkbox.toggled.connect(self._on_reminder_toggled)
        # The auto-delete box's one remembered intent: a tick the gates take
        # down (a recurrence flip, a dead date) comes back with the box.
        self.remove_after_finish_checkbox.toggled.connect(
            self._on_auto_delete_toggled)
        # The hint answers for the picked date and every field the fire-at
        # computation reads, not only on toggle/save. The date row also
        # re-aims the living prefill before the hint reads the new date.
        self.date_row.changed.connect(self._on_date_row_changed)
        # The pickers' changed fires for user actions only - the programmatic
        # writes through set_value/set_time stay silent - so anything arriving
        # here is the user's own pick: it ends the living prefill and the hint
        # re-reads the row either way.
        self.lead_picker.changed.connect(self._on_reminder_changed)
        self.time_field.changed.connect(self._on_reminder_changed)
        # The stepper's visibility flip moves the picker's height (the
        # row shows below the chips now), so it rides the same re-fit
        # hook a shape change does - the wording did not change, only the
        # card's height, and a flip the hosts cannot see would leave the
        # card sized for the closed row.
        self.lead_picker.stepper_mode_changed.connect(
            self._on_lead_stepper_mode)
        # The ceiling verdict has no row of its own: the summary line
        # speaks it, so a clamp mid-typing re-words the card through the
        # picker's flip signal (the box's own border leaves with it).
        self.lead_picker.limit_state_changed.connect(
            self._update_reminder_hint)
        # A quick clock chip writes the field silently (a preset choice is one
        # user act, not a field edit plus a preset edit) and refreshes.
        self.time_presets.chosen.connect(self._on_time_preset_chosen)
        # The daily chain toggle does not move the fire times (the chain is
        # the lead's), but the pill's summary carries it and the gate
        # re-derives with the reminder's shape, so the hint refresh covers
        # both - and like every other panel action it ends a live ceiling
        # notice.
        self.daily_checkbox.toggled.connect(self._on_daily_toggled)
        # The hint re-reads the clock every minute: a reminder picked a minute
        # before its fire time flips to the past wording without a rebuild.
        # A child timer dies with the widget, like every deferral here; its
        # lifetime is the editor's own visibility (see showEvent/hideEvent), so
        # a hidden card never wakes to re-word something nobody reads.
        self._reminder_hint_timer = QTimer(self)
        self._reminder_hint_timer.setInterval(60 * 1000)
        self._reminder_hint_timer.timeout.connect(self._update_reminder_hint)
        # A shape change parked under a held mouse button (see
        # _emit_reminder_shape_changed): the release re-emits one turn later,
        # so the click that caused it has already run.
        self._shape_parked = False
        self._shape_release_timer = QTimer(self)
        self._shape_release_timer.setSingleShot(True)
        self._shape_release_timer.setInterval(0)
        self._shape_release_timer.timeout.connect(self._flush_reminder_shape)

        self.update_styles()
        # The checkbox is off until a flow applies a reminder; the toggle
        # places the pill's visibility (and lands the stack on the home page)
        # before any set_data call reaches _apply_reminder.
        self._on_reminder_toggled()
        self._update_save_button_state()
        self._install_arrow_maps()

    def focus_entry(self) -> None:
        """Hand the keyboard to the card's own seat (see ``entry_focus``)."""
        self.entry_focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def _install_arrow_maps(self) -> None:
        """The editor's declared lines.

        The text box, the recurrence combo and the date row's fields keep
        their own arrow walks, so they are never part of a line. The wide
        editor puts the stepper on the chips' own line (it is inline there)
        and leaves the clock out of every line, so ↑/↓ keep stepping it
        there; the compact sub-page opens the stepper below the chips and
        gives the clock a line of its own, so the walk never skips the
        hour:minute - the two shapes declare different lines for the same
        controls. Rows that are hidden right now (another stack page, a
        closed stepper, a spent chip) drop out of the walk on their own.
        """
        chips = self.lead_picker.arrow_members()
        stepper = self.lead_picker.stepper_arrow_members()
        clock = self.time_field.arrow_members()
        presets = self.time_presets.arrow_members()
        buttons = ArrowRow(self.cancel_button, self.save_button)
        if self._reminder_single_line:
            rows = [
                ArrowRow(self.remove_after_finish_checkbox),
                ArrowRow(self.reminder_checkbox),
                ArrowRow(*stepper, *chips),
                ArrowRow(*presets),
                ArrowRow(self.daily_checkbox),
                buttons,
            ]
        else:
            rows = [
                ArrowRow(self.remove_after_finish_checkbox),
                ArrowRow(self._reminder_pill, self.reminder_checkbox),
                ArrowRow(*chips),
                ArrowRow(*stepper),
                ArrowRow(*clock),
                ArrowRow(*presets),
                ArrowRow(self.daily_checkbox),
                buttons,
            ]
        self._arrow_group = install_arrow_rows(self, rows)

    # --- compact card pages ---------------------------------------------------

    def _build_compact_pages(self, main_layout, recurrence_row):
        """The compact card's two pages inside one constant-height stack.

        The compact card's height follows state: the home page holds
        no empty stretch under a switched-off reminder, and the reminder
        sub-page carries its own content height. The card's top edge
        stays anchored - every re-fit grows or shrinks the bottom edge
        only - so a growing card never re-anchors its rows under the
        cursor. Both pages live in the height-pinned ``_PinnedStack``:
        the home page (title, text, recurrence, the summary pill) and
        the reminder sub-page the pill opens, whose pickers scroll INSIDE
        the page when a font scale outgrows its height - the card itself
        never scrolls. Each page carries its own copy of the live summary
        line, so the verdict reads where the user is standing."""
        self._reminder_pill = _ReminderPill(self)
        self._reminder_pill.clicked.connect(self._open_reminder_page)

        home_page = QWidget(self)
        home_layout = QVBoxLayout(home_page)
        home_layout.setContentsMargins(0, 0, 0, 0)
        home_layout.setSpacing(self.COMPACT_SPACING)
        home_layout.addWidget(self.title_label)
        home_layout.addWidget(self.text_edit)
        home_layout.addLayout(recurrence_row)
        home_layout.addWidget(self.remove_after_finish_checkbox)
        pill_row = QHBoxLayout()
        pill_row.setSpacing(6)
        pill_row.addWidget(self.reminder_checkbox)
        pill_row.addWidget(self._reminder_pill)
        pill_row.addStretch()
        home_layout.addLayout(pill_row)
        # The home page's own copy of the live summary line («یادآوری
        # ۴ مهر ۱۴۰۴، ساعت ۰۹:۰۰», or the past-time verdict): hidden while
        # the reminder is off or its occurrence is behind today - the
        # checkbox is the visible verdict then. Its height is the settle's:
        # the wording's own wrap at the stack width, pinned by
        # ``_pin_summary_boxes`` before every measure, so a one-line
        # summary carries no two-line box's air. No explicit alignment:
        # under the editor's RTL direction an unset alignment anchors the
        # block at the reading edge, while an explicit AlignRight is
        # mirrored onto the visual left (a wrapped second line stranded
        # there). Verified by pixel scan.
        self.reminder_hint_label = QLabel()
        self.reminder_hint_label.setWordWrap(True)
        self.reminder_hint_label.hide()
        home_layout.addWidget(self.reminder_hint_label)
        home_layout.addStretch()

        self._reminder_page = QWidget(self)
        # The page's own entry seat, the card's ``entry_focus`` one page
        # down: opening the page lands the keyboard here, so the first Tab
        # ENTERS the picker at its selection instead of skipping past a
        # control that already held the focus. A seat of its own rather than
        # the page's focus policy - Qt hands a click to the nearest focusable
        # ancestor, and a focusable page would take the caret out of a clock
        # cell from any click that landed on a heading.
        self._reminder_page_focus = QWidget(self._reminder_page)
        self._reminder_page_focus.setFixedSize(0, 0)
        self._reminder_page_focus.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._reminder_page_focus.setAccessibleName(REMINDER_PAGE_ACCESSIBLE_NAME)
        self._reminder_page_focus.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        page_layout = QVBoxLayout(self._reminder_page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(self.COMPACT_SPACING)
        # The whole reminder block rides the shared panel: the «چند روز
        # قبل؟» heading over the lead chips, the «چه ساعتی؟» heading over
        # the field and its presets, the daily row and the summary line.
        # No header row of its own - the panel's section headings already
        # say what the page is, and «بازگشت» lives on the shared bottom
        # button (the cancel button relabels for the page's work).
        page_layout.addWidget(self.lead_panel)
        # The panel's summary line IS this shape's sub-page copy: one
        # refresh apart from the home page's, so the verdict reads where
        # the user is standing. Its height is its live wording's wrap at
        # the stack width (``_pin_summary_boxes``), the same rule the
        # home copy follows: the page's height already follows its row
        # state, and the box follows its wording the same way.
        self._subpage_summary_label = self.lead_panel.summary_label
        self._subpage_summary_label.hide()
        page_layout.addStretch()

        # The sub-page scrolls INSIDE the pinned stack when a font scale
        # outgrows the card. The viewport paints the card's own fill: a
        # transparent one repaints the card behind every scrolled row and
        # the motion ghosts. Vertical only - the page wraps instead of
        # scrolling sideways.
        self._reminder_scroll = QScrollArea(self)
        self._reminder_scroll.setWidgetResizable(True)
        # The page host is a surface, not a control: as a Tab stop it took the
        # click that landed on a chip and answered ↑/↓ by scrolling the page,
        # so the walk read as broken. The keyboard scrolls it through
        # ``reveal_within_scroll_area`` instead, when a walked-to control is
        # out of view.
        self._reminder_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._reminder_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._reminder_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._reminder_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._reminder_scroll.setWidget(self._reminder_page)

        self._reminder_stack = _PinnedStack(self)
        self._reminder_home_page = home_page
        self._reminder_stack.addWidget(home_page)
        self._reminder_stack.addWidget(self._reminder_scroll)
        self._reminder_stack.setCurrentWidget(home_page)
        main_layout.addWidget(self._reminder_stack)
        # The pill is the page's only door, so Tab must reach it from the
        # tick beside it; the chain otherwise follows widget creation order.
        # Both widgets share a window only once the page is in the layout.
        QWidget.setTabOrder(self.reminder_checkbox, self._reminder_pill)

    def _make_row_label(self, text: str) -> QLabel:
        """One label column caption («تاریخ» is the date row's own) of the
        wide editor."""
        label = QLabel(text)
        label.setObjectName("ReminderRowLabel")
        return label

    def _label_column_width(self) -> int:
        """The one width the label column shares - the date row's own
        «تاریخ» and «تکرار:» - from this machine's raster of the wider
        caption in the date row's own caption face.

        A label's size hint measures the app font, not the QSS one, so the
        shared column rides the same measured discipline as the fitted
        combos and the chips. The column is exactly the widest caption's
        advance: padding it pushed even that caption off the 12px beat its
        own control keeps, and the shorter captions already carry their
        slack inside the column."""
        font = QFont(APP_CONFIG.FONT_FAMILY)
        font.setPixelSize(self.date_row.ROW_LABEL_SIZE_PX)
        font.setBold(self.date_row.ROW_LABEL_BOLD)
        metrics = QFontMetrics(font)
        labels = (*self._row_labels, self.date_row.row_label)
        widest = max(metrics.horizontalAdvance(label.text())
                     for label in labels)
        return widest

    def _summary_measure_label(self) -> QLabel:
        """The one measuring twin for the summary boxes (see ``__init__``)."""
        if self._summary_measure is None:
            # Parented and hidden: a parentless twin is a top-level window on
            # its own, so it outlived the editor whenever Python kept the
            # wrapper (one stray label per open). Hidden,
            # because it is a measuring aid, not a surface.
            self._summary_measure = QLabel(self)
            self._summary_measure.setWordWrap(True)
            self._summary_measure.hide()
            font = QFont(APP_CONFIG.FONT_FAMILY)
            font.setPixelSize(12)
            font.setBold(True)
            self._summary_measure.setFont(font)
        return self._summary_measure

    def _summary_wrap_height(self, text: str, width: int) -> int:
        """The height the summary's 12px bold face wraps ``text`` to at
        ``width``.

        Measured on the twin label: the pinned copies answer their own
        fixed height, and a plain QFontMetrics round never reaches the
        one-pixel line-split slack the label's own hint carries."""
        label = self._summary_measure_label()
        label.setFixedWidth(max(1, width))
        label.setText(text)
        return label.sizeHint().height()

    def _summary_line_height(self) -> int:
        """The summary's one-line box height on this machine's raster.

        Measured on the same twin at a width no wording can wrap in, so
        the answer is the pure line - the wide editor's standing slot is
        exactly one line whatever it says."""
        return self._summary_wrap_height(REMINDER_SUMMARY_PREFIX + "۰", 10_000)

    def _pin_summary_boxes(self, width: int) -> None:
        """Pin both compact summary copies' heights at ``width``.

        Each copy holds exactly its live wording's wrap - no air above or
        below a one-line message. The old sub-page rule reserved the worst
        honest wording's height so the daily toggle could not move the box;
        that reserved second line was the loose gap this settle removes. The
        box now follows its wording the way the page already follows its row
        state, and every wording change arrives on the same shape signal the
        hosts re-fit from, so the two never disagree."""
        if self._reminder_stack is None:
            return
        self.reminder_hint_label.setFixedHeight(
            self._summary_wrap_height(self.reminder_hint_label.text(), width))
        sub = self._subpage_summary_label
        if sub is not None:
            sub.setFixedHeight(self._summary_wrap_height(sub.text(), width))

    def _settle_compact_stack_height(self, width: int = 0):
        """Settle the CURRENT page's height at ``width``.

        The old rule pinned both pages to one constant card height; each page
        now follows its own live content. The home page measures
        at its LIVE state - the reminder checkbox is the state (off: the
        checkbox row alone; on: pill + summary line) - so a switched-off
        reminder holds no empty stretch under it, and the sub-page
        measures its own live content the same way - the daily row hidden
        under «همان روز» takes its height with it - so no picker action
        leaves a gap behind a hidden row. Both pages keep
        the top edge anchored (the hosts' fits never re-center); only
        the card's bottom edge moves. A font scale that outgrows a
        page's live content is still the scroll's job. Both pages
        measure with their layout truth: a page's size hint alone
        understates a row holding a fixed-height widget whose natural
        hint is smaller than its pinned one - the layout enforces the
        pinned minimum only at activation - so the minimum hint bounds
        the answer too."""
        if self._reminder_stack is None:
            return
        if width <= 0:
            width = self._stack_width or _STACK_WIDTH_FALLBACK_PX
        self._stack_width = width
        self._pin_summary_boxes(width)
        if self._reminder_stack.currentWidget() is self._reminder_scroll:
            need = self._measure_subpage_height(width)
        else:
            need = self._measure_home_height(width)
        self._reminder_stack.pin_height(need)

    def _measure_home_height(self, width: int) -> int:
        """The home page's height at its live reminder state.

        No forcing: the pill's and the summary line's visibility IS the
        state (set with the checkbox and the hint refresh), and the page
        holds no width-dependent rows - the summary box is pinned to its
        live wording's wrap and the text box to its resting cap, both by
        the settle before this runs. The cache is already fresh: every
        visibility change rides ``updateGeometry()``
        in the toggle and the hint refresh, before any re-fit."""
        page = self._reminder_home_page
        _invalidate_layout_tree(page.layout())
        page.layout().activate()
        return max(page.sizeHint().height(),
                   page.minimumSizeHint().height())

    def _measure_subpage_height(self, width: int) -> int:
        """The sub-page's height at its live content state.

        Like the home page, the measure is the page AS IT IS: the daily
        row hidden under «همان روز» takes its height with it, and the
        page's size follows every picker action the gate moves - no
        worst-honest constant holds a gap where the row used to be. The
        width-dependent rows still need their real numbers first: the
        pickers live on a page that is not current while hidden (the
        stack never sized it, so the chip row still holds its
        constructor width and any relayout would reflow against a stale
        ruler) - one resize puts the picker at the settle's width, the
        width the layout gives the page once shown - and the presets'
        host height IS the flow's wrap here (its own hint answers one
        line). Every cached size under the page is then cleared --
        nested layout caches and each widget's item hint
        (:func:`_invalidate_layout_tree`) -- so the answer is the live
        content, never a transient row an earlier state left behind;
        the minimum hint still bounds it, since a page's item caches
        hold each child's hint at insertion."""
        self.lead_picker.resize(width, self.lead_picker.height())
        presets = self.time_presets
        presets.setFixedHeight(presets.layout().heightForWidth(width))
        for changed in (self.lead_picker, presets, self.lead_panel):
            changed.updateGeometry()
        page = self._reminder_page
        _invalidate_layout_tree(page.layout())
        page.layout().activate()
        return max(page.sizeHint().height(),
                   page.minimumSizeHint().height())

    def _open_reminder_page(self):
        """The pill's click: the sub-page replaces the home page in place.

        The pages no longer share one height: the sub-page settles to its
        own content height and the re-fit that follows grows the card's
        bottom edge to it - the top edge stays anchored. Entry snapshots
        the pickers (lead, clock, daily) for «بازگشت» and Esc to restore,
        and the shared bottom buttons read the page's work - «تأیید»
        commits the picks to the draft, «بازگشت» discards them - so the
        save button obeys the page's own enable rule (the pickers'
        verdict), never the event text's save rule."""
        if self._reminder_stack is not None:
            # The page is a fresh session - a refusal from the last one
            # has no place on the notice line here.
            self.lead_picker.clear_limit_attempt()
            self._reminder_page_snapshot = (
                self.lead_picker.value(), self.time_field.raw_cells(),
                self.daily_checkbox.isChecked())
            self.save_button.setText("تأیید")
            self.cancel_button.setText("بازگشت")
            # The stack page is the scroll area; the page widget rides
            # inside its viewport. The enable rule reads the current page,
            # so the switch comes before the derivation.
            self._reminder_stack.setCurrentWidget(self._reminder_scroll)
            self._update_save_button_state()
            # The page carries its own copy of the summary line, and a
            # notice just released must not be readable on the page the user
            # arrived at - the refresh re-words both copies (and re-fits
            # through the same shape signal the refit below rides).
            self._update_reminder_hint()
            self._refit_after_page_change()
            self._park_focus_in_reminder_page()

    def _park_focus_in_reminder_page(self):
        """Land the keyboard on the page's own seat, not on a control.

        The page is a session of its own, so the keyboard starts on the page
        rather than wherever Qt's focus walk lands when the home page hides -
        that walk can reach the stepper's box inside a closed stepper, leaving
        focus on a control nobody can see, where a typed digit changes a lead
        the user is not looking at. The seat is deliberately not the chip
        carrying the value: a control that already holds the focus is a
        control the first Tab skips, so the user's Tab entered the picker
        after the row instead of at it."""
        self._reminder_page_focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def _close_reminder_page(self):
        if self._reminder_stack is not None:
            # The page's session ends with it; the home page's summary
            # must not name a ceiling of controls it no longer shows.
            self.lead_picker.clear_limit_attempt()
            # «تأیید» may hold focus (a click focuses it), and the home
            # page can disable its save - no event text does. A disabled
            # widget cannot keep focus, so Qt walks the ring to «لغو» with a
            # Tab reason and the next Space cancels the event; the repair
            # re-parks the cursor in the text box the user still has to
            # fill. A mouse «بازگشت» never held the save's focus, so the
            # cancel button keeps the click's own focus there.
            save_had_focus = self.save_button.hasFocus()
            self._drop_pointer_focus(self._reminder_scroll)
            self._reminder_stack.setCurrentWidget(self._reminder_home_page)
            # The buttons return to the event page's work, and the save
            # rule is re-derived from the event state the home page shows.
            self.save_button.setText("ذخیره")
            self.cancel_button.setText("لغو")
            self._update_save_button_state()
            if save_had_focus and not self.save_button.isEnabled():
                self.text_edit.setFocus(Qt.FocusReason.OtherFocusReason)
            self._reminder_page_snapshot = None
            self._refit_after_page_change()

    def _on_save_button(self):
        """The shared save button's fork: on the reminder sub-page it is
        «تأیید» (commit the picks to the draft; the event save is the
        main page's job), on the home page it saves the event."""
        if (self._reminder_stack is not None
                and self._reminder_stack.currentWidget() is self._reminder_scroll):
            self._commit_reminder_page()
        else:
            self._on_save()

    def _on_cancel_button(self):
        """The shared cancel button's fork: «بازگشت» on the sub-page
        (discard the picks), «لغو» on the home page (cancel the event)."""
        if (self._reminder_stack is not None
                and self._reminder_stack.currentWidget() is self._reminder_scroll):
            self._discard_reminder_page()
        else:
            self.canceled.emit()

    def _commit_reminder_page(self):
        """«تأیید»: the picked lead/clock/daily become the draft reminder
        and the editor returns to the event page - the pill and the
        summary line re-read the pickers in the refresh. Nothing here
        saves the event."""
        # A torn clock cannot commit: the checkbox is ticked but the
        # reminder would not canonicalize. Clicking a bottom button moves
        # focus, so the app-level ``focusChanged`` hook heals the cells
        # before this runs - the guard is a surface for the case that
        # slips past it.
        if self.reminder_checkbox.isChecked() and self.reminder() is None:
            self.time_field.focus()
            return
        # The disabled «تأیید» is the visible verdict; a forced click must
        # not commit picks that can never fire.
        if self._late_reminder_blocked():
            return
        self._close_reminder_page()
        self._update_reminder_hint()

    def _discard_reminder_page(self):
        """«بازگشت» (or Esc): the pickers return to the entry snapshot and
        the editor goes back to the event page, so the pill keeps reading
        the values the user last committed."""
        snapshot = self._reminder_page_snapshot
        # Leave the page before restoring the raw clock cells: hiding the
        # sub-page moves focus off any focused cell, and the app-level
        # focusChanged heal would otherwise normalize a restored incomplete
        # clock back to a complete time.
        self._close_reminder_page()
        if snapshot is not None:
            lead, clock_cells, daily = snapshot
            if lead is not None:
                self.lead_picker.set_value(lead)
            if clock_cells is not None:
                self.time_field.restore_raw_cells(clock_cells)
            # The daily flag LAST: its toggled fires a hint refresh, and
            # that refresh must read the restored lead and clock.
            self.daily_checkbox.setChecked(daily)
        self._update_reminder_hint()

    def _refit_after_page_change(self):
        """The host re-fits from the shape signal: the settle inside
        ``fitted_height`` now measures the new current page, and the fit
        moves the card's bottom edge - the same path every toggle rides."""
        self.reminder_shape_changed.emit()

    def keyPressEvent(self, event):
        """Esc and Enter on the reminder sub-page.

        Esc discards the page's picks like «بازگشت» (the entry snapshot is
        restored), and Enter commits them like «تأیید» - the two bottom
        buttons' keyboard twins - and both presses are consumed, so neither
        reaches the popup hosting the editor while that page is up. The
        chips, the clock cells, the presets and the daily switch answer
        Enter themselves first (a key event reaches this handler only when
        the focused control refused it), so Enter still works the control
        under the keyboard. On the home page and in the wide shape Esc is
        the cancel button's twin and Enter is left to the focused control.
        """
        on_sub_page = (self._reminder_stack is not None
                       and self._reminder_stack.currentWidget() is self._reminder_scroll)
        if event.key() == Qt.Key.Key_Escape:
            if on_sub_page:
                self._discard_reminder_page()
            else:
                self.canceled.emit()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and on_sub_page:
            self._commit_reminder_page()
            event.accept()
            return
        super().keyPressEvent(event)

    def _style_compact_chrome(self, palette):
        """The compact card's own chrome: the summary pill, the scrolling
        viewport's opaque fill, then the stack height re-measured for this
        theme's fonts."""
        self._reminder_pill.setStyleSheet(
            f"QFrame#ReminderPill {{ background-color: {palette['INPUT_BG_COLOR']};"
            f" border: 1px solid {palette['CALENDAR_BORDER_COLOR']};"
            " border-radius: 14px; }"
            "QFrame#ReminderPill:hover {"
            f" background-color: {palette['HOVER_BG']};"
            f" border-color: {palette['ACCENT_COLOR']}; }}"
            + keyboard_focus_ring_css("QFrame#ReminderPill", palette,
                                      fill=palette['INPUT_BG_COLOR']))
        self._reminder_pill.bell_label.setStyleSheet(
            f"color: {palette['ACCENT_COLOR']};"
            f" font-family: '{APP_CONFIG.FONT_AWESOME_FAMILY}';"
            " font-size: 12px; background: transparent; border: none;")
        self._reminder_pill.caption_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']};"
            f" font-family: '{APP_CONFIG.FONT_FAMILY}';"
            " font-size: 12px; font-weight: bold;"
            " background: transparent; border: none;")
        # The caption paints itself (elided), so the ink and the ruler ride
        # the same values the QSS spells - a label's own metrics answer the
        # app font, not the QSS one, and the elision needs the real ruler.
        caption_font = QFont(APP_CONFIG.FONT_FAMILY)
        caption_font.setPixelSize(12)
        caption_font.setBold(True)
        self._reminder_pill.caption_label.set_measure_font(caption_font)
        self._reminder_pill.caption_label.set_ink(QColor(palette['TEXT_COLOR']))
        self._reminder_pill.chevron_label.setStyleSheet(
            f"color: {palette['GREY_COLOR']};"
            f" font-family: '{APP_CONFIG.FONT_AWESOME_FAMILY}';"
            " font-size: 12px; background: transparent; border: none;")
        # The sub-page's summary line IS the panel's own label now (aliased
        # in _build_compact_pages), and the section headings live in the
        # panel too - the panel's refresh covers them all.
        self._reminder_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }")
        self._reminder_scroll.viewport().setStyleSheet(
            f"background-color: {palette['BACKGROUND_COLOR']};")
        self.lead_panel.refresh_styles()
        self._settle_compact_stack_height()

    # --- date selector (optional row) ---

    def set_date_selector_visible(self, visible: bool,
                                  initial_date: Optional[jdatetime.date] = None):
        """Show the date picker; reset it to ``initial_date`` (default: today).

        The event manager passes the event's own anchor here so editing an
        existing event opens with its real date instead of today.
        """
        if not visible:
            self.date_row.hide()
            # Editing an existing event drops the picker; a stale red hint from
            # a previous add attempt must not survive into that flow.
            self.date_row._set_year_error(False)
            return
        anchor = initial_date if initial_date is not None else jdatetime.date.today()
        self.date_row.set_date(anchor)
        self.date_row.show()
        # The `changed` that set_date just fired ran while the row was still
        # hidden (so the hint read the anchor, not the picked date); one
        # explicit advance-then-refresh after show() settles the state the
        # manager's flows open with.
        self._on_date_row_changed()

    def event_date(self):
        """The picked jdatetime.date, or None when the selector is hidden or
        the date is incomplete (missing/out-of-range year for one-time events).

        For monthly/yearly events the typed year is dropped when the store key
        is built, so an unusable year (greyed-out field, leftover out-of-range
        text) falls back to today for anchoring - month/day stay as picked.

        Uses ``isHidden()`` (the widget's own state) rather than ``isVisible()``:
        while the overlay parent is still hidden, ``isVisible()`` would always
        be False and the picker would look unset.
        """
        if self.date_row.isHidden():
            return None
        year, month, day = (self.date_row._picked_year(), self.month_combo.currentData(), self.day_combo.currentData())
        if year is None and self.recurrence() != RECURRENCE_NONE:
            year = jdatetime.date.today().year  # dropped by make_event_key anyway
        if None in (year, month, day):
            return None
        try:
            return jdatetime.date(year, month, day)
        except ValueError:
            return None

    def set_title(self, title: str):
        """Override the panel caption (e.g. «افزودن رویداد جدید» in add mode)."""
        self.title_label.setText(title)

    def showEvent(self, event):
        """Start the minute tick and catch the hint up at once.

        The tick keeps the live summary honest against the clock, and only a
        visible editor has a reader for it. The catch-up is the open's own
        duty: a minute that passed while the card was closed (a popup the
        user dismissed, a manager card they put away) lands here rather than
        waiting up to a minute for the timer's first tick."""
        super().showEvent(event)
        self._update_reminder_hint()
        self._reminder_hint_timer.start()

    def hideEvent(self, event):
        self._reminder_hint_timer.stop()
        # A closed card has no shape left to re-fit; a parked signal would
        # otherwise land on hosts that are already tearing the overlay down.
        self._drop_shape_gate()
        super().hideEvent(event)

    def _reminder_now(self) -> datetime.datetime:
        """The clock every reminder verdict reads: the deferred seam."""
        return self._now()

    def _reminder_late(self) -> bool:
        """Whether the checked reminder's fire time sits in an earlier minute.

        The editor's ONE late verdict, shared by the summary's red wording
        and the save gate: ``fire_minute_passed`` compares the fire time's
        minute with the clock's, so the current minute is always a real
        choice - the field holds whole minutes and no seconds - and only an
        earlier minute is spent. The day a recurring round walks from is
        that same seam's, so a pinned clock and a pinned day cannot
        disagree. A daily chain is late only when its whole
        round is spent, so its last fire (the occurrence day's own) is the
        one that decides.
        """
        if not self.reminder_checkbox.isChecked():
            return False
        occurrence = self._hint_occurrence()
        reminder = self.reminder()
        if occurrence is None or reminder is None:
            return False
        key = make_event_key(occurrence, self.recurrence())
        now = self._reminder_now()
        today = jdatetime.date.fromgregorian(date=now.date())
        if reminder.get(REMINDER_DAILY_FIELD):
            last_fire = chain_last_fire_at(key, reminder, today=today)
            return last_fire is not None and fire_minute_passed(last_fire, now)
        fire_at = reminder_fire_at(key, reminder, today=today)
        return fire_at is not None and fire_minute_passed(fire_at, now)

    def _reminder_changed_since_baseline(self) -> bool:
        """Whether the shown date, recurrence or reminder left the baseline."""
        baseline = self._reminder_baseline
        if baseline is None:
            return True
        occurrence, recurrence, reminder = baseline
        return (occurrence != self._hint_occurrence()
                or recurrence != self.recurrence()
                or reminder != self.reminder())

    def _late_reminder_blocked(self) -> bool:
        """The save gate: a spent one-time reminder the user just created.

        Only a one-time event can hold a reminder that will never fire
        again (a recurring one arms its next round, so its spent lead is a
        real choice). And only a changed triple is new intent - opening an
        event whose stored reminder already passed and editing its text
        keeps saving as it always did.
        """
        return (self.recurrence() == RECURRENCE_NONE
                and self._reminder_late()
                and self._reminder_changed_since_baseline())

    def _update_save_button_state(self):
        """The shared button's enabled verdict, by page.

        The home page saves the EVENT: the text rule. The reminder
        sub-page commits the PICKS: the pickers' own verdict -
        ``reminder()`` is not None answers a whole lead and a complete
        clock in one - so the event text and the date never gate this
        page's button, and a torn cell greys «تأیید» until the digits
        land (the refreshes re-derive it live). Both pages also carry the
        late-reminder gate: a spent reminder the user just picked has
        nothing left to fire."""
        blocked = self._late_reminder_blocked()
        if (self._reminder_stack is not None
                and self._reminder_stack.currentWidget() is self._reminder_scroll):
            self.save_button.setEnabled(self.reminder() is not None and not blocked)
            return
        self.save_button.setEnabled(
            bool(self.text_edit.toPlainText().strip()) and not blocked)

    def update_styles(self):
        """Re-theme the editor from the current palette: the panel, the text
        box and its input fill, the recurrence combo (re-measured for the
        applied font) and its disabled modes re-stamped in this theme's grey
        rather than the build-time one, the date row, the error hint and both
        footer buttons."""
        palette = APP_CONFIG.get_current_palette()
        self.setStyleSheet(f"EventInputWidget {{background-color: {palette['BACKGROUND_COLOR']}; border: 1px solid {palette['MENU_BORDER_COLOR']}; border-radius: 15px;}}")

        self.title_label.setStyleSheet(f"color: {palette['TEXT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: 16px; font-weight: bold; border: none;")
        self.text_edit.setStyleSheet(
            f"QTextEdit {{color: {palette['TEXT_COLOR']}; border: 1px solid {palette['MENU_BORDER_COLOR']}; border-radius: 8px; font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: 14px; selection-background-color: {palette['ACCENT_COLOR']}; selection-color: {palette_on_accent_text(palette)}; }}"
            f"QTextEdit:focus {{border-color: {palette['ACCENT_COLOR']};}}")
        self.text_edit.viewport().setStyleSheet(f"background-color: {palette['INPUT_BG_COLOR']}; border-radius: 8px")

        self.recurrence_combo.setStyleSheet(combo_stylesheet(palette, padding="4px 8px", center_text=True))
        self.recurrence_combo.setFixedHeight(34)
        self.recurrence_combo.view().setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        center_combo_items(self.recurrence_combo)
        set_popup_pixel_scroll(self.recurrence_combo)
        # The QSS font lands after Qt's sizeHint, so enforce a measured width
        # or the closed combo elides «بدون تکرار» to "بدو...رار".
        fit_combo_width(self.recurrence_combo)
        # Re-stamp the disabled rows so a theme switch repaints them in this
        # theme's grey rather than the one the widget was built with.
        self._apply_recurrence_item_states()

        self.date_row.update_styles()
        self.year_hint_label.setStyleSheet(
            f"color: {error_color(palette)}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
            f"font-size: 12px; font-weight: bold; background: transparent; border: none;")

        self.remove_after_finish_checkbox.update_visuals()

        self.lead_panel.refresh_styles()
        self.reminder_checkbox.update_visuals()
        # Re-derive the gating so a theme switch re-reads the hide verdicts
        # (the spent chips and the daily row), the way the recurrence
        # modes re-stamp above.
        self._refresh_reminder_gating()
        for label in getattr(self, "_row_labels", ()):
            # One caption face for the whole column: the date row's own
            # knobs, so «تاریخ» and «تکرار:» cannot drift apart. The toggles
            # carry their own captions and re-face themselves above.
            weight = "bold" if self.date_row.ROW_LABEL_BOLD else "normal"
            label.setStyleSheet(
                f"color: {palette['TEXT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
                f"font-size: {self.date_row.ROW_LABEL_SIZE_PX}px; font-weight: {weight}; "
                f"border: none; background: transparent;")
        self._apply_summary_style()
        if self._reminder_stack is not None:
            # The compact card's pill and stack height, re-measured for
            # this theme's fonts.
            self._style_compact_chrome(palette)

        self.cancel_button.setStyleSheet(danger_button_stylesheet(palette))
        self.save_button.setStyleSheet(accent_button_stylesheet(palette))

    def set_data(self, text, recurrence, remove_after_finish, reminder=None,
                 anchor=None, prefill_last_reminder=False):
        """Prefill the editor. Unknown recurrence values fall back to one-time.

        ``reminder`` carries the event's own reminder in an edit flow (the
        canonical dict, or None when the event has none - which stays none:
        an edit must not surprise a pre-checked reminder onto an event that
        never had one). Add flows pass ``prefill_last_reminder=True``
        instead: the editor asks its provider for the last saved lead and
        clock, writes them to the pickers as the first tick's starting
        values, and leaves both the checkbox and «هر روز» unticked - a new
        add never opens pre-ticked, and the stored daily flag does not ride
        along. That inherited pair stays living: the advance re-aims it
        whenever a date or recurrence change lands its fire time behind
        the clock, until the user picks a value of their own.
        ``anchor`` is the date the hint measures when the picker is hidden
        (the calendar's flows know the day; the manager's flows have the
        picker)."""
        # A new load is new intent: the past-date gate re-baselines so its
        # snapshot can never carry the previous edit's choices into this one,
        # and the auto-delete box takes the stored tick as its remembered
        # intent (the gate below shows it only where it can act).
        self._past_gate_active = False
        self._past_gate_snapshot = None
        self._auto_delete_intent = bool(remove_after_finish)
        self.text_edit.setText(text)
        self._hint_anchor = anchor
        self._living_prefill = False
        self._living_pair = None
        # A visible picker is authoritative for the hint, so install the new
        # date before any reminder gate or the baseline reads it - including
        # the recurrence write below, whose currentIndexChanged can run the
        # past-date gate against the stale previous date. The manager resets
        # the visible row after set_data returns; without this, the stale
        # previous date could gate the incoming reminder off and leave the
        # baseline holding None.
        if anchor is not None and not self.date_row.isHidden():
            blocked = self.date_row.blockSignals(True)
            try:
                self.date_row.set_date(anchor)
            finally:
                self.date_row.blockSignals(blocked)
        self.recurrence_combo.setCurrentIndex(
            _RECURRENCE_VALUES.index(recurrence) if recurrence in _RECURRENCE_VALUES else 0)
        # A new load starts a new summary story - the stale wording of
        # the previous event can never stand in for a torn clock here.
        self._last_summary_text = None
        if reminder is not None:
            self._apply_reminder(reminder)
        elif prefill_last_reminder:
            prefill = normalize_reminder(
                self._reminder_prefill() if self._reminder_prefill else None)
            # A new add never opens pre-ticked: the inherited pair lands on
            # the pickers, and the user's tick is what makes it a reminder.
            # The advance owns the verdicts a bare apply used to miss: a fire
            # time the date or the clock has spent is re-aimed, a dead end
            # dissolves the pair instead of arming nothing.
            self._apply_reminder(None)
            if prefill is not None:
                self._living_prefill = True
                self._apply_living_pair({"days_before": prefill["days_before"],
                                         "time": prefill["time"]})
                self._advance_living_prefill()
        else:
            self._apply_reminder(None)
        # Callers set the disabled modes before or after this, so the guard runs
        # here too and the year/month/checkbox rows are then built from the mode
        # that actually survives.
        self._select_enabled_recurrence()
        self._on_recurrence_changed()
        # The late-reminder baseline is captured LAST: every control write
        # above has settled, so the triple matches the state the open flow
        # shows. The ``anchor`` argument is that flow's own occurrence (the
        # manager resets its visible row right after this call), and an add
        # flow has no baseline - every pick there is new intent.
        if prefill_last_reminder:
            self._reminder_baseline = None
        else:
            self._reminder_baseline = (
                anchor if anchor is not None else self._hint_occurrence(),
                self.recurrence(), self.reminder())
        self._update_save_button_state()

    def editor_state(self) -> dict:
        """Snapshot the editor's visible state for the calendar's session draft.

        The calendar keeps an unsaved event when its popup goes away under it
        and hands it back on the next open. The intact reminder rides
        canonically under ``reminder``; a ticked box whose clock is still torn
        reads None there, so ``reminder_ticked``/``lead``/``daily`` keep the
        user's intent readable beside it - the restore can put the tick back
        instead of silently unticking it."""
        return {
            "text": self.text_edit.toPlainText(),
            "recurrence": self.recurrence(),
            "remove_after_finish": self.remove_after_finish_checkbox.isChecked(),
            "reminder_ticked": self.reminder_checkbox.isChecked(),
            "reminder": self.reminder(),
            "lead": self.lead_picker.value(),
            "daily": self.daily_checkbox.isChecked(),
            "clock_cells": self.time_field.raw_cells(),
        }

    def apply_editor_state(self, state) -> None:
        """Restore a draft over the ``set_data`` load the host just made.

        The host has loaded the draft's date and its gates; this writes back
        the editor's own half through the controls a user pick touches, so the
        past-date verdict, the late-reminder block and the date's spent modes
        re-derive exactly as they do on a hand-made pick. A restored draft is
        the user's own intent, never the inherited habit pair, so the living
        prefill ends here."""
        self._living_prefill = False
        self._living_pair = None
        self.text_edit.setText(state.get("text", ""))
        recurrence = state.get("recurrence")
        if recurrence in _RECURRENCE_VALUES:
            self.recurrence_combo.setCurrentIndex(
                _RECURRENCE_VALUES.index(recurrence))
        self._auto_delete_intent = bool(state.get("remove_after_finish"))
        landed = self._apply_reminder(state.get("reminder"))
        if landed is None and state.get("reminder_ticked"):
            # The box was ticked while the clock was still half-typed: a plain
            # load unticked it (there is no canonical reminder to show), so the
            # tick and the lead it aimed at go back, and the save guard keeps
            # refusing until a whole clock lands. The half-typed cells ride
            # back raw: a plain load may have left a stored event's complete
            # clock behind, and re-ticking over it would silently restore that
            # stored time instead of preserving the torn draft.
            raw_clock = state.get("clock_cells")
            if raw_clock is not None:
                self.time_field.restore_raw_cells(raw_clock)
            else:
                self.time_field.set_time("")
            self.reminder_checkbox.setChecked(True)
            lead = state.get("lead")
            if lead is not None:
                self.lead_picker.set_value(int(lead))
            self.daily_checkbox.setChecked(bool(state.get("daily")))
            self._on_reminder_toggled()
        self._select_enabled_recurrence()
        self._on_recurrence_changed()

    def recurrence(self) -> str:
        """The selected recurrence mode.

        An index of -1 (every item disabled) reads as one-time rather than
        indexing the tuple from the end, which would silently pick yearly.
        """
        index = self.recurrence_combo.currentIndex()
        if 0 <= index < len(_RECURRENCE_VALUES):
            return _RECURRENCE_VALUES[index]
        return RECURRENCE_NONE

    def set_disabled_recurrences(self, taken) -> None:
        """Grey out the recurrence modes that are already used on this date.

        A date can hold only one event per mode, so a mode already taken there
        would silently replace the existing event instead of adding one. The
        labels stay listed and readable, dimmed: the mode is a real choice this
        date already spent, not a hidden one.
        """
        self._disabled_recurrences = set(taken)
        self._apply_recurrence_item_states()

    def _apply_recurrence_item_states(self) -> None:
        """Paint each mode from ``_disabled_recurrences`` and keep the selection usable.

        The combo draws its popup straight from the model, so the disabled look
        has to be item data - ``combo_stylesheet`` has no ``::item:disabled``
        rule, and a row stays grey even while the enabled rows take the theme's
        text colour. Called from ``update_styles()`` too, so a theme switch
        repaints the dimmed rows in that theme's grey.
        """
        muted = QColor(APP_CONFIG.get_current_palette()["GREY_COLOR"])
        model = self.recurrence_combo.model()
        for index, mode in enumerate(_RECURRENCE_VALUES):
            item = model.item(index)
            if item is None:
                continue
            enabled = mode not in self._disabled_recurrences
            item.setEnabled(enabled)
            item.setData(None if enabled else muted, Qt.ItemDataRole.ForegroundRole)
        self._select_enabled_recurrence()

    def _select_enabled_recurrence(self) -> None:
        """Never leave the combo sitting on a mode this widget refuses.

        «بدون تکرار» is row 0, so the add path - which prefills one-time - would
        otherwise open on a disabled row whenever the date already holds a
        one-time event, and hand that disabled mode back on save.
        """
        combo = self.recurrence_combo
        current = combo.currentIndex()
        if current >= 0 and combo.model().item(current).isEnabled():
            return
        for index, mode in enumerate(_RECURRENCE_VALUES):
            if mode not in self._disabled_recurrences:
                combo.setCurrentIndex(index)
                return
        # Nothing is selectable, so there is no row to move to. Callers refuse
        # to open the add editor at all in that state; leaving the selection
        # alone beats showing an empty combo.

    def _on_recurrence_changed(self, *_args):
        mode = self.recurrence()
        # Recurring events repeat forever, so auto-delete only makes sense
        # for one-time events. The box's one verdict owns that gate and the
        # dead date's; neither spends the tick the user chose.
        self._apply_auto_delete_verdict()
        is_one_time = mode == RECURRENCE_NONE
        # Monthly keys anchor to the day only and yearly keys to month/day, so
        # the dimensions the key drops are greyed out instead of letting the
        # user pick values that would silently be discarded:
        # - monthly («هر ماه، روز ۵»): no year AND no month -> both disabled
        # - yearly («هر سال، ۵ مرداد»): no year -> only the year disabled
        # The shared QSS :disabled rules supply the muted fill/text/border.
        self.year_input.setEnabled(is_one_time)
        monthly = mode == RECURRENCE_MONTHLY
        self.month_combo.setEnabled(not monthly)
        self.date_row._apply_year_style()
        # The recurrence decides the key the hint's fire-at asks about, so a
        # mode flip can move the hinted fire date (a yearly event fires on
        # next year's occurrence, a one-time one never fires past its day) -
        # and the living prefill re-aims with it, before the hint reads the
        # new key.
        self._advance_living_prefill()
        # A recurrence flip is another action in the panel, and its
        # ceiling is a different one - the refusal does not ride along.
        self.lead_picker.clear_limit_attempt()
        self._update_reminder_hint()

    # --- reminder ------------------------------------------------------------

    def _apply_reminder(self, reminder) -> Optional[dict]:
        """Show ``reminder`` (a stored/imported shape or None) on the controls.

        The one normalizer runs here: whatever an event carries or a prefill
        provider answers is canonicalized before it reaches the pickers, and
        anything unusable reads as "no reminder" - the checkbox state is the
        single visible truth. Answers the canonical dict that landed, or None
        when nothing did - the living prefill asks exactly that. The pickers'
        own writes (``set_value``/``set_time``) are silent, so a programmatic
        apply never reads as a user pick."""
        canonical = normalize_reminder(reminder)
        if canonical is None:
            self.reminder_checkbox.setChecked(False)
            self.daily_checkbox.setChecked(False)
            self._on_reminder_toggled()
            return None
        self.reminder_checkbox.setChecked(True)
        # A stored lead outside the preset chips rides the value chip with
        # the stepper open on the exact value - editing never reshapes it.
        self.lead_picker.set_value(canonical["days_before"])
        self.time_field.set_time(canonical["time"])
        self.daily_checkbox.setChecked(bool(canonical.get(REMINDER_DAILY_FIELD)))
        self._on_reminder_toggled()
        return canonical

    def _apply_living_pair(self, pair: dict) -> None:
        """Write the inherited pair to the silent pickers, leaving the boxes
        unticked.

        The add prefill is invisible until the user ticks the reminder: the
        checkbox state alone decides whether a reminder is saved, so writing
        the pair must not tick it or «هر روز» (the stored daily flag is not
        part of the remembered values). ``_living_pair`` keeps the pair the
        advance re-aims; the pickers' own writes are silent by their
        contract."""
        self.lead_picker.set_value(pair["days_before"])
        self.time_field.set_time(pair["time"])
        self._living_pair = dict(pair)

    def _on_reminder_changed(self, *_args):
        """A user pick in the lead chips or the clock field.

        The pickers' ``changed`` fires for user actions only, so anything
        here ends the living prefill - the exact values become the user's
        own, spent or not - and the hint (and gating with it) re-reads the
        row either way."""
        self._living_prefill = False
        self._living_pair = None
        # A clock edit is another action in the panel - the ceiling's
        # notice answers the attempt, not the state the user moved on to.
        # The lead picker's own ``changed`` is NOT one here: a refused «+»
        # emits it too, and the flag it just armed is the notice itself.
        if self.sender() is self.time_field:
            self.lead_picker.clear_limit_attempt()
        self._update_reminder_hint()

    def _on_lead_stepper_mode(self, *_args):
        """The stepper row's visibility flip: the wording is unchanged,
        so the hint does not re-read - only the card's height moved, and
        the hosts re-fit from the same signal a shape change rides."""
        self._emit_reminder_shape_changed()

    def _on_daily_toggled(self, *_args):
        """The «هر روز» switch: the chain is a reminder action, so it re-words
        the summary (the pill carries the daily mark) and ends any live
        ceiling notice first."""
        self.lead_picker.clear_limit_attempt()
        self._update_reminder_hint()

    def _on_time_preset_chosen(self, hhmm: str):
        """A quick clock chip: one user act, not a field edit plus a preset.

        The chip writes the field silently (its own ``changed`` would read
        as a second user pick), ends the living prefill like any pick, and
        the hint re-reads the row."""
        self._living_prefill = False
        self._living_pair = None
        self.time_field.set_time(hhmm)
        # A clock preset is that same user act.
        self.lead_picker.clear_limit_attempt()
        self._update_reminder_hint()

    def _on_date_row_changed(self, *_args):
        """The picked date re-aims the fire time: the living prefill advances
        (or dissolves at a dead end) before the hint reads the new date.

        The past-date gate runs first: it restores or lifts the two intent
        boxes, so the advance reads the pair the user actually chose
        before it re-aims a spent fire time."""
        self._refresh_past_date_gate()
        self._advance_living_prefill()
        # The picked date is another action; the refusal belonged to the
        # ceiling the date it spoke for had - it never follows the move.
        self.lead_picker.clear_limit_attempt()
        self._update_reminder_hint()

    def _advance_living_prefill(self):
        """Keep the add flow's inherited prefill firable while the flow moves
        under it.

        The prefill is the pair the last save left, written to the pickers
        while the boxes stay unticked - ``_living_pair`` is that pair, since
        the visible ``reminder()`` is None until the user ticks. A date or
        recurrence change re-aims the fire time, and a move that lands it
        behind the clock would arm a reminder nothing will fire for - the
        born-ack swallows it silently. While the pair is still the editor's
        own doing, the editor re-aims it itself: the lead shrinks first (the
        clock is the half of the habit the user keeps) to the largest preset
        lead that still fires, and only when no lead can - the fire date is
        already today - does the clock roll one minute past now. The stored
        daily flag never rides the add prefill, so there is no chain to
        walk here. A pick of the user's own ends the advance
        (``_on_reminder_changed``), and a dead end - a date no lead can
        reach, or today's clock spent past its last minute - is judged
        below: a dead DATE keeps the pair as chosen (the past-date gate
        switches the box off over it and the pickers hold the pair for the
        way back), while the midnight edge dissolves the pair - an
        unchecked checkbox on a live date is the honest verdict there, and
        the user can re-tick."""
        if not self._living_prefill or self._living_pair is None:
            return
        occurrence = self._hint_occurrence()
        if occurrence is None:
            return
        key = make_event_key(occurrence, self.recurrence())
        # The seam is this advance's ONE clock: ``today`` follows the same
        # instant, so a host that pins the clock moves the day with it.
        now = self._reminder_now()
        today = jdatetime.date.fromgregorian(date=now.date())
        current = self._living_pair
        fire = reminder_fire_at(key, current, today=today)
        if fire is not None and fire > now:
            return
        clock = current["time"]
        for lead in sorted(LEAD_PRESETS, reverse=True):
            if lead >= current["days_before"]:
                continue
            candidate = reminder_fire_at(key, {"days_before": lead, "time": clock},
                                         today=today)
            if candidate is not None and candidate > now:
                self._apply_living_pair({"days_before": lead, "time": clock})
                return
        floor = reminder_fire_at(key, {"days_before": 0, "time": clock}, today=today)
        if floor is None or floor.date() < today.togregorian():
            # A dead date keeps the inherited pair as chosen - the engine
            # never fires it, and the past-date gate switches the box off
            # over pickers that still hold the pair, so dissolving here
            # would leave nothing to restore on the way back.
            self._living_prefill = False
            self._living_pair = None
            return
        # The fire date is today: the clock alone can still save the pair,
        # rolled to the first minute after now - any minute of the day is
        # reachable now, so the old 5-minute grid's rounding is gone. Past
        # 23:59 the roll crosses midnight and the fire date would leave
        # today: no firable slot is left.
        slot = now + datetime.timedelta(minutes=1)
        if slot.date() != now.date():
            self._living_prefill = False
            self._living_pair = None
            self._apply_reminder(None)
            return
        self._apply_living_pair({"days_before": 0,
                                 "time": f"{slot.hour:02d}:{slot.minute:02d}"})

    def _on_reminder_toggled(self, *_args):
        """Reveal the reminder's controls with the checkbox and refresh the hint.

        The checkbox row is the reminder's only visible truth while it is
        off: the compact card hides the summary pill with it (the pickers
        stay inside the sub-page, which is hidden as a non-current page)
        and a fresh open never lands on a leftover sub-page, while the
        wide editor keeps its «یادآوری» row holding just the checkbox and
        drops the pickers. The daily row's and the summary line's own
        visibility re-derive in the hint refresh that follows."""
        checked = self.reminder_checkbox.isChecked()
        # Ticking or unticking the reminder is the panel's own gate, so a
        # refusal picked up on one side of it never waits on the other.
        self.lead_picker.clear_limit_attempt()
        if self._reminder_stack is not None:
            self._reminder_pill.setVisible(checked)
            if (not checked
                    and self._reminder_stack.currentWidget() is self._reminder_scroll):
                self._close_reminder_page()
        else:
            # The whole shared panel rides the checkbox in the wide editor:
            # its headings are part of it, so nothing of the block peeks
            # out while the reminder is off. Clear a pointer-held control
            # inside it before the hide, or Qt advances to a ringed
            # neighbour without the editor's own focus repair running.
            if not checked:
                self._drop_pointer_focus(self.lead_panel)
            self.lead_panel.setVisible(checked)
        self._update_reminder_hint()
        if self.reminder_checkbox.mouse_toggle_in_progress and self._shape_parked:
            self._drop_shape_gate()
            self.reminder_shape_changed.emit()

    def _refresh_past_date_gate(self):
        """The past-date verdict for the reminder box.

        A one-time date behind today can never fire a reminder, and an
        auto-delete armed there would only be swept by the save's own
        expiry ride-along. So while the picked date is past, both boxes
        are switched off and disabled - the disabled pair is the whole
        verdict. What the user had chosen is snapshotted the moment the
        gate opens and restored exactly when the date returns to today or
        later - the pickers keep the lead, clock and daily flag untouched
        the way the daily row's hidden state does. A recurring event can
        never be past (the engine's next round is today or later), so the
        gate never opens for one. The refresh rides every hint refresh, so
        a date change, a recurrence flip and the minute timer (a day
        rollover while the editor is open) all re-derive it.

        This gate owns the dead-date verdict for the reminder box;
        ``_refresh_reminder_gating`` only keeps its enabled state in step.
        The auto-delete box reads the same dead-date fact through its own
        one verdict (``_apply_auto_delete_verdict``), which also owns the
        recurrence flip. The busy flag keeps the gate's own ``setChecked``
        writes from re-entering through the toggled hint they trigger.
        """
        if self._past_gate_busy:
            return
        dead = self._reminder_dead(self._hint_occurrence())
        if dead:
            if not self._past_gate_active:
                # The reminder sub-page cannot outlive the reminder it edits.
                if (self._reminder_stack is not None
                        and self._reminder_stack.currentWidget() is self._reminder_scroll):
                    self._close_reminder_page()
                self._past_gate_active = True
                self._past_gate_snapshot = self.reminder_checkbox.isChecked()
            self._apply_past_gate(reminder_checked=False, disabled=True)
        elif self._past_gate_active:
            self._past_gate_active = False
            reminder_checked = bool(self._past_gate_snapshot)
            self._past_gate_snapshot = None
            self._apply_past_gate(reminder_checked=reminder_checked, disabled=False)

    def _drop_pointer_focus(self, container) -> None:
        """Drop pointer-driven focus inside a surface about to leave.

        Hiding or disabling the focused child makes Qt advance to the next
        widget in the tab chain with a Tab reason, which arms that
        control's keyboard ring after a pointer action. A pointer-driven
        focus is cleared first; a keyboard-driven one keeps Qt's advance,
        so Tab continuity and its ring stay.
        """
        focus = self.focusWidget()
        if focus is None:
            return
        if focus is not container and not container.isAncestorOf(focus):
            return
        if focus.property(KEYBOARD_FOCUS_PROPERTY):
            return
        focus.clearFocus()

    def _set_box_enabled(self, widget, enabled: bool) -> None:
        """Disable a box without arming a pointer user's neighbour ring"""
        if not enabled:
            self._drop_pointer_focus(widget)
        widget.setEnabled(enabled)

    def _apply_past_gate(self, reminder_checked: bool, disabled: bool) -> None:
        """Write the past-date verdict onto the reminder box.

        The box is enabled before its state lands, so a disabled box never
        reads as checked. The auto-delete box's half of the same verdict
        lives in ``_apply_auto_delete_verdict`` - one remembered intent
        answers for both gates that can take its tick down."""
        self._past_gate_busy = True
        try:
            self._set_box_enabled(self.reminder_checkbox, not disabled)
            self.reminder_checkbox.update_visuals()
            self.reminder_checkbox.setChecked(reminder_checked)
        finally:
            self._past_gate_busy = False

    def _reminder_dead(self, occurrence) -> bool:
        """A one-time event whose date is already behind today: no reminder
        can ever fire for it (the engine's occurrence walk never re-arms a
        one-time key), so the row's controls read as spent, not as late.

        The day comes from the editor's clock seam, so a pinned clock - and
        the midnight rollover a long-open editor must follow - moves the
        gate's verdict with it."""
        now = self._reminder_now()
        today = jdatetime.date.fromgregorian(date=now.date())
        return (self.recurrence() == RECURRENCE_NONE and occurrence is not None
                and occurrence < today)

    def _on_auto_delete_toggled(self, checked: bool) -> None:
        """The user's own tick (or untick) is the remembered intent.

        The box is only clickable where it can act, so anything arriving
        here outside the gates' own writes is a real choice - and it must
        outlive a recurrence flip or a date move that takes the box down.
        """
        if self._auto_delete_busy:
            return
        self._auto_delete_intent = bool(checked)
        self._apply_auto_delete_verdict()

    def _auto_delete_verdict(self) -> tuple:
        """``(enabled, checked)`` for the auto-delete box right now.

        Two facts can take the tick down: a recurring mode (nothing
        recurring ever expires) and a one-time date behind today (already
        spent). Both hide the same remembered intent instead of spending
        it, so the box shows the user's last choice again the moment the
        date and mode allow it."""
        if self.recurrence() != RECURRENCE_NONE:
            return False, False
        if self._reminder_dead(self._hint_occurrence()):
            return False, False
        return True, self._auto_delete_intent

    def _apply_auto_delete_verdict(self) -> None:
        """Write the one verdict onto the auto-delete box.

        The box is enabled before its state lands, so a disabled box never
        reads as checked. The busy flag keeps this write from reading as a
        user tick through ``_on_auto_delete_toggled``, and a verdict that
        changed nothing does not re-polish the checkbox."""
        checkbox = self.remove_after_finish_checkbox
        enabled, checked = self._auto_delete_verdict()
        if checkbox.isEnabled() == enabled and checkbox.isChecked() == checked:
            return
        self._auto_delete_busy = True
        try:
            self._set_box_enabled(checkbox, enabled)
            checkbox.setChecked(checked)
        finally:
            self._auto_delete_busy = False
        checkbox.update_visuals()

    def _refresh_reminder_gating(self):
        """Hand the picker its lead cap, and dead-lock the checkbox.

        A lead whose fire date is already behind today is a choice that
        could only ever be born-acknowledged on a ONE-TIME date, so there
        the picker hides it outright - a dimmed row invites a pick that
        arms nothing. One ceiling answers for all of them: the largest lead
        whose fire time (at the earliest possible clock) still lands at or
        after today - every lead above it is spent, every one at or below
        firable. A recurring event's spent lead is not spent at all: it
        arms for the next round, so its cap is the engine's own range
        (``LEAD_CAP_ALL``) and every lead stays pickable. The value the
        picker holds refuses to hide either way: the stored value must stay
        readable, and the summary line carries its verdict instead. The
        clock is never gated: any minute of the day is a real choice, and a
        fire time behind the clock reads the summary's past wording (or its
        next-round wording on a recurring event). The past-date verdict
        belongs to ``_refresh_past_date_gate``; this refresh keeps the
        checkbox's enabled state in step (a dead date never affords an
        enabled unchecked box) so the two cannot disagree. The verdict
        re-derives on every summary refresh, so the minute timer also
        re-shows a chip the clock has since re-opened.
        """
        occurrence = self._hint_occurrence()
        dead = self._reminder_dead(occurrence)
        # The checkbox draws itself, so the grey-out needs an explicit
        # restyle - the auto-delete checkbox's same dance.
        self._set_box_enabled(
            self.reminder_checkbox,
            not dead or self.reminder_checkbox.isChecked())
        self.reminder_checkbox.update_visuals()
        if occurrence is not None:
            key = make_event_key(occurrence, self.recurrence())
            today = jdatetime.date.today()
            # A recurring event's leads never spend: a lead whose fire date
            # this round has passed arms for the next round, so the picker
            # keeps every chip. Only a one-time date imposes a ceiling.
            if self.recurrence() == RECURRENCE_NONE:
                cap = self._firable_lead_ceiling(key, today)
            else:
                cap = LEAD_CAP_ALL
            self.lead_picker.set_lead_cap(cap)
        self._refresh_daily_row(dead)

    def _firable_lead_ceiling(self, key, today) -> Optional[int]:
        """The largest lead whose fire time still lands at or after today.

        Measured at the earliest possible clock (00:00), so the verdict is
        the fire DATE's alone - the same ceiling the picker's cap hides
        above. ``None`` when no lead reaches today: a dead date."""
        for days in range(REMINDER_MAX_DAYS_BEFORE, -1, -1):
            fire = reminder_fire_at(key, {"days_before": days, "time": "00:00"},
                                    today)
            if fire is not None and fire.date() >= today.togregorian():
                return days
        return None

    def _refresh_daily_row(self, dead: bool):
        """The «هر روز یادآوری کن» row's own verdict.

        A daily chain needs days to repeat over, so the row exists only
        while the reminder itself is alive (checked, on a live date) AND
        the picked lead is at least one day - a «همان روز» reminder has no
        days to repeat, and there the row hides with the flag unchecked (a
        stored ``daily: True`` under a same-day lead is a no-op flag the
        store is better without). While the reminder is merely unchecked,
        the row hides and keeps its state - re-checking the reminder
        re-opens it with the remembered intent. A dead date hides it too:
        a chain over an occurrence no reminder can ever reach is spent,
        but unchecking a stored flag is not the editor's job. The verdict
        re-derives on every summary refresh like the other gates."""
        daily = self.daily_row
        alive = (not dead
                 and self.reminder_checkbox.isEnabled()
                 and self.reminder_checkbox.isChecked())
        lead = self.lead_picker.value()
        if alive and lead == 0:
            # A same-day reminder cannot repeat: the flag dies with the
            # hide, the same verdict a recurrence flip gives auto-delete.
            daily.checkbox.setChecked(False)
        visible = alive and lead is not None and lead >= 1
        if not visible:
            # Clear a pointer-held switch before hiding its row: hiding the
            # focused child first lets Qt advance to a ringed neighbour.
            self._drop_pointer_focus(daily)
        daily.setVisible(visible)
        # The span line rides the live lead («از ۲ روز قبل تا روز رویداد»),
        # hidden whenever the lead denies it a span.
        daily.set_span(lead)

    def _hint_occurrence(self) -> Optional[jdatetime.date]:
        """The date the hint measures: the picked date, else the anchor.

        The manager's flows pick through the visible row; the calendar's
        flows inherit the day they were opened for, which the host passes
        as ``anchor`` (the row is hidden there, so ``event_date()`` would
        answer None for a perfectly settled date)."""
        if not self.date_row.isHidden():
            picked = self.event_date()
            if picked is not None:
                return picked
        return self._hint_anchor

    def reminder(self) -> Optional[dict]:
        """The canonical reminder the controls describe, or None when unchecked.

        Built from the pickers' own values, so it is canonical by
        construction; a torn state (a half-typed «سفارشی…» box or clock)
        reads as None - the save guard refuses to fold that into a silent
        unchecked save. The daily flag rides only when its checkbox is
        ticked; the store's normalizer still guards every write path."""
        if not self.reminder_checkbox.isChecked():
            return None
        lead = self.lead_picker.value()
        clock = self.time_field.time()
        if lead is None or clock is None:
            return None
        result = {"days_before": int(lead), "time": clock}
        if self.daily_checkbox.isChecked():
            result[REMINDER_DAILY_FIELD] = True
        return result

    def _update_reminder_hint(self):
        """The live «یادآوری» summary line, or the past-time verdict.

        Asked of the engine's own fire-at computation (the key is built from
        the picked date and recurrence exactly as the save will build it, so
        the engine's clamping is the occurrence rule: a yearly event fires on
        next year's round even when it is anchored on a past day), refreshed
        on every open, toggle, field change and minute tick - and the same
        refresh re-derives the row's gating, so every trigger above re-reads
        the hidden segments too. The past-date gate runs first: a one-time
        date behind today has already switched both intent boxes off, so a
        checked reminder here is always on a firable date. A fire time behind
        the clock says only that the time passed - the wording never claims
        something fired. A daily chain's line names the SPAN the chain still
        covers (the next fire through the round's own day), so a mid-chain
        day never reads as spent; both stack pages carry one copy of the
        line.
        """
        self._refresh_past_date_gate()
        self._refresh_reminder_gating()
        self._apply_auto_delete_verdict()
        occurrence = self._hint_occurrence()
        text: Optional[str] = None
        if self.reminder_checkbox.isChecked() and occurrence is not None:
            reminder = self.reminder()
            key = make_event_key(occurrence, self.recurrence())
            now = self._reminder_now()
            late = self._reminder_late()
            if reminder is not None and reminder.get(REMINDER_DAILY_FIELD):
                # A daily chain's summary names the SPAN the chain still
                # covers - the first fire ahead of the clock through the
                # round's own day-0 fire - not the stored lead's: the
                # chain's early days may already have fired while the
                # tomorrow-after-tomorrow days are still coming. The
                # engine's chain-aware walk answers both ends (and a
                # recurring event's next round when this round's chain is
                # spent); no answer at all is the whole-chain-spent
                # verdict, the one-time past wording. The walk's clock is
                # the late rule's own boundary - the current minute's start
                # minus a hair - so a last fire inside the current minute
                # still counts as pending, exactly as the save gate reads
                # it.
                span = daily_chain_span(
                    key, reminder,
                    minute_floor(now) - datetime.timedelta(microseconds=1),
                    today=jdatetime.date.today())
                if span is not None:
                    text = self._daily_hint_text(
                        jdatetime.date.fromgregorian(date=span[0].date()),
                        jdatetime.date.fromgregorian(date=span[1].date()),
                        span[0].strftime('%H:%M'))
                elif late and self.recurrence() == RECURRENCE_NONE:
                    text = REMINDER_PAST_HINT
            else:
                fire_at = reminder_fire_at(key, reminder,
                                           today=jdatetime.date.today())
                if fire_at is not None:
                    if late:
                        if self.recurrence() == RECURRENCE_NONE:
                            text = REMINDER_PAST_HINT
                        else:
                            next_fire = next_future_fire_at(key, reminder, now)
                            if next_fire is not None:
                                text = self._fire_hint_text(
                                    next_fire, next_round=True)
                    else:
                        text = self._fire_hint_text(fire_at)
        # The wide editor's summary line is a standing slot while the
        # reminder is on. A torn clock is no reminder VALUE, but the line
        # must not leave: hiding it collapses its row and the text box
        # grows into the freed space, so every row under the cursor jumps
        # on each keystroke. The last live wording stands in its one-line
        # slot instead, and the slot stays reserved even before any wording
        # exists. The compact card follows its own state - its pages are
        # pinned by live content - so this is the wide shape's rule only.
        if text is not None:
            self._last_summary_text = text
        # The ceiling's verdict outranks the fire wording while the box
        # sits at or above it: the picker names that verdict and this line
        # hosts it (the dedicated row is gone), in the warning tone,
        # and the fire wording returns the moment the value is valid
        # again. A dead date's summary is already None - nothing to
        # overrule there.
        warning = False
        if text is not None:
            limit = self.lead_picker.limit_message()
            if limit is not None:
                text = limit
                warning = True
            else:
                warning = text == REMINDER_PAST_HINT
        if (text is None and self._reminder_stack is None
                and self.reminder_checkbox.isChecked()):
            text = (self._last_summary_text
                    or self.reminder_hint_label.text() or "")
        self._set_summary_text(text, warning)
        if self._reminder_stack is not None:
            # The pill's caption mirrors the controls: every driver above
            # (open, toggle, field change, minute tick) re-words it. A
            # daily chain rides the short caption - its full wording would
            # clip at the card's fixed width - and the full wording rides
            # the accessible name. No hover wording: the summary line
            # beside the pill already says it.
            reminder = self.reminder()
            self._reminder_pill.set_summary(
                reminder_summary_short_text(reminder),
                reminder_summary_text(reminder))
            self._reminder_pill.updateGeometry()
            self._subpage_summary_label.updateGeometry()
        # A layout caches every item's size hint at insertion and never
        # re-asks it - not even across invalidate() - so a reflowed picker,
        # a revealed span line or a re-worded summary would size its row
        # for the old hint forever. updateGeometry() is the one synchronous
        # cache reset (the re-fit that follows reads fresh hints), and it
        # covers the compact pill and sub-page summary too - both re-word
        # in the same refresh.
        self.lead_picker.updateGeometry()
        self.daily_row.updateGeometry()
        self.reminder_hint_label.updateGeometry()
        # One emit covers every driver (open, toggle, field change, minute
        # tick): the hosts re-fit from the editor's size hint, and a refresh
        # that changed nothing re-fits to the same numbers.
        self._emit_reminder_shape_changed()
        # The sub-page's «تأیید» reads the pickers with every refresh: a
        # torn cell greys it and a completed clock re-enables it (the
        # silent heals ride the same refresh through ``changed``). On the
        # home page the same derivation answers the text rule.
        self._update_save_button_state()

    def _emit_reminder_shape_changed(self) -> None:
        """Tell the hosts the card's shape moved, deferring held gestures.

        A press on any control moves the focus out of the stepper's box,
        whose focus-out commits the typed lead; the daily row can then
        appear and the card grow before the release lands, sliding the
        button that was pressed out from under it (the click is lost).
        Parking the signal until the release keeps the card still for the
        duration of the gesture; the release re-emits one turn later, after
        the click handler has run. The reminder checkbox's own press has
        already landed, so its toggle flushes the parked change immediately."""
        if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            if not self._shape_parked:
                self._shape_parked = True
                QApplication.instance().installEventFilter(self)
            return
        self._drop_shape_gate()
        self.reminder_shape_changed.emit()

    def _flush_reminder_shape(self) -> None:
        if self._shape_parked:
            self._emit_reminder_shape_changed()

    def _drop_shape_gate(self) -> None:
        if not self._shape_parked:
            return
        self._shape_parked = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._shape_release_timer.stop()

    def eventFilter(self, watched, event) -> bool:
        # Installed only while a shape change is parked, so the whole app's
        # event stream passes through here for the rest of one gesture.
        if (getattr(self, "_shape_parked", False)
                and event.type() == QEvent.Type.MouseButtonRelease
                and not QApplication.mouseButtons()):
            QApplication.instance().removeEventFilter(self)
            self._shape_release_timer.start()
        return super().eventFilter(watched, event)

    def _apply_summary_style(self) -> None:
        """Re-theme the summary line(s) from the errored verdict.

        A live verdict reads the primary text color (the hint is content,
        not chrome); the past-time verdict reads the shared error red. Both
        shapes' copies ride one rule - the sub-page label IS the panel's own
        label in the compact shape - so the verdict cannot read one tone on
        one page and another on the other."""
        palette = APP_CONFIG.get_current_palette()
        color = error_color(palette) if self._summary_errored else palette["TEXT_COLOR"]
        for label in filter(None, (self.reminder_hint_label,
                                   self._subpage_summary_label)):
            label.setStyleSheet(
                f"color: {color}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
                "font-size: 12px; font-weight: bold; background: transparent;"
                " border: none;")

    def _set_summary_text(self, text: Optional[str],
                          warning: bool = False) -> None:
        """The one writer behind every copy of the summary line: the wide
        editor's and the compact home page's label, plus the compact
        sub-page's own - the user reads the verdict where they stand, and
        the copies are one refresh apart from never.

        ``warning`` is the caller's tone verdict (the ceiling's notice);
        the past-time wording is its own. Either carries the error red, so
        the style rides the text: the errored flag is re-derived here and
        the style re-applied only on a flip - a refresh that re-words the
        live hint must not re-polish the labels every minute. In the wide
        shape the line is pinned to its one-line box: a re-worded
        summary can never resize the row under the cursor."""
        errored = warning or text == REMINDER_PAST_HINT
        if text is None:
            self.reminder_hint_label.hide()
            if self._subpage_summary_label is not None:
                self._subpage_summary_label.hide()
            return
        self.reminder_hint_label.setText(text)
        self.reminder_hint_label.show()
        if self._reminder_stack is None:
            height = self._summary_line_height()
            if self.reminder_hint_label.minimumHeight() != height:
                self.reminder_hint_label.setFixedHeight(height)
        if self._subpage_summary_label is not None:
            self._subpage_summary_label.setText(text)
            self._subpage_summary_label.show()
        if errored != self._summary_errored:
            self._summary_errored = errored
            self._apply_summary_style()

    def _fire_hint_text_for_jdate(self, fire_jdate, clock: str,
                                  next_round: bool = False) -> str:
        """The summary wording for one Jalali fire date and clock string:
        «یادآوری: {date}، ساعت {clock}», with «(دوره بعد)» after the date
        when the fire belongs to a recurring event's next round (this
        round's fire time already passed). An event has exactly one
        reminder, so the wording never says «اولین». The clock joins
        «ساعت» with a no-break space so a wrapped line never strands the
        time alone on its own."""
        suffix = " (دوره بعد)" if next_round else ""
        return (f"{REMINDER_SUMMARY_PREFIX}"
                f"{format_jalali_long(fire_jdate, with_weekday=False)}"
                f"{suffix}،"
                f" ساعت\u00a0{to_persian_digits(clock)}")

    def _daily_hint_text(self, start_jd, end_jd, clock: str) -> str:
        """The daily chain's summary wording: «یادآوری: هر روز از {start}
        تا {end}، ساعت {clock}» - the span the chain still covers, its ends
        in the short day+month form the wording's sentence already dates.
        The prefix is the one every live summary opens on."""
        return (f"{REMINDER_SUMMARY_PREFIX}{REMINDER_DAILY_TEXT}"
                f" از {_jalali_day_month(start_jd)}"
                f" تا {_jalali_day_month(end_jd)}"
                f"، ساعت\u00a0{to_persian_digits(clock)}")

    def _fire_hint_text(self, fire_at: datetime.datetime,
                        next_round: bool = False) -> str:
        """The summary wording for one fire datetime - the jdate/clock core
        above, read off the datetime."""
        return self._fire_hint_text_for_jdate(
            jdatetime.date.fromgregorian(date=fire_at.date()),
            fire_at.strftime('%H:%M'), next_round=next_round)

    def sizeHint(self) -> QSize:
        """The layout's own size hint.

        QWidget's default answers ``layout()->totalSizeHint()``, whose item
        walk reads the pinned stack's hint through a C++ path that bypasses
        the Python ``sizeHint`` override - the answer would follow whichever
        page is up. The layout's own ``sizeHint`` is the same sum through
        the dispatched item hints."""
        if self.layout() is not None:
            return self.layout().sizeHint()
        return super().sizeHint()

    def constrain_wide_text_box(self, height: int) -> None:
        """Cap the wide text box at four lines, yielding its floor if needed."""
        if not self._reminder_single_line:
            return
        layout = self.layout()
        _invalidate_layout_tree(layout)
        layout.activate()
        other_rows = (layout.minimumSize().height()
                      - self.text_edit.minimumHeight())
        four_lines = (self.WIDE_TEXT_MIN_LINES
                      * QFontMetrics(self.text_edit.font()).lineSpacing())
        self.text_edit.setMinimumHeight(
            max(44, min(four_lines, height - other_rows)))
        self.text_edit.setMaximumHeight(four_lines)

    def fitted_height(self, width: int) -> int:
        """The height the editor needs at ``width``.

        The size hint answers for the visible reminder state (the checkbox
        reveals and hides whole rows); the word-wrapped hint line can need
        more at a narrow width than the hint's own natural-width row
        contributed, so the layout's ``heightForWidth`` grows the answer
        when it has one. The layout is activated first: a shape change
        just revealed (or re-texted) the hint line, and measuring against
        a dirty layout answers with the pre-change numbers. The compact
        stack re-settles at this width first - the preset chips' wrap is
        width-dependent, and the pinned stack must hold it before the
        hint is measured. The hosts size their overlays from this - no
        editor-height constant survives in either."""
        if self._reminder_stack is not None:
            margins = self.layout().contentsMargins()
            self._settle_compact_stack_height(
                width - (margins.left() + margins.right()))
        # One invalidate per measure: a picker shape change (the «…»
        # stepper revealing) reflows a child layout, and the outer layout
        # would answer from its cached item hints otherwise - the wide
        # editor would size its reminder row for the one-row picker even
        # after the stepper opened. The invalidation covers the nested
        # section layouts too (see :func:`_invalidate_layout_tree`).
        _invalidate_layout_tree(self.layout())
        self.layout().activate()
        needed = self.sizeHint().height()
        wrapped = self.heightForWidth(width)
        if wrapped >= 0:
            needed = max(needed, wrapped)
        return needed

    def _on_save(self):
        text = self.text_edit.toPlainText().strip()
        if not text:
            return
        # In the manager's add flow a one-time event needs a complete in-range
        # date; an out-of-range year gets the red error border and blocks the
        # save so an unreachable event (e.g. year 3213) can never be created.
        if self.date_row.isVisible() and self.event_date() is None:
            self.date_row._set_year_error(self.date_row._year_is_out_of_range())
            self.year_input.setFocus()
            return
        # A checked reminder whose clock holds a torn value (a half-typed
        # time) must not fold into a silent unchecked save: the checkbox is
        # ticked, the user meant the reminder. The save refuses, surfaces
        # the sub-page in the compact card (the clock lives there - focusing
        # a hidden page would be mute) and puts the cursor in the field.
        # The lead stepper cannot tear - it always holds a whole value - so
        # the clock is the only torn state left.
        if self.reminder_checkbox.isChecked() and self.reminder() is None:
            if self._reminder_stack is not None:
                self._open_reminder_page()
            self.time_field.focus()
            return
        # The disabled «ذخیره» is the visible verdict; a forced save must
        # not emit a reminder that has nothing left to fire.
        if self._late_reminder_blocked():
            return
        self.saved.emit(text, self.recurrence(), self.remove_after_finish_checkbox.isChecked(),
                        self.reminder())
