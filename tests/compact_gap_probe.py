"""K4 probe: walk the compact reminder card through every picker action.

Run under a scaled Qt surface (``QT_SCALE_FACTOR``) and report, after each
user action, the real gap between the lowest visible content row and the
button row, the stack's height against its pin, and the summary label's
height against the height its live wording needs. A stale layout cache
(the reported blank line under the summary) shows up as a gap far larger
than the fresh card's, and a stale stack pin shows up as ``stack != pin``.
The fresh card in the same state is measured last: its gap is the honest
reference for the scale, so no pixel constant is baked in here.
"""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import jdatetime  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from config import APP_CONFIG  # noqa: E402
from ui.windows.calendar_window import PersianCalendarWidget  # noqa: E402
from ui.widgets.event_input import EventInputWidget  # noqa: E402
from utils.asset_loader import load_fonts  # noqa: E402
from utils.event_io import RECURRENCE_NONE  # noqa: E402


def content_gap(editor) -> int:
    """Painted distance from the lowest visible content row to the buttons."""
    stack = editor._reminder_stack
    on_sub = stack.currentWidget() is editor._reminder_scroll
    summary = (editor._subpage_summary_label if on_sub
               else editor.reminder_hint_label)
    bottoms = [
        widget.mapTo(editor, widget.rect().bottomLeft()).y()
        for widget in (summary, editor.daily_row)
        if widget.isVisibleTo(editor)
    ]
    button_top = editor.save_button.mapTo(
        editor, editor.save_button.rect().topLeft()).y()
    return button_top - max(bottoms)


def shape(editor) -> dict:
    stack = editor._reminder_stack
    on_sub = stack.currentWidget() is editor._reminder_scroll
    summary = (editor._subpage_summary_label if on_sub
               else editor.reminder_hint_label)
    return {
        "gap": content_gap(editor),
        "stack": stack.height(),
        "pin": stack._pinned_height,
        "card": editor.height(),
        "fitted": editor.fitted_height(editor.width()),
        "summary_height": summary.height(),
        "summary_needed": editor._summary_wrap_height(
            summary.text(), summary.width()),
        "sub": on_sub,
    }


def main() -> int:
    app = QApplication([])
    load_fonts()
    APP_CONFIG.set_theme("dark")
    dpr = app.devicePixelRatio()
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=40)

    calendar = PersianCalendarWidget({}, {})
    calendar.show()
    app.processEvents()
    calendar.activateWindow()
    app.processEvents()
    calendar._show_event_input_widget(anchor)
    app.processEvents()
    editor = calendar.event_input_widget
    picker = editor.lead_picker
    steps = []

    def act(label, function):
        function()
        app.processEvents()
        steps.append({"label": label, **shape(editor)})

    act("reminder on", lambda: QTest.mouseClick(
        editor.reminder_checkbox, Qt.MouseButton.LeftButton))
    act("open page", lambda: QTest.mouseClick(
        editor._reminder_pill, Qt.MouseButton.LeftButton))
    act("stepper open", lambda: QTest.mouseClick(
        picker._custom_chip, Qt.MouseButton.LeftButton))
    for digits in ("5", "30", "29"):
        def typing(digits=digits):
            QTest.mouseClick(picker._value_edit, Qt.MouseButton.LeftButton)
            QTest.keyClicks(picker._value_edit, digits)
            QTest.keyClick(picker._value_edit, Qt.Key.Key_Return)
        act(f"type+enter {digits}", typing)
    act("plus", lambda: QTest.mouseClick(
        picker._plus_button, Qt.MouseButton.LeftButton))
    act("minus", lambda: QTest.mouseClick(
        picker._minus_button, Qt.MouseButton.LeftButton))
    act("preset pick", lambda: QTest.mouseClick(
        picker._chips[1], Qt.MouseButton.LeftButton))
    act("stepper reopen", lambda: QTest.mouseClick(
        picker._custom_chip, Qt.MouseButton.LeftButton))
    act("daily on", lambda: QTest.mouseClick(
        editor.daily_checkbox, Qt.MouseButton.LeftButton))
    act("daily off", lambda: QTest.mouseClick(
        editor.daily_checkbox, Qt.MouseButton.LeftButton))
    act("minute tick", editor._update_reminder_hint)
    act("back", lambda: QTest.mouseClick(
        editor.cancel_button, Qt.MouseButton.LeftButton))
    act("open again", lambda: QTest.mouseClick(
        editor._reminder_pill, Qt.MouseButton.LeftButton))
    act("back again", lambda: QTest.mouseClick(
        editor.cancel_button, Qt.MouseButton.LeftButton))
    act("open third", lambda: QTest.mouseClick(
        editor._reminder_pill, Qt.MouseButton.LeftButton))

    fresh = EventInputWidget()
    fresh.show()
    fresh.set_data("متن", RECURRENCE_NONE, False, anchor=anchor,
                   reminder={"days_before": 2, "time": "19:50"})
    app.processEvents()
    fresh.resize(265, fresh.fitted_height(265))
    app.processEvents()
    fresh._open_reminder_page()
    app.processEvents()
    QTest.mouseClick(fresh.lead_picker._custom_chip, Qt.MouseButton.LeftButton)
    app.processEvents()
    fresh.lead_picker.set_value(29)
    app.processEvents()
    fresh.resize(265, fresh.fitted_height(265))
    app.processEvents()
    fresh_shape = shape(fresh)

    print("PROBE_JSON:" + json.dumps({
        "dpr": dpr,
        "fresh": fresh_shape,
        "steps": steps,
    }), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
