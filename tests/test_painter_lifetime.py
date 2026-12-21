"""Calendar painters must end even when a debugger retains Python frames."""
import sys

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ui.widgets.calendar_day_cell import CalendarDayCell
from ui.windows.base_window import BaseFramelessWindow
from ui.windows.calendar_window import PersianCalendarWidget


@pytest.mark.parametrize("surface", ["day", "window"])
def test_calendar_paint_ends_its_painter_when_frame_is_retained(qtbot, surface):
    calendar = PersianCalendarWidget({}, {})
    qtbot.addWidget(calendar)
    calendar.show()
    QApplication.setActiveWindow(calendar)
    cell = next(cell for row in calendar.day_labels for cell in row
                if cell.jalali_date == calendar.selected_date)
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    target = cell if surface == "day" else calendar
    paint_code = (CalendarDayCell.paintEvent.__code__ if surface == "day"
                  else BaseFramelessWindow.paintEvent.__code__)
    frames = []
    previous_trace = sys.gettrace()

    def trace(frame, event, arg):
        if event == "return" and frame.f_code is paint_code:
            frames.append(frame)
        return trace

    try:
        sys.settrace(trace)
        target.repaint()
    finally:
        sys.settrace(previous_trace)
    assert frames
    active = [frame.f_locals.get("painter") for frame in frames
              if frame.f_locals.get("painter") is not None
              and frame.f_locals["painter"].isActive()]
    for painter in active:
        painter.end()
    assert not active, "a retained paint callback left its QPainter active"
