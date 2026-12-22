"""
Help Window
-----------

The F1 help page: a section rail with a search field and one scrolling page at
a time.

The text lives in ``help_content`` as data - this module only lays it out, the
same split as ``themes.py`` against the theme gallery - so the page can be
reviewed and corrected as prose without touching layout code. Mixed
Persian/Latin strings reach the labels through ``utils.display_text``, which is
the one place their direction and isolation are decided.
"""
import html
import unicodedata
from typing import List, Optional, Tuple

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QLinearGradient,
                           QPainter, QPainterPath, QPen)
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QSizePolicy, QStyle, QStyledItemDelegate,
                               QVBoxLayout, QWidget)

from config import APP_CONFIG
from help_content import (HELP_SECTIONS, HELP_TITLE, HelpRow, HelpSection,
                          HelpShortcut)
from utils.date_utils import to_persian_digits
from utils.display_text import isolate_latin, rtl_display_text
from utils.logger import setup_logging
from utils.ui_helpers import (FramelessDragForwarder, FramelessDragHandle,
                              KeyboardFocusRingMixin, ReservedRailScrollArea,
                              SCROLL_BOTTOM_PAD_PX, contrast_ratio,
                              focus_ring_ink, legible_on, mix_colors, muted_ink,
                              palette_on_accent_text, rgba_string,
                              scrollbar_stylesheet, window_height_for_screen)
from ui.widgets.window_chrome import WindowTitleBar, apply_windows_styles
from .base_window import BaseFramelessWindow

logger = setup_logging(__name__)

# The rail's fixed column: wide enough for the longest section title on one
# line, narrow enough that the pages keep the width their paragraphs need.
SECTION_RAIL_WIDTH_PX = 194
# The caption row is the 30px square the window buttons are (WindowTitleBar's
# update_styles): pinning the row to their height lets the page column beside it
# start on the same line, exactly.
CAPTION_BAR_HEIGHT_PX = 30
# A rail row is the painted line plus its padding (the design's 6px 12px), not
# a share of the column: stretching the nine rows to fill the height spread
# them ~11px apart and read as a list of boxes rather than a compact index.
# The floor only keeps a row tappable on a raster with small metrics.
RAIL_ITEM_MIN_HEIGHT_PX = 30
RAIL_FONT_PX = 13
RAIL_ITEM_PAD_PX = 12
RAIL_ITEM_VERTICAL_PAD_PX = 6
RAIL_RADIUS_PX = 10

# A card's own geometry, shared by every row. The side padding is measured
# against the longest body: at 13px the data page's 198-character store row
# wrapped a fourth line, so the card gives those pixels back to the text.
CARD_RADIUS_PX = 12
CARD_SIDE_PAD_PX = 10
CARD_VERTICAL_PAD_PX = 8
CARD_GAP_PX = 6
# A card is told apart from the page by its fill alone, which fails on a theme
# whose two fills are all but the same colour (the high-contrast pack's black
# page and near-black card). Below this ratio the card takes a hairline in the
# palette's own border colour instead - the structure a reader needs, in the
# colour they picked.
CARD_FILL_SEPARATION = 1.10

# A keycap sits on a card that is itself INPUT_BG_COLOR, so an INPUT_BG fill
# would leave the key with nothing but its border - and on the dark packs the
# calendar border is all but INPUT_BG too. The pill is lifted off its ground
# the way the event manager's reminder chip is (INPUT_BG toward TEXT), and the
# border is the palette's own where that separates from the lifted fill.
KEYCAP_LIFT = 0.07
KEYCAP_EDGE_LIFT = 0.25
KEYCAP_EDGE_SEPARATION = 1.25
# The pill's box, stated once for the stylesheet and the height: a keycap is the
# SAME height everywhere in the window, so a cell that grows (a wrapped action
# label or an entry that spans both columns) can never stretch the key beside
# it. The height is measured off this same recipe once per process, because
# QSS rounds the font and the box to the raster's whole pixels.
KEYCAP_FONT_PX = 11
KEYCAP_SIDE_PAD_PX = 7
KEYCAP_VERTICAL_PAD_PX = 1
KEYCAP_BORDER_PX = 1
KEYCAP_BOTTOM_BORDER_PX = 2
KEYCAP_RADIUS_PX = 7
# A shortcut cell is one key group plus its action, with this gap between them
# and this much air at its sides. Both are read back when the grid decides
# whether an entry fits a half column.
KEY_CELL_SIDE_PAD_PX = 10
KEY_CELL_VERTICAL_PAD_PX = 4
KEY_CELL_SPACING_PX = 8
# A cell is given its full width whenever the label would otherwise wrap by
# this many pixels or less; a fractional raster can leave the label a pixel
# short of its advance even when the arithmetic says it fits.
KEY_CELL_FIT_SLACK_PX = 1

# The body's ink is TEXT_COLOR blended toward the card it prints on. The 85%
# blend is the design's intent; a pack whose blend falls short of the reading
# target walks its ink back toward the full TEXT_COLOR - the only lever a
# palette leaves without inventing a colour. Some low-contrast pastel packs
# cannot reach the 7:1 target even at full text, so 4.5:1 is the hard floor
# every pack must clear (pinned by the sweep test).
BODY_INK_WEIGHT = 0.85
BODY_TARGET_RATIO = 7.0
BODY_MIN_RATIO = 4.5
# A tip callout is the page tinted toward the accent. Its text is the full
# TEXT_COLOR, so the tint gives way - toward the untinted page - on any pack
# whose page contrast is already near the floor (the tinted ground would
# swallow the text).
TIP_TINT = 0.12
TIP_TARGET_RATIO = 7.0
TIP_MIN_RATIO = 4.5

# The body's line pitch is stated in pixels, derived from the font's own pixel
# size: Qt resolves a percentage line-height against the font's natural line
# spacing (about 1.5x its size on Vazirmatn), so ``line-height:185%`` tripled
# the pitch instead of setting it. 1.7x the size is the design's reading
# rhythm.
LINE_PITCH_RATIO = 1.7
BODY_FONT_SIZE = "13.5px"
KEY_ACTION_FONT_SIZE = "12.5px"

SEARCH_ACCESSIBLE_NAME = "جستجو در راهنما"
RESULTS_ACCESSIBLE_NAME = "نتایج جستجوی راهنما"

# A keystroke's render is deferred by this much: the broadest queries match
# half the manual, and one letter's render used to freeze the window for
# seconds - typing a word paid that once per letter.
SEARCH_DEBOUNCE_MS = 120

# The scrollbar keeps the event manager's own gutter (its ``rows_layout``): the
# scroll area bleeds into the window band on the track's side and the content
# insets by this much, so the rail never brushes the cards. The shared bottom
# pad ends the content column and the track on one line.
SCROLL_GUTTER_PX = 8
# The content's reading-side inset, kept from the pages' first card line.
PAGE_SIDE_PAD_PX = 4
# The band that fades a scrolled page into its own ground at the window's top
# margin: a scrolled card ends mid-glyph there otherwise.
SCROLL_FADE_HEIGHT_PX = 12

# The empty state is a mark rather than a control, a line that outweighs its
# one sentence, and the sentence in the body's own ink.
EMPTY_ICON_FONT_PX = 28
EMPTY_TITLE_FONT_SIZE = "18px"
EMPTY_TITLE_TEXT = "نتیجه‌ای پیدا نشد"
EMPTY_MESSAGE_TEMPLATE = ("برای «{query}» چیزی پیدا نشد. جور دیگری بنویسید "
                          "یا یکی از بخش‌ها را انتخاب کنید.")
EMPTY_ICON_GAP_PX = 10
EMPTY_TITLE_GAP_PX = 6
# A quoted query long enough to read, short enough to leave the sentence room.
EMPTY_QUERY_MAX_CHARS = 60
# The empty state's floors: the mark is a glyph, the headline is the page's
# loudest line, and the sentence beside it is body-sized text.
EMPTY_ICON_MIN_CONTRAST = 3.0
EMPTY_TITLE_MIN_CONTRAST = 7.0

