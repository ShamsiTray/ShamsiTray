"""
Shared Confirm Card
-------------------

`ConfirmCard` is the visual half of the app's confirmation surfaces: icon
badge, title, message, optional detail box, and a row of action buttons, all
painted and themed the one way. It is a **plain mixin** - it inherits nothing
but `object` - so the same code can sit on a top-level `QDialog` (a modal ask
over another application) or on a `QWidget` child (an overlay inside the
calendar popup).

Why a mixin and not a shared base widget: a `QWidget`-derived base mixed into
`QDialog` gives the class two QWidget branches, and its `super().__init__()`
would then resolve to a different Qt class depending on the host. That works,
but nothing enforces it. A plain mixin keeps exactly one Qt base per class, which
is the shape this project already uses for `FramelessDragMixin` and
`YearRangeValidationMixin`.

The split that makes this work: the mixin never finishes a dialog itself. It
records the clicked caption and calls `_finish_choice`, which each host
implements - `QDialog` accepts or rejects, the overlay hides. `accept()` and
`reject()` are `QDialog`-only and would raise on a plain widget host.

Design notes for the card's message and detail lines:
- The main message/reason line is plain readable ``TEXT_COLOR`` - it is the one
  sentence that explains what is about to happen and must never read as
  de-emphasised grey; only secondary metadata stays muted.
- The optional ``detail`` text is shown in its own rounded quote box,
  separating "what happens" from "to what". Its lines centre on the card's own
  axis, with the first line on the box's top padding; ``detail_ltr`` renders
  the box as an English (left-to-right) block instead - the release notes' own
  direction - which keeps its own reading edge with its scroll rail on the
  right.
- The card is draggable on the dialog host only, from its blank surfaces, with
  the same screen clamping the frameless windows use.
- The width argument is a floor, not a law: the card grows wide enough that the
  widest button caption plus its padding always fits.
"""
from typing import List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics, QFontMetricsF, QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QVBoxLayout)

from config import APP_CONFIG
from ui.widgets.arrow_navigation import ArrowRow, install_arrow_rows
from ui.widgets.release_notes import release_notes_html
from utils.display_text import rtl_base_text
from utils.ui_helpers import (FocusRingButton, accent_button_stylesheet, danger_button_stylesheet,
                              ghost_button_stylesheet, on_accent_text_color,
                              paint_rounded_card, scrollbar_stylesheet)

# Button kinds -> stylesheet builders; ``choose`` labels pick from these.
BUTTON_KINDS = {
    "accent": lambda palette: accent_button_stylesheet(palette),
    "danger": lambda palette: danger_button_stylesheet(palette),
    "ghost": lambda palette: ghost_button_stylesheet(palette),
}

EVENT_PREVIEW_MAX_LINES = 8
EVENT_PREVIEW_MIN_LINES = 2
EVENT_PREVIEW_MARGIN_PX = 12
# A scrolling detail box: a 1px frame, then one air band on every side. The
# band is also where the rail lives (an 8px bar rides the reading edge's band),
# so the rail never takes width from the text and a scrolled line cannot
# re-wrap when it appears. The two dimensions are the same number on purpose -
# the box breathes evenly and the bar fits its band exactly.
EVENT_PREVIEW_BOX_BORDER_PX = 1
EVENT_PREVIEW_AIR_PX = 8
# The rail's own width; the box reserves it whether or not the text scrolls,
# so the wrapped text is laid out once at one width and never re-flows.
EVENT_PREVIEW_RAIL_PX = 8
# The rail starts below the box's rounded corner instead of slicing through it.
EVENT_PREVIEW_RAIL_CORNER_PX = 6
# The text sits this far inside the air band, off the rail.
EVENT_PREVIEW_TEXT_INSET_PX = 4
# The frame's whole vertical chrome: its two borders and the two air bands.
# The visible text window is then a whole number of lines at every scroll
# position, and the box's bottom edge lands on a line boundary instead of
# slicing the next line in half.
EVENT_PREVIEW_BOX_CHROME_PX = 2 * (EVENT_PREVIEW_BOX_BORDER_PX + EVENT_PREVIEW_AIR_PX)
# An empty range (nothing to scroll) fills the whole groove with the handle -
# one full-length pill. The band is reserved either way, so the ink simply
# goes quiet instead of pretending the box scrolls.
EMPTY_RAIL_STYLE = (
    "QScrollBar:vertical { background: transparent; border: none; width: 8px; }"
    "QScrollBar::handle:vertical { background: transparent; border: none; }"
    "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
    "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }")


