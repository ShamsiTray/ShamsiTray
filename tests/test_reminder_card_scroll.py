"""Reminder rows beside the scrollbar: reachable controls, fitted width, and a stable viewport anchor."""

import datetime

import jdatetime
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from core.reminder_engine import CollapsedDue
from tests.test_reminder_wiring import (FAKE_NOW, FAKE_TODAY, _due_event,
                                        _snooze_by_menu, make_tray)  # noqa: F401
from ui.widgets.reminder_card import ReminderCard, SnoozeConfirmation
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


def _top_visible(card):
    viewport = card.rows_scroll.viewport()
    return next(row for row in card._rows
                if row.mapTo(viewport, QPoint()).y() + row.height() > 0)


def _scroll_to_middle(card, qtbot):
    bar = card.rows_scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=QPoint(bar.width() // 2,
                                                               bar.height() * 3 // 4))
    for _ in range(50):
        if bar.value() <= bar.maximum() // 2:
            break
        QTest.keyClick(bar, Qt.Key.Key_Up)
    QApplication.processEvents()
    assert 0 < bar.value() <= bar.maximum() // 2
    return bar


def test_dismissing_a_visible_row_keeps_the_viewport_anchor(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    now, items = _items(12)
    active = list(items)
    card.reconcile(active, now)
    card.show()
    QApplication.processEvents()
    _scroll_to_middle(card, qtbot)
    anchor = _top_visible(card)
    viewport = card.rows_scroll.viewport()
    top = anchor.mapTo(viewport, QPoint()).y()
    target = next(row for row in card._rows if row is not anchor
                  and 0 <= row.mapTo(viewport, QPoint()).y()
                  and row.mapTo(viewport, QPoint()).y() + row.height() <= viewport.height())
    assert QApplication.widgetAt(target.ack_button.mapToGlobal(
        target.ack_button.rect().center())) is target.ack_button

    def remove(ids):
        active[:] = [item for item in active if item.ids != tuple(ids)]
        card.reconcile(active, now)

    card.acknowledge_requested.connect(remove)
    QTest.mouseClick(target.ack_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert anchor in card._rows
    assert anchor.mapTo(viewport, QPoint()).y() == top


def test_dismissing_the_top_row_keeps_its_successor_at_the_same_position(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    now, items = _items(12)
    active = list(items)
    card.reconcile(active, now)
    card.show()
    QApplication.processEvents()
    bar = _scroll_to_middle(card, qtbot)
    viewport = card.rows_scroll.viewport()
    for _ in range(20):
        anchor = _top_visible(card)
        button_pos = anchor.ack_button.mapTo(viewport, QPoint())
        if viewport.rect().contains(button_pos):
            break
        QTest.keyClick(bar, Qt.Key.Key_Up)
        QApplication.processEvents()
    anchor = _top_visible(card)
    position = anchor.mapTo(viewport, QPoint()).y()
    button_pos = anchor.ack_button.mapTo(viewport, QPoint())
    assert viewport.rect().contains(button_pos)
    assert viewport.rect().contains(button_pos + anchor.ack_button.rect().bottomRight())
    assert QApplication.widgetAt(anchor.ack_button.mapToGlobal(
        anchor.ack_button.rect().center())) is anchor.ack_button
    next_row = card._rows[card._rows.index(anchor) + 1]

    def remove(ids):
        active[:] = [item for item in active if item.ids != tuple(ids)]
        card.reconcile(active, now)

    card.acknowledge_requested.connect(remove)
    QTest.mouseClick(anchor.ack_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert next_row.mapTo(viewport, QPoint()).y() == position


def test_snooze_undo_expiry_and_new_arrival_keep_anchor(make_tray, monkeypatch, qtbot):  # noqa: F811
    events = {}
    for n in range(12):
        day = FAKE_TODAY + datetime.timedelta(days=n)
        events[day.strftime("%Y-%m-%d")] = _due_event(
            reminder={"days_before": n, "time": "09:00"}, text=f"Event {n}")
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 3000)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    _scroll_to_middle(card, qtbot)
    viewport = card.rows_scroll.viewport()
    anchor = _top_visible(card)
    top = anchor.mapTo(viewport, QPoint()).y()

    def visible_other():
        return next(row for row in card._rows if row is not anchor
                    and 0 <= row.mapTo(viewport, QPoint()).y()
                    and row.mapTo(viewport, QPoint()).y() + row.height() <= viewport.height())

    QTest.mouseClick(visible_other().ack_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert anchor.mapTo(viewport, QPoint()).y() == top
    _snooze_by_menu(visible_other(), card, qtbot)
    line = next(entry for entry in card._entries if isinstance(entry, SnoozeConfirmation))
    assert anchor.mapTo(viewport, QPoint()).y() == top
    QTest.mouseClick(line.undo_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert anchor.mapTo(viewport, QPoint()).y() == top
    _snooze_by_menu(visible_other(), card, qtbot)
    qtbot.waitUntil(lambda: not any(isinstance(entry, SnoozeConfirmation)
                                    for entry in card._entries), timeout=6000)
    assert anchor.mapTo(viewport, QPoint()).y() == top
    day = FAKE_TODAY + datetime.timedelta(days=12)
    assert icon.event_service.add(day, "New event", reminder={"days_before": 12, "time": "12:00"})
    QApplication.processEvents()
    assert anchor.mapTo(viewport, QPoint()).y() == top
    icon._on_minute_tick_reminders()
    QApplication.processEvents()
    assert anchor.mapTo(viewport, QPoint()).y() == top


def test_removing_at_the_bottom_clamps_only_to_the_new_range(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    now, items = _items(12)
    active = list(items)
    card.reconcile(active, now)
    card.show()
    QApplication.processEvents()
    bar = card.rows_scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    QTest.keyClick(bar, Qt.Key.Key_End)
    QApplication.processEvents()
    assert bar.value() == bar.maximum()
    old_maximum = bar.maximum()

    def remove(ids):
        active[:] = [item for item in active if item.ids != tuple(ids)]
        card.reconcile(active, now)

    card.acknowledge_requested.connect(remove)
    QTest.mouseClick(card._rows[-1].ack_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert bar.maximum() < old_maximum
    assert bar.value() == bar.maximum()


def test_snoozing_top_row_keeps_the_next_row_stable(make_tray, monkeypatch, qtbot):  # noqa: F811
    events = {}
    for n in range(12):
        day = FAKE_TODAY + datetime.timedelta(days=n)
        events[day.strftime("%Y-%m-%d")] = _due_event(
            reminder={"days_before": n, "time": "09:00"}, text=f"Event {n}")
    icon = make_tray(events)
    monkeypatch.setattr(icon, "_reminder_now", lambda: FAKE_NOW)
    monkeypatch.setattr(ReminderCard, "SNOOZE_CONFIRMATION_MS", 3000)
    icon._on_reminder_startup_check()
    card = icon.reminder_card
    QApplication.processEvents()
    bar = _scroll_to_middle(card, qtbot)
    viewport = card.rows_scroll.viewport()
    for _ in range(20):
        anchor = _top_visible(card)
        pos = anchor.snooze_button.mapTo(viewport, QPoint())
        if (viewport.rect().contains(pos)
                and viewport.rect().contains(pos + anchor.snooze_button.rect().bottomRight())):
            break
        QTest.keyClick(bar, Qt.Key.Key_Up)
        QApplication.processEvents()
    anchor = _top_visible(card)
    assert QApplication.widgetAt(anchor.snooze_button.mapToGlobal(
        anchor.snooze_button.rect().center())) is anchor.snooze_button
    successor = card._rows[card._rows.index(anchor) + 1]
    top = anchor.mapTo(viewport, QPoint()).y()
    successor_y = successor.mapTo(viewport, QPoint()).y()
    _snooze_by_menu(anchor, card, qtbot)
    line = next(entry for entry in card._entries if isinstance(entry, SnoozeConfirmation))
    assert line.mapTo(viewport, QPoint()).y() == top
    assert successor.mapTo(viewport, QPoint()).y() == successor_y
    QTest.mouseClick(line.undo_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    restored = _top_visible(card)
    assert restored.mapTo(viewport, QPoint()).y() == top
    _snooze_by_menu(restored, card, qtbot)
    qtbot.waitUntil(lambda: not any(isinstance(entry, SnoozeConfirmation)
                                    for entry in card._entries), timeout=6000)
    assert successor.mapTo(viewport, QPoint()).y() == top
