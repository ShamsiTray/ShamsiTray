"""A numbered Gregorian month caption must render digits-first.

«08 - August» is painted by a combo whose base direction is RTL, so bidi
reorders the digits and the name to «August - 08» unless the caption opens with
a left-to-right mark. The checks read the laid-out glyph positions, so they
judge what the user sees rather than the string that was stored.
"""
import datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QTextLayout, QTextOption

from config import APP_CONFIG
from ui.widgets.calendar_switch import CALENDAR_GREGORIAN
from ui.widgets.event_input import GregorianDateSelectorRow
from ui.windows.converter_window import DateConverterWindow


def _label_font() -> QFont:
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(13)
    return font


def _glyph_columns(text: str, first_letter: str, font: QFont):
    """Where the digits and the name's first letter paint under an RTL base."""
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setTextDirection(Qt.LayoutDirection.RightToLeft)
    layout.setTextOption(option)
    layout.beginLayout()
    line = layout.createLine()
    layout.endLayout()

    digits, letters = [], []
    for run in line.glyphRuns():
        raw = run.rawFont()
        digit_glyphs = set()
        for digit in "0123456789":
            digit_glyphs.update(raw.glyphIndexesForString(digit))
        letter_glyphs = raw.glyphIndexesForString(first_letter)
        for index, glyph in enumerate(run.glyphIndexes()):
            x = run.positions()[index].x()
            if glyph in digit_glyphs:
                digits.append(x)
            elif glyph in letter_glyphs:
                letters.append(x)
    return digits, letters


def _assert_digits_first(text: str, name: str) -> None:
    digits, letters = _glyph_columns(text, name[0], _label_font())
    assert digits, text
    assert letters, text
    # Reading left to right, the number comes before the name.
    assert max(digits) < min(letters), text


def test_the_converter_renders_its_gregorian_months_digits_first(qtbot):
    window = DateConverterWindow()
    qtbot.addWidget(window)
    window.show()
    try:
        window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
        combo = window.month_combo
        assert combo.count() == len(APP_CONFIG.GREGORIAN_MONTHS)
        for index, name in enumerate(APP_CONFIG.GREGORIAN_MONTHS):
            text = combo.itemText(index)
            assert name in text, text
            _assert_digits_first(text, name)
    finally:
        window.close()


def test_the_gregorian_date_row_renders_its_months_digits_first(qtbot):
    row = GregorianDateSelectorRow(numbered_months=True)
    qtbot.addWidget(row)
    row.show()
    try:
        # The month items exist only from a refill on (the ctor fits none).
        row.set_date(datetime.date(2026, 8, 8))
        for index, name in enumerate(APP_CONFIG.GREGORIAN_MONTHS):
            text = row.month_combo.itemText(index)
            assert name in text, text
            _assert_digits_first(text, name)
    finally:
        row.close()


def test_the_check_notices_the_mark_is_missing():
    """The discriminating control: the same caption without the mark really
    does come out reversed, so the assertions above cannot pass by accident."""
    name = APP_CONFIG.GREGORIAN_MONTHS[7]
    digits, letters = _glyph_columns(f"08 - {name}", name[0], _label_font())
    assert digits and letters
    assert min(letters) < max(digits)


@pytest.mark.parametrize("index", [0, 7, 11])
def test_the_mark_is_one_leading_character(qtbot, index):
    """It must be the mark that fixes the order - not a reordered string."""
    window = DateConverterWindow()
    qtbot.addWidget(window)
    window.show()
    try:
        window.calendar_switch.set_calendar(CALENDAR_GREGORIAN)
        text = window.month_combo.itemText(index)
        assert text.startswith("\u200e")
        assert text.count("\u200e") == 1
        # The visible wording is unchanged: two digits, a dash, the name.
        assert text.lstrip("\u200e") == f"{index + 1:02d} - {APP_CONFIG.GREGORIAN_MONTHS[index]}"
    finally:
        window.close()
