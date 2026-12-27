"""
Reminder Picker Controls
------------------------

The reminder block's pickers, shared by the event editor's two shapes:
the compact calendar overlay and the event manager's wide editor. The
combo-based pickers they replaced could only offer a fixed option grid
(5-minute minutes, four leads) and needed an "extra item" mechanism for
anything off it; these controls carry the ranges the engine allows - any
minute, any lead 0-30 - and size themselves from the machine's own font
metrics, the same discipline the fitted combos followed.

Pieces:
- :class:`ReminderPanel`: the whole reminder block under its two section
  headings («چند روز قبل؟» / «چه ساعتی؟») - the one widget both editor
  shapes compose, so the rows exist once and cannot drift apart.
- :class:`LeadChipPicker`: one row of pill chips («همان روز · ۱ روز ·
  ۲ روز · ۱ هفته») that stays visible in every state, plus a «…» chip
  that stands for the leads the presets do not cover: picking it opens
  a days-only stepper - − [number box] «روز قبل» + with a digits-only
  box, hold-to-repeat buttons and wheel/page/arrow stepping - below the
  chips in the compact card and inline at the row's reading end in the
  wide editor, where the control column has the width and the picker
  keeps one constant height - and the chip itself becomes the selected
  value chip («۱۵ روز») while the lead is not a preset; picking any
  preset chip hides the stepper again. The picker only NAMES the firable
  ceiling a refused attempt ran into
  (:meth:`LeadChipPicker.limit_message`); the
  editor's summary line hosts the wording, so no row is spent on it.
  A lead whose fire time is spent hides outright instead of greying -
  the chip the picker holds refuses to hide, so a stored value always
  stays readable.
- :class:`TimeField`: the segmented clock (Persian digits, LTR reading) -
  two 2-digit cells and a fixed colon over one shared entry machine; any
  minute 00-59.
- :class:`TimePresetRow`: quick clock chips with meaning captions
  («صبح ۰۸:۰۰ · ظهر ۱۲:۰۰ · عصر ۱۸:۰۰»).
- :class:`DailySwitchRow`: the «هر روز یادآوری کن» switch with its live
  span line («از N روز قبل تا روز رویداد»).

The wording owners stay here: :func:`reminder_lead_label` (the full
wording the manager's rows and the summaries share),
:func:`reminder_lead_short_label` (the chips' captions) and
:func:`reminder_summary_text` (the pill's caption).
"""
from typing import List, Optional, Tuple

from PySide6.QtCore import (QEvent, QPoint, QRect, QSize, Qt, Signal,
                            QRegularExpression, QTimer)
from PySide6.QtGui import QFont, QFontMetrics, QKeySequence, \
    QRegularExpressionValidator
from PySide6.QtWidgets import (QApplication, QButtonGroup, QHBoxLayout,
                               QLabel, QLayout, QLayoutItem, QLineEdit,
                               QSizePolicy, QVBoxLayout, QWidget)

from config import APP_CONFIG
from utils.date_utils import from_persian_digits, to_persian_digits
from utils.display_text import RLM, strip_marks
from utils.event_io import (REMINDER_DAILY_FIELD, REMINDER_MAX_DAYS_BEFORE,
                            normalize_reminder)
from utils.ui_helpers import (KEYBOARD_FOCUS_PROPERTY, KeyboardFocusRingMixin,
                              error_color, focus_ring_ink,
                              keyboard_focus_ring_css, muted_ink,
                              palette_on_accent_text)
from .arrow_navigation import ArrowMember
from .checkbox import CustomCheckbox
from .tooltip import TooltipButton

# The preset leads (days_before values) the chips spell: «همان روز», «۱ روز»,
# «۱ هفته». A stored lead outside this set is NOT reshaped: the stepper opens
# on the exact value instead. Every preset chip always shows - no chip is ever
# dropped for width (the row shaves its padding instead) and none is hidden
# for a value (only the exact preset lights one).
LEAD_PRESETS: Tuple[int, ...] = (0, 1, 7)
# The picker's cap verdict for a recurring event: a lead whose fire date
# this round has already passed is not spent - it arms for the next round -
# so every lead 0..30 stays pickable. One past the engine's own range, so no
# real date-imposed cap can collide with it while `_firable_ceiling()` still
# answers the engine's 30.
LEAD_CAP_ALL = REMINDER_MAX_DAYS_BEFORE + 1
# The chip that stands for every lead the presets do not cover; clicking it
# swaps the chip row for the stepper.
CUSTOM_LEAD_CAPTION = "…"
# The «…» chip's tooltip and accessible name: its caption is punctuation,
# so the name has to say what it is.
CUSTOM_CHIP_NAME = "انتخاب روز دلخواه"
# The stepper's number box carries no caption of its own («روز قبل» rides the
# row beside it), so its purpose is the one name a reader needs; the digits it
# holds are the value, and a value is not a name.
LEAD_BOX_ACCESSIBLE_NAME = "تعداد روز قبل از رویداد"
# The panel's two section headings, in the editor's two shapes alike.
LEAD_SECTION_TEXT = "چند روز قبل؟"
TIME_SECTION_TEXT = "چه ساعتی؟"
# Quick clock chips as (canonical "HH:MM", meaning caption) pairs; the
# chip caption joins them («صبح ۰۸:۰۰»).
TIME_PRESETS: Tuple[Tuple[str, str], ...] = (("08:00", "صبح"),
                                             ("12:00", "ظهر"),
                                             ("18:00", "عصر"))
# The «هر روز» mark: the one daily wording every surface that describes a
# daily reminder shares (the summary pill's prefix, the editor's summary
# clause, the manager row's chip and its tooltip).
REMINDER_DAILY_TEXT = "هر روز"
# The one prefix every reminder sentence opens on - the editor's live
# summary line and the manager chip's sentence alike - so the two surfaces
# read as one label.
REMINDER_SUMMARY_PREFIX = "یادآوری: "
# The panel's vertical rhythm: one consistent gap between the section
# groups, a small gap between a heading and its control - the pair reads
# as one group, the section gap separates the groups.
SECTION_GAP_PX = 7
HEADING_GAP_PX = 3


def reminder_lead_label(days_before: int) -> str:
    """Persian wording of a reminder lead: «همان روز» / «N روز قبل» / «N هفته قبل».

    The one wording owner for every surface that names a lead (the
    stepper's readout, the summary pill, the manager's row), so a lead
    never reads differently in two places.

    The RLM is load-bearing in any caption whose paragraph base derives
    from the string: digits are not strong characters, so the unmarked
    wording rendered with the number at the wrong end in the old combo
    pills (pixel-probed) and would in any button caption today. Zero-width,
    so labels laid out in an explicitly RTL widget render identically
    with or without it.
    """
    if days_before == 0:
        return "همان روز"
    if days_before % 7 == 0:
        body = f"{to_persian_digits(days_before // 7)} هفته قبل"
    else:
        body = f"{to_persian_digits(days_before)} روز قبل"
    return RLM + body


def reminder_lead_short_label(days_before: int) -> str:
    """The chip caption of a reminder lead: «همان روز» / «۱ روز» / «۱ هفته».

    The full wording's « قبل» tail is the part the chips drop - the count
    and its unit stay, so the row reads as a choice of distance. The RLM
    rides along from :func:`reminder_lead_label` (a digit-leading caption
    needs it; «همان روز» does not, exactly as there)."""
    if days_before == 0:
        return "همان روز"
    return reminder_lead_label(days_before).removesuffix(" قبل")


def lead_days_caption(days_before: int) -> str:
    """The custom chip's value caption: the lead in days alone («۲۸ روز»).

    The custom chip always spells days: a week wording there would have to
    be swapped for days as soon as the value left a multiple of seven, and
    the row's one line is fitted on the widest caption the range can
    spell. The preset chips keep their own week wording («۱ هفته»)."""
    return RLM + to_persian_digits(days_before) + " روز"


def daily_span_label(days_before: int) -> str:
    """The daily chain's span wording: «از N روز قبل تا روز رویداد».

    The one owner for every surface that names the span a «هر روز» chain
    covers (the editor's switch row and the manager chip's tooltip), so the
    two can never word it differently. The paragraph opens on the strong
    «از», so the lead's RLM mark has nothing to hold here and stays out of
    the text (and out of the accessible names built from it)."""
    lead = strip_marks(reminder_lead_label(days_before))
    return f"از {lead} تا روز رویداد"


def reminder_chip_sentence(reminder) -> str:
    """The chip's one full sentence: the manager row's tooltip and the
    accessible name its segments share.

    The plain wording spells the lead against the EVENT - bare «۲ روز قبل»
    read as if counted from today, while «همان روز» already says its day and
    suffices. A daily chain names the whole span it repeats over through
    :func:`daily_span_label`, the same owner the editor's switch row reads,
    so the two surfaces cannot word it differently.

    The clock joins «ساعت» the way the editor's summary line joins it -
    «، ساعت» and a no-break space - so a wrapped tooltip never strands the
    time on a line of its own. The lead's bidi mark is display-only and
    stays out of the sentence, and with it out of the accessible names.

    ``None`` or a malformed reminder answers an empty string: a row without
    a chip must not wear a sentence about one.
    """
    canonical = normalize_reminder(reminder)
    if canonical is None:
        return ""
    days = canonical["days_before"]
    if days > 0 and canonical.get(REMINDER_DAILY_FIELD):
        body = f"{REMINDER_DAILY_TEXT} {daily_span_label(days)}"
    else:
        body = strip_marks(reminder_lead_label(days))
        if days > 0:
            body += " از رویداد"
    return (f"{REMINDER_SUMMARY_PREFIX}{body}، "
            f"ساعت\u00a0{to_persian_digits(canonical['time'])}")


def lead_limit_message(cap: int) -> str:
    """The limit line's wording for a firable ceiling ``cap``: the number
    the box may not pass, in Persian digits.

    An event soon enough to spend leads says so - «تا رویداد فقط ۵ روز
    مانده است.» - while the engine's own full range is the plain
    «حداکثر ۳۰ روز قبل ممکن است.». ``cap`` is never None here: the
    caller only asks when the ceiling exists (a dead date's verdict
    lives in the editor's summary line)."""
    if cap < REMINDER_MAX_DAYS_BEFORE:
        return f"تا رویداد فقط {to_persian_digits(cap)} روز مانده است."
    return (f"حداکثر {to_persian_digits(REMINDER_MAX_DAYS_BEFORE)}"
            " روز قبل ممکن است.")


def reminder_summary_text(reminder) -> str:
    """The one-line summary of a reminder: «۲ روز قبل، ۰۹:۰۰».

    The compact editor's summary pill shows this; the lead half rides the
    shared wording owner. A daily chain prefixes «هر روز» - the pill
    summarizes the reminder's shape, and the chain is part of it.
    ``None`` or a malformed reminder answers an empty string - the pill
    reads as the checkbox's verdict instead."""
    canonical = normalize_reminder(reminder)
    if canonical is None:
        return ""
    lead = reminder_lead_label(canonical["days_before"])
    if canonical.get(REMINDER_DAILY_FIELD):
        lead = f"{REMINDER_DAILY_TEXT}، {lead}"
    return f"{lead}، {to_persian_digits(canonical['time'])}"


def reminder_summary_short_text(reminder) -> str:
    """The pill's short caption: «هر روز · ۷ روز» for a chain.

    A daily chain's full wording names the flag, the lead AND the clock,
    and that span is what clips at the compact card's fixed width - so the
    caption keeps the two facts the pill's job is to promise (the chain
    and its remaining distance) and the full wording rides the summary
    line and the accessible name. A plain reminder's full form already
    fits, and a same-day lead is no chain at all (the switch row hides
    and unchecks), so both read the full form. ``None`` or a malformed
    reminder answers an empty string - the pill reads as the checkbox's
    verdict instead."""
    canonical = normalize_reminder(reminder)
    if canonical is None:
        return ""
    if not canonical.get(REMINDER_DAILY_FIELD) or canonical["days_before"] == 0:
        return reminder_summary_text(canonical)
    lead = strip_marks(reminder_lead_short_label(canonical["days_before"]))
    # The mark rides the chip wording because a chip caption is
    # digit-leading; here «هر روز» opens the string and owns the paragraph
    # base, so the mark would ride for nothing.
    return f"{REMINDER_DAILY_TEXT} · {lead}"


