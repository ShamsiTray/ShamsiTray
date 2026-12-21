"""Measure every combo popup's direction, height and scroll at three positions.

Run as a subprocess by ``test_combo_popup_placement.py`` under each
``QT_SCALE_FACTOR``. Every owning window is moved so the field sits at the top,
the middle and the bottom of the work area; the list is opened with a real
mouse click and the popup's rect, work-area fit, direction, visible row count,
scroll state and last-row reachability are recorded.

Prints one ``PROBE_JSON:`` line carrying the rows.
"""
import json
import os
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import jdatetime  # noqa: E402 - platform env first
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from config import APP_CONFIG  # noqa: E402
from utils.asset_loader import load_fonts  # noqa: E402
from utils.json_settings import JsonSettings  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="g8-popup-"))
for _name, _value in (("USER_DATA_DIR", TMP),
                      ("USER_LOG_DIR", TMP / "logs"),
                      ("LOG_FILE_PATH", TMP / "logs" / "s.log"),
                      ("SETTINGS_FILE_PATH", TMP / "settings.json"),
                      ("USER_EVENTS_FILE_PATH", TMP / "user_events.json"),
                      ("HOLIDAYS_STORE_PATH", TMP / "holidays.json")):
    setattr(APP_CONFIG, _name, _value)
APP_CONFIG.ensure_user_data_dirs()

app = QApplication.instance() or QApplication([])
load_fonts()


def pump(ms=120):
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


class _FakeController:
    """The manager reads a handful of facts from its tray controller."""

    def __init__(self):
        self.settings = JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)
        self.user_events = {}
        self.event_service = None

    def reminder_acked_ids(self):
        return []

    def reminder_prefill(self):
        return None

    def note_reminder_prefill(self, reminder):
        return None


def surfaces():
    from ui.windows.converter_window import DateConverterWindow
    from ui.windows.date_distance_window import DateDistanceWindow
    from ui.windows.event_manager_window import EventManagerWindow
    from ui.windows.holiday_viewer_window import HolidayViewerWindow
    from ui.widgets.event_input import EventInputWidget
    from ui.widgets.go_to_date import GoToDateWindow

    made = []

    def add(label, window, combos):
        made.append((label, window, combos))

    add("go-to-date", GoToDateWindow(), [("month", "month_combo")])
    add("converter", DateConverterWindow(),
        [("month", "month_combo"), ("day", "day_combo")])
    distance = DateDistanceWindow()
    add("distance-from", distance,
        [("month", "from_row.month_combo"), ("day", "from_row.day_combo")])
    add("distance-to", distance,
        [("month", "to_row.month_combo"), ("day", "to_row.day_combo")])
    editor = EventInputWidget()
    editor.set_data("probe", "none", False, anchor=jdatetime.date.today())
    editor.date_row.show()
    editor.date_row.set_date(jdatetime.date.today())
    add("editor", editor, [("month", "month_combo"), ("day", "day_combo"),
                           ("recurrence", "recurrence_combo")])
    manager = EventManagerWindow(_FakeController())
    add("manager-filter", manager, [("month", "month_combo"),
                                    ("type", "type_combo")])
    viewer = HolidayViewerWindow({})
    viewer.year_combo.clear()
    today = jdatetime.date.today().year
    viewer.year_combo.addItems([str(year) for year in range(today - 15,
                                                           today + 15)])
    add("viewer", viewer, [("year", "year_combo")])
    return made


def resolve(window, dotted):
    obj = window
    for part in dotted.split("."):
        obj = getattr(obj, part)
    return obj


def measure(combo, label):
    view = combo.view()
    screen = combo.screen() or QApplication.primaryScreen()
    area = screen.availableGeometry()
    field = combo.mapToGlobal(QPoint(0, 0))
    rect = view.window().geometry()
    if rect.top() >= field.y() + combo.height() - 1:
        direction = "down"
    elif rect.bottom() <= field.y() + 1:
        direction = "up"
    else:
        direction = "overlap"
    row_h = view.sizeHintForRow(0) if combo.count() else 0
    visible_rows = min(combo.maxVisibleItems() or combo.count(),
                       combo.count())
    frame = max(0, rect.height() - view.viewport().height())
    natural_height = visible_rows * row_h + frame if row_h else rect.height()
    field_bottom = field.y() + combo.height()
    bar = view.verticalScrollBar()
    view.scrollToBottom()
    pump(30)
    last = view.visualRect(view.model().index(combo.count() - 1, 0))
    last_global = (view.viewport().mapToGlobal(last.topLeft()), last.size())
    return {
        "label": label,
        "field": (field.x(), field.y(), combo.width(), combo.height()),
        "field_bottom": field_bottom,
        "area": (area.x(), area.y(), area.width(), area.height()),
        "below_area": max(0, area.bottom() + 1 - field_bottom),
        "above_area": max(0, field.y() - area.top()),
        "popup": (rect.x(), rect.y(), rect.width(), rect.height()),
        "direction": direction,
        "inside": area.contains(rect),
        "row_h": row_h,
        "natural_height": natural_height,
        "rows_visible": (view.viewport().height() // row_h) if row_h else 0,
        "scrolled": bar.maximum() > 0,
        "last_in_viewport": 0 <= last.top() <= last.bottom()
                            < view.viewport().height(),
        "last_inside": area.contains(
            type(rect)(last_global[0], last_global[1])),
        "count": combo.count(),
        "max_visible": combo.maxVisibleItems(),
        "dpr": combo.devicePixelRatioF(),
    }


def open_and_measure(combo, label, position):
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    deadline = time.monotonic() + 1.0
    while not combo.view().isVisible() and time.monotonic() < deadline:
        pump(20)
    pump(220)
    row = measure(combo, label)
    row["position"] = position
    combo.hidePopup()
    pump(100)
    return row


def main():
    rows = []
    made = surfaces()
    for _, window, _ in made:
        window.show()
        pump(200)
    area = made[0][1].screen().availableGeometry()
    positions = [
        ("top", area.top() + 8),
        ("middle", area.center().y() - 20),
        ("bottom", area.bottom() - 48),
    ]
    for label, window, combos in made:
        for combo_label, dotted in combos:
            combo = resolve(window, dotted)
            for position, target_y in positions:
                now_y = combo.mapToGlobal(QPoint(0, 0)).y()
                window.move(window.x(), window.y() + (target_y - now_y))
                pump(100)
                row = open_and_measure(combo, f"{label}/{combo_label}",
                                       position)
                rows.append(row)
    for row in rows:
        print("|".join(str(row[key]) for key in (
            "label", "position", "direction", "popup", "inside",
            "rows_visible", "natural_height", "scrolled", "last_inside",
            "count", "max_visible", "dpr")))
    print("PROBE_JSON:" + json.dumps(rows, ensure_ascii=False))


if __name__ == "__main__":
    main()