# Alignment is stated, never defaulted: a term that happens to be Latin-only
# (a key name, an app name) takes its paragraph base from the text, and the
# default left alignment then puts it at the wrong end of an RTL row.
# ``AlignLeading`` is the reading edge in whichever direction the label
# resolved - ``AlignRight`` mirrors to the LEFT edge under RTL.
_TEXT_ALIGN = Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter

_FOLD = str.maketrans({
    "ي": "ی", "ك": "ک", "ى": "ی", "ة": "ه",
    **dict(zip("۰۱۲۳۴۵۶۷۸۹" + "٠١٢٣٤٥٦٧٨٩", "0123456789" * 2)),
})


def _fold(text: str) -> Tuple[str, List[Tuple[int, int]]]:
    """The matching form of ``text``, with each folded character's source span.

    Matching folds away what carries no ink: whitespace and the Unicode format
    characters - the zero-width non-joiner above all - so the manual's
    «نمی‌شود» answers to «نمی شود» and «نمیشود» alike. Letters fold through
    ``_FOLD`` and case, as before.

    ``spans[i]`` is the slice of ``text`` folded character ``i`` came from, so
    a match found in the folded form can be painted back onto the reader's own
    spelling - separators included, since they stay in the original string.
    """
    folded: List[str] = []
    spans: List[Tuple[int, int]] = []
    for index, char in enumerate(text):
        if char.isspace() or unicodedata.category(char) == "Cf":
            continue
        # One source character can fold to several (case folding's ß -> ss);
        # each of them names the same span, so either half marks the whole
        # character.
        for folded_char in char.translate(_FOLD).casefold():
            folded.append(folded_char)
            spans.append((index, index + 1))
    return "".join(folded), spans


def _normalize(text: str) -> str:
    """The matching form alone - what ``_fold`` drops, and why, lives there."""
    return _fold(text)[0]


def _escape(text: str) -> str:
    return html.escape(text, quote=False)


def _rtl(widget: QWidget) -> QWidget:
    """Pin a help-window container to RTL.

    A widget resolves its direction when it is parented, so a container built
    before its parent is known inherits whatever direction that parent had at
    that instant - and a QLabel's ``AlignRight`` mirrors to the *left* edge
    under RTL. Pinning every composed container keeps the manual's pages
    identical however they are built or rendered.
    """
    widget.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    return widget


def _line_pitch_px(css_size: str) -> int:
    """The body's whole-pixel line pitch at ``css_size``.

    The size is resolved through a throwaway label styled exactly like the real
    one, because QSS rounds a fractional px to the raster's whole pixel and the
    metric must read the size the text is actually painted at.
    """
    probe = QLabel("x")
    probe.setStyleSheet(
        f"font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: {css_size};")
    probe.ensurePolished()
    return max(1, round(probe.font().pixelSize() * LINE_PITCH_RATIO))


def _body_ink(palette: dict) -> str:
    """The body's ink: TEXT_COLOR blended toward the card's own fill.

    The 85% blend is the design; a pack whose blend sits under the reading
    target walks its ink back toward the full TEXT_COLOR, one percent at a
    time, until it clears ``BODY_TARGET_RATIO`` or reaches TEXT_COLOR itself
    (a few low-contrast packs cannot reach the target, but every pack clears
    ``BODY_MIN_RATIO`` at full text).
    """
    fill = palette["INPUT_BG_COLOR"]
    text = palette["TEXT_COLOR"]
    weight = BODY_INK_WEIGHT
    ink = mix_colors(fill, text, weight)
    while (contrast_ratio(QColor(ink), QColor(fill)) < BODY_TARGET_RATIO
           and weight < 1.0):
        weight = min(1.0, round(weight + 0.01, 2))
        ink = mix_colors(fill, text, weight)
    return ink


def empty_title_ink(palette: dict) -> str:
    """The empty state's headline ink: the pack's text, lifted only as far as
    the reading floor demands.

    Nine packs ship a softer text colour that cannot carry a headline at 7:1 on
    its own page (Tokyo Night Day's text is 4.5:1); the walk toward the ground's
    opposite pole is the same one the body ink takes, so the headline holds full
    text weight on every pack.
    """
    return legible_on(palette["TEXT_COLOR"], palette["BACKGROUND_COLOR"],
                      EMPTY_TITLE_MIN_CONTRAST)


def empty_icon_ink(palette: dict) -> str:
    """The empty state's mark: the pack's quiet grey, floored so a glyph reads."""
    return muted_ink(palette, palette["BACKGROUND_COLOR"],
                     minimum=EMPTY_ICON_MIN_CONTRAST)


def _tip_ground(palette: dict) -> Tuple[str, float]:
    """The tip's opaque tint and the tint weight it was built with.

    Starting from the design's accent wash, the tint steps back toward the
    plain page on any pack whose full TEXT_COLOR would fall under the reading
    target against it. The walk stops once the ground clears the target or the
    tint reaches zero. The returned ground is opaque, so the measured ink is
    the ink the reader sees (no alpha compositing guess).
    """
    background = palette["BACKGROUND_COLOR"]
    accent = palette["ACCENT_COLOR"]
    text = palette["TEXT_COLOR"]
    weight = TIP_TINT
    ground = mix_colors(background, accent, weight)
    while (weight > 0
           and contrast_ratio(QColor(text), QColor(ground)) < TIP_TARGET_RATIO):
        weight = max(0.0, round(weight - 0.01, 2))
        ground = mix_colors(background, accent, weight)
    return ground, weight


def _keycap_colours(palette: dict) -> Tuple[str, str]:
    """A keycap's fill and its edge, derived from the pack that hosts it.

    The fill is INPUT_BG lifted toward the text colour (the reminder chip's own
    recipe); the edge is the palette's calendar border wherever that already
    separates from the lifted fill, and otherwise the same fill lifted further
    - because on the dark packs the border colour and INPUT_BG are one shade.
    """
    fill = mix_colors(palette["INPUT_BG_COLOR"], palette["TEXT_COLOR"], KEYCAP_LIFT)
    edge = palette["CALENDAR_BORDER_COLOR"]
    if (contrast_ratio(QColor(fill), QColor(edge))
            < KEYCAP_EDGE_SEPARATION):
        edge = mix_colors(fill, palette["TEXT_COLOR"], KEYCAP_EDGE_LIFT)
    return fill, edge


_KEYCAP_HEIGHT_PX: Optional[int] = None


def _keycap_height_px() -> int:
    """The pill's whole height, measured once from the stylesheet it wears.

    QSS rounds the font, the padding and the borders to the raster's whole
    pixels, so the height cannot be arithmetic over the constants. One styled
    probe answers it for every keycap in the process; each pill is then pinned
    to that one value, because a cell that grows (a wrapped action label, or an
    entry that spans both columns) must never stretch the key beside it.
    """
    global _KEYCAP_HEIGHT_PX
    if _KEYCAP_HEIGHT_PX is None:
        probe = QLabel("Ctrl+N")
        probe.setStyleSheet(
            f"QLabel {{"
            f" font-family: '{APP_CONFIG.GREGORIAN_FONT_FAMILY}';"
            f" font-size: {KEYCAP_FONT_PX}px; font-weight: bold;"
            f" padding: {KEYCAP_VERTICAL_PAD_PX}px {KEYCAP_SIDE_PAD_PX}px;"
            f" border: {KEYCAP_BORDER_PX}px solid black;"
            f" border-bottom: {KEYCAP_BOTTOM_BORDER_PX}px solid black;"
            f" border-radius: {KEYCAP_RADIUS_PX}px; }}")
        probe.ensurePolished()
        _KEYCAP_HEIGHT_PX = probe.sizeHint().height()
    return _KEYCAP_HEIGHT_PX