def reminder_span_color(palette) -> str:
    """The daily row's span line ink: the theme's quiet grey floored against
    the card's own fill, so the muted line stays readable on every registered
    theme (dark and light) without promoting it to the primary text color."""
    return muted_ink(palette, palette["BACKGROUND_COLOR"])


class FlowLayout(QLayout):
    """A wrapping row: items flow in reading order and wrap like text.

    The chip sets wrap with the host's width and the machine's own font
    raster - the reason the fixed combo rows gave way to chips: a row
    built for one host's raster cannot know how wide «صبح ۰۸:۰۰» renders
    on another. Under an RTL parent the flow mirrors, so the first item
    sits at the reading edge and the wrap fill runs the same way.

    Hidden widgets are skipped in every measure and placement: a host
    that hides its chips (the lead picker's cap verdict) must not leave
    their slots behind as gaps.
    """

    def __init__(self, parent=None, spacing: int = 4):
        super().__init__(parent)
        self._items: List[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    @staticmethod
    def _shown(item: QLayoutItem) -> bool:
        widget = item.widget()
        return widget is None or not widget.isHidden()

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._flow(QRect(0, 0, max(0, width), 0), True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._flow(rect, False)

    def sizeHint(self) -> QSize:
        # The one-line width is the reference: a layout's total size hint
        # raises its height through heightForWidth measured at the hint's
        # own width, and this layout's minimum width is the widest single
        # item - asking hfw there stacks every chip into one column. The
        # wrapped height belongs to heightForWidth at the host's real
        # width, which the parents' hfw paths and the editor's stack
        # settle ask directly.
        width = self.ideal_width()
        return QSize(width, self._flow(QRect(0, 0, width, 0), True))

    def ideal_width(self) -> int:
        """The width one line of every shown item needs."""
        margins = self.contentsMargins()
        total = margins.left() + margins.right()
        first = True
        for item in self._items:
            if not self._shown(item):
                continue
            if not first:
                total += self.spacing()
            total += item.sizeHint().width()
            first = False
        return max(1, total)

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            if not self._shown(item):
                continue
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(),
                            margins.top() + margins.bottom())

    def _flow(self, rect: QRect, test: bool) -> int:
        """Walk the shown items in reading order, wrapping at the right edge.

        ``test`` answers the height at ``rect``'s width without moving
        anything (the ``heightForWidth`` path); the real pass also mirrors
        every line under an RTL parent.
        """
        margins = self.contentsMargins()
        spacing = self.spacing()
        left = rect.x() + margins.left()
        right = rect.right() - margins.right()
        content_width = max(1, rect.width() - margins.left() - margins.right())
        x = left
        y = rect.y() + margins.top()
        line_height = 0
        placed: List[tuple] = []
        for item in self._items:
            if not self._shown(item):
                continue
            hint = item.sizeHint()
            # An item ending exactly at the content's last column fits:
            # ``right`` is inclusive, so the wrap test is against one past
            # it (the presets row's own ideal width once wrapped its last
            # chip by exactly this column).
            if placed and x + hint.width() > right + 1:
                x = left
                y += line_height + spacing
                line_height = 0
            placed.append((item, x, y))
            x += hint.width() + spacing
            line_height = max(line_height, hint.height())
        height = y + line_height - rect.y() + margins.bottom()
        if test:
            return height
        rtl = (self.parentWidget() is not None
               and self.parentWidget().layoutDirection() == Qt.LayoutDirection.RightToLeft)
        for item, ix, iy in placed:
            width = item.sizeHint().width()
            gx = ix
            if rtl:
                # Mirror the offset within the content band, so the line's
                # first item sits at the reading edge.
                gx = left + content_width - ((ix - left) + width)
            item.setGeometry(QRect(QPoint(gx, iy),
                                   QSize(width, item.sizeHint().height())))
        return height


class _ChipButton(KeyboardFocusRingMixin, TooltipButton):
    """One chip: a pill-shaped caption button with the themed tooltip.

    The chip recipe's focus ring is keyboard-only (the shared ring mixin's
    property gates the ``:focus`` clause), so a click never outlines it.
    ``StrongFocus`` is what makes a click land ON the chip: with Tab-only
    focus the click left the keyboard on the scrolling page host, and the
    next Tab walked out of the picker from there. In an exclusive group Qt
    keeps the unchecked chips click-focusable and the checked one tab-reachable,
    so the row is still one Tab stop and the arrows are its walk.
    """

    def __init__(self, caption: str, parent=None):
        super().__init__(caption, parent)
        self.setCheckable(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # QAbstractButton::focusInEvent calls fixFocusPolicy(), which
        # overwrites the exclusive group's selection-derived policies. The
        # picker restores them after native focus settles (see below).
        self._restore_focus_policies = None

    def focusInEvent(self, event):
        super().focusInEvent(event)
        restore = self._restore_focus_policies
        if callable(restore):
            restore()

    def keyPressEvent(self, event):
        """Enter picks the chip like Space does.

        A plain button only consumes Return inside a dialog (its
        auto-default rule); these chips live in the card and the wide
        editor's form, so the key fell through to the editor above - where
        it now means «تأیید» on the reminder page. A focused chip must answer
        the one key every user tries on a button, and a held key must stay
        consumed without activating again.
        """
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)


_CHIP_HEIGHT_PX = 26
_CHIP_PADDING_PX = 10
# The clock presets' tighter padding: at the shared 10px the widest preset
# overflows the compact panel's one line, so the presets shave their own
# padding to stay a single row with their edges level.
_PRESET_PADDING_PX = 7
_CHIP_FONT_PX = 12

# The stepper's hold-to-repeat ramp: the first repeat waits the delay, each
# later one rides the next interval, the last entry held. The schedule was
# sized against the spec's «reaching 30 from 2 takes about 2 seconds»: the
# first step lands on the press, and the ramp's sum carries the remaining 27
# steps in ~1.9 s - slow enough to steer, fast enough to travel.
STEPPER_HOLD_DELAY_MS = 300
STEPPER_REPEAT_INTERVALS_MS = (240, 180, 130, 90, 60, 40)

# How long the ceiling's notice stands on the summary line. It answers the
# attempt the user just made, so it must not outlive the moment: any other
# action in the panel ends it sooner, and this is the outside bound - long
# enough to read the sentence, short enough that it never becomes the card's
# own verdict.
LIMIT_NOTICE_MS = 4000


def chip_width_for_caption(caption: str, padding_px: Optional[int] = None) -> int:
    """The width a chip needs for ``caption`` on this machine's raster.

    Measured with the same pixel size the chip stylesheet paints in, with
    a safety factor for the per-platform raster differences the fitted
    combos answered the same way. ``padding_px`` matches the stylesheet
    padding the chip will actually paint with (the presets use their own
    tighter figure)."""
    if padding_px is None:
        padding_px = _CHIP_PADDING_PX
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(_CHIP_FONT_PX)
    font.setBold(True)
    metrics = QFontMetrics(font)
    return int(metrics.horizontalAdvance(caption) * 1.12) + 2 * padding_px + 2


def _chip_stylesheet(padding_px: Optional[int] = None,
                     font_family: Optional[str] = None,
                     radius_px: Optional[int] = None,
                     ground: Optional[str] = None) -> str:
    """The shared chip recipe: pill border, accent when checked, hover wash,
    grey when disabled (the stepper's end-of-range buttons' own look), and
    a keyboard-only focus ring - the recipe's base 1px border just swaps
    its color, so no chip ever changes size. ``padding_px`` must match
    the width the chip was measured with. ``font_family`` swaps the
    caption font: the stepper's step buttons carry FontAwesome glyphs
    (the private-use code points fall back badly under the app font), so
    they pass the bundled FA family the app already ships. ``radius_px``
    is the pill's corner radius; the 24x24 step buttons pass half their own
    size so they stay circles (the chips' 26px height default would leave a
    rounded square)."""
    if padding_px is None:
        padding_px = _CHIP_PADDING_PX
    if font_family is None:
        font_family = APP_CONFIG.FONT_FAMILY
    palette = APP_CONFIG.get_current_palette()
    surface = ground if ground is not None else palette['BACKGROUND_COLOR']
    radius = _CHIP_HEIGHT_PX // 2 if radius_px is None else radius_px
    return (
        "QPushButton {"
        f" color: {palette['TEXT_COLOR']}; background-color: {palette['INPUT_BG_COLOR']};"
        f" border: 1px solid {palette['CALENDAR_BORDER_COLOR']};"
        f" border-radius: {radius}px; padding: 0 {padding_px}px;"
        f" font-family: '{font_family}'; font-size: {_CHIP_FONT_PX}px;"
        " font-weight: bold; }"
        f"QPushButton:hover {{ background-color: {palette['HOVER_BG']}; }}"
        "QPushButton:checked {"
        f" background-color: {palette['ACCENT_COLOR']};"
        f" color: {palette_on_accent_text(palette)};"
        f" border-color: {palette['ACCENT_COLOR']}; }}"
        "QPushButton:disabled {"
        f" color: {palette['GREY_COLOR']}; background-color: transparent;"
        f" border-color: {palette['CALENDAR_BORDER_COLOR']}; }}"
        + keyboard_focus_ring_css("QPushButton", palette,
                                  fill=palette['INPUT_BG_COLOR'], ground=surface)
        # A checked chip's fill IS the accent, and its resting border is the
        # accent too - the generic ring would merely repaint that same line.
        + (f"QPushButton[{KEYBOARD_FOCUS_PROPERTY}=\"true\"]:focus:checked "
           f"{{ border-color: "
           f"{focus_ring_ink(palette['ACCENT_COLOR'], surface)}; }}"))


class _HoldStepButton(_ChipButton):
    """A stepper button that owns every way it is worked.

    A mouse-down or a Space key-down starts the hold (the picker's ramp
    timer carries the repeats with acceleration) and Enter is a one-shot
    commit; the stock ``pressed``/``released``/``clicked`` never fire for
    those, so no path double-steps and no release-position bookkeeping
    exists. A programmatic ``click()`` stays on the stock signal - the
    picker keeps its ``clicked`` wiring as the abstract activate-once path.
    """

    hold_started = Signal()
    hold_stopped = Signal()
    commit_requested = Signal()

    def _cancel_hold(self) -> None:
        """End a hold whose release will no longer reach this button."""
        if self.isDown():
            self.setDown(False)
            self.hold_stopped.emit()

    def focusOutEvent(self, event):
        self._cancel_hold()
        super().focusOutEvent(event)

    def hideEvent(self, event):
        self._cancel_hold()
        super().hideEvent(event)

    def mousePressEvent(self, event):
        # A press on a button that already holds keyboard focus never
        # re-enters focusInEvent; the mixin's clear rides here because the
        # left branch below consumes the event without chaining.
        self._apply_keyboard_focus(False)
        if event.button() == Qt.MouseButton.LeftButton:
            self.cancel_pending_tooltip()
            self.setDown(True)
            self.hold_started.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isDown():
            self.setDown(False)
            self.hold_stopped.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.setDown(True)
            self.hold_started.emit()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.commit_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if (event.key() == Qt.Key.Key_Space and not event.isAutoRepeat()
                and self.isDown()):
            self.setDown(False)
            self.hold_stopped.emit()
            event.accept()
            return
        super().keyReleaseEvent(event)


class _ValueEdit(KeyboardFocusRingMixin, QLineEdit):
    """The stepper's number box: digits only, Persian on screen.

    The box holds at most two digits; the validator accepts Persian,
    Arabic-Indic and Latin input and the picker shows Persian digits
    (the app-wide display convention). Focus selects all, so the first
    digit replaces the value; Enter asks the picker to commit and a
    focus-out commits too - the picker's live clamp already kept the
    shown value in range, so there is no torn state to revert (the old
    revert was the click-to-type wording's rule, not the box's).
    Up/Down step one day and PageUp/PageDown a week; the wheel is the
    stepper row's, via the picker's event filter.
    """

    commit_requested = Signal()
    step_requested = Signal(int)
    focus_left = Signal()

    def mousePressEvent(self, event):
        # This box owns its press and never chains, so the stale-ring clear
        # the mixin's own press handler does has to be done here.
        self._apply_keyboard_focus(False)
        if not self.hasFocus():
            self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.selectAll()
        event.accept()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.selectAll()

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.commit_requested.emit()
            event.accept()
            return
        if key == Qt.Key.Key_Up:
            self.step_requested.emit(1)
            event.accept()
            return
        if key == Qt.Key.Key_Down:
            self.step_requested.emit(-1)
            event.accept()
            return
        if key == Qt.Key.Key_PageUp:
            self.step_requested.emit(7)
            event.accept()
            return
        if key == Qt.Key.Key_PageDown:
            self.step_requested.emit(-7)
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.focus_left.emit()


class LeadChipPicker(QWidget):
    """One row of lead chips, always visible, plus the «…» stepper.

    The chips are the preset leads of :data:`LEAD_PRESETS`; the «…» chip
    stands for every lead they do not cover. Picking it opens a
    days-only stepper - − [number box] «روز قبل» +, its box digits-only,
    its buttons hold-to-repeat, the row wheel- and arrow-stepped - over
    the leads that can still fire (the editor's ceiling,
    :meth:`set_lead_cap`), and the «…» chip becomes the selected value
    chip («۱۵ روز») for as long as the lead is not a preset; picking any
    preset chip hides the stepper again. The wide editor puts the
    stepper inline at the row's reading end - the control column has
    the width, so the picker keeps one constant height - while the
    compact card opens it below the chips and re-fits the card through
    ``stepper_mode_changed``. The picker
    only NAMES the ceiling while the box's value sits at or above it
    (:meth:`limit_message`); the editor's summary line hosts that
    wording, so the one line it replaces is not spent on a second row. A lead
    whose fire time is spent hides outright instead of greying - a
    dimmed row invites a pick that arms nothing - while the chip the
    picker holds refuses to hide: a stored value always stays readable
    and the editor's summary line carries its verdict. Width never hides
    a chip: the row fits itself by shaving the chips' padding evenly
    (:meth:`_fit_chip_padding`), so every firable preset stays on the one
    line at any card width.

    ``changed`` fires for user actions only - programmatic writes through
    :meth:`set_value` stay silent, the way the editor's guarded writes
    expect.
    """

    changed = Signal()
    # The stepper's visibility flip for the below-the-chips shape only:
    # the compact card's height moves with it, so it is the editors'
    # re-fit hook. The inline (wide) shape keeps one constant height and
    # re-plans the chip row instead - it never emits this, because a
    # re-fit would be answering a height that did not move.
    stepper_mode_changed = Signal(bool)
    # The ceiling verdict's flip (a refused attempt's set or release):
    # the picker shows no line of its own, so the editor re-derives its
    # summary through this - a live clamp mid-typing re-words the card at
    # once, and a fresh stepper session silences the older refusal.
    limit_state_changed = Signal()

    CHIP_HEIGHT_PX = _CHIP_HEIGHT_PX
    # The step buttons take the value box's own 24px width (two widest
    # Persian digits plus padding and border), not the chips' height.
    STEP_BUTTON_SIZE_PX = 24

    def __init__(self, parent=None, inline_stepper: bool = False):
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self._inline_stepper = inline_stepper
        self._writing = False
        self._stepper_open = False
        self._days = 0
        # The chips' air, shaved by the row's fit pass: the design padding
        # while the row fits its width, less when a narrow card would
        # otherwise wrap it. Every width the picker measures - the chips,
        # the custom chip, the inline value chip - reads this, and the
        # stylesheet paints it, so a fit can never clip a caption.
        self._chip_padding = _CHIP_PADDING_PX
        # The widest caption the custom chip can spell («۳۰ روز»-class): the
        # row's fit measures it rather than the caption on show, so stepping
        # the value never re-fits (and re-pads) the row under the cursor.
        caption_font = QFont(APP_CONFIG.FONT_FAMILY)
        caption_font.setPixelSize(_CHIP_FONT_PX)
        caption_font.setBold(True)
        caption_metrics = QFontMetrics(caption_font)
        self._widest_value_caption = max(
            (lead_days_caption(days)
             for days in range(2, REMINDER_MAX_DAYS_BEFORE + 1)),
            key=caption_metrics.horizontalAdvance)
        # The box's own reentry guard: the live clamp rewrites the shown
        # text, and the rewrite's textChanged must not re-parse itself.
        self._box_writing = False
        # The hold-to-repeat state: the button and delta of the press in
        # flight, the ramp index, and the receiver-aware child timer that
        # carries the repeats (never a static singleShot - it must die with
        # this picker).
        self._hold_button = None
        self._hold_delta = 0
        self._hold_index = -1
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._fire_hold)
        # The ceiling starts at the engine's own range: the editor's first
        # hint refresh narrows it to the leads that can actually fire.
        self._cap: Optional[int] = REMINDER_MAX_DAYS_BEFORE
        # The last ceiling wording this picker named, None while silent:
        # the editor's summary host re-words on a flip only.
        self._limit_message: Optional[str] = None
        # Whether the user has tried to pass the firable ceiling since
        # the stepper last opened - the ONE input to the notice, so a
        # valid value (the ceiling itself included) never wears a warning.
        self._limit_attempted = False
        # The notice's own clock: a refusal answers the move that just
        # happened, so it expires by itself when the user does nothing else
        # (every other action in the panel ends it at once). A child timer,
        # like the hold's - it must die with the picker.
        self._limit_timer = QTimer(self)
        self._limit_timer.setSingleShot(True)
        self._limit_timer.setInterval(LIMIT_NOTICE_MS)
        self._limit_timer.timeout.connect(self._expire_limit_attempt)
        # The width the row plans against, from the resize that carried it;
        # None until one arrives - an unshown widget plans with no drops.
        self._planned_width: Optional[int] = None

        self._chips_host = QWidget(self)
        # One line, always: the row is fitted by shaving the chips' padding
        # (:meth:`_fit_chip_padding`), never by letting the flow wrap - a
        # wrapped row would raise the picker's height, and a taller page is
        # what raises the scroll area's rail, whose width then narrows the
        # picker and re-fits it again. The host's constant height is what
        # keeps that loop from existing at all.
        self._chips_host.setFixedHeight(self.CHIP_HEIGHT_PX)
        self._chips_flow = FlowLayout(self._chips_host, spacing=4)
        self._chips: dict = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._chip_widths = {}
        for days in LEAD_PRESETS:
            chip = self._make_chip(days)
            self._chips[days] = chip
            self._chips_flow.addWidget(chip)
        self._custom_chip = _ChipButton(CUSTOM_LEAD_CAPTION)
        self._custom_chip._restore_focus_policies = self._sync_chip_focus_policies
        self._custom_chip.setCheckable(True)
        self._custom_chip.setFixedHeight(self.CHIP_HEIGHT_PX)
        self._custom_chip_width = chip_width_for_caption(
            CUSTOM_LEAD_CAPTION, self._chip_padding)
        # The «…» width is the chip's resting shape: the value chip's
        # relabel re-derives its own width and returns to this one when a
        # preset takes the selection back.
        self._custom_chip_rest_width = self._custom_chip_width
        self._custom_chip.setFixedWidth(self._custom_chip_width)
        self._custom_chip.setToolTip(CUSTOM_CHIP_NAME)
        self._custom_chip.setAccessibleName(CUSTOM_CHIP_NAME)
        self._group.addButton(self._custom_chip)
        self._custom_chip.toggled.connect(self._on_chip_toggled)
        self._chips_flow.addWidget(self._custom_chip)
        # «همان روز» opens selected, before any listener exists: one chip is
        # always on, so a freshly ticked checkbox never tears - the stepper
        # is a refinement of the current choice, not the resting state.
        self._chips[LEAD_PRESETS[0]].setChecked(True)
        self._sync_chip_focus_policies()
        self._build_stepper()

        layout = QHBoxLayout(self) if inline_stepper else QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # The gap exists only while both rows show (a hidden widget takes
        # no slot and no spacing): the closed picker is one chip line. In
        # the inline shape it is the gap between the chips and the stepper.
        layout.setSpacing(4)
        layout.addWidget(self._chips_host)
        layout.addWidget(self._stepper)
        if inline_stepper:
            # The chips stay at the reading edge and the stepper sits at
            # the row's end; the stretch is the free width the control
            # column carries, so neither ever floats mid-row.
            layout.addStretch(1)
        # The height follows the open state (the stepper row shows below
        # the chips) instead of the old fixed one-line height, and the
        # vertical Fixed policy keeps a roomier parent layout from
        # stretching it. The inline shape has one height in both states;
        # the plan moves the chips' width, never the row's height.
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Fixed)
        self._plan_row()

    def arrow_members(self) -> List[ArrowMember]:
        """The chip row in visual left-to-right order, for the arrow map.

        The flow lays its items in reading order and mirrors under RTL, so
        the first-added preset sits at the RIGHT edge: reading the row left
        to right reverses both the presets and the custom chip's place at
        their end.

        ``tab_chain=False``: the chips are one exclusive group, so Qt keeps
        only the checked one in the Tab chain (radio semantics) - the arrows
        are how a keyboard moves inside such a group, and every chip must be
        a target for them.
        """
        return [ArrowMember(chip, tab_chain=False)
                for chip in (self._custom_chip,
                             *(self._chips[days]
                               for days in reversed(LEAD_PRESETS)))]

    def stepper_arrow_members(self) -> List[ArrowMember]:
        """The stepper's buttons in visual left-to-right order.

        «−» leads the row's reading order under RTL, so it sits at the RIGHT
        edge - «+» is the leftmost control.

        The value box between them is deliberately NOT a member: it is a text
        field, and this app keeps text fields out of the arrow graph so the
        caret keys stay theirs. Tab is how the box is
        reached, and inside it ↑/↓ step the lead.
        """
        return [ArrowMember(self._plus_button),
                ArrowMember(self._minus_button)]

    def _make_chip(self, days: int) -> _ChipButton:
        chip = _ChipButton(reminder_lead_short_label(days))
        chip._restore_focus_policies = self._sync_chip_focus_policies
        chip.setCheckable(True)
        chip.setFixedHeight(self.CHIP_HEIGHT_PX)
        self._chip_widths[days] = chip_width_for_caption(chip.text(),
                                                         self._chip_padding)
        chip.setFixedWidth(self._chip_widths[days])
        chip.days = days
        self._group.addButton(chip)
        chip.toggled.connect(self._on_chip_toggled)
        chip.clicked.connect(self._on_chip_clicked)
        return chip

    def _build_stepper(self) -> None:
        """The «…» state's block, below the chips: − [box] «روز قبل» + at
        the reading edge, one row and nothing else (the ceiling's wording
        rides the summary line, so no reserved label row is spent on it).
        The box is digits-only (Persian, Arabic-Indic and Latin accepted,
        Persian shown), the buttons hold-repeat with acceleration, and
        the wheel anywhere on the row steps too."""
        self._stepper = QWidget(self)
        row_layout = QHBoxLayout(self._stepper)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)
        self._minus_button = _HoldStepButton(APP_CONFIG.FAS.FA_MINUS)
        self._plus_button = _HoldStepButton(APP_CONFIG.FAS.FA_PLUS)
        for button in (self._minus_button, self._plus_button):
            # The chips carry the cursor and the Tab policy; the ring is the
            # chip recipe's keyboard-only one.
            button.setFixedSize(self.STEP_BUTTON_SIZE_PX, self.STEP_BUTTON_SIZE_PX)
        self._minus_button.setAccessibleName("یک روز کمتر")
        self._plus_button.setAccessibleName("یک روز بیشتر")
        # `clicked` is the abstract activate-once path (a programmatic
        # click, Enter); a real press goes through the hold machinery so a
        # held button repeats - the press owns the first step, the ramp
        # carries the rest.
        self._minus_button.clicked.connect(lambda: self._step(-1))
        self._plus_button.clicked.connect(lambda: self._step(1))
        self._minus_button.commit_requested.connect(lambda: self._step(-1))
        self._plus_button.commit_requested.connect(lambda: self._step(1))
        self._minus_button.hold_started.connect(
            lambda: self._start_hold(-1, self._minus_button))
        self._plus_button.hold_started.connect(
            lambda: self._start_hold(1, self._plus_button))
        self._minus_button.hold_stopped.connect(self._stop_hold)
        self._plus_button.hold_stopped.connect(self._stop_hold)
        self._value_edit = _ValueEdit()
        self._value_edit.setAccessibleName(LEAD_BOX_ACCESSIBLE_NAME)
        self._value_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._value_edit.setFixedHeight(self.CHIP_HEIGHT_PX)
        self._value_edit.setFixedWidth(self._value_width())
        # The warning border's state exists from the start (a stylesheet
        # property reads absence and false alike, but the verdict compares
        # against it - one explicit initial value keeps that honest).
        self._value_edit.setProperty("limitHit", False)
        self._value_edit.setValidator(QRegularExpressionValidator(
            QRegularExpression("^[0-9۰-۹٠-٩]{0,2}$")))
        self._value_edit.commit_requested.connect(self._commit_typed)
        self._value_edit.step_requested.connect(self._step)
        self._value_edit.textChanged.connect(self._on_box_changed)
        self._value_edit.focus_left.connect(self._commit_typed)
        self._lead_word_label = QLabel("روز قبل")
        row_layout.addWidget(self._minus_button)
        row_layout.addWidget(self._value_edit)
        row_layout.addWidget(self._lead_word_label)
        row_layout.addWidget(self._plus_button)
        row_layout.addStretch(1)
        # The wheel belongs to the whole row: every child ignores it, so the
        # stepper's own filter is the one handler it needs.
        self._stepper.installEventFilter(self)
        self._stepper.hide()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._stepper and event.type() == event.Type.Wheel:
            # Wheel up steps the lead up (QSpinBox's direction): more days
            # before the event.
            self._step(1 if event.angleDelta().y() > 0 else -1)
            return True
        return super().eventFilter(watched, event)

    def _value_width(self) -> int:
        """The box's one width: the widest two-digit figure the range can
        show (two widest Persian digits), so a step never re-widens the
        row - the digits' widths differ, «۱۰» is narrower than «۳۰»."""
        font = QFont(APP_CONFIG.FONT_FAMILY)
        font.setPixelSize(_CHIP_FONT_PX)
        font.setBold(True)
        metrics = QFontMetrics(font)
        widest = max(metrics.horizontalAdvance(d) for d in "۰۱۲۳۴۵۶۷۸۹")
        return int(widest) * 2 + 8

    # --- selection ----------------------------------------------------------

    def set_value(self, days: int) -> None:
        """Select ``days``, silently (a programmatic write).

        A preset lands on its chip and the stepper hides; anything else
        rides the «…» chip - relabeled to the value, «۱۵ روز» - with the
        stepper open below it: a stored lead never reads as a different
        one, and it stays editable in place."""
        self._writing = True
        try:
            days = max(0, min(int(days), REMINDER_MAX_DAYS_BEFORE))
            self._days = days
            self._release_limit_attempt()
            # The shape verdict lands before the chips read it: the value
            # chip's width depends on whether the stepper is open.
            self._stepper_open = days not in LEAD_PRESETS
            self._sync_chips()
            self._refresh_stepper()
            self._swap_rows()
            self._plan_row()
        finally:
            self._writing = False

    def value(self) -> int:
        """The selected lead in days.

        ``_days`` is the one source of truth - the checked chip mirrors it
        (the value chip for a lead the presets do not cover) and the
        stepper holds it while open - so no torn state exists here (the
        box's live clamp keeps its shown value in range)."""
        return self._days

    def _on_chip_toggled(self, checked: bool) -> None:
        # Exclusive group: one click toggles two chips; the handler is
        # idempotent, so the doubled emission is harmless.
        if not checked or self._writing:
            return
        self._sync_chip_focus_policies()
        chip = self.sender()
        if chip is self._custom_chip:
            # A chip pick is another action: it ends a live refusal, and a
            # stepper that is already open keeps its row and re-words.
            self._release_limit_attempt()
            if not self._stepper_open:
                self._open_stepper()
            # The click checked «…», but the lit chip must follow
            # ``_days`` - at a preset lead the stepper is a refinement of
            # that lead, so the preset chip stays on; only an off-preset
            # lead rides «…». The lead can move under an OPEN stepper too
            # (a typed value lands on a preset), so the mirror runs on
            # every pick, not only on the one that opens the row. Silent:
            # ``_sync_chips`` guards its own writes under ``_writing``.
            self._sync_chips()
            self._user_changed()
            return
        self._days = chip.days
        if self._stepper_open:
            # The preset pick is the return: the stepper hides and the
            # preset carries the selection. The box is written first -
            # hiding it hands the focus away, and its focus-out commit
            # must read the pick, not the digits it replaced.
            self._refresh_stepper()
            self._close_stepper()
        self._sync_chips()
        self._plan_row()
        self._user_changed()

    def _on_chip_clicked(self) -> None:
        """A preset click on the chip the picker already holds.

        An exclusive group emits no ``toggled`` for the already-checked
        chip, and that is exactly the state this rule leaves: the held
        preset stays lit while its stepper refines it, so a click on that
        chip must still be the return. A normal pick already closed the
        stepper through ``toggled``, so this branch cannot fire the change
        twice."""
        if self._writing:
            return
        chip = self.sender()
        if chip is self._custom_chip:
            return
        if self._stepper_open and chip.isChecked() and self._days == chip.days:
            # The same hand-off as a fresh pick: the box reads the lead
            # before it hides, so its focus-out commit cannot restore a
            # draft the click just discarded.
            self._refresh_stepper()
            self._close_stepper()
            self._plan_row()
            self._user_changed()

    def _open_stepper(self) -> None:
        """The «…» pick: the stepper row shows below the chips, holding
        the current value - a pick of «…» refines the current choice, it
        does not jump anywhere. A fresh session starts with no refusal
        behind it: the older attempt belonged to the closed row."""
        self._stepper_open = True
        self._release_limit_attempt()
        self._refresh_custom_chip()
        self._refresh_stepper()
        self._swap_rows()

    def clear_limit_attempt(self, *, notify: bool = False) -> None:
        """Drop the refused-attempt verdict (another action, or a page reset).

        The notice answers an attempt, so it cannot stand as the card's
        verdict - every other action in the reminder panel (a clock edit, a
        chip pick, a step back, the daily toggle, a date or recurrence move,
        a page switch) ends it, and so does its own window
        (:meth:`_expire_limit_attempt`). The box's warning border is part of
        the verdict, so releasing it re-derives that too: a flag cleared
        behind the border's back left the box ringed in red over a summary
        that had already moved on.

        Silent by default: the calls that ride a user action all land in, or
        right in front of, a summary refresh. The expiry timer has no such
        refresh behind it, so it asks for the one notification."""
        self._release_limit_attempt()
        self._refresh_limit_verdict(notify=notify)

    def _arm_limit_attempt(self) -> None:
        """Record a refused attempt and arm its own window.

        Silent: the caller's own refresh re-words the summary. A fresh
        attempt restarts the window - it is a new answer, not an extension
        of the last one."""
        self._limit_attempted = True
        self._limit_timer.start()

    def _release_limit_attempt(self) -> None:
        """The state half of a release: the flag and its clock, no wording."""
        self._limit_attempted = False
        self._limit_timer.stop()

    def _expire_limit_attempt(self) -> None:
        """The notice's window is up.

        The one release with no user action and no refresh behind it, so it
        re-words the card through ``limit_state_changed`` (the editor's
        summary line and the hosts' re-fit follow it)."""
        self.clear_limit_attempt(notify=True)

    def _close_stepper(self) -> None:
        """A preset pick: the stepper row hides and the matching preset
        chip carries the selection. Silent - a return with an unchanged
        value never re-emits."""
        self._writing = True
        try:
            self._stepper_open = False
            # Closing the stepper ends any refusal the open row carried.
            self._release_limit_attempt()
            self._refresh_custom_chip()
            self._check_chip_for(self._days)
            self._swap_rows()
        finally:
            self._writing = False

    def _check_chip_for(self, days: int) -> None:
        chip = self._chips.get(days)
        if chip is not None:
            chip.setChecked(True)
        else:
            self._custom_chip.setChecked(True)
        self._sync_chip_focus_policies()

    def _sync_chip_focus_policies(self) -> None:
        """Keep the exclusive group's one Tab stop on the chip that carries
        the value.

        Qt applies its own radio-group policy only when a button is toggled
        by the user, so a programmatic selection (a stored lead, a step, the
        add flow's prefill) left the Tab stop behind on the chip the group
        used to hold - and the page's first Tab then entered the row at the
        wrong pill.

        The wide row shares its line with the value box, so its chips stay
        Tab-only: a click there is a refinement of the digits being typed and
        must leave the caret in the box. The compact page's chips take a
        click's focus, because the next Tab has to walk on from the row the
        click just picked.
        """
        checked_policy, other_policy = (
            (Qt.FocusPolicy.TabFocus, Qt.FocusPolicy.NoFocus)
            if self._inline_stepper
            else (Qt.FocusPolicy.StrongFocus, Qt.FocusPolicy.ClickFocus))
        for chip in (*self._chips.values(), self._custom_chip):
            chip.setFocusPolicy(checked_policy if chip.isChecked() else other_policy)

    def _sync_chips(self) -> None:
        """The chips' mirror of ``_days``, silent (a programmatic sync).

        The matching preset chip takes the check when the lead is a
        preset; otherwise the «…» chip carries it as the value chip -
        relabeled to the value («۱۵ روز»), its width re-measured, and
        back to «…» when a preset takes the selection again. The check
        runs under ``_writing`` so the toggled echo cannot re-enter the
        click handler, and the width lands BEFORE the caller's row plan
        reads it."""
        self._refresh_custom_chip()
        was_writing = self._writing
        self._writing = True
        try:
            self._check_chip_for(self._days)
        finally:
            self._writing = was_writing

    def _refresh_custom_chip(self) -> None:
        """The «…» chip's shape follows what it holds: the picker's value
        chip while the lead is not a preset - its caption spells the lead
        in days - and «…» again when a preset owns the selection.

        The value chip always takes the widest caption the range can
        spell, in both shapes: a chip that re-widened per value would
        drag the row (and the compact card's own width) with every step,
        re-fitting the chips under the cursor. The one width transition
        left is «…» and the value chip - opening and closing the stepper
        is the move allowed to resize the row."""
        custom = self._days not in LEAD_PRESETS
        caption = (lead_days_caption(self._days) if custom
                   else CUSTOM_LEAD_CAPTION)
        self._custom_chip.setText(caption)
        if custom:
            self._custom_chip_width = self._widest_value_chip_width()
        elif self._inline_stepper and self._stepper_open:
            self._custom_chip_width = self._widest_value_chip_width()
        else:
            self._custom_chip_width = self._custom_chip_rest_width
        self._custom_chip.setFixedWidth(self._custom_chip_width)
        # The value chip's caption is self-describing; «…» is punctuation
        # and keeps the spelled-out name.
        name = caption if custom else CUSTOM_CHIP_NAME
        self._custom_chip.setToolTip("" if custom else CUSTOM_CHIP_NAME)
        self._custom_chip.setAccessibleName(name)

    def _widest_value_chip_width(self) -> int:
        """The value chip's one width in the inline shape: the widest
        caption the range can spell at the picker's current padding.

        The caption is fixed per picker (the widest two-digit days form),
        so the inline minus/box/plus triplet never moves on a step and the
        fit pass measures the same box the row will paint."""
        return chip_width_for_caption(self._widest_value_caption,
                                      self._chip_padding)

    def _swap_rows(self) -> None:
        """The mode flip: the chips row is always visible; the stepper
        shows while open - below the chips in the compact card, beside
        them in the inline shape. The below-the-chips flip moves the
        picker's height, so ``stepper_mode_changed`` is the editor's
        re-fit hook there - a flip the editors cannot see would leave the
        card sized for the closed row. The inline flip moves no height:
        it re-plans the chip row (the stepper now owns part of the
        width) and emits nothing, because a re-fit would answer a height
        that did not move. The verdict reads ``isHidden()`` - the
        widget's own flag: ``isVisible()`` answers through hidden
        ancestors, and an unshown picker would never report a flip."""
        was_hidden = self._stepper.isHidden()
        self._stepper.setVisible(self._stepper_open)
        # The verdict is gated on the stepper's own mode (a preset pick
        # that closes it silences the ceiling notice), so the flip
        # re-derives it - silently: the pick's own ``changed`` refreshes
        # the summary.
        self._refresh_limit_verdict()
        if self._stepper.isHidden() != was_hidden:
            self.updateGeometry()
            if self._inline_stepper:
                self._plan_row()
            else:
                self.stepper_mode_changed.emit(self._stepper_open)

    # --- visibility gating ---------------------------------------------------

    def set_lead_cap(self, cap: Optional[int]) -> None:
        """The editor's firable ceiling: leads above it cannot fire (their
        fire date is already behind today), so their chips hide outright.
        ``None`` means nothing can fire at all (a dead date);
        :data:`LEAD_CAP_ALL` means no date-imposed ceiling - a recurring
        event, whose spent leads arm for the next round - and reads as the
        engine's own 30. The chip the picker holds refuses the hide either
        way - the stored value stays readable, and the editor's summary
        line carries the verdict."""
        if cap == self._cap:
            return
        self._cap = cap
        self._refresh_stepper()
        self._plan_row()

    def _firable_ceiling(self) -> Optional[int]:
        """The highest firable lead, ``None`` while no lead can fire (a
        dead date). ``LEAD_CAP_ALL`` clamps to the engine's own range here,
        so the stepper never steps past a lead the store would refuse."""
        if self._cap is None:
            return None
        return min(self._cap, REMINDER_MAX_DAYS_BEFORE)

    def _ceiling(self) -> int:
        """The highest lead the stepper can step to: the firable ceiling,
        floored at 0 (nothing firable leaves the readout alone)."""
        return self._firable_ceiling() or 0

    # --- row plan ------------------------------------------------------------

    def _plan_row(self) -> None:
        """Re-derive the chip row from the cap, the held value and the
        planned width: which preset chips show, whether «…» is needed, and
        how much air the chips can afford.

        One from-scratch pass, so a wider picker restores the design
        padding straight away. Width never hides a chip: the preset chips
        are always on the row, and the fit
        (:meth:`_fit_chip_padding`) shaves the padding evenly until the
        widest custom caption fits one line. In the inline shape the open
        stepper shares the row, so its width is reserved before the fit -
        the chips give air instead of the flow wrapping to a second line,
        and the picker keeps one constant height. The plan is
        silent: visibility changes carry no ``changed``."""
        width = self._planned_width
        if (self._inline_stepper and self._stepper_open
                and width is not None):
            width = max(0, width - self._stepper.sizeHint().width()
                        - self.layout().spacing())
        held = self._days
        ceiling = self._firable_ceiling()
        shown = [days for days in LEAD_PRESETS
                 if days == held or (ceiling is not None and days <= ceiling)]

        def needs_custom() -> bool:
            """Whether «…» must stand in the row: the held lead the presets
            do not cover, or any firable lead the shown chips do not."""
            if held not in LEAD_PRESETS:
                return True
            if ceiling is None:
                return False
            return any(days not in shown for days in range(ceiling + 1))

        custom = needs_custom()
        self._fit_chip_padding(shown, custom, width)
        for days, chip in self._chips.items():
            chip.setVisible(days in shown)
        self._custom_chip.setVisible(custom)

    # --- the row's fit -------------------------------------------------------

    def _row_width(self, shown: List[int], with_custom: bool,
                   padding: int) -> int:
        """The row's one-line width at ``padding``.

        The custom slot is measured on the WIDEST caption it can hold, not
        the one on show: the row must accept every value 0..30 without
        re-fitting (a padding that moved on a step would resize the chips
        under the cursor)."""
        total = sum(chip_width_for_caption(self._chips[days].text(), padding)
                    for days in shown)
        count = len(shown)
        if with_custom:
            total += chip_width_for_caption(self._widest_value_caption,
                                            padding)
            count += 1
        if count > 1:
            total += self._chips_flow.spacing() * (count - 1)
        return total

    def _fit_chip_padding(self, shown: List[int], with_custom: bool,
                          width: Optional[int]) -> None:
        """Shave the chips' padding until the row fits ``width``.

        A preset chip is never dropped for width, so the air inside the
        chips is what gives - evenly, since every chip measures through the
        same figure. No planned width yet (a picker no host has sized)
        keeps the design padding: the fit needs a real constraint."""
        padding = _CHIP_PADDING_PX
        if width is not None:
            while (padding > 0
                   and self._row_width(shown, with_custom, padding) > width):
                padding -= 1
        self._apply_chip_padding(padding)

    def _apply_chip_padding(self, padding: int) -> None:
        """Take ``padding`` as the chips' air: every measured width moves
        with it, the stylesheet repaints at it, and the custom chip
        re-derives its own box. A no-op when the figure did not move, so a
        resize that changes nothing re-styles nothing."""
        if padding == self._chip_padding:
            return
        self._chip_padding = padding
        for days, chip in self._chips.items():
            self._chip_widths[days] = chip_width_for_caption(chip.text(),
                                                             padding)
            chip.setFixedWidth(self._chip_widths[days])
        self._custom_chip_rest_width = chip_width_for_caption(
            CUSTOM_LEAD_CAPTION, padding)
        self._refresh_custom_chip()
        self.refresh_styles()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Width only: the picker's height is fixed, and a height-only
        # re-entry must not re-plan.
        if event.size().width() != event.oldSize().width():
            self._planned_width = event.size().width()
            self._plan_row()

    # --- stepper -------------------------------------------------------------

    def _step(self, delta: int) -> None:
        """One user step of the lead, clamped to 0 at the floor and to
        the cap at the ceiling; the floor's button disables itself, while
        the ceiling's stays live - a press there is the refused attempt
        the notice answers, never a dead control.

        The step lands on the box's own value first: an uncommitted
        typed value is the user's current intent, and stepping from a
        stale committed number would visibly jump the box. The cap
        clamps upward steps only: a held lead above the cap (a stored
        value the date has since spent) steps down honestly, one day at
        a time, instead of snapping to the ceiling. A step from the
        closed row (the buttons live in the stepper block) re-opens it:
        an off-preset value reads through the value chip with the
        stepper open, the way :meth:`set_value` leaves one."""
        typed = self._box_number()
        base = self._days if typed is None else typed
        ceiling = self._ceiling()
        if delta < 0:
            self._days = max(0, base + delta)
            # An ordinary step is another action - it releases a live
            # refusal, and a value back under the ceiling certainly does.
            self._release_limit_attempt()
        else:
            self._days = min(ceiling, base + delta)
            # A step that could not move was refused AT the ceiling -
            # the attempt the notice names and dates; one that moved is a
            # fresh valid pick, so it releases an older refusal.
            if base >= ceiling:
                self._arm_limit_attempt()
            else:
                self._release_limit_attempt()
        self._sync_chips()
        if not self._stepper_open:
            self._stepper_open = True
            self._refresh_custom_chip()
            self._swap_rows()
        self._refresh_stepper()
        self._plan_row()
        self._user_changed()

    def _refresh_stepper(self) -> None:
        # The box carries the digits («۱۵») and «روز قبل» rides the row's
        # own label; its name states the box's purpose and is set once at
        # build, so it never turns into a value. The write is bookkeeping:
        # the live clamp must not re-clamp a stored value the user never
        # typed (an above-cap lead stays readable, the editor's summary
        # line carries its verdict).
        self._box_writing = True
        try:
            self._value_edit.setText(to_persian_digits(str(self._days)))
        finally:
            self._box_writing = False
        self._set_step_enabled(self._minus_button, self._days > 0)
        # The ceiling itself is reachable, so its button stays live
        # there; only a held lead the cap has since passed (a stored value
        # the date spent) sits above it and disables the step.
        self._set_step_enabled(self._plus_button, self._days <= self._ceiling())
        self._refresh_limit_verdict()

    def _set_step_enabled(self, button, enabled: bool) -> None:
        """Disable a step button without arming a pointer user's ring.

        Disabling the focused button makes Qt hand focus to the next
        control in the tab chain with a Tab reason - arming the keyboard
        ring on a control the pointer never touched. A pointer press
        already cleared the button's own keyboard verdict, so its focus
        is dropped before the disable; a keyboard-walked focus keeps Qt's
        advance and the ring, so the Tab chain continues at the range's
        end.
        """
        if (not enabled and button.hasFocus()
                and not button.property(KEYBOARD_FOCUS_PROPERTY)):
            button.clearFocus()
        button.setEnabled(enabled)

    def _start_hold(self, delta: int, button) -> None:
        """A press on a step button: the first step lands right now, the
        ramp timer carries the repeats (a fresh hold overwrites any one
        still running - a button cannot be pressed twice, and a second
        started hold leaves the first's pending fire dead with it)."""
        self._stop_hold()
        self._hold_delta = delta
        self._hold_button = button
        self._hold_index = -1
        self._step(delta)
        self._hold_timer.start(STEPPER_HOLD_DELAY_MS)

    def _fire_hold(self) -> None:
        button = self._hold_button
        if button is None or not button.isEnabled():
            self._stop_hold()
            return
        before = self._days
        self._step(self._hold_delta)
        if self._days == before:
            # The step clamped to a bound: the hold is over (the end-of-
            # range button disabled itself in the refresh) - a live timer
            # would otherwise spin no-ops forever.
            self._stop_hold()
            return
        ramp = STEPPER_REPEAT_INTERVALS_MS
        self._hold_index = min(self._hold_index + 1, len(ramp) - 1)
        self._hold_timer.start(ramp[self._hold_index])

    def _stop_hold(self) -> None:
        self._hold_timer.stop()
        self._hold_button = None
        self._hold_delta = 0
        self._hold_index = -1

    def _box_number(self) -> Optional[int]:
        """The box's shown value: the three accepted digit families
        parsed (``int`` reads the Arabic-Indic forms natively), None
        while the box is empty mid-typing."""
        digits = "".join(ch for ch in from_persian_digits(self._value_edit.text())
                         if ch.isdigit())
        return int(digits) if digits else None

    def _on_box_changed(self) -> None:
        """The live clamp: the box never shows an out-of-range number -
        a typed 45 reads the ceiling at once, so no out-of-range state
        ever stands - and the ceiling verdict follows the shown value for
        as long as it sits at or above the ceiling. Typing is the one
        move with no other signal behind it (a step or a commit rides
        ``changed``, the cap move rides the editor's own refresh), so
        this is the caller that asks the verdict to notify."""
        if self._box_writing:
            return
        typed = self._box_number()
        if typed is not None:
            # Typing re-derives the attempt each keystroke - only a number
            # above the ceiling is one, and a valid number (the ceiling
            # included) releases an older refusal. A fresh attempt re-arms
            # the notice's own window.
            if typed > self._ceiling():
                self._arm_limit_attempt()
            else:
                self._release_limit_attempt()
            clamped = max(0, min(typed, self._ceiling()))
            shown = to_persian_digits(str(clamped))
            if self._value_edit.text() != shown:
                self._box_writing = True
                self._value_edit.setText(shown)
                self._box_writing = False
                self._value_edit.setCursorPosition(len(shown))
        self._refresh_limit_verdict(notify=True)

    def limit_message(self) -> Optional[str]:
        """The ceiling's warning wording after a refused attempt, ``None``
        otherwise.

        The notice answers an ATTEMPT, never a value - the ceiling
        itself is a real lead, so merely reaching it reads silently. An
        attempt is a typed number above the ceiling or a «+» pressed while
        the value already sits at it; the flag the live clamp and the step
        maintain is the verdict's one input. The editor's summary line is
        the one host - the picker only names the verdict, so the card
        spends no row on it. The verdict speaks only while the stepper is
        open: a preset chip was vetted by the same cap, so picking one
        never trades its fire date for a ceiling notice. A dead date
        (``cap`` None) has no ceiling to name - the editor's own past-date
        verdict owns that case, and the flag stays silent there."""
        if not self._stepper_open or self._cap is None:
            return None
        if self._cap > REMINDER_MAX_DAYS_BEFORE:
            # A recurring event's cap IS the engine's range: no date
            # imposed a ceiling, so there is nothing to warn about.
            return None
        if not self._limit_attempted:
            return None
        return lead_limit_message(self._cap)

    def _refresh_limit_verdict(self, notify: bool = False) -> None:
        """Re-derive the ceiling verdict: the box's warning border and,
        when asked, the editor's summary wording through
        ``limit_state_changed``.

        Silent by default: every other verdict move already carries a
        signal of its own - a step, a commit and the «…» pick ride the
        action's ``changed``, the cap move sits inside the editor's own
        refresh - so the summary re-reads the verdict there. Only the live
        clamp mid-typing moves it with nothing else behind it.
        ``limit_state_changed`` fires on a real flip only, so a refresh
        that changes nothing neither re-polishes the box nor re-words the
        card."""
        message = self.limit_message()
        hit = message is not None
        if hit != bool(self._value_edit.property("limitHit")):
            # The warning border rides a stylesheet property, so the
            # flip needs the re-evaluation a polish answers.
            self._value_edit.setProperty("limitHit", hit)
            style = self._value_edit.style()
            style.unpolish(self._value_edit)
            style.polish(self._value_edit)
        if message != self._limit_message:
            self._limit_message = message
            if notify:
                self.limit_state_changed.emit()

    def _commit_typed(self) -> None:
        """The box's Enter or focus-out: the shown digits land. The live
        clamp kept them in range, so a commit is the clamp's verdict,
        not a second clamp. The resting box (the text is the held
        value's digits) is a no-op: re-clamping a stored-above-cap value
        the user never touched would move it behind their back. An empty
        field restores the held value's digits - there is nothing to
        commit."""
        if self._value_edit.text() == to_persian_digits(str(self._days)):
            self._refresh_limit_verdict()
            return
        typed = self._box_number()
        if typed is None:
            self._refresh_stepper()
            return
        clamped = max(0, min(typed, self._ceiling()))
        if clamped != self._days:
            self._days = clamped
            self._sync_chips()
            self._plan_row()
            self._user_changed()
        self._refresh_stepper()

    # --- theming -------------------------------------------------------------

    def refresh_styles(self) -> None:
        """Re-theme the chips and the stepper."""
        sheet = _chip_stylesheet(self._chip_padding)
        for chip in (*self._chips.values(), self._custom_chip):
            chip.setStyleSheet(sheet)
        for button in (self._minus_button, self._plus_button):
            # The glyphs are private-use code points: under the app font
            # they fall back (and log a raster failure per candidate), so
            # they ride the bundled FA family the app already ships. No
            # side padding: the chip recipe's 10px leaves ~4px of content
            # box in a 26px button, and Qt clips the caption to it - both
            # glyphs painted as a sliver (the minus survived it as a dash,
            # the plus lost its arms), measured against a transparent-text
            # render of the same button.
            button.setStyleSheet(
                _chip_stylesheet(padding_px=0,
                                 font_family=APP_CONFIG.FONT_AWESOME_FAMILY,
                                 radius_px=self.STEP_BUTTON_SIZE_PX // 2))
        palette = APP_CONFIG.get_current_palette()
        # The box reads as the row's second field (the clock field's
        # smaller sibling): input fill, resting border, keyboard-only ring
        # - and the accent selection every other input box carries. The
        # limit verdict swaps the border for the one warning red while
        # the shown value sits at or above the ceiling (after :hover, so
        # the warning wins on a hovered box too).
        self._value_edit.setStyleSheet(
            f"QLineEdit {{ color: {palette['TEXT_COLOR']};"
            f" background-color: {palette['INPUT_BG_COLOR']};"
            f" border: 1px solid {palette['CALENDAR_BORDER_COLOR']};"
            f" border-radius: 6px; padding: 0 2px;"
            f" font-family: '{APP_CONFIG.FONT_FAMILY}';"
            f" font-size: {_CHIP_FONT_PX}px; font-weight: bold;"
            f" selection-background-color: {palette['ACCENT_COLOR']};"
            f" selection-color: {palette_on_accent_text(palette)}; }}"
            "QLineEdit:hover {"
            f" border: 1px solid {palette['ACCENT_COLOR']}; }}"
            "QLineEdit[limitHit=\"true\"] {"
            f" border: 1px solid {error_color(palette)}; }}"
            + keyboard_focus_ring_css("QLineEdit", palette,
                                      fill=palette['INPUT_BG_COLOR']))
        # «روز قبل» reads as part of the box's value sentence, in the
        # headings' quiet grey (the same floor: both print on the card).
        self._lead_word_label.setStyleSheet(
            f"color: {muted_ink(palette, palette['BACKGROUND_COLOR'])};"
            f" font-family: '{APP_CONFIG.FONT_FAMILY}';"
            " font-size: 12px; font-weight: bold;"
            " background: transparent; border: none;")

    # --- internals -----------------------------------------------------------

    def _user_changed(self) -> None:
        if not self._writing:
            self.changed.emit()


class ReminderPanel(QWidget):
    """The reminder block's pickers under their section headings, shared by
    the event editor's two shapes.

    One widget owns the whole block - the «چند روز قبل؟» heading over the
    lead chips, the «چه ساعتی؟» heading over the clock field and its quick
    presets, the «هر روز» switch and the live summary line - so the wide
    editor and the compact sub-page compose the same rows once. The field
    rides the chips' height in both shapes; the wide shape puts the
    stepper inline at the end of the chip row (the control column has the
    width, so the picker keeps one line) and the presets on the field's
    own row (the manager's width holds them), while the compact one opens
    the stepper below the chips, stacks the presets
    under the field and the editor pins the summary's height to its
    wording's wrap (the settle's measure). The wide shape's summary is the
    editor's standing one-line slot: the editor owns that pin, because
    the slot must survive a torn clock while the compact card follows its
    own state. The summary label's style is the
    editor's - it carries the past-verdict red - so :meth:`refresh_styles`
    leaves it alone."""

    def __init__(self, wide: bool, parent=None):
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SECTION_GAP_PX)
        # A heading and its control read as one group (the small gap), the
        # groups separate at the section gap.
        lead_group = QVBoxLayout()
        lead_group.setContentsMargins(0, 0, 0, 0)
        lead_group.setSpacing(HEADING_GAP_PX)
        self.lead_picker = LeadChipPicker(inline_stepper=wide)
        self.lead_heading = QLabel(LEAD_SECTION_TEXT)
        lead_group.addWidget(self.lead_heading)
        lead_group.addWidget(self.lead_picker)
        layout.addLayout(lead_group)
        self.time_heading = QLabel(TIME_SECTION_TEXT)
        self.time_field = TimeField()
        self.time_presets = TimePresetRow()
        if wide:
            time_row = QHBoxLayout()
            time_row.setSpacing(6)
            time_row.addWidget(self.time_heading)
            # Anchored like the compact shape's field: an unaligned item
            # lets the box layout's leftover width land inside the field,
            # where the inner row spreads it into the hour/colon/minute
            # gaps - the clock then reads wider than the card's own copy.
            time_row.addWidget(self.time_field, 0,
                               Qt.AlignmentFlag.AlignRight)
            time_row.addWidget(self.time_presets)
            time_row.addStretch()
            layout.addLayout(time_row)
        else:
            time_group = QVBoxLayout()
            time_group.setContentsMargins(0, 0, 0, 0)
            time_group.setSpacing(HEADING_GAP_PX)
            time_group.addWidget(self.time_heading)
            # The field anchors at the reading edge like every row above it:
            # an unaligned box item stretches the widget over the whole cell
            # and the single fixed-width edit then paints centered in it -
            # anchored, it keeps the edit's own width and its edge lines up
            # with the headings, the chips and the presets.
            time_group.addWidget(self.time_field, 0, Qt.AlignmentFlag.AlignRight)
            time_group.addWidget(self.time_presets)
            layout.addLayout(time_group)
        self.daily_row = DailySwitchRow()
        layout.addWidget(self.daily_row)
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

    def refresh_styles(self) -> None:
        """Re-theme the headings and every picker."""
        palette = APP_CONFIG.get_current_palette()
        heading_ink = muted_ink(palette, palette["BACKGROUND_COLOR"])
        sheet = (f"color: {heading_ink};"
                 f" font-family: '{APP_CONFIG.FONT_FAMILY}';"
                 " font-size: 12px; font-weight: bold;"
                 " background: transparent; border: none;")
        self.lead_heading.setStyleSheet(sheet)
        self.time_heading.setStyleSheet(sheet)
        self.lead_picker.refresh_styles()
        self.time_field.refresh_styles()
        self.time_presets.refresh_styles()
        self.daily_row.refresh_styles()


class DailySwitchRow(QWidget):
    """The «هر روز یادآوری کن» switch with its live span line.

    The second line names the span the chain covers - «از N روز قبل تا
    روز رویداد» - reworded with every lead change and aligned at the
    checkbox caption's own start edge (the reading edge: the checkbox
    paints its caption there, so the span starts flush with it, no
    indent). The row only exists while a chain has days to repeat over
    (the lead is at least one); it is never a disabled state - hiding is
    the whole verdict, the editor's gate owns it."""

    toggled = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.checkbox = CustomCheckbox("هر روز یادآوری کن")
        self.span_line = QLabel()
        self.span_line.setWordWrap(True)
        layout.addWidget(self.checkbox)
        layout.addWidget(self.span_line)
        self.checkbox.toggled.connect(self.toggled)
        self.span_line.hide()

    def set_span(self, days: Optional[int]) -> None:
        """Reword the span line for ``days``; ``None`` (or a same-day
        lead, which has no span) keeps it hidden."""
        if days is None or days < 1:
            self.span_line.hide()
            return
        self.span_line.setText(daily_span_label(days))
        self.span_line.show()

    def refresh_styles(self) -> None:
        palette = APP_CONFIG.get_current_palette()
        self.span_line.setStyleSheet(
            f"color: {reminder_span_color(palette)};"
            f" font-family: '{APP_CONFIG.FONT_FAMILY}';"
            " font-size: 12px; font-weight: normal;"
            " background: transparent; border: none;")
        self.checkbox.update_visuals()


# The clock cell's QSS geometry, stated once: the stylesheet above and
# the cells' width arithmetic (TimeField._cell_width) both read these,
# so the measurement can never drift from what actually paints.
_CELL_FONT_PX = 13
_CELL_H_PAD_PX = 6
_CELL_BORDER_PX = 1
# QLineEdit's own text margin, twice (one per side) - not the QSS padding,
# which the stylesheet and the width arithmetic already account for. A cell
# sized without it has less drawable width than its content box, and the
# widest pair then overruns: the caret at the end of a full cell scrolled
# the text a few pixels left, out under the content edge, where the
# leftmost digit lost its leading column («۳۳» read as chipped).
_CELL_TEXT_MARGIN_PX = 2
# The caret's own column, so a full cell never scrolls to keep it in view.
_CELL_CARET_PX = 1


def _line_edit_stylesheet() -> str:
    """The clock field's stylesheet, matching the editor's input look; the
    focus border is keyboard-only (a click leaves the resting border).
    Selected text carries the theme's accent selection like every other
    input box - the platform highlight would read as a foreign control.

    The cell metrics below are the ONE source the cell's width arithmetic
    reads too: the QSS and the measurement cannot disagree on what the
    cell paints in (the 14px-measured / 13px-painted mismatch is what
    clipped a digit)."""
    palette = APP_CONFIG.get_current_palette()
    return (f"QLineEdit {{ color: {palette['TEXT_COLOR']};"
            f" background-color: {palette['INPUT_BG_COLOR']};"
            f" border: {_CELL_BORDER_PX}px solid {palette['MENU_BORDER_COLOR']};"
            f" border-radius: 6px; padding: 0 {_CELL_H_PAD_PX}px;"
            f" font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: {_CELL_FONT_PX}px;"
            f" selection-background-color: {palette['ACCENT_COLOR']};"
            f" selection-color: {palette_on_accent_text(palette)}; }}"
            + keyboard_focus_ring_css("QLineEdit", palette,
                                      fill=palette['INPUT_BG_COLOR']))


# The clock's digits arrive in any script a Persian keyboard produces:
# Latin, Persian (U+06F0-06F9) and Arabic-Indic (U+0660-06F9).
_CLOCK_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _latin_digits(text: str) -> str:
    """Latin digits of any digit script (Latin, Persian, Arabic-Indic)."""
    return text.translate(_CLOCK_DIGITS)


def _digit_value(text: str) -> Optional[int]:
    """The digit one keystroke names, in any digit script; None otherwise."""
    if len(text) != 1:
        return None
    latin = text.translate(_CLOCK_DIGITS)
    return int(latin) if latin.isdigit() else None


class _TimeCell(KeyboardFocusRingMixin, QLineEdit):
    """One 2-digit cell of the segmented clock («[۱۹] : [۵۰]»).

    The cell never decides on its own: every digit key, arrow and paste
    routes to the owning field, which owns the two cells' shared state
    machine. A cell alone can only ever hold 0-2 digit characters, so the
    old torn shapes («930», «۲۵:۰۰») have no way to come to exist. The
    mixin keeps the keyboard-only focus ring; the stylesheet carries the
    accent selection.
    """

    def __init__(self, field, parent=None):
        super().__init__(parent)
        self._field = field

    def keyPressEvent(self, event) -> None:
        field = self._field
        key = event.key()
        # Up/Down step the focused cell (QLineEdit would use them for
        # home/end); Left/Right are segment navigation (the caret never
        # moves within a 2-digit cell); Tab falls through to Qt's own
        # focus move, which walks hour -> minute -> out.
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            field._step_cell(self, 1 if key == Qt.Key.Key_Up else -1)
            event.accept()
            return
        # PageUp/PageDown step too. The compact sub-page declares the clock
        # as an arrow line, so ↑/↓ are the walk there; this pair is what
        # keeps a keyboard able to move the value without typing it.
        if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            field._step_cell(self, 1 if key == Qt.Key.Key_PageUp else -1)
            event.accept()
            return
        if key == Qt.Key.Key_Left:
            field._move_focus(self, -1)
            event.accept()
            return
        if key == Qt.Key.Key_Right:
            field._move_focus(self, +1)
            event.accept()
            return
        # Enter commits the cell and walks to the next one. The press is
        # consumed: the editor's hosts are dialogs, so an ignored Return
        # would reach their default button - a clock helper must never
        # save the event or fire a neighbouring action.
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            field._commit_cell(self)
            field._refresh_value()
            field._advance(self)
            event.accept()
            return
        # Backspace on an empty cell walks back to the hour cell; on
        # content it deletes the last digit (or the selection).
        if key == Qt.Key.Key_Backspace and not self.text():
            field._move_focus(self, -1)
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            field._paste_clipboard(self)
            event.accept()
            return
        digit = _digit_value(event.text())
        if digit is not None:
            field._accept_digit(self, digit)
            event.accept()
            return
        super().keyPressEvent(event)

    def event(self, event) -> bool:
        # Tab/Backtab leave through Qt's own focus chain before
        # keyPressEvent ever sees them, so the commit rides in here: the
        # cell leaves committed whatever direction the focus walks.
        if (event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)):
            self._field._commit_cell(self)
            self._field._refresh_value()
        return super().event(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        # Entering a cell - by click, Tab or an advance - selects its
        # contents, so the first typed digit replaces the whole value.
        self.selectAll()

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        # A 2-digit cell has no meaningful caret position: the click's
        # focus-in selected the cell, and the press's own caret move
        # would collapse it back - keep the whole cell selected, like a
        # QDateEdit segment.
        self.selectAll()

    def mouseDoubleClickEvent(self, event) -> None:
        # The press already selected the whole cell; Qt's word selection
        # must not narrow that to the digit under the cursor.
        event.accept()
        self.selectAll()

    def mouseMoveEvent(self, event) -> None:
        # A held-button move must never re-select. Qt drag-selects from
        # the press point, which moves the caret - and a centred cell with
        # only the text's own width re-draws its digits around that caret,
        # so a drag out of the cell left the value 4-5 device px off at
        # 125%. The cell has no caret position worth reaching, so the
        # press's selection stands and the move is swallowed whole (the
        # auto-scroll a drag past the edge would start never begins).
        if event.buttons() & Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mouseMoveEvent(event)


class TimeField(QWidget):
    """The segmented clock: two 2-digit cells and a fixed colon, «[۱۹] : [۵۰]».

    The display is Persian digits reading left to right - hour, colon,
    minute - inside the RTL rows the field sits in. Every digit script a
    Persian keyboard produces enters (Latin, Persian, Arabic-Indic); the
    two cells share one entry machine: a first digit that cannot start a
    valid value completes at once as «0X» and advances (hours 3-9,
    minutes 6-9), a second digit completes the cell and advances, a pair
    that would push a cell past its ceiling restarts through the same
    «0X» rule (so «۲۵» can never stand), Backspace on an empty cell walks
    back, Left/Right/Tab move between cells, Up/Down, PageUp/PageDown and
    the wheel step the focused cell with wrap, and a paste of «HH:MM» fills
    both. An empty or half-typed cell reads as no time: ``time()`` answers
    None and the save blocks while the user is still in the field. Enter,
    Tab and a focus-out commit the cell first - one digit pads to «0X»
    (hours 1 -> 01, minutes 1 -> 01), an empty cell comes back from the
    last valid value - and Enter then walks to the next cell, the press
    consumed so it never reaches a host dialog's default button.
    """

    changed = Signal()

    # The clock sits between the chips row and the presets row: one height
    # - the chips' own (_CHIP_HEIGHT_PX) - keeps all three level in both
    # editor shapes.
    FIELD_HEIGHT_PX = _CHIP_HEIGHT_PX

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self._writing = False
        self._last_valid = "09:00"
        self._emitted: Optional[str] = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self._hour_cell = _TimeCell(self)
        self._minute_cell = _TimeCell(self)
        # The field opens at 09:00, before any listener exists: a freshly
        # ticked checkbox must not tear - the clock is the half the user
        # adjusts, and an empty box would make every bare check a blocked
        # save.
        for cell, name, text in ((self._hour_cell, "ساعت", "09"),
                                 (self._minute_cell, "دقیقه", "00")):
            cell.setAccessibleName(name)
            cell.setValidator(QRegularExpressionValidator(
                QRegularExpression("^[0-9۰-۹٠-٩]{0,2}$")))
            cell.setMaxLength(2)
            cell.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cell.setFixedHeight(self.FIELD_HEIGHT_PX)
            cell.setFixedWidth(self._cell_width())
            # A drop would bypass the entry machine (and its range rules).
            cell.setAcceptDrops(False)
            cell.installEventFilter(self)
            cell.setText(to_persian_digits(text))
        self._colon = QLabel(":")
        self._colon.setSizePolicy(QSizePolicy.Policy.Fixed,
                                  QSizePolicy.Policy.Preferred)
        self._colon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Hour, colon, minute in that order: the colon rides between the
        # two cells, never after them.
        layout.addWidget(self._hour_cell)
        layout.addWidget(self._colon)
        layout.addWidget(self._minute_cell)

        self._hour_cell.textChanged.connect(
            lambda: self._on_cell_text_changed(self._hour_cell))
        self._minute_cell.textChanged.connect(
            lambda: self._on_cell_text_changed(self._minute_cell))
        # A cell's own focus-out cannot tell an intra-field move from a
        # real exit (it runs before the target takes over); focusChanged
        # fires after the move, so navigating between the cells never
        # reads as leaving - and a restore lands before the click
        # handler the focus move was part of.
        QApplication.instance().focusChanged.connect(self._on_app_focus_changed)

    def _cell_width(self, metrics: Optional[QFontMetrics] = None) -> int:
        """One cell's width: the widest string it can display, the caret's
        own column, Qt's text margin and the stylesheet's padding and border.

        The cell never displays anything but Persian digits (the entry
        machine normalizes every script on write), so the widest PAIR is the
        widest string it can show - Persian figures are proportional, so a
        pair is not always two digits wide, and doubling the widest digit is
        taken as the floor. The rest is the space the text does not get: the
        QSS padding and border on each side, QLineEdit's own two-pixel text
        margin on each side, and one column for the caret. Without the last
        two a full cell has less drawable width than its pair needs, and Qt
        scrolls the text under the content edge to keep the caret visible -
        which cut the leading column off «۳۳». ``metrics`` comes from the
        cell's polished font when offered - refresh_styles re-derives the
        width there, off the font the style actually resolved on this
        machine - and the ctor path builds the same font from the constants
        the stylesheet itself reads, so the two paths answer the same
        number."""
        if metrics is None:
            font = QFont(APP_CONFIG.FONT_FAMILY)
            font.setPixelSize(_CELL_FONT_PX)
            metrics = QFontMetrics(font)
        digits = to_persian_digits("0123456789")
        widest_digit = max(metrics.horizontalAdvance(digit) for digit in digits)
        widest_pair = max(metrics.horizontalAdvance(first + second)
                          for first in digits for second in digits)
        text = max(widest_pair, 2 * widest_digit)
        return (text + _CELL_CARET_PX
                + 2 * (_CELL_H_PAD_PX + _CELL_BORDER_PX + _CELL_TEXT_MARGIN_PX))

    # --- value --------------------------------------------------------------

    def set_time(self, hhmm: str) -> None:
        """Show ``hhmm`` (canonical or Persian-digit spelling), silently.

        A value that does not parse, or stands out of range, never shows:
        both cells empty (the invalid state - the save blocks), so a junk
        write cannot put «۲۵:۰۰» on the display either."""
        parts = _latin_digits(str(hhmm)).split(":")
        hour = minute = None
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            hour, minute = int(parts[0]), int(parts[1])
        if hour is not None and hour <= 23 and minute <= 59:
            hour_text = to_persian_digits(f"{hour:02d}")
            minute_text = to_persian_digits(f"{minute:02d}")
        else:
            hour_text = minute_text = ""
        self._writing = True
        try:
            self._hour_cell.setText(hour_text)
            self._minute_cell.setText(minute_text)
        finally:
            self._writing = False
        if hour_text:
            # Canonical ASCII, like every other _last_valid writer - the
            # restore and the step seed split it back apart.
            self._last_valid = f"{hour:02d}:{minute:02d}"
        # Silent means silent: a programmatic write is not a user pick,
        # so the emitted value follows without a signal.
        self._emitted = self.time()

    def time(self) -> Optional[str]:
        """The canonical ``"HH:MM"`` when both cells hold their full two
        digits; None while either cell is empty or half-typed."""
        hour_text = _latin_digits(self._hour_cell.text())
        minute_text = _latin_digits(self._minute_cell.text())
        if not (len(hour_text) == 2 and hour_text.isdigit()
                and len(minute_text) == 2 and minute_text.isdigit()):
            return None
        hour, minute = int(hour_text), int(minute_text)
        if hour > 23 or minute > 59:
            return None
        return f"{hour:02d}:{minute:02d}"

    def raw_cells(self):
        """The displayed cell texts and the restore seed, for a draft.

        ``time()`` only answers a complete clock, so a half-typed draft
        needs this raw form to come back torn instead of inheriting whatever
        the next load happened to leave in the field."""
        return (self._hour_cell.text(), self._minute_cell.text(),
                self._last_valid)

    def restore_raw_cells(self, raw) -> None:
        """Put a captured :meth:`raw_cells` state back, silently.

        Unlike ``set_time`` this keeps a torn draft torn - the cells hold
        exactly the digits the user left, and focus-out restores an empty
        cell from the captured seed, not from a stored event's clock."""
        if not (isinstance(raw, (tuple, list)) and len(raw) == 3):
            return
        hour_text, minute_text, last_valid = raw
        if not (isinstance(hour_text, str) and isinstance(minute_text, str)
                and isinstance(last_valid, str)):
            return
        self._writing = True
        try:
            self._hour_cell.setText(hour_text)
            self._minute_cell.setText(minute_text)
        finally:
            self._writing = False
        self._last_valid = self._canonical_seed(last_valid)
        self._emitted = self.time()

    @staticmethod
    def _canonical_seed(value: str) -> str:
        parts = _latin_digits(str(value)).split(":")
        hour = minute = None
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            hour, minute = int(parts[0]), int(parts[1])
        if hour is not None and hour <= 23 and minute <= 59:
            return f"{hour:02d}:{minute:02d}"
        return "09:00"

    def focus(self) -> None:
        """Put the cursor where a torn value lives: the first incomplete
        cell (the hour, unless only the minute is short)."""
        target = self._hour_cell
        if (self._cell_complete(self._hour_cell)
                and not self._cell_complete(self._minute_cell)):
            target = self._minute_cell
        target.setFocus()
        target.selectAll()

    # --- arrow map ----------------------------------------------------------

    def arrow_members(self) -> List[ArrowMember]:
        """The two cells in visual left-to-right order, for the arrow map.

        The clock is one line of its own on the compact sub-page, which
        without it walked straight from the lead chips to the time presets
        and left the hour:minute unreachable by arrows. The two cells keep
        ←/→ between themselves and ↑/↓ for stepping wherever the field is in
        no line (the wide manager editor); inside this line the bare arrows
        are the walk, so PageUp/PageDown answer the stepping there.
        """
        return [ArrowMember(self._hour_cell), ArrowMember(self._minute_cell)]

    # --- events -------------------------------------------------------------

    def eventFilter(self, watched, event) -> bool:
        # The wheel steps the cell it rolls over - up increases,
        # QSpinBox's direction.
        if (event.type() == event.Type.Wheel
                and watched in (self._hour_cell, self._minute_cell)):
            self._step_cell(watched, 1 if event.angleDelta().y() > 0 else -1)
            return True
        return super().eventFilter(watched, event)

    # --- internals ----------------------------------------------------------

    def _cell_complete(self, cell) -> bool:
        text = _latin_digits(cell.text())
        return len(text) == 2 and text.isdigit()

    def _write_cell(self, cell, text: str) -> None:
        """One programmatic cell write: silent (textChanged rides the
        writing guard), cursor parked at the end."""
        self._writing = True
        try:
            cell.setText(text)
            cell.end(False)
        finally:
            self._writing = False

    def _refresh_value(self) -> None:
        canonical = self.time()
        if canonical is not None:
            self._last_valid = canonical
        if canonical != self._emitted:
            self._emitted = canonical
            self.changed.emit()

    # --- the entry machine --------------------------------------------------

    def _accept_digit(self, cell, digit: int):
        """Route one typed digit through the cell's entry rules; answers
        the cell the NEXT digit belongs to (a completion advances)."""
        text = cell.text()
        if cell.selectedText() or not text:
            # A first digit - over a selection or on an empty cell.
            nxt = self._write_first_digit(cell, digit)
            return nxt or cell
        latin = _latin_digits(text)
        if len(latin) == 1:
            # The second digit: a pair over the ceiling restarts the cell
            # through the first-digit rule.
            ceiling = 23 if cell is self._hour_cell else 59
            pair = int(latin) * 10 + digit
            if cell is self._hour_cell and pair == 24:
                pair = 0
            if pair <= ceiling:
                self._write_cell(cell, to_persian_digits(f"{pair:02d}"))
                self._refresh_value()
                return self._advance(cell)
            # The digit restarts the cell as a first digit - always one
            # that cannot start (the hour's 25-29), so it completes as
            # «0X» and moves on: «۲۵» can never stand.
            nxt = self._write_first_digit(cell, digit)
            return nxt or cell
        # Typing into a complete cell starts a new entry.
        nxt = self._write_first_digit(cell, digit)
        return nxt or cell

    def _write_first_digit(self, cell, digit: int) -> Optional["_TimeCell"]:
        """A digit opening a cell: one that cannot start a valid value
        completes at once as «0X» and advances (hours 3-9, minutes 6-9);
        the rest wait for their second digit. Answers the advance target
        when the cell completed."""
        start_cap = 2 if cell is self._hour_cell else 5
        if digit <= start_cap:
            self._write_cell(cell, to_persian_digits(str(digit)))
            self._refresh_value()
            return None
        self._write_cell(cell, to_persian_digits(f"0{digit}"))
        self._refresh_value()
        return self._advance(cell)

    def _advance(self, cell) -> "_TimeCell":
        """Move to the next cell after ``cell``; the minute cell is the
        last, so it advances to itself."""
        target = self._minute_cell if cell is self._hour_cell else cell
        target.setFocus()
        target.selectAll()
        return target

    def _move_focus(self, cell, step: int) -> None:
        """Left/Right and a backspace on an empty cell: walk the two
        cells. The hour has no cell before it, the minute none after."""
        if step < 0 and cell is self._minute_cell:
            self._hour_cell.setFocus()
            self._hour_cell.selectAll()
        elif step > 0 and cell is self._hour_cell:
            self._minute_cell.setFocus()
            self._minute_cell.selectAll()

    def _step_cell(self, cell, delta: int) -> None:
        """Up/Down and the wheel step the focused cell by one, wrapping
        at the ends (hours 23->00, minutes 59->00). A torn cell first
        becomes the last valid value's own cell, then steps."""
        latin = _latin_digits(cell.text())
        if latin.isdigit():
            value = int(latin)
        else:
            hh, mm = self._last_valid.split(":")
            value = int(hh) if cell is self._hour_cell else int(mm)
        wrap = 24 if cell is self._hour_cell else 60
        value = (value + delta) % wrap
        self._write_cell(cell, to_persian_digits(f"{value:02d}"))
        cell.selectAll()
        self._refresh_value()

    # --- paste --------------------------------------------------------------

    def _paste_clipboard(self, cell) -> None:
        self._paste_text(QApplication.clipboard().text(), cell)

    def _paste_text(self, text: str, cell) -> None:
        """Clipboard text: an «HH:MM» (any digit script) fills both cells;
        a bare digit run types itself in from the receiving cell on."""
        normalized = _latin_digits(text)
        left, sep, right = normalized.partition(":")
        if sep and left.isdigit() and right.isdigit():
            hour, minute = int(left), int(right)
            if (hour <= 23 or left == "24") and minute <= 59:
                hour = 0 if left == "24" else hour
                self._write_cell(self._hour_cell,
                                 to_persian_digits(f"{hour:02d}"))
                self._write_cell(self._minute_cell,
                                 to_persian_digits(f"{minute:02d}"))
                self._refresh_value()
                return
        current = cell
        for ch in (ch for ch in normalized if ch.isdigit()):
            current = self._accept_digit(current, int(ch))

    # --- the torn-state rule ------------------------------------------------

    def _on_app_focus_changed(self, old, _new) -> None:
        try:
            if old is not self._hour_cell and old is not self._minute_cell:
                return
            # Moving between the two cells is not an exit.
            if self._hour_cell.hasFocus() or self._minute_cell.hasFocus():
                return
            self._restore_incomplete()
        except RuntimeError:
            # A teardown focus change can name cells the field has
            # already lost; a dead wrapper only means nothing to heal.
            pass

    def _restore_incomplete(self) -> None:
        """Focus left the field: every cell is committed through the same
        rule Enter and Tab use - one digit pads to «0X», an empty cell
        comes back from the last valid value - so the torn-state rule is
        per cell, and a complete cell keeps the user's edit."""
        if self._writing:
            return
        for cell in (self._hour_cell, self._minute_cell):
            self._commit_cell(cell)
        self._refresh_value()

    def _commit_cell(self, cell) -> None:
        """The commit rule: a cell holding one digit pads it to «0X», the
        way a clock reads - the pad is in range for every digit, so a
        commit never refuses what the user typed - and an empty cell comes
        back from the last valid value. Both cells stay unfinished until
        their digits land, so a half-typed clock is still no time while
        the user is in it. No ``changed`` here: the callers refresh once
        they have committed what they mean to."""
        text = _latin_digits(cell.text())
        if len(text) == 1 and text.isdigit():
            self._write_cell(cell, to_persian_digits(f"0{text}"))
        elif not text:
            hh, mm = self._last_valid.split(":")
            self._write_cell(
                cell, to_persian_digits(hh if cell is self._hour_cell else mm))

    def _on_cell_text_changed(self, cell) -> None:
        """The backstop for text that did not come through the entry
        machine (an unexpected IME commit): keep the leading digit pair
        and drop one that would stand out of range - the torn shapes stay
        impossible whatever the path."""
        if self._writing:
            return
        digits = "".join(
            ch for ch in _latin_digits(cell.text()) if ch.isdigit())[:2]
        if len(digits) == 2:
            ceiling = 23 if cell is self._hour_cell else 59
            if int(digits) > ceiling:
                digits = digits[0]
        self._write_cell(cell, to_persian_digits(digits))
        self._refresh_value()

    # --- theming ------------------------------------------------------------

    def refresh_styles(self) -> None:
        for cell in (self._hour_cell, self._minute_cell):
            cell.setStyleSheet(_line_edit_stylesheet())
            # The stylesheet's font lands on the next polish, so the width
            # must be measured after it: a stale pre-polish metric would size
            # the cell for a font that never paints (16 px pair instead of
            # the polished 18).
            cell.ensurePolished()
            # The width re-derives here, off the polished font: a fallback
            # family can advance differently than the ctor's constructed one.
            cell.setFixedWidth(self._cell_width(cell.fontMetrics()))
        palette = APP_CONFIG.get_current_palette()
        self._colon.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; background: transparent;"
            f" font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: 13px;")


