"""
Calendar Switch
---------------

The «شمسی | میلادی» segmented control of the date tools' caption rows: the
converter picks which calendar its input row speaks with it, the distance
window which calendar both of its date rows are read in.
"""
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout

from config import APP_CONFIG
from PySide6.QtGui import QColor

from utils.ui_helpers import FocusRingButton, contrast_ratio, legible_on, palette_on_accent_text

CALENDAR_JALALI = "jalali"
CALENDAR_GREGORIAN = "gregorian"


class CalendarSwitch(QFrame):
    """The شمسی | میلادی segmented control of the caption row."""
    calendar_changed = Signal(str)  # CALENDAR_JALALI / CALENDAR_GREGORIAN

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CalendarSwitch")
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(0)
        self.jalali_button = FocusRingButton("شمسی")
        self.gregorian_button = FocusRingButton("میلادی")
        self._calendar = CALENDAR_JALALI
        for button, calendar in ((self.jalali_button, CALENDAR_JALALI),
                                 (self.gregorian_button, CALENDAR_GREGORIAN)):
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.installEventFilter(self)
            button.clicked.connect(lambda _checked=False, c=calendar: self.set_calendar(c))
            layout.addWidget(button)
        self._sync_checked()

    @property
    def calendar(self) -> str:
        return self._calendar

    def set_calendar(self, calendar: str) -> None:
        if calendar == self._calendar:
            self._sync_checked()  # a click on the checked segment must not uncheck it
            return
        self._calendar = calendar
        self._sync_checked()
        self.calendar_changed.emit(calendar)

    def _sync_checked(self) -> None:
        self.jalali_button.setChecked(self._calendar == CALENDAR_JALALI)
        self.gregorian_button.setChecked(self._calendar == CALENDAR_GREGORIAN)

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.KeyPress
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right)):
            if watched is self.jalali_button and event.key() == Qt.Key.Key_Left:
                self.set_calendar(CALENDAR_GREGORIAN)
                self.gregorian_button.setFocus(Qt.FocusReason.ShortcutFocusReason)
            elif watched is self.gregorian_button and event.key() == Qt.Key.Key_Right:
                self.set_calendar(CALENDAR_JALALI)
                self.jalali_button.setFocus(Qt.FocusReason.ShortcutFocusReason)
            return True
        return super().eventFilter(watched, event)

    def update_styles(self) -> None:
        palette = APP_CONFIG.get_current_palette()
        font = f"font-family: '{APP_CONFIG.FONT_FAMILY}';"
        idle_ring = legible_on(palette["ACCENT_COLOR"], palette["INPUT_BG_COLOR"], 3.0)
        checked_ring = max(("#000000", "#ffffff"),
                           key=lambda ink: contrast_ratio(QColor(ink), QColor(palette["INPUT_BG_COLOR"])))
        self.setStyleSheet(
            f"QFrame#CalendarSwitch {{ background-color: {palette['INPUT_BG_COLOR']}; "
            f"border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; border-radius: 11px; }}"
            f"QPushButton {{ {font} font-size: 14px; font-weight: bold; padding: 3px 18px; "
            f"border: 2px solid transparent; border-radius: 8px; background: transparent; "
            f"color: {palette['WEEKDAY_NAMES_COLOR']}; }}"
            f"QPushButton:hover:!checked {{ color: {palette['TEXT_COLOR']}; }}"
            f"QPushButton:checked {{ background-color: {palette['ACCENT_COLOR']}; "
            f"color: {palette_on_accent_text(palette)}; }}"
            f'QPushButton[keyboardFocused="true"]:focus {{ border-color: {idle_ring}; outline: none; }}'
            f'QPushButton[keyboardFocused="true"]:focus:checked {{ border-color: {checked_ring}; }}')
