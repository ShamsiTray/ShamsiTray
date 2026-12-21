"""Acknowledged reminder chips recede as a whole."""
import pytest
from PySide6.QtGui import QColor

from config import APP_CONFIG
from ui.windows.event_manager_window import EventRow
from utils.event_io import REMINDER_FIELD
from utils.ui_helpers import mix_colors, muted_ink


@pytest.mark.parametrize("theme", ["dark", "nord", "catppuccin_latte", "isfahan_ivory"])
@pytest.mark.parametrize("expired,acked", [(False, True), (True, False)])
def test_spent_reminder_chip_blends_toward_the_row(qtbot, expired, acked, theme):
    APP_CONFIG.set_theme(theme)
    palette = APP_CONFIG.get_current_palette()
    entry = {"text": "Doctor", "recurrence": "none",
             REMINDER_FIELD: {"days_before": 2, "time": "09:30"}}
    row = EventRow("1405-08-25", entry, expired, reminder_acked=acked)
    live = EventRow("1405-08-25", entry, False)
    qtbot.addWidget(row)
    qtbot.addWidget(live)
    row.show()
    live.show()
    base = palette["INPUT_BG_COLOR"]
    original_fill = mix_colors(base, palette["GREY_COLOR" if expired else "TEXT_COLOR"],
                               0.12 if expired else 0.07)
    expected_fill = mix_colors(base, original_fill, 0.55)
    expected_bell = mix_colors(base, muted_ink(palette, original_fill, minimum=3.0), 0.55)
    expected_text = mix_colors(base, muted_ink(palette, original_fill), 0.55)
    assert f"background-color: {expected_fill}" in row._reminder_chip.styleSheet()
    assert f"color: {expected_bell}" in row.bell_label.styleSheet()
    assert f"color: {expected_text}" in row.clock_label.styleSheet()
    assert f"color: {expected_text}" in row.lead_label.styleSheet()
    assert row._reminder_chip._divider_color == QColor(
        mix_colors(base, palette["GREY_COLOR"], 0.55))
    assert row._reminder_chip.sizeHint() == live._reminder_chip.sizeHint()
