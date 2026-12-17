"""Each surface's declared arrow lines, pinned per surface.

The foundation itself (rows, edge consumption, vertical nearest-centre) is
pinned in ``test_arrow_navigation``; these tests are the per-surface maps. A
row is declared visually left to right, so Left always moves toward the
visually left neighbour whatever the window's layout direction is.
"""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import datetime

import jdatetime

from core import reminder_engine as engine
from ui.windows.calendar_window import PersianCalendarWidget
from ui.windows.converter_window import DateConverterWindow
from ui.windows.date_distance_window import DateDistanceWindow
from ui.windows.event_manager_window import EventManagerWindow
from ui.windows.holiday_viewer_window import HolidayViewerWindow
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.widgets.event_input import EventInputWidget
from ui.widgets.go_to_date import GoToDateWindow
from ui.widgets.reminder_card import ReminderCard, SnoozeConfirmation
from utils.date_utils import to_persian_digits
from utils.ui_helpers import KEYBOARD_FOCUS_PROPERTY


def _activate(widget):
    widget.show()
    QApplication.setActiveWindow(widget)


def _assert_step(qtbot, start, key, expected):
    start.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(start.hasFocus)
    QTest.keyClick(start, key)
    assert QApplication.focusWidget() is expected


def _widgets(members):
    """A map accessor's widgets, in the order it declared them."""
    return [member.widget for member in members]


def _assert_card_step(qtbot, card, start, key, expected):
    """A step on the reminder card.

    The card is a show-without-activating tooltip window, and the offscreen
    platform refuses to activate it once the window that had activation is
    gone - so ``QApplication.focusWidget()`` stays None even though the walk
    ran. The window's own focus widget is the same verdict, and the key still
    reaches the surface through its event filter.
    """
    start.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(lambda: card.focusWidget() is start)
    QTest.keyClick(start, key)
    assert card.focusWidget() is expected


@pytest.fixture
def calendar(qtbot):
    widget = PersianCalendarWidget({}, {})
    qtbot.addWidget(widget)
    _activate(widget)
    return widget


# (from, key, to) - the calendar popup's two lines, as the map states them.
CALENDAR_EDGES = [
    ("left_arrow_btn", Qt.Key.Key_Left, "left_arrow_btn"),
    ("left_arrow_btn", Qt.Key.Key_Right, "month_year_control"),
    ("left_arrow_btn", Qt.Key.Key_Up, "left_arrow_btn"),
    ("left_arrow_btn", Qt.Key.Key_Down, "gregorian_date_label"),
    ("month_year_control", Qt.Key.Key_Left, "left_arrow_btn"),
    ("month_year_control", Qt.Key.Key_Right, "right_arrow_btn"),
    ("month_year_control", Qt.Key.Key_Up, "month_year_control"),
    ("month_year_control", Qt.Key.Key_Down, "today_btn"),
    ("right_arrow_btn", Qt.Key.Key_Left, "month_year_control"),
    ("right_arrow_btn", Qt.Key.Key_Right, "right_arrow_btn"),
    ("right_arrow_btn", Qt.Key.Key_Up, "right_arrow_btn"),
    ("right_arrow_btn", Qt.Key.Key_Down, "today_btn"),
    ("gregorian_date_label", Qt.Key.Key_Left, "gregorian_date_label"),
    ("gregorian_date_label", Qt.Key.Key_Right, "today_btn"),
    ("gregorian_date_label", Qt.Key.Key_Up, "left_arrow_btn"),
    ("gregorian_date_label", Qt.Key.Key_Down, "gregorian_date_label"),
    ("today_btn", Qt.Key.Key_Left, "gregorian_date_label"),
    ("today_btn", Qt.Key.Key_Right, "today_btn"),
    ("today_btn", Qt.Key.Key_Up, "right_arrow_btn"),
    ("today_btn", Qt.Key.Key_Down, "today_btn"),
]


@pytest.mark.parametrize("start,key,target", CALENDAR_EDGES)
def test_calendar_popup_arrow_map(calendar, qtbot, start, key, target):
    _assert_step(qtbot, getattr(calendar, start), key, getattr(calendar, target))


