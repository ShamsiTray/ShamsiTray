"""A wide tray day keeps the design height and only narrows a little.

Before this rule a pair wider than the canvas was squeezed with an
unbounded font stretch, which flattened «۲۳»; the uniform em shrink that
replaced it fitted the pair but made it read as a smaller day. The width
is what gives way now, and only by a nudge.
"""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontInfo, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from utils.asset_loader import load_fonts
from utils.date_utils import to_persian_digits
from utils.ui_helpers import (TRAY_GLYPH_INSET_PX, TRAY_GLYPH_TO_ICON_RATIO,
                              create_tray_pixmap)


def _ink_box(pixmap):
    image = pixmap.toImage()
    pixels = [(x, y) for y in range(image.height()) for x in range(image.width())
              if image.pixelColor(x, y).alpha()]
    xs, ys = zip(*pixels)
    return min(xs), min(ys), max(xs), max(ys)


def _natural_box(day, width, em):
    """The glyphs' own ink, painted 3x wide at ``em`` so nothing can clip."""
    pixmap = QPixmap(width * 3, width * 3)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(em)
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("white"))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, day)
    painter.end()
    left, top, right, bottom = _ink_box(pixmap)
    return right - left + 1, bottom - top + 1


def _require_font():
    load_fonts()
    if QFontInfo(QFont(APP_CONFIG.FONT_FAMILY)).family() != APP_CONFIG.FONT_FAMILY:
        pytest.skip("the bundled font is not available on this Qt platform")


def _screen(monkeypatch, dpi):
    class Screen:
        def logicalDotsPerInch(self):
            return dpi

    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(Screen))


@pytest.mark.parametrize("dpi", [96, 120])
def test_every_day_keeps_the_design_em_and_fits_the_slot(qapp, monkeypatch, dpi):
    """No calendar day is drawn smaller, and nothing runs past the margin.

    Height is the size the eye reads, so a day may only give up width.
    """
    _require_font()
    _screen(monkeypatch, dpi)

    pixmap = create_tray_pixmap("۳", "#ffffff")
    side = pixmap.width()
    em = round(side * TRAY_GLYPH_TO_ICON_RATIO)
    slot = side - 2 * TRAY_GLYPH_INSET_PX

    for day in range(1, 32):
        text = to_persian_digits(day)
        left, top, right, bottom = _ink_box(create_tray_pixmap(text, "#ffffff"))
        natural_width, natural_height = _natural_box(text, side, em)

        assert right - left + 1 <= slot, (day, "wider than the slot")
        assert left >= TRAY_GLYPH_INSET_PX, (day, "left edge")
        assert right < side - TRAY_GLYPH_INSET_PX, (day, "right edge")
        assert bottom - top + 1 == natural_height, (day, "drawn smaller")
        assert right - left + 1 <= natural_width, (day, "wider than the glyph")
        assert right - left + 1 >= natural_width * 0.9, (day, "squeezed flat")


@pytest.mark.parametrize("dpi", [96, 120])
def test_a_wide_day_gives_up_width_where_a_single_digit_keeps_its_own(qapp,
                                                                    monkeypatch,
                                                                    dpi):
    """«۲۳» is the same height as «۳»; only its width is nudged."""
    _require_font()
    _screen(monkeypatch, dpi)

    single = _ink_box(create_tray_pixmap("۳", "#ffffff"))
    pair = _ink_box(create_tray_pixmap("۲۳", "#ffffff"))
    narrow_pair = _ink_box(create_tray_pixmap("۳۰", "#ffffff"))

    for box in (pair, narrow_pair):
        assert box[3] - box[1] + 1 == single[3] - single[1] + 1

    side = create_tray_pixmap("۲۳", "#ffffff").width()
    natural_width, _ = _natural_box(
        "۲۳", side, round(side * TRAY_GLYPH_TO_ICON_RATIO))
    assert pair[2] - pair[0] + 1 < natural_width     # it really was fitted


@pytest.mark.parametrize("dpi", [96, 120])
def test_a_day_the_slot_already_holds_is_painted_untouched(qapp, monkeypatch, dpi):
    """A day that fits keeps the glyph's own shape, stroke for stroke."""
    _require_font()
    _screen(monkeypatch, dpi)

    side = create_tray_pixmap("۳", "#ffffff").width()
    em = round(side * TRAY_GLYPH_TO_ICON_RATIO)

    for day in ("۳", "۱۲", "۳۰"):
        left, top, right, bottom = _ink_box(create_tray_pixmap(day, "#ffffff"))
        assert (right - left + 1, bottom - top + 1) == _natural_box(day, side, em)


@pytest.mark.parametrize("dpi", [96, 120])
def test_a_string_the_nudge_cannot_hold_steps_the_em_down(qapp, monkeypatch, dpi):
    """The squeeze has a floor: past it the whole string is drawn smaller.

    No real day reaches this, which is the point - the slot is a promise,
    and the fallback honours it instead of clipping.
    """
    _require_font()
    _screen(monkeypatch, dpi)

    left, top, right, bottom = _ink_box(create_tray_pixmap("۲۳۲۳", "#ffffff"))
    side = create_tray_pixmap("۲۳۲۳", "#ffffff").width()
    single_height = _natural_box(
        "۳", side, round(side * TRAY_GLYPH_TO_ICON_RATIO))[1]

    assert right - left + 1 <= side - 2 * TRAY_GLYPH_INSET_PX
    assert bottom - top + 1 < single_height
