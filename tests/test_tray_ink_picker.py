"""Tests for the tray-ink picker: which colour the tray's day number wears.

The picker is the one gallery choice whose result is the tray button itself,
so the tests below pin three things apart: WHAT each answer paints (the
resolver's rules), HOW the five answers are laid out and walked (one line,
reading from the right edge, the custom strip reserve), and that the pick is
reported rather than stored - the gallery's host owns the settings.
"""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from ui.widgets import tray_ink_picker as picker_module
from ui.widgets.tray_ink_picker import (CAUTION_RATIO, CUSTOM_SWATCHES,
                                        PICKER_HEIGHT, TRAY_INK_OPTIONS,
                                        TrayInkPicker)
from utils.ui_helpers import (NOMINAL_TASKBAR_DARK_GROUND,
                              NOMINAL_TASKBAR_LIGHT_GROUND, contrast_ratio,
                              tray_ink)


@pytest.fixture(autouse=True)
def restore_theme():
    """The glow of a previewed palette must not reach the next test."""
    yield
    APP_CONFIG.set_theme(APP_CONFIG.Theme.DARK)


#: The picker normalizes a stored ink to ``#rrggbb``; the config constant is
#: the same colour in its own spelling.
DEFAULT_CUSTOM = QColor(APP_CONFIG.TRAY_INK_CUSTOM_DEFAULT).name()


def _picker(qtbot, **kwargs) -> TrayInkPicker:
    picker = TrayInkPicker(**kwargs)
    picker.resize(305, PICKER_HEIGHT)
    qtbot.addWidget(picker)
    picker.show()
    QApplication.setActiveWindow(picker)
    return picker


def _record(picker):
    picks = []
    picker.ink_changed.connect(lambda choice, custom: picks.append((choice, custom)))
    return picks


# --- the five answers --------------------------------------------------------

def test_the_five_answers_read_from_the_right_edge(qtbot):
    """Reading order runs from the reading edge inwards: «خودکار» is the
    rightmost tile and «دلخواه» the leftmost, so the row reads the way the
    rest of the window does."""
    picker = _picker(qtbot)
    tiles = picker.sheet.tiles
    assert [tile.choice for tile in tiles] == [c for c, _ in TRAY_INK_OPTIONS]
    assert [tile.text() for tile in tiles] == [c for _, c in TRAY_INK_OPTIONS]
    positions = [tile.x() for tile in tiles]
    assert positions == sorted(positions, reverse=True)
    assert tiles[0].geometry().right() == max(t.geometry().right() for t in tiles)


def test_the_tiles_are_one_exclusive_group(qtbot):
    picker = _picker(qtbot)
    assert [tile.isChecked() for tile in picker.sheet.tiles] == [
        True, False, False, False, False], "«خودکار» is the default pick"
    picker._pick("white")
    assert [tile.isChecked() for tile in picker.sheet.tiles] == [
        False, False, True, False, False]


def test_a_pick_reports_the_choice_and_the_custom_ink(qtbot):
    picker = _picker(qtbot)
    picks = _record(picker)
    QTest.mouseClick(picker.tile("black"), Qt.MouseButton.LeftButton)
    assert picks == [("black", DEFAULT_CUSTOM)]


def test_set_ink_is_a_reshow_not_a_pick(qtbot):
    """Re-showing the window must not report the stored value as a new pick -
    that would repaint the tray and rewrite the settings on every open."""
    picker = _picker(qtbot)
    picks = _record(picker)
    picker.set_ink("white", "#123456")
    assert picks == []
    assert picker.ink() == ("white", "#123456")
    assert picker.tile("white").isChecked()


def test_an_unknown_stored_choice_reads_as_the_default(qtbot):
    picker = _picker(qtbot, choice="purple", custom="not-a-colour")
    assert picker.ink() == ("auto", DEFAULT_CUSTOM)
    assert picker.tile("auto").isChecked()


# --- the custom strip --------------------------------------------------------