def test_calendar_arrow_move_arms_the_keyboard_ring(calendar, qtbot):
    """An arrow move is a keyboard move: the target wears its ring, exactly
    as a Tab move would leave it."""
    today = calendar.today_btn
    calendar.gregorian_date_label.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(calendar.gregorian_date_label.hasFocus)
    QTest.keyClick(calendar.gregorian_date_label, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is today
    assert today.property("keyboardFocused") is True


@pytest.fixture
def converter(qtbot):
    """A converted converter: its result lines exist only after a conversion
    that moved the date off today (the elapsed span hides on today)."""
    window = DateConverterWindow()
    qtbot.addWidget(window)
    _activate(window)
    window.year_input.setText("۱۴۰۰")
    window.month_combo.setCurrentIndex(0)
    window.day_combo.setCurrentText("۱۵")
    window.convert_button.click()
    qtbot.waitUntil(window.output_widget.isVisible)
    return window


# (from, key, to) - the converter's five declared lines, as the map states them.
CONVERTER_EDGES = [
    ("title_bar.minimize_button", Qt.Key.Key_Left, "title_bar.minimize_button"),
    ("title_bar.minimize_button", Qt.Key.Key_Right, "title_bar.exit_button"),
    ("title_bar.minimize_button", Qt.Key.Key_Up, "title_bar.minimize_button"),
    ("title_bar.minimize_button", Qt.Key.Key_Down, "convert_button"),
    ("title_bar.exit_button", Qt.Key.Key_Left, "title_bar.minimize_button"),
    ("title_bar.exit_button", Qt.Key.Key_Right, "title_bar.exit_button"),
    ("title_bar.exit_button", Qt.Key.Key_Up, "title_bar.exit_button"),
    ("title_bar.exit_button", Qt.Key.Key_Down, "convert_button"),
    ("convert_button", Qt.Key.Key_Left, "convert_button"),
    ("convert_button", Qt.Key.Key_Right, "convert_button"),
    ("convert_button", Qt.Key.Key_Up, "month_combo"),
    ("convert_button", Qt.Key.Key_Down, "gregorian_date_value_1"),
    ("jalali_date_value_1", Qt.Key.Key_Left, "jalali_date_value_1"),
    ("jalali_date_value_1", Qt.Key.Key_Right, "gregorian_date_value_1"),
    ("jalali_date_value_1", Qt.Key.Key_Up, "convert_button"),
    ("jalali_date_value_1", Qt.Key.Key_Down, "jalali_date_value_2"),
    ("gregorian_date_value_1", Qt.Key.Key_Left, "jalali_date_value_1"),
    ("gregorian_date_value_1", Qt.Key.Key_Right, "gregorian_date_value_1"),
    ("gregorian_date_value_1", Qt.Key.Key_Up, "convert_button"),
    ("gregorian_date_value_1", Qt.Key.Key_Down, "gregorian_date_value_2"),
    ("jalali_date_value_2", Qt.Key.Key_Left, "jalali_date_value_2"),
    ("jalali_date_value_2", Qt.Key.Key_Right, "gregorian_date_value_2"),
    ("jalali_date_value_2", Qt.Key.Key_Up, "jalali_date_value_1"),
    ("jalali_date_value_2", Qt.Key.Key_Down, "elapsed_text"),
    ("gregorian_date_value_2", Qt.Key.Key_Left, "jalali_date_value_2"),
    ("gregorian_date_value_2", Qt.Key.Key_Right, "gregorian_date_value_2"),
    ("gregorian_date_value_2", Qt.Key.Key_Up, "gregorian_date_value_1"),
    ("gregorian_date_value_2", Qt.Key.Key_Down, "elapsed_text"),
    ("elapsed_text", Qt.Key.Key_Left, "elapsed_text"),
    ("elapsed_text", Qt.Key.Key_Right, "elapsed_text"),
    ("elapsed_text", Qt.Key.Key_Up, "gregorian_date_value_2"),
    ("elapsed_text", Qt.Key.Key_Down, "elapsed_text"),
]


@pytest.mark.parametrize("start,key,target", CONVERTER_EDGES)
def test_converter_arrow_map(converter, qtbot, start, key, target):
    _start = _get_path(converter, start)
    _target = _get_path(converter, target)
    _assert_step(qtbot, _start, key, _target)


def test_converter_convert_is_a_dead_end_before_the_first_result(qtbot):
    """The result rows do not exist yet, so ↓ from «تبدیل» stays put instead of
    arming a ring on a hidden label."""
    window = DateConverterWindow()
    qtbot.addWidget(window)
    _activate(window)
    window.convert_button.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(window.convert_button.hasFocus)
    QTest.keyClick(window.convert_button, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is window.convert_button
    assert window.gregorian_date_value_1.property("keyboardFocused") is not True


def test_converter_arrow_move_arms_the_keyboard_ring(converter, qtbot):
    target = converter.elapsed_text
    converter.gregorian_date_value_2.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(converter.gregorian_date_value_2.hasFocus)
    QTest.keyClick(converter.gregorian_date_value_2, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is target
    assert target.property("keyboardFocused") is True


def _get_path(obj, dotted):
    for part in dotted.split("."):
        obj = getattr(obj, part)
    return obj


@pytest.fixture
def go_to_date(qtbot):
    window = GoToDateWindow()
    qtbot.addWidget(window)
    _activate(window)
    return window


# (from, key, to) - «لغو» · «تأیید», and no line above or below.
GO_TO_DATE_EDGES = [
    ("cancel_button", Qt.Key.Key_Left, "cancel_button"),
    ("cancel_button", Qt.Key.Key_Right, "confirm_button"),
    ("cancel_button", Qt.Key.Key_Up, "cancel_button"),
    ("cancel_button", Qt.Key.Key_Down, "cancel_button"),
    ("confirm_button", Qt.Key.Key_Left, "cancel_button"),
    ("confirm_button", Qt.Key.Key_Right, "confirm_button"),
    ("confirm_button", Qt.Key.Key_Up, "confirm_button"),
    ("confirm_button", Qt.Key.Key_Down, "confirm_button"),
]


@pytest.mark.parametrize("start,key,target", GO_TO_DATE_EDGES)
def test_go_to_date_arrow_map(go_to_date, qtbot, start, key, target):
    _assert_step(qtbot, getattr(go_to_date, start), key,
                 getattr(go_to_date, target))


@pytest.fixture
def confirm_dialog(qtbot):
    dialog = ConfirmDialog(None, "Delete?", "Confirm deletion", danger=True)
    qtbot.addWidget(dialog)
    _activate(dialog)
    return dialog


# (from, key, to) - «انصراف» · «تأیید» (the leading action sits on the right).
CONFIRM_EDGES = [
    ("cancel_button", Qt.Key.Key_Left, "cancel_button"),
    ("cancel_button", Qt.Key.Key_Right, "confirm_button"),
    ("confirm_button", Qt.Key.Key_Left, "cancel_button"),
    ("confirm_button", Qt.Key.Key_Right, "confirm_button"),
]


@pytest.mark.parametrize("start,key,target", CONFIRM_EDGES)
def test_confirm_dialog_arrow_map(confirm_dialog, qtbot, start, key, target):
    _assert_step(qtbot, getattr(confirm_dialog, start), key,
                 getattr(confirm_dialog, target))


@pytest.fixture
def distance(qtbot):
    window = DateDistanceWindow()
    qtbot.addWidget(window)
    _activate(window)
    for row, (year, month, day) in ((window.from_row, (1382, 6, 2)),
                                    (window.to_row, (1388, 2, 22))):
        row.year_input.setText(to_persian_digits(year))
        row.month_combo.setCurrentIndex(month - 1)
        row.day_combo.setCurrentIndex(day - 1)
    qtbot.waitUntil(window.result_weeks.isVisible)
    return window


# (from, key, to) - the caption pair over the result column; the four result
# lines are the documented example's four readings.
DISTANCE_EDGES = [
    ("title_bar.minimize_button", Qt.Key.Key_Left, "title_bar.minimize_button"),
    ("title_bar.minimize_button", Qt.Key.Key_Right, "title_bar.exit_button"),
    ("title_bar.minimize_button", Qt.Key.Key_Up, "title_bar.minimize_button"),
    ("title_bar.minimize_button", Qt.Key.Key_Down, "hero_row"),
    ("title_bar.exit_button", Qt.Key.Key_Left, "title_bar.minimize_button"),
    ("title_bar.exit_button", Qt.Key.Key_Right, "title_bar.exit_button"),
    ("title_bar.exit_button", Qt.Key.Key_Up, "title_bar.exit_button"),
    ("title_bar.exit_button", Qt.Key.Key_Down, "hero_row"),
    ("hero_row", Qt.Key.Key_Left, "hero_row"),
    ("hero_row", Qt.Key.Key_Right, "hero_row"),
    ("hero_row", Qt.Key.Key_Up, "title_bar.minimize_button"),
    ("hero_row", Qt.Key.Key_Down, "result_breakdown"),
    ("result_breakdown", Qt.Key.Key_Left, "result_breakdown"),
    ("result_breakdown", Qt.Key.Key_Right, "result_breakdown"),
    ("result_breakdown", Qt.Key.Key_Up, "hero_row"),
    ("result_breakdown", Qt.Key.Key_Down, "result_months"),
    ("result_months", Qt.Key.Key_Left, "result_months"),
    ("result_months", Qt.Key.Key_Right, "result_months"),
    ("result_months", Qt.Key.Key_Up, "result_breakdown"),
    ("result_months", Qt.Key.Key_Down, "result_weeks"),
    ("result_weeks", Qt.Key.Key_Left, "result_weeks"),
    ("result_weeks", Qt.Key.Key_Right, "result_weeks"),
    ("result_weeks", Qt.Key.Key_Up, "result_months"),
    ("result_weeks", Qt.Key.Key_Down, "result_weeks"),
    ("copy_all_button", Qt.Key.Key_Left, "copy_all_button"),
    ("copy_all_button", Qt.Key.Key_Right, "copy_all_button"),
    ("copy_all_button", Qt.Key.Key_Up, "copy_all_button"),
    ("copy_all_button", Qt.Key.Key_Down, "copy_all_button"),
]


@pytest.mark.parametrize("start,key,target", DISTANCE_EDGES)
def test_distance_window_arrow_map(distance, qtbot, start, key, target):
    _assert_step(qtbot, _get_path(distance, start), key,
                 _get_path(distance, target))


def test_distance_hidden_result_lines_are_skipped(distance, qtbot):
    """Equal dates hide the whole column, so the caption's ↓ has nowhere to
    land and focus stays on the chrome line."""
    distance.to_row.year_input.setText(to_persian_digits(1382))
    distance.to_row.month_combo.setCurrentIndex(5)
    distance.to_row.day_combo.setCurrentIndex(1)
    assert distance.hero_row.isHidden()
    _assert_step(qtbot, distance.title_bar.exit_button, Qt.Key.Key_Down,
                 distance.title_bar.exit_button)


def test_distance_hero_row_never_climbs_onto_copy_all(distance, qtbot):
    """A one-day answer shows the hero line alone: ↓ from it stays put
    instead of skipping the hidden secondary lines into the corner button."""
    distance.to_row.year_input.setText(to_persian_digits(1382))
    distance.to_row.month_combo.setCurrentIndex(5)
    distance.to_row.day_combo.setCurrentIndex(2)
    assert distance.hero_row.isVisible()
    assert distance.result_weeks.isHidden()
    assert distance.copy_all_button.isVisible()
    _assert_step(qtbot, distance.hero_row, Qt.Key.Key_Down, distance.hero_row)
    _assert_step(qtbot, distance.hero_row, Qt.Key.Key_Up,
                 distance.title_bar.minimize_button)


@pytest.fixture
def holiday_viewer(qtbot):
    # Three years so the stepper's both ends are live; opening on the middle
    # one is what makes both buttons focusable (the newest year disables «سال
    # بعد», which is why the disabled end is its own test below).
    year = jdatetime.date.today().year
    window = HolidayViewerWindow({year: {}, year - 1: {}, year - 2: {}})
    qtbot.addWidget(window)
    _activate(window)
    window.year_combo.setCurrentIndex(1)
    return window


# (from, key, to) - the caption bar is the only declared line: «سال بعد» ·
# «سال قبل» · minimize · close. The year combo between the stepper buttons is
# in no line, so «سال بعد» steps straight across it to «سال قبل».
HOLIDAY_EDGES = [
    ("next_year_btn", Qt.Key.Key_Left, "next_year_btn"),
    ("next_year_btn", Qt.Key.Key_Right, "prev_year_btn"),
    ("next_year_btn", Qt.Key.Key_Up, "next_year_btn"),
    ("next_year_btn", Qt.Key.Key_Down, "next_year_btn"),
    ("prev_year_btn", Qt.Key.Key_Left, "next_year_btn"),
    ("prev_year_btn", Qt.Key.Key_Right, "title_bar.minimize_button"),
    ("prev_year_btn", Qt.Key.Key_Up, "prev_year_btn"),
    ("prev_year_btn", Qt.Key.Key_Down, "prev_year_btn"),
    ("title_bar.minimize_button", Qt.Key.Key_Left, "prev_year_btn"),
    ("title_bar.minimize_button", Qt.Key.Key_Right, "title_bar.exit_button"),
    ("title_bar.exit_button", Qt.Key.Key_Left, "title_bar.minimize_button"),
    ("title_bar.exit_button", Qt.Key.Key_Right, "title_bar.exit_button"),
]


@pytest.mark.parametrize("start,key,target", HOLIDAY_EDGES)
def test_holiday_viewer_arrow_map(holiday_viewer, qtbot, start, key, target):
    _assert_step(qtbot, _get_path(holiday_viewer, start), key,
                 _get_path(holiday_viewer, target))


def test_holiday_stepper_keeps_its_own_year_and_steps_the_year(
        holiday_viewer, qtbot):
    """Arrows taken by the line never reach the year: «سال بعد» → «سال قبل»
    moves focus across the combo and leaves the year where it was, while the
    button's own click still steps it."""
    combo = holiday_viewer.year_combo
    before = combo.currentData()
    _assert_step(qtbot, holiday_viewer.next_year_btn, Qt.Key.Key_Right,
                 holiday_viewer.prev_year_btn)
    assert combo.currentData() == before
    holiday_viewer.prev_year_btn.click()
    assert combo.currentIndex() == 2


def test_holiday_disabled_stepper_end_is_skipped(holiday_viewer, qtbot):
    """«سال بعد» is disabled on the newest year, so the row walks past it: the
    line is exactly as long as the years it can still reach."""
    holiday_viewer.year_combo.setCurrentIndex(0)
    assert not holiday_viewer.next_year_btn.isEnabled()
    _assert_step(qtbot, holiday_viewer.prev_year_btn, Qt.Key.Key_Right,
                 holiday_viewer.title_bar.minimize_button)
    _assert_step(qtbot, holiday_viewer.prev_year_btn, Qt.Key.Key_Left,
                 holiday_viewer.prev_year_btn)


@pytest.fixture
def manager(tray, qtbot):
    today = jdatetime.date.today()
    for offset, text in enumerate(("خرید", "جلسه", "سفر")):
        tray.add_user_event(today + datetime.timedelta(days=offset + 1), text)
    window = EventManagerWindow(tray)
    qtbot.addWidget(window)
    _activate(window)
    qtbot.waitUntil(lambda: len(window._rows) == 3)
    return window


def _manager_buttons(row):
    return (row.delete_button, row.edit_button)


def test_manager_row_walks_its_own_two_buttons(manager, qtbot):
    """←/→ stay inside one event: «حذف» · «ویرایش», and both ends hold."""
    delete_button, edit_button = _manager_buttons(manager._rows[0])
    _assert_step(qtbot, delete_button, Qt.Key.Key_Right, edit_button)
    _assert_step(qtbot, edit_button, Qt.Key.Key_Left, delete_button)
    _assert_step(qtbot, delete_button, Qt.Key.Key_Left, delete_button)
    _assert_step(qtbot, edit_button, Qt.Key.Key_Right, edit_button)


def test_manager_row_arrow_arms_the_action_ring(manager, qtbot):
    """An arrow walk onto a manager row action lights its keyboard ring: the
    buttons carry the ring mixin and their style has the gated focus rule."""
    delete_button, edit_button = _manager_buttons(manager._rows[0])
    _assert_step(qtbot, delete_button, Qt.Key.Key_Right, edit_button)
    assert edit_button._keyboard_focused is True
    assert bool(edit_button.property(KEYBOARD_FOCUS_PROPERTY)) is True
    assert f'QPushButton[{KEYBOARD_FOCUS_PROPERTY}="true"]:focus' in edit_button.styleSheet()
    _assert_step(qtbot, edit_button, Qt.Key.Key_Left, delete_button)
    assert delete_button._keyboard_focused is True
    assert bool(delete_button.property(KEYBOARD_FOCUS_PROPERTY)) is True
    assert f'QPushButton[{KEYBOARD_FOCUS_PROPERTY}="true"]:focus' in delete_button.styleSheet()


def test_manager_caption_walks_add_minimize_close(manager, qtbot):
    """The caption is one line: «افزودن رویداد» · minimize · close."""
    add = manager.add_button
    minimize = manager.title_bar.minimize_button
    close = manager.title_bar.exit_button
    _assert_step(qtbot, add, Qt.Key.Key_Right, minimize)
    _assert_step(qtbot, minimize, Qt.Key.Key_Right, close)
    _assert_step(qtbot, close, Qt.Key.Key_Right, close)
    _assert_step(qtbot, close, Qt.Key.Key_Left, minimize)
    _assert_step(qtbot, minimize, Qt.Key.Key_Left, add)
    _assert_step(qtbot, add, Qt.Key.Key_Left, add)
    for button in (add, minimize, close):
        _assert_step(qtbot, button, Qt.Key.Key_Up, button)


def test_manager_footer_walks_import_export(manager, qtbot):
    """The footer is its own line: «وارد کردن» · «خروجی گرفتن»."""
    import_button, export_button = manager.import_button, manager.export_button
    _assert_step(qtbot, import_button, Qt.Key.Key_Right, export_button)
    _assert_step(qtbot, export_button, Qt.Key.Key_Left, import_button)
    _assert_step(qtbot, import_button, Qt.Key.Key_Left, import_button)
    _assert_step(qtbot, export_button, Qt.Key.Key_Right, export_button)
    _assert_step(qtbot, export_button, Qt.Key.Key_Down, export_button)


def test_manager_vertical_walks_the_row_grid(manager, qtbot):
    """↑/↓ cross rows, not columns: the caption is above the list and the
    footer below it."""
    first, second = manager._rows[0], manager._rows[1]
    caption = (manager.add_button, manager.title_bar.minimize_button,
               manager.title_bar.exit_button)
    # Down from the caption enters the first event's buttons.
    manager.add_button.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(manager.add_button, Qt.Key.Key_Down)
    assert QApplication.focusWidget() in _manager_buttons(first)
    # Down again reaches the next event, never back to the caption.
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Down)
    assert QApplication.focusWidget() in _manager_buttons(second)
    # Up from the footer enters the last event.
    manager.import_button.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(manager.import_button, Qt.Key.Key_Up)
    assert QApplication.focusWidget() in _manager_buttons(manager._rows[-1])
    # Up from the first event reaches the caption line.
    first.edit_button.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(first.edit_button, Qt.Key.Key_Up)
    assert QApplication.focusWidget() in caption


def test_manager_down_reveals_the_row_it_focuses(tray, qtbot):
    """A walk down a list longer than its viewport must bring each target
    row into view - focus the user cannot see reads as nothing happening."""
    today = jdatetime.date.today()
    for offset in range(14):
        tray.add_user_event(today + datetime.timedelta(days=offset + 1),
                            f"رویداد {offset}")
    window = EventManagerWindow(tray)
    qtbot.addWidget(window)
    _activate(window)
    qtbot.waitUntil(lambda: len(window._rows) == 14)
    viewport = window.scroll_area.viewport()
    window._rows[0].edit_button.setFocus(Qt.FocusReason.TabFocusReason)
    for index in range(1, 9):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Down)
        target = QApplication.focusWidget()
        assert target in _manager_buttons(window._rows[index]), index
        point = target.mapTo(viewport, target.rect().center())
        assert viewport.rect().contains(point), ("the focused row is off screen", index)


REMINDER_NOW = datetime.datetime(2025, 10, 10, 12, 0)


def _card_item(key, day, text="Doctor", hhmm="09:00"):
    """One collapsed card item, folded the way the controller folds a due set."""
    reminder = {"days_before": 0, "time": hhmm}
    fire_at = datetime.datetime.combine(day.togregorian(),
                                        datetime.time(*map(int, hhmm.split(":"))))
    return engine.collapse_due([
        engine.DueReminder(key=key, occurrence=day, text=text, fire_at=fire_at,
                           ack_id=engine.ack_id(key, day, reminder),
                           days_remaining=0)])[0]


@pytest.fixture
def reminder_card(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    _activate(card)
    first = _card_item("0000-07-18", jdatetime.date(1404, 7, 18), text="Doctor")
    second = _card_item("0000-07-19", jdatetime.date(1404, 7, 19), text="Dentist")
    card.reconcile([first, second], REMINDER_NOW)
    qtbot.waitUntil(lambda: card.row_count() == 2)
    return card


def test_reminder_row_walks_its_three_glyphs(reminder_card, qtbot):
    """One line per row: «✕» · «بعداً» · «نمایش در تقویم», ends holding."""
    card = reminder_card
    row = card._rows[0]
    _assert_card_step(qtbot, card, row.ack_button, Qt.Key.Key_Right,
                      row.snooze_button)
    _assert_card_step(qtbot, card, row.snooze_button, Qt.Key.Key_Right,
                      row.jump_button)
    _assert_card_step(qtbot, card, row.jump_button, Qt.Key.Key_Right,
                      row.jump_button)
    _assert_card_step(qtbot, card, row.jump_button, Qt.Key.Key_Left,
                      row.snooze_button)
    _assert_card_step(qtbot, card, row.snooze_button, Qt.Key.Key_Left,
                      row.ack_button)
    _assert_card_step(qtbot, card, row.ack_button, Qt.Key.Key_Left,
                      row.ack_button)
    assert row.ack_button.property("keyboardFocused") is True


def test_reminder_rows_are_a_column_under_the_footer(reminder_card, qtbot):
    """Rows stack downward and «باشه» is the column's last line: nothing sits
    below it."""
    card = reminder_card
    first, second = card._rows[0], card._rows[1]
    _assert_card_step(qtbot, card, first.jump_button, Qt.Key.Key_Down,
                      second.jump_button)
    _assert_card_step(qtbot, card, second.jump_button, Qt.Key.Key_Down,
                      card.ack_all_button)
    _assert_card_step(qtbot, card, card.ack_all_button, Qt.Key.Key_Down,
                      card.ack_all_button)
    card.ack_all_button.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(card.ack_all_button, Qt.Key.Key_Up)
    assert card.focusWidget() in (second.ack_button, second.snooze_button,
                                  second.jump_button)


def test_reminder_single_row_has_no_close_glyph_in_its_line(qtbot):
    """With one row the ✕ leaves (the footer already acks it), so the line is
    «بعداً» · «نمایش در تقویم» and «بعداً» stops on its left."""
    card = ReminderCard()
    qtbot.addWidget(card)
    _activate(card)
    card.reconcile([_card_item("0000-07-18", jdatetime.date(1404, 7, 18))],
                   REMINDER_NOW)
    qtbot.waitUntil(lambda: card.row_count() == 1)
    row = card._rows[0]
    assert row.ack_button.isHidden()
    _assert_card_step(qtbot, card, row.snooze_button, Qt.Key.Key_Left,
                      row.snooze_button)
    _assert_card_step(qtbot, card, row.snooze_button, Qt.Key.Key_Right,
                      row.jump_button)


def test_reminder_inline_snooze_line_is_its_own_dead_end(reminder_card, qtbot):
    """A snoozed row's slot becomes a «بازگردانی» line: one member, so ←/→ do
    nothing and ↓ still reaches the row below."""
    row = reminder_card._rows[0]
    reminder_card.begin_snooze_confirmation(
        REMINDER_NOW + datetime.timedelta(minutes=10), REMINDER_NOW, row.ids)
    line = reminder_card._entries[0]
    assert isinstance(line, SnoozeConfirmation)
    _assert_card_step(qtbot, reminder_card, line.undo_button, Qt.Key.Key_Left,
                      line.undo_button)
    _assert_card_step(qtbot, reminder_card, line.undo_button, Qt.Key.Key_Right,
                      line.undo_button)
    survivor = reminder_card._rows[-1]
    line.undo_button.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(line.undo_button, Qt.Key.Key_Down)
    assert reminder_card.focusWidget() in (survivor.ack_button,
                                           survivor.snooze_button,
                                           survivor.jump_button)


def test_reminder_lone_confirmation_is_a_dead_end_both_ways(qtbot):
    """On a card holding one row the whole surface becomes the confirmation:
    it is the only visible line, with no way out in either direction."""
    card = ReminderCard()
    qtbot.addWidget(card)
    _activate(card)
    card.reconcile([_card_item("0000-07-18", jdatetime.date(1404, 7, 18))],
                   REMINDER_NOW)
    qtbot.waitUntil(lambda: card.row_count() == 1)
    card.begin_snooze_confirmation(
        REMINDER_NOW + datetime.timedelta(minutes=10), REMINDER_NOW,
        card._rows[0].ids)
    qtbot.waitUntil(card.undo_snooze_button.isVisible)
    for key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
        _assert_card_step(qtbot, card, card.undo_snooze_button, key,
                          card.undo_snooze_button)


def test_confirm_three_way_walks_every_action_in_reading_order(qtbot):
    """The row is every action, not a pair: the update prompt's three choices
    walk left to right in their declared reading order."""
    actions = [("دانلود", "accent"), ("نادیده گرفتن", "ghost"),
               ("بعداً دوباره بپرس", "ghost")]
    dialog = ConfirmDialog(None, "Update", "A newer version is available",
                           actions=actions)
    qtbot.addWidget(dialog)
    _activate(dialog)
    last, middle, first = dialog.buttons[2], dialog.buttons[1], dialog.buttons[0]
    _assert_step(qtbot, last, Qt.Key.Key_Right, middle)
    _assert_step(qtbot, middle, Qt.Key.Key_Right, first)
    _assert_step(qtbot, first, Qt.Key.Key_Left, middle)
    _assert_step(qtbot, middle, Qt.Key.Key_Left, last)
    # The ends stay put.
    _assert_step(qtbot, last, Qt.Key.Key_Left, last)
    _assert_step(qtbot, first, Qt.Key.Key_Right, first)


# --- the event editor (calendar overlay and the manager's editor) ------------

def _compact_editor(qtbot):
    editor = EventInputWidget()
    qtbot.addWidget(editor)
    _activate(editor)
    return editor


def test_editor_home_page_is_the_pill_and_its_checkbox(qtbot):
    """The compact home page: «پیل» · «یادآوری» on one line, and the hidden
    picker page's controls never join the walk."""
    editor = _compact_editor(qtbot)
    editor.reminder_checkbox.setChecked(True)
    pill = editor._reminder_pill
    qtbot.waitUntil(pill.isVisible)
    _assert_step(qtbot, pill, Qt.Key.Key_Right, editor.reminder_checkbox)
    _assert_step(qtbot, editor.reminder_checkbox, Qt.Key.Key_Left, pill)
    editor.reminder_checkbox.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(editor.reminder_checkbox, Qt.Key.Key_Down)
    assert QApplication.focusWidget() in (editor.cancel_button,
                                          editor.save_button)


def test_editor_buttons_read_cancel_then_save(qtbot):
    """The bottom line is لغو · ذخیره, ends holding - and the same two
    widgets relabel to بازگشت · تأیید on the sub-page, in the same order."""
    editor = _compact_editor(qtbot)
    # «ذخیره» is greyed on an empty card, and a disabled member leaves the row.
    editor.text_edit.setPlainText("رویداد")
    qtbot.waitUntil(editor.save_button.isEnabled)
    _assert_step(qtbot, editor.cancel_button, Qt.Key.Key_Right,
                 editor.save_button)
    _assert_step(qtbot, editor.save_button, Qt.Key.Key_Right,
                 editor.save_button)
    _assert_step(qtbot, editor.save_button, Qt.Key.Key_Left,
                 editor.cancel_button)
    _assert_step(qtbot, editor.cancel_button, Qt.Key.Key_Left,
                 editor.cancel_button)
    # The sub-page's «بازگشت»/«تأیید» are the same two widgets, so the line is
    # the same one: a whole reminder (a lead and a complete clock) enables it.
    editor.reminder_checkbox.setChecked(True)
    editor.time_field.set_time("09:00")
    editor._open_reminder_page()
    qtbot.waitUntil(editor.save_button.isEnabled)
    _assert_step(qtbot, editor.cancel_button, Qt.Key.Key_Right,
                 editor.save_button)
    _assert_step(qtbot, editor.save_button, Qt.Key.Key_Left,
                 editor.cancel_button)


def test_editor_sub_page_walks_the_chip_line(qtbot):
    """The sub-page's chip line reads «…» · «۱ هفته» · «۱ روز» · «همان روز»
    (the flow mirrors under RTL), and a closed stepper is skipped."""
    editor = _compact_editor(qtbot)
    editor.reminder_checkbox.setChecked(True)
    editor._open_reminder_page()
    picker = editor.lead_picker
    chips = _widgets(picker.arrow_members())
    assert chips == [picker._custom_chip, picker._chips[7],
                     picker._chips[1], picker._chips[0]]
    assert all(chip.isVisible() for chip in chips)
    _assert_step(qtbot, chips[0], Qt.Key.Key_Right, chips[1])
    _assert_step(qtbot, chips[1], Qt.Key.Key_Right, chips[2])
    _assert_step(qtbot, chips[-1], Qt.Key.Key_Left, chips[-2])
    _assert_step(qtbot, chips[0], Qt.Key.Key_Left, chips[0])
    _assert_step(qtbot, chips[-1], Qt.Key.Key_Right, chips[-1])
    # The closed stepper drops out, so the chip line's ↓ lands on the clock.
    clock = _widgets(editor.time_field.arrow_members())
    chips[-1].setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(chips[-1], Qt.Key.Key_Down)
    assert QApplication.focusWidget() in clock


def test_editor_sub_page_clock_is_a_line_between_chips_and_presets(qtbot):
    """The clock used to be skipped: the walk went from the chips straight to
    the presets, so the hour:minute had no arrow route at all. It is its own
    line now - chips ↓ clock ↓ presets - and ↑ climbs back the same way. The
    cells keep their ←/→, and PageUp/PageDown remain the stepping keys."""
    editor = _compact_editor(qtbot)
    editor.reminder_checkbox.setChecked(True)
    editor._open_reminder_page()
    field = editor.time_field
    hour, minute = field._hour_cell, field._minute_cell
    _assert_step(qtbot, hour, Qt.Key.Key_Right, minute)
    _assert_step(qtbot, minute, Qt.Key.Key_Left, hour)
    _assert_step(qtbot, hour, Qt.Key.Key_Left, hour)
    _assert_step(qtbot, minute, Qt.Key.Key_Right, minute)
    # Down from the clock reaches the presets; up from them climbs back.
    presets = _widgets(editor.time_presets.arrow_members())
    minute.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(minute, Qt.Key.Key_Down)
    assert QApplication.focusWidget() in presets
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Up)
    assert QApplication.focusWidget() in (hour, minute)
    # ↑/↓ belong to the walk here, so PageUp/PageDown are the clock's own.
    hour.setFocus(Qt.FocusReason.TabFocusReason)
    before = field.time()
    QTest.keyClick(hour, Qt.Key.Key_PageUp)
    assert field.time() != before
    QTest.keyClick(hour, Qt.Key.Key_PageDown)
    assert field.time() == before


def test_editor_open_stepper_is_the_line_under_the_chips(qtbot):
    """The «…» pick opens the stepper below the chips: «+» · «−». The value box
    between them is a text field, so it is in no arrow line - Tab is how it is
    reached - and inside it ↑/↓ still step the lead."""
    editor = _compact_editor(qtbot)
    editor.reminder_checkbox.setChecked(True)
    editor._open_reminder_page()
    picker = editor.lead_picker
    picker.set_value(15)
    qtbot.waitUntil(picker._stepper.isVisible)
    stepper = _widgets(picker.stepper_arrow_members())
    assert stepper == [picker._plus_button, picker._minus_button]
    assert picker._value_edit not in stepper
    _assert_step(qtbot, stepper[0], Qt.Key.Key_Right, stepper[1])
    _assert_step(qtbot, stepper[1], Qt.Key.Key_Right, stepper[1])
    _assert_step(qtbot, stepper[0], Qt.Key.Key_Left, stepper[0])
    chips = _widgets(picker.arrow_members())
    chips[0].setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(chips[0], Qt.Key.Key_Down)
    assert QApplication.focusWidget() in stepper
    box = picker._value_edit
    box.setFocus(Qt.FocusReason.TabFocusReason)
    before = picker.value()
    QTest.keyClick(box, Qt.Key.Key_Up)
    assert picker.value() == before + 1
    assert QApplication.focusWidget() is box


def test_manager_editor_keeps_the_inline_stepper_on_the_chip_line(qtbot):
    """The wide editor's stepper is inline, so the picker is ONE line:
    «+» · «−» · «…» · «۱ هفته» · «۱ روز» · «همان روز». The value box between
    the two step buttons is a text field and stays out of the line."""
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    _activate(editor)
    editor.reminder_checkbox.setChecked(True)
    picker = editor.lead_picker
    picker.set_value(15)
    qtbot.waitUntil(picker._stepper.isVisible)
    line = (_widgets(picker.stepper_arrow_members())
            + _widgets(picker.arrow_members()))
    for start, target in zip(line, line[1:]):
        _assert_step(qtbot, start, Qt.Key.Key_Right, target)
    _assert_step(qtbot, line[0], Qt.Key.Key_Left, line[0])


def test_manager_editor_checkbox_rows_cross_to_the_panel(qtbot):
    """The lone checkbox rows still cross vertically, into the picker line
    beneath them."""
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    _activate(editor)
    editor.reminder_checkbox.setChecked(True)
    editor.remove_after_finish_checkbox.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(editor.remove_after_finish_checkbox, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is editor.reminder_checkbox
    editor.reminder_checkbox.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(editor.reminder_checkbox, Qt.Key.Key_Down)
    assert QApplication.focusWidget() in _widgets(
        editor.lead_picker.arrow_members())


def test_reminder_custom_snooze_strip_is_one_line(qtbot):
    """The «زمان دلخواه» answer turns the card into ONE row: «لغو» · «تعویق» ·
    hour · minute, read left to right. The ends hold, and ↑/↓ have nowhere
    to go - the rows and «باشه» are off the surface."""
    card = ReminderCard()
    qtbot.addWidget(card)
    _activate(card)
    card.reconcile([_card_item("0000-07-18", jdatetime.date(1404, 7, 18))],
                   REMINDER_NOW)
    qtbot.waitUntil(lambda: card.row_count() == 1)
    card.begin_custom_snooze(card._rows[0].ids, jdatetime.date(1404, 7, 18),
                             REMINDER_NOW, "09:00")
    qtbot.waitUntil(card.snooze_confirm_button.isVisible)
    hour = card.custom_clock._hour_cell
    minute = card.custom_clock._minute_cell
    _assert_card_step(qtbot, card, card.snooze_cancel_button,
                      Qt.Key.Key_Left, card.snooze_cancel_button)
    _assert_card_step(qtbot, card, card.snooze_cancel_button,
                      Qt.Key.Key_Right, card.snooze_confirm_button)
    _assert_card_step(qtbot, card, card.snooze_confirm_button,
                      Qt.Key.Key_Right, hour)
    _assert_card_step(qtbot, card, hour, Qt.Key.Key_Right, minute)
    _assert_card_step(qtbot, card, minute, Qt.Key.Key_Right, minute)
    _assert_card_step(qtbot, card, minute, Qt.Key.Key_Left, hour)
    _assert_card_step(qtbot, card, hour, Qt.Key.Key_Left,
                      card.snooze_confirm_button)
    for key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
        _assert_card_step(qtbot, card, card.snooze_confirm_button, key,
                          card.snooze_confirm_button)
