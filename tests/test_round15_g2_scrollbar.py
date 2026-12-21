"""Reminder row controls remain reachable beside the scrollbar."""

import datetime

import jdatetime
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from core.reminder_engine import CollapsedDue
from ui.widgets.reminder_card import ReminderCard
from utils.ui_helpers import scrollbar_stylesheet


def _items(count):
    day = jdatetime.date.today()
    now = datetime.datetime.combine(day.togregorian(), datetime.time(9))
    return now, [
        CollapsedDue(f"event-{i}", day, f"Reminder {i}", now, 0, (f"event-{i}",))
        for i in range(count)
    ]


def _rect_in(widget, ancestor):
    return QRect(widget.mapTo(ancestor, QPoint()), widget.size())


def test_scrolled_card_reserves_space_for_its_row_actions(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    now, items = _items(10)
    card.reconcile(items, now)
    card.show()
    QApplication.processEvents()
    scroll = card.rows_scroll
    bar = scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.isVisible() and bar.maximum() > 0)
    viewport = _rect_in(scroll.viewport(), card)
    rail = _rect_in(bar, card)
    received = []
    card.acknowledge_requested.connect(received.append)
    for row in card._rows:
        scroll.ensureWidgetVisible(row, 0, 0)
        QApplication.processEvents()
        for button in (row.ack_button, row.snooze_button, row.jump_button):
            bounds = _rect_in(button, card)
            assert viewport.contains(bounds)
            assert not rail.intersects(bounds)
        QTest.mouseClick(row.ack_button, Qt.MouseButton.LeftButton)
        assert received[-1] == list(row.ids)
    assert len(received) == 10
    assert viewport.left() - rail.right() - 1 >= 4
    assert bar.styleSheet() == scrollbar_stylesheet(APP_CONFIG.get_current_palette())


def test_short_card_has_no_scrollbar_or_extra_gap(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    now, items = _items(3)
    card.reconcile(items, now)
    card.show()
    QApplication.processEvents()
    scroll = card.rows_scroll
    assert scroll.verticalScrollBar().maximum() == 0
    assert not scroll.verticalScrollBar().isVisible()
    assert scroll.viewport().geometry() == scroll.rect()
    viewport = _rect_in(scroll.viewport(), card)
    assert all(viewport.contains(_rect_in(row.ack_button, card)) for row in card._rows)


def test_scrollbar_gap_follows_remove_and_add(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    now, all_items = _items(10)
    active = list(all_items)
    card.reconcile(active, now)
    card.show()
    QApplication.processEvents()

    def remove(ids):
        active[:] = [item for item in active if item.ids != tuple(ids)]
        card.reconcile(active, now)

    card.acknowledge_requested.connect(remove)
    for _ in range(7):
        QTest.mouseClick(card._rows[0].ack_button, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
    assert len(active) == 3
    qtbot.waitUntil(lambda: card.rows_scroll.verticalScrollBar().maximum() == 0)
    assert card.rows_scroll.viewport().geometry() == card.rows_scroll.rect()
    card.reconcile(all_items, now)
    qtbot.waitUntil(lambda: card.rows_scroll.verticalScrollBar().maximum() > 0)
    rail = _rect_in(card.rows_scroll.verticalScrollBar(), card)
    viewport = _rect_in(card.rows_scroll.viewport(), card)
    assert viewport.left() - rail.right() - 1 >= 4
