"""The tray date retains its original height without clipping wide pairs."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from utils.asset_loader import load_fonts
from utils.ui_helpers import (TRAY_GLYPH_INSET_PX, TRAY_GLYPH_TO_ICON_RATIO,
                              create_tray_pixmap)


def _ink_box(pixmap):
    image = pixmap.toImage()
    pixels = [(x, y) for y in range(image.height()) for x in range(image.width())
              if image.pixelColor(x, y).alpha()]
    xs, ys = zip(*pixels)
    return min(xs), min(ys), max(xs), max(ys)


def _original_size(day, width):
    pixmap = QPixmap(width * 3, width * 3)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(round(width * TRAY_GLYPH_TO_ICON_RATIO))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("white"))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, day)
    painter.end()
    left, top, right, bottom = _ink_box(pixmap)
    return right - left + 1, bottom - top + 1


def _previous_fit_width(day, width):
    pixmap = QPixmap(width, width)
    pixmap.fill(Qt.GlobalColor.transparent)
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(round(width * TRAY_GLYPH_TO_ICON_RATIO))
    font.setBold(True)
    while font.pixelSize() > 1:
        metrics = QFontMetrics(font)
        if max(metrics.horizontalAdvance(day), metrics.boundingRect(day).width()) <= (
                width - 2 * TRAY_GLYPH_INSET_PX):
            break
        font.setPixelSize(font.pixelSize() - 1)
    painter = QPainter(pixmap)
    painter.setFont(font)
    painter.setPen(QColor("white"))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, day)
    painter.end()
    left, _, right, _ = _ink_box(pixmap)
    return right - left + 1


@pytest.mark.parametrize("dpi", [96, 120])
@pytest.mark.parametrize("day", ["۱۲", "۲۳", "۳۰"])
def test_tray_day_retains_original_ink_height_without_clipping(qapp, monkeypatch, dpi, day):
    load_fonts()

    class Screen:
        def logicalDotsPerInch(self):
            return dpi

    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(Screen))
    pixmap = create_tray_pixmap(day, "#ffffff")
    left, top, right, bottom = _ink_box(pixmap)
    _, original_height = _original_size(day, pixmap.width())
    assert right - left + 1 >= _previous_fit_width(day, pixmap.width()) - 1
    assert abs((bottom - top + 1) - original_height) <= 1
    assert left >= 1
    assert right < pixmap.width() - 1
