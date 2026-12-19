"""J1: the wide lead stepper keeps one x position across values.

The manager (wide) editor shows the stepper inline beside the chip row, so
the value chip's caption width used to shift the minus/box/plus triplet on
every step. The chip is pinned to the widest caption it can ever show while
it is the value chip; these tests step the real picker through 3..30 with
real mouse input and pin every button's x, at three device pixel ratios.
The compact editor's below-the-chips stepper never moved and must stay
that way.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import jdatetime
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui.windows.event_manager_window import EventManagerWindow

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "tests" / "stepper_scale_probe.py"
SCALES = ("1.25", "1.5625", "1.875")


def _run_probe(scale: str) -> list:
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["QT_SCALE_FACTOR"] = scale
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run([sys.executable, str(PROBE)], cwd=ROOT, env=env,
                               capture_output=True, encoding="utf-8",
                               errors="replace", timeout=240)
    assert completed.returncode == 0, completed.stderr[-4000:]
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith("PROBE_JSON:"):
            return json.loads(line.removeprefix("PROBE_JSON:"))
    raise AssertionError("probe printed no PROBE_JSON line: "
                         + completed.stdout[-2000:])


def _assert_one_position(shape: dict) -> None:
    rows = shape["rows"]
    assert [row["value"] for row in rows] == list(range(3, 31))
    assert all(row["stepper_open"] for row in rows)
    for key in ("minus", "box", "plus", "stepper"):
        positions = {row[key][0] for row in rows}
        assert len(positions) == 1, (
            f"dpr {shape['dpr']}: {key} x moved across 3..30: "
            f"{[(row['value'], row[key][0]) for row in rows]}")
    for row in rows:
        assert row["chip_fits"], (
            f"dpr {shape['dpr']}: {row['caption']!r} is clipped: "
            f"{row['chip_needed']}px of ink in {row['chip'][2]}px")


@pytest.mark.parametrize("scale", SCALES)
def test_the_wide_stepper_keeps_one_position_at_every_scale(scale):
    shapes = _run_probe(scale)
    wide, compact = shapes
    assert wide["compact"] is False and compact["compact"] is True
    assert wide["dpr"] == compact["dpr"] == float(scale)
    _assert_one_position(wide)
    _assert_one_position(compact)


def test_the_manager_editor_keeps_one_stepper_position(tray, qtbot):
    """The same pin over the real manager window at the native scale."""
    window = EventManagerWindow(tray)
    qtbot.addWidget(window)
    window.show()
    window._on_add_requested()
    editor = window.event_input_widget
    editor.date_row.set_date(jdatetime.date.today() + jdatetime.timedelta(days=40))
    QApplication.processEvents()
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    picker = editor.lead_picker
    QTest.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QTest.mouseClick(picker._value_edit, Qt.MouseButton.LeftButton)
    QTest.keyClicks(picker._value_edit, "3")
    QTest.keyClick(picker._value_edit, Qt.Key.Key_Return)
    QApplication.processEvents()

    def spot() -> tuple:
        origin = QPoint(0, 0)
        return tuple(
            widget.mapTo(picker, origin).x()
            for widget in (picker._minus_button, picker._value_edit,
                           picker._plus_button))

    spots = {}
    for value in range(3, 31):
        QApplication.processEvents()
        assert picker.value() == value
        spots[value] = spot()
        chip = picker._custom_chip
        needed = chip.fontMetrics().horizontalAdvance(chip.text())
        assert needed + 2 * picker._chip_padding + 2 <= chip.width(), \
            chip.text()
        if value != 30:
            QTest.mouseClick(picker._plus_button, Qt.MouseButton.LeftButton)
    assert len(set(spots.values())) == 1, spots