def test_the_swatch_strip_appears_only_for_the_custom_ink(qtbot):
    """The strip's row is RESERVED while hidden: the picker's height is one
    constant, so choosing «دلخواه» never moves «اعمال» out from under the
    cursor that just clicked it."""
    picker = _picker(qtbot)
    assert not picker.swatches.isVisible()
    assert picker.height() == PICKER_HEIGHT

    picker._pick("custom")
    assert picker.swatches.isVisible()
    assert picker.height() == PICKER_HEIGHT

    picker._pick("auto")
    assert not picker.swatches.isVisible()
    assert picker.height() == PICKER_HEIGHT


def test_the_strip_reads_from_the_right_edge_and_ends_on_the_dialog(qtbot):
    picker = _picker(qtbot)
    picker._pick("custom")
    rects = picker.swatches.cell_rects()
    assert len(rects) == len(CUSTOM_SWATCHES) + 1, "the last cell is the dialog"
    lefts = [rect.left() for rect in rects]
    assert lefts == sorted(lefts, reverse=True)
    assert rects[0].right() <= picker.swatches.width()
    assert rects[-1].left() >= 0, "the whole row fits the column"


def test_a_swatch_pick_names_delkhah_and_takes_that_ink(qtbot):
    picker = _picker(qtbot)
    picker._pick("custom")
    picks = _record(picker)
    swatch = picker.swatches.cell_rects()[2]
    QTest.mouseClick(picker.swatches, Qt.MouseButton.LeftButton,
                     pos=swatch.center().toPoint())
    assert picks == [("custom", CUSTOM_SWATCHES[2])]
    assert picker.custom() == CUSTOM_SWATCHES[2]


def test_the_strip_walks_with_its_layout(qtbot):
    """Cell 0 sits at the right edge, so Left walks outwards-to-the-left -
    the same direction the tiles row walks."""
    picker = _picker(qtbot)
    picker._pick("custom")
    strip = picker.swatches
    strip.setFocus(Qt.FocusReason.TabFocusReason)
    assert strip._cursor == CUSTOM_SWATCHES.index(picker.custom()), (
        "a keyboard arrival lands on the ink in use")
    start = strip._cursor
    QTest.keyClick(strip, Qt.Key.Key_Left)
    assert strip._cursor == start + 1
    QTest.keyClick(strip, Qt.Key.Key_Right)
    assert strip._cursor == start
    QTest.keyClick(strip, Qt.Key.Key_Up)
    assert QApplication.focusWidget() is picker.tile("custom"), (
        "Up climbs back to the row that opened the strip")


def test_space_picks_the_cell_under_the_cursor(qtbot):
    picker = _picker(qtbot)
    picker._pick("custom")
    strip = picker.swatches
    strip.setFocus(Qt.FocusReason.TabFocusReason)
    strip._cursor = 0
    picks = _record(picker)
    QTest.keyClick(strip, Qt.Key.Key_Space)
    assert picks == [("custom", CUSTOM_SWATCHES[0])]


def test_the_system_dialog_reaches_an_ink_the_row_does_not_carry(qtbot, monkeypatch):
    picker = _picker(qtbot)
    picker._pick("custom")
    picks = _record(picker)
    monkeypatch.setattr(picker_module.QColorDialog, "getColor",
                        staticmethod(lambda *a, **k: QColor("#123456")))
    picker._ask_custom_colour()
    assert picker.custom() == "#123456"
    assert picker.ink()[0] == "custom"
    assert picks == [("custom", "#123456")]

    # A dismissed dialog is no pick at all.
    monkeypatch.setattr(picker_module.QColorDialog, "getColor",
                        staticmethod(lambda *a, **k: QColor()))
    picker._ask_custom_colour()
    assert picks == [("custom", "#123456")], "a dismissed dialog changes nothing"


# --- the tiles move as one line ---------------------------------------------

