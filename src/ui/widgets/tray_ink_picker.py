"""The tray-ink picker: which colour the tray's day number wears.

Five answers, each drawn as the button it makes - that glyph, in that ink, on
the taskbar ground this machine really has - so the choice is made by looking
at the thing instead of at a colour name. «خودکار» follows the taskbar's own
light/dark verdict, «تم» wears the applied theme's accent, «سفید»/«سیاه» are
named outright, and «دلخواه» rides the swatch strip under the row (the system
colour dialog sits behind the strip's last cell).

Only the two inks the app derives («خودکار», «تم») are floored away from the
ground; an ink the user named is honoured exactly, and the short caution line
in the header says so when it nearly vanishes on the strip.

The picker owns no persistence: it reports the pick and the gallery's host
stores it and repaints the tray at once.
"""
import jdatetime
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QColorDialog,
                               QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout,
                               QWidget)

from config import APP_CONFIG
from utils.date_utils import to_persian_digits
from utils.ui_helpers import (KeyboardFocusRingMixin,
                              NOMINAL_TASKBAR_DARK_GROUND,
                              NOMINAL_TASKBAR_LIGHT_GROUND, arm_keyboard_focus,
                              contrast_ratio, create_tray_pixmap,
                              focus_ring_ink, legible_on, mix_colors, muted_ink,
                              tray_ink)

from .arrow_navigation import ArrowGroup, ArrowMember, ArrowRow, NO_TARGET

#: The five answers, in reading order (the first sits at the reading edge).
TRAY_INK_OPTIONS = (
    ("auto", "خودکار"),
    ("theme", "تم"),
    ("white", "سفید"),
    ("black", "سیاه"),
    ("custom", "دلخواه"),
)

#: The custom inks offered in place. Deliberately one row of sensible colours
#: rather than a spectrum: the system dialog (the strip's last cell) is there
#: for anything else.
CUSTOM_SWATCHES = (
    "#398439", "#4caf50", "#2196f3", "#00bcd4", "#9c27b0",
    "#e91e63", "#f44336", "#ff9800", "#ffb300", "#ffffff",
)

TILE_W = 34
TILE_H = 20
TILE_HEIGHT = 43
CAPTION_PX = 10
PANEL_HEIGHT = 50
SWATCH_PX = 22
SWATCH_GAP = 5
STRIP_HEIGHT = 30
HEADER_HEIGHT = 18
SECTION_GAP = 6
SWATCH_EDGE_INSET = 4

#: The picker's fixed height. The swatch strip's row is reserved even while it
#: is hidden, so picking «دلخواه» never moves «اعمال» out from under the
#: cursor; the band reads as air above the button otherwise.
PICKER_HEIGHT = (HEADER_HEIGHT + SECTION_GAP + PANEL_HEIGHT + SECTION_GAP
                 + STRIP_HEIGHT)

#: Below this the named ink is called out as faint. It is a report about the
#: strip, not a veto: the pick is still stored and still painted.
CAUTION_RATIO = 3.0
CAUTION_TEXT = "روی نوار وظیفه کمرنگ است"


def _clean_choice(choice) -> str:
    return (choice if choice in dict(TRAY_INK_OPTIONS)
            else APP_CONFIG.TRAY_INK_DEFAULT)


def _clean_custom(ink) -> str:
    """One spelling for the custom ink: a colour normalizes to ``#rrggbb``,
    anything else to the default - so a swatch's own ``#RRGGBB`` constant,
    the stored value and a fresh pick all compare equal."""
    colour = QColor(ink) if isinstance(ink, str) else QColor()
    if colour.isValid():
        return colour.name()
    return QColor(APP_CONFIG.TRAY_INK_CUSTOM_DEFAULT).name()


