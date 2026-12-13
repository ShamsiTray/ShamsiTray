"""
Tutorial Window
---------------

This module defines the `TutorialWindow`, which is displayed on the first
launch of the application. It provides a brief, user-friendly guide on
how to pin the application to the taskbar for easy access.
"""
import os
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QMovie
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from config import APP_CONFIG
from utils.logger import setup_logging
from utils.ui_helpers import FocusRingButton
from ui.widgets.window_chrome import apply_windows_styles
from .base_window import BaseFramelessWindow

logger = setup_logging(__name__)


class TutorialWindow(BaseFramelessWindow):
    """A window to display a first-time tutorial for the app."""

    # Every close path funnels through hideEvent (the button, Esc/Enter,
    # Alt+F4), so the controller hears about it once, whoever closed it.
    closed = Signal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        # Pinned rather than inherited: the app is RTL throughout, and a parent
        # that ever flipped its own direction must not turn this window around.
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowTitle("خوش آمدید")
        self.setAccessibleName("خوش آمدید")
        self.setFixedSize(500, 365)
        self._setup_ui()
        self.update_styles()
        apply_windows_styles(self)
        self.set_keyboard_entry_seat(self.close_button)

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(15)
        self.message_label = QLabel("برای دسترسی آسان، می‌توانید آیکون برنامه را از بخش آیکون‌های پنهان ویندوز، به نوار وظیفه اصلی بکشید.")
        self.message_label.setWordWrap(True)
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.message_label)

        self.gif_label = QLabel()
        self.gif_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.gif_label, alignment=Qt.AlignmentFlag.AlignCenter)
        self._load_gif()

        main_layout.addStretch(1)
        self.close_button = FocusRingButton("بستن آموزش")
        self.close_button.clicked.connect(self._close_tutorial)
        main_layout.addWidget(self.close_button)

    def _load_gif(self):
        """
        Loads and starts the tutorial GIF.
        Falls back to text if the file is missing or invalid.
        """
        gif_path = str(APP_CONFIG.TUTORIAL_GIF_PATH)
        if not os.path.exists(gif_path):
            logger.error(f"Tutorial GIF not found: {gif_path}")
            self.gif_label.setText("تصویر آموزش پیدا نشد.")
            return

        self.movie = QMovie(gif_path)
        if self.movie.isValid():
            self.gif_label.setMovie(self.movie)
            self.movie.setCacheMode(QMovie.CacheMode.CacheAll)
            self.movie.setSpeed(100)
            self.movie.start()
        else:
            logger.warning(f"Failed to load GIF from {gif_path}.")

    def update_styles(self):
        from utils.ui_helpers import accent_button_stylesheet

        palette = APP_CONFIG.get_current_palette()
        self.message_label.setFont(QFont(APP_CONFIG.FONT_FAMILY, 12))
        self.message_label.setStyleSheet(f"color: {palette['TEXT_COLOR']};")
        self.close_button.setFixedHeight(50)
        self.close_button.setStyleSheet(accent_button_stylesheet(palette, font_size=16))
        if getattr(self, "movie", None) is not None:
            self.gif_label.setMinimumSize(self.movie.frameRect().size())
        layout = self.layout()
        self.setFixedHeight(max(365, layout.heightForWidth(self.width())))

    def showEvent(self, event):
        # hideEvent tears the movie down on every close path, so a window that
        # is shown again (the manager's «showNormal» restore, or a second open)
        # must build a running one instead of leaving the label on the last
        # frame it painted before the hide.
        super().showEvent(event)
        if getattr(self, "movie", None) is None:
            self._load_gif()
            if getattr(self, "movie", None) is not None:
                self.gif_label.setMinimumSize(self.movie.frameRect().size())

    def hideEvent(self, event):
        # Tearing the movie down in hideEvent covers every close path: cleaning
        # up only in the close-button handler leaks a running QMovie when the
        # window is closed with Alt+F4 or any other route that skips the button.
        if getattr(self, "movie", None) is not None:
            self.movie.stop()
            self.movie.deleteLater()
            self.movie = None
        super().hideEvent(event)
        self.closed.emit()

    def _close_tutorial(self):
        self.close()  # hideEvent performs the movie teardown

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)
