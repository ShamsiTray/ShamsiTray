"""The snooze confirmation's elapsed-time line and press-safe hold."""
import ctypes
import sys
import time

from PySide6.QtCore import QEvent, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from config import APP_CONFIG
from utils.ui_helpers import legible_on


def _clock() -> float:
    """The wall clock the line is measured on.

    The hold's ``remainingTime`` is the timer's own coarse answer (a coarse
    timer may wake up to 5% early, and the 33 ms frame timer jitters across
    Windows' ~15.6 ms tick), so a fraction read from it stepped visibly.
    A monotonic deadline makes the fill linear whatever the frames do.
    """
    return time.monotonic()


def animations_enabled() -> bool:
    """Respect Windows' animation setting; an unreadable setting stays animated."""
    if sys.platform != "win32":
        return True
    enabled = ctypes.c_int()
    try:
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    except (AttributeError, OSError):
        pass
    return True


class SnoozeProgress(QWidget):
    """Keep the line and hold on one clock, protecting an active undo press."""

    def __init__(self, host: QWidget, hold: QTimer, *, inline: bool, undo_button=None):
        super().__init__(host)
        self.host = host
        self.hold = hold
        self.inline = inline
        self.undo_button = undo_button
        self.duration = 0
        self.remaining = 0
        self._deadline = 0.0
        self.active = False
        self.paused = False
        self.animate = True
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setGeometry(host.rect())
        self.hide()
        host.installEventFilter(self)
        self._frames = QTimer(self)
        # 16 ms on a precise timer keeps a 5 s line at its own pace; painting
        # only the line's band keeps the rest of the translucent card still.
        self._frames.setTimerType(Qt.TimerType.PreciseTimer)
        self._frames.setInterval(16)
        self._frames.timeout.connect(self._tick)
        hold.timeout.connect(self.finish)
        if undo_button is not None:
            undo_button.pressed.connect(self._pause)
            undo_button.released.connect(self._resume)
            undo_button.installEventFilter(self)

    def start(self, duration: int) -> None:
        self.duration = max(1, duration)
        self.remaining = self.duration
        self._deadline = _clock() + self.duration / 1000.0
        self.active = True
        self.paused = False
        self.animate = animations_enabled()
        self.setGeometry(self.host.rect())
        self.show()
        self.raise_()
        self.hold.start(self.duration)
        if self.animate:
            self._frames.start()
        self.update(self._line_band())

    def finish(self) -> None:
        self.active = False
        self.paused = False
        self._frames.stop()
        self.hide()

    def stop(self) -> None:
        self.hold.stop()
        self.finish()

    def _pause(self) -> None:
        if not self.active or self.paused:
            return
        self.remaining = max(1, round((self._deadline - _clock()) * 1000))
        self.hold.stop()
        self.paused = True
        self._frames.stop()
        self.update(self._line_band())

    def _resume(self) -> None:
        if not self.active or not self.paused:
            return
        self.paused = False
        self._deadline = _clock() + self.remaining / 1000.0
        self.hold.start(self.remaining)
        if self.animate:
            self._frames.start()

    def _tick(self) -> None:
        if self.active:
            self.update(self._line_band())

    def _line_band(self) -> QRect:
        """The strip the line paints in, so a frame never repaints the card."""
        y = self.height() - (4.0 if self.inline else 1.5)
        return QRect(0, max(0, int(y) - 2), self.width(), 5)

    def eventFilter(self, watched, event):
        if watched is self.host:
            if event.type() == QEvent.Type.Resize:
                self.setGeometry(self.host.rect())
        elif watched is self.undo_button and event.type() in (
                QEvent.Type.MouseButtonRelease, QEvent.Type.UngrabMouse, QEvent.Type.Hide):
            self._resume()
        return False

    def fraction(self) -> float:
        if not self.animate:
            return 1.0
        if self.paused:
            remaining = float(self.remaining)
        else:
            remaining = max(0.0, (self._deadline - _clock()) * 1000)
        remaining = min(float(self.duration), remaining)
        return max(0.0, min(1.0, 1 - remaining / self.duration))

    def paintEvent(self, event):
        if not self.active:
            return
        palette = APP_CONFIG.get_current_palette()
        ground = palette["INPUT_BG_COLOR" if self.inline else "BACKGROUND_COLOR"]
        ink = legible_on(palette["ACCENT_COLOR"], ground, 3.0)
        left = 16.0 if self.inline else 12.0
        right = self.width() - (8.0 if self.inline else 12.0)
        y = self.height() - (4.0 if self.inline else 1.5)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(ink), 2))
        painter.drawLine(QPointF(right, y), QPointF(right - max(0, right - left) * self.fraction(), y))
