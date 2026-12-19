"""
Custom Checkbox Widgets
-----------------------

This module provides custom checkbox widgets that use FontAwesome icons
instead of native controls, allowing for consistent styling across platforms
and themes.
"""
import math
from typing import Optional

from PySide6.QtCore import QEvent, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from config import APP_CONFIG
from utils.ui_helpers import KeyboardFocusRingMixin
from .menu_widgets import HoverWidget

class CustomCheckbox(KeyboardFocusRingMixin, QWidget):
    """A custom checkbox widget using a FontAwesome icon and a label.

    The widget paints its own state, so it carries QCheckBox's keyboard
    and reader contract explicitly: Tab reaches it, Space and Return
    toggle it, and the caption is its accessible name - without one a
    screen reader would meet only a pane whose labels are its children.
    The focus ring is paint-only (no row geometry ever moves) and shows
    only for keyboard focus, per the shared ring mixin.
    """

    toggled = Signal(bool)

    #: The room a captioned row reserves for the state box, so the boxes of a
    #: form column line up whatever glyph each one paints. A captionless box
    #: has nothing to line up with and shrinks to the glyph instead.
    BOX_SLOT_PX = 22

    def __init__(self, text: str, is_checked: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._is_checked = is_checked
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(text)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.icon_label = QLabel()
        fa_font = QFont(APP_CONFIG.FONT_AWESOME_FAMILY, 14)
        self.icon_label.setFont(fa_font)
        self.icon_label.setFixedWidth(self.BOX_SLOT_PX)
        self.text_label = QLabel(text)
        layout.addWidget(self.text_label)
        layout.addWidget(self.icon_label)
        layout.addStretch()
        self.update_visuals()

    def _apply_caption_state(self) -> None:
        """A captionless box is the whole control, a captioned one leads a
        row of its own.

        The wide editor's «یادآوری:» gate is named by the row's own label,
        so it carries no caption - and an empty label still kept its slot
        AND its 4px spacing, parking the box ~10px inside the row's reading
        edge. Qt drops a hidden widget from a layout (with its spacing), and
        a glyph-width slot puts the ink on the edge itself. A captioned box
        keeps its slot and caption exactly as they always were.

        A glyph's ink can run a fraction of a device pixel past its advance.
        Flushed against the widget edge, that outer antialiased border column
        fell outside the label and was clipped (a 125% desktop showed a
        chipped right side), so the slot keeps one device pixel of guard on
        the box's side and one on the far side: the ink still hugs the edge,
        with nothing cut. The guard is a whole logical pixel at least, since
        a contents margin cannot express a fraction of one."""
        caption = self.text_label.text()
        self.text_label.setVisible(bool(caption))
        if caption:
            self.icon_label.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.icon_label.setFixedWidth(self.BOX_SLOT_PX)
            self.icon_label.setContentsMargins(0, 0, 0, 0)
            return
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        guard = max(1, math.ceil(1.0 / self.devicePixelRatioF()))
        advance = self.icon_label.fontMetrics().horizontalAdvance(
            self.icon_label.text())
        self.icon_label.setFixedWidth(advance + 2 * guard)
        self.icon_label.setContentsMargins(*((0, 0, guard, 0) if rtl
                                             else (guard, 0, 0, 0)))
        self.icon_label.setAlignment(
            (Qt.AlignmentFlag.AlignRight if rtl
             else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter)

    def changeEvent(self, event):
        """A direction flip re-reads the reading edge a captionless box sits
        on (the caption's own composition is direction-mirrored by Qt)."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange:
            self._apply_caption_state()

    def mousePressEvent(self, event: QMouseEvent):
        # Disabled checkboxes (e.g. auto-delete while a recurring mode is
        # selected) must not toggle: this widget paints its own state instead
        # of using the native QCheckBox disabled handling.
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            # setChecked emits `toggled` exactly once on an actual change;
            # emitting here as well would fire every connected handler twice per
            # click (e.g. the manager rebuilding its list twice).
            self.setChecked(not self._is_checked)
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        """Space and Return toggle, like QCheckBox - the keyboard reaches
        the same toggle a click reaches. The press is consumed so it cannot
        also reach a parent."""
        if (self.isEnabled() and not event.isAutoRepeat()
                and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return,
                                    Qt.Key.Key_Enter)):
            self.setChecked(not self._is_checked)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        """The focus ring: a 1px accent rounded rect around the icon and
        caption - the inputs' ``:focus`` border, on a widget whose children
        paint its state. Paint-only, so no row's width budget moves, and
        keyboard-only per the shared ring mixin's reason verdict."""
        if not (self.hasFocus() and self._keyboard_focused):
            return
        palette = APP_CONFIG.get_current_palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = palette['ACCENT_COLOR'] if self.isEnabled() else palette['GREY_COLOR']
        painter.setPen(QPen(QColor(color)))
        painter.drawRoundedRect(self._focus_ring_rect(), 6, 6)

    def _focus_ring_rect(self) -> QRect:
        # The row gives the widget exactly the labels' height, so the 3px
        # air clamps to the 1px the widget rect has to spare - the ring
        # hugs the row instead of clipping at its edges. A captionless box
        # has no caption geometry to union: the box alone is the control.
        content = self.icon_label.geometry()
        if self.text_label.text():
            content = content.united(self.text_label.geometry())
        return content.adjusted(-3, -3, 3, 3).intersected(
            self.rect().adjusted(1, 1, -1, -1))

    def isChecked(self) -> bool:
        return self._is_checked

    def setChecked(self, checked: bool):
        # Emits ``toggled`` on change, like QCheckBox.setChecked does, so
        # programmatic updates (e.g. the manager's past-events filter) re-render.
        if self._is_checked != checked:
            self._is_checked = checked
            self.update_visuals()
            self.toggled.emit(checked)

    def setText(self, text: str) -> None:
        """Relabel the caption; the icon is the state, the text is the row's
        name (and the accessible name), so a relabel re-runs the paint pass
        for the theme - and re-composes the row, since an emptied caption
        gives its slot back to the box."""
        self.text_label.setText(text)
        self.setAccessibleName(text)
        self.update_visuals()

    def update_visuals(self):
        palette = APP_CONFIG.get_current_palette()
        icon = APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID if self._is_checked else APP_CONFIG.FAS.FA_SQUARE_REGULAR
        if not self.isEnabled():
            # Disabled only greys the box: the glyph still has to match
            # isChecked() (which does not change when the widget is disabled),
            # or a checked box that gets disabled would draw the empty square.
            icon_color = palette['GREY_COLOR']
            text_color = palette['GREY_COLOR']
        else:
            icon_color = palette['ACCENT_COLOR'] if self._is_checked else palette['TEXT_COLOR']
            text_color = palette['TEXT_COLOR']

        self.icon_label.setText(icon)
        self.icon_label.setStyleSheet(f"color: {icon_color}; background: transparent;")
        self.text_label.setStyleSheet(f"color: {text_color}; font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: 13px; font-weight: bold; background: transparent;")
        # Last, so a captionless slot measures the glyph that was just set.
        self._apply_caption_state()


class IconCheckboxActionWidget(HoverWidget):
    """A context menu checkbox using FontAwesome icons."""
    toggled = Signal(bool)

    def __init__(self, text: str, is_checked: bool, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._is_checked = is_checked
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 5)
        layout.setSpacing(8)
        self.icon_label = QLabel()
        self.icon_label.setFont(QFont(APP_CONFIG.FONT_AWESOME_FAMILY, 14))
        self.icon_label.setFixedWidth(22)
        self.text_label = QLabel(text)
        layout.addStretch()
        layout.addWidget(self.icon_label)
        layout.addWidget(self.text_label)
        layout.addStretch()
        self.update_visuals()

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            new_state = not self._is_checked
            self.setChecked(new_state)
            self.toggled.emit(new_state)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        # Swallow the release so the menu does not activate the action and
        # close: toggling the checkbox must keep the context menu open.
        event.accept()

    def setChecked(self, checked: bool):
        if self._is_checked != checked:
            self._is_checked = checked
            self.update_visuals()

    def isChecked(self) -> bool:
        return self._is_checked

    def update_visuals(self):
        icon = APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID if self._is_checked else APP_CONFIG.FAS.FA_SQUARE_REGULAR
        self.icon_label.setText(icon)
        color = APP_CONFIG.current_palette['TEXT_COLOR']
        self.icon_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.text_label.setStyleSheet(f"color: {color}; font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: 14px; font-weight: bold; background: transparent;")
