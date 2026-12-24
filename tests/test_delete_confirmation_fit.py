"""Long-event delete confirmations stay inside their host."""

import jdatetime
import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


SAMPLES = [
    "Event",
    "One\nTwo\nThree",
    "\n".join(str(i) for i in range(8)),
    "\n".join(str(i) for i in range(50)),
    "X" * 500,
    "قرار meeting\nNext رویداد\nLine 3",
    "First\n\nThird",
]


@pytest.mark.parametrize("text", SAMPLES, ids=["one", "three", "eight", "fifty",
                                               "long-token", "mixed", "empty-line"])
def test_calendar_delete_confirmation_fits_for_many_lines(tray, qtbot, text):
    day = jdatetime.date.today()
    assert tray.event_service.add(day, text)
    calendar = tray.calendar_widget
    calendar.show()
    calendar.go_to_date(day.year, day.month, day.day)
    QApplication.processEvents()
    cell = next(cell for row in calendar.day_labels for cell in row if cell.jalali_date == day)
    cell.setFocus(Qt.FocusReason.TabFocusReason)
    timer = QTimer(calendar)
    timer.setSingleShot(True)

    def choose_delete():
        menu = QApplication.activePopupWidget()
        action = next(action for action in menu.actions()
                      if getattr(action, "defaultWidget", lambda: None)() is not None
                      and action.defaultWidget().accessibleName() == "حذف رویداد")
        menu.setActiveAction(action)
        QTest.keyClick(menu, Qt.Key.Key_Return)

    timer.timeout.connect(choose_delete)
    timer.start(50)
    QTest.keyClick(cell, Qt.Key.Key_Menu)
    qtbot.waitUntil(calendar._remove_overlay.isVisible)
    card = calendar._remove_overlay
    assert calendar.rect().adjusted(12, 12, -12, -12).contains(card.geometry())
    assert card.title_label.isVisible()
    assert card.message_label.isVisible()
    for button in card.buttons:
        assert button.isVisible() and card.rect().contains(button.geometry())
    preview = card.detail_label.text()
    assert len(preview.splitlines()) <= 8
    if len(text.splitlines()) > 8 or len(text) > 400:
        assert preview.endswith("...")
    # The bounded preview fits its host, so nothing in it is scrolled away.
    assert card._event_preview_scroll.verticalScrollBar().maximum() == 0


def test_calendar_delete_preview_scrolls_only_when_even_two_lines_do_not_fit(tray):
    day = jdatetime.date.today()
    assert tray.event_service.add(day, "\n".join(str(i) for i in range(50)))
    calendar = tray.calendar_widget
    calendar.show()
    QApplication.processEvents()
    card = calendar._remove_overlay
    card.set_message("این رویداد حذف شود؟")
    # The card's fixed rows leave this much room for the preview; the two-line
    # floor no longer fits, so the preview area itself has to scroll.
    card.set_event_preview("\n".join(str(i) for i in range(50)), 240)
    calendar._present_overlay(card)
    QApplication.processEvents()
    scroll = card._event_preview_scroll
    assert scroll.verticalScrollBar().maximum() > 0
    assert card.detail_label.text().endswith("...")
    for button in card.buttons:
        assert button.isVisible() and card.rect().contains(button.geometry())


def test_calendar_delete_preview_resets_between_events(tray, qtbot):
    day = jdatetime.date.today()
    assert tray.event_service.add(day, "\n".join(str(i) for i in range(8)))
    calendar = tray.calendar_widget
    calendar.show()
    calendar.go_to_date(day.year, day.month, day.day)
    QApplication.processEvents()
    card = calendar._remove_overlay
    card.set_message("این رویداد حذف شود؟")
    card.set_event_preview("\n".join(str(i) for i in range(8)), calendar.height() - 24)
    calendar._present_overlay(card)
    QApplication.processEvents()
    long_height = card.height()
    card.set_event_preview("یک خط", calendar.height() - 24)
    calendar._present_overlay(card)
    QApplication.processEvents()
    assert card.height() < long_height
    assert card.detail_label.text() == "یک خط"
    assert card._event_preview_scroll.verticalScrollBar().maximum() == 0
    # The plain detail shape still works after the preview host was used.
    card.set_detail("متن دیگری")
    assert card.detail_label.isVisible()
    assert card.detail_label.text() == "متن دیگری"
    assert card._event_preview_scroll is None


@pytest.mark.parametrize("text", SAMPLES, ids=["one", "three", "eight", "fifty",
                                               "long-token", "mixed", "empty-line"])
def test_manager_delete_confirmation_fits_its_parent(tray, qtbot, text):
    day = jdatetime.date.today()
    assert tray.event_service.add(day, text)
    tray._open_event_manager()
    manager = tray.event_manager_window
    qtbot.waitUntil(lambda: bool(manager._rows))
    result = []
    timer = QTimer(manager)
    timer.setSingleShot(True)

    def inspect():
        dialog = QApplication.activeModalWidget()
        parent_origin = manager.mapToGlobal(manager.rect().topLeft())
        within = manager.rect().adjusted(12, 12, -12, -12)
        within.translate(parent_origin)
        preview = dialog.detail_label.text()
        result.append((within.contains(dialog.geometry()),
                       all(button.isVisible() and dialog.rect().contains(button.geometry())
                           for button in dialog.buttons),
                       dialog.title_label.isVisible() and dialog.message_label.isVisible(),
                       len(preview.splitlines()) <= 8,
                       not (len(text.splitlines()) > 8 or len(text) > 400)
                       or preview.endswith("...")))
        QTest.mouseClick(dialog.cancel_button, Qt.MouseButton.LeftButton)

    timer.timeout.connect(inspect)
    timer.start(50)
    QTest.mouseClick(manager._rows[0].delete_button, Qt.MouseButton.LeftButton)
    assert result == [(True, True, True, True, True)]
