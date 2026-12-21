"""Keyboard focus should draw one outline around a control, not two."""
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest

from ui.widgets.confirm_dialog import ConfirmDialog
from ui.widgets.download_dialog import DownloadUpdateDialog
from ui.widgets.go_to_date import GoToDateWindow
from ui.widgets.menu_widgets import PaintedSeparatorMenu
from ui.windows.calendar_window import PersianCalendarWidget


@pytest.mark.parametrize("surface", ["goto", "confirm", "download", "calendar"])
def test_button_has_only_an_outer_focus_outline(qtbot, surface):
    if surface == "goto":
        window = GoToDateWindow()
        button = window.confirm_button
    elif surface == "confirm":
        window = ConfirmDialog(None, "Question", "Message")
        button = window.confirm_button
    elif surface == "download":
        window = DownloadUpdateDialog("1.2.3")
        button = window.cancel_button
    else:
        window = PersianCalendarWidget({}, {})
        button = window.today_btn
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    window.setFocus(Qt.FocusReason.OtherFocusReason)
    button.clearFocus()
    QApplication.processEvents()
    idle = button.grab().toImage()
    for _ in range(60):
        if button.hasFocus():
            break
        QTest.keyClick(QApplication.focusWidget() or window, Qt.Key.Key_Tab)
        QApplication.processEvents()
    assert button.hasFocus()
    focused = button.grab().toImage()
    assert focused != idle
    dpr = focused.devicePixelRatio()
    inset = round(6 * dpr)
    changed_inside = [
        (x, y)
        for y in range(inset, focused.height() - inset)
        for x in range(inset, focused.width() - inset)
        if idle.pixel(x, y) != focused.pixel(x, y)
    ]
    assert not changed_inside, f"a second outline appeared inside the button: {changed_inside[:8]}"


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Space])
def test_reminder_menu_action_responds_to_keyboard(qtbot, key):
    menu = PaintedSeparatorMenu()
    qtbot.addWidget(menu)
    action = menu.addAction("Ten minutes")
    triggered = []
    action.triggered.connect(lambda: triggered.append(True))
    menu.popup(menu.pos())
    qtbot.waitUntil(menu.isVisible)
    menu.setActiveAction(action)
    QTest.keyClick(menu, key)
    assert triggered == [True]