class TimePresetRow(QWidget):
    """Quick clock chips that write into a :class:`TimeField`.

    The captions carry the meaning, not just the digits («صبح ۰۸:۰۰»),
    so the row reads as a sentence of choices rather than a clock grid;
    the widths still come from the machine's own raster. The three chips
    share one width - the widest caption's - so their edges line up with
    the lead chips row above instead of ragged caption sizes."""

    chosen = Signal(str)  # canonical "HH:MM"

    def __init__(self,
                 presets: Tuple[Tuple[str, str], ...] = TIME_PRESETS,
                 parent=None):
        super().__init__(parent)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        flow = FlowLayout(self, spacing=4)
        self._chips: List[_ChipButton] = []
        # One shared width, measured with the presets' own padding: the row
        # is a line of equal pills level with the lead chips, not three
        # caption-sized ones. The padding and the width move together -
        # the stylesheet paints what the measurement spent.
        chip_width = max(chip_width_for_caption(f"{caption} {to_persian_digits(hhmm)}",
                                                padding_px=_PRESET_PADDING_PX)
                         for hhmm, caption in presets)
        for hhmm, caption in presets:
            label = f"{caption} {to_persian_digits(hhmm)}"
            chip = _ChipButton(label)
            chip.setFixedHeight(_CHIP_HEIGHT_PX)
            chip.setFixedWidth(chip_width)
            chip.clicked.connect(lambda _=False, value=hhmm: self.chosen.emit(value))
            flow.addWidget(chip)
            self._chips.append(chip)

    def arrow_members(self) -> List[ArrowMember]:
        """The preset chips in visual left-to-right order (the row mirrors
        under RTL, so the first preset sits at the reading edge)."""
        return [ArrowMember(chip) for chip in reversed(self._chips)]

    def refresh_styles(self) -> None:
        sheet = _chip_stylesheet(padding_px=_PRESET_PADDING_PX)
        for chip in self._chips:
            chip.setStyleSheet(sheet)
