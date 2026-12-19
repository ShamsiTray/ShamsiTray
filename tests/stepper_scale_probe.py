"""Measure the open lead stepper across values 3..30.

Run as a subprocess by ``test_stepper_geometry.py`` under each
``QT_SCALE_FACTOR``; prints one ``PROBE_JSON:`` line carrying every value's
chip caption/width plus the picker-relative x of the minus button, value box
and plus button, for the wide (manager) editor. The compact editor's stepper
is measured too, as the unchanged shape's guard.
"""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import jdatetime  # noqa: E402 - platform env first
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from config import APP_CONFIG  # noqa: E402
from ui.widgets.event_input import EventInputWidget  # noqa: E402
from utils.asset_loader import load_fonts  # noqa: E402


def _geometry(widget, origin):
    top_left = widget.mapTo(origin, widget.rect().topLeft())
    return top_left.x(), top_left.y(), widget.width(), widget.height()


def _open_and_measure(editor, app, compact):
    app.processEvents()
    picker = editor.lead_picker
    QTest.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    app.processEvents()
    QTest.mouseClick(picker._value_edit, Qt.MouseButton.LeftButton)
    QTest.keyClicks(picker._value_edit, "3")
    QTest.keyClick(picker._value_edit, Qt.Key.Key_Return)
    app.processEvents()

    rows = []
    for value in range(3, 31):
        app.processEvents()
        picker.layout().activate()
        chip = picker._custom_chip
        caption = chip.text()
        rows.append({
            "value": picker.value(),
            "caption": caption,
            "chip": _geometry(chip, picker),
            "chip_needed": chip.fontMetrics().horizontalAdvance(caption),
            "chip_fits": (chip.fontMetrics().horizontalAdvance(caption)
                          + 2 * picker._chip_padding + 2 <= chip.width()),
            "minus": _geometry(picker._minus_button, picker),
            "box": _geometry(picker._value_edit, picker),
            "plus": _geometry(picker._plus_button, picker),
            "stepper": _geometry(picker._stepper, picker),
            "stepper_open": picker._stepper_open,
            "picker_width": picker.width(),
        })
        if value != 30:
            QTest.mouseClick(picker._plus_button, Qt.MouseButton.LeftButton)
            app.processEvents()
    return {
        "compact": compact,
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
    wide_result = _open_and_measure(wide, app, compact=False)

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
    compact_result = _open_and_measure(compact, app, compact=True)

    print("PROBE_JSON:" + json.dumps([wide_result, compact_result],
                                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
