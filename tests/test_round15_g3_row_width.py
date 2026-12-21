"""Reminder rows track the viewport width as the scrollbar comes and goes."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tests.test_round15_g2_scrollbar import _items, _rect_in
from config import APP_CONFIG
from ui.widgets.reminder_card import ReminderCard


def _assert_rows_fit(card):
    viewport = card.rows_scroll.viewport()
    for row in card._rows:
        rect = _rect_in(row, viewport)
        assert rect.left() >= 0
        assert rect.right() < viewport.width()
        assert abs(rect.left() - (viewport.width() - 1 - rect.right())) <= 1


def _assert_both_border_edges_paint(row):
    image = row.grab().toImage()
    ink = QColor(APP_CONFIG.current_palette["CALENDAR_BORDER_COLOR"]).rgb()
    guard = max(3, round(3 * image.devicePixelRatio()))
    middle = range(image.height() // 3, 2 * image.height() // 3)
    assert any(image.pixel(x, y) == ink for x in range(guard) for y in middle)
    assert any(image.pixel(x, y) == ink
               for x in range(image.width() - guard, image.width()) for y in middle)


def test_rows_refit_in_the_same_pass_as_scrollbar_transitions(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    now, all_items = _items(10)
    active = list(all_items)
    card.reconcile(active, now)
    card.show()
    QApplication.processEvents()
    initial_width = card.width()

    def remove(ids):
        active[:] = [item for item in active if item.ids != tuple(ids)]
        card.reconcile(active, now)

    card.acknowledge_requested.connect(remove)
    _assert_rows_fit(card)
    for count in range(9, 1, -1):
        row = card._rows[-1]
        card.rows_scroll.ensureWidgetVisible(row, 0, 0)
        QApplication.processEvents()
        QTest.mouseClick(row.ack_button, Qt.MouseButton.LeftButton)
        assert len(card._rows) == count
        assert card.width() == initial_width
        _assert_rows_fit(card)
        QApplication.processEvents()
        _assert_rows_fit(card)
        if count == 5:
            _assert_both_border_edges_paint(card._rows[0])
    for count in range(3, 11):
        card.reconcile(all_items[:count], now)
        assert card.width() == initial_width
        _assert_rows_fit(card)
        QApplication.processEvents()
        _assert_rows_fit(card)
