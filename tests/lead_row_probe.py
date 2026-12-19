"""Measure the lead chip row across values 0..30, in both editor shapes.

Run as a subprocess by ``test_event_input.py`` under each ``QT_SCALE_FACTOR``;
prints one ``PROBE_JSON:`` line carrying, per value, every visible chip's
caption, which chip is lit, the row's one-line verdict and the padding the
fit chose. The compact editor is sized to the calendar card's real width, so
the row is measured where it is tightest.
"""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import jdatetime  # noqa: E402 - platform env first
from PySide6.QtWidgets import QApplication  # noqa: E402

from config import APP_CONFIG  # noqa: E402
from ui.widgets.event_input import EventInputWidget  # noqa: E402
from utils.asset_loader import load_fonts  # noqa: E402


def _row(picker) -> dict:
    chips = [chip for chip in picker._chips.values() if chip.isVisibleTo(picker)]
    custom_visible = picker._custom_chip.isVisibleTo(picker)
    lit = []
    if picker._custom_chip.isChecked():
        lit.append(picker._custom_chip.text())
    lit += [chip.text() for chip in chips if chip.isChecked()]
    captions = [chip.text() for chip in chips] + (
        [picker._custom_chip.text()] if custom_visible else [])
    widths = [chip.width() for chip in chips] + (
        [picker._custom_chip.width()] if custom_visible else [])
    gaps = picker._chips_flow.spacing() * max(0, len(widths) - 1)
    needed = [chip.fontMetrics().horizontalAdvance(chip.text())
              for chip in chips]
    if custom_visible:
        needed.append(picker._custom_chip.fontMetrics().horizontalAdvance(
            picker._custom_chip.text()))
    padding = picker._chip_padding
    return {
        "value": picker.value(),
        "captions": captions,
        "lit": lit,
        "custom_text": picker._custom_chip.text(),
        "custom_visible": custom_visible,
        "preset_visible": {chip.days: chip.isVisibleTo(picker)
                           for chip in picker._chips.values()},
        "padding": padding,
        "row_width": sum(widths) + gaps,
        "picker_width": picker.width(),
        "chips_host_height": picker._chips_host.height(),
        "chip_height": picker.CHIP_HEIGHT_PX,
        "clipped": [caption for caption, ink in zip(captions, needed)
                    if ink + 2 * padding + 2 > dict(zip(captions, widths))[caption]],
        "stepper_open": picker._stepper_open,
    }


def _walk(editor, app) -> dict:
    app.processEvents()
    picker = editor.lead_picker
    rows = []
    for value in range(0, 31):
        picker.set_value(value)
        app.processEvents()
        # The host re-fits the card after every shape change
        # (``reminder_shape_changed`` -> ``_fit_event_editor``): the editor
        # grows for the open stepper instead of scrolling under these rows.
        editor.resize(editor.width(), editor.fitted_height(editor.width()))
        app.processEvents()
        picker.layout().activate()
        app.processEvents()
        rows.append(_row(picker))
    return {
        "dpr": editor.devicePixelRatioF(),
        "editor_width": editor.width(),
        "picker_width": picker.width(),
        "rows": rows,
    }


def main() -> int:
    app = QApplication([])
    load_fonts()
    APP_CONFIG.set_theme("dark")
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=40)

    wide = EventInputWidget(reminder_single_line=True)
    wide.resize(520, 620)
    wide.show()
    app.processEvents()
    wide.set_data("probe", "none", False, reminder=None, anchor=anchor)
    wide.reminder_checkbox.setChecked(True)
    app.processEvents()
    wide.resize(520, wide.fitted_height(520))
    app.processEvents()
    wide_result = _walk(wide, app)
    wide_result["shape"] = "wide"

    compact = EventInputWidget()
    compact.resize(APP_CONFIG.CALENDAR_WIDTH - 40, 620)
    compact.show()
    app.processEvents()
    compact.set_data("probe", "none", False, reminder=None, anchor=anchor)
    compact.reminder_checkbox.setChecked(True)
    compact._open_reminder_page()
    app.processEvents()
    compact.resize(APP_CONFIG.CALENDAR_WIDTH - 40,
                   compact.fitted_height(APP_CONFIG.CALENDAR_WIDTH - 40))
    app.processEvents()
    compact_result = _walk(compact, app)
    compact_result["shape"] = "compact"

    print("PROBE_JSON:" + json.dumps([wide_result, compact_result],
                                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
