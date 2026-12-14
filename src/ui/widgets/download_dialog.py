"""
Themed Update Download Dialog
-----------------------------

`DownloadUpdateDialog` is the themed installer-download card. The stock
``QProgressDialog`` it stands in for is the last native-styled surface the
update flow would otherwise use (the popup, the completion ask and every
notice are themed ``ConfirmDialog``s), and it ignores the app palette
entirely.

Design notes:
- Same frameless rounded card as ``ConfirmDialog``: translucent background,
  painted rounded rect in the palette colors, Vazirmatn everywhere.
- The progress bar switches between determinate (percent, when GitHub sends
  Content-Length) and busy (indeterminate) modes automatically.
- Percent and megabyte counters render with Persian digits; a total of -1 or
  0 (unknown size) keeps the bar busy and shows only received megabytes.
- Cancel emits ``canceled``; the controller wires that to
  ``UpdateChecker.cancel_download`` which aborts the reply (the subsequent
  ``download_failed("canceled")`` is already handled quietly there). Esc and
  the close path go through ``reject`` so they cancel the download too.
- Draggable from blank surfaces, like every other frameless card.
"""
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QIcon, QPainter, QPainterPath, QPen)
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QProgressBar,
                             QVBoxLayout)

from config import APP_CONFIG
from utils.date_utils import to_persian_digits
from utils.ui_helpers import (FocusRingButton, FramelessDragMixin, HoverDriverMixin,
                              contrast_ratio, danger_button_stylesheet, legible_on,
                              paint_rounded_card)

_MB = 1024.0 * 1024.0


def megabyte_text(value: int) -> str:
    """Megabytes with one decimal, Persian digits ('۸.۳')."""
    return to_persian_digits(f"{value / _MB:.1f}")


class DownloadProgressBar(QProgressBar):
    """One capsule in both states, filled edge to edge and never squared.

    The stylesheet route painted two different objects: the determinate
    ``::chunk`` honoured its radius only once it was wider than it was tall,
    so the first percent was a square sliver, and Qt's busy chunk ignored the
    radius outright - a full-height square sliding across the bar, which is
    what a download looks like in the second before the first byte arrives.
    Both states are painted here instead, out of one geometry: the fill spans
    the groove's whole inner height, folds into a pill once it is narrower
    than that height, and is clipped to the groove so its ends follow the
    bar's rounded edge. The busy state is the same pill, sliding.
    """

    # The groove's corner radius, shared with the stylesheet below.
    GROOVE_RADIUS_PX = 7
    # The radius of the groove's inner shape: the fill is clipped to it, so its
    # ends follow the bar's own rounded edge instead of poking past a corner.
    FILL_RADIUS_PX = 6
    # The busy pill's width, as a share of the groove, and how far it travels
    # per tick: one sweep takes about 3.5 s.
    BUSY_FRACTION = 0.34
    BUSY_STEP_MS = 30
    BUSY_PHASE_STEP = 0.0085

    def __init__(self, parent=None):
        super().__init__(parent)
        self._busy_phase = 0.0
        self._busy_timer = QTimer(self)
        self._busy_timer.setInterval(self.BUSY_STEP_MS)
        self._busy_timer.timeout.connect(self._advance_busy)

    # --- the busy sweep ---------------------------------------------------------

    def _advance_busy(self):
        self._busy_phase = (self._busy_phase + self.BUSY_PHASE_STEP) % 1.0
        self.update()

    def _sync_busy(self):
        """Run the sweep only while it can be seen: a busy, visible bar."""
        busy = self.maximum() == 0 and self.isVisible()
        if busy and not self._busy_timer.isActive():
            self._busy_timer.start()
        elif not busy and self._busy_timer.isActive():
            self._busy_timer.stop()

    def setRange(self, minimum, maximum):  # noqa: N802 - Qt's own name
        super().setRange(minimum, maximum)
        self._busy_phase = 0.0
        self._sync_busy()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_busy()

    def hideEvent(self, event):
        self._busy_timer.stop()
        super().hideEvent(event)

    # --- painting ---------------------------------------------------------------

    def _fill_path(self, track, left, width, *, anchored_left=False,
                   anchored_right=False):
        """The fill shape: rounded where it is free, squared where it is not.

        A stadium drawn at the groove's edge rounded off a few pixels early,
        leaving a crescent of empty groove above and below the fill's own edge
        - the sliver visible at the right end of every determinate fill. So an
        end that stands ON the groove's edge is extended past the track and
        squared, leaving the groove clip to round it; the free end keeps the
        pill radius, which is what turns one percent into a dot. A fill that
        covers the whole track is the track.
        """
        if anchored_left and anchored_right:
            path = QPainterPath()
            path.addRect(track)
            return path
        radius = min(track.height() / 2, width / 2)
        start, end = left, left + width
        if anchored_left:
            start -= radius
        if anchored_right:
            end += radius
        path = QPainterPath()
        path.addRoundedRect(QRectF(start, track.top(), end - start,
                                   track.height()),
                            radius, radius)
        return path

    def _draw_fill(self, painter, track, left, width, *, anchored_left,
                   anchored_right):
        """Paint one fill through ``_fill_path`` (the brush is already set)."""
        painter.drawPath(self._fill_path(track, left, width,
                                        anchored_left=anchored_left,
                                        anchored_right=anchored_right))

    def paintEvent(self, event):
        palette = APP_CONFIG.get_current_palette()
        ground = palette["INPUT_BG_COLOR"]
        fill = palette["ACCENT_COLOR"]
        empty_ink = legible_on(palette["TEXT_COLOR"], ground, 4.5)
        filled_ink = max(("#000000", "#ffffff"),
                         key=lambda color: contrast_ratio(QColor(color), QColor(fill)))

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(palette["CALENDAR_BORDER_COLOR"]), 1))
        painter.setBrush(QColor(ground))
        painter.drawRoundedRect(outer, self.GROOVE_RADIUS_PX,
                                self.GROOVE_RADIUS_PX)

        # The fill's own ground: the groove inside its border, clipped to the
        # groove's rounded shape so a sliding pill never paints a corner.
        track = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        split = self.width()
        if track.width() > 0 and track.height() > 0:
            clip = QPainterPath()
            clip.addRoundedRect(track, self.FILL_RADIUS_PX, self.FILL_RADIUS_PX)
            painter.setClipPath(clip)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(fill))
            if self.maximum() == 0:
                # Busy: the pill sweeps in from the right (RTL) and out of the
                # left edge, its ends clipped by the groove.
                width = max(track.height(), track.width() * self.BUSY_FRACTION)
                travel = track.width() + width
                left = track.right() - self._busy_phase * travel
                self._draw_fill(
                    painter, track, left, width,
                    anchored_left=left <= track.left(),
                    anchored_right=left + width >= track.right())
            else:
                value = max(0, min(self.maximum(), self.value()))
                fraction = value / self.maximum()
                if fraction > 0:
                    # A tiny percentage keeps one full bar height as its width,
                    # so the first percent is a round dot, never a sliver.
                    width = max(track.height(), track.width() * fraction)
                    left = track.right() - width
                    self._draw_fill(painter, track, left, width,
                                    anchored_left=fraction >= 1.0,
                                    anchored_right=True)
                    split = left
            painter.setClipping(False)

        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        font = QFont(APP_CONFIG.FONT_FAMILY)
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        if self.maximum() == 0:
            return
        text = f"{to_persian_digits(max(0, min(self.maximum(), self.value())))}٪"
        painter.setClipRect(QRectF(0, 0, split, self.height()))
        painter.setPen(QColor(empty_ink))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)
        painter.setClipRect(QRectF(split, 0, self.width() - split, self.height()))
        painter.setPen(QColor(filled_ink))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)


