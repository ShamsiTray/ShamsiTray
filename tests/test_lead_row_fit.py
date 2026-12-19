"""K3: the lead chip row keeps every preset chip on one line.

The probes walk the whole lead range 0..30 in both editor shapes and report,
for every value, each visible chip's caption, which chip is lit, the row's
one-line verdict and the padding the fit chose. The row is measured at the
tightest honest width (the compact card's real width) and at three fractional
device-pixel ratios, where the chips' own caption widths move.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import jdatetime
import pytest
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from ui.widgets.event_input import EventInputWidget
from ui.widgets.reminder_controls import (CUSTOM_LEAD_CAPTION,
                                          lead_days_caption,
                                          reminder_lead_short_label)
from tests.lead_row_probe import _walk

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "tests" / "lead_row_probe.py"
SCALES = ("1.25", "1.5625", "1.875")
PRESETS = (0, 1, 7)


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


def _assert_value(shape: str, dpr: float, row: dict, padding: int) -> None:
    value = row["value"]
    where = f"{shape} dpr {dpr}, lead {value}"
    # Three preset chips and the custom chip, always - width never hides one.
    visible = {int(days): shown
               for days, shown in row["preset_visible"].items()}
    assert visible == {days: True for days in PRESETS}, where
    assert row["custom_visible"] is True, where
    assert row["captions"] == [reminder_lead_short_label(days)
                               for days in PRESETS] + [
        lead_days_caption(value) if value not in PRESETS
        else CUSTOM_LEAD_CAPTION], where
    # Exactly one chip is lit, and it is the one that owns the value.
    expected_lit = (reminder_lead_short_label(value) if value in PRESETS
                    else lead_days_caption(value))
    assert row["lit"] == [expected_lit], where
    # One line: the row fits its picker, the chips' height is the constant,
    # the padding never moved on a step, and no caption is clipped.
    assert row["row_width"] <= row["picker_width"], (
        where, row["row_width"], row["picker_width"])
    assert row["chips_host_height"] == row["chip_height"], where
    assert row["padding"] == padding, where
    assert not row["clipped"], (where, row["clipped"])
    assert row["stepper_open"] is (value not in PRESETS), where


def _assert_shape(shape: dict) -> None:
    rows = shape["rows"]
    assert [row["value"] for row in rows] == list(range(0, 31))
    padding = rows[0]["padding"]
    print(f"\n{shape['shape']} @ dpr {shape['dpr']}, picker "
          f"{shape['picker_width']}px, chip padding {padding}px")
    for row in rows:
        print(f"  {row['value']:2d}: {' | '.join(row['captions'])}"
              f"  <- {row['lit'][0]}")
        _assert_value(shape["shape"], shape["dpr"], row, padding)


@pytest.mark.parametrize("scale", SCALES)
def test_the_lead_row_holds_every_preset_at_every_scale(scale):
    shapes = _run_probe(scale)
    wide, compact = shapes
    assert wide["shape"] == "wide" and compact["shape"] == "compact"
    assert wide["dpr"] == compact["dpr"] == float(scale)
    _assert_shape(wide)
    _assert_shape(compact)


def _build(qtbot, *, wide: bool):
    editor = EventInputWidget(reminder_single_line=wide)
    qtbot.addWidget(editor)
    if wide:
        editor.resize(520, 620)
    else:
        editor.resize(APP_CONFIG.CALENDAR_WIDTH - 40, 620)
    editor.show()
    QApplication.processEvents()
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=40)
    editor.set_data("probe", "none", False, reminder=None, anchor=anchor)
    editor.reminder_checkbox.setChecked(True)
    if not wide:
        editor._open_reminder_page()
    QApplication.processEvents()
    width = editor.width()
    editor.resize(width, editor.fitted_height(width))
    QApplication.processEvents()
    return editor


@pytest.mark.parametrize("wide", [False, True], ids=["compact", "wide"])
def test_the_lead_row_holds_every_preset_in_the_real_editors(qtbot, wide):
    """The same walk over the live editors at the native scale."""
    editor = _build(qtbot, wide=wide)
    shape = _walk(editor, QApplication)
    shape["shape"] = "wide" if wide else "compact"
    _assert_shape(shape)
    # 28 and 30 are the widest days captions the custom chip can spell.
    for value in (28, 30):
        row = shape["rows"][value]
        assert row["captions"][-1] == lead_days_caption(value)
        assert row["lit"] == [lead_days_caption(value)]
