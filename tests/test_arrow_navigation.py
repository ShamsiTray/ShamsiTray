"""Arrow keys move focus between controls, as Qt's own walk does.

A plain button hands the arrow keys to Qt, which walks to the neighbouring
control in the same group. One round made every styled button accept the four
arrows instead, and that killed the walk everywhere at once. The controls that
own an arrow walk (the calendar switch, the day grid, the clock cells, the
gallery picker) consume their own keys, so nothing else may hold them back.
"""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from ui.widgets.confirm_dialog import ConfirmDialog
from ui.widgets.tooltip import TooltipButton


def _activate(window):
    window.show()
    QApplication.setActiveWindow(window)


def test_confirmation_card_arrows_move_between_its_buttons(qtbot):
    dialog = ConfirmDialog(None, "Delete?", "Confirm deletion", danger=True)
    qtbot.addWidget(dialog)
    _activate(dialog)
    dialog.confirm_button.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.wait(20)
    QTest.keyClick(dialog.confirm_button, Qt.Key.Key_Left)
    assert QApplication.focusWidget() is dialog.cancel_button
    QTest.keyClick(dialog.cancel_button, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is dialog.confirm_button


def test_glyph_button_arrows_reach_its_neighbour(qtbot):
    """The row-action glyph buttons must not become an arrow dead end."""
    window = QWidget()
    qtbot.addWidget(window)
    layout = QVBoxLayout(window)
    first = TooltipButton("\uf0c5")
    second = TooltipButton("\uf0c5")
    layout.addWidget(first)
    layout.addWidget(second)
    _activate(window)
    first.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.wait(20)
    QTest.keyClick(first, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is second
    QTest.keyClick(second, Qt.Key.Key_Up)
    assert QApplication.focusWidget() is first