class _InkTile(KeyboardFocusRingMixin, QAbstractButton):
    """One answer: the tray button it makes over its own caption."""

    def __init__(self, choice: str, caption: str, picker: "TrayInkPicker"):
        super().__init__(picker)
        self._picker = picker
        self.choice = choice
        self.setText(caption)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"رنگ آیکون: {caption}")
        self.setFixedHeight(TILE_HEIGHT)
        self.setMinimumWidth(TILE_W + 8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, _event):
        palette = self._picker.palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        selected = self.isChecked()
        if selected:
            painter.setPen(QPen(QColor(palette["ACCENT_COLOR"]), 1))
            painter.setBrush(QColor(mix_colors(palette["INPUT_BG_COLOR"],
                                              palette["ACCENT_COLOR"], 0.30)))
            painter.drawRoundedRect(rect, 9, 9)
        if self._keyboard_focused:
            ink = focus_ring_ink(palette["INPUT_BG_COLOR"],
                                 palette["BACKGROUND_COLOR"])
            painter.setPen(QPen(QColor(ink), 1, Qt.PenStyle.DotLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1.5, 1.5, -1.5, -1.5), 8, 8)
        box = QRectF(rect.center().x() - TILE_W / 2, rect.top() + 4, TILE_W, TILE_H)
        self._picker.paint_tray_button(painter, box, self.choice, radius=4)
        painter.setFont(self._picker.caption_font())
        painter.setPen(QColor(palette["TEXT_COLOR"]) if selected
                       else QColor(muted_ink(palette, palette["BACKGROUND_COLOR"])))
        painter.drawText(QRectF(rect.left(), box.bottom() + 3, rect.width(),
                                TILE_HEIGHT - (box.bottom() - rect.top()) - 3),
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                         self.text())

    def keyPressEvent(self, event):
        # Enter is the app's second activation key everywhere; a bare
        # QAbstractButton only answers Space.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class _InkSheet(QWidget):
    """The rounded field holding the five tiles, one exclusive group."""

    RADIUS = 11

    def __init__(self, picker: "TrayInkPicker"):
        super().__init__(picker)
        self._picker = picker
        self.setFixedHeight(PANEL_HEIGHT)
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(4)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.tiles = []
        for choice, caption in TRAY_INK_OPTIONS:
            tile = _InkTile(choice, caption, picker)
            tile.clicked.connect(lambda _checked=False, c=choice: picker._pick(c))
            self.group.addButton(tile)
            row.addWidget(tile, 1)
            self.tiles.append(tile)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._picker.palette()["INPUT_BG_COLOR"]))
        painter.drawRoundedRect(QRectF(self.rect()), self.RADIUS, self.RADIUS)