def _highlight_html(text: str, needle: str, highlight: str,
                    ink: str = "") -> str:
    """Escaped rich text with every match of ``needle`` washed in ``highlight``.

    The wash sits on the result card's own fill, so the matched run takes the
    primary ink with it: the body's quieter ink on the accent wash was harder to
    read than the text around it, which is the opposite of what a mark is for.
    ``text`` is already prepared for display, so the isolate controls ride
    outside the matched run and the paragraph keeps its base direction.
    """
    folded, spans = _fold(text)
    if not needle:
        return _escape(text)
    style = f"background-color:{highlight};"
    if ink:
        style += f" color:{ink};"
    pieces: List[str] = []
    cursor = 0
    position = folded.find(needle)
    while position != -1:
        # The folded match names which source characters to mark; the slice
        # between them carries the separators the author wrote, so a word
        # matched across «نمی‌شود» / «نمی شود» is marked whole.
        start = spans[position][0]
        end = spans[position + len(needle) - 1][1]
        pieces.append(_escape(text[cursor:start]))
        pieces.append(f'<span style="{style}">'
                      f'{_escape(text[start:end])}</span>')
        cursor = end
        # A source character can fold to several (case folding's ß -> ss), so
        # the next match must start after every folded character this one
        # already marked.
        next_position = position + len(needle)
        while next_position < len(spans) and spans[next_position][0] < end:
            next_position += 1
        position = folded.find(needle, next_position)
    pieces.append(_escape(text[cursor:]))
    return "".join(pieces)


def _snippet(text: str, needle: str) -> str:
    """A short window around the first match, so a result reads in context."""
    folded, spans = _fold(text)
    position = folded.find(needle) if needle else -1
    if position < 0:
        # Nothing to frame: a hit in the term has no match in the body, so the
        # body is here as context and its opening is the context worth showing.
        return text[:120] + ("…" if len(text) > 120 else "")
    index = spans[position][0]
    end_of_match = spans[position + len(needle) - 1][1]
    start = max(0, index - 40)
    end = min(len(text), end_of_match + 90)
    return ("…" if start > 0 else "") + text[start:end] + ("…" if end < len(text) else "")


