"""The muted grey clears its floor on the ground it actually prints on.

Every pack ships ONE quiet grey, tuned for some other ground. The surfaces
that read it as ink - a day counter, an expired date,
a section heading, a card row's date - print it on fills the pack never
judged it against, and the measured ratio fell as low as 1.63:1. The floor
is applied where the ink is CHOSEN (``muted_ink``), and measured here off the
painted pixels wherever a widget owns the ink alone. Spent reminder chips
deliberately fade below that floor after choosing their source ink.
"""
import datetime

import jdatetime
import pytest

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from config import APP_CONFIG, THEMES
from core import reminder_engine as engine
from ui.widgets.reminder_card import ReminderCard, ReminderRow
from ui.widgets.reminder_controls import (LeadChipPicker, ReminderPanel,
                                          reminder_span_color)
from ui.windows.event_manager_window import SPENT_REMINDER_OPACITY, EventRow
from utils.event_io import REMINDER_FIELD
from utils.ui_helpers import (MUTED_MIN_CONTRAST, contrast_ratio, mix_colors,
                              muted_ink)

REMINDER = {"days_before": 2, "time": "09:30"}

# The packs the measurement swept: a dark, a light, a warm and a
# high-contrast one each, so a floor that only suits the stock dark theme
# fails here.
THEME_KEYS = ["dark", "nord", "isfahan_ivory", "paper_mono",
              "burgundy_and_blue", "catppuccin_latte", "dracula",
              "melange_light"]


def _ink_contrast(label, ground_hex) -> float:
    """The label's own ink against ``ground_hex``, read off a grab.

    The labels paint their own ink on a transparent background, so the grab
    hands back the glyph pixels alone; antialiasing only ever blends toward
    the ground, so the 90th percentile of the opaque pixels' contrast is the
    glyph core rather than its fringe."""
    ground = QColor(ground_hex)
    image = label.grab().toImage()
    values = []
    for x in range(image.width()):
        for y in range(image.height()):
            color = image.pixelColor(x, y)
            if color.alpha() > 200:
                values.append(contrast_ratio(color, ground))
    assert values, "the label painted nothing to measure"
    values.sort()
    return values[int(len(values) * 0.9)]


def _use_theme(key) -> dict:
    APP_CONFIG.set_theme(key)
    QApplication.processEvents()
    return APP_CONFIG.get_current_palette()


def test_the_muted_ink_clears_its_floor_on_both_pack_grounds():
    """Every registered pack: the quiet grey lifted to 4.5:1 on the card's own
    fill and on the field fill - the two grounds a muted label prints on."""
    for key in THEMES:
        palette = THEMES[key]
        for ground in ("BACKGROUND_COLOR", "INPUT_BG_COLOR"):
            ink = muted_ink(palette, palette[ground])
            assert contrast_ratio(QColor(ink), QColor(palette[ground])) >= \
                MUTED_MIN_CONTRAST, (key, ground, ink)


def test_a_grey_that_already_clears_its_floor_is_left_alone():
    """The floor is a floor, never a repaint: an ink that already reads keeps
    the exact colour it was designed with, and a failing one is lifted - both
    on synthetic grounds, so the pin does not depend on which pack happens to
    ship a readable grey."""
    readable = {"GREY_COLOR": "#f0f0f0", "BACKGROUND_COLOR": "#101010"}
    assert muted_ink(readable, readable["BACKGROUND_COLOR"]) == "#f0f0f0"
    failing = {"GREY_COLOR": "#3a3a3a", "BACKGROUND_COLOR": "#101010"}
    lifted = muted_ink(failing, failing["BACKGROUND_COLOR"])
    assert lifted != failing["GREY_COLOR"]
    assert contrast_ratio(QColor(lifted), QColor("#101010")) >= 4.5
    # An explicit base rides the same walk.
    assert muted_ink(readable, readable["BACKGROUND_COLOR"],
                     base="#202020") != "#f0f0f0"


def test_the_reminder_span_line_reads_through_the_shared_floor():
    """One floor, one owner: the «هر روز از … تا …» span line is the muted
    ink, not a second hand-rolled walk."""
    for key in THEME_KEYS:
        palette = THEMES[key]
        assert reminder_span_color(palette) == muted_ink(
            palette, palette["BACKGROUND_COLOR"])


@pytest.mark.parametrize("key", ["dark", "nord", "isfahan_ivory"])
def test_the_manager_day_counter_reads_on_its_row(key):
    """The muted day counter is a pure single-ink label: measured off the
    painted pixels, it clears 4.5:1 on the row's own fill."""
    palette = _use_theme(key)
    row = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none"},
                   False)
    try:
        row.show()
        QApplication.processEvents()
        assert _ink_contrast(row.countdown_label,
                             palette["INPUT_BG_COLOR"]) >= MUTED_MIN_CONTRAST
    finally:
        row.close()
        row.deleteLater()
        QApplication.processEvents()