class _SwatchStrip(KeyboardFocusRingMixin, QWidget):
    """The custom inks, one row: arrow-walked, picked with Space/Enter.

    The last cell is the invitation to the system colour dialog, which is the
    only way to reach an ink the row does not carry. The strip is one Tab stop
    rather than eleven, so the gallery's Tab walk stays short.
    """

    picked = Signal(str)
    dialog_requested = Signal()

    def __init__(self, picker: "TrayInkPicker"):
        super().__init__(picker)
        self._picker = picker
        self._cursor = 0
        self.setFixedHeight(STRIP_HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("رنگ دلخواه")
        self._sync_cursor()

    def focusInEvent(self, event):
        # Arriving by keyboard lands on the ink in use, so the walk starts
        # where the eye already is.
        self._sync_cursor()
        super().focusInEvent(event)

    def _sync_cursor(self):
        for index, ink in enumerate(CUSTOM_SWATCHES):
            if ink.lower() == self._picker.custom().lower():
                self._cursor = index
                return
        self._cursor = 0

    # --- geometry ------------------------------------------------------------

    def cell_count(self) -> int:
        return len(CUSTOM_SWATCHES) + 1

    def cell_rects(self) -> list:
        step = SWATCH_PX + SWATCH_GAP
        right = self.width() - SWATCH_EDGE_INSET
        return [QRectF(right - (index + 1) * step + SWATCH_GAP, 4,
                       SWATCH_PX, SWATCH_PX)
                for index in range(self.cell_count())]

    def _cell_at(self, point):
        for index, rect in enumerate(self.cell_rects()):
            if rect.adjusted(-SWATCH_GAP / 2, -2, SWATCH_GAP / 2, 2).contains(point):
                return index
        return None

    # --- painting ------------------------------------------------------------

    def paintEvent(self, _event):
        palette = self._picker.palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        focused = self._keyboard_focused
        for index, rect in enumerate(self.cell_rects()):
            if index == len(CUSTOM_SWATCHES):
                painter.setPen(QPen(QColor(palette["CALENDAR_BORDER_COLOR"]), 1))
                painter.setBrush(QColor(palette["INPUT_BG_COLOR"]))
                painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), 5, 5)
                painter.setFont(self._picker.caption_font())
                painter.setPen(QColor(palette["TEXT_COLOR"]))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "+")
            else:
                ink = CUSTOM_SWATCHES[index]
                painter.setPen(QPen(QColor(0, 0, 0, 60), 1))
                painter.setBrush(QColor(ink))
                painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), 5, 5)
                if ink.lower() == self._picker.custom().lower():
                    painter.setPen(QPen(QColor(palette["TEXT_COLOR"]), 2))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRoundedRect(rect.adjusted(-2, -2, 2, 2), 6, 6)
            if focused and index == self._cursor:
                ink = focus_ring_ink(CUSTOM_SWATCHES[index]
                                     if index < len(CUSTOM_SWATCHES)
                                     else palette["INPUT_BG_COLOR"],
                                     palette["BACKGROUND_COLOR"])
                painter.setPen(QPen(QColor(ink), 1, Qt.PenStyle.DotLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(rect.adjusted(-3, -3, 3, 3), 7, 7)

    # --- input ---------------------------------------------------------------

    def mousePressEvent(self, event):
        index = self._cell_at(event.position())
        if index is not None:
            self._cursor = index
            self._activate(index)
        self._apply_keyboard_focus(False)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        event.accept()

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            # The strip reads with the window: cell 0 sits at the right edge,
            # so Left walks to the next one.
            step = 1 if key == Qt.Key.Key_Left else -1
            self._cursor = max(0, min(self._cursor + step, self.cell_count() - 1))
            self.update()
            event.accept()
            return
        if key == Qt.Key.Key_Up:
            self._picker.focus_tiles()
            event.accept()
            return
        if key == Qt.Key.Key_Down:
            event.accept()
            return
        if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._activate(self._cursor)
            event.accept()
            return
        super().keyPressEvent(event)

    def _activate(self, index: int):
        if index >= len(CUSTOM_SWATCHES):
            self.dialog_requested.emit()
            return
        self.picked.emit(CUSTOM_SWATCHES[index])
        self.update()


class TrayInkPicker(QWidget):
    """The five tray inks plus the custom strip, in the gallery's column."""

    ink_changed = Signal(str, str)

    def __init__(self, choice: str = APP_CONFIG.TRAY_INK_DEFAULT,
                 custom: str = APP_CONFIG.TRAY_INK_CUSTOM_DEFAULT,
                 taskbar_light: bool = False, parent=None):
        super().__init__(parent)
        self._palette = APP_CONFIG.get_current_palette()
        self._choice = _clean_choice(choice)
        self._custom = _clean_custom(custom)
        self._taskbar_light = taskbar_light
        self._day = to_persian_digits(jdatetime.date.today().day)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setFixedHeight(PICKER_HEIGHT)
        self._build()
        self._apply_selection()

    # --- construction --------------------------------------------------------

    def _build(self):
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(SECTION_GAP)

        header = QWidget(self)
        header.setFixedHeight(HEADER_HEIGHT)
        self.header = header
        row = QHBoxLayout(header)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.label = QLabel("رنگ آیکون")
        self.label.setFixedHeight(HEADER_HEIGHT)
        self.caution = QLabel(CAUTION_TEXT)
        self.caution.setFixedHeight(HEADER_HEIGHT)
        self.caution.hide()
        # The caption sits on the reading edge, the caution at the other end.
        row.addWidget(self.label, 0)
        row.addStretch(1)
        row.addWidget(self.caution, 0)
        column.addWidget(header)

        self.sheet = _InkSheet(self)
        column.addWidget(self.sheet)

        self.swatches = _SwatchStrip(self)
        self.swatches.picked.connect(self._pick_custom)
        self.swatches.dialog_requested.connect(self._ask_custom_colour)
        column.addWidget(self.swatches)
        # The strip's row is reserved while it is hidden, and the leftover
        # space belongs BELOW it: without this the picker's own rows would
        # slide down onto the strip's empty band when the strip appears.
        column.addStretch(1)

        # The tiles are one visual line, given to the walk left to right (the
        # row mirrors with the window, so the reading order runs backwards).
        # The exclusive group keeps only the checked tile in Qt's Tab chain -
        # radio behaviour - so every member is declared ``tab_chain=False``:
        # the arrows ARE the movement this group has. Up/Down have no way out:
        # the calendar panel above is not a control, and «اعمال» below is a
        # separate decision the Tab walk reaches.
        self._arrows = ArrowGroup([ArrowRow(*[
            ArrowMember(tile, tab_chain=False)
            for tile in reversed(self.sheet.tiles)])])
        for member in self._arrows.members():
            member.up = NO_TARGET
            member.down = NO_TARGET
        self._arrows.install(self)

    # --- state ---------------------------------------------------------------

    def palette(self) -> dict:
        return self._palette

    def caption_font(self) -> QFont:
        font = QFont(APP_CONFIG.FONT_FAMILY)
        font.setPixelSize(CAPTION_PX)
        return font

    def custom(self) -> str:
        return self._custom

    def ink(self) -> tuple:
        return self._choice, self._custom

    def set_ink(self, choice: str, custom: str):
        """Show ``choice`` without reporting it (a re-show, not a pick)."""
        self._choice = _clean_choice(choice)
        self._custom = _clean_custom(custom)
        self._apply_selection()

    def set_taskbar_light(self, light: bool):
        self._taskbar_light = bool(light)
        self._refresh()

    def first_tile(self) -> QWidget:
        return self.sheet.tiles[0]

    def tile(self, choice: str) -> QWidget:
        for tile in self.sheet.tiles:
            if tile.choice == choice:
                return tile
        raise KeyError(choice)

    def focus_tiles(self):
        """Bring the keyboard back up from the swatch strip."""
        arm_keyboard_focus(self.tile("custom"))

    def tab_chain(self) -> list:
        """The picker's Tab stops in reading order (the strip last)."""
        return [*self.sheet.tiles, self.swatches]

    # --- actions -------------------------------------------------------------

    def _pick(self, choice: str):
        if choice == self._choice:
            self._refresh()
            return
        self._choice = choice
        self._apply_selection()
        self.ink_changed.emit(self._choice, self._custom)

    def _pick_custom(self, ink: str):
        self._custom = _clean_custom(ink)
        if self._choice != "custom":
            self._choice = "custom"
            self._apply_selection()
        else:
            self._refresh()
        self.ink_changed.emit(self._choice, self._custom)

    def _ask_custom_colour(self):
        colour = QColorDialog.getColor(QColor(self._custom), self, "رنگ آیکون")
        if colour.isValid():
            self._pick_custom(colour.name())

    # --- rendering -----------------------------------------------------------

    def _apply_selection(self):
        for tile in self.sheet.tiles:
            tile.setChecked(tile.choice == self._choice)
        self._refresh()

    def _refresh(self):
        self.swatches.setVisible(self._choice == "custom")
        self._refresh_caution()
        self.update()

    def _refresh_caution(self):
        ratio = contrast_ratio(QColor(self.ink_hex()), QColor(self._ground()))
        self.caution.setVisible(ratio < CAUTION_RATIO)

    def _ground(self) -> str:
        return (NOMINAL_TASKBAR_LIGHT_GROUND if self._taskbar_light
                else NOMINAL_TASKBAR_DARK_GROUND)

    def ink_hex(self) -> str:
        return tray_ink(self._choice, self._palette, self._ground(), self._custom)

    def paint_tray_button(self, painter: QPainter, rect: QRectF,
                          choice: str, radius: float = 4):
        """The tray button ``choice`` makes, on this machine's taskbar strip.

        Shared by the tiles and (through the gallery) any larger preview: one
        painter, so a tile can never promise an ink the tray would not use.
        """
        ground = self._ground()
        light = self._taskbar_light
        edge = QColor(0, 0, 0, 55) if light else QColor(255, 255, 255, 40)
        painter.setPen(QPen(edge, 1))
        painter.setBrush(QColor(ground))
        painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), radius, radius)
        ink = tray_ink(choice, self._palette, ground, self._custom)
        pixmap = create_tray_pixmap(self._day, ink)
        size = max(8, int(rect.height() - 2))
        scaled = pixmap.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        painter.drawPixmap(round(rect.center().x() - scaled.width() / 2),
                           round(rect.center().y() - scaled.height() / 2),
                           scaled)

    def update_styles(self, palette: dict = None):
        palette = palette or APP_CONFIG.get_current_palette()
        self._palette = palette
        font_family = APP_CONFIG.FONT_FAMILY
        self.label.setStyleSheet(
            f"QLabel {{ color: {muted_ink(palette, palette['BACKGROUND_COLOR'])};"
            f" font-family: '{font_family}'; font-size: 12px;"
            " background: transparent; }")
        # The caution is an advisory ink, floored on the window's own ground.
        caution_ink = legible_on(palette["ACCENT_COLOR"],
                                 palette["BACKGROUND_COLOR"], 4.5)
        self.caution.setStyleSheet(
            f"QLabel {{ color: {caution_ink};"
            f" font-family: '{font_family}'; font-size: 11px;"
            " background: transparent; }")
        self._refresh()
        self.sheet.update()
        self.swatches.update()