class SectionRail(KeyboardFocusRingMixin, FramelessDragForwarder, QListWidget):
    """The section list: one plain row per page, with a list's arrow walk.

    Focus is reported through the shared ``keyboardFocused`` property, so the
    outline the list draws for a keyboard walk is not drawn for a click. The
    list fills its column to the window's bottom margin, so the space under the
    last row is the rail's blank foot - a drag grip for the window, while every
    press that lands on a row stays the list's own click.
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedWidth(SECTION_RAIL_WIDTH_PX)
        self.setSpacing(2)
        self.setAccessibleName("بخش‌های راهنما")
        self.viewport().setMouseTracking(True)

    def _drag_press_is_grip(self, event) -> bool:
        return not self.indexAt(event.position().toPoint()).isValid()


class _RailDelegate(QStyledItemDelegate):
    """Paints a rail row as plain right-aligned text inside its selection card.

    Painting here instead of in the item text keeps ``section.title`` as the
    item's real text, so the list's accessibility name and the tests keep
    reading the same string the content module owns.
    """

    def __init__(self, font_family: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._font_family = font_family
        self._palette = {}
        self._accent = QColor()
        self._text = QColor()
        self._hover = QColor()
        self._wash = QColor()

    def set_theme(self, palette: dict, accent: str, text: str) -> None:
        # Colours are held as QColor, not stylesheet rgba() text: this delegate
        # paints with QPainter, which reads an rgba() string as an invalid
        # colour - and an invalid QColor fills solid black.
        self._palette = palette
        self._accent = QColor(accent)
        self._text = QColor(text)
        self._hover = QColor(text)
        self._hover.setAlphaF(0.06)
        self._wash = QColor(palette["ACCENT_COLOR"])
        self._wash.setAlphaF(0.18)

    def sizeHint(self, option, index) -> QSize:
        hint = index.data(Qt.ItemDataRole.SizeHintRole)
        return hint if isinstance(hint, QSize) else QSize(
            SECTION_RAIL_WIDTH_PX, self.row_height())

    def _title_font(self, bold: bool) -> QFont:
        font = QFont(self._font_family)
        font.setPixelSize(RAIL_FONT_PX)
        font.setBold(bold)
        return font

    def row_height(self) -> int:
        """A compact row: the painted line plus its vertical padding."""
        metrics = QFontMetrics(self._title_font(False))
        return max(RAIL_ITEM_MIN_HEIGHT_PX,
                   metrics.lineSpacing() + 2 * RAIL_ITEM_VERTICAL_PAD_PX)

    def paint(self, painter: QPainter, option, index) -> None:
        if not self._palette:
            super().paint(painter, option, index)
            return
        title = rtl_display_text(index.data(Qt.ItemDataRole.DisplayRole) or "")
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect = QRectF(option.rect).adjusted(1, 1, -1, -1)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QPainterPath()
        card.addRoundedRect(rect, RAIL_RADIUS_PX, RAIL_RADIUS_PX)
        if selected:
            painter.fillPath(card, self._wash)
            painter.setPen(QPen(self._accent, 1))
            painter.drawPath(card)
        elif hovered:
            painter.fillPath(card, self._hover)

        title_font = self._title_font(selected)
        metrics = QFontMetrics(title_font)
        text_rect = QRectF(rect.left() + RAIL_ITEM_PAD_PX, rect.top(),
                           rect.width() - 2 * RAIL_ITEM_PAD_PX, rect.height())
        elided = metrics.elidedText(title, Qt.TextElideMode.ElideRight,
                                    int(text_rect.width()))
        painter.setFont(title_font)
        painter.setPen(self._text)
        painter.drawText(text_rect,
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                         elided)
        painter.restore()


class _WrappedLabel(QLabel):
    """A word-wrapped label that lays its text out once per width.

    A wrapped ``QLabel`` re-lays its document on every ``heightForWidth``
    call, and the layout engine asks each one hundreds of times while it
    settles a page of cards: 55 result rows cost 10k height queries (~3.4 s in
    a single pass) and every one of them recomputed the same three widths.
    Caching the answer per width leaves one computation per width; text, font
    and style changes drop the cache, because each of them moves the answer.
    """

    def __init__(self, text: str = "", parent: Optional[QWidget] = None):
        super().__init__(text, parent)
        self._width_heights = {}

    def heightForWidth(self, width: int) -> int:
        height = self._width_heights.get(width)
        if height is None:
            height = super().heightForWidth(width)
            self._width_heights[width] = height
        return height

    def setText(self, text: str):
        self._width_heights.clear()
        super().setText(text)

    def changeEvent(self, event):
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._width_heights.clear()
        super().changeEvent(event)


class _SearchResultRow(KeyboardFocusRingMixin, QFrame):
    """One search hit: its section, its term and the matching line."""

    activated = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.section_index = 0
        self.setObjectName("HelpResult")
        _rtl(self)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 8, 11, 8)
        layout.setSpacing(2)

        self._section_label = _WrappedLabel()
        self._section_label.setObjectName("HelpResultSection")
        self._section_label.setTextFormat(Qt.TextFormat.PlainText)
        self._section_label.setAlignment(_TEXT_ALIGN)
        layout.addWidget(self._section_label)

        self._term_label = _WrappedLabel()
        self._term_label.setObjectName("HelpResultTerm")
        self._term_label.setTextFormat(Qt.TextFormat.RichText)
        self._term_label.setWordWrap(True)
        self._term_label.setAlignment(_TEXT_ALIGN)
        layout.addWidget(self._term_label)

        self._snippet_label = _WrappedLabel()
        self._snippet_label.setObjectName("HelpResultBody")
        self._snippet_label.setTextFormat(Qt.TextFormat.RichText)
        self._snippet_label.setWordWrap(True)
        self._snippet_label.setAlignment(_TEXT_ALIGN)
        layout.addWidget(self._snippet_label)

    def set_data(self, section_text: str, term_html: str, snippet_html: str,
                 plain_name: str):
        """Re-point one card at another hit.

        The cards are pooled and re-used: a query change re-texts the ones
        already on the page instead of building a fresh set of labels for
        every hit. ``section_text`` arrives already isolated for display.
        """
        self._section_label.setText(section_text)
        self._term_label.setText(term_html)
        self._snippet_label.setText(snippet_html)
        self.setAccessibleName(plain_name)
        self.setAccessibleDescription(plain_name)

    def mouseReleaseEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.activated.emit(self.section_index)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                           Qt.Key.Key_Space) and not event.isAutoRepeat():
            self.activated.emit(self.section_index)
            event.accept()
            return
        super().keyPressEvent(event)


class _ScrollTopFade(QWidget):
    """The page's top edge, whispered into its own ground.

    A scrolled page is cut exactly on the window's top margin, so a card's
    text line can end mid-glyph right at the glass. This band paints the page's
    background over the top ``SCROLL_FADE_HEIGHT_PX`` of the viewport - opaque
    at the edge, transparent at its foot - so the cut fades instead of slicing
    a line. It takes no clicks and no layout space, and it is up only while the
    page is actually scrolled: at rest the first card keeps its whole top edge.
    """

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._ground = QColor("#000000")
        self.hide()

    def set_ground(self, color: str):
        self._ground = QColor(color)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            gradient = QLinearGradient(0, 0, 0, self.height())
            edge = QColor(self._ground)
            edge.setAlpha(255)
            foot = QColor(self._ground)
            foot.setAlpha(0)
            gradient.setColorAt(0.0, edge)
            gradient.setColorAt(1.0, foot)
            painter.fillRect(self.rect(), gradient)
        finally:
            painter.end()


class HelpWindow(BaseFramelessWindow):
    """The app's own manual: one section on screen, chosen from the rail."""

    WIDTH, HEIGHT = 760, 540
    TASKBAR_ICON = True  # taskbar entry so a minimized help window can return
    # The page column starts on the window's top margin, so the base drag strip
    # would eat the page's own presses in its first 40px. The window body never
    # grabs; the blank caption space beside the buttons and the rail's foot
    # carry the drag through explicit handles instead (FramelessDragHandle).
    drag_strip_height = 0

    def __init__(self, sections: Tuple[HelpSection, ...] = HELP_SECTIONS):
        super().__init__()
        self.sections = sections
        # Pinned rather than inherited: a parent that ever flipped its own
        # direction must not turn the manual around.
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowTitle(HELP_TITLE)
        self.setAccessibleName(HELP_TITLE)
        self.setFixedSize(self.WIDTH, window_height_for_screen(self, self.HEIGHT))

        self._pages: List[QWidget] = []
        self._current_page: Optional[QWidget] = None
        self._current_index = 0
        self._search_active = False
        self._body_pitch_px = _line_pitch_px(BODY_FONT_SIZE)
        # The folded index (one entry per row, its candidates already folded)
        # and the rendered-display cache: both are content-derived, so a
        # keystroke re-uses them instead of folding the whole manual again.
        self._search_index: Optional[list] = None
        self._display_cache: dict = {}
        self._pending_query = ""
        self._empty_query = ""
        # Result cards are pooled: a query change re-texts the cards already on
        # the page and only builds what the new hit count needs.
        self._result_pool: List[_SearchResultRow] = []
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self.flush_search)
        # Every shortcut grid and its cells, so the half/full-width verdict can
        # be re-measured whenever the styled font or the page width changes.
        self._shortcut_grids: List[Tuple[QGridLayout,
                                         List[Tuple[QWidget, QWidget, QLabel]]]] = []
        self._reflow_timer = QTimer(self)
        self._reflow_timer.setSingleShot(True)
        self._reflow_timer.timeout.connect(self._reflow_shortcut_grids)

        self._setup_ui()
        self.update_styles()
        apply_windows_styles(self)
        self.set_keyboard_entry_seat(self.search_input)
        self.chain_tab_order(self.search_input, self.section_list,
                             self.scroll_area,
                             self.title_bar.minimize_button,
                             self.title_bar.exit_button)
        # Selects the first row, which is also what puts its page on screen:
        # the rail never stands with nothing current.
        self.section_list.setCurrentRow(0)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_top_fade()
        self._schedule_shortcut_reflow()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._schedule_shortcut_reflow()

    # --- composition ------------------------------------------------------------

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        # The scrollbar's track hangs in the window's left padding band, 8px off
        # the glass - the same band and gutter the event manager's list uses -
        # and the page content keeps SCROLL_GUTTER_PX clear of it on its other
        # side. The page column starts on this top margin, level with the
        # caption buttons, and runs to the bottom margin.
        main_layout.setContentsMargins(SCROLL_GUTTER_PX, 14, 14, 14)
        main_layout.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(12)

        rail_column = QVBoxLayout()
        rail_column.setContentsMargins(0, 0, 0, 0)
        rail_column.setSpacing(10)

        # The caption rides over the rail alone: the buttons need only its
        # width, so the page column starts on the window's top margin. The row
        # is a drag handle - the buttons take their own clicks, and the blank
        # space beside them grabs the window.
        self.title_bar = WindowTitleBar(self.close, self.showMinimized)
        self.caption_bar = FramelessDragHandle()
        self.caption_bar.setFixedSize(SECTION_RAIL_WIDTH_PX,
                                      CAPTION_BAR_HEIGHT_PX)
        caption_layout = QHBoxLayout(self.caption_bar)
        caption_layout.setContentsMargins(0, 0, 0, 0)
        caption_layout.setSpacing(0)
        caption_layout.addLayout(self.title_bar)
        rail_column.addWidget(self.caption_bar)

        self.search_frame = QFrame()
        self.search_frame.setObjectName("HelpSearchFrame")
        self.search_frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.search_frame.setFixedHeight(36)
        # The rail column is the section list's fixed width; letting the field's
        # own minimum size hint drive the column would widen it on a raster
        # whose default font is wide and squeeze the pages.
        self.search_frame.setFixedWidth(SECTION_RAIL_WIDTH_PX)
        search_layout = QHBoxLayout(self.search_frame)
        search_layout.setContentsMargins(11, 0, 11, 0)
        search_layout.setSpacing(8)

        self.search_glyph = QLabel(APP_CONFIG.FAS.FA_MAGNIFYING_GLASS)
        self.search_glyph.setObjectName("HelpSearchGlyph")
        self.search_glyph.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        search_layout.addWidget(self.search_glyph)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("HelpSearchInput")
        self.search_input.setAccessibleName(SEARCH_ACCESSIBLE_NAME)
        self.search_input.setPlaceholderText("جستجو در راهنما…")
        self.search_input.setClearButtonEnabled(False)
        self.search_input.setMinimumWidth(0)
        # Bare AlignRight reads as "trailing" in an RTL window and lands on the
        # visual LEFT; AlignAbsolute pins it to the right, and the explicit
        # direction keeps that true whatever the parent resolves to.
        self.search_input.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.search_input.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute)
        self.search_input.textChanged.connect(self._on_search_changed)
        self.search_input.installEventFilter(self)
        search_layout.addWidget(self.search_input, 1)
        rail_column.addWidget(self.search_frame)

        self.section_list = SectionRail()
        self.rail_delegate = _RailDelegate(APP_CONFIG.FONT_FAMILY, self.section_list)
        self.section_list.setItemDelegate(self.rail_delegate)
        for section in self.sections:
            item = QListWidgetItem(section.title)
            item.setData(Qt.ItemDataRole.UserRole, section.key)
            item.setSizeHint(QSize(SECTION_RAIL_WIDTH_PX,
                                   self.rail_delegate.row_height()))
            # The rail's highlight is the only place the section's name shows,
            # so the one-line summary that used to run under the page title
            # rides the row itself: a hover reads it, a screen reader describes
            # the row with it.
            item.setToolTip(section.summary)
            item.setData(Qt.ItemDataRole.AccessibleDescriptionRole,
                         section.summary)
            self.section_list.addItem(item)
        self.section_list.currentRowChanged.connect(self._show_section)
        rail_column.addWidget(self.section_list, 1)

        # The version sits at the foot of the rail - the window's own
        # bottom-right corner - rather than in the tray menu: it is an
        # occasional question, while the menu's height is paid on every open.
        # Reading matter only, so it is no Tab stop.
        version_text = f"نسخه {to_persian_digits(APP_CONFIG.APP_VERSION)}"
        self.version_label = QLabel(version_text)
        self.version_label.setObjectName("HelpVersionLabel")
        self.version_label.setTextFormat(Qt.TextFormat.PlainText)
        # The rail's rows inset their own ink by this much inside the column;
        # the footer reads as the same text column, not as chrome hanging off
        # the window edge. Symmetric, so the reading edge is right on both
        # layout directions.
        self.version_label.setContentsMargins(RAIL_ITEM_PAD_PX, 0,
                                              RAIL_ITEM_PAD_PX, 0)
        # Centred across the column, not aligned to the reading edge: the rail's
        # rows are sections the reader picks, and a right-aligned footer read as
        # one more row. Centring says "this is the foot of the column".
        self.version_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.version_label.setAccessibleName(version_text)
        rail_column.addWidget(self.version_label)
        body.addLayout(rail_column)

        # A hairline between the rail and the page: two columns of text with
        # nothing between them read as one ragged block.
        self.divider = QFrame()
        self.divider.setFixedWidth(1)
        body.addWidget(self.divider)

        # The page column is the scroll area alone: no title band, so the page
        # runs from the window's top margin to its bottom margin and its first
        # card sits on the caption buttons' line.
        self.scroll_area = ReservedRailScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setAccessibleName("متن راهنما")
        body.addWidget(self.scroll_area, 1)
        main_layout.addLayout(body, 1)

        # The fade rides the viewport itself, so it needs no coordinates: it
        # follows the page column wherever the layout puts it and stays clipped
        # to the scrolling area. The scrollbar drives its visibility.
        self.top_fade = _ScrollTopFade(self.scroll_area.viewport())
        # Cached wrappers: the fade's own paths (a viewport resize, the
        # scrollbar's value) can outlive the scroll area at interpreter
        # teardown, and reaching back through it then raises.
        self._viewport = self.scroll_area.viewport()
        self._vbar = self.scroll_area.verticalScrollBar()
        self._vbar.valueChanged.connect(self._sync_top_fade)
        self._viewport.installEventFilter(self)

        self._build_pages()

    def _body_html(self, text: str) -> str:
        return (f'<div style="line-height:{self._body_pitch_px}px;">'
                f'{_escape(rtl_display_text(text))}</div>')

    def _build_pages(self):
        """Build one page widget per section, once; switching just re-parents."""
        for section in self.sections:
            page = QWidget()
            page.setObjectName("HelpPage")
            # Pinned like the window: a page resolves its direction when it is
            # parented, and an unpinned one inherits whatever the scroll area's
            # viewport had at that instant.
            _rtl(page)
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(SCROLL_GUTTER_PX, 0, PAGE_SIDE_PAD_PX,
                                           SCROLL_BOTTOM_PAD_PX)
            page_layout.setSpacing(CARD_GAP_PX)

            for row in section.rows:
                page_layout.addWidget(self._build_row(row))
            page_layout.addStretch(1)
            self._pages.append(page)

        self._results_page = QWidget()
        self._results_page.setObjectName("HelpResultsPage")
        _rtl(self._results_page)
        results_layout = QVBoxLayout(self._results_page)
        results_layout.setContentsMargins(SCROLL_GUTTER_PX, 0, PAGE_SIDE_PAD_PX,
                                          SCROLL_BOTTOM_PAD_PX)
        results_layout.setSpacing(CARD_GAP_PX)

        # The results' first row is the hit count, inside the scrolled page: the
        # fixed band that used to carry it is gone with the page title, so the
        # count leaves with the rows it counts.
        self.results_count = QLabel("")
        self.results_count.setObjectName("HelpResultsCount")
        self.results_count.setTextFormat(Qt.TextFormat.PlainText)
        self.results_count.setAlignment(_TEXT_ALIGN)
        results_layout.addWidget(self.results_count)

        self._results_rows = QWidget()
        self._results_rows_layout = QVBoxLayout(self._results_rows)
        self._results_rows_layout.setContentsMargins(0, 0, 0, 0)
        self._results_rows_layout.setSpacing(CARD_GAP_PX)
        results_layout.addWidget(self._results_rows)
        results_layout.addStretch(1)

        self._empty_page = self._build_empty_page()

    def _build_empty_page(self) -> QWidget:
        """The search's empty state: one centred notice, nothing to scroll.

        Centred vertically as well as horizontally, because an empty page with
        a notice hanging off its top edge reads as a page that failed to load.
        """
        page = QWidget()
        page.setObjectName("HelpEmptyPage")
        _rtl(page)
        layout = QVBoxLayout(page)
        # No bottom pad: nothing scrolls under the notice, and the empty state
        # must sit in the middle of the whole page column, not 4px above it.
        layout.setContentsMargins(SCROLL_GUTTER_PX, 0, PAGE_SIDE_PAD_PX, 0)
        layout.setSpacing(0)
        layout.addStretch(1)

        self.empty_icon = QLabel(APP_CONFIG.FAS.FA_MAGNIFYING_GLASS)
        self.empty_icon.setObjectName("HelpEmptyIcon")
        self.empty_icon.setTextFormat(Qt.TextFormat.PlainText)
        self.empty_icon.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_icon, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(EMPTY_ICON_GAP_PX)

        self.empty_title = QLabel(EMPTY_TITLE_TEXT)
        self.empty_title.setObjectName("HelpEmptyTitle")
        self.empty_title.setTextFormat(Qt.TextFormat.PlainText)
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_title, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(EMPTY_TITLE_GAP_PX)

        self.empty_message = QLabel("")
        self.empty_message.setObjectName("HelpEmptyMessage")
        self.empty_message.setTextFormat(Qt.TextFormat.PlainText)
        self.empty_message.setWordWrap(True)
        self.empty_message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # The one line that can outgrow the page: it takes the page's full
        # width and wraps there instead of asking for its own size.
        layout.addWidget(self.empty_message)
        layout.addStretch(1)
        return page

    def _build_row(self, row: HelpRow) -> QWidget:
        if row.tip:
            return self._build_tip(row)
        card = QFrame()
        card.setObjectName("HelpCard")
        _rtl(card)
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(CARD_SIDE_PAD_PX, CARD_VERTICAL_PAD_PX,
                                  CARD_SIDE_PAD_PX, CARD_VERTICAL_PAD_PX)
        layout.setSpacing(5)

        term_line = _rtl(QWidget())
        term_layout = QHBoxLayout(term_line)
        term_layout.setContentsMargins(0, 0, 0, 0)
        term_layout.setSpacing(8)
        bar = QFrame()
        bar.setObjectName("HelpTermBar")
        bar.setFixedSize(4, 14)
        term_layout.addWidget(bar, 0, Qt.AlignmentFlag.AlignVCenter)
        term_label = _WrappedLabel(rtl_display_text(row.term))
        term_label.setObjectName("HelpTerm")
        term_label.setTextFormat(Qt.TextFormat.PlainText)
        term_label.setWordWrap(True)
        term_label.setAlignment(_TEXT_ALIGN)
        term_layout.addWidget(term_label, 1)
        layout.addWidget(term_line)

        if row.text:
            body_label = _WrappedLabel(self._body_html(row.text))
            body_label.setObjectName("HelpBody")
            body_label.setTextFormat(Qt.TextFormat.RichText)
            body_label.setWordWrap(True)
            body_label.setAlignment(_TEXT_ALIGN)
            body_label.setAccessibleName(row.text)
            layout.addWidget(body_label)

        if row.shortcuts:
            layout.addLayout(self._build_shortcut_grid(row.shortcuts))
        return card

    def _build_tip(self, row: HelpRow) -> QWidget:
        tip = QFrame()
        tip.setObjectName("HelpTip")
        _rtl(tip)
        tip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QHBoxLayout(tip)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(9)
        badge = QLabel("نکته")
        badge.setObjectName("HelpTipBadge")
        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        body = _WrappedLabel(self._body_html(row.text))
        body.setObjectName("HelpTipBody")
        body.setTextFormat(Qt.TextFormat.RichText)
        body.setWordWrap(True)
        body.setAlignment(_TEXT_ALIGN)
        body.setAccessibleName(row.text)
        layout.addWidget(body, 1)
        return tip

    def _build_key_group(self, shortcut: HelpShortcut) -> QWidget:
        """One action's alternatives as an unbreakable run of keycaps.

        An action may have several equivalent sequences (``("N", "Ctrl+N")``),
        rendered ``N یا Ctrl+N``. The whole run is ONE widget so a narrow cell
        can never split an alternative across lines; the cell's action label
        is the part that wraps.
        """
        group = QWidget()
        group.setObjectName("HelpKeyGroup")
        _rtl(group)
        group_layout = QHBoxLayout(group)
        group_layout.setContentsMargins(0, 0, 0, 0)
        group_layout.setSpacing(4)
        for position, key in enumerate(shortcut.keys):
            if position:
                alternative = QLabel("یا")
                alternative.setObjectName("HelpKeyOr")
                alternative.setAlignment(Qt.AlignmentFlag.AlignCenter)
                group_layout.addWidget(
                    alternative, 0, Qt.AlignmentFlag.AlignVCenter)
            keycap = QLabel(isolate_latin(key))
            keycap.setObjectName("HelpKeycap")
            keycap.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            keycap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            keycap.setAccessibleName(key)
            keycap.setFixedHeight(_keycap_height_px())
            keycap.setSizePolicy(QSizePolicy.Policy.Fixed,
                                 QSizePolicy.Policy.Fixed)
            group_layout.addWidget(
                keycap, 0, Qt.AlignmentFlag.AlignVCenter)
        group.setAccessibleName(" یا ".join(shortcut.keys))
        group.setSizePolicy(QSizePolicy.Policy.Fixed,
                            QSizePolicy.Policy.Preferred)
        return group

    def _build_shortcut_grid(self, shortcuts: Tuple[HelpShortcut, ...]) -> QGridLayout:
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(KEY_CELL_SPACING_PX)
        grid.setVerticalSpacing(CARD_GAP_PX)
        # Both halves keep half the card even when the shortcut count is odd:
        # a lone cell would otherwise stretch across the whole card and strand
        # its keycap at the far edge.
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        cells: List[Tuple[QWidget, QWidget, QLabel]] = []
        for position, shortcut in enumerate(shortcuts):
            cell = QFrame()
            cell.setObjectName("HelpKeyRow")
            _rtl(cell)
            cell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(KEY_CELL_SIDE_PAD_PX,
                                           KEY_CELL_VERTICAL_PAD_PX,
                                           KEY_CELL_SIDE_PAD_PX,
                                           KEY_CELL_VERTICAL_PAD_PX)
            cell_layout.setSpacing(KEY_CELL_SPACING_PX)
            # The key group is added first, so it lands on the cell's reading
            # edge with its action right beside it. Added the other way round
            # the two sat at opposite ends of the cell, a key stranded from the
            # words it stands for.
            keys = self._build_key_group(shortcut)
            cell_layout.addWidget(keys, 0, Qt.AlignmentFlag.AlignVCenter)
            action = _WrappedLabel(rtl_display_text(shortcut.label))
            action.setObjectName("HelpKeyAction")
            action.setTextFormat(Qt.TextFormat.PlainText)
            action.setWordWrap(True)
            action.setAlignment(_TEXT_ALIGN)
            action.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Preferred)
            cell_layout.addWidget(action, 1)
            cells.append((cell, keys, action))
            grid.addWidget(cell, position // 2, position % 2)
        self._shortcut_grids.append((grid, cells))
        return grid

    def _reflow_shortcut_grids(self):
        """Lay every shortcut grid out from measured text, not a key count.

        A cell whose key group plus action does not fit a half column takes the
        whole card, so its label never wraps while full width was available.
        The measurement runs on the styled font, so the verdict follows the
        raster and the active theme; a label too long even at full width may
        wrap, with its fixed-height key group still centred beside it.
        """
        for grid, cells in self._shortcut_grids:
            width = grid.geometry().width()
            if width <= 0:
                continue
            half = (width - grid.horizontalSpacing()) // 2
            needs = [self._cell_needs_full_width(cell, keys, action, half)
                     for cell, keys, action in cells]
            while grid.count():
                grid.takeAt(0)
            row = column = 0
            for (cell, _keys, _action), full_width in zip(cells, needs):
                if full_width:
                    if column:
                        # The last half cell keeps its own line rather than
                        # stranding a hole beside a full-width entry.
                        row += 1
                        column = 0
                    grid.addWidget(cell, row, 0, 1, 2)
                    row += 1
                    continue
                grid.addWidget(cell, row, column)
                column += 1
                if column == 2:
                    row += 1
                    column = 0

    @staticmethod
    def _cell_needs_full_width(cell: QWidget, keys: QWidget, action: QLabel,
                               half_width: int) -> bool:
        """Whether one key-and-action pair is wider than a half column."""
        keys.ensurePolished()
        action.ensurePolished()
        margins = cell.layout().contentsMargins()
        needed = (margins.left() + margins.right()
                  + keys.sizeHint().width()
                  + cell.layout().spacing()
                  + QFontMetrics(action.font()).horizontalAdvance(action.text()))
        return needed > half_width - KEY_CELL_FIT_SLACK_PX

    def _schedule_shortcut_reflow(self):
        # The grids can only be measured once the page column has a real
        # width; on the next turn of the loop every geometry is settled.
        self._reflow_timer.start(0)

    # --- section switching ------------------------------------------------------

    def _show_section(self, index: int):
        if index < 0 or index >= len(self._pages):
            return
        self._current_index = index
        if self._search_active:
            # Choosing a section leaves the results view and lands there.
            self.search_input.clear()
            return
        self._show_page(self._pages[index])

    def _show_page(self, page: QWidget):
        # takeWidget releases the previous page instead of deleting it: pages
        # are built once and kept alive by self._pages, so a return to a
        # section shows the very widget that was there before.
        if page is not self._current_page:
            self.scroll_area.takeWidget()
            self.scroll_area.setWidget(page)
            self._current_page = page
        self.scroll_area.setAccessibleName(self._page_accessible_name(page))
        self._vbar.setValue(0)
        # setWidget re-stacks the viewport's children, so the fade goes back on
        # top of the page it now covers; its geometry is the viewport's anyway.
        self.top_fade.raise_()
        self._sync_top_fade()
        self._schedule_shortcut_reflow()

    def _sync_top_fade(self):
        """Place the fade over the viewport's top edge, up only while scrolled.

        At rest the first card's whole top edge belongs on the window's top
        margin, so the band stays hidden until the scrollbar has moved.
        """
        viewport = getattr(self, "_viewport", None)
        vbar = getattr(self, "_vbar", None)
        if viewport is None or vbar is None:
            return
        self.top_fade.setGeometry(0, 0, viewport.width(),
                                  SCROLL_FADE_HEIGHT_PX)
        self.top_fade.setVisible(vbar.value() > 0)

    def _page_accessible_name(self, page: QWidget) -> str:
        """What the page column is called now that no visible title names it.

        The rail's highlight tells a sighted reader which section is on screen;
        the scroll area carries that name to a screen reader. Both search
        outcomes - the results and the empty state - are the search view.
        """
        if page in self._pages:
            return self.sections[self._pages.index(page)].title
        return RESULTS_ACCESSIBLE_NAME

    # --- search -----------------------------------------------------------------

    def _on_search_changed(self, text: str):
        query = text.strip()
        if not query:
            self._search_timer.stop()
            self._pending_query = ""
            if not self._search_active:
                return
            self._search_active = False
            self._clear_results()
            self._show_page(self._pages[self._current_index])
            if self.section_list.currentRow() != self._current_index:
                self.section_list.setCurrentRow(self._current_index)
            return
        if self._search_active and query == self._pending_query:
            return
        self._pending_query = query
        if not self._search_active:
            self._search_active = True
            # No rail row reads as selected while the results stand in for the
            # pages: the rail's highlight is the page the search replaced.
            self.section_list.setCurrentRow(-1)
        self._search_timer.start()

    def flush_search(self):
        """Render the pending query now.

        The debounce is what keeps typing cheap, so the immediate path is for
        the callers that cannot wait: the theme pass (its inks are in the
        rendered HTML) and the tests.
        """
        self._search_timer.stop()
        query = self._pending_query or self.search_input.text().strip()
        if not query:
            return
        self._pending_query = query
        self._show_page(self._render_results(query))
        self._chain_results()

    def _display(self, text: str) -> str:
        """``rtl_display_text`` memoised: the manual's own strings never change.

        Isolation walks every Latin run of the text, and the pages and the
        result cards re-ask for the same titles and terms on every render; the
        cache holds what the walk already produced.
        """
        cached = self._display_cache.get(text)
        if cached is None:
            cached = rtl_display_text(text)
            if len(self._display_cache) >= 1024:
                self._display_cache.clear()
            self._display_cache[text] = cached
        return cached

    def _index_rows(self):
        """The folded search index, built once per content set.

        Folding a candidate (Arabic/Persian letter and case normalisation) cost
        a pass per keystroke; the manual is static, so the folded forms are
        computed the first time a query needs them and kept.
        """
        if self._search_index is None:
            index = []
            for section_index, section in enumerate(self.sections):
                for row in section.rows:
                    candidates = [row.term, row.text]
                    candidates.extend(
                        f"{' '.join(shortcut.keys)}  {shortcut.label}"
                        for shortcut in row.shortcuts)
                    index.append((section_index, section, row,
                                  [(text, _normalize(text))
                                   for text in candidates if text]))
            self._search_index = index
        return self._search_index

    def _search_hits(self, query: str):
        needle = _normalize(query)
        hits = []
        if not needle:
            return hits
        for section_index, section, row, candidates in self._index_rows():
            for text, folded in candidates:
                if needle in folded:
                    hits.append((section_index, section, row, text))
                    break
        return hits

    def _render_results(self, query: str) -> QWidget:
        """Fill the results view for one query and answer the page to show."""
        hits = self._search_hits(query)
        if not hits:
            # The empty state is the whole page: it carries no count line, so
            # the results page's own label is left alone behind it.
            self._hide_result_cards()
            self._reset_result_tab_order()
            self._set_empty_query(query)
            return self._empty_page

        needle = _normalize(query)
        palette = APP_CONFIG.get_current_palette()
        highlight = rgba_string(palette["ACCENT_COLOR"], 0.35)
        ink = palette["TEXT_COLOR"]
        # One layout pass for the whole set: a card added while the host is
        # updating re-runs the layout for every sibling already in it.
        self._results_rows.setUpdatesEnabled(False)
        try:
            for position, (section_index, section, row, match) in enumerate(hits):
                term = row.term or ("نکته" if row.tip else match)
                # A hit in the term already reads in bold above; repeating it
                # in the snippet showed the same words twice, so the body is
                # quoted.
                context = row.text if match == row.term else match
                # Prepare before highlighting: the isolate controls must ride
                # outside the matched run so the mark cannot split a token.
                card = self._pooled_result_row(position)
                card.section_index = section_index
                card.set_data(
                    self._display(section.title),
                    _highlight_html(self._display(term), needle, highlight, ink),
                    _highlight_html(self._display(_snippet(context, needle)),
                                    needle, highlight, ink),
                    f"{section.title} — {term}")
                card.show()
            for card in self._result_pool[len(hits):]:
                card.hide()
        finally:
            self._results_rows.setUpdatesEnabled(True)
        self.results_count.setText(f"{to_persian_digits(len(hits))} نتیجه")
        # The page is measured from its rows the moment it is shown, and a
        # fresh word-wrapped label reports its hint for some other width until
        # the layout runs - the first painted frame used to clip every row.
        self._results_rows_layout.activate()
        self._results_page.layout().activate()
        return self._results_page

    def _pooled_result_row(self, position: int) -> _SearchResultRow:
        """The card at ``position`` in the pool, built on first use.

        Cards stay parented to the rows host for good and are shown or hidden
        as the hit count moves: re-parenting a card per query re-resolved its
        whole style chain, which measured more than the layout it caused.
        """
        while position >= len(self._result_pool):
            card = _SearchResultRow(self._results_rows)
            card.activated.connect(self._jump_to_section)
            self._results_rows_layout.addWidget(card)
            card.hide()
            self._result_pool.append(card)
        return self._result_pool[position]

    def _hide_result_cards(self):
        """Take every card off the view, keeping it alive for the next query."""
        for card in self._result_pool:
            card.hide()

    def _set_empty_query(self, query: str):
        self._empty_query = query
        shown = query.strip()
        # Elided before isolation: slicing the prepared string could cut an
        # isolate pair in half and leave the paragraph base stranded.
        if len(shown) > EMPTY_QUERY_MAX_CHARS:
            shown = shown[:EMPTY_QUERY_MAX_CHARS].rstrip() + "…"
        message = EMPTY_MESSAGE_TEMPLATE.format(query=self._display(shown))
        self.empty_message.setText(message)
        self.empty_message.setAccessibleName(message)

    def _chain_results(self):
        """Put the result cards into the Tab chain, after the scroll area.

        ``setTabOrder`` only reorders widgets that already share a window, and
        the results page is parentless until ``_show_page`` hands it to the
        scroll area - so this runs at the end of the search, not in
        ``_render_results``.
        """
        rows = self._result_rows()
        if not rows:
            return
        QWidget.setTabOrder(self.scroll_area, rows[0])
        for first, second in zip(rows, rows[1:]):
            QWidget.setTabOrder(first, second)
        QWidget.setTabOrder(rows[-1], self.title_bar.minimize_button)

    def _result_rows(self) -> List[_SearchResultRow]:
        rows: List[_SearchResultRow] = []
        for position in range(self._results_rows_layout.count()):
            widget = self._results_rows_layout.itemAt(position).widget()
            if isinstance(widget, _SearchResultRow) and not widget.isHidden():
                rows.append(widget)
        return rows

    def _jump_to_section(self, index: int):
        if index < 0 or index >= len(self.sections):
            return
        # Clearing first leaves the results view, then the row change lands on
        # the target page; focus follows into the rail so the keyboard keeps a
        # seat after a result was activated.
        self.search_input.clear()
        self.section_list.setCurrentRow(index)
        self.section_list.setFocus(Qt.FocusReason.OtherFocusReason)

    def _clear_results(self):
        """Drop the result rows: leaving the view must not keep stale hits."""
        self._hide_result_cards()
        self.results_count.setText("")
        self._reset_result_tab_order()

    def _reset_result_tab_order(self):
        """Back to the published chain: the scroll area leads the window buttons."""
        QWidget.setTabOrder(self.scroll_area, self.title_bar.minimize_button)

    # --- events -----------------------------------------------------------------

    def eventFilter(self, watched, event):
        # The field's own filter is installed before the scroll area exists,
        # and an application of it can deliver an event during _setup_ui. The
        # viewport is kept as its own reference: at interpreter teardown the
        # scroll area can already be gone when a last event arrives.
        viewport = getattr(self, "_viewport", None)
        if (viewport is not None and watched is viewport
                and event.type() == QEvent.Type.Resize):
            self._sync_top_fade()
        if watched is self.search_input:
            if event.type() == QEvent.Type.FocusIn:
                self._set_search_focus(True)
            elif event.type() == QEvent.Type.FocusOut:
                self._set_search_focus(False)
            elif (event.type() == QEvent.Type.KeyPress
                  and event.key() == Qt.Key.Key_Escape
                  and self.search_input.text()):
                # Esc clears the query first; a second Esc closes the window.
                self.search_input.clear()
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def _set_search_focus(self, focused: bool):
        if self.search_frame.property("focused") is focused:
            return
        self.search_frame.setProperty("focused", focused)
        self.search_frame.style().unpolish(self.search_frame)
        self.search_frame.style().polish(self.search_frame)

    # --- styling ----------------------------------------------------------------

    def update_styles(self):
        palette = APP_CONFIG.get_current_palette()
        font = APP_CONFIG.FONT_FAMILY
        accent_edge = legible_on(palette["ACCENT_COLOR"],
                                 palette["BACKGROUND_COLOR"], 3.0)
        text = palette["TEXT_COLOR"]
        ground = palette["BACKGROUND_COLOR"]
        muted = muted_ink(palette, ground)
        # The empty state's mark is quiet but never a ghost, and its headline
        # holds full text weight on every pack.
        empty_icon = empty_icon_ink(palette)
        empty_title = empty_title_ink(palette)
        placeholder = muted_ink(palette, palette["INPUT_BG_COLOR"])
        key_or_ink = muted_ink(palette, palette["INPUT_BG_COLOR"])
        body_ink = _body_ink(palette)
        input_bg = palette["INPUT_BG_COLOR"]
        border = palette["CALENDAR_BORDER_COLOR"]
        ring = focus_ring_ink(input_bg, palette["BACKGROUND_COLOR"])
        rail_ring = focus_ring_ink(None, palette["BACKGROUND_COLOR"])
        tip_ground, _tint = _tip_ground(palette)
        # The callout's badge ink and the term bar sit on grounds that are not
        # the page: the badge prints on the tip tint, the bar on the card.
        tip_ink = legible_on(palette["ACCENT_COLOR"], tip_ground, 4.5)
        term_bar = legible_on(palette["ACCENT_COLOR"], input_bg, 3.0)
        keycap_fill, keycap_edge = _keycap_colours(palette)
        card_edge = ""
        if (contrast_ratio(QColor(input_bg), QColor(palette["BACKGROUND_COLOR"]))
                < CARD_FILL_SEPARATION):
            card_edge = f" border: 1px solid {border};"

        self.title_bar.update_styles()

        # The search field's selection is the app-wide one: accent fill with the
        # on-accent ink, the same pair every other input in the app selects in.
        accent = palette["ACCENT_COLOR"]
        on_accent = palette_on_accent_text(palette)

        self.search_frame.setStyleSheet(f"""
            QFrame#HelpSearchFrame {{ background-color: {input_bg};
                                      border: 1px solid transparent;
                                      border-radius: 12px; }}
            QFrame#HelpSearchFrame[focused="true"] {{ border-color: {accent_edge}; }}
            QLabel#HelpSearchGlyph {{ color: {placeholder}; background: transparent;
                                     font-family: '{APP_CONFIG.FONT_AWESOME_FAMILY}';
                                     font-size: 13px; border: none; }}
            QLineEdit#HelpSearchInput {{ background: transparent; border: none;
                                        color: {text}; font-family: '{font}';
                                        font-size: 13px;
                                        selection-background-color: {accent};
                                        selection-color: {on_accent};
                                        placeholder-text-color: {placeholder}; }}
        """)

        self.section_list.setStyleSheet(f"""
            QListWidget {{ background: transparent; border: 1px solid transparent;
                           border-radius: {RAIL_RADIUS_PX}px; outline: none; }}
            QListWidget[keyboardFocused="true"] {{ border: 1px solid {rail_ring}; }}
        """)
        self.rail_delegate.set_theme(palette, accent_edge, text)
        self.section_list.viewport().update()

        self.version_label.setStyleSheet(
            f"color: {muted}; background: transparent; font-family: '{font}'; "
            f"font-size: 11px;")

        self.divider.setStyleSheet(
            f"background-color: {border}; border: none;")

        self.top_fade.set_ground(ground)

        self.scroll_area.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QWidget#HelpPage, QWidget#HelpResultsPage, QWidget#HelpEmptyPage"
            " { background: transparent; }"
            + scrollbar_stylesheet(palette, bottom_margin=SCROLL_BOTTOM_PAD_PX)
            + f"""
            QFrame#HelpCard {{ background-color: {input_bg};
                               border: none;{card_edge}
                               border-radius: {CARD_RADIUS_PX}px; }}
            QFrame#HelpTip {{ background-color: {tip_ground};
                              border: 1px solid {accent_edge};
                              border-radius: {CARD_RADIUS_PX}px; }}
            QFrame#HelpTermBar {{ background-color: {term_bar}; border: none;
                                  border-radius: 2px; }}
            QLabel#HelpTerm {{ color: {text}; background: transparent;
                               font-family: '{font}'; font-size: 14px;
                               font-weight: bold; }}
            QLabel#HelpBody {{ color: {body_ink}; background: transparent;
                               font-family: '{font}'; font-size: {BODY_FONT_SIZE}; }}
            QLabel#HelpTipBadge {{ color: {tip_ink}; background: transparent;
                                   font-family: '{font}'; font-size: 12px;
                                   font-weight: bold; }}
            QLabel#HelpTipBody {{ color: {text}; background: transparent;
                                  font-family: '{font}'; font-size: {BODY_FONT_SIZE}; }}
            QFrame#HelpKeyRow {{ background-color: transparent;
                                 border: none; }}
            QLabel#HelpKeyOr {{ color: {key_or_ink}; background: transparent;
                                font-family: '{font}'; font-size: 10px; }}
            QLabel#HelpKeyAction {{ color: {body_ink}; background: transparent;
                                    font-family: '{font}'; font-size: {KEY_ACTION_FONT_SIZE}; }}
            QLabel#HelpKeycap {{ background-color: {keycap_fill}; color: {text};
                                 border: {KEYCAP_BORDER_PX}px solid {keycap_edge};
                                 border-bottom: {KEYCAP_BOTTOM_BORDER_PX}px solid {keycap_edge};
                                 border-radius: {KEYCAP_RADIUS_PX}px;
                                 padding: {KEYCAP_VERTICAL_PAD_PX}px {KEYCAP_SIDE_PAD_PX}px;
                                 font-family: '{APP_CONFIG.GREGORIAN_FONT_FAMILY}';
                                 font-size: {KEYCAP_FONT_PX}px; font-weight: bold; }}
            QLabel#HelpResultsCount {{ color: {muted}; background: transparent;
                                       font-family: '{font}'; font-size: 13px; }}
            QFrame#HelpResult {{ background-color: {input_bg};
                                 border: 1px solid {border};
                                 border-radius: 12px; }}
            QFrame#HelpResult:hover {{ border-color: {accent_edge}; }}
            QFrame#HelpResult[keyboardFocused="true"] {{ border-color: {ring}; }}
            QLabel#HelpResultSection {{ color: {muted}; background: transparent;
                                        font-family: '{font}'; font-size: 11px; }}
            QLabel#HelpResultTerm {{ color: {text}; background: transparent;
                                     font-family: '{font}'; font-size: 13px;
                                     font-weight: bold; }}
            QLabel#HelpResultBody {{ color: {body_ink}; background: transparent;
                                     font-family: '{font}'; font-size: 12.5px; }}
            QLabel#HelpEmptyIcon {{ color: {empty_icon}; background: transparent;
                                    font-family: '{APP_CONFIG.FONT_AWESOME_FAMILY}';
                                    font-size: {EMPTY_ICON_FONT_PX}px; }}
            QLabel#HelpEmptyTitle {{ color: {empty_title}; background: transparent;
                                     font-family: '{font}';
                                     font-size: {EMPTY_TITLE_FONT_SIZE};
                                     font-weight: bold; }}
            QLabel#HelpEmptyMessage {{ color: {body_ink}; background: transparent;
                                       font-family: '{font}'; font-size: {BODY_FONT_SIZE}; }}
            """)

        if self._search_active:
            # The results' inline highlight colours are palette values, so an
            # open results view re-renders with the newly applied theme.
            query = self._pending_query or self.search_input.text().strip()
            if query:
                self._show_page(self._render_results(query))
                self._chain_results()
        # A theme can move the styled font, so the width verdict is measured
        # again; the timer waits for the style pass to reach every label.
        self._schedule_shortcut_reflow()