@pytest.mark.parametrize("key", ["dark", "nord", "catppuccin_latte"])
def test_a_spent_reminder_chip_paints_the_chosen_fade(key):
    """Spent chips fade as a whole; their final contrast is intentionally lower."""
    palette = _use_theme(key)
    expired = EventRow("1404-01-05", {"text": "Doctor", "recurrence": "none",
                                      REMINDER_FIELD: dict(REMINDER)}, True)
    acked = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none",
                                    REMINDER_FIELD: dict(REMINDER)}, False,
                     reminder_acked=True)
    try:
        for row in (expired, acked):
            row.show()
        QApplication.processEvents()
        expired_wash = mix_colors(palette["INPUT_BG_COLOR"],
                                  palette["GREY_COLOR"], 0.12)
        acked_lift = mix_colors(palette["INPUT_BG_COLOR"],
                                palette["TEXT_COLOR"], 0.07)
        row_fill = palette["INPUT_BG_COLOR"]
        for row, source_fill in ((expired, expired_wash), (acked, acked_lift)):
            fill = mix_colors(row_fill, source_fill, SPENT_REMINDER_OPACITY)
            for label, minimum in ((row.clock_label, 4.5),
                                   (row.lead_label, 4.5),
                                   (row.bell_label, 3.0)):
                source = muted_ink(palette, source_fill, minimum=minimum)
                ink = mix_colors(row_fill, source, SPENT_REMINDER_OPACITY)
                expected = contrast_ratio(QColor(ink), QColor(fill))
                assert _ink_contrast(label, fill) == pytest.approx(expected, abs=0.3)
    finally:
        for row in (expired, acked):
            row.close()
            row.deleteLater()
        QApplication.processEvents()


@pytest.mark.parametrize("key", ["dark", "nord", "catppuccin_latte"])
def test_the_panel_headings_read_on_the_card(key, qtbot):
    """«چند روز قبل؟» and «چه ساعتی؟» are the picker's section names, printed
    on the card's own fill: they clear the normal-text floor. The light pack
    is the other direction of the walk - the grey darkens rather than
    brightens there."""
    palette = _use_theme(key)
    host = QWidget()
    qtbot.addWidget(host)
    panel = ReminderPanel(wide=False, parent=host)
    panel.move(0, 0)
    host.resize(320, 420)
    host.show()
    try:
        panel.refresh_styles()
        QApplication.processEvents()
        for heading in (panel.lead_heading, panel.time_heading):
            assert _ink_contrast(
                heading, palette["BACKGROUND_COLOR"]) >= MUTED_MIN_CONTRAST
    finally:
        host.close()


@pytest.mark.parametrize("key", ["dark", "nord", "isfahan_ivory"])
def test_the_stepper_word_reads_on_the_card(key, qtbot):
    """The «روز قبل» word beside the value box is the same muted ink on the
    card's own fill: the stepper is opened by a real pick on «…», and the
    word is measured off its painted glyphs."""
    palette = _use_theme(key)
    host = QWidget()
    qtbot.addWidget(host)
    picker = LeadChipPicker()
    picker.setParent(host)
    host.resize(320, 240)
    host.show()
    try:
        QTest.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert picker._stepper.isVisibleTo(picker)
        assert _ink_contrast(picker._lead_word_label,
                             palette["BACKGROUND_COLOR"]) >= MUTED_MIN_CONTRAST
    finally:
        host.close()


def test_the_expired_date_carries_the_floored_grey():
    """An expired manager row's date is a rich-text span, so its verdict is
    read off the markup the row hands the label."""
    palette = _use_theme("nord")
    expected = muted_ink(palette, palette["INPUT_BG_COLOR"])
    assert palette["GREY_COLOR"] != expected
    row = EventRow("1404-01-05", {"text": "Doctor", "recurrence": "none",
                                  REMINDER_FIELD: dict(REMINDER)}, True)
    try:
        assert expected in row.date_label.text()
    finally:
        row.deleteLater()
        QApplication.processEvents()


def test_the_card_row_date_reads_through_the_floor(qtbot):
    """The reminder card's own occurrence date is the same muted span on the
    row's fill - the other surface whose date goes quiet."""
    palette = _use_theme("nord")
    expected = muted_ink(palette, palette["INPUT_BG_COLOR"])
    assert palette["GREY_COLOR"] != expected
    now = datetime.datetime(2026, 11, 20, 12, 0)
    occurrence = jdatetime.date(1405, 8, 29)
    due = engine.DueReminder(
        key="1405-08-29", occurrence=occurrence, text="Doctor",
        fire_at=datetime.datetime(2026, 11, 20, 9, 30),
        ack_id=engine.ack_id("1405-08-29", occurrence, REMINDER),
        days_remaining=2)
    row = ReminderRow(engine.collapse_due([due])[0], now)
    qtbot.addWidget(row)
    try:
        assert expected in row.meta_label.text()
    finally:
        row.deleteLater()
        QApplication.processEvents()


def test_the_card_re_inks_its_rows_when_the_pack_changes(qtbot):
    """A live card's rows are re-themed by ``update_styles``, so the floor is
    re-applied on a pack switch rather than only at construction."""
    card = ReminderCard()
    qtbot.addWidget(card)
    now = datetime.datetime(2026, 11, 20, 12, 0)
    occurrence = jdatetime.date(1405, 8, 29)
    due = engine.DueReminder(
        key="1405-08-29", occurrence=occurrence, text="Doctor",
        fire_at=datetime.datetime(2026, 11, 20, 9, 30),
        ack_id=engine.ack_id("1405-08-29", occurrence, REMINDER),
        days_remaining=2)
    card.reconcile([engine.collapse_due([due])[0]], now)
    palette = _use_theme("nord")
    expected = muted_ink(palette, palette["INPUT_BG_COLOR"])
    card.update_styles()
    assert expected in card._rows[0].meta_label.text()