def test_the_tiles_are_one_line_for_the_arrows(qtbot):
    """Left/Right walk the row and hold at its ends: below is «اعمال», a
    separate decision the Tab walk reaches, and above is no control at all."""
    picker = _picker(qtbot)
    leftmost = picker.sheet.tiles[-1]      # «دلخواه», the visual left end
    leftmost.setFocus(Qt.FocusReason.TabFocusReason)

    QTest.keyClick(leftmost, Qt.Key.Key_Left)
    assert QApplication.focusWidget() is leftmost, "the row's end holds"

    QTest.keyClick(leftmost, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is picker.sheet.tiles[-2]

    picker.sheet.tiles[-2].setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(picker.sheet.tiles[-2], Qt.Key.Key_Up)
    assert QApplication.focusWidget() is picker.sheet.tiles[-2], "no line above"
    QTest.keyClick(picker.sheet.tiles[-2], Qt.Key.Key_Down)
    assert QApplication.focusWidget() is picker.sheet.tiles[-2], "no line below"
    QTest.keyClick(picker.sheet.tiles[-2], Qt.Key.Key_Left)
    assert QApplication.focusWidget() is leftmost, "Left keeps walking outwards"


def test_the_tab_chain_runs_the_row_then_the_strip(qtbot):
    picker = _picker(qtbot)
    assert picker.tab_chain() == [*picker.sheet.tiles, picker.swatches]


# --- the caution line --------------------------------------------------------

def test_the_caution_speaks_only_for_a_faint_named_ink(qtbot):
    """The two derived inks are floored, so they never warn; a named one is
    painted exactly and the header says when it nearly vanishes."""
    picker = _picker(qtbot, taskbar_light=True)
    assert not picker.caution.isVisible(), "«خودکار» is floored to read"

    picker._pick("white")       # white on the light strip: ~1.1:1
    assert picker.caution.isVisible()

    picker._pick("black")
    assert not picker.caution.isVisible()

    picker._pick("custom")
    picker._pick_custom("#f3f3f3")
    assert picker.caution.isVisible()
    picker._pick_custom("#1a1a1a")
    assert not picker.caution.isVisible()


def test_the_caution_names_the_strip_it_judged(qtbot):
    picker = _picker(qtbot, taskbar_light=False)
    picker._pick("black")       # black on the dark strip
    assert picker.caution.isVisible()
    assert contrast_ratio(QColor(picker.ink_hex()), QColor(picker._ground())) < CAUTION_RATIO


# --- the resolver itself -----------------------------------------------------

def test_a_named_ink_is_never_nudged():
    palette = APP_CONFIG.DARK_PALETTE
    dark, light = NOMINAL_TASKBAR_DARK_GROUND, NOMINAL_TASKBAR_LIGHT_GROUND
    assert tray_ink("white", palette, light).lower() == "#ffffff"
    assert tray_ink("black", palette, light) == "#000000"
    assert tray_ink("white", palette, dark).lower() == "#ffffff"
    assert tray_ink("custom", palette, dark, "#FF00AA") == "#ff00aa"
    # A custom ink that is not a colour falls back to the default one.
    assert tray_ink("custom", palette, dark, "junk") == "#ffb300"


def test_the_derived_inks_clear_the_strip_on_every_pack():
    """«خودکار» answers the strip's polarity and «تم» wears the accent; both
    are DERIVED, so both are floored until they read - a light pack's accent
    on a light strip would otherwise be pastel-on-pastel."""
    grounds = (NOMINAL_TASKBAR_DARK_GROUND, NOMINAL_TASKBAR_LIGHT_GROUND)
    palettes = [APP_CONFIG.DARK_PALETTE,
                APP_CONFIG.EXTRA_THEMES["catppuccin_latte"],
                APP_CONFIG.EXTRA_THEMES["nord"]]
    for palette in palettes:
        for ground in grounds:
            for choice in ("auto", "theme"):
                ink = tray_ink(choice, palette, ground)
                assert contrast_ratio(QColor(ink), QColor(ground)) >= 4.5, (
                    f"{choice} on {ground} in {palette['ACCENT_COLOR']}")


def test_the_auto_ink_follows_the_strip_not_a_choice():
    palette = APP_CONFIG.DARK_PALETTE
    assert (tray_ink("auto", palette, NOMINAL_TASKBAR_DARK_GROUND).lower()
            == APP_CONFIG.TRAY_ICON_DARK_COLOR.lower())
    assert (tray_ink("auto", palette, NOMINAL_TASKBAR_LIGHT_GROUND).lower()
            == APP_CONFIG.TRAY_ICON_LIGHT_COLOR.lower())
    # Anything the registry does not know reads as «خودکار».
    assert (tray_ink("bogus", palette, NOMINAL_TASKBAR_DARK_GROUND)
            == tray_ink("auto", palette, NOMINAL_TASKBAR_DARK_GROUND))
