"""The app's tall tool windows stay within the screen's usable height."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QScrollArea

from utils.ui_helpers import window_height_for_screen


@pytest.mark.parametrize(("available", "expected"), [
    (527, 527), (528, 528), (529, 528), (0, 528),
])
def test_window_height_boundary(available, expected):
    class Geometry:
        def height(self):
            return available

    class Screen:
        def availableGeometry(self):
            return Geometry()

    class Window:
        def screen(self):
            return Screen()

    assert window_height_for_screen(Window(), 528) == expected


@pytest.mark.parametrize("opener,attribute", [
    ("_open_event_manager", "event_manager_window"),
    ("_open_holiday_viewer", "holiday_viewer_window"),
    ("_open_theme_gallery", "theme_gallery_window"),
])
def test_tool_window_fits_the_work_area(tray, qtbot, opener, attribute):
    getattr(tray, opener)()
    window = getattr(tray, attribute)
    qtbot.waitExposed(window)
    area = window.screen().availableGeometry()
    assert window.height() <= area.height()
    design_height = 531 if attribute == "theme_gallery_window" else 528
    if area.height() >= design_height:
        assert window.height() == design_height
    if attribute == "event_manager_window":
        assert window.width() <= area.width()
        for button in (window.import_button, window.export_button):
            rect = button.rect().translated(button.mapTo(window, QPoint()))
            assert window.rect().contains(rect)
    if attribute == "theme_gallery_window":
        button = window.apply_button
        rect = button.rect().translated(button.mapTo(window, QPoint()))
        assert window.rect().contains(rect)
        if area.height() >= 510:
            panel = window.calendar_panel
            visible = panel.visibleRegion().boundingRect()
            assert visible == panel.rect()
        elif window.height() < 531:
            scroll = next(area for area in window.findChildren(QScrollArea)
                          if area.widget() is window.calendar_panel)
            assert scroll.verticalScrollBar().maximum() > 0
            assert scroll.accessibleName()
            assert scroll.focusPolicy() & Qt.FocusPolicy.TabFocus
            QTest.keyClick(scroll, Qt.Key.Key_Down)
            assert scroll.verticalScrollBar().value() > 0


def test_short_manager_keeps_the_editor_actions_reachable(tray, qtbot):
    tray._open_event_manager()
    window = tray.event_manager_window
    qtbot.waitExposed(window)
    QTest.mouseClick(window.add_button, Qt.MouseButton.LeftButton)
    editor = window.event_input_widget
    qtbot.waitUntil(editor.isVisible)
    QTest.keyClicks(editor.text_edit, "Event")
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    for button in (editor.save_button, editor.cancel_button):
        bounds = button.rect().translated(button.mapTo(window, QPoint()))
        assert window.rect().contains(bounds), bounds
    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    assert not editor.isVisible()
