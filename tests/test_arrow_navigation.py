"""Arrow keys move focus between controls, as Qt's own walk does.

A plain button hands the arrow keys to Qt, which walks to the neighbouring
control in the same group. One round made every styled button accept the four
arrows instead, and that killed the walk everywhere at once. The controls that
own an arrow walk (the calendar switch, the day grid, the clock cells, the
gallery picker) consume their own keys, so nothing else may hold them back.

The per-surface rebuild replaces that geometric walk with declared visual
lines: :class:`ArrowRow` / :func:`install_arrow_rows` in
``ui.widgets.arrow_navigation``. The tests below pin the foundation itself;
each surface's own map is pinned beside its window's tests.
"""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from ui.widgets.arrow_navigation import (NO_TARGET, OWN_KEY, ArrowMember,
                                         ArrowRow, install_arrow_rows)
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.widgets.tooltip import TooltipButton


def _activate(window):
    window.show()
    QApplication.setActiveWindow(window)


def _button(window, x, y, tab_focus=True):
    button = QPushButton("b", window)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus if tab_focus
                          else Qt.FocusPolicy.NoFocus)
    button.setGeometry(x, y, 60, 30)
    return button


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


def test_row_walks_left_and_right_and_stops_at_both_ends(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(340, 120)
    left = _button(window, 10, 10)
    middle = _button(window, 120, 10)
    right = _button(window, 230, 10)
    install_arrow_rows(window, [ArrowRow(left, middle, right)])
    _activate(window)
    middle.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(middle, Qt.Key.Key_Left)
    assert QApplication.focusWidget() is left
    QTest.keyClick(left, Qt.Key.Key_Left)
    assert QApplication.focusWidget() is left  # edge: consumed, no wrap
    QTest.keyClick(left, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is middle
    QTest.keyClick(middle, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is right
    QTest.keyClick(right, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is right


def test_down_and_up_pick_the_nearest_control_of_the_nearest_row(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(340, 200)
    top_left = _button(window, 10, 10)
    top_right = _button(window, 230, 10)
    bottom_left = _button(window, 10, 140)
    bottom_right = _button(window, 230, 140)
    install_arrow_rows(window, [ArrowRow(top_left, top_right),
                                ArrowRow(bottom_left, bottom_right)])
    _activate(window)
    top_left.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(top_left, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is bottom_left
    QTest.keyClick(bottom_right, Qt.Key.Key_Up)
    assert QApplication.focusWidget() is top_right


def test_a_lone_member_has_no_sideways_step_but_still_crosses_rows(qtbot):
    """A single-control line is a column entry: Left/Right have nowhere to go,
    while Up/Down reach the neighbouring declared line."""
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(340, 200)
    lone = _button(window, 10, 10)
    elsewhere = _button(window, 230, 140)
    install_arrow_rows(window, [ArrowRow(lone), ArrowRow(elsewhere)])
    _activate(window)
    for key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
        lone.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(lone, key)
        assert QApplication.focusWidget() is lone, key
    lone.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(lone, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is elsewhere
    QTest.keyClick(elsewhere, Qt.Key.Key_Up)
    assert QApplication.focusWidget() is lone


def test_a_member_may_refuse_a_vertical_edge(qtbot):
    """``NO_TARGET`` states a map edge with no way out (the converter's
    «تبدیل» does not climb back into the caption)."""
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(340, 200)
    top = _button(window, 10, 10)
    bottom = _button(window, 10, 140)
    install_arrow_rows(window, [
        ArrowRow(top),
        ArrowRow(ArrowMember(bottom, up=NO_TARGET, down=NO_TARGET)),
    ])
    _activate(window)
    for key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
        bottom.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(bottom, key)
        assert QApplication.focusWidget() is bottom, key


def test_a_member_outside_the_tab_chain_is_a_target_only_when_declared(qtbot):
    """A widget Qt keeps out of the Tab chain (an exclusive group's unchecked
    member, the converter's inert elapsed span) is no arrow target - the walk
    would light a ring the Tab chain never reaches. A map that names it with
    ``tab_chain=False`` - the lead chips' radio group, whose movement IS the
    walk - makes it one."""
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(400, 160)
    left = _button(window, 10, 10)
    undeclared = _button(window, 150, 10, tab_focus=False)
    declared = _button(window, 290, 10, tab_focus=False)
    install_arrow_rows(window, [
        ArrowRow(left, undeclared),
        ArrowRow(ArrowMember(declared, tab_chain=False)),
    ])
    _activate(window)
    left.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(left, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is left
    QTest.keyClick(left, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is declared


def test_a_member_may_keep_a_vertical_key_for_its_own_walk(qtbot):
    """``OWN_KEY`` leaves that direction to the control - the lead box steps
    its value on ↑/↓ - while Left/Right still move along the line."""
    seen = []

    class _OwnWalk(QPushButton):
        def keyPressEvent(self, event):
            seen.append(event.key())

    window = QWidget()
    qtbot.addWidget(window)
    window.resize(400, 160)
    left = _button(window, 10, 10)
    box = _OwnWalk("box", window)
    box.setGeometry(150, 10, 60, 30)
    right = _button(window, 290, 10)
    install_arrow_rows(window, [
        ArrowRow(left, ArrowMember(box, up=OWN_KEY, down=OWN_KEY), right),
    ])
    _activate(window)
    box.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(box, Qt.Key.Key_Up)
    assert seen == [Qt.Key.Key_Up]
    assert QApplication.focusWidget() is box
    QTest.keyClick(box, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is right
    assert seen == [Qt.Key.Key_Up]


def test_explicit_vertical_targets_beat_the_geometric_answer(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(400, 220)
    top_left = _button(window, 10, 10)
    top_right = _button(window, 300, 10)
    below_left = _button(window, 10, 150)
    install_arrow_rows(window, [
        ArrowRow(top_left, ArrowMember(top_right, down=below_left)),
        ArrowRow(below_left),
    ])
    _activate(window)
    top_right.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(top_right, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is below_left


def test_hidden_row_members_are_skipped_and_a_hidden_row_is_skipped(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(400, 260)
    first = _button(window, 10, 10)
    hidden = _button(window, 120, 10)
    last = _button(window, 300, 10)
    middle_row_button = _button(window, 120, 130)
    bottom = _button(window, 300, 220)
    install_arrow_rows(window, [
        ArrowRow(first, hidden, last),
        ArrowRow(middle_row_button),
        ArrowRow(bottom),
    ])
    _activate(window)
    hidden.hide()
    first.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(first, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is last  # the hidden member is skipped
    QTest.keyClick(last, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is middle_row_button
    middle_row_button.hide()
    QTest.keyClick(last, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is bottom


def test_a_member_that_left_its_line_answers_without_a_neighbour(qtbot):
    """The key can arrive from a member that just left its own line - a chip
    the lead ceiling hid, the stepper's box while its row closes. The walk
    must answer (no neighbour, no crossing) instead of reading as a crash."""
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(340, 120)
    left = _button(window, 10, 10)
    right = _button(window, 230, 10)
    group = install_arrow_rows(window, [ArrowRow(left, right)])
    _activate(window)
    right.hide()
    assert group.handle(right, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier)
    assert group.handle(right, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier)
    assert group.handle(right, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier)


def test_a_rebuilt_row_list_is_replaced_in_place(qtbot):
    """A surface that rebuilds its rows calls ``set_rows`` on the one group:
    the newly built members start walking and no second filter is left on
    the host."""
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(340, 200)
    first = _button(window, 10, 10)
    second = _button(window, 230, 10)
    group = install_arrow_rows(window, [ArrowRow(first)])
    _activate(window)
    first.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(first, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is first
    group.set_rows([ArrowRow(first, second)])
    QTest.keyClick(first, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is second


def test_a_vertical_target_may_be_asked_for_at_key_time(qtbot):
    """The reminder card's «باشه» climbs to whichever row is last right now,
    so its target is a callable instead of a widget held from build time."""
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(340, 220)
    now_top = _button(window, 10, 10)
    bottom = _button(window, 10, 150)
    install_arrow_rows(window, [
        ArrowRow(now_top),
        ArrowRow(ArrowMember(bottom, up=lambda: now_top)),
    ])
    _activate(window)
    bottom.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(bottom, Qt.Key.Key_Up)
    assert QApplication.focusWidget() is now_top


def test_modified_arrows_stay_with_their_shortcuts(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(340, 120)
    left = _button(window, 10, 10)
    right = _button(window, 230, 10)
    group = install_arrow_rows(window, [ArrowRow(left, right)])
    _activate(window)
    left.setFocus(Qt.FocusReason.TabFocusReason)
    for modifier in (Qt.KeyboardModifier.ControlModifier,
                     Qt.KeyboardModifier.ShiftModifier,
                     Qt.KeyboardModifier.AltModifier):
        assert group.handle(left, Qt.Key.Key_Right, modifier) is False
    assert QApplication.focusWidget() is left


def test_an_arrow_move_lights_the_targets_keyboard_ring(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(340, 120)
    left = _button(window, 10, 10)
    right = _button(window, 230, 10)
    install_arrow_rows(window, [ArrowRow(left, right)])
    _activate(window)
    left.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(left, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is right
    assert right.property("keyboardFocused") is True


def test_a_walk_down_a_list_brings_the_target_into_view(qtbot):
    """A focus move inside a scroll area must scroll: a row focused below the
    viewport is a ring nobody can see."""
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(240, 120)
    scroll = QScrollArea()
    host = QWidget()
    column = QVBoxLayout(host)
    buttons = []
    for index in range(12):
        button = QPushButton(f"b{index}")
        column.addWidget(button)
        buttons.append(button)
    scroll.setWidget(host)
    scroll.setWidgetResizable(True)
    outer = QVBoxLayout(window)
    outer.addWidget(scroll)
    install_arrow_rows(window, [ArrowRow(button) for button in buttons])
    _activate(window)
    assert scroll.verticalScrollBar().value() == 0
    buttons[0].setFocus(Qt.FocusReason.TabFocusReason)
    for _ in range(8):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Down)
    focused = QApplication.focusWidget()
    assert focused is buttons[8]
    viewport = scroll.viewport()
    assert viewport.rect().contains(
        focused.mapTo(viewport, focused.rect().center()))
    assert scroll.verticalScrollBar().value() > 0

