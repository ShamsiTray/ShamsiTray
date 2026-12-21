"""A reminder list keeps its viewport anchor through row changes."""

import datetime

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tests.test_round15_g2_scrollbar import _items
from tests.test_reminder_wiring import (FAKE_NOW, FAKE_TODAY, _due_event,
                                        _snooze_by_menu, make_tray)  # noqa: F401
from ui.widgets.reminder_card import ReminderCard, SnoozeConfirmation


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
