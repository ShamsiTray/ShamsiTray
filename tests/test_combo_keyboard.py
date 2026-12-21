"""Enter and Space open a combo and commit its highlight; Esc discards it."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from utils.ui_helpers import DigitsFirstCombo, FittingCombo, WorkAreaCombo

COMBO_TYPES = [WorkAreaCombo, DigitsFirstCombo, FittingCombo]
COMMIT_KEYS = [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space]


def _open_combo(qtbot, combo_type):
    combo = combo_type()
    qtbot.addWidget(combo)
    combo.addItems(["One", "Two", "Three"])
    combo.show()
    QApplication.setActiveWindow(combo)
    combo.setFocus()
    return combo


@pytest.mark.parametrize("combo_type", COMBO_TYPES)
@pytest.mark.parametrize("key", COMMIT_KEYS)
def test_enter_and_space_open_the_popup(qtbot, combo_type, key):
    combo = _open_combo(qtbot, combo_type)
    QTest.keyClick(combo, key)
    assert combo.view().isVisible()


@pytest.mark.parametrize("combo_type", COMBO_TYPES)
@pytest.mark.parametrize("key", COMMIT_KEYS)
def test_enter_and_space_commit_the_highlight(qtbot, combo_type, key):
    combo = _open_combo(qtbot, combo_type)
    QTest.keyClick(combo, key)
    QTest.keyClick(combo.view(), Qt.Key.Key_Down)
    QTest.keyClick(combo.view(), key)
    assert not combo.view().isVisible()
    assert combo.currentIndex() == 1


@pytest.mark.parametrize("combo_type", COMBO_TYPES)
def test_escape_closes_without_selecting(qtbot, combo_type):
    combo = _open_combo(qtbot, combo_type)
    QTest.keyClick(combo, Qt.Key.Key_Space)
    QTest.keyClick(combo.view(), Qt.Key.Key_Down)
    QTest.keyClick(combo.view(), Qt.Key.Key_Escape)
    assert not combo.view().isVisible()
    assert combo.currentIndex() == 0