def _event_preview_lines(text: str, font: QFont, width: int, limit: int) -> str:
    """Wrap event text to ``width`` and elide whatever exceeds ``limit`` lines."""
    lines = []
    for paragraph in text.split("\n"):
        if not paragraph:
            lines.append("")
        else:
            layout = QTextLayout(paragraph, font)
            option = QTextOption()
            option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
            layout.setTextOption(option)
            layout.beginLayout()
            raw = paragraph.encode("utf-16-le")
            while True:
                line = layout.createLine()
                if not line.isValid():
                    break
                line.setLineWidth(max(1, width))
                start = line.textStart() * 2
                end = (line.textStart() + line.textLength()) * 2
                lines.append(raw[start:end].decode("utf-16-le", errors="replace").rstrip())
                if len(lines) > limit:
                    break
            layout.endLayout()
        if len(lines) > limit:
            break
    if len(lines) > limit:
        lines = lines[:limit]
        metrics = QFontMetrics(font)
        while lines[-1] and metrics.horizontalAdvance(lines[-1] + "...") > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "..."
    return "\n".join(lines)


class ConfirmCard:
    """Mixin building the themed card: badge, title, message, detail, buttons.

    Hosts supply the Qt base and implement `_finish_choice(kind)`.
    """

    def __init__(self, parent, title: str, message: str, *, detail: str = "",
                 detail_max_lines: Optional[int] = None, detail_ltr: bool = False,
                 detail_rich: bool = False,
                 confirm_text: str = "تأیید", cancel_text: str = "انصراف",
                 danger: bool = True, width: int = 340,
                 glyph: Optional[str] = None,
                 actions: Optional[List[Tuple[str, ...]]] = None):
        super().__init__(parent)
        # Shared by both hosts: without it the rounded card paints square
        # corners, which is invisible on a dialog's own surface but shows
        # against the calendar's translucent popup.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self._danger = danger
        self._actions = self._normalize_actions(
            actions, confirm_text, cancel_text, danger)
        self.buttons: List[QPushButton] = []
        self._event_preview_scroll = None
        # Set when the detail box is a scrolling one (see _fit_detail_scroll):
        # the line budget its text may grow to before the box scrolls instead.
        self._detail_line_cap: Optional[int] = None

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(20, 20, 20, 16)
        main_layout.setSpacing(8)

        # Icon badge: a colored circle with a white glyph, centered like the
        # rest of the content. Trash marks destructive asks; the rotate glyph
        # marks replacements/updates - both at a glance, before any text.
        badge_row = QHBoxLayout()
        default_glyph = APP_CONFIG.FAS.FA_TRASH if danger else APP_CONFIG.FAS.FA_ARROWS_ROTATE
        self.icon_badge = QLabel(glyph if glyph else default_glyph)
        self.icon_badge.setAccessibleName(title)
        self.icon_badge.setFixedSize(48, 48)
        self.icon_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge_row.addStretch()
        badge_row.addWidget(self.icon_badge)
        badge_row.addStretch()
        main_layout.addLayout(badge_row)

        self.title_label = QLabel(title)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.title_label)

        # A surface that carries everything in ``detail`` (the calendar's
        # distance notice) leaves no headline, so the label is hidden rather
        # than reserving its font height as dead air above the box.
        # The layout must take the label in BEFORE any visibility call: a
        # parentless QLabel is a top-level window, so setVisible(True) on it
        # would raise a real native frame at (0,0) for as long as it takes
        # addWidget to reparent (and hide) it - a visible flash of an empty
        # framed window on every dialog construction.
        self.message_label = QLabel(message)
        self.message_label.setWordWrap(True)
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.message_label)
        self.message_label.setVisible(bool(message))

        # Optional preview in its own rounded box, so the event text never blurs
        # into the question line. Same ordering rule as the message label above.
        self.detail_label = QLabel(detail)
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        # A rich detail is the release notes: its source stays plain (the
        # checker's structured excerpt) and the block is rendered from the live
        # palette, so a theme change can re-dress it without the caller holding
        # any markup. Every other detail stays PlainText - markup in an event
        # preview must be shown as characters, not interpreted.
        self._detail_source = detail
        self._detail_rich = bool(detail_rich) and bool(detail)
        if self._detail_rich:
            self.detail_label.setTextFormat(Qt.TextFormat.RichText)
        # Reading matter: the first line sits on the box's top padding. The
        # horizontal half is the card's own axis - the badge, title, question
        # and buttons all centre, so a one-word event parked flush against one
        # edge of its box read as a layout bug. ``AlignHCenter`` centres the
        # line without the vertical half Qt folds into plain ``AlignCenter``,
        # which floated a pinned label's text into the middle of its box and
        # left a dead band above the first line and below the last.
        self._detail_ltr = bool(detail_ltr)
        if self._detail_ltr:
            # Release notes are published in English: their own reading
            # direction, so the sentences and their bullets keep their order
            # and the rail rides the right-hand edge (see below). An edge,
            # unlike a centre, is what Qt mirrors through the widget's
            # direction - so the pin carries ``AlignAbsolute``: a bare
            # AlignLeft inside the RTL card put the block on the RIGHT edge
            # and the whole card read as if it were laid out LTR.
            self.detail_label.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            self.detail_label.setAlignment(Qt.AlignmentFlag.AlignLeft
                                           | Qt.AlignmentFlag.AlignAbsolute
                                           | Qt.AlignmentFlag.AlignTop)
        else:
            self.detail_label.setAlignment(Qt.AlignmentFlag.AlignHCenter
                                           | Qt.AlignmentFlag.AlignTop)
        main_layout.addWidget(self.detail_label)
        self.detail_label.setVisible(bool(detail))
        if detail and detail_max_lines:
            # A detail with a cap is a scrolling box: its text is as long as the
            # release (or the ask) made it, and the card must not grow past the
            # work area to fit it. Only the budget is recorded here - the box
            # itself is built and fitted at the end of __init__, once the
            # buttons (and so the card's width) are in place.
            self._detail_line_cap = max(1, int(detail_max_lines))

        # No extra spacing before the buttons: the layout's own 8px gap is the
        # same gap the box got above it, so the detail card sits centered
        # between its neighbours instead of carrying 14px of air below it.
        button_row = QHBoxLayout()
        button_row.setSpacing(10)
        for text, kind, display in self._actions:
            # The caption is painted in a display form and ANSWERED in its own
            # wording: a styled button lays a mixed caption out left to right
            # whatever the app's direction is (see display_text.rtl_base_text),
            # so the paragraph base has to ride the string - while `choice` and
            # the handler keep the words the caller passed, which is what every
            # `choice == "…"` branch compares against. A third element says the
            # caption differently to the reader without changing the answer.
            button = FocusRingButton(rtl_base_text(display))
            button.setAccessibleName(display)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(self._make_choice_handler(button, kind, text))
            # Equal-width buttons; RTL puts the first add on the right, keeping
            # the leading action on the leading side as before.
            button_row.addWidget(button, 1)
            self.buttons.append(button)
        main_layout.addLayout(button_row)
        # Width floor from the caller, raised to whatever the button row needs:
        # equal stretch shrinks every button to the same width, so one long
        # caption («فردا دوباره بپرس») would clip all three buttons. The
        # caller's floor is kept on the card: apply_notice re-raises the fixed
        # width the same way once a replaced notice brings its own captions.
        self._width_floor = width
        self.setFixedWidth(max(self._width_floor, self._minimum_width_for_buttons()))
        self.choice: Optional[str] = None  # set to the clicked button's text
        # Default two-button flow keeps its named accessors (tests/callers).
        if actions is None:
            self.confirm_button = self.buttons[0]
            self.cancel_button = self.buttons[1]

        # The actions are one visual line. The row is
        # added first-action-on-the-right under RTL, so the left-to-right walk
        # is the add order reversed; the map pins what Qt's geometric walk
        # happened to do with two equal buttons and keeps it at three.
        install_arrow_rows(self, [ArrowRow(*reversed(self.buttons))])

        self.update_styles()
        self._pin_message_height()
        if self._detail_line_cap:
            self._fit_detail_scroll()

    def _finish_choice(self, kind: str) -> None:
        """End the card once an action was chosen. Host-supplied.

        ``kind`` is the button's style kind, so a host can tell a ghost
        (cancel-flavoured) click from a leading one without re-reading the
        caption.
        """
        raise NotImplementedError

    def _pin_message_height(self):
        """Fit the message label exactly around its wrapped text.

        A word-wrapped QLabel's sizeHint badly over-estimates (Qt's wrapped-text
        hint heuristic prefers a roughly square block). The card's height was
        fixed from those inflated hints and then re-flowed at the real width, and
        the surplus was smeared across the title and message rows - a visible band
        of dead air between the header and the reason text (worst on short
        one-line messages, whose inflated hint claimed twice the real need).
        Pinning the label to ``heightForWidth`` at the card's real inner width
        gives the layout its true need. Long, wrapping messages already matched
        their hint and are unaffected.
        """
        if not self.message_label.text():
            return
        self.message_label.ensurePolished()
        margins = self.layout().contentsMargins()
        inner_width = self.width() - margins.left() - margins.right()
        height = self.message_label.heightForWidth(inner_width)
        if height > 0:
            self.message_label.setFixedHeight(height)

    def _pin_detail_height(self):
        """Fit the detail box exactly around its wrapped text.

        The same wrapped-hint overshoot ``_pin_message_height`` solves for the
        message, in the preview box: a detail measured before the QSS font is
        polished (or at a not-yet-final width) leaves the window one line
        short and the preview clipped until some later geometry pass re-flows
        the card - visibly, on a shown dialog, at the first drag.
        """
        if not self.detail_label.text():
            return
        if self._event_preview_scroll is not None:
            # The preview already pinned itself at the scroll viewport's width;
            # re-pinning at the card's wider inner width would cut its last line.
            return
        self.detail_label.ensurePolished()
        margins = self.layout().contentsMargins()
        inner_width = self.width() - margins.left() - margins.right()
        height = self.detail_label.heightForWidth(inner_width)
        if height > 0:
            self.detail_label.setFixedHeight(height)

    def _refit(self):
        """Decide the card's geometry once, from live QSS metrics.

        ``setFixedWidth`` lands on the button captions first, then the wrapped
        labels are pinned to their real ``heightForWidth`` at that width and
        the size is taken from the layout hint. Measuring anything before the
        QSS font is polished leaves fixed widths and pinned heights computed
        from a different font than the one that renders - the layout minimum
        then grows after show() and the next geometry pass visibly re-flows
        the window. ``exec_centered`` and ``apply_notice`` call this, so every
        presentation path makes the same decisions in the same order.
        """
        self.ensurePolished()
        self.setFixedWidth(max(self._width_floor, self._minimum_width_for_buttons()))
        self._pin_message_height()
        if self._detail_line_cap:
            self._fit_detail_scroll()
        self._pin_detail_height()
        self.adjustSize()

    def set_message(self, text: str) -> None:
        """Refill the headline, releasing the height pinned for the old wording.

        The pin is a ``setFixedHeight``; clearing it to 0 before re-measuring
        keeps the previous wording's height from surviving into the new one.
        """
        self.message_label.setFixedHeight(0)
        self.message_label.setText(text)
        self.message_label.setVisible(bool(text))
        self._pin_message_height()

    def set_detail(self, text: str) -> None:
        """Refill the detail box, hiding it when there is nothing to show.

        The pin is a ``setFixedHeight``; clearing it to 0 before re-measuring
        keeps the previous wording's height from surviving into the new one,
        the same rule ``set_message`` applies to its own pin. A detail that
        arrived with a line cap loses it - and a rich one loses its rendering
        with it: a re-worded notice is plain text in the plain box shape unless
        its new text asks otherwise.
        """
        self._detail_line_cap = None
        self._detail_rich = False
        self._detail_source = text
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        self._drop_event_preview_scroll()
        self.detail_label.setFixedHeight(0)
        self.detail_label.setText(text)
        self.detail_label.setVisible(bool(text))
        self._pin_detail_height()

    def _fit_detail_scroll(self) -> None:
        """Fit the scrolling detail box to its text, capped at its line budget.

        The shape the delete card's event preview already had, for the same
        reason: the words belong to the caller and their length is not the
        card's to assume. A short text renders exactly like the plain detail
        box (the label keeps its own border and fill, the host adds no chrome);
        a long one keeps the card's height and scrolls inside the box.

        The LABEL keeps its full height and the HOST is the capped window onto
        it. A label pinned to the cap instead would simply paint its first
        lines and drop the rest: the scroll area views a widget that already
        fits its viewport, so no rail appears and the notes past the cap are
        unreachable.
        """
        cap = self._detail_line_cap
        if not cap:
            return
        scroll = self._ensure_event_preview_scroll()
        self.ensurePolished()
        self.detail_label.ensurePolished()
        viewport_width = self._detail_viewport_width()
        self.detail_label.setFixedHeight(0)
        needed = self.detail_label.heightForWidth(viewport_width)
        line_height = max(1.0, QFontMetricsF(self.detail_label.font()).lineSpacing())
        ceiling = int(cap * line_height)
        if self._detail_rich and needed > ceiling:
            ceiling = self._whole_row_ceiling(viewport_width, ceiling)
        self.detail_label.setFixedHeight(needed)
        scroll.setFixedHeight(EVENT_PREVIEW_BOX_CHROME_PX + min(needed, ceiling))
        scroll.show()
        self.layout().invalidate()
        self.layout().activate()
        self.adjustSize()

    def _whole_row_ceiling(self, width: int, ceiling: int) -> float:
        """``ceiling`` moved back to the end of a whole rendered row.

        The line count is arithmetic anyone can do, but a notes row carries its
        own spacing above and below it, so ``cap`` line boxes do not land
        between two rows: the box then sliced the row it overlapped through the
        middle of its glyphs. The rows are measured through the label itself,
        because only the label knows the box's own padding, the wrapped heights
        and the QSS font - a second document would have to guess all three.

        Only the rows that can fit are measured (the walk stops at the first
        that does not), which is why this costs the visible window's worth of
        layout work rather than the release's. A single row taller than the
        whole window has no boundary to land on, and the arithmetic answer is
        then the only one available.
        """
        source = (self._detail_source or "").split("\n")
        palette = APP_CONFIG.get_current_palette()
        boundary = 0.0
        try:
            for count in range(1, len(source)):
                self.detail_label.setText(
                    release_notes_html("\n".join(source[:count]), palette))
                height = self.detail_label.heightForWidth(width)
                if height > ceiling:
                    break
                boundary = height
        finally:
            self.detail_label.setText(release_notes_html(self._detail_source,
                                                         palette))
        return boundary or ceiling

    def _detail_viewport_width(self) -> int:
        """The width the detail text column is laid out at.

        The rail keeps its own width out of the text column even when the box
        has nothing to scroll, and the frame takes its border: measured once,
        because a label wrapped at a wider width re-wraps when the rail shows
        and its pinned height is then a line short.
        """
        margins = self.layout().contentsMargins()
        inner_width = max(1, self.width() - margins.left() - margins.right())
        return max(1, inner_width - 2 * EVENT_PREVIEW_BOX_BORDER_PX
                   - EVENT_PREVIEW_RAIL_PX)

    def _ensure_event_preview_scroll(self):
        """Put the detail label in a scroll host the first time it is needed.

        Only the preview scrolls; the title, question and buttons stay outside
        it, so a card that cannot show even two preview lines still shows its
        whole ask. The host is created lazily because every other card shape
        (merge, notices, update prompts) keeps the plain detail label.
        """
        if self._event_preview_scroll is None:
            scroll = QScrollArea(self)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            # The vertical air bands sit OUTSIDE the scrolling text: the box
            # keeps its breathing room at the top and bottom whatever the
            # scroll position, and the visible window is exactly a whole number
            # of lines. The rail is always on (its width is reserved in the
            # measurement, so text laid out once never re-wraps under it).
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            # The rail rides the reading edge: the box follows the detail
            # text's own direction, so an English notes block scrolls with its
            # bar on the right and an RTL preview keeps it on the left.
            scroll.setLayoutDirection(
                Qt.LayoutDirection.LeftToRight if self._detail_ltr
                else Qt.LayoutDirection.RightToLeft)
            scroll.setViewportMargins(0, EVENT_PREVIEW_AIR_PX,
                                      0, EVENT_PREVIEW_AIR_PX)
            scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
            # The preview quotes the event; it is reading matter, not a
            # control, so Tab goes straight from the card's message to its
            # buttons.
            scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            old_item = self.layout().replaceWidget(self.detail_label, scroll)
            del old_item  # replaceWidget hands ownership back to Python
            scroll.setWidget(self.detail_label)
            scroll.verticalScrollBar().rangeChanged.connect(self._dress_detail_rail)
            # A newly created child reads as "not hidden" to its layout item,
            # so an unshown host would contribute its own 52px hint to the
            # fixed-chrome measurement and cost the preview two lines.
            scroll.hide()
            self._event_preview_scroll = scroll
            # Dressed on creation: the first offer that scrolls shows the app's
            # own rounded rail, never the stock Windows bar.
            self._style_detail_scroll()
        return self._event_preview_scroll

    def _drop_event_preview_scroll(self) -> None:
        """Return the detail label to the plain card shape."""
        scroll = self._event_preview_scroll
        if scroll is None:
            return
        self._event_preview_scroll = None
        self.detail_label.setParent(self)
        old_item = self.layout().replaceWidget(scroll, self.detail_label)
        del old_item
        scroll.deleteLater()
        # Back to the plain card: the label carries the box again.
        self._style_detail_label()

    def set_event_preview(self, text: str, max_height: int) -> None:
        """Fit an event preview inside ``max_height``, eliding or scrolling it.

        The line budget is measured from what the card's other rows leave of
        the host's height, so the card never outgrows the window it is asking
        in. Text beyond the budget is cut with dots; if even the two-line floor
        does not fit (a tiny window at a high scale), the preview area scrolls
        inside the card instead.
        """
        scroll = self._event_preview_scroll
        if scroll is not None:
            scroll.hide()
        self.detail_label.hide()
        if not text:
            self.adjustSize()
            return
        scroll = self._ensure_event_preview_scroll()
        # The first call happens before the overlay/dialog is shown, so the
        # card's own polish alone would leave the buttons' QSS metrics
        # unpolished and inflate the fixed chrome - the same text would then
        # buy fewer lines on open than on a later refill.
        self.ensurePolished()
        for widget in (self.title_label, self.message_label, *self.buttons):
            widget.ensurePolished()
        self.detail_label.ensurePolished()
        self._pin_message_height()
        self.layout().invalidate()
        self.layout().activate()
        available = max(1, max_height - self.layout().sizeHint().height()
                        - self.layout().spacing())
        viewport_width = self._detail_viewport_width()
        # The eliding fitter works on the text column inside the box: the
        # air bands and the text's own inset are not text width.
        text_width = max(1, viewport_width - 2 * EVENT_PREVIEW_TEXT_INSET_PX)
        font = self.detail_label.font()
        line_height = max(1.0, QFontMetricsF(font).lineSpacing())
        max_lines = int((available - EVENT_PREVIEW_BOX_CHROME_PX) // line_height)
        lines = max(EVENT_PREVIEW_MIN_LINES,
                    min(EVENT_PREVIEW_MAX_LINES, max(1, max_lines)))
        preview = _event_preview_lines(text, font, text_width, lines)
        self.detail_label.setFixedHeight(0)
        self.detail_label.setText(preview)
        self.detail_label.show()
        box_height = self.detail_label.heightForWidth(viewport_width)
        self.detail_label.setFixedHeight(box_height)
        scroll.setFixedHeight(min(available,
                                  box_height + EVENT_PREVIEW_BOX_CHROME_PX))
        scroll.show()
        self.layout().invalidate()
        self.layout().activate()
        self.adjustSize()

    def apply_notice(self, title: str, message: str, *, detail: str = "",
                     danger: bool = False, glyph: Optional[str] = None,
                     button_text: Optional[str] = None) -> None:
        """Re-word a single-button notice in place.

        Lets an already-open notice be refreshed when a newer result of the same
        kind replaces it, instead of stacking a second window. Intended for the
        one-button notice shape only (``actions`` of length 1).
        """
        self._danger = danger
        self.title_label.setText(title)
        self.icon_badge.setAccessibleName(title)
        if glyph is not None:
            self.icon_badge.setText(glyph)
        caption = button_text if button_text is not None else self._actions[0][0]
        kind = "danger" if danger else "accent"
        self._actions[0] = (caption, kind, caption)
        self.buttons[0].setText(rtl_base_text(caption))
        self.buttons[0].setAccessibleName(caption)
        self.set_message(message)
        self.set_detail(detail)
        self.update_styles()
        # Refit rather than adjustSize: the new captions and wording need both
        # the width re-raised (a fixed width cannot grow through adjustSize,
        # and a replacement caption can outgrow the constructor's captions)
        # and the heights re-pinned once that width is final - with only the
        # width re-raised, adjustSize would take its hint from pins measured
        # at the old width.
        self._refit()

    def _normalize_actions(self, actions, confirm_text: str, cancel_text: str,
                           danger: bool) -> List[Tuple[str, str, str]]:
        """Every action as ``(caption, kind, display)``.

        ``caption`` is the answer (what ``choice`` records), ``display`` is what
        the button paints and names itself - the default two-button pair spells
        the same words three times. A caller that has something extra to say
        about the click («دانلود (۲۹.۲ مگابایت)») supplies it as a third
        element, so the sentence never becomes the value a branch compares.
        """
        raw = actions if actions else [
            (confirm_text, "danger" if danger else "accent"),
            (cancel_text, "ghost"),
        ]
        normalized = []
        for action in raw:
            caption, kind = action[0], action[1]
            display = action[2] if len(action) > 2 else caption
            normalized.append((caption, kind, display))
        return normalized

    def _minimum_width_for_buttons(self) -> int:
        """Dialog width at which no button caption ever clips.

        Qt measures sizeHint before the QSS font lands, and the shared button
        styles hard-code 18px side padding, so the requirement is measured
        here with the same family/weight the stylesheets ask for: caption
        advance + 2x18px padding + 2px border per button, plus the row's
        margins and spacing, times a small raster-safety factor.
        """
        font = QFont(APP_CONFIG.FONT_FAMILY, 10)
        font.setBold(True)
        metrics = QFontMetrics(font)
        margins = self.layout().contentsMargins()
        total = margins.left() + margins.right()
        for i, (_text, _kind, display) in enumerate(self._actions):
            total += metrics.horizontalAdvance(display) + 38  # 2x18 padding + 2 border
            if i:
                total += 10  # button_row spacing
        return int(total * 1.1)

    def _make_choice_handler(self, button: QPushButton, kind: str, caption: str):
        """Record the click, then let the host finish.

        The answer is read from the action slot bound to THIS button at click
        time, so a notice re-worded by ``apply_notice`` records its current
        logical caption and kind, never the constructor's stale pair.
        """

        def handler():
            index = self.buttons.index(button)
            current_caption, current_kind, _display = self._actions[index]
            self.choice = current_caption
            self._finish_choice(current_kind)
        return handler

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_rounded_card(painter, self.rect(),
                           APP_CONFIG.current_palette['BACKGROUND_COLOR'],
                           APP_CONFIG.current_palette['MENU_BORDER_COLOR'], 15)

    def update_styles(self):
        palette = APP_CONFIG.get_current_palette()
        badge_color = palette['HOLIDAY_COLOR'] if self._danger else palette['ACCENT_COLOR']
        self.icon_badge.setStyleSheet(
            f"background-color: {badge_color}; "
            f"color: {on_accent_text_color(badge_color)}; border-radius: 24px;"
            f"font-family: '{APP_CONFIG.FONT_AWESOME_FAMILY}'; font-size: 20px;")
        self.title_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
            f"font-size: 16px; font-weight: bold; background: transparent; border: none;")
        self.message_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
            f"font-size: 13px; background: transparent; border: none;")
        self._render_detail()
        self._style_detail_label()
        self._style_detail_scroll()
        for button, (_text, kind, _display) in zip(self.buttons, self._actions):
            button.setStyleSheet(BUTTON_KINDS[kind](palette))
        self.update()

    def _render_detail(self) -> None:
        """Fill the detail label from its source, in the shape it asked for.

        A rich detail (the release notes) is rebuilt from the live palette, so
        the card's ink follows an applied theme; a plain one is already its own
        text and needs nothing. The height pins below read whatever text this
        leaves, which is why ``update_styles`` renders before it styles.
        """
        if not self._detail_rich:
            return
        self.detail_label.setText(
            release_notes_html(self._detail_source,
                               APP_CONFIG.get_current_palette()))

    def _style_detail_label(self) -> None:
        """Dress the detail text: a framed box on its own, a bare column inside.

        The box's frame, fill and air belong to whichever widget owns them: on
        the plain card the label IS the box, and in the scrolling shape the
        host is, because a frame painted on the label scrolls away with the
        text and took the box's bottom border and rounded corners with it.
        """
        palette = APP_CONFIG.get_current_palette()
        if self._event_preview_scroll is None:
            box = (f"background-color: {palette['INPUT_BG_COLOR']};"
                   f" border: 1px solid {palette['CALENDAR_BORDER_COLOR']};"
                   f" border-radius: 10px;"
                   f" padding: {EVENT_PREVIEW_AIR_PX}px 10px;")
        else:
            box = ("background: transparent; border: none;"
                   f" padding: 0px {EVENT_PREVIEW_TEXT_INSET_PX}px;")
        self.detail_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}';"
            f" font-size: 13px; {box}")

    def _style_detail_scroll(self) -> None:
        """Dress the scrolling detail host, its frame and its rail.

        The HOST owns the box's fill, border and radius, and the label goes
        transparent inside it: a label carrying the frame scrolls the frame
        away with its text, so the box lost its bottom border and its rounded
        corners the moment the notes were longer than the window - the exact
        shape that read as "the text is cut off".
        """
        scroll = self._event_preview_scroll
        if scroll is None:
            return
        self._style_detail_label()
        palette = APP_CONFIG.get_current_palette()
        scroll.setStyleSheet(
            f"QScrollArea {{ background-color: {palette['INPUT_BG_COLOR']};"
            f" border: {EVENT_PREVIEW_BOX_BORDER_PX}px solid {palette['CALENDAR_BORDER_COLOR']};"
            f" border-radius: 10px; }}")
        self._dress_detail_rail(scroll.verticalScrollBar().minimum(),
                                scroll.verticalScrollBar().maximum())

    def _dress_detail_rail(self, _minimum: int = 0, maximum: int = 0) -> None:
        """Ink the rail only when there is somewhere to scroll.

        The band is reserved whether or not the box scrolls, and an empty range
        paints the handle across the whole track - one full-length pill that
        promises movement that does not exist.
        """
        scroll = self._event_preview_scroll
        if scroll is None:
            return
        bar = scroll.verticalScrollBar()
        scrolled = maximum > 0 or bar.maximum() > 0
        bar.setStyleSheet(
            scrollbar_stylesheet(APP_CONFIG.get_current_palette(), width=8,
                                 top_margin=EVENT_PREVIEW_RAIL_CORNER_PX,
                                 bottom_margin=EVENT_PREVIEW_RAIL_CORNER_PX)
            if scrolled else EMPTY_RAIL_STYLE)
