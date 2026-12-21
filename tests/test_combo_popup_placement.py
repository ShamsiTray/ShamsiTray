"""Combo popups: fit the work area, keep the list's direction, reach the end.

A popup opens downward whenever its whole list or at least eight rows fit
below the field, stays downward (capped and scrollable) while at least five
rows fit, and flips up only when fewer than five fit and the space above is
larger. The height and position are clamped to the work area, so the taskbar
is never covered and the last row stays reachable.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QCursor
from PySide6.QtTest import QTest

from ui.windows.converter_window import DateConverterWindow
from ui.windows.event_manager_window import EventManagerWindow
from ui.windows.holiday_viewer_window import HolidayViewerWindow
from utils.ui_helpers import (POPUP_MIN_DOWNWARD_ROWS, center_on_screen,
                              popup_placement)

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "tests" / "popup_placement_probe.py"
SCALES = ("1.25", "1.5")
POSITIONS = ("top", "middle", "bottom")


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


@pytest.mark.parametrize("scale", SCALES)
def test_every_combo_opens_by_the_placement_rule(scale):
    """Real clicks, every combo list, three field positions, both DPRs."""
    rows = _run_probe(scale)
    by_key = {(row["label"], row["position"]): row for row in rows}
    labels = sorted({row["label"] for row in rows})
    assert len(labels) == 13, labels
    assert len(rows) == len(labels) * len(POSITIONS)

    for row in rows:
        where = (f"{row['label']} at {row['position']}, dpr {scale}: {row}")
        assert row["dpr"] == pytest.approx(float(scale)), where
        # R13-76: the popup never leaves the work area, and its last row is
        # reachable by scrolling.
        assert row["inside"], where
        assert row["last_in_viewport"], where
        assert row["last_inside"], where

    for label in labels:
        top = by_key[(label, "top")]
        middle = by_key[(label, "middle")]
        bottom = by_key[(label, "bottom")]
        where = f"{label}, dpr {scale}"

        # Top and middle always open downward, aligned under the field. The
        # parent commit opened these lists exactly here (same x, same top,
        # natural height), so the top rect is also the parent-match pin.
        for row in (top, middle):
            assert row["direction"] == "down", (where, row)
            assert abs(row["popup"][0] - row["field"][0]) <= 1, (where, row)
            assert abs(row["popup"][1] - row["field_bottom"]) <= 1, (where, row)

        # The middle cap never grows a list; a list that fits below keeps its
        # natural height instead of flipping or shrinking.
        assert middle["popup"][3] <= top["popup"][3] + 1, (where, top, middle)
        if top["popup"][3] <= middle["below_area"]:
            assert abs(middle["popup"][3] - top["popup"][3]) <= 1, (
                where, top, middle)

        # Only a field with fewer than five rows below (the bottom position
        # leaves none) flips upward, and the flipped popup sits above the
        # field inside the work area.
        assert bottom["direction"] == "up", (where, bottom)
        assert bottom["popup"][1] + bottom["popup"][3] <= (
            bottom["field"][1] + 1), (where, bottom)


def _screen_and_area(height=864, taskbar=48):
    return (QRect(0, 0, 1536, height),
            QRect(0, 0, 1536, height - taskbar))


@pytest.mark.parametrize("row_height", [46, 55])
def test_placement_rule_boundaries(row_height):
    screen, area = _screen_and_area()
    popup = QSize(170, 12 * row_height)
    combo_height = 36

    def place(field_y):
        return popup_placement(QPoint(100, field_y), combo_height, popup,
                               row_height, screen, area)

    # The whole list fits below: downward at its natural height.
    whole = place(100)
    assert whole == QRect(100, 100 + combo_height, 170, popup.height())

    # Eight rows below: still downward (the rule's eight-row band).
    eight_y = screen.bottom() + 1 - combo_height - 8 * row_height
    eight = place(eight_y)
    assert eight.top() == eight_y + combo_height
    assert eight.height() == min(popup.height(),
                                 area.bottom() + 1 - eight.top())
    assert eight.height() >= 5 * row_height - 1

    # Seven and five rows below: downward, capped to the work area, scrolls.
    seven_y = screen.bottom() + 1 - combo_height - 7 * row_height
    seven = place(seven_y)
    assert seven.top() == seven_y + combo_height
    assert seven.height() == min(popup.height(),
                                 area.bottom() + 1 - seven.top())
    five_y = screen.bottom() + 1 - combo_height - 5 * row_height
    five = place(five_y)
    assert five.top() == five_y + combo_height
    assert five.height() == min(popup.height(),
                                area.bottom() + 1 - five.top())

    # Four rows below, more space above: flip upward, filling what it can.
    four_y = screen.bottom() + 1 - combo_height - 4 * row_height
    four = place(four_y)
    assert four.bottom() == four_y - 1
    assert four.height() == min(popup.height(), four_y - area.top())

    # Four rows below on a short screen, less space above: stay downward.
    short_screen = QRect(0, 0, 800, 400)
    short_area = QRect(0, 0, 800, 400)
    short = popup_placement(QPoint(100, 180), combo_height, popup,
                            row_height, short_screen, short_area)
    assert short.top() == 180 + combo_height
    assert short.height() == short_area.bottom() + 1 - short.top()

    # A four-row list that fits below is never flipped for having < 8 rows.
    small = QSize(170, 4 * row_height)
    short_list = popup_placement(QPoint(100, 560), combo_height, small,
                                 row_height, screen, area)
    assert short_list.top() == 560 + combo_height

    # Horizontal clamp keeps the popup inside the work area.
    right = popup_placement(QPoint(1500, 100), combo_height, popup,
                            row_height, screen, area)
    assert right.right() == area.right()

    # Qt's own horizontal alignment survives when the popup is wider than
    # its field (RTL aligns the right edges); the clamp still applies.
    aligned = popup_placement(QPoint(100, 100), combo_height, popup,
                              row_height, screen, area, popup_x=500)
    assert aligned.x() == 500
    clamped = popup_placement(QPoint(100, 100), combo_height, popup,
                              row_height, screen, area, popup_x=1500)
    assert clamped.right() == area.right()

    assert POPUP_MIN_DOWNWARD_ROWS == 5


@pytest.mark.parametrize("field", ["month_combo", "day_combo"])
def test_converter_popup_fits_and_the_last_row_is_reachable(qtbot, field):
    window = DateConverterWindow()
    qtbot.addWidget(window)
    center_on_screen(window)
    window.show()
    qtbot.waitExposed(window)
    combo = getattr(window, field)
    screen = window.screen()
    area = screen.availableGeometry()
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    view = combo.view()
    qtbot.waitUntil(view.isVisible)
    qtbot.wait(200)
    assert view.isVisible()
    assert area.contains(view.window().geometry())
    view.scrollToBottom()
    qtbot.wait(30)
    index = view.model().index(view.model().rowCount() - 1, 0)
    rect = view.visualRect(index)
    assert 0 <= rect.top() <= rect.bottom() < view.viewport().height()
    last_row = QRect(view.viewport().mapToGlobal(rect.topLeft()), rect.size())
    assert area.contains(last_row)
    pos = QPoint(view.viewport().width() // 2, rect.center().y())
    assert view.indexAt(pos).row() == combo.count() - 1
    QCursor.setPos(view.viewport().mapToGlobal(pos))
    QTest.mouseMove(view.viewport(), pos)
    qtbot.wait(150)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                     pos=pos)
    assert combo.currentIndex() == combo.count() - 1
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(view.isVisible)
    qtbot.wait(200)
    assert view.isVisible()
    selected = view.visualRect(view.currentIndex())
    bar = view.verticalScrollBar()
    assert 0 <= selected.top() <= selected.bottom() < view.viewport().height(), (
        combo.currentIndex(), view.currentIndex().row(), selected, view.viewport().height(),
        bar.value(), bar.maximum())
    assert area.contains(view.window().geometry())
    combo.hidePopup()


@pytest.mark.parametrize("surface,field", [
    ("manager", "month_combo"),
    ("manager", "type_combo"),
    ("viewer", "year_combo"),
])
def test_other_windows_cap_long_popups(qtbot, tray, surface, field):
    window = EventManagerWindow(tray) if surface == "manager" else HolidayViewerWindow({})
    qtbot.addWidget(window)
    combo = getattr(window, field)
    combo.blockSignals(True)
    combo.addItems([str(i) for i in range(30)])
    center_on_screen(window)
    window.show()
    qtbot.waitExposed(window)
    area = window.screen().availableGeometry()
    current_y = combo.mapToGlobal(QPoint(0, 0)).y()
    window.move(window.x(), window.y() + area.center().y() - current_y)
    qtbot.wait(100)
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    view = combo.view()
    qtbot.waitUntil(view.isVisible)
    qtbot.wait(200)
    assert area.contains(view.window().geometry())
    QTest.keyClick(view, Qt.Key.Key_End)
    QTest.keyClick(view, Qt.Key.Key_Return)
    assert combo.currentIndex() == combo.count() - 1


def test_viewer_popup_keeps_its_existing_width_requirement(qtbot):
    window = HolidayViewerWindow({})
    qtbot.addWidget(window)
    combo = window.year_combo
    combo.blockSignals(True)
    combo.addItem("An unusually long year label for the popup")
    minimum = combo.view().minimumWidth()
    window.show()
    qtbot.waitExposed(window)
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(combo.view().isVisible)
    assert combo.view().minimumWidth() == minimum