class DownloadUpdateDialog(HoverDriverMixin, FramelessDragMixin, QDialog):
    """Frameless themed progress card for the installer download.

    Carries the same tray-click hover repair as the other frameless surfaces
    (``HoverDriverMixin``), so its cancel button reacts before any click."""

    canceled = Signal()

    # The card's designed width; the layout's horizontal margins (20 + 20) are
    # the least a narrowed card keeps, so inner widgets never clip.
    CARD_WIDTH = 340

    @staticmethod
    def _card_width(screen) -> int:
        """The fixed width: the designed 340px, narrowed on a work area
        narrower than the card so the progress bar never rides outside it.
        The labels word-wrap and the footer is one centered button, so the
        layout survives the squeeze; ``screen`` is the tray's screen."""
        if screen is None:
            return DownloadUpdateDialog.CARD_WIDTH
        available = screen.availableGeometry().width()
        return max(1, min(DownloadUpdateDialog.CARD_WIDTH, available - 40))

    def __init__(self, version: str, parent=None, screen=None):
        """Build the frameless, topmost, ApplicationModal download card whose
        fixed width is decided from ``screen`` (the tray's screen): the
        designed 340px, narrowed inside a narrower work area. The progress
        bar starts busy - the content length arrives in the first reply, so
        there is nothing to measure against yet - and ``canceled`` is what
        the controller wires to abort the transfer."""
        super().__init__(parent)
        # ApplicationModal: the download usually starts with no other window
        # open (tray flow), where WindowModal would guard nothing. The
        # always-on-top hint rides the modality: the pinned calendar popup
        # execs above normal windows, and a card it covers would read the app
        # as frozen while the download runs behind it.
        self.setWindowFlags(Qt.WindowType.Dialog
                            | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.setWindowTitle("دانلود بروزرسانی")
        if APP_CONFIG.ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(APP_CONFIG.ICON_PATH)))
        self.setFixedWidth(self._card_width(screen))

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(20, 20, 20, 16)
        main_layout.setSpacing(5)

        self.title_label = QLabel("دانلود بروزرسانی")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.title_label)

        self.message_label = QLabel(f"نسخه {version} در حال دریافت است…")
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_label.setWordWrap(True)
        main_layout.addWidget(self.message_label)

        self.progress = DownloadProgressBar()
        self.progress.setAccessibleName(self.windowTitle())
        self.progress.setRange(0, 0)  # busy until the first total arrives
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(24)
        main_layout.addWidget(self.progress)

        self.status_label = QLabel("")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.status_label)

        main_layout.addSpacing(6)

        button_row = QHBoxLayout()
        self.cancel_button = FocusRingButton("لغو")
        self.cancel_button.activate_on_return = False
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.setDefault(False)
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self._cancel)
        button_row.addStretch()
        button_row.addWidget(self.cancel_button)
        button_row.addStretch()
        main_layout.addLayout(button_row)

        self.update_styles()
        self._pin_message_height()

    def _pin_message_height(self):
        """Fit the message label exactly around its wrapped text.

        Same word-wrapped-label sizeHint inflation as in ConfirmDialog: the short
        «نسخه … در حال دریافت است…» line reports double its real height, and the
        surplus shows up as dead air around the message. Pinning to
        ``heightForWidth`` at the card's real inner width keeps the card compact
        without changing its design.
        """
        if not self.message_label.text():
            return
        self.message_label.ensurePolished()
        margins = self.layout().contentsMargins()
        inner_width = self.width() - margins.left() - margins.right()
        height = self.message_label.heightForWidth(inner_width)
        if height > 0:
            self.message_label.setFixedHeight(height)

    # --- progress ---------------------------------------------------------------

    def set_progress(self, received: int, total: int):
        """Mirror a download_progress(received, total) signal (-1/0 = unknown)."""
        if total > 0:
            if self.progress.maximum() == 0:
                self.progress.setRange(0, 100)
            percent = max(0, min(100, received * 100 // total))
            self.progress.setValue(percent)
            self.status_label.setText(f"{megabyte_text(received)} از {megabyte_text(total)} مگابایت")
        else:
            # No Content-Length: setRange(0, 0) is Qt's busy indicator.
            if self.progress.maximum() != 0:
                self.progress.setRange(0, 0)
            self.status_label.setText(f"{megabyte_text(max(received, 0))} مگابایت دریافت شد")

    def _cancel(self):
        # reject() emits `canceled` before closing, so the button and Esc
        # share one path and the signal is never emitted twice.
        self.reject()

    def reject(self):
        # Esc and any other dismiss path must abort the transfer as well.
        self.canceled.emit()
        super().reject()

    def dismiss(self):
        """Close WITHOUT emitting ``canceled``.

        The controller closes the dialog programmatically after the download
        succeeded or failed; Qt's default closeEvent -> reject() chain would
        route through the overridden reject() and re-emit ``canceled`` for a
        transfer the user never cancelled. Bypasses the override directly.
        """
        QDialog.reject(self)

    # --- look -------------------------------------------------------------------

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_rounded_card(painter, self.rect(),
                           APP_CONFIG.current_palette['BACKGROUND_COLOR'],
                           APP_CONFIG.current_palette['MENU_BORDER_COLOR'], 15)

    def update_styles(self):
        palette = APP_CONFIG.get_current_palette()
        self.title_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
            f"font-size: 16px; font-weight: bold; background: transparent; border: none;")
        # The message is the dialog's one explanatory sentence - readable text
        # color, not de-emphasised grey (matches ConfirmDialog's hierarchy).
        self.message_label.setStyleSheet(
            f"color: {palette['TEXT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
            f"font-size: 13px; background: transparent; border: none;")
        # Only the frame comes from the sheet: the groove and the fill are both
        # painted in `DownloadProgressBar.paintEvent`, because a `::chunk` rule
        # squares off at the small widths and Qt's busy chunk ignores it.
        self.progress.setStyleSheet(
            f"QProgressBar {{ background-color: {palette['INPUT_BG_COLOR']};"
            f" border: 1px solid {palette['CALENDAR_BORDER_COLOR']};"
            f" border-radius: {DownloadProgressBar.GROOVE_RADIUS_PX}px; }}")
        self.status_label.setStyleSheet(
            f"color: {palette['ACCENT_COLOR']}; font-family: '{APP_CONFIG.FONT_FAMILY}'; "
            f"font-size: 12px; font-weight: bold; background: transparent; border: none;")
        self.cancel_button.setStyleSheet(danger_button_stylesheet(palette))
        self.update()

    # --- dragging ---------------------------------------------------------------
    # Dragging comes from FramelessDragMixin's own mouse-event routing; blank-card
    # presses drag the card, the cancel button consumes its events.
