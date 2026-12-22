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
  separating "what happens" from "to what".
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
from utils.ui_helpers import (FocusRingButton, accent_button_stylesheet, danger_button_stylesheet,
                              ghost_button_stylesheet, on_accent_text_color,
                              paint_rounded_card)

# Button kinds -> stylesheet builders; ``choose`` labels pick from these.
BUTTON_KINDS = {
    "accent": lambda palette: accent_button_stylesheet(palette),
    "danger": lambda palette: danger_button_stylesheet(palette),
    "ghost": lambda palette: ghost_button_stylesheet(palette),
}

EVENT_PREVIEW_MAX_LINES = 8
EVENT_PREVIEW_MIN_LINES = 2
EVENT_PREVIEW_MARGIN_PX = 12
# The detail box's 10px vertical padding and 1px border, twice over, plus the
# couple of pixels a wrapped QLabel adds around its text.
EVENT_PREVIEW_BOX_CHROME_PX = 24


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
                 confirm_text: str = "تأیید", cancel_text: str = "انصراف",
                 danger: bool = True, width: int = 340,
                 glyph: Optional[str] = None,
                 actions: Optional[List[Tuple[str, str]]] = None):
        super().__init__(parent)
        # Shared by both hosts: without it the rounded card paints square
        # corners, which is invisible on a dialog's own surface but shows
        # against the calendar's translucent popup.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self._danger = danger
        self._actions = actions if actions else [
            (confirm_text, "danger" if danger else "accent"),
            (cancel_text, "ghost"),
        ]
        self.buttons: List[QPushButton] = []
        self._event_preview_scroll = None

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
        self.detail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.detail_label)
        self.detail_label.setVisible(bool(detail))

        main_layout.addSpacing(6)

        button_row = QHBoxLayout()
        button_row.setSpacing(10)
        for text, kind in self._actions:
            button = FocusRingButton(text)
            button.setAccessibleName(text)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(self._make_choice_handler(button, kind))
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
        the same rule ``set_message`` applies to its own pin.
        """
        self._drop_event_preview_scroll()
        self.detail_label.setFixedHeight(0)
        self.detail_label.setText(text)
        self.detail_label.setVisible(bool(text))
        self._pin_detail_height()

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
            scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
            # The preview quotes the event; it is reading matter, not a
            # control, so Tab goes straight from the card's message to its
            # buttons.
            scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            old_item = self.layout().replaceWidget(self.detail_label, scroll)
            del old_item  # replaceWidget hands ownership back to Python
            scroll.setWidget(self.detail_label)
            # A newly created child reads as "not hidden" to its layout item,
            # so an unshown host would contribute its own 52px hint to the
            # fixed-chrome measurement and cost the preview two lines.
            scroll.hide()
            self._event_preview_scroll = scroll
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
        margins = self.layout().contentsMargins()
        inner_width = max(1, self.width() - margins.left() - margins.right())
        bar_width = scroll.verticalScrollBar().sizeHint().width()
        # Wrap for the narrower of the two states: once the preview scrolls,
        # the bar takes its width out of the label and every line must still
        # fit without re-wrapping.
        text_width = max(1, inner_width - bar_width - EVENT_PREVIEW_BOX_CHROME_PX)
        font = self.detail_label.font()
        line_height = max(1.0, QFontMetricsF(font).lineSpacing())
        max_lines = int((available - EVENT_PREVIEW_BOX_CHROME_PX) // line_height)
        lines = max(EVENT_PREVIEW_MIN_LINES,
                    min(EVENT_PREVIEW_MAX_LINES, max(1, max_lines)))
        preview = _event_preview_lines(text, font, text_width, lines)
        self.detail_label.setFixedHeight(0)
        self.detail_label.setText(preview)
        self.detail_label.show()
        box_height = self.detail_label.heightForWidth(max(1, inner_width - bar_width))
        self.detail_label.setFixedHeight(box_height)
        scroll.setFixedHeight(min(available, box_height))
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
        caption = button_text if button_text is not None else self.buttons[0].text()
        kind = "danger" if danger else "accent"
        self._actions[0] = (caption, kind)
        self.buttons[0].setText(caption)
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
        for i, (text, _kind) in enumerate(self._actions):
            total += metrics.horizontalAdvance(text) + 38  # 2x18 padding + 2 border
            if i:
                total += 10  # button_row spacing
        return int(total * 1.1)

    def _make_choice_handler(self, button: QPushButton, kind: str):
        """Record the click, then let the host finish.

        The kind is bound per button - deriving it from the clicked text inside
        the closure would break duplicate labels and re-lookups.
        """

        def handler():
            self.choice = button.text()
            self._finish_choice(kind)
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
        self.detail_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
            f"font-size: 13px; font-weight: bold; background-color: {palette['INPUT_BG_COLOR']}; "
            f"border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; border-radius: 10px; padding: 10px 12px;")
        for button, (_text, kind) in zip(self.buttons, self._actions):
            button.setStyleSheet(BUTTON_KINDS[kind](palette))
        self.update()
