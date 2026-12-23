"""Tests for the new windows: event manager, holiday viewer."""
import datetime
import math
import re

import jdatetime
import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtGui import (QColor, QCursor, QFont, QFontMetrics, QImage,
                           QPainter, QRegion, QTextLayout, QTextOption)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox,
                             QDialog, QLabel, QStyle, QStyleOptionSlider,
                             QWidget)

from config import APP_CONFIG
import core.event_service as event_service_module
import ui.windows.event_manager_window as manager_module
from core.reminder_engine import ack_id
from utils.ui_helpers import contrast_ratio
from ui.windows.base_window import BaseFramelessWindow
from ui.windows.calendar_window import PersianCalendarWidget
from ui.widgets.confirm_card import ConfirmCard
from ui.widgets.confirm_dialog import ConfirmDialog, _DIALOG_WRAPPERS
from ui.widgets.confirm_overlay import ConfirmOverlay
from ui.widgets.reminder_card import countdown_text
from ui.widgets.tooltip import CustomTooltip
from ui.windows.event_manager_window import (AUTO_DELETE_MARKER,
                                             AUTO_DELETE_TOOLTIP,
                                             EventManagerWindow,
                                             EventRow,
                                             SEARCH_DEBOUNCE_MS,
                                             _event_date_label)
from utils.event_io import recurrence_of_key as _event_recurrence
from utils.display_text import PDI, RLI
from ui.widgets.checkbox import CustomCheckbox
from ui.widgets.event_input import (EventInputWidget,
                                    REMINDER_PAST_HINT, _ElidingLabel)
from ui.widgets.go_to_date import GoToDateWindow
from ui.widgets.reminder_controls import daily_span_label
from ui.windows.date_distance_window import DateDistanceWindow
from ui.windows.holiday_viewer_window import (HolidayMonthHeader, HolidayRowWidget,
                                              HolidayViewerWindow, split_lunar_date)
from ui.windows.converter_window import DateConverterWindow
from utils.date_utils import to_persian_digits
from utils.event_io import (RECURRENCE_MONTHLY, RECURRENCE_NONE,
                            RECURRENCE_YEARLY, REMINDER_DAILY_FIELD,
                            REMINDER_FIELD, make_event_key,
                            next_occurrence_jdate)
from utils.ui_helpers import (SCROLL_BOTTOM_PAD_PX, error_line_edit_stylesheet,
                              hover_border_color, mix_colors, muted_ink)


@pytest.fixture(autouse=True)
def _ensure_qapp(qapp):
    """Widget construction requires a QApplication to exist."""
    yield


@pytest.fixture(autouse=True)
def _reset_active_notice():
    """Keep the class-level keyed-notice slot from leaking across tests."""
    ConfirmDialog._active_notice = None
    ConfirmDialog._active_notice_key = None
    yield
    ConfirmDialog._active_notice = None
    ConfirmDialog._active_notice_key = None


# --- event manager ---

@pytest.fixture
def manager(tray, qtbot):
    window = EventManagerWindow(tray)
    qtbot.addWidget(window)
    window.show()
    yield window
    window.close()


def _settle_search():
    """Let the search box's pause elapse: the settle is the one rebuild."""
    QTest.qWait(SEARCH_DEBOUNCE_MS + 60)


def test_manager_lists_all_events(manager):
    today = jdatetime.date.today()
    manager.controller.add_user_event(today, "یادداشت امروز", "none", False)
    manager.controller.user_events["0000-05-05"] = {"text": "سالانه", "recurrence": "yearly", "remove_after_finish": False}
    manager.controller.user_events["0000-00-05"] = {"text": "ماهانه", "recurrence": "monthly", "remove_after_finish": False}
    manager.refresh_list()
    rows = manager.rows_layout.count() - 1  # trailing stretch
    assert rows == 3


def test_rows_align_with_the_header_and_clear_track_and_footer(manager):
    """The scrollbar's track is chrome hanging out at the glass: the rows
    keep an 8px gutter by it (left edge, this RTL window) and stay flush with
    the search field's margin line on the right; scrolled to the bottom, the
    last card and the thumb both stop at the same pad above the footer, and
    at scroll-top the thumb still opens aligned with the first card."""
    manager.controller.add_user_event(jdatetime.date.today(), "یادداشت امروز", "none", False)
    for day in range(1, 12):
        key = make_event_key(jdatetime.date(1405, 1, day))
        manager.controller.user_events[key] = {"text": f"رویداد {day}", "recurrence": "none",
                                               "remove_after_finish": False}
    manager.refresh_list()
    QApplication.processEvents()

    sb = manager.scroll_area.verticalScrollBar()
    row_first = manager.rows_layout.itemAt(0).widget()
    first_left = row_first.mapTo(manager, QPoint(0, 0)).x()
    track_edge = sb.mapTo(manager, QPoint(0, 0)).x() + sb.width()
    assert first_left - track_edge == 8          # gutter by the track

    search_right = (manager.search_input.mapTo(manager, QPoint(0, 0)).x()
                    + manager.search_input.width())
    row_right = first_left + row_first.width()
    assert row_right == search_right             # flush with the header line

    sb.setValue(sb.maximum())
    QApplication.processEvents()
    viewport = manager.scroll_area.viewport()
    last = manager.rows_layout.itemAt(manager.rows_layout.count() - 2).widget()
    viewport_bottom = viewport.mapTo(manager, QPoint(0, 0)).y() + viewport.height()
    last_bottom = last.mapTo(manager, QPoint(0, 0)).y() + last.height()
    assert viewport_bottom - last_bottom == SCROLL_BOTTOM_PAD_PX   # pad above the footer

    # Both bottom insets are the one constant: the content pad and the
    # track's bottom margin (the thumb must arrive with the last card, not
    # sail past it).
    assert manager.rows_layout.contentsMargins().bottom() == SCROLL_BOTTOM_PAD_PX
    assert f"margin: 0px 0px {SCROLL_BOTTOM_PAD_PX}px 0px" in manager.scroll_area.styleSheet()
    from PySide6.QtWidgets import QStyle, QStyleOptionSlider
    opt = QStyleOptionSlider()
    sb.initStyleOption(opt)
    thumb = sb.style().subControlRect(QStyle.ComplexControl.CC_ScrollBar, opt,
                                      QStyle.SubControl.SC_ScrollBarSlider, sb)
    sb_y = sb.mapTo(manager, QPoint(0, 0)).y()
    assert last_bottom == sb_y + thumb.bottom() + 1

    # Top margin stays zero: back at value 0 the thumb opens on the first
    # card's top edge.
    sb.setValue(0)
    QApplication.processEvents()
    opt = QStyleOptionSlider()
    sb.initStyleOption(opt)
    thumb = sb.style().subControlRect(QStyle.ComplexControl.CC_ScrollBar, opt,
                                      QStyle.SubControl.SC_ScrollBarSlider, sb)
    assert row_first.mapTo(manager, QPoint(0, 0)).y() == sb_y + thumb.y()


def test_manager_count_label_reflects_active_filter(manager):
    """EM-1: while a filter narrows the list, the counter shows "X of Y"."""
    manager.controller.user_events["1405-01-01"] = {"text": "نخست", "recurrence": "none", "remove_after_finish": False}
    manager.controller.user_events["1405-02-01"] = {"text": "دوم", "recurrence": "none", "remove_after_finish": False}
    manager.refresh_list()
    # Unfiltered: the plain total.
    assert manager.count_label.text() == to_persian_digits(2) + " رویداد"

    manager.search_input.setText("نخست")
    _settle_search()
    assert manager.rows_layout.count() - 1 == 1
    assert manager.count_label.text() == f"{to_persian_digits(1)} از {to_persian_digits(2)} رویداد"

    manager.search_input.setText("")
    _settle_search()
    assert manager.count_label.text() == to_persian_digits(2) + " رویداد"


def test_manager_header_stays_put_when_a_filter_empties_the_list(manager):
    """Hiding the list used to hand its slot to the title row, so the caption
    bar's controls and the filter row slid down whenever a search matched
    nothing."""
    manager.user_events["1405-01-01"] = {"text": "نخست", "recurrence": RECURRENCE_NONE,
                                         "remove_after_finish": False}
    manager.refresh_list()
    QApplication.processEvents()
    before = (manager.count_label.geometry().y(), manager.add_button.geometry().y(),
              manager.search_input.geometry().y())

    manager.search_input.setText("zzzz-nothing-matches")
    _settle_search()
    QApplication.processEvents()

    assert manager.empty_label.isVisible()
    after = (manager.count_label.geometry().y(), manager.add_button.geometry().y(),
             manager.search_input.geometry().y())
    assert after == before


def test_manager_swaps_between_the_list_and_the_empty_label(manager):
    manager.user_events["1405-01-01"] = {"text": "نخست", "recurrence": RECURRENCE_NONE,
                                         "remove_after_finish": False}
    manager.refresh_list()
    assert not manager.empty_label.isVisible()
    assert manager.content_stack.currentWidget() is manager.scroll_area

    manager.search_input.setText("zzzz-nothing-matches")
    _settle_search()
    assert manager.empty_label.isVisible()
    assert manager.content_stack.currentWidget() is manager.empty_label


def test_manager_search_filters_by_text(manager):
    import datetime
    today = jdatetime.date.today()
    manager.controller.add_user_event(today, "خرید نان", "none", False)
    manager.controller.add_user_event(today - datetime.timedelta(days=1),
                                      "جلسه کاری", "none", False)
    manager.search_input.setText("خرید")
    _settle_search()
    rows = manager.rows_layout.count() - 1
    assert rows == 1


def test_manager_search_normalizes_digits_and_arabic_letters(manager):
    """A query pasted from elsewhere must match the STORED Persian text.

    Matching normalized only the query with .lower() made «١٢» and «علي»
    match nothing at all, which reads to the user as a missing event."""
    manager.controller.user_events["1404-05-05"] = {
        "text": "کتاب علی", "recurrence": "none", "remove_after_finish": False}

    manager.search_input.setText("كتاب علي")   # Arabic kaf + Arabic yeh
    _settle_search()
    assert manager.rows_layout.count() - 1 == 1

    manager.search_input.setText("کتاب")         # Persian spelling
    _settle_search()
    assert manager.rows_layout.count() - 1 == 1


def test_manager_search_matches_arabic_indic_digits_in_event_text(manager):
    manager.controller.user_events["1404-05-05"] = {
        "text": "جلسه ۱۲ نفره", "recurrence": "none", "remove_after_finish": False}
    manager.search_input.setText("١٢")            # Arabic-Indic twelve
    _settle_search()
    assert manager.rows_layout.count() - 1 == 1


def test_manager_search_answers_a_spaced_spelling_of_the_stored_word(manager):
    """The fold drops what carries no ink, the same rule the manual's search
    uses: a user who remembers «نمی شود» finds an event stored as «نمی‌شود»
    (and the other way round), which used to read as a missing event."""
    manager.controller.user_events["1404-05-05"] = {
        "text": "امروز نمی‌شود", "recurrence": "none",
        "remove_after_finish": False}
    for query in ("نمی شود", "نمیشود", "نمی‌شود"):
        manager.search_input.setText(query)
        _settle_search()
        assert manager.rows_layout.count() - 1 == 1, query

    manager.controller.user_events["1404-05-05"] = {
        "text": "امروز نمی شود", "recurrence": "none",
        "remove_after_finish": False}
    # The query is already the reverse spelling: re-setting it would not start
    # the search timer, so rebuild the rows directly.
    manager.refresh_list()
    assert manager.rows_layout.count() - 1 == 1


def test_manager_search_also_matches_the_date_label(manager):
    """Typing a year or a month name must find an event whose numeric label
    spells neither («۱۴۰۵/۰۸/۰۱» names no month)."""
    manager.controller.user_events["1404-05-05"] = {
        "text": "مراسم", "recurrence": "none", "remove_after_finish": False}
    manager.search_input.setText("مرداد")
    _settle_search()
    assert manager.rows_layout.count() - 1 == 1

    manager.search_input.setText("1404")
    _settle_search()
    assert manager.rows_layout.count() - 1 == 1


def test_manager_search_matches_a_date_plus_its_month_name(manager):
    """The whitespace fold spans the date/month gap: a query naming the date
    and its month finds the event, while date-only and month-only still do."""
    manager.controller.user_events["1405-07-01"] = {
        "text": "جلسه", "recurrence": "none", "remove_after_finish": False}
    for query in ("۱۴۰۵/۰۷/۰۱ مهر", "۱۴۰۵/۰۷/۰۱", "مهر"):
        manager.search_input.setText(query)
        _settle_search()
        assert manager.rows_layout.count() - 1 == 1, query


def test_manager_count_label_counts_the_hidden_past_filter(manager):
    """Hiding the past IS a narrowing filter, so the counter must not claim
    the full total while expired rows are off screen."""
    manager.controller.add_user_event(
        jdatetime.date.today() - datetime.timedelta(days=1), "گذشته", "none", False)
    manager.controller.add_user_event(jdatetime.date.today(), "امروز", "none", False)
    manager.past_checkbox.setChecked(False)
    assert manager.rows_layout.count() - 1 == 1
    assert "۱" in manager.count_label.text() and "۲" in manager.count_label.text()


def test_manager_filters_by_type(manager):
    manager.controller.user_events["0000-05-05"] = {"text": "سالانه", "recurrence": "yearly", "remove_after_finish": False}
    manager.controller.user_events["1404-05-05"] = {"text": "یک‌بار", "recurrence": "none", "remove_after_finish": False}
    manager.refresh_list()
    manager.type_combo.setCurrentIndex(manager.type_combo.findData(RECURRENCE_YEARLY))
    assert manager.rows_layout.count() - 1 == 1
    manager.type_combo.setCurrentIndex(manager.type_combo.findData(RECURRENCE_NONE))
    assert manager.rows_layout.count() - 1 == 1


def test_manager_filters_by_month(manager):
    manager.controller.user_events["1404-05-05"] = {"text": "مرداد", "recurrence": "none", "remove_after_finish": False}
    manager.controller.user_events["1404-06-06"] = {"text": "شهریور", "recurrence": "none", "remove_after_finish": False}
    manager.controller.user_events["0000-00-07"] = {"text": "ماهانه", "recurrence": "monthly", "remove_after_finish": False}
    manager.refresh_list()
    manager.month_combo.setCurrentIndex(manager.month_combo.findData(5))  # مرداد
    labels = [manager.rows_layout.itemAt(i).widget().text_label.text()
              for i in range(manager.rows_layout.count() - 1)
              if manager.rows_layout.itemAt(i).widget() is not None]
    assert "مرداد" in labels
    assert "ماهانه" in labels          # monthly events match every month
    assert "شهریور" not in labels


def test_manager_row_breaks_a_long_unbreakable_token(manager):
    """Word wrap breaks between words but never inside one, so a single long
    token (a pasted URL, 400 characters of 'aaaa') used to set the row's
    minimum width to that token. The display text is now chunked with
    zero-width spaces, so the row wraps it - and the store keeps the token
    untouched. The user reads the whole text right in the row."""
    token = "x" * 400
    manager.controller.user_events["1404-05-05"] = {
        "text": token, "recurrence": "none", "remove_after_finish": False}
    manager.refresh_list()
    row = manager.rows_layout.itemAt(0).widget()
    shown = row.text_label.text()
    assert "\u200b" in shown
    assert all(len(chunk) <= 20 for chunk in shown.split("\u200b"))
    assert manager.controller.user_events["1404-05-05"]["text"] == token


def test_manager_row_leaves_ordinary_text_untouched(manager):
    """Only absurdly long runs are ever chunked: a zero-width space between
    Persian letters would break their joining, so normal words - however
    many - must reach the label byte for byte."""
    text = "word " * 80
    manager.controller.user_events["1404-05-05"] = {
        "text": text, "recurrence": "none", "remove_after_finish": False}
    manager.refresh_list()
    row = manager.rows_layout.itemAt(0).widget()
    assert row.text_label.text() == text
    assert "\u200b" not in row.text_label.text()


def test_manager_row_renders_markup_as_plain_text(manager):
    """The row is the user's content, not the app's markup: a stored
    "<b>bold</b>" must show as written (the label is pinned to PlainText,
    never to AutoText's rich rendering), and the accessible name carries
    the raw text - breakable()'s zero-width spaces are a word-wrap aid,
    not readable content."""
    text = "<b>بولد</b>"
    manager.controller.user_events["1404-05-05"] = {
        "text": text, "recurrence": "none", "remove_after_finish": False}
    manager.refresh_list()
    row = manager.rows_layout.itemAt(0).widget()
    assert row.text_label.textFormat() == Qt.TextFormat.PlainText
    assert row.text_label.text() == text
    assert row.text_label.accessibleName() == text


def test_manager_row_hover_changes_only_the_border(manager):
    """The row's hover is a border-only verdict painted from the pack's own
    colours: the stock hover colour was the scrollbar handle, which IS the
    idle border colour on some packs (Gruvbox), and a background wash was
    turned down - the fill never changes."""
    manager.controller.user_events["1404-05-05"] = {
        "text": "روی این ردیف", "recurrence": "none", "remove_after_finish": False}
    manager.refresh_list()
    row = manager.rows_layout.itemAt(0).widget()
    sheet = row.styleSheet()
    start = sheet.find(":hover")
    assert start != -1
    clause = sheet[start:sheet.find("}", start)]
    assert "background-color" not in clause
    palette = APP_CONFIG.get_current_palette()
    hover = hover_border_color(palette)
    assert hover in clause
    # The anti-merge pin: hover must read as a different border than idle.
    assert QColor(hover).name() != QColor(palette["CALENDAR_BORDER_COLOR"]).name()


def test_manager_delete_requires_confirmation(manager, qtbot, monkeypatch):
    today = jdatetime.date.today()
    manager.controller.add_user_event(today, "برای حذف", "none", False)
    key = today.strftime("%Y-%m-%d")
    monkeypatch.setattr(manager, "_confirm_delete", lambda keys: True)
    with qtbot.waitSignal(manager.events_changed, timeout=2000):
        manager._on_delete_requested(key)
    assert key not in manager.controller.user_events


def test_manager_delete_declined_keeps_event(manager, monkeypatch):
    today = jdatetime.date.today()
    manager.controller.add_user_event(today, "می‌ماند", "none", False)
    key = today.strftime("%Y-%m-%d")
    monkeypatch.setattr(manager, "_confirm_delete", lambda keys: False)
    manager._on_delete_requested(key)
    assert key in manager.controller.user_events


def test_manager_delete_ask_names_the_series_a_recurring_key_covers(manager, monkeypatch):
    """The dialog is asked from the key too, so a yearly event is confirmed as
    the whole series the delete really removes - not as the single row it was
    reached from."""
    asked = {}

    def fake_ask(parent, title, message, **kwargs):
        asked.update(title=title, message=message, detail=kwargs.get("detail"))
        return False

    monkeypatch.setattr(ConfirmDialog, "ask", staticmethod(fake_ask))
    manager.controller.user_events["0000-05-05"] = {"text": "سالگرد", "recurrence": "yearly",
                                                    "remove_after_finish": False}
    assert manager._confirm_delete("0000-05-05") is False
    assert asked["title"] == "حذف رویداد"
    assert "سالانه" in asked["message"]
    assert "تمام تکرارهای آن حذف خواهند شد" in asked["message"]
    assert asked["detail"] == "سالگرد"


def test_manager_edit_updates_text_and_recurrence(manager):
    today = jdatetime.date.today()
    manager.controller.add_user_event(today, "قدیمی", "none", False)
    key = today.strftime("%Y-%m-%d")
    manager._editing_key = key
    manager._on_edit_saved("ویرایش‌شده", RECURRENCE_YEARLY, False, None)
    assert key not in manager.controller.user_events
    yearly_key = make_event_key(today, RECURRENCE_YEARLY)
    assert manager.controller.user_events[yearly_key]["text"] == "ویرایش‌شده"


def test_manager_edit_recurring_ignores_auto_delete(manager):
    manager.controller.user_events["0000-05-05"] = {"text": "سالانه", "recurrence": "yearly", "remove_after_finish": False}
    manager._editing_key = "0000-05-05"
    manager._on_edit_saved("به‌روز", RECURRENCE_YEARLY, True, None)   # flag must be dropped
    assert manager.controller.user_events["0000-05-05"]["remove_after_finish"] is False


def test_manager_adds_a_one_time_beside_a_yearly_event_on_the_same_day(manager, monkeypatch):
    """A yearly 0000-08-01 and a one-time 1405-08-01 are different logical events
    that merely share a day, so the add stacks beside it and asks nothing."""
    manager.user_events["0000-08-01"] = {"text": "سالانه", "recurrence": RECURRENCE_YEARLY,
                                         "remove_after_finish": False}
    asked = []
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: asked.append(keys) or True)
    manager._editing_key = None
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)

    manager._on_edit_saved("یک‌بار", RECURRENCE_NONE, False, None)

    assert asked == []
    assert set(manager.user_events) == {"0000-08-01", "1405-08-01"}
    assert manager.user_events["0000-08-01"]["text"] == "سالانه"  # untouched
    assert manager.user_events["1405-08-01"]["text"] == "یک‌بار"


def test_manager_adds_a_monthly_beside_a_one_time_event_on_the_same_day(manager, monkeypatch):
    manager.user_events["1405-08-01"] = {"text": "Doctor", "recurrence": RECURRENCE_NONE,
                                         "remove_after_finish": False}
    asked = []
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: asked.append(keys) or True)
    manager._editing_key = None
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)

    manager._on_edit_saved("Pay bills", RECURRENCE_MONTHLY, False, None)

    assert asked == []
    assert set(manager.user_events) == {"1405-08-01", "0000-00-01"}
    assert manager.user_events["1405-08-01"]["text"] == "Doctor"
    assert manager.user_events["0000-00-01"]["text"] == "Pay bills"


def test_manager_adds_a_yearly_beside_a_one_time_event_on_the_same_day(manager, monkeypatch):
    manager.user_events["1405-08-01"] = {"text": "Doctor", "recurrence": RECURRENCE_NONE,
                                         "remove_after_finish": False}
    asked = []
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: asked.append(keys) or True)
    manager._editing_key = None
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)

    manager._on_edit_saved("Dentist", RECURRENCE_YEARLY, False, None)

    assert asked == []
    assert set(manager.user_events) == {"1405-08-01", "0000-08-01"}


def test_manager_adds_a_one_time_beside_a_monthly_event_on_the_same_day(manager, monkeypatch):
    manager.user_events["0000-00-01"] = {"text": "Take medication", "recurrence": RECURRENCE_MONTHLY,
                                         "remove_after_finish": False}
    asked = []
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: asked.append(keys) or True)
    manager._editing_key = None
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)

    manager._on_edit_saved("Doctor", RECURRENCE_NONE, False, None)

    assert asked == []
    assert set(manager.user_events) == {"0000-00-01", "1405-08-01"}


def test_manager_asks_before_replacing_the_same_recurrence_on_the_same_day(manager, monkeypatch):
    """Adding the same mode again IS the same logical event, so the stored text is
    offered for replacement instead of a second copy being stacked."""
    manager.user_events["1405-08-01"] = {"text": "قدیمی", "recurrence": RECURRENCE_NONE,
                                         "remove_after_finish": False}
    asked = []
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: asked.append(keys) or True)
    manager._editing_key = None
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)

    manager._on_edit_saved("تازه", RECURRENCE_NONE, False, None)

    assert asked == [["1405-08-01"]]
    assert list(manager.user_events) == ["1405-08-01"]
    assert manager.user_events["1405-08-01"]["text"] == "تازه"


def test_manager_re_adding_a_monthly_replaces_it_on_its_own_anchor(manager, monkeypatch):
    """The add editor can land on a clamped occurrence (a day-31 monthly shown on
    the 30th). That is still the day-31 event being re-added, so it is replaced
    where it lives rather than walked onto a new anchor."""
    manager.user_events["0000-00-31"] = {"text": "قدیمی", "recurrence": RECURRENCE_MONTHLY,
                                         "remove_after_finish": False}
    asked = []
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: asked.append(keys) or True)
    manager._editing_key = None
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 7, 30)

    manager._on_edit_saved("تازه", RECURRENCE_MONTHLY, False, None)

    assert asked == [["0000-00-31"]]
    assert list(manager.user_events) == ["0000-00-31"]
    assert manager.user_events["0000-00-31"]["text"] == "تازه"


def test_manager_declining_the_replace_keeps_the_stored_event(manager, monkeypatch):
    manager.user_events["0000-08-01"] = {"text": "سالانه", "recurrence": RECURRENCE_YEARLY,
                                         "remove_after_finish": False}
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: False)
    manager._editing_key = None
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)

    manager._on_edit_saved("سالانه تازه", RECURRENCE_YEARLY, False, None)

    assert list(manager.user_events) == ["0000-08-01"]


def test_manager_moving_onto_another_events_day_replaces_it(manager, monkeypatch):
    """An edit that lands on another event's day (under either key shape) still
    has to ask, and the replaced event is dropped from the store."""
    manager.user_events["0000-08-01"] = {"text": "سالانه", "recurrence": RECURRENCE_YEARLY,
                                         "remove_after_finish": False}
    manager.user_events["1404-05-05"] = {"text": "یک‌بار", "recurrence": RECURRENCE_NONE,
                                         "remove_after_finish": False}
    asked = []
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: asked.append(keys) or True)
    manager._on_edit_requested("1404-05-05")
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)

    manager._on_edit_saved("یک‌بار", RECURRENCE_NONE, False, None)

    assert asked == [["0000-08-01"]]
    assert list(manager.user_events) == ["1405-08-01"]


def test_manager_moving_onto_a_date_with_two_events_asks_about_both(manager, monkeypatch):
    """A moved edit replaces every stored key sharing the moved-to visible date,
    so the one confirmation has to name all of them: a dialog that previewed a
    single event while the save removed two would replace an event nobody saw."""
    manager.user_events["0000-08-01"] = {"text": "سالانه", "recurrence": RECURRENCE_YEARLY,
                                         "remove_after_finish": False}
    manager.user_events["1405-08-01"] = {"text": "یک‌بار", "recurrence": RECURRENCE_NONE,
                                         "remove_after_finish": True}
    manager.user_events["1405-09-01"] = {"text": "جابه‌جا می‌شود", "recurrence": RECURRENCE_NONE,
                                         "remove_after_finish": False}
    asked = []
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: asked.append(keys) or True)
    manager._on_edit_requested("1405-09-01")
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)

    manager._on_edit_saved("جابه‌جا شد", RECURRENCE_NONE, False, None)

    assert asked == [["0000-08-01", "1405-08-01"]]
    assert list(manager.user_events) == ["1405-08-01"]


def test_manager_leaves_a_save_whose_confirmation_outlived_its_snapshot(manager, monkeypatch):
    """The replace confirmation waits inside a nested event loop, and the store
    is shared with the background expiry pass, so the collisions it asked about
    can already be stale when it returns. Acting on them would replace or drop
    an event that changed under the dialog, so the save bails instead."""
    manager.user_events["0000-08-01"] = {"text": "سالانه", "recurrence": RECURRENCE_YEARLY,
                                         "remove_after_finish": False}
    manager.user_events["1405-09-01"] = {"text": "جابه‌جا می‌شود", "recurrence": RECURRENCE_NONE,
                                         "remove_after_finish": False}
    manager._on_edit_requested("1405-09-01")
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)
    confirmed = []

    def confirm_while_the_store_moves(keys):
        # What the expiry pass does mid-dialog: the event the ask was about is
        # gone before the answer arrives. The answer is still yes.
        confirmed.append(list(keys))
        del manager.user_events["0000-08-01"]
        return True

    monkeypatch.setattr(manager, "_confirm_replace", confirm_while_the_store_moves)
    manager._on_edit_saved("جابه‌جا شد", RECURRENCE_NONE, False, None)

    assert confirmed == [["0000-08-01"]]
    # The move never happened: no key was written and the edited one survives.
    assert list(manager.user_events) == ["1405-09-01"]


def test_manager_unchanged_save_keeps_a_clamped_anchor(manager):
    """A day-31 monthly event opens on the 30th of a short month; saving the
    edit keeps that anchor instead of moving the event to the shown day."""
    manager.user_events["0000-00-31"] = {"text": "پایان ماه", "recurrence": RECURRENCE_MONTHLY,
                                         "remove_after_finish": False}
    manager._on_edit_requested("0000-00-31")

    manager._on_edit_saved("پایان ماه ویرایش‌شده", RECURRENCE_MONTHLY, False, None)

    assert list(manager.user_events) == ["0000-00-31"]
    assert manager.user_events["0000-00-31"]["text"] == "پایان ماه ویرایش‌شده"


def test_manager_moving_the_date_reanchors_the_event(manager):
    manager.user_events["0000-00-31"] = {"text": "پایان ماه", "recurrence": RECURRENCE_MONTHLY,
                                         "remove_after_finish": False}
    manager._on_edit_requested("0000-00-31")
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 3, 15)

    manager._on_edit_saved("پایان ماه", RECURRENCE_MONTHLY, False, None)

    assert list(manager.user_events) == ["0000-00-15"]


def test_manager_edit_preserves_an_imported_reminder(manager):
    """A text-only edit saves the event's reminder through the whole-record
    upsert and disk write."""
    import json
    reminder = {"days_before": 2, "time": "09:00"}
    manager.user_events["1405-09-01"] = {
        "text": "دارو", "recurrence": RECURRENCE_NONE,
        "remove_after_finish": False, "reminder": reminder,
    }
    manager._on_edit_requested("1405-09-01")
    manager._on_edit_saved("داروی جدید", RECURRENCE_NONE, False, reminder)

    saved = json.loads(APP_CONFIG.USER_EVENTS_FILE_PATH.read_text(encoding="utf-8"))
    entry = saved["events"]["1405-09-01"]
    assert entry["text"] == "داروی جدید"
    assert entry["reminder"] == reminder


def test_manager_recurrence_change_keeps_the_events_own_reminder(manager):
    reminder = {"days_before": 0, "time": "18:30", "daily": True}
    manager.user_events["1405-08-01"] = {
        "text": "یادآوری", "recurrence": RECURRENCE_NONE,
        "remove_after_finish": False, "reminder": reminder,
    }
    manager._on_edit_requested("1405-08-01")
    manager._on_edit_saved("یادآوری", RECURRENCE_YEARLY, False, reminder)

    assert list(manager.user_events) == ["0000-08-01"]
    assert manager.user_events["0000-08-01"]["reminder"] == reminder


def test_manager_move_keeps_the_source_reminder_not_the_replaced_events(manager, monkeypatch):
    """Moving onto a reminded event replaces it; the surviving entry carries
    the edited event's reminder, never the collision target's."""
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: True)
    source_reminder = {"days_before": 5, "time": "08:00"}
    manager.user_events["0000-08-01"] = {
        "text": "هدف", "recurrence": RECURRENCE_YEARLY,
        "remove_after_finish": False,
        "reminder": {"days_before": 1, "time": "10:00"},
    }
    manager.user_events["1405-09-01"] = {
        "text": "منبع", "recurrence": RECURRENCE_NONE,
        "remove_after_finish": False, "reminder": source_reminder,
    }
    manager._on_edit_requested("1405-09-01")
    manager.event_input_widget.event_date = lambda: jdatetime.date(1405, 8, 1)
    manager._on_edit_saved("منبع", RECURRENCE_NONE, False, source_reminder)

    assert list(manager.user_events) == ["1405-08-01"]
    assert manager.user_events["1405-08-01"]["reminder"] == source_reminder


def test_event_date_labels():
    assert "هر سال" in _event_date_label("0000-05-05")
    assert "هر ماه" in _event_date_label("0000-00-05")
    label = _event_date_label("1404-05-05")
    assert "۱۴۰۴" in label
    assert _event_recurrence("0000-00-05") == RECURRENCE_MONTHLY
    assert _event_recurrence("0000-05-05") == RECURRENCE_YEARLY
    assert _event_recurrence("1404-05-05") == RECURRENCE_NONE


# --- event manager add flow (date picker) ---

def test_manager_add_flow_creates_today_event(manager):
    manager._on_add_requested()
    assert manager.event_input_widget.isVisible()
    assert not manager.event_input_widget.date_row.isHidden()
    assert manager._editing_key is None
    picked = manager.event_input_widget.event_date()
    assert picked == jdatetime.date.today()
    manager._on_edit_saved("رویداد تازه", RECURRENCE_NONE, False, None)
    key = jdatetime.date.today().strftime("%Y-%m-%d")
    assert manager.controller.user_events[key]["text"] == "رویداد تازه"
    assert not manager.event_input_widget.isVisible()


def test_manager_add_flow_picked_date(manager):
    manager._on_add_requested()
    widget = manager.event_input_widget
    # Pick 1 Farvardin of a neighbouring year by typing it into the year box.
    widget.year_input.setText(to_persian_digits(1403))
    widget.month_combo.setCurrentIndex(widget.month_combo.findData(1))
    widget.day_combo.setCurrentIndex(widget.day_combo.findData(1))
    manager._on_edit_saved("نوروز", RECURRENCE_NONE, False, None)
    assert manager.controller.user_events["1403-01-01"]["text"] == "نوروز"


def test_manager_add_flow_year_input_beyond_dropdown_range(manager):
    """The year is a free input: any full year is accepted, no ±10 cap."""
    manager._on_add_requested()
    widget = manager.event_input_widget
    widget.year_input.setText(to_persian_digits(1500))
    widget.month_combo.setCurrentIndex(widget.month_combo.findData(1))
    widget.day_combo.setCurrentIndex(widget.day_combo.findData(2))
    assert widget.event_date() == jdatetime.date(1500, 1, 2)
    # A half-typed or cleared year must yield no date rather than crash.
    widget.year_input.setText("")
    assert widget.event_date() is None


def test_manager_add_flow_recurring_drops_auto_delete(manager):
    manager._on_add_requested()
    manager.event_input_widget.recurrence_combo.setCurrentIndex(
        manager.event_input_widget.recurrence_combo.findText("ماهانه"))
    manager._on_edit_saved("ماهانه تازه", RECURRENCE_MONTHLY, True, None)
    today = jdatetime.date.today()
    key = make_event_key(today, RECURRENCE_MONTHLY)
    assert manager.controller.user_events[key]["remove_after_finish"] is False


def test_manager_add_replace_confirmed(manager, monkeypatch):
    today = jdatetime.date.today()
    key = today.strftime("%Y-%m-%d")
    manager.controller.add_user_event(today, "قدیمی", "none", False)
    manager._on_add_requested()
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: True)
    manager._on_edit_saved("جایگزین", RECURRENCE_NONE, False, None)
    assert manager.controller.user_events[key]["text"] == "جایگزین"


def test_manager_add_replace_declined(manager, monkeypatch):
    today = jdatetime.date.today()
    key = today.strftime("%Y-%m-%d")
    manager.controller.add_user_event(today, "قدیمی", "none", False)
    manager._on_add_requested()
    monkeypatch.setattr(manager, "_confirm_replace", lambda keys: False)
    manager._on_edit_saved("جایگزین", RECURRENCE_NONE, False, None)
    assert manager.controller.user_events[key]["text"] == "قدیمی"


def test_manager_edit_shows_prefilled_date_selector(manager):
    """Editing now allows changing the date: the selector opens prefilled with
    the event's own anchor (not today) and saving re-anchors the store key."""
    from utils.event_io import make_event_key

    anchor = jdatetime.date.today().replace(year=1404, month=5, day=10)
    key = make_event_key(anchor, "none")
    manager.controller.add_user_event(anchor, "برای ویرایش", "none", False)
    manager._on_edit_requested(key)
    assert manager.event_input_widget.date_row.isVisible()
    assert manager._editing_key == key
    assert manager.event_input_widget.year_input.text() == "۱۴۰۴"
    assert manager.event_input_widget.month_combo.currentData() == 5
    assert manager.event_input_widget.day_combo.currentData() == 10

    # Move the event to day 15 and save; the store key must be re-anchored.
    widget = manager.event_input_widget
    widget.day_combo.setCurrentIndex(14)
    manager._on_edit_saved("برای ویرایش", "none", False, None)
    new_key = make_event_key(anchor.replace(day=15), "none")
    assert new_key in manager.controller.user_events
    assert key not in manager.controller.user_events


def test_manager_calendar_add_refreshes_open_manager(tray):
    """2.3: adding an event from the calendar must refresh an open manager."""
    from PySide6.QtWidgets import QApplication
    tray._open_event_manager()
    window = tray.event_manager_window
    try:
        QApplication.processEvents()
        assert window.isVisible()
        today = jdatetime.date.today()
        tray.add_user_event(today, "همگام‌سازی", "none", False)
        QApplication.processEvents()
        labels = [window.rows_layout.itemAt(i).widget().text_label.text()
                  for i in range(window.rows_layout.count() - 1)
                  if window.rows_layout.itemAt(i).widget() is not None]
        assert "همگام‌سازی" in labels
    finally:
        window.close()
        tray.event_manager_window = None


# --- event input widget details (1.1, 1.2, 1.3) ---

def test_event_input_text_edit_has_multi_line_minimum():
    widget = EventInputWidget()
    # Floor only; the real size comes from the host overlay geometry.
    assert widget.text_edit.minimumHeight() >= 40


def test_calendar_event_overlay_fits_inside_the_fixed_window(tray):
    """The editor overlay sizes itself from its own content, capped to the
    band below the drag strip - the popup window itself never changes
    size for the editor (the user's ask: the card may resize, but stays
    inside the calendar)."""
    calendar = tray.calendar_widget
    calendar.show()
    calendar._show_event_input_widget(jdatetime.date.today())
    try:
        assert (calendar.width(), calendar.height()) == (
            APP_CONFIG.CALENDAR_WIDTH, APP_CONFIG.CALENDAR_HEIGHT)
        editor = calendar.event_input_widget
        assert editor.isVisible()
        width = calendar.width() - 2 * PersianCalendarWidget.EDITOR_SIDE_PAD_PX
        band = (calendar.height() - PersianCalendarWidget.EDITOR_TOP_PAD_PX
                - PersianCalendarWidget.EDITOR_BOTTOM_PAD_PX)
        assert editor.width() == width
        assert editor.height() == min(editor.fitted_height(width), band)
        assert editor.geometry().bottom() <= calendar.height() \
            - PersianCalendarWidget.EDITOR_BOTTOM_PAD_PX
        assert editor.y() >= PersianCalendarWidget.EDITOR_TOP_PAD_PX
    finally:
        calendar._hide_event_input_widget()


def test_calendar_editor_toggle_cycles_are_drift_free(tray):
    """The reminder toggle re-fits the overlay, and every on/off cycle
    lands the editor on exactly its starting geometry with the window
    still at its natural size - the fit is idempotent by construction."""
    calendar = tray.calendar_widget
    calendar.show()
    calendar._show_event_input_widget(jdatetime.date.today())
    try:
        editor = calendar.event_input_widget
        start = editor.geometry()
        window_start = (calendar.width(), calendar.height())
        for checked in (True, False, True, False):
            editor.reminder_checkbox.setChecked(checked)
        assert editor.geometry() == start
        assert (calendar.width(), calendar.height()) == window_start
    finally:
        calendar._hide_event_input_widget()


def test_manager_editor_overlay_keeps_margins_in_its_tallest_state(manager):
    """R4: the tallest honest state (reminder on, the custom lead row
    open, the daily row visible) hints TALLER than the fixed 528px window,
    and the old fit capped at the window itself - the overlay landed
    edge-to-edge over the drag strip. The fit keeps a margin on every
    side now. R10's always-visible chip row grows that state, and S7
    removed the reserved limit line: the state's fitted hint overflows
    the 512px cap (probed 610 at the manager width with the bundled
    font) while its own minimum sits below it, so the stretch-priority
    text box absorbs the difference and the margins stay whole."""
    editor = manager.event_input_widget
    manager._on_add_requested()
    # A future date raises the firable ceiling to the full 30 days the
    # tallest state needs (today's date caps the leads at none).
    editor.date_row.set_date(jdatetime.date.today() + jdatetime.timedelta(days=60))
    QApplication.processEvents()
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    picker = editor.lead_picker
    picker._custom_chip.click()
    # A4: the notice answers a refused attempt, so the tallest state types
    # past the ceiling (the live clamp shows 30) rather than picking 30.
    picker._value_edit.setText(to_persian_digits("99"))
    picker._commit_typed()
    QApplication.processEvents()
    assert picker.value() == 30 and picker._stepper_open
    assert editor.daily_checkbox.isVisibleTo(editor)
    # The refused attempt names its notice - hosted by the summary line
    # since S7, so the state spends no row on it.
    assert picker.limit_message()

    manager._fit_event_editor_overlay()
    geom = editor.geometry()
    margin = manager.EDITOR_OVERLAY_MARGIN_PX
    assert geom.top() >= margin
    assert manager.height() - geom.bottom() >= margin
    assert geom.left() >= margin
    assert manager.width() - geom.right() >= margin
    # The cap never squeezes the overlay below what its rows need: the
    # editor's own minimum fits the cap, so the text box is what yields.
    assert geom.height() >= editor.minimumSizeHint().height()
    assert editor.text_edit.height() >= editor.text_edit.minimumHeight()


def test_the_recurrence_row_keeps_its_own_metrics(manager):
    """F3 + K8: «تکرار» is the row the user knows - 34 px tall, the combo at
    its fitted 112x34 and 10 px of air above and below. The shared label
    column widened the label BOX (its right edge aligned with «تاریخ»), and
    the grid's one gap puts the combo 12 px past it; the row's own numbers
    never moved with either and are pinned here so a future re-layout cannot
    quietly trade them again."""
    editor = manager.event_input_widget
    manager._on_add_requested()
    QApplication.processEvents()
    editor.layout().activate()
    combo = editor.recurrence_combo
    labels = (*editor._row_labels, editor.date_row.row_label)
    label = next(w for w in labels if w.text() == "تکرار:")
    row = combo.geometry()
    assert combo.height() == 34 and label.height() == 34
    assert combo.width() == 112
    assert label.y() == row.y()
    assert label.x() - (row.x() + row.width()) == 12
    assert combo.y() - (editor.text_edit.y() + editor.text_edit.height()) == 10
    assert (editor.remove_after_finish_checkbox.y()
            - (combo.y() + combo.height())) == 10
    # One label column: equal widths, one shared right edge at the
    # editor's content margin.
    widths = {w.width() for w in labels}
    assert len(widths) == 1
    rights = {w.mapTo(editor, QPoint(w.width(), 0)).x() for w in labels}
    assert rights == {editor.width() - 15}


def test_manager_stepper_rides_the_chip_row_without_moving_the_card(manager):
    """S8: the wide editor's stepper rides the chip row's line - opening
    it changes neither the editor's fitted height nor its geometry (no
    re-fit), and the «هر روز» row and the summary keep their seat under
    the controls."""
    editor = manager.event_input_widget
    manager._on_add_requested()
    editor.date_row.set_date(jdatetime.date.today() + jdatetime.timedelta(days=60))
    QApplication.processEvents()
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    picker = editor.lead_picker
    picker._chips[1].click()
    QApplication.processEvents()
    manager._fit_event_editor_overlay()
    QApplication.processEvents()
    panel = editor.lead_panel
    fitted = editor.fitted_height(editor.width())
    card = editor.geometry()
    daily = panel.daily_row.geometry()
    summary = panel.summary_label.geometry()
    picker_height = picker.height()
    assert panel.daily_row.isVisibleTo(panel)
    picker._custom_chip.click()
    QApplication.processEvents()
    assert picker._stepper.isVisibleTo(editor)
    assert picker.height() == picker_height
    assert editor.fitted_height(editor.width()) == fitted
    assert editor.geometry() == card
    assert panel.daily_row.geometry() == daily
    assert panel.summary_label.geometry() == summary
    assert (panel.daily_row.width() == panel.width()
            and panel.daily_row.x() == 0)
    # One line: the stepper shares the chips' y, never a second row.
    assert (picker._stepper.mapTo(picker, QPoint(0, 0)).y()
            == picker._chips_host.mapTo(picker, QPoint(0, 0)).y())


def test_the_manager_editor_summary_holds_its_line_while_the_clock_is_typed(
        manager):
    """R4: the wide editor's summary line is a standing slot.

    A torn clock is no reminder value, and the line used to leave with it:
    its row collapsed and the stretch text box grew into the freed space,
    so the whole reminder block jumped under the cursor on every keystroke.
    The line now keeps the last live wording in a fixed one-line slot:
    typing, stepping and deleting digits move nothing, and the line is
    never empty while the reminder is ticked."""
    editor = manager.event_input_widget
    manager._on_add_requested()
    editor.date_row.set_date(jdatetime.date.today() + jdatetime.timedelta(days=60))
    QApplication.processEvents()
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    manager._fit_event_editor_overlay()
    QApplication.processEvents()

    label = editor.reminder_hint_label
    fields = editor.time_field
    width = editor.width()
    assert label.isVisibleTo(editor) and label.text()
    settled = {
        "overlay": editor.height(),
        "fitted": editor.fitted_height(width),
        "seat": label.mapTo(editor, QPoint(0, 0)).y(),
        "line": label.height(),
        "text_box": editor.text_edit.height(),
    }
    texts = []
    heights = []

    def after(target, key_text=None, key_code=None):
        if key_text is not None:
            QTest.keyClicks(target, key_text)
        else:
            QTest.keyClick(target, key_code)
        QApplication.processEvents()
        # The line never leaves and never blanks while the reminder is on.
        assert label.isVisibleTo(editor)
        assert label.text()
        # Nothing above the line moved: the overlay, the line's seat, the
        # line's own box and the text box it borders all stand still.
        assert editor.height() == settled["overlay"]
        assert editor.fitted_height(width) == settled["fitted"]
        assert label.mapTo(editor, QPoint(0, 0)).y() == settled["seat"]
        assert label.height() == settled["line"]
        assert editor.text_edit.height() == settled["text_box"]
        texts.append(label.text())
        heights.append(editor.height())

    hour, minute = fields._hour_cell, fields._minute_cell
    hour.setFocus()
    QApplication.processEvents()
    # «1» tears the hour, «19» completes it and walks to the minute; the
    # minute then tears and completes the same way; «5»/«50» repeat it.
    after(hour, key_text="1")
    after(hour, key_text="9")
    assert fields.time() == "19:00"
    after(minute, key_text="1")
    after(minute, key_text="9")
    assert fields.time() == "19:19"
    after(minute, key_text="5")
    after(minute, key_text="0")
    assert fields.time() == "19:50"
    # Backspace to empty: the line stands through every half-erased step.
    after(minute, key_code=Qt.Key.Key_Backspace)
    after(minute, key_code=Qt.Key.Key_Backspace)
    after(minute, key_code=Qt.Key.Key_Backspace)
    assert fields.time() is None
    # Arrow stepping out of a torn minute (and back).
    hour.setFocus()
    QApplication.processEvents()
    after(hour, key_code=Qt.Key.Key_Up)
    after(hour, key_code=Qt.Key.Key_Down)
    assert fields.time() is None
    # A paste fills both cells in one user act.
    QApplication.clipboard().setText("07:45")
    try:
        after(hour, key_code=Qt.Key.Key_Up)
        hour.setFocus()
        QApplication.processEvents()
        QTest.keyClick(hour, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        assert label.isVisibleTo(editor) and label.text()
        assert editor.text_edit.height() == settled["text_box"]
        texts.append(label.text())
        heights.append(editor.height())
    finally:
        QApplication.clipboard().clear()
    assert fields.time() == "07:45"
    assert len(set(heights)) == 1
    # Only an unticked reminder takes the line down - the checkbox is the
    # reminder's one visible truth.
    editor.reminder_checkbox.setChecked(False)
    QApplication.processEvents()
    assert not label.isVisibleTo(editor)
    assert editor.fitted_height(width) < settled["fitted"]


def _compact_content_gap(editor):
    """The real gap between the lowest visible content row and the buttons.

    Measured from painted geometry, not the editor's own hint: a stale
    stack pin or a cached section layout can make ``fitted_height`` and
    the rows agree on the wrong number, which is exactly the blank line
    this measures."""
    stack = editor._reminder_stack
    on_sub = stack.currentWidget() is editor._reminder_scroll
    summary = (editor._subpage_summary_label if on_sub
               else editor.reminder_hint_label)
    bottoms = [
        widget.mapTo(editor, widget.rect().bottomLeft()).y()
        for widget in (summary, editor.daily_row)
        if widget.isVisibleTo(editor)
    ]
    button_top = editor.save_button.mapTo(
        editor, editor.save_button.rect().topLeft()).y()
    return button_top - max(bottoms)


def _assert_compact_card_settled(editor, expected_gap):
    stack = editor._reminder_stack
    on_sub = stack.currentWidget() is editor._reminder_scroll
    summary = (editor._subpage_summary_label if on_sub
               else editor.reminder_hint_label)
    needed = editor._summary_wrap_height(summary.text(), summary.width())
    assert summary.height() == needed
    assert stack.height() == stack._pinned_height
    assert _compact_content_gap(editor) == expected_gap


def _fresh_compact_gap(qtbot):
    """The gap a freshly built compact card carries in the same state.

    The gap is the layout's own: content changes can grow or shrink the
    rows but never the space between the last row and the buttons. A
    fresh card's number is therefore the honest reference for every
    settled state."""
    fresh = EventInputWidget()
    qtbot.addWidget(fresh)
    fresh.show()
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=40)
    fresh.set_data("متن", RECURRENCE_NONE, False, anchor=anchor,
                   reminder={"days_before": 2, "time": "19:50"})
    QApplication.processEvents()
    fresh.resize(265, fresh.fitted_height(265))
    QApplication.processEvents()
    fresh._open_reminder_page()
    QApplication.processEvents()
    qtbot.mouseClick(fresh.lead_picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    fresh.lead_picker.set_value(29)
    QApplication.processEvents()
    fresh.resize(265, fresh.fitted_height(265))
    QApplication.processEvents()
    gap = _compact_content_gap(fresh)
    # The reference window must not hold activation: a click in the real
    # popup only focuses its field while that window is the active one.
    fresh.close()
    QApplication.processEvents()
    return gap


def test_the_compact_card_leaves_no_blank_line_after_picker_actions(calendar,
                                                                    qtbot):
    """K4: the reported blank line came from a section layout nested in
    the reminder panel keeping the picker's transient two-row hint - the
    page's minimum carried a hidden stepper row under the summary until
    the next minute tick. Every path that changes the picker, the
    stepper, the daily row or the summary must leave the same gap a fresh
    card carries: typing in the box and pressing Enter, stepping with
    +/-, opening and closing the stepper, picking a preset, ticking the
    daily row, and the minute tick."""
    calendar._show_event_input_widget(
        jdatetime.date.today() + jdatetime.timedelta(days=40))
    QApplication.processEvents()
    calendar.activateWindow()
    QApplication.processEvents()
    editor = calendar.event_input_widget
    try:
        expected = _fresh_compact_gap(qtbot)
        calendar.activateWindow()
        QApplication.processEvents()
        qtbot.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        qtbot.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert editor._reminder_stack.currentWidget() \
            is editor._reminder_scroll
        picker = editor.lead_picker
        qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert picker._stepper_open
        _assert_compact_card_settled(editor, expected)

        edit = picker._value_edit
        for digits in ("5", "30", "29"):
            qtbot.mouseClick(edit, Qt.MouseButton.LeftButton)
            assert edit.hasFocus()
            assert edit.selectedText() == edit.text()
            QTest.keyClicks(edit, digits)
            QTest.keyClick(edit, Qt.Key.Key_Return)
            QApplication.processEvents()
            assert edit.hasFocus()
            assert picker.value() == int(digits)
            _assert_compact_card_settled(editor, expected)

        stepped = picker.value()
        qtbot.mouseClick(picker._plus_button, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert picker.value() == stepped + 1
        _assert_compact_card_settled(editor, expected)
        qtbot.mouseClick(picker._minus_button, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert picker.value() == stepped
        _assert_compact_card_settled(editor, expected)

        # A preset pick is the stepper's return; «…» opens it again.
        qtbot.mouseClick(picker._chips[1], Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert not picker._stepper_open
        _assert_compact_card_settled(editor, expected)
        qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert picker._stepper_open
        _assert_compact_card_settled(editor, expected)

        qtbot.mouseClick(editor.daily_checkbox, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert editor.daily_checkbox.isChecked()
        _assert_compact_card_settled(editor, expected)
        qtbot.mouseClick(editor.daily_checkbox, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert not editor.daily_checkbox.isChecked()
        _assert_compact_card_settled(editor, expected)

        # The minute tick is the path that used to be the only cure: it
        # must leave a settled card, not be needed to settle one.
        editor._update_reminder_hint()
        QApplication.processEvents()
        _assert_compact_card_settled(editor, expected)
    finally:
        calendar._hide_event_input_widget()


def test_the_wide_editor_measure_keeps_no_transient_picker_row(manager):
    """K4 in the wide shape: the same shared invalidation covers the
    manager editor's fit. After the typing sequence that used to leave a
    transient two-row picker hint in the panel's section layout, the fit
    the overlay reads is the live layout's own measure."""
    editor = manager.event_input_widget
    manager._on_add_requested()
    editor.date_row.set_date(jdatetime.date.today() + jdatetime.timedelta(days=60))
    QApplication.processEvents()
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    picker = editor.lead_picker
    qtbot_click = None
    qtbot_click = picker._custom_chip.click
    qtbot_click()
    QApplication.processEvents()
    assert picker._stepper_open
    edit = picker._value_edit
    for digits in ("5", "30", "29"):
        edit.setFocus()
        edit.selectAll()
        QTest.keyClicks(edit, digits)
        QTest.keyClick(edit, Qt.Key.Key_Return)
        QApplication.processEvents()
        assert picker.value() == int(digits)
        fitted = editor.fitted_height(editor.width())
        assert fitted == editor.layout().sizeHint().height()
    # The panel's lead section carries the picker's live hint, never the
    # stepper's transient one: the editor's height is the rows' own.
    lead_section = editor.lead_panel.layout().itemAt(0).layout()
    heading = editor.lead_panel.lead_heading
    gap = lead_section.spacing()
    assert lead_section.sizeHint().height() == (
        heading.sizeHint().height() + gap + picker.sizeHint().height())


def test_calendar_editor_anchor_keeps_the_toggle_row_still(tray):
    """The card anchors below the drag strip and its height follows the
    reminder state (C2): the «یادآوری» row the cursor is on never moves -
    nothing above it changes and the top edge stays put - the card grows
    DOWNWARD when the reminder turns on (the bottom edge is the only edge
    that moves), and unchecking shrinks it back to the off height."""
    calendar = tray.calendar_widget
    calendar.show()
    calendar._show_event_input_widget(jdatetime.date.today())
    try:
        editor = calendar.event_input_widget
        checkbox = editor.reminder_checkbox
        assert editor.y() == PersianCalendarWidget.EDITOR_TOP_PAD_PX
        off = checkbox.mapTo(calendar, checkbox.rect().topLeft()).y()
        off_height = editor.height()
        checkbox.setChecked(True)
        QApplication.processEvents()
        assert editor.y() == PersianCalendarWidget.EDITOR_TOP_PAD_PX
        on = checkbox.mapTo(calendar, checkbox.rect().topLeft()).y()
        assert on == off
        # C2: the checked state shows the pill and the summary line,
        # growing the card downward - the old constant card is gone.
        assert editor.height() > off_height
        checkbox.setChecked(False)
        QApplication.processEvents()
        assert editor.height() == off_height
    finally:
        calendar._hide_event_input_widget()


def test_manager_event_overlay_fits_inside_the_fixed_window(manager):
    """The balanced editor grows inside the fixed window and returns exactly."""
    manager._on_add_requested()
    editor = manager.event_input_widget
    cap = manager.height() - 2 * manager.EDITOR_OVERLAY_MARGIN_PX
    off = editor.geometry()
    assert editor.height() < cap
    frame = (manager.width(), manager.height())
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    assert off.height() < editor.height() <= cap
    assert editor.geometry().top() == off.top()
    assert editor.height() >= editor.layout().minimumSize().height()
    editor.reminder_checkbox.setChecked(False)
    QApplication.processEvents()
    assert editor.geometry() == off
    assert (manager.width(), manager.height()) == frame


def test_event_input_recurrence_combo_sized_to_contents():
    """«بدون تکرار» must never elide - but the width guarantee now comes from
    the measured minimum (fit_combo_width), not from AdjustToContents, which
    every combo in the app dropped in favour of the converter's dead-space-free
    popup sizing."""
    widget = EventInputWidget()
    assert widget.recurrence_combo.sizeAdjustPolicy() != QComboBox.SizeAdjustPolicy.AdjustToContents
    assert widget.recurrence_combo.minimumWidth() > 0


def test_event_input_recurrence_greys_out_auto_delete(qtbot):
    widget = EventInputWidget()
    widget.show()
    widget.recurrence_combo.setCurrentIndex(widget.recurrence_combo.findText("سالانه"))
    assert not widget.remove_after_finish_checkbox.isEnabled()
    assert not widget.remove_after_finish_checkbox.isChecked()
    widget.recurrence_combo.setCurrentIndex(widget.recurrence_combo.findText("بدون تکرار"))
    assert widget.remove_after_finish_checkbox.isEnabled()


def test_custom_checkbox_disabled_state_grey_and_inert():
    box = CustomCheckbox("حذف پس از گذشت تاریخ")
    box.setChecked(True)
    box.show()
    QApplication.processEvents()
    box.setEnabled(False)
    box.update_visuals()
    grey = APP_CONFIG.get_current_palette()['GREY_COLOR']
    assert grey in box.text_label.styleSheet()
    QTest.mouseClick(box, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
    assert box.isChecked()  # disabled clicks must not toggle


def test_event_input_date_selector_day_clamping():
    widget = EventInputWidget()
    widget.set_date_selector_visible(True)
    widget.year_input.setText(to_persian_digits(1404))
    widget.month_combo.setCurrentIndex(widget.month_combo.findData(7))  # مهر: 30 days
    widget.day_combo.setCurrentIndex(widget.day_combo.findData(30))
    assert widget.event_date() == jdatetime.date(1404, 7, 30)
    # Switching to شهریور (31 days is invalid there) clamps back within range.
    widget.month_combo.setCurrentIndex(widget.month_combo.findData(6))
    widget.day_combo.setCurrentIndex(widget.day_combo.count() - 1)
    assert widget.day_combo.currentData() == 31
    widget.month_combo.setCurrentIndex(widget.month_combo.findData(7))
    assert widget.day_combo.currentData() == 30  # clamped from 31


def test_event_input_date_selector_months_are_numbered():
    """The manager's editor months read «۰۶ - شهریور» like every other date
    surface (converter, go-to-date, distance window); itemData stays 1..12."""
    widget = EventInputWidget()
    widget.set_date_selector_visible(True, initial_date=jdatetime.date(1403, 6, 2))
    assert [widget.month_combo.itemData(i) for i in range(widget.month_combo.count())] \
        == list(range(1, 13))
    assert widget.month_combo.itemText(5) == "۰۶ - شهریور"


def test_event_input_date_selector_hidden_by_default():
    widget = EventInputWidget()
    assert widget.date_row.isHidden()
    assert widget.event_date() is None


# --- taskbar presence (2.1) ---

def test_tool_windows_opt_into_taskbar():
    assert DateConverterWindow.TASKBAR_ICON is True
    assert EventManagerWindow.__mro__[1] is BaseFramelessWindow
    for cls in (EventManagerWindow, HolidayViewerWindow, DateConverterWindow):
        assert cls.TASKBAR_ICON is True, cls.__name__
    # The calendar popup keeps the Tool behaviour (no taskbar button).
    assert PersianCalendarWidget.TASKBAR_ICON is False


def test_manager_window_has_no_tool_flag(manager):
    type_mask = manager.windowFlags() & Qt.WindowType.WindowType_Mask
    assert type_mask == Qt.WindowType.Window


# --- calendar delete confirmation (2.2) ---

def test_calendar_remove_event_asks_confirmation(tray):
    calendar = tray.calendar_widget
    today = jdatetime.date.today()
    tray.add_user_event(today, "رویداد تقویم", "none", False)
    emitted = []
    calendar.event_removed.connect(lambda jd: emitted.append(jd))

    # Decline: nothing is removed.
    calendar._remove_event(today)
    calendar._remove_overlay.cancel_button.click()
    assert not emitted

    # Confirm: the removal signal fires.
    calendar._remove_event(today)
    calendar._remove_overlay.confirm_button.click()
    assert emitted == [today]


# --- tray click closes the whole calendar (1.5) ---

def test_tray_click_hides_whole_calendar_even_with_editor_open(tray):
    from PySide6.QtWidgets import QSystemTrayIcon
    calendar = tray.calendar_widget
    today = jdatetime.date.today()
    calendar.show()
    calendar._show_event_input_widget(today)
    assert calendar.event_input_widget.isVisible()
    tray.on_tray_icon_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert not calendar.isVisible()
    assert not calendar.event_input_widget.isVisible()
    assert calendar.editing_date is None


# --- holiday viewer ---

def test_holiday_viewer_groups_by_month():
    holidays = {
        1403: {(1, 1): ["جشن نوروز"], (1, 2): ["عیدنوروز"], (5, 5): ["تعطیل تست"]},
        1404: {(2, 10): ["چیز دیگر"]},
    }
    window = HolidayViewerWindow(holidays)
    window.year_combo.setCurrentIndex(window.year_combo.findData(1403))
    headers = window.list_container.findChildren(HolidayMonthHeader)
    rows = window.list_container.findChildren(HolidayRowWidget)
    assert ["فروردین", "مرداد"] == [h.name_label.text() for h in headers]
    assert ["۲", "۱"] == [h.count_label.text() for h in headers]
    titles = [r.title_label.text() for r in rows]
    assert "جشن نوروز" in titles
    assert "۵" in [r.day_label.text() for r in rows]
    window.close()


def test_holiday_viewer_empty_state():
    window = HolidayViewerWindow({})
    window.show()
    try:
        assert window.empty_label.isVisible()
        assert not window.scroll_area.isVisible()
    finally:
        window.close()


def test_holiday_viewer_year_switch():
    holidays = {1403: {(1, 1): ["عید"]}, 1404: {(3, 3): ["دیگری"]}}
    window = HolidayViewerWindow(holidays)
    window.year_combo.setCurrentIndex(window.year_combo.findData(1404))
    headers = window.list_container.findChildren(HolidayMonthHeader)
    assert any("خرداد" in h.name_label.text() for h in headers)
    window.close()


def test_holiday_viewer_opens_on_current_year():
    """The viewer opens on today's year even when the store lacks its data."""
    holidays = {1403: {(1, 1): ["عید"]}}
    window = HolidayViewerWindow(holidays)
    current_year = jdatetime.date.today().year
    assert window.year_combo.currentData() == current_year
    assert window.year_combo.count() == 2  # current year + 1403
    window.close()


def test_holiday_viewer_year_stepper_buttons():
    """«❯» steps to older years, «❮» to newer ones, dimming at the ends."""
    holidays = {1403: {(1, 1): ["عید"]}, 1404: {(3, 3): ["دیگری"]}}
    window = HolidayViewerWindow(holidays)
    current_year = jdatetime.date.today().year
    years = sorted({1403, 1404, current_year}, reverse=True)
    assert window.year_combo.currentData() == current_year
    assert not window.next_year_btn.isEnabled()      # already at the newest
    window._go_to_prev_year()
    assert window.year_combo.currentData() == years[1]
    window._go_to_prev_year()
    assert window.year_combo.currentData() == years[2]
    assert not window.prev_year_btn.isEnabled()      # already at the oldest
    window._go_to_next_year()
    assert window.year_combo.currentData() == years[1]
    window.close()


def test_holiday_viewer_count_label_shows_days_only():
    """The summary counts distinct holiday days; the occasion tally is gone."""
    holidays = {1403: {(1, 1): ["عید", "جشن"], (1, 2): ["دیگری"]}}
    window = HolidayViewerWindow(holidays)
    window.year_combo.setCurrentIndex(window.year_combo.findData(1403))
    text = re.sub(r"<[^>]+>", "", window.count_label.text())  # it is rich text now
    assert "۲ روز تعطیل" in text      # two distinct dates
    assert "مناسبت" not in text       # occasions no longer shown (by design)
    assert "۱۴۰۳" in text
    window.close()


def test_holiday_viewer_summary_sits_on_a_distinct_chip():
    """The summary wears the field chip: bare text on the flat window fill had
    no edge to read against."""
    holidays = {1403: {(1, 1): ["عید"]}}
    window = HolidayViewerWindow(holidays)
    window.year_combo.setCurrentIndex(window.year_combo.findData(1403))
    assert window.count_label.objectName() == "SummaryCard"
    style = window.count_label.styleSheet()
    assert "border: 1px solid" in style
    assert "background:" in style
    assert "background: transparent" not in style
    window.close()


def test_holiday_viewer_stepper_ring_clears_its_own_field_fill(qtbot, monkeypatch):
    """The year steppers draw on INPUT_BG, so their ring must clear that
    fill as well as the window ground: a ground that accepts both inks while
    the fill rejects one must pick the ink that clears both."""
    palette = dict(APP_CONFIG.get_current_palette())
    palette["BACKGROUND_COLOR"] = "#757575"
    palette["INPUT_BG_COLOR"] = "#ffffff"
    monkeypatch.setattr(type(APP_CONFIG), "current_palette", palette)
    window = HolidayViewerWindow({1403: {(1, 1): ["عید"]}})
    qtbot.addWidget(window)
    sheet = window.prev_year_btn.styleSheet()
    ink = QColor(sheet.split('keyboardFocused="true"]:focus', 1)[1]
                 .split("border-color:", 1)[1].split(";", 1)[0].strip())
    assert contrast_ratio(ink, QColor(palette["BACKGROUND_COLOR"])) >= 4.5
    assert contrast_ratio(ink, QColor(palette["INPUT_BG_COLOR"])) >= 1.5


def test_summary_accent_reads_against_the_chip_fill():
    """The printed numbers read against the chip's own INPUT_BG fill, not the
    window behind it: the raw dark accent is ~2.5:1 on that fill, and a
    legible_on call fed the window ground let it through (it is 3.0 there)."""
    holidays = {1403: {(1, 1): ["عید"]}}
    window = HolidayViewerWindow(holidays)
    window.year_combo.setCurrentIndex(window.year_combo.findData(1403))
    match = re.search(r"color:([^;']+)", window.count_label.text())
    assert match
    palette = APP_CONFIG.get_current_palette()
    ratio = contrast_ratio(QColor(match.group(1)), QColor(palette["INPUT_BG_COLOR"]))
    assert ratio >= 3.0
    window.close()


def test_auto_scroll_timer_is_built_once_not_per_fill():
    """The deferral lives across refills: _fill_year starts the one
    viewer-owned timer instead of leaving a fresh parented QTimer behind on
    every year switch."""
    future = {1410: {(1, 1): ["تعطیلی"]}, 1411: {(5, 5): ["تعطیلی"]}}
    window = HolidayViewerWindow(future)
    first = window._scroll_timer
    window._fill_year(1411)
    assert window._scroll_timer is first
    window._scroll_timer.stop()      # keep the pending deferral out of later event loops
    window.close()


def test_split_lunar_date():
    """Bracketed lunar dates split out of the title for muted inline rendering."""
    assert split_lunar_date("تاسوعای حسینی [ ۹ محرم ]") == ("تاسوعای حسینی", "۹ محرم")
    assert split_lunar_date("عیدنوروز") == ("عیدنوروز", "")
    assert split_lunar_date("") == ("", "")


def test_holiday_viewer_lunar_date_rides_its_title_line():
    """Every row — single or multi holiday — renders its lunar date muted and
    inline after its own title: no parentheses, no stacked sub block."""
    window = HolidayViewerWindow(
        {1407: {(3, 14): ["تاسوعای حسینی [ ۹ محرم ]", "روز پدر"],
                (3, 15): ["عید قربان [ ۱۰ محرم ]"]}})
    window.year_combo.setCurrentIndex(window.year_combo.findData(1407))
    rows = {r.day_label.text(): r
            for r in window.list_container.findChildren(HolidayRowWidget)}
    multi = rows["۱۴"].title_label.text()
    assert "<br>" in multi and "۹ محرم" in multi and "·" not in multi
    assert "(" not in multi and not hasattr(rows["۱۴"], "sub_label")
    single = rows["۱۵"].title_label.text()
    assert "۱۰ محرم" in single and "<br>" not in single and "·" not in single
    window.close()


def test_holiday_row_friday_next_and_past(monkeypatch):
    """In the current year only, the next upcoming holiday is tagged and
    highlighted while past rows dim; a bracketed lunar date rides its title
    muted and inline."""
    from ui.windows import holiday_viewer_window as hv

    class FakeDate(jdatetime.date):
        @classmethod
        def today(cls):
            return cls(1405, 7, 26)

    monkeypatch.setattr(hv.jdatetime, "date", FakeDate)
    window = hv.HolidayViewerWindow({
        1405: {(1, 1): ["گذشته"],
               (11, 22): ["پیروزی انقلاب [ ۱ رجب ]"],
               (12, 29): ["نفت"]},
    })
    rows = {r.day_label.text(): r
            for r in window.list_container.findChildren(HolidayRowWidget)}
    assert rows["۱"].is_past and not rows["۲۲"].is_past
    assert rows["۲۲"].property("next") is True
    assert rows["۲۲"].tag_label.text().endswith("روز دیگر")
    assert "۱ رجب" in rows["۲۲"].title_label.text() and "·" not in rows["۲۲"].title_label.text()
    assert not hasattr(rows["۲۲"], "sub_label")
    assert rows["۲۹"].tag_label is not None  # upcoming but not next: muted countdown
    assert rows["۲۹"].property("next") is False and rows["۲۹"].tag_label.text().endswith("دیگر")
    assert rows["۱"].tag_label is None      # past rows carry no countdown
    is_friday = jdatetime.date(1405, 11, 22).weekday() == 6
    assert rows["۲۲"].badge.property("friday") is is_friday
    window.close()


def test_holiday_viewer_other_year_has_no_next_or_past():
    """Next/past markers describe only the year being lived through."""
    window = HolidayViewerWindow({1390: {(1, 1): ["الف"], (2, 2): ["ب"]},
                                  1405: {(1, 1): ["ج"]}})
    window.year_combo.setCurrentIndex(window.year_combo.findData(1390))
    rows = window.list_container.findChildren(HolidayRowWidget)
    assert rows and all(not r.is_past and not r.property("next") for r in rows)
    window.close()


def test_holiday_viewer_scrollbar_meets_the_rows():
    """One pad owns both bottom insets: at max scroll the thumb ends level
    with the last row, and at the top it opens on the first month header."""
    holidays = {1390: {(m, (m % 27) + 3): [f"تعطیل {m}"]
                       for m in range(1, 13)}}
    window = HolidayViewerWindow(holidays)
    window.show()
    try:
        window.year_combo.setCurrentIndex(window.year_combo.findData(1390))
        QApplication.processEvents()
        scrollbar = window.scroll_area.verticalScrollBar()

        def thumb_rect():
            option = QStyleOptionSlider()
            scrollbar.initStyleOption(option)
            return scrollbar.style().subControlRect(
                QStyle.ComplexControl.CC_ScrollBar, option,
                QStyle.SubControl.SC_ScrollBarSlider, scrollbar)

        scrollbar_y = scrollbar.mapTo(window, QPoint(0, 0)).y()

        def settled_thumb_rect():
            """subControlRect lags a rebuild by a polish pass, so read the
            handle only once its geometry has stopped moving."""
            rect = thumb_rect()
            for _ in range(10):
                QApplication.processEvents()
                nxt = thumb_rect()
                if nxt == rect:
                    return rect
                rect = nxt
            return rect

        first_widget = window.rows_layout.itemAt(0).widget()   # the month header
        first_top = first_widget.mapTo(window, QPoint(0, 0)).y()
        assert first_top == scrollbar_y + settled_thumb_rect().y()
        scrollbar.setValue(scrollbar.maximum())
        QApplication.processEvents()
        rows = window.list_container.findChildren(HolidayRowWidget)
        last_bottom = rows[-1].mapTo(window, QPoint(0, 0)).y() + rows[-1].height()
        rect = settled_thumb_rect()
        assert last_bottom == scrollbar_y + rect.bottom() + 1
        assert window.rows_layout.contentsMargins().bottom() == SCROLL_BOTTOM_PAD_PX
        assert (f"margin: 0px 0px {SCROLL_BOTTOM_PAD_PX}px 0px"
                in window.scroll_area.styleSheet())
    finally:
        window.close()


# --- past-events filter (event manager) ---

def test_manager_hides_past_events_when_filter_off(manager):
    today = jdatetime.date.today()
    yesterday = today - datetime.timedelta(days=1)
    manager.controller.add_user_event(yesterday, "گذشته", "none", False)
    manager.controller.add_user_event(today, "امروز", "none", False)

    manager.past_checkbox.setChecked(False)   # hide passed dates
    labels = [manager.rows_layout.itemAt(i).widget().text_label.text()
              for i in range(manager.rows_layout.count() - 1)
              if manager.rows_layout.itemAt(i).widget() is not None]
    assert "گذشته" not in labels
    assert "امروز" in labels

    manager.past_checkbox.setChecked(True)    # back to showing everything
    labels = [manager.rows_layout.itemAt(i).widget().text_label.text()
              for i in range(manager.rows_layout.count() - 1)
              if manager.rows_layout.itemAt(i).widget() is not None]
    assert "گذشته" in labels


def test_manager_past_filter_shows_recurring_even_when_hiding_past(manager):
    """Recurring events never "pass", so they survive the hidden-past filter."""
    manager.controller.user_events["0000-05-05"] = {"text": "سالانه", "recurrence": "yearly", "remove_after_finish": False}
    manager.past_checkbox.setChecked(False)
    labels = [manager.rows_layout.itemAt(i).widget().text_label.text()
              for i in range(manager.rows_layout.count() - 1)
              if manager.rows_layout.itemAt(i).widget() is not None]
    assert "سالانه" in labels


def _manager_row_labels(manager):
    return [manager.rows_layout.itemAt(i).widget().text_label.text()
            for i in range(manager.rows_layout.count() - 1)
            if manager.rows_layout.itemAt(i).widget() is not None]


def test_the_show_past_filter_starts_checked_on_a_fresh_store(tray, qtbot):
    """A pristine store lists everything and nothing is written: hiding past
    events is the user's own act, not a default the app persists for them."""
    assert tray.settings.value(APP_CONFIG.EVENTS_SHOW_PAST_SETTING_KEY, None) is None
    window = EventManagerWindow(tray)
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    assert window.past_checkbox.isChecked() is True
    assert tray.settings.value(APP_CONFIG.EVENTS_SHOW_PAST_SETTING_KEY, None) is None


def test_a_junk_show_past_value_reads_as_the_default(tray, qtbot):
    """A hand-edited store cannot leave the filter in a half state: anything
    that is not a real bool reads as the True default."""
    tray.settings.setValue(APP_CONFIG.EVENTS_SHOW_PAST_SETTING_KEY, "yes")
    window = EventManagerWindow(tray)
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    assert window.past_checkbox.isChecked() is True


def test_the_show_past_filter_survives_a_reopen(tray, qtbot):
    """Untick, close, reopen through the tray opener: the filter is still off
    and the passed event is still hidden; ticking it back writes True."""
    today = jdatetime.date.today()
    yesterday = today - datetime.timedelta(days=1)
    tray.add_user_event(yesterday, "گذشته", "none", False)
    tray.add_user_event(today, "امروز", "none", False)

    tray._open_event_manager()
    window = tray.event_manager_window
    qtbot.addWidget(window)
    QApplication.processEvents()
    assert "گذشته" in _manager_row_labels(window)

    QTest.mouseClick(window.past_checkbox, Qt.MouseButton.LeftButton)
    assert window.past_checkbox.isChecked() is False
    assert tray.settings.value(APP_CONFIG.EVENTS_SHOW_PAST_SETTING_KEY, None) is False
    assert "گذشته" not in _manager_row_labels(window)

    window.close()
    QApplication.processEvents()
    tray._open_event_manager()
    reopened = tray.event_manager_window
    qtbot.addWidget(reopened)
    QApplication.processEvents()
    assert reopened is not window
    assert reopened.past_checkbox.isChecked() is False
    assert "گذشته" not in _manager_row_labels(reopened)

    QTest.mouseClick(reopened.past_checkbox, Qt.MouseButton.LeftButton)
    assert reopened.past_checkbox.isChecked() is True
    assert tray.settings.value(APP_CONFIG.EVENTS_SHOW_PAST_SETTING_KEY, None) is True
    assert "گذشته" in _manager_row_labels(reopened)


# --- themed confirmation dialog ---

def test_confirm_card_is_a_mixin_not_a_widget(qtbot):
    """The card must stay free of any QWidget base, or mixing it into QDialog
    would give that class two QWidget branches and an ambiguous super()."""
    assert ConfirmCard.__bases__ == (object,)
    dialog_mro = ConfirmDialog.__mro__
    assert dialog_mro.index(ConfirmCard) < dialog_mro.index(QDialog)
    # Exactly one QWidget-derived base on the dialog: no QWidget of its own.
    assert sum(c.__name__ == "QWidget" for c in dialog_mro) == 1
    assert not issubclass(ConfirmDialog, ConfirmOverlay)


def test_apply_notice_regrows_the_fixed_width_for_a_longer_caption(qtbot):
    """The card's width is FIXED once in __init__ from the captions present
    then; a replaced notice carrying its own longer caption used to clip,
    because a fixed width cannot grow through adjustSize."""
    dialog = ConfirmDialog(None, "عنوان", "پیام", confirm_text="باشه", width=120)
    qtbot.addWidget(dialog)
    before = dialog.width()

    # apply_notice is the card half's entry point; notify() would open a modal
    # event loop the test cannot drive.
    dialog.apply_notice("عنوان", "پیام",
                        button_text="یک دکمه با عنوان بسیار طولانی‌تر از قبل")

    needed = dialog._minimum_width_for_buttons()
    assert needed > before                    # the regrow really is exercised
    assert dialog.width() >= needed
    assert dialog.width() >= before


def test_the_detail_box_centres_its_line_on_the_card_axis(qtbot):
    """The badge, title, question and buttons all centre, so a quoted event
    parked flush against one edge of its own box read as a layout bug. The
    horizontal half centres without the vertical half Qt folds into plain
    ``AlignCenter`` - which floated a pinned label's text into the middle of
    its box and left a dead band above the first line."""
    rtl = ConfirmDialog(None, "عنوان", "پیام", detail="یک متن")
    qtbot.addWidget(rtl)
    alignment = rtl.detail_label.alignment()
    assert alignment & Qt.AlignmentFlag.AlignHCenter
    assert alignment & Qt.AlignmentFlag.AlignTop
    assert not alignment & Qt.AlignmentFlag.AlignRight
    assert rtl.detail_label.layoutDirection() == Qt.LayoutDirection.RightToLeft

    # The notes box keeps its own reading edge: a bare AlignLeft is mirrored
    # by Qt inside an RTL card, so the block landed on the RIGHT edge and the
    # whole card read as if it were laid out left to right. The absolute bit
    # opts out of that mirroring.
    ltr = ConfirmDialog(None, "عنوان", "پیام", detail="Release notes",
                        detail_ltr=True)
    qtbot.addWidget(ltr)
    alignment = ltr.detail_label.alignment()
    assert alignment & Qt.AlignmentFlag.AlignLeft
    assert alignment & Qt.AlignmentFlag.AlignAbsolute
    assert ltr.detail_label.layoutDirection() == Qt.LayoutDirection.LeftToRight


def test_confirm_dialog_still_paints_translucent_corners(qtbot):
    """WA_TranslucentBackground moved into the shared card; without it the rounded
    card gets square corners (invisible on a dialog, wrong over the calendar)."""
    dialog = ConfirmDialog(None, "حذف رویداد", "متن", confirm_text="حذف")
    qtbot.addWidget(dialog)
    assert dialog.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)


def test_confirm_dialog_carries_the_hover_driver(qtbot):
    """The update popup can surface right after tray interaction left Qt's
    mouse state stale, so the dialog shares the windows' hover repair: armed
    by show, disarmed by hide, like every frameless surface."""
    dialog = ConfirmDialog(None, "بروزرسانی", "نسخه جدید آماده است")
    qtbot.addWidget(dialog)
    dialog._hover_timer.setInterval(10 ** 9)  # ticks fire only when a test calls them
    dialog.show()
    qtbot.waitExposed(dialog)

    assert dialog._hover_timer.isActive()

    dialog.hide()
    assert not dialog._hover_timer.isActive()


def test_confirm_dialog_ask_returns_button_choice(qtbot, monkeypatch):
    widget = EventInputWidget()
    monkeypatch.setattr(ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    assert ConfirmDialog.ask(widget, "حذف رویداد", "این رویداد حذف شود؟", confirm_text="حذف") is True
    monkeypatch.setattr(ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    assert ConfirmDialog.ask(widget, "حذف رویداد", "این رویداد حذف شود؟") is False


def test_confirm_dialog_wiring(qtbot):
    dialog = ConfirmDialog(None, "حذف رویداد", "متن", confirm_text="حذف")
    qtbot.addWidget(dialog)
    QTest.mouseClick(dialog.confirm_button, Qt.MouseButton.LeftButton)
    assert dialog.result() == int(QDialog.DialogCode.Accepted)
    dialog2 = ConfirmDialog(None, "حذف رویداد", "متن")
    qtbot.addWidget(dialog2)
    QTest.mouseClick(dialog2.cancel_button, Qt.MouseButton.LeftButton)
    assert dialog2.result() == int(QDialog.DialogCode.Rejected)


def test_confirm_dialog_static_flows_go_through_the_shared_tail(qtbot, monkeypatch):
    """One presentation path for every dialog.

    The sizing/centering tail used to be duplicated per flow, so a change to
    how dialogs are shown could land in one flow and silently miss another -
    or in a hand-built dialog that has to keep its own reference (the update
    popup). exec_centered() is that single tail.

    The dialogs must also land in the app-level pin list: that list IS the
    exit-crash protection, and the suite's hold fixture deliberately keeps
    clear of pinned dialogs, so asserting it here is the only thing that
    catches ask/choose/notify dropping their pin_dialog_wrappers call."""
    calls = []
    built = []
    real_init = ConfirmDialog.__init__

    def tracking_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        built.append(self)

    def fake_exec_centered(self, parent=None, screen=None):
        calls.append(parent)
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(ConfirmDialog, "__init__", tracking_init)
    monkeypatch.setattr(ConfirmDialog, "exec_centered", fake_exec_centered)
    assert ConfirmDialog.ask(None, "ت", "م") is True
    ConfirmDialog.choose(None, "ت", "م", actions=[("یک", "accent")])
    ConfirmDialog.notify(None, "ت", "م", key="test/notice")
    assert calls == [None, None, None]
    assert built and all(d in _DIALOG_WRAPPERS for d in built)


def test_confirm_dialog_modality_follows_the_parent(qtbot):
    """A parentless WindowModal dialog blocks nothing - modality rides the
    parent chain, and a tray-owned ask has no parent window at all. The
    update round's prompt would therefore never block anything, so its
    parentless asks get ApplicationModal; a parented prompt keeps
    WindowModal so one tool-window ask cannot freeze the whole app."""
    parentless = ConfirmDialog(None, "ت", "م")
    qtbot.addWidget(parentless)
    host = QWidget()
    qtbot.addWidget(host)
    parented = ConfirmDialog(host, "ت", "م")
    qtbot.addWidget(parented)
    assert parentless.windowModality() == Qt.WindowModality.ApplicationModal
    assert parented.windowModality() == Qt.WindowModality.WindowModal
    # The parentless ask is the only app-wide blocker of the two, so it -
    # alone - stays above the pinned calendar popup it might cover.
    assert bool(parentless.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
    assert not bool(parented.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)


def test_confirm_dialog_exec_centered_sizes_and_centers_then_runs(qtbot, monkeypatch):
    dialog = ConfirmDialog(None, "ت", "م")
    qtbot.addWidget(dialog)
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(400, 300)
    parent.move(300, 300)
    parent.show()
    qtbot.waitExposed(parent)

    seen = {}
    monkeypatch.setattr(dialog, "exec", lambda: seen.setdefault("ran", True))
    dialog.showMessage = None
    dialog.exec_centered(parent)

    assert seen["ran"] is True
    center = parent.geometry().center()
    assert abs(dialog.x() + dialog.width() // 2 - center.x()) <= 1
    assert abs(dialog.y() + dialog.height() // 2 - center.y()) <= 1


def test_confirm_dialog_refit_decides_the_geometry_once(qtbot):
    """The replace/merge ask's preview used to open one line short on a real
    Windows session at 125% scale: the sizing decided from pre-polish metrics,
    the layout minimum grew after show(), and the next geometry pass - the
    first drag - visibly re-flowed the dialog (with a Qt setGeometry warning).
    The refit's contract: after it, both wrapped labels sit pinned at their
    real need at the final width, the dialog height is the layout's own hint,
    and nothing may re-flow the window afterwards."""
    dialog = ConfirmDialog(
        None, "رویداد تکراری", "برای این تاریخ از قبل رویدادی ثبت شده است؛ جایگزین شود؟",
        detail="قرار دکتر - مراجعه برای چکاپ کامل و آزمایش خون و گرفتن نتیجه و بعد مراجعه آزمایشگاه",
        confirm_text="جایگزینی", cancel_text="انصراف")
    qtbot.addWidget(dialog)
    dialog._refit()
    lay = dialog.layout()
    inner = dialog.width() - lay.contentsMargins().left() - lay.contentsMargins().right()
    # Both pins equal the label's real need at the final fixed width...
    assert dialog.message_label.minimumHeight() == dialog.message_label.heightForWidth(inner)
    assert dialog.detail_label.minimumHeight() == dialog.detail_label.heightForWidth(inner)
    # ...so the layout holds no vertical slack for a later re-activation to
    # discover, and the dialog carries exactly the hint it decided on.
    assert lay.minimumSize().height() == lay.sizeHint().height()
    assert dialog.height() == lay.sizeHint().height()
    # The presentation order in exec_centered: refit, then center over parent.
    dialog.show()
    before = dialog.size()
    dialog.move(dialog.x() + 50, dialog.y() + 25)
    QApplication.processEvents()
    assert dialog.size() == before, "a move re-flowed the dialog after show"


def test_apply_notice_refits_the_replacement_wording(qtbot):
    """A replaced notice re-decides its geometry in place: the caption floor is
    re-raised for the new captions, and the labels are re-pinned at THAT width.
    adjustSize alone would take its hint from pins measured at the old width -
    and a shorter replacement detail must not keep its predecessor's height."""
    dialog = ConfirmDialog(None, "بروز است", "برنامه بروز است",
                           detail="سطر یک\nسطر دو\nسطر سه")
    qtbot.addWidget(dialog)
    dialog._refit()
    tall = dialog.detail_label.minimumHeight()
    old_width = dialog.width()
    # Offscreen falls back to a degenerate font, so caption length is scaled
    # to clear the 340px fixed floor under THAT metric (the production
    # Vazirmatn needs only a fraction of this) - the point is the floor
    # re-raise, not any single caption's width.
    long_caption = ("یک برچسب دکمه که به طور عمدی بسیار طولانی نوشته شده است " * 6).strip()
    dialog.apply_notice("بررسی ناموفق بود", "بررسی ناموفق بود.",
                        detail="خطا", button_text=long_caption)
    lay = dialog.layout()
    inner = dialog.width() - lay.contentsMargins().left() - lay.contentsMargins().right()
    # The shorter detail re-measured to the smaller need, at the new width...
    assert dialog.detail_label.minimumHeight() == dialog.detail_label.heightForWidth(inner)
    assert dialog.detail_label.minimumHeight() < tall, "stale pin survived the replacement"
    # ...and the longer caption raised the fixed width past its old value.
    assert dialog.width() == dialog.maximumWidth()
    assert dialog.width() > old_width


def test_confirm_dialog_centers_over_a_nested_child_widget(qtbot):
    """A child widget's geometry() is parent-relative, so centering over one is
    only right through mapToGlobal; a top-level parent hid that, because there
    geometry() already is the widget's screen position."""
    geo = QApplication.primaryScreen().availableGeometry()
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(600, 400)
    window.move(geo.left() + 60, geo.top() + 40)
    child = QWidget(window)
    child.setGeometry(220, 120, 120, 80)  # well away from the window's origin
    window.show()
    qtbot.waitExposed(window)

    dialog = ConfirmDialog(window, "ت", "م")
    qtbot.addWidget(dialog)
    dialog.center_over_parent(child)

    expected = child.mapToGlobal(child.rect().center())
    assert abs(dialog.x() + dialog.width() // 2 - expected.x()) <= 1
    assert abs(dialog.y() + dialog.height() // 2 - expected.y()) <= 1


def test_confirm_dialog_tray_centering_treats_the_bounds_as_half_open(qtbot):
    """A card exactly as wide as its work area parks at geo.left() even on a
    negative-coordinate screen - the outer left max is the exact-fit clamp
    (the inner half-open bound and the raw right()-width bound both fall
    under left there)."""
    dialog = ConfirmDialog(None, "ت", "م")  # ConfirmCard's fixed 340px width
    qtbot.addWidget(dialog)

    class FakeScreen:
        def availableGeometry(self):
            return QRect(-10, 240, 340, 500)

    dialog.center_over_parent(None, FakeScreen())

    assert dialog.x() == -10


def test_confirm_dialog_shows_detail_box_and_centers_content():
    """The preview gets its own box; without a detail the box stays hidden."""
    dialog = ConfirmDialog(None, "حذف رویداد", "این رویداد حذف شود؟", detail="جلسه پروژه")
    assert dialog.detail_label.isVisible() is False  # parent not shown yet
    assert "جلسه پروژه" in dialog.detail_label.text()
    assert dialog.detail_label.isVisibleTo(dialog) is True
    assert dialog.title_label.alignment() & Qt.AlignmentFlag.AlignHCenter
    assert dialog.message_label.alignment() & Qt.AlignmentFlag.AlignHCenter
    plain = ConfirmDialog(None, "حذف رویداد", "متن")
    assert plain.detail_label.isVisibleTo(plain) is False


def test_confirm_dialog_never_shows_a_parentless_label():
    """A parentless QLabel is a top-level window, so setVisible(True) on it
    before the layout takes it in creates a real native frame at (0,0) - the
    small framed window that flashed for a moment before every notice. The
    labels must only become visible AFTER addWidget has reparented them."""
    flashes = []

    class _ParentlessShowFilter(QObject):
        def eventFilter(self, obj, ev):
            if (isinstance(obj, QLabel) and obj.parent() is None
                    and ev.type() in (QEvent.Type.Show, QEvent.Type.PlatformSurface)):
                flashes.append(obj.text())
            return False

    app = QApplication.instance()
    show_filter = _ParentlessShowFilter()
    app.installEventFilter(show_filter)
    try:
        ConfirmDialog(None, "بررسی بروزرسانی", "برنامه و فایل تعطیلات بروز است.",
                      detail="جزئیات")
    finally:
        app.removeEventFilter(show_filter)
    assert flashes == []


def test_confirm_dialog_message_uses_readable_text_color():
    """The main reason/message line must read as normal text — the muted grey
    is reserved for secondary metadata and disabled rows, not for the one
    sentence that explains why the dialog opened."""
    palette = APP_CONFIG.get_current_palette()
    dialog = ConfirmDialog(None, "برنامه در حال اجراست",
                           "یک نسخه دیگر از برنامه در حال اجرا است.")
    assert palette["TEXT_COLOR"] in dialog.message_label.styleSheet()
    assert palette["GREY_COLOR"] not in dialog.message_label.styleSheet()
    # The title keeps its own (already readable) style.
    assert palette["TEXT_COLOR"] in dialog.title_label.styleSheet()


def test_confirm_dialog_short_message_leaves_no_dead_space(qtbot):
    """Spacing regression: the word-wrapped message label's sizeHint badly
    over-estimated short one-line messages, and the surplus height was
    smeared across the title and message rows — a visible empty band
    between the header and the reason text. The label is pinned to its real
    heightForWidth need, so both rows sit at their exact height."""
    dialog = ConfirmDialog(None, "برنامه در حال اجراست",
                           "یک نسخه دیگر از برنامه در حال اجرا است.")
    qtbot.addWidget(dialog)
    dialog.adjustSize()
    dialog.show()
    margins = dialog.layout().contentsMargins()
    inner_width = dialog.width() - margins.left() - margins.right()
    needed = dialog.message_label.heightForWidth(inner_width)
    assert needed > 0
    # The message occupies exactly its wrapped height (no dead band around it)…
    assert dialog.message_label.height() == needed
    # …and the title gets exactly its own one-line height (no surplus to smear).
    assert dialog.title_label.height() == dialog.title_label.sizeHint().height()


def test_confirm_dialog_wrapped_message_still_fits(qtbot):
    """A message that wraps to several lines keeps fitting: the pin uses the
    same heightForWidth measurement the layout grants, so nothing clips."""
    dialog = ConfirmDialog(None, "عنوان",
                           "این پیام نسبتاً طولانی برای آزمودن شکستن خط در عرض کارت محاوره "
                           "عمداً نوشته شده است تا رفتار چیدمان در حالت دو یا سه خطی بررسی شود")
    qtbot.addWidget(dialog)
    dialog.adjustSize()
    dialog.show()
    margins = dialog.layout().contentsMargins()
    inner_width = dialog.width() - margins.left() - margins.right()
    needed = dialog.message_label.heightForWidth(inner_width)
    assert dialog.message_label.height() == needed
    assert dialog.height() >= dialog.layout().minimumSize().height()


# --- event year cap and greyed-out year field ---

def test_event_year_input_rejects_years_beyond_calendar_range(manager):
    """Years the calendar UI cannot reach (go-to-date allows 1200..1600)
    must not produce an event date."""
    from ui.widgets.event_input import MAX_EVENT_YEAR, MIN_EVENT_YEAR
    manager._on_add_requested()
    widget = manager.event_input_widget
    widget.month_combo.setCurrentIndex(widget.month_combo.findData(1))
    widget.day_combo.setCurrentIndex(widget.day_combo.findData(1))
    widget.year_input.setText(to_persian_digits(3213))
    assert widget.event_date() is None
    assert widget.date_row._year_is_out_of_range() is True
    widget.year_input.setText(to_persian_digits(MIN_EVENT_YEAR))
    assert widget.date_row._year_is_out_of_range() is False
    assert widget.event_date() == jdatetime.date(MIN_EVENT_YEAR, 1, 1)
    widget.year_input.setText(to_persian_digits(MAX_EVENT_YEAR))
    assert widget.event_date() == jdatetime.date(MAX_EVENT_YEAR, 1, 1)
    widget.year_input.setText(to_persian_digits(MIN_EVENT_YEAR - 1))
    assert widget.event_date() is None


def test_event_save_blocked_for_out_of_range_year(manager, qtbot):
    """Saving with an unreachable year flags the error and keeps the editor open."""
    manager._on_add_requested()
    widget = manager.event_input_widget
    widget.text_edit.setPlainText("دور از دسترس")
    widget.year_input.setText(to_persian_digits(3213))
    widget._on_save()
    assert widget.isVisible()                    # editor stays open
    assert widget.date_row._year_error is True   # red error border is on
    assert widget.year_input.styleSheet() == error_line_edit_stylesheet(
        APP_CONFIG.get_current_palette(),
        **widget.date_row._year_style_kwargs(True))
    assert manager.controller.user_events == {}


def test_event_year_field_greyed_for_recurring_events(manager):
    """Monthly/yearly events need no year: the field disables and re-enables."""
    manager._on_add_requested()
    widget = manager.event_input_widget
    assert widget.year_input.isEnabled()         # one-time: editable
    widget.recurrence_combo.setCurrentIndex(widget.recurrence_combo.findText("سالانه"))
    assert not widget.year_input.isEnabled()
    widget.recurrence_combo.setCurrentIndex(widget.recurrence_combo.findText("ماهانه"))
    assert not widget.year_input.isEnabled()
    widget.recurrence_combo.setCurrentIndex(widget.recurrence_combo.findText("بدون تکرار"))
    assert widget.year_input.isEnabled()


def test_event_recurring_saves_even_with_unusable_year(manager):
    """Recurring keys drop the year, so a greyed/leftover year must not block."""
    manager._on_add_requested()
    widget = manager.event_input_widget
    widget.recurrence_combo.setCurrentIndex(widget.recurrence_combo.findText("ماهانه"))
    widget.year_input.setText(to_persian_digits(9999))  # greyed, out of range
    manager._on_edit_saved("روز ماه", RECURRENCE_MONTHLY, False, None)
    today = jdatetime.date.today()
    assert manager.controller.user_events[make_event_key(today, RECURRENCE_MONTHLY)]["text"] == "روز ماه"


# --- centered combo items ---

def test_manager_filter_combo_items_are_centered(manager):
    """Every dropdown row of the filter combos carries the centered role.

    The role combines the horizontal and vertical alignment bits: a
    horizontal-only value paints an empty band under the last popup option.
    """
    from PySide6.QtCore import Qt as QtCoreQt
    expected = QtCoreQt.AlignmentFlag.AlignHCenter | QtCoreQt.AlignmentFlag.AlignVCenter
    for combo in (manager.month_combo, manager.type_combo):
        assert combo.count() > 1
        for i in range(combo.count()):
            role = combo.itemData(i, QtCoreQt.ItemDataRole.TextAlignmentRole)
            assert role == expected


def test_event_input_date_combos_are_centered(manager):
    manager._on_add_requested()
    widget = manager.event_input_widget
    expected = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
    for combo in (widget.month_combo, widget.day_combo, widget.recurrence_combo):
        for i in range(combo.count()):
            role = combo.itemData(i, Qt.ItemDataRole.TextAlignmentRole)
            assert role == expected


def test_holiday_viewer_year_combo_items_are_centered():
    window = HolidayViewerWindow({1403: {(1, 1): ["عید"]}})
    expected = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
    for i in range(window.year_combo.count()):
        role = window.year_combo.itemData(i, Qt.ItemDataRole.TextAlignmentRole)
        assert role == expected
    window.close()


# --- «گذشته» type filter ---

def test_manager_past_type_filter_shows_only_expired_one_time_events(manager):
    """Choosing «گذشته» lists just the already-passed one-time events."""
    today = jdatetime.date.today()
    yesterday = today - datetime.timedelta(days=1)
    manager.controller.add_user_event(yesterday, "گذشته", "none", False)
    manager.controller.add_user_event(today, "امروز", "none", False)
    manager.controller.user_events["0000-05-05"] = {"text": "سالانه", "recurrence": "yearly", "remove_after_finish": False}

    manager.type_combo.setCurrentIndex(manager.type_combo.findData("past"))
    labels = [manager.rows_layout.itemAt(i).widget().text_label.text()
              for i in range(manager.rows_layout.count() - 1)
              if manager.rows_layout.itemAt(i).widget() is not None]
    assert labels == ["گذشته"]

    # The show-past checkbox stays irrelevant while «گذشته» is selected.
    manager.past_checkbox.setChecked(False)
    labels = [manager.rows_layout.itemAt(i).widget().text_label.text()
              for i in range(manager.rows_layout.count() - 1)
              if manager.rows_layout.itemAt(i).widget() is not None]
    assert labels == ["گذشته"]


# --- modal editor overlay ---

def test_manager_add_flow_blocks_background_while_open(manager):
    """The scrim covers the window while the editor is open and closes with it."""
    manager.show()
    manager._on_add_requested()
    assert manager.overlay_blocker.isVisible()
    assert manager.overlay_blocker.geometry() == manager.rect()
    manager._hide_event_input_widget()
    assert not manager.overlay_blocker.isVisible()


def test_manager_hide_window_tears_down_overlay(manager):
    """Reopening after hiding must not leave a stale click-eating scrim."""
    manager.show()
    manager._on_add_requested()
    assert manager.overlay_blocker.isVisible()
    manager.hide()
    assert not manager.overlay_blocker.isVisible()
    assert not manager.event_input_widget.isVisible()
    manager.show()
    assert not manager.overlay_blocker.isVisible()


def test_minimizing_the_manager_keeps_its_editor(manager):
    """R1: Qt fires hideEvent for a minimize too, and the teardown it
    carried used to close the open editor. The teardown is gated on
    ``isMinimized()``: the hidden-with-minimize-flag shape Windows
    delivers keeps the editor, its draft text and the scrim, and the
    restore brings them back exactly as left - while the real hide
    (the test above) still tears everything down."""
    manager._on_add_requested()
    editor = manager.event_input_widget
    editor.text_edit.setPlainText("پیش نویس")
    QApplication.processEvents()
    assert editor.isVisibleTo(manager)
    assert manager.overlay_blocker.isVisible()

    manager.setWindowState(manager.windowState() | Qt.WindowState.WindowMinimized)
    manager.hide()
    QApplication.processEvents()
    assert editor.isVisibleTo(manager)
    assert manager.overlay_blocker.isVisibleTo(manager)

    manager.setWindowState(Qt.WindowState.WindowNoState)
    manager.showNormal()
    QApplication.processEvents()
    assert editor.isVisible()
    assert editor.text_edit.toPlainText() == "پیش نویس"
    assert manager.overlay_blocker.isVisible()
    assert manager._editing_key is None

    # A real hide (no minimize flag) still tears everything down.
    manager.hide()
    QApplication.processEvents()
    assert not editor.isVisibleTo(manager)
    assert not manager.overlay_blocker.isVisible()


def _ink_columns(widget) -> list:
    """The glyph's ink columns inside a widget, left to right.

    A themed label paints no ground of its own, so what survives a grab is
    the ink - the one way to ask where a caption actually reads."""
    image = widget.grab().toImage()
    columns = []
    for x in range(image.width()):
        for y in range(image.height()):
            color = image.pixelColor(x, y)
            if color.alpha() > 0 and color.value() > 90:
                columns.append(x)
                break
    return columns


def test_the_manager_editor_rows_share_one_form_grid(manager):
    """K8 + O4 + R1: the wide editor keeps TWO edges, not one.

    The field rows («تاریخ», «تکرار:») keep the shared label column - one
    width, one trailing widget edge at the editor's content margin - and
    every caption's INK hugs its own control on the form's 12 px beat, so
    the shorter caption carries its slack at the column's reading-start
    side and the captions' reading-start ends are ragged by design. The
    toggles are NOT in that column: a checkbox names itself (caption and
    box in one widget, the compact card's shape), so both read on the
    editor's own content edge. Everything bare - the two toggles, the panel
    - runs at that same edge, flush with the text box and the title. The
    vertical rhythm is the one the date row and the text box already keep."""
    manager._on_add_requested()
    editor = manager.event_input_widget
    QApplication.processEvents()
    # The reminder is ON: the panel only has a geometry while it is shown,
    # and the bare-row rule has to hold in the state the user reads it in.
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    manager._fit_event_editor_overlay()
    QApplication.processEvents()
    editor.layout().activate()
    QApplication.processEvents()

    def box(widget):
        origin = widget.mapTo(editor, QPoint(0, 0))
        return origin.x(), origin.y(), widget.width(), widget.height()

    def right_edge(widget):
        return widget.mapTo(editor, QPoint(widget.width() - 1, 0)).x()

    recurrence_label = editor._row_labels[0]
    date_label = editor.date_row.row_label
    labels = (date_label, recurrence_label)
    labelled = ((date_label, editor.day_combo),
                (recurrence_label, editor.recurrence_combo))
    content_edge = right_edge(editor.text_edit)

    # One label column: one widget width, one widget edge. The ink hugs
    # each control instead, on the form's own beat.
    assert len({label.width() for label in labels}) == 1
    assert {right_edge(label) for label in labels} == {content_edge}
    ink_gaps = []
    ink_starts = []
    for label, control in labelled:
        columns = _ink_columns(label)
        assert columns, label.text()
        ink_edge = label.mapTo(editor, QPoint(min(columns), 0)).x()
        control_edge = control.mapTo(
            editor, QPoint(control.width() - 1, 0)).x() + 1
        ink_gaps.append(ink_edge - control_edge)
        ink_starts.append(label.mapTo(editor, QPoint(max(columns), 0)).x())
        label_x, label_y, _, label_h = box(label)
        control_x, control_y, control_w, control_h = box(control)
        assert abs((label_y + label_h / 2.0)
                   - (control_y + control_h / 2.0)) <= 1
    assert max(ink_gaps) - min(ink_gaps) <= 1, ink_gaps
    assert abs(ink_gaps[0] - 12) <= 1, ink_gaps
    # R1's trade: the reading-start ends are no longer on one beat.
    assert len(set(ink_starts)) > 1, ink_starts

    # One control column for the date row's fields and the combo, 12 px past
    # the label column.
    assert len({right_edge(control) for _, control in labelled}) == 1
    assert (content_edge - right_edge(labelled[0][1])
            == labels[0].width() + 12)
    # The date reads year, month, day from the left; day meets the caption.
    assert right_edge(editor.year_input) < box(editor.month_combo)[0]
    assert right_edge(editor.month_combo) < box(editor.day_combo)[0]
    # The row fills the form: the three fields reach the content edge on the
    # far side and the caption beat on the near one, so no dead air is
    # parked at the trailing end.
    assert box(editor.year_input)[0] == box(editor.text_edit)[0]
    assert abs(box(date_label)[0] - right_edge(editor.day_combo) - 12) <= 1

    # The bare rows run on the content edge itself.
    for widget in (editor.remove_after_finish_checkbox, editor.reminder_checkbox,
                   editor.lead_panel):
        assert right_edge(widget) == content_edge

    # Every vertical gap between the rows is the same one.
    rows = [
        (None, editor.title_label),
        (date_label, editor.day_combo),
        (None, editor.text_edit),
        (recurrence_label, editor.recurrence_combo),
        (None, editor.remove_after_finish_checkbox),
        (None, editor.reminder_checkbox),
    ]
    spans = []
    for label, control in rows:
        widgets = [widget for widget in (label, control) if widget is not None]
        tops = [box(widget)[1] for widget in widgets]
        bottoms = [box(widget)[1] + box(widget)[3] for widget in widgets]
        spans.append((min(tops), max(bottoms)))
    gaps = [spans[index + 1][0] - spans[index][1]
            for index in range(len(spans) - 1)]
    # The date row and the text box keep the reference gap.
    reference = spans[2][0] - spans[1][1]
    assert gaps == [reference] * len(gaps)


def test_both_toggles_read_as_one_kind_of_control(manager):
    """The reminder gate and the auto-delete box are the same control.

    They used to be two shapes: the auto-delete caption belonged to its own
    widget on the content edge, while the gate was a captionless box named by
    a caption in the form's label column - so the two toggles read as two
    different kinds of thing, and a press on the gate's caption took a
    different path through the press than its own glyph did. Both are
    captioned boxes now: one widget, one caption at the reading edge, one
    glyph beat, one face, one press path."""
    manager._on_add_requested()
    editor = manager.event_input_widget
    QApplication.processEvents()
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    manager._fit_event_editor_overlay()
    QApplication.processEvents()
    editor.layout().activate()
    QApplication.processEvents()

    def right_edge(widget):
        return widget.mapTo(editor, QPoint(widget.width() - 1, 0)).x()

    auto_delete = editor.remove_after_finish_checkbox
    gate = editor.reminder_checkbox
    assert auto_delete.text_label.isVisible()
    assert gate.text_label.isVisible()
    assert gate.text_label.text() == "یادآوری"
    for box in (auto_delete, gate):
        # The caption leads the row: it reads at the widget's reading edge,
        # with a checkbox's 3 px contents margin and nothing else.
        assert right_edge(box) == right_edge(box.text_label) + 3
        # The glyph sits the box slot left of the caption, at the one 4 px
        # beat every captioned box keeps.
        assert box.icon_label.width() == box.BOX_SLOT_PX
        assert (box.text_label.x()
                - (box.icon_label.x() + box.icon_label.width())) == 4
        ink = _ink_columns(box.icon_label)
        assert min(ink) == 0
        assert max(ink) < box.icon_label.width() - 1
    # One caption face: the two toggles cannot drift apart.
    assert (auto_delete.text_label.styleSheet()
            == gate.text_label.styleSheet())
    # And no label-column caption is left naming the gate.
    assert [label.text() for label in editor._row_labels] == ["تکرار:"]


def test_the_label_column_is_exactly_its_widest_caption(manager):
    """The column is the widest form caption's own advance, with no padding.

    The +4 this used to carry pushed every control 4 px past the shared
    12 px beat. The column now holds the field captions only («تاریخ»,
    «تکرار:») - each toggle names itself - and rides the date row's own
    caption knobs, so a retune of that face cannot leave the column
    measuring the old one.
    """
    manager._on_add_requested()
    editor = manager.event_input_widget
    QApplication.processEvents()
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(editor.date_row.ROW_LABEL_SIZE_PX)
    font.setBold(editor.date_row.ROW_LABEL_BOLD)
    metrics = QFontMetrics(font)
    recurrence_label = editor._row_labels[0]
    date_label = editor.date_row.row_label
    widest = max(metrics.horizontalAdvance(label.text())
                 for label in (date_label, recurrence_label))
    assert recurrence_label.text() == "تکرار:"
    assert widest == max(metrics.horizontalAdvance("تاریخ"),
                         metrics.horizontalAdvance("تکرار:"))
    for label in (date_label, recurrence_label):
        assert label.width() == widest


def test_the_one_kept_caption_colon_rides_on_the_control_side(manager):
    """«تکرار:» is the editor's one caption colon, and it reads at the
    caption's left end - the control's side.

    The colon is the caption's trailing run; under RTL that is the word's
    left end, which is where R1 puts the ink (the captions are aligned to
    the control side). «تاریخ» carries none: a column-only caption is
    separated from its control by the 12 px gap itself, and the toggles
    carry their caption inside the widget. Pixel extents alone cannot tell
    which glyph sits at which end - both ends move alike when the colon is
    dropped - so the check reads the laid-out glyph positions: the colon
    paints at x=0 of the line. A leading-colon twin is the discriminating
    control: the same glyph then lands on the far (reading-start) side.
    """
    manager._on_add_requested()
    editor = manager.event_input_widget
    QApplication.processEvents()

    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(13)
    font.setBold(True)

    def colon_columns(text):
        """The colon glyph's x positions in a right-to-left laid-out line."""
        layout = QTextLayout(text, font)
        option = QTextOption()
        option.setTextDirection(Qt.LayoutDirection.RightToLeft)
        layout.setTextOption(option)
        layout.beginLayout()
        line = layout.createLine()
        layout.endLayout()
        found = []
        for run in line.glyphRuns():
            colon_glyphs = run.rawFont().glyphIndexesForString(":")
            for index, glyph in enumerate(run.glyphIndexes()):
                if glyph in colon_glyphs:
                    found.append(run.positions()[index].x())
        return found, line.naturalTextWidth()

    labels = (*editor._row_labels, editor.date_row.row_label)
    assert [label.text() for label in labels] == ["تکرار:", "تاریخ"]
    text = "تکرار:"
    with_colon, width = colon_columns(text)
    assert len(with_colon) == 1, text
    # The control side is the line's left end under RTL.
    assert with_colon[0] < width / 2.0, text
    assert with_colon[0] <= 1.0, text
    # Control: the same colon, logically first, lands on the other side.
    leading, leading_width = colon_columns(":" + text.rstrip(":"))
    assert len(leading) == 1
    assert leading[0] > leading_width / 2.0


def test_the_clock_gaps_match_in_both_editors(tray, qtbot):
    """The clock reads «[۱۹] : [۵۰]» with the same 2 px beat in both editor
    shapes.

    The wide editor's clock row left the field unaligned, so the row's
    leftover width landed inside the field and the box layout spread it
    into the hour/colon/minute gaps; the compact shape anchors the field
    and keeps its own width.
    """
    def gaps(field):
        hour = field._hour_cell
        colon = field._colon
        minute = field._minute_cell
        assert hour.x() + hour.width() <= colon.x() <= minute.x()
        return (colon.x() - (hour.x() + hour.width()),
                minute.x() - (colon.x() + colon.width()))

    manager = tray._open_event_manager()
    manager = tray.event_manager_window
    qtbot.addWidget(manager)
    QApplication.processEvents()
    manager._on_add_requested()
    wide_editor = manager.event_input_widget
    QApplication.processEvents()
    wide_editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    manager._fit_event_editor_overlay()
    QApplication.processEvents()
    wide_editor.layout().activate()
    QApplication.processEvents()
    wide_field = wide_editor.time_field
    assert wide_field.isVisible()
    # The field keeps its own width: a stretched field is what spread the
    # gaps in the first place.
    assert wide_field.width() == wide_field.sizeHint().width()
    wide_gaps = gaps(wide_field)
    assert wide_gaps == (2, 2)

    manager.close()
    QApplication.processEvents()

    tray.show_calendar()
    QApplication.processEvents()
    tray.calendar_widget._show_event_input_widget(jdatetime.date.today())
    QApplication.processEvents()
    compact_editor = tray.calendar_widget.event_input_widget
    QTest.mouseClick(compact_editor.reminder_checkbox,
                     Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    # The clock lives on the sub-page: it only has a geometry once the pill
    # opens it.
    QTest.mouseClick(compact_editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    compact_field = compact_editor.time_field
    assert compact_field.isVisible()
    assert compact_field.width() == compact_field.sizeHint().width()
    assert gaps(compact_field) == wide_gaps
    tray.calendar_widget.hide()
    QApplication.processEvents()


def test_the_manager_editor_bare_rows_ink_on_the_content_edge(manager):
    """Bare rows follow the content edge, with space for checkbox focus rings.

    The panel used to hang on the control column, so its rows sat ~60 px
    inside the editor's own edge while the title above them ran to it: two
    reading edges in one form. The widgets' geometry says where a row is,
    but only the ink says where it READS, so both are asked."""
    manager._on_add_requested()
    editor = manager.event_input_widget
    QApplication.processEvents()
    editor.date_row.set_date(jdatetime.date.today() + jdatetime.timedelta(days=60))
    QApplication.processEvents()
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    # A lead with days: the «هر روز» row exists, so its caption inks too.
    editor.lead_picker._chips[7].click()
    QApplication.processEvents()
    manager._fit_event_editor_overlay()
    QApplication.processEvents()
    editor.layout().activate()
    QApplication.processEvents()

    panel = editor.lead_panel
    content_edge = editor.text_edit.mapTo(
        editor, QPoint(editor.text_edit.width() - 1, 0)).x()

    def ink_right(label):
        columns = _ink_columns(label)
        assert columns, label.text()
        return label.mapTo(editor, QPoint(max(columns), 0)).x()

    auto_delete_caption = editor.remove_after_finish_checkbox.text_label
    assert auto_delete_caption.isVisible()
    assert abs(ink_right(auto_delete_caption) - (content_edge - 3)) <= 1

    assert panel.daily_row.isVisible()
    daily_caption = panel.daily_row.checkbox.text_label
    assert daily_caption.isVisible()
    assert abs(ink_right(daily_caption) - (content_edge - 3)) <= 1
    for label in (panel.lead_heading, panel.time_heading, panel.summary_label):
        assert label.isVisible()
        assert abs(ink_right(label) - content_edge) <= 1, label.text()

    # The chip row is a row of widgets, so its edge is its geometry, not its
    # ink: the chips start at the same reading edge.
    chips = [chip for chip in panel.lead_picker._chips.values()
             if not chip.isHidden()]
    assert chips
    assert max(chip.mapTo(editor, QPoint(chip.width() - 1, 0)).x()
               for chip in chips) == content_edge


def test_manager_rows_rebuild_after_midnight(manager, monkeypatch):
    """R2: the rows' expired/spent verdicts are decided when refresh_list
    builds them, against the build day. A manager that sat across midnight
    (its reopen rebuild skipped while the store and the ack list matched)
    used to show yesterday's verdicts; the freshness snapshot carries the
    build date, so the next show rebuilds and a today event turns expired
    with its chip grey - no store change at all."""
    class FakeDayN(jdatetime.date):
        @classmethod
        def today(cls):
            return cls(1405, 8, 26)

    monkeypatch.setattr(manager_module.jdatetime, "date", FakeDayN)
    manager.controller.user_events["1405-08-26"] = {
        "text": "یادداشت امروز", "recurrence": "none", "remove_after_finish": False,
        "reminder": {"days_before": 0, "time": "09:00"}}
    manager.past_checkbox.setChecked(True)  # expired rows stay listed
    manager.refresh_list()
    row = manager._rows[0]
    assert row._expired is False
    palette = APP_CONFIG.get_current_palette()
    assert _label_color(row.bell_label) == palette['ACCENT_COLOR']

    class FakeDayN1(jdatetime.date):
        @classmethod
        def today(cls):
            return cls(1405, 8, 27)

    monkeypatch.setattr(manager_module.jdatetime, "date", FakeDayN1)
    # No store change, no ack change - only the day moved. The show-time
    # freshness check must still force the rebuild.
    manager.hide()
    manager.show()
    row = manager._rows[0]
    assert row.key == "1405-08-26"
    assert row._expired is True
    spent = _spent_chip_ink(palette, expired=True, minimum=3.0)
    assert _label_color(row.bell_label) == spent
    assert _label_color(row.clock_label) == _spent_chip_ink(palette, expired=True)
    # The row's title keeps the pack's own grey (outside the muted-ink
    # floor's scope): the rebuild still greys it with the row.
    assert palette['GREY_COLOR'] in row.text_label.styleSheet()


# --- text-only import/export buttons, short search placeholder ---

def test_manager_import_export_buttons_are_text_only(manager):
    """Two rounds of footer icons (inline FA glyphs, then pre-rendered
    QIcons) both looked bad on the user's machine; the buttons now carry
    their clear Persian labels alone."""
    assert manager.export_button.icon().isNull()
    assert manager.import_button.icon().isNull()
    assert manager.export_button.text() == "خروجی گرفتن"
    assert manager.import_button.text() == "وارد کردن"


def test_manager_search_placeholder_is_short_enough_to_fit(manager):
    """The filter row shares its width with two combos and a checkbox; the
    long placeholder elided to a stub, the short one must stay whole."""
    assert manager.search_input.placeholderText() == "جستجو…"


def test_manager_search_placeholder_pins_to_physical_right_edge(manager):
    """The manager window is RTL, where a bare AlignRight reads as
    "trailing" = the visual LEFT edge - the misplaced «جستجو…» the user
    saw. AlignAbsolute opts out of the mirroring so the placeholder, the
    text and the caret all sit on the physical right."""
    alignment = manager.search_input.alignment()
    assert alignment & Qt.AlignmentFlag.AlignRight
    assert alignment & Qt.AlignmentFlag.AlignAbsolute


# --- import/export dialog flows -----------------------------------------------------------

def _write_import_file(tmp_path, events):
    import json

    from utils.event_io import EVENTS_STORE_VERSION

    path = tmp_path / "import.json"
    path.write_text(json.dumps({"version": EVENTS_STORE_VERSION, "events": events},
                               ensure_ascii=False), encoding="utf-8")
    return str(path)


def _entry(text, recurrence="none", remove_after_finish=False):
    return {"text": text, "recurrence": recurrence, "remove_after_finish": remove_after_finish}


def test_import_events_from_dialog_success(manager, monkeypatch, tmp_path):
    import_file = _write_import_file(tmp_path, {"1405-08-01": _entry("imported")})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))
    boxes = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: boxes.append(a)))

    assert manager._import_events_from_dialog() is True
    assert manager.controller.user_events["1405-08-01"]["text"] == "imported"
    assert boxes  # summary box shown
    # A clean file never carries the dropped-reminder line.
    assert "یادآوری نامعتبر" not in boxes[0][2]


def test_import_summary_names_dropped_reminders(manager, monkeypatch, tmp_path):
    """A reminder the normalizer rejected is dropped by fault isolation -
    the event survives without it - and the summary says so once the file
    carried at least one: the user must not lose reminders silently."""
    entry = _entry("imported")
    entry["reminder"] = {"days_before": "soon"}
    import_file = _write_import_file(tmp_path, {"1405-08-01": entry})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))
    boxes = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: boxes.append((a[1], a[2]))))

    assert manager._import_events_from_dialog() is True
    stored = manager.controller.user_events["1405-08-01"]
    assert stored["text"] == "imported"
    assert "reminder" not in stored
    assert len(boxes) == 1
    summary = boxes[0][1]
    assert "وارد شد" in summary
    assert "یادآوری نامعتبر نادیده گرفته شد" in summary


def test_import_events_from_dialog_canceled(manager, monkeypatch):
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: ("", "")))
    assert manager._import_events_from_dialog() is False


def test_import_events_from_dialog_bad_file(manager, monkeypatch, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("}not json{", encoding="utf-8")
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (str(bad), "")))
    errors = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: errors.append(a)))
    assert manager._import_events_from_dialog() is False
    assert errors


def test_export_events_empty_shows_info(manager, monkeypatch):
    manager.controller.user_events = {}
    boxes = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: boxes.append(a)))
    assert manager._export_events_to_dialog() is False
    assert boxes


def test_export_events_success(manager, monkeypatch, tmp_path):
    manager.controller.add_user_event(jdatetime.date(1405, 9, 10), "export me", "none", False)
    out = tmp_path / "out.json"
    monkeypatch.setattr(manager_module.QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (str(out), "")))
    boxes = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: boxes.append(a)))
    assert manager._export_events_to_dialog() is True
    assert out.exists()
    manager.controller.remove_user_event(jdatetime.date(1405, 9, 10))


def test_export_events_canceled(manager, monkeypatch):
    manager.controller.add_user_event(jdatetime.date(1405, 9, 11), "keep", "none", False)
    monkeypatch.setattr(manager_module.QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: ("", "")))
    assert manager._export_events_to_dialog() is False
    manager.controller.remove_user_event(jdatetime.date(1405, 9, 11))


def test_import_warns_and_aborts_on_exact_key_collision(manager, monkeypatch, tmp_path):
    manager.controller.user_events = {"1405-08-01": _entry("existing event")}
    import_file = _write_import_file(tmp_path, {"1405-08-01": _entry("imported event")})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))
    asks = []

    def fake_ask(parent, title, message, **kwargs):
        asks.append((title, message, kwargs))
        return False  # user declines

    monkeypatch.setattr(manager_module.ConfirmDialog, "ask", staticmethod(fake_ask))
    assert manager._import_events_from_dialog() is False
    # Nothing changed: the store still holds the original event.
    assert manager.controller.user_events == {"1405-08-01": _entry("existing event")}
    assert len(asks) == 1
    title, message, kwargs = asks[0]
    assert title == "وارد کردن رویدادها"
    assert "جایگزین" in message
    assert kwargs["detail"] == "existing event"


def test_import_confirms_before_replacing_on_exact_collision(manager, monkeypatch, tmp_path):
    manager.controller.user_events = {"1405-08-01": _entry("existing event")}
    import_file = _write_import_file(tmp_path, {"1405-08-01": _entry("imported event")})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))
    monkeypatch.setattr(manager_module.ConfirmDialog, "ask", staticmethod(lambda *a, **k: True))
    boxes = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: boxes.append((a[1], a[2]))))
    assert manager._import_events_from_dialog() is True
    assert manager.controller.user_events == {"1405-08-01": _entry("imported event")}
    # Summary mentions both the import and the replacement (Grok's «N جایگزین شد»).
    summary = boxes[0][1]
    assert "وارد شد" in summary and "جایگزین شد" in summary


def test_import_keeps_same_date_other_text_events_independent(manager, monkeypatch, tmp_path):
    """One-time and yearly entries that share a visible day but tell
    different stories are independent events: no replacement is confirmed
    and none happens - the imported event lands beside the existing one."""
    manager.controller.user_events = {"1405-08-01": _entry("one-time existing")}
    import_file = _write_import_file(tmp_path, {"0000-08-01": _entry("yearly imported", "yearly")})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))

    def boom(*a, **k):
        raise AssertionError("different-text same-date events must not reach the confirm")

    monkeypatch.setattr(manager_module.ConfirmDialog, "ask", staticmethod(boom))
    boxes = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: boxes.append(a)))
    assert manager._import_events_from_dialog() is True
    assert set(manager.controller.user_events) == {
        "1405-08-01", "0000-08-01"}


def test_import_confirms_on_same_text_cross_representation(manager, monkeypatch, tmp_path):
    """The same words under another key shape are one event's representation
    upgrade: a yearly file key over a one-time store key still confirms -
    and keeps the promise exactly - when the user accepts."""
    manager.controller.user_events = {"1405-08-01": _entry("same words")}
    import_file = _write_import_file(tmp_path, {"0000-08-01": _entry("same words", "yearly")})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))
    asks = []

    def fake_ask(parent, title, message, **kwargs):
        asks.append((message, kwargs))
        return True

    monkeypatch.setattr(manager_module.ConfirmDialog, "ask", staticmethod(fake_ask))
    boxes = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: boxes.append(a)))
    assert manager._import_events_from_dialog() is True
    # The confirm promised exactly ONE replacement:
    assert len(asks) == 1 and "جایگزین" in asks[0][0]
    assert asks[0][1]["detail"] == "same words"
    assert manager.controller.user_events == {"0000-08-01": _entry("same words", "yearly")}


def test_import_without_collisions_never_asks(manager, monkeypatch, tmp_path):
    manager.controller.user_events = {"1405-08-01": _entry("existing")}
    import_file = _write_import_file(tmp_path, {"1406-03-05": _entry("imported")})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))

    def boom(*a, **k):
        raise AssertionError("confirm dialog must not appear without collisions")

    monkeypatch.setattr(manager_module.ConfirmDialog, "ask", staticmethod(boom))
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify", staticmethod(lambda *a, **k: None))
    assert manager._import_events_from_dialog() is True
    assert set(manager.controller.user_events) == {"1405-08-01", "1406-03-05"}


def test_import_of_already_reflected_file_skips_and_never_asks(manager, monkeypatch, tmp_path):
    """Entries the store already holds exactly are skips, not replacements:
    re-importing an export neither replaces events nor asks about them, and
    the summary names the skipped count."""
    manager.controller.user_events = {"1405-08-01": _entry("already here"),
                                      "0000-09-01": _entry("yearly store", "yearly")}
    import_file = _write_import_file(
        tmp_path,
        {"1405-08-01": _entry("already here"),
         "0000-09-01": _entry("yearly store", "yearly"),
         "1406-02-14": _entry("fresh")})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))

    def boom(*a, **k):
        raise AssertionError("identical entries must not reach the confirmation")

    monkeypatch.setattr(manager_module.ConfirmDialog, "ask", staticmethod(boom))
    boxes = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: boxes.append(a[2])))
    assert manager._import_events_from_dialog() is True
    assert set(manager.controller.user_events) == {"1405-08-01", "0000-09-01", "1406-02-14"}
    assert len(boxes) == 1
    assert "۲ مورد تکراری نادیده گرفته شد" in boxes[0]


def test_import_of_only_identical_entries_is_a_zero_work_plan(manager, monkeypatch, tmp_path):
    """A file holding nothing new is a 0-work plan end to end: no collision
    confirmation is asked, the store keeps every original entry, and the
    single summary names the skipped-duplicate count."""
    manager.controller.user_events = {"1405-08-01": _entry("already here"),
                                      "0000-09-01": _entry("yearly store", "yearly")}
    import_file = _write_import_file(
        tmp_path,
        {"1405-08-01": _entry("already here"),
         "0000-09-01": _entry("yearly store", "yearly")})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))

    def boom(*a, **k):
        raise AssertionError("identical entries must not reach the confirmation")

    monkeypatch.setattr(manager_module.ConfirmDialog, "ask", staticmethod(boom))
    boxes = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: boxes.append(a[2])))
    assert manager._import_events_from_dialog() is True
    assert manager.controller.user_events == {"1405-08-01": _entry("already here"),
                                              "0000-09-01": _entry("yearly store", "yearly")}
    assert len(boxes) == 1
    assert "۲ مورد تکراری نادیده گرفته شد" in boxes[0]


def test_import_save_failure_leaves_disk_and_memory_untouched(manager, monkeypatch, tmp_path):
    """Review item #2, failure side: with the single atomic save there is no
    half-imported file to outlive the in-memory rollback."""
    import json

    original = {"version": 2, "events": {"1405-08-01": _entry("existing event")}}
    store = APP_CONFIG.USER_EVENTS_FILE_PATH
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
    manager.controller.user_events = {"1405-08-01": _entry("existing event")}

    import_file = _write_import_file(tmp_path, {"1406-01-01": _entry("imported")})
    monkeypatch.setattr(manager_module.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (import_file, "")))
    errors = []
    monkeypatch.setattr(manager_module.ConfirmDialog, "notify",
                        staticmethod(lambda *a, **k: errors.append(a)))
    monkeypatch.setattr(event_service_module, "save_user_events", lambda events: False)

    assert manager._import_events_from_dialog() is False
    assert manager.controller.user_events == {"1405-08-01": _entry("existing event")}
    assert json.loads(store.read_text(encoding="utf-8")) == original, \
        "the store file must be byte-identical after a failed import"
    assert errors  # themed failure notice shown


# --- month combo greyed out for monthly events ---

def test_event_month_combo_greyed_for_monthly_events(manager):
    """Monthly keys anchor to the day only, so the month combo joins the year
    field in the disabled state; yearly and one-time keep it enabled."""
    manager._on_add_requested()
    widget = manager.event_input_widget
    assert widget.month_combo.isEnabled()            # one-time: month matters
    widget.recurrence_combo.setCurrentIndex(widget.recurrence_combo.findText("سالانه"))
    assert widget.month_combo.isEnabled()            # yearly still needs the month
    widget.recurrence_combo.setCurrentIndex(widget.recurrence_combo.findText("ماهانه"))
    assert not widget.month_combo.isEnabled()        # monthly: day is the anchor
    widget.recurrence_combo.setCurrentIndex(widget.recurrence_combo.findText("بدون تکرار"))
    assert widget.month_combo.isEnabled()


# --- year range hint next to the red border ---

def test_year_range_hint_appears_only_for_out_of_range_year(manager):
    """The red border says 'wrong'; the hint label states the 1200..1600
    range and disappears again for a valid year."""
    manager._on_add_requested()
    widget = manager.event_input_widget
    widget.year_input.setText(to_persian_digits(1404))
    assert widget.year_hint_label.isHidden()
    widget.year_input.setText(to_persian_digits(3213))
    assert not widget.year_hint_label.isHidden()
    assert "۱۲۰۰" in widget.year_hint_label.text() and "۱۶۰۰" in widget.year_hint_label.text()
    widget.year_input.setText(to_persian_digits(1200))
    assert widget.year_hint_label.isHidden()
    widget.year_input.setText(to_persian_digits(1601))
    assert not widget.year_hint_label.isHidden()
    widget.year_input.setText(to_persian_digits(1600))
    assert widget.year_hint_label.isHidden()


def test_editing_flow_never_inherits_year_hint(manager):
    """Opening the editor without the date picker resets any stale error,
    so an invalid year from a cancelled add attempt never leaks into edit."""
    manager._on_add_requested()
    widget = manager.event_input_widget
    widget.year_input.setText(to_persian_digits(3213))
    assert widget.year_hint_label.isVisibleTo(widget)
    manager._hide_event_input_widget()           # user cancels the add flow
    key = make_event_key(jdatetime.date.today(), RECURRENCE_NONE)
    manager.controller.user_events[key] = {
        "text": "موجود", "recurrence": RECURRENCE_NONE, "remove_after_finish": False}
    manager._on_edit_requested(key)
    assert widget.year_hint_label.isHidden()


# --- plain converter-style combos (no dead space under the last option) ---

def test_manager_and_viewer_combos_match_the_working_converter_recipe(manager):
    """The dropdowns retain their size-adjust policy."""
    from PySide6.QtWidgets import QComboBox
    for combo in (manager.month_combo, manager.type_combo):
        assert isinstance(combo, QComboBox)
        assert combo.sizeAdjustPolicy() != QComboBox.SizeAdjustPolicy.AdjustToContents
    window = HolidayViewerWindow({1403: {(1, 1): ["عید"]}})
    try:
        assert isinstance(window.year_combo, QComboBox)
        assert (window.year_combo.sizeAdjustPolicy()
                != QComboBox.SizeAdjustPolicy.AdjustToContents)
    finally:
        window.close()


# --- auto-delete marker on rows flagged to remove after their date ---

def test_manager_rows_mark_auto_delete_events(manager):
    """A flagged row carries the marker in its own tag label beside the
    date and explains it on hover; every other one-time row stays plain."""
    today = jdatetime.date.today()
    key = make_event_key(today, RECURRENCE_NONE)
    manager.controller.add_user_event(today, "یک‌بار مصرف", "none", False)
    manager.controller.user_events[key]["remove_after_finish"] = True
    manager.controller.add_user_event(today - datetime.timedelta(days=1),
                                      "معمولی", "none", False)
    manager.refresh_list()
    rows = [manager.rows_layout.itemAt(i).widget()
            for i in range(manager.rows_layout.count() - 1)
            if manager.rows_layout.itemAt(i).widget() is not None]
    assert len(rows) == 2
    tagged = [row for row in rows if row.tag_label is not None]
    assert len(tagged) == 1
    assert AUTO_DELETE_MARKER in tagged[0].tag_label.text()
    assert AUTO_DELETE_MARKER not in tagged[0].date_label.text()
    # The explanation rides the themed tooltip on the tag itself, stored
    # rather than handed to Qt.
    assert tagged[0].tag_label._tooltip_text == AUTO_DELETE_TOOLTIP
    assert tagged[0].date_label._tooltip_text == ""


def test_manager_row_actions_are_themed_icon_buttons(manager):
    """Edit/delete are icon buttons: the glyph is the button's text, the tooltip
    is the app's own (never Qt's, which would be an unthemed box) and the
    accessible name is what the icon means for a screen reader."""
    manager.controller.add_user_event(jdatetime.date.today(), "رویداد", "none", False)
    manager.refresh_list()
    row = manager.rows_layout.itemAt(0).widget()

    assert row.edit_button.text() == APP_CONFIG.FAS.FA_PEN
    assert row.delete_button.text() == APP_CONFIG.FAS.FA_TRASH
    assert row.edit_button._tooltip_text == "ویرایش"
    assert row.edit_button.toolTip() == ""
    assert row.edit_button.accessibleName() == "ویرایش"
    assert row.delete_button.accessibleName() == "حذف"
    # Only the destructive action is coloured.
    assert row.edit_button.TOOLTIP_TONE == "neutral"
    assert row.delete_button.TOOLTIP_TONE == "danger"


# --- reminder line on rows (the bell, the clock and the lead) ------------------------

def _row_with_reminder(entry, expired=False):
    entry = dict(entry)
    entry[REMINDER_FIELD] = {"days_before": 2, "time": "09:30"}
    return EventRow("1405-08-25", entry, expired)


def _label_color(label):
    """The colour declaration of one meta label's stylesheet."""
    sheet = label.styleSheet()
    start = sheet.index("color: ") + len("color: ")
    return sheet[start:].split(";")[0].strip()


def test_a_reminder_line_shows_the_bell_clock_and_lead():
    row = _row_with_reminder({"text": "Doctor", "recurrence": "none",
                              "remove_after_finish": False})
    assert row.bell_label.text() == APP_CONFIG.FAS.FA_BELL
    assert row.clock_label.text() == "۰۹:۳۰"
    # The lead wording rides the shared owner with its bidi mark for the
    # editor's combo; zero-width and invisible in the row's QLabel.
    assert row.lead_label.text() == "\u200f۲ روز قبل"
    assert _label_color(row.bell_label) == APP_CONFIG.current_palette["ACCENT_COLOR"]
    # Nothing inside the live chip is muted: the clock and the lead read
    # the row's own text colour.
    assert _label_color(row.clock_label) == APP_CONFIG.current_palette["TEXT_COLOR"]
    assert _label_color(row.lead_label) == APP_CONFIG.current_palette["TEXT_COLOR"]


def test_the_reminder_line_reads_date_then_chip_in_one_direction():
    """The date line's segments are separate labels laid out in reading
    order: one rich-text line reordered its runs across the span
    boundaries - the lead's digit stranded beside the date and «۲ روز
    قبل» read at the far end, and the auto-delete marker in the line
    scrambled it again even with run-boundary marks - while one label
    per segment keeps every paragraph a single directional story.
    Inside the chip the bell, the clock, the divider and the lead keep
    that same one-label-per-segment order, and each label's direction is
    pinned: the clock is a digits-only run that must read left to right
    whatever sits beside it, the bell's glyph is strong LTR text that
    must never anchor a shared paragraph, the lead plain Persian."""
    row = _row_with_reminder({"text": "Doctor", "recurrence": "none",
                              "remove_after_finish": False})
    widgets = [row._reminder_chip.layout().itemAt(index).widget()
               for index in range(row._reminder_chip.layout().count())]
    assert [w for w in widgets if w is not None] == [
        row.bell_label, row.clock_label, row.reminder_divider,
        row.lead_label]
    # The meta row reads date, day counter, dot, chip: the counter
    # qualifies the date, the dot still separates the chip.
    meta_widgets = [row.meta_row.itemAt(index).widget()
                    for index in range(row.meta_row.count())]
    assert [w for w in meta_widgets if w is not None] == [
        row.date_label, row.countdown_label, row.meta_dot, row._reminder_chip]
    # The reading start stays pinned RTL: the digits-only date carries RLM.
    assert "\u200f" in row.date_label.text()
    # The separator dot rides BETWEEN the labels, not inside the date
    # text: the approved-image dot between the date and the chip (and,
    # with an auto-delete tag inside the date label, after the tag too).
    assert row.meta_dot.text() == "·"
    assert "·" not in row.date_label.text()
    assert row.bell_label.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert row.clock_label.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert row.lead_label.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert "-" not in row.clock_label.text() + row.lead_label.text()


def test_the_chip_divider_is_a_device_snapped_hairline():
    """The chip's one separator: 12px tall, in the pack's own grey,
    standing between the clock and the lead. The ink is the chip's job,
    snapped to the global device-pixel grid over a transparent spacer
    slot - a plain 1px widget's fill lands on fractional device
    positions at 125%/150%, which is what made some chip dividers look
    thicker than others. The ink is ONE device column: the hairline
    choice (rows=1 to the shared snapper), whose grid ratio stays the
    real one, so the column snaps and is identical on every row."""
    row = _row_with_reminder({"text": "Doctor", "recurrence": "none",
                              "remove_after_finish": False})
    chip = row._reminder_chip
    slot = row.reminder_divider
    assert isinstance(chip, manager_module._ReminderChip)
    assert chip._divider_slot is slot
    assert chip._divider_color == QColor(APP_CONFIG.current_palette["GREY_COLOR"])
    # The slot reserves room for the snapped ink and paints nothing.
    dpr = row.devicePixelRatioF()
    assert slot.maximumHeight() == 12
    assert slot.maximumWidth() == max(1, math.ceil(1.0 / dpr))
    assert slot.styleSheet() == ""


def test_the_reminder_segments_read_inside_one_chip():
    """The chip marks the bell+clock+lead run as one machine-made fact: a
    quiet filled rounded rect, no border, its fill derived from the pack
    (the row's own fill lifted toward the text colour) so it reads on
    every theme."""
    row = _row_with_reminder({"text": "Doctor", "recurrence": "none",
                              "remove_after_finish": False})
    chip = row._reminder_chip
    assert chip.objectName() == "ReminderChip"
    sheet = chip.styleSheet()
    assert "border: none" in sheet
    assert "border-radius: 6px" in sheet
    palette = APP_CONFIG.current_palette
    fill = mix_colors(palette["INPUT_BG_COLOR"], palette["TEXT_COLOR"], 0.07)
    assert f"background-color: {fill}" in sheet


def _spent_chip_ground(palette, expired=False):
    """The fill a spent chip's ink prints on: the live lift, or the grey
    wash an expired row swaps it for."""
    if expired:
        return mix_colors(palette["INPUT_BG_COLOR"], palette["GREY_COLOR"], 0.12)
    return mix_colors(palette["INPUT_BG_COLOR"], palette["TEXT_COLOR"], 0.07)


def _spent_chip_ink(palette, expired=False, minimum=4.5):
    source = muted_ink(palette, _spent_chip_ground(palette, expired), minimum=minimum)
    return mix_colors(palette["INPUT_BG_COLOR"], source, manager_module.SPENT_REMINDER_OPACITY)


def test_an_acked_reminder_fades_the_whole_chip():
    row = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none",
                                  "remove_after_finish": False,
                                  REMINDER_FIELD: {"days_before": 2, "time": "09:30"}},
                   False, reminder_acked=True)
    palette = APP_CONFIG.current_palette
    fill = mix_colors(palette["INPUT_BG_COLOR"], _spent_chip_ground(palette),
                      manager_module.SPENT_REMINDER_OPACITY)
    grey = _spent_chip_ink(palette)
    assert _label_color(row.clock_label) == grey
    assert _label_color(row.lead_label) == grey
    assert _label_color(row.bell_label) == _spent_chip_ink(palette, minimum=3.0)
    assert _label_color(row.clock_label) != palette["ACCENT_COLOR"]
    assert f"background-color: {fill}" in row._reminder_chip.styleSheet()


def test_an_expired_reminder_line_greys_the_whole_chip():
    """An expired row fades the chip and its ink together."""
    row = _row_with_reminder({"text": "Doctor", "recurrence": "none",
                              "remove_after_finish": False}, expired=True)
    palette = APP_CONFIG.current_palette
    fill = mix_colors(palette["INPUT_BG_COLOR"], _spent_chip_ground(palette, expired=True),
                      manager_module.SPENT_REMINDER_OPACITY)
    grey = _spent_chip_ink(palette, expired=True)
    assert _label_color(row.clock_label) == grey
    assert _label_color(row.lead_label) == grey
    assert _label_color(row.bell_label) == _spent_chip_ink(palette, expired=True, minimum=3.0)
    assert f"background-color: {fill}" in row._reminder_chip.styleSheet()


def test_a_plain_event_row_carries_no_bell():
    row = EventRow("1405-08-25", {"text": "Plain", "recurrence": "none"}, False)
    assert not hasattr(row, "bell_label")
    assert not hasattr(row, "_reminder_chip")
    assert not hasattr(row, "meta_dot")
    assert row.tag_label is None
    assert APP_CONFIG.FAS.FA_BELL not in row.date_label.text()
    assert row.date_label._tooltip_text == ""


# --- R13: the rows' muted day counter -------------------------------------------------

def test_the_row_counts_the_days_to_a_future_event():
    """The counter rides the reminder card's ladder: a one-time event
    five days out reads «۵ روز دیگر» right after the date, muted; its
    accessible name carries the wording without the separator dot."""
    today = jdatetime.date(1405, 8, 20)
    row = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none"}, False,
                   today=today)
    assert row.countdown_label.text() == "· ۵ روز دیگر"
    assert row.countdown_label.accessibleName() == "۵ روز دیگر"


def test_the_counter_words_today_and_tomorrow():
    """The ladder's first two rungs ride the same helper the reminder card
    counts with."""
    today = jdatetime.date(1405, 8, 20)
    row = EventRow(make_event_key(today), {"text": "Doctor",
                                           "recurrence": "none"}, False,
                   today=today)
    assert row.countdown_label.text() == "· امروز"
    tomorrow = EventRow("1405-08-21", {"text": "Doctor",
                                       "recurrence": "none"}, False,
                        today=today)
    assert tomorrow.countdown_label.text() == "· فردا"


def test_a_past_one_time_event_counts_behind():
    """«N روز پیش» for a past one-time event - the wording the reminder
    card never needs, because its reminders never fire behind the clock."""
    today = jdatetime.date(1405, 8, 20)
    row = EventRow("1405-08-10", {"text": "Doctor", "recurrence": "none"}, True,
                   today=today)
    assert row.countdown_label.text() == "· ۱۰ روز پیش"
    assert row.countdown_label.accessibleName() == "۱۰ روز پیش"


def _painted_counter(label):
    """Paint ``label`` onto a white image without the widget background."""
    image = QImage(max(1, label.width()), max(1, label.height()),
                   QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.white)
    label.render(image, QPoint(0, 0), QRegion(),
                 QWidget.RenderFlag.DrawChildren)
    return image


def _counter_reference(label, mark):
    """The counter's own elided line drawn right-aligned under an explicit
    base mark: RLM forces the RTL base, LRM the LTR one. Same font, ink
    and rect as the paint, so byte equality names the base it used."""
    font = QFont(label._measure_font)
    text = QFontMetrics(font).elidedText(
        label.text(), Qt.TextElideMode.ElideRight, label.width())
    image = QImage(max(1, label.width()), max(1, label.height()),
                   QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    painter.setFont(font)
    painter.setPen(QColor(label._ink))
    painter.drawText(image.rect(),
                     Qt.AlignmentFlag.AlignRight
                     | Qt.AlignmentFlag.AlignVCenter, mark + text)
    painter.end()
    return image


def _image_bytes(image):
    return image.bits().tobytes()


@pytest.mark.parametrize("offset", [0, 1, 28, -10])
def test_the_counter_paints_its_wording_in_rtl_reading_order(qtbot, offset):
    """The rendered order, not just the string: «· ۲۸ روز دیگر» must paint
    digits-first with the separator dot at the reading edge, exactly like
    the same line drawn with an explicit RLM. An LTR base paints the words
    before the number and the dot at the far end, so equality with the RLM
    reference (and difference from the LRM one) is the pin."""
    today = jdatetime.date(1405, 8, 20)
    target = today + jdatetime.timedelta(days=offset)
    row = EventRow(make_event_key(target),
                   {"text": "Doctor", "recurrence": "none"}, False,
                   today=today)
    qtbot.addWidget(row)
    row.resize(560, row.sizeHint().height())
    row.show()
    QApplication.processEvents()
    label = row.countdown_label
    wording = (countdown_text(offset) if offset >= 0
               else f"{to_persian_digits(-offset)} روز پیش")
    assert label.text() == f"· {wording}"
    rendered = _image_bytes(_painted_counter(label))
    assert rendered == _image_bytes(_counter_reference(label, "\u200f"))
    assert rendered != _image_bytes(_counter_reference(label, "\u200e"))


def test_the_counter_sits_after_the_date_with_its_dot_between(qtbot):
    """The counter reads after the date, and its separator dot rides the
    counter's own reading edge - so the dot sits between the two, never
    after the wording (the LTR-base failure)."""
    today = jdatetime.date(1405, 8, 20)
    row = EventRow(make_event_key(today),
                   {"text": "Doctor", "recurrence": "none"}, False,
                   today=today)
    qtbot.addWidget(row)
    row.resize(560, row.sizeHint().height())
    row.show()
    QApplication.processEvents()
    assert row.countdown_label.text() == "· امروز"
    assert row.date_label.x() > row.countdown_label.x()
    assert (row.date_label.geometry().left()
            > row.countdown_label.geometry().right())


def test_a_recurring_event_counts_to_its_next_round():
    """A recurring event never counts behind today: the expected wording
    derives from the same next_occurrence the store answers, so the test
    does not re-derive the clamping."""
    today = jdatetime.date(1405, 8, 20)
    key = "0000-05-05"
    row = EventRow(key, {"text": "سالانه", "recurrence": "yearly"}, False,
                   today=today)
    target = next_occurrence_jdate(key, today)
    expected = countdown_text((target - today).days)
    assert row.countdown_label.accessibleName() == expected
    assert row.countdown_label.text() == f"· {expected}"


def test_the_counter_mutes_itself_in_every_state():
    """The counter is a muted fact: its ink is the pack's grey floored
    against the row's own field fill - the ground it prints on - and
    stays that on an expired one, while the paint carries both the
    colour and the elision's ruler."""
    today = jdatetime.date(1405, 8, 20)
    palette = APP_CONFIG.current_palette
    ground = palette["INPUT_BG_COLOR"]
    ink = muted_ink(palette, ground)
    live = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none"}, False,
                    today=today)
    expired = EventRow("1405-08-10", {"text": "Doctor", "recurrence": "none"}, True,
                       today=today)
    assert "color:" not in live.countdown_label.styleSheet()
    assert QColor(live.countdown_label._ink).name() == QColor(ink).name()
    assert QColor(expired.countdown_label._ink).name() == QColor(ink).name()
    assert contrast_ratio(QColor(ink), QColor(ground)) >= 4.5
    measure = live.countdown_label._measure_font
    assert measure.pixelSize() == 12
    assert measure.family() == APP_CONFIG.FONT_FAMILY


def test_the_counter_yields_before_the_chip():
    """The 125% DPI squeeze lands on the counter first: it is the
    paint-time elision caption whose minimum is tiny, so a real narrow
    row spends the counter's slack while the reminder chip and the date
    line hold their own widths."""
    from PySide6.QtWidgets import QApplication
    row = _row_with_reminder({"text": "Doctor", "recurrence": "none",
                              "remove_after_finish": False})
    row.show()
    QApplication.processEvents()
    assert isinstance(row.countdown_label, _ElidingLabel)
    hint = row.countdown_label.sizeHint().width()
    slack = hint - row.countdown_label.minimumSizeHint().width()
    assert hint > 20
    assert slack >= 10
    chip_wide = row._reminder_chip.width()
    counter_wide = row.countdown_label.width()
    date_wide = row.date_label.width()
    # The row is at its size hint, so the meta row's items already sit on
    # them (the trailing stretch holds no width of its own): narrowing the
    # row by 10 logical px - inside the counter's slack - routes the
    # deficit to the counter alone.
    row.setFixedWidth(row.width() - 10)
    QApplication.processEvents()
    assert row.countdown_label.width() < counter_wide
    assert row._reminder_chip.width() == chip_wide
    assert row.date_label.width() == date_wide
    row.close()


def test_the_tag_reads_between_the_date_and_the_chip():
    """With a reminder AND the flag, the meta row reads date, counter,
    tag, dot, chip: the tag is its own label (its dot inside), the grey
    dot rides between the tag and the chip, and without a reminder the
    tag still sits beside the counter with no chip after it."""
    row = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none",
                                  "remove_after_finish": True,
                                  REMINDER_FIELD: {"days_before": 2, "time": "09:30"}}, False)
    meta_widgets = [row.meta_row.itemAt(index).widget()
                    for index in range(row.meta_row.count())]
    assert [w for w in meta_widgets if w is not None] == [
        row.date_label, row.countdown_label, row.tag_label, row.meta_dot,
        row._reminder_chip]
    assert "·" not in row.date_label.text()
    assert row.tag_label.text().startswith("<span")
    assert AUTO_DELETE_MARKER in row.tag_label.text()
    # The tag is a warning in every state: it keeps the holiday tone on
    # an expired row too, where the date span greys.
    expired = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none",
                                      "remove_after_finish": True}, True)
    assert AUTO_DELETE_MARKER in expired.tag_label.text()
    assert expired.tag_label.text() == row.tag_label.text()
    palette = APP_CONFIG.current_palette
    assert "\u200f" in expired.date_label.text()
    assert muted_ink(palette, palette["INPUT_BG_COLOR"]) in expired.date_label.text()


def test_the_tag_and_the_chip_explain_themselves():
    """Tooltips are per target: hovering the tag says the auto-delete
    sentence, hovering the chip says the reminder sentence, and the
    date line - which displays itself - carries neither. The segments
    carry none either: the chip is the reminder's one hover surface."""
    row = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none",
                                  "remove_after_finish": True,
                                  REMINDER_FIELD: {"days_before": 2, "time": "09:30"}}, False)
    assert row.tag_label._tooltip_text == AUTO_DELETE_TOOLTIP
    assert row._reminder_chip._tooltip_text == (
        "یادآوری: ۲ روز قبل از رویداد، ساعت\u00a0۰۹:۳۰")
    assert row.date_label._tooltip_text == ""
    assert row.bell_label._tooltip_text == ""
    assert row.clock_label._tooltip_text == ""
    assert row.lead_label._tooltip_text == ""
    # The row's cancel list walks exactly the tooltip bearers it has.
    assert row._reminder_chip in row._tooltip_widgets
    assert row.tag_label in row._tooltip_widgets
    assert row.date_label not in row._tooltip_widgets
    # The dot separator covers the tag case too: the meta dot rides
    # between the tag and the chip, so the line reads date tag · chip.
    assert row.meta_dot.text() == "·"


def test_the_reminder_tooltip_words_the_lead_against_the_event():
    """«۲ روز قبل» alone read as if counted from today; the tooltip
    spells what it is before - «۲ روز قبل از رویداد». «همان روز» already
    says its day and stays as is, and the clock joins «ساعت» the way the
    editor's summary line joins it: «، ساعت» plus a no-break space, so a
    wrapped tooltip never strands the time."""
    row = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none",
                                  REMINDER_FIELD: {"days_before": 0, "time": "23:00"}}, False)
    assert row._reminder_chip._tooltip_text == (
        "یادآوری: همان روز، ساعت\u00a0۲۳:۰۰")


def test_a_daily_chain_chips_the_shared_daily_mark():
    """The manager row says the chain where the date line already says the
    lead: the chip's lead segment appends « · هر روز», while the chip's
    tooltip names the whole span through the shared span owner - «هر روز
    از ۲ روز قبل تا روز رویداد» - so the chip and the editor's switch row
    word it the same way."""
    row = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none",
                                  "remove_after_finish": False,
                                  REMINDER_FIELD: {"days_before": 2, "time": "09:30",
                                                   "daily": True}}, False)
    assert row.lead_label.text() == "\u200f۲ روز قبل · هر روز"
    sentence = "یادآوری: هر روز از ۲ روز قبل تا روز رویداد، ساعت\u00a0۰۹:۳۰"
    assert row._reminder_chip._tooltip_text == sentence
    assert row.bell_label.accessibleName() == sentence
    assert row.lead_label.accessibleName() == sentence
    assert row._reminder_chip.accessibleDescription() == sentence


def test_the_daily_span_wording_has_one_owner():
    """S10: the manager chip's daily sentence is built from the span owner
    the editor's switch row shows, so the two surfaces cannot describe the
    chain differently. A whole-week lead rides the same «هفته» arithmetic
    as every other lead surface."""
    row = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none",
                                  "remove_after_finish": False,
                                  REMINDER_FIELD: {"days_before": 14, "time": "08:00",
                                                   "daily": True}}, False)
    assert daily_span_label(14) == "از ۲ هفته قبل تا روز رویداد"
    assert row._reminder_chip._tooltip_text == (
        "یادآوری: هر روز از ۲ هفته قبل تا روز رویداد، ساعت\u00a0۰۸:۰۰")


def test_a_same_day_daily_chain_reads_as_the_plain_reminder():
    """A lead-0 chain is one fire identical to a plain reminder: no «هر روز»
    mark - the chip never claims a repetition that is not there."""
    row = EventRow("1405-08-25", {"text": "Doctor", "recurrence": "none",
                                  REMINDER_FIELD: {"days_before": 0, "time": "23:00",
                                                   "daily": True}}, False)
    assert row.lead_label.text() == "همان روز"
    assert row._reminder_chip._tooltip_text == (
        "یادآوری: همان روز، ساعت\u00a0۲۳:۰۰")


def test_the_reminder_line_is_spelled_out_for_a_screen_reader():
    """The glyph is a private-use character and the chip reads as one
    fact: every segment label's accessible name and the chip's own
    accessible description carry the whole sentence, so hover or focus
    on any part says it whole."""
    row = _row_with_reminder({"text": "Doctor", "recurrence": "none",
                              "remove_after_finish": False})
    sentence = "یادآوری: ۲ روز قبل از رویداد، ساعت\u00a0۰۹:۳۰"
    assert row.date_label.accessibleName() == "۱۴۰۵/۰۸/۲۵"
    assert row.bell_label.accessibleName() == sentence
    assert row.clock_label.accessibleName() == sentence
    assert row.lead_label.accessibleName() == sentence
    assert row._reminder_chip.accessibleDescription() == sentence


# --- the manager rows' spent verdict reads the ack store -----------------------------

def test_the_manager_rows_spent_verdict_reads_the_ack_store(manager, monkeypatch):
    """The grey verdict is the controller's occurrence_acked answer, not a
    row-local guess: an acknowledged current occurrence renders the bell
    and the clock spent, and the verdict rides refresh_list."""
    today = jdatetime.date.today()
    tray = manager.controller
    # 01:00 keeps the 09:00 fire time ahead of the clock: the add must not
    # born-ack its own reminder, or the row starts spent.
    early = datetime.datetime.combine(today.togregorian(), datetime.time(1, 0))
    monkeypatch.setattr(tray, "_reminder_now", lambda: early)
    tray.add_user_event(today, "یادآوری‌دار", RECURRENCE_NONE, False,
                        {"days_before": 0, "time": "09:00"})
    key = make_event_key(today, RECURRENCE_NONE)
    manager.refresh_list()
    row = next(r for r in manager._rows if r.key == key)
    assert _label_color(row.bell_label) == APP_CONFIG.current_palette["ACCENT_COLOR"]
    tray.settings.setValue(APP_CONFIG.REMINDERS_ACKED_SETTING_KEY,
                           [ack_id(key, today, {"days_before": 0, "time": "09:00"})])
    manager.refresh_list()
    row = next(r for r in manager._rows if r.key == key)
    palette = APP_CONFIG.current_palette
    assert _label_color(row.bell_label) == _spent_chip_ink(palette, minimum=3.0)
    assert _label_color(row.clock_label) == _spent_chip_ink(palette)


def test_a_reopened_manager_rebuilds_when_the_ack_store_moved(manager, monkeypatch):
    """A minimized manager must not reopen showing yesterday's acks: the
    store can move while it is hidden, and the freshness check covers the
    ack list beside the event store."""
    today = jdatetime.date.today()
    tray = manager.controller
    # 01:00 keeps the 09:00 fire time ahead of the clock: the add must not
    # born-ack its own reminder, or the row starts spent.
    early = datetime.datetime.combine(today.togregorian(), datetime.time(1, 0))
    monkeypatch.setattr(tray, "_reminder_now", lambda: early)
    # The manager is open: the store-change hook is what refreshes it.
    tray.event_manager_window = manager
    tray.add_user_event(today, "یادآوری‌دار", RECURRENCE_NONE, False,
                        {"days_before": 0, "time": "09:00"})
    key = make_event_key(today, RECURRENCE_NONE)
    row = next(r for r in manager._rows if r.key == key)
    assert _label_color(row.bell_label) == APP_CONFIG.current_palette["ACCENT_COLOR"]
    manager.hide()
    tray.settings.setValue(APP_CONFIG.REMINDERS_ACKED_SETTING_KEY,
                           [ack_id(key, today, {"days_before": 0, "time": "09:00"})])
    manager.show()
    row = next(r for r in manager._rows if r.key == key)
    palette = APP_CONFIG.current_palette
    assert _label_color(row.bell_label) == _spent_chip_ink(palette, minimum=3.0)


# --- the manager save path carries the reminder --------------------------------------

def test_saving_a_reminder_from_the_manager_reaches_store_and_prefill(manager):
    today = jdatetime.date.today()
    manager._on_add_requested()
    manager._on_edit_saved("یادآوری‌دار", RECURRENCE_NONE, False,
                           {"days_before": 1, "time": "09:00"})
    entry = manager.controller.user_events[make_event_key(today, RECURRENCE_NONE)]
    assert entry[REMINDER_FIELD] == {"days_before": 1, "time": "09:00"}
    assert manager.controller.reminder_prefill() == {"days_before": 1, "time": "09:00"}


def test_an_unchecked_editor_saves_no_reminder_field_at_all(manager):
    """Absent means ABSENT: the stored entry omits the field entirely, never
    a null placeholder."""
    today = jdatetime.date.today()
    manager._on_add_requested()
    manager._on_edit_saved("ساده", RECURRENCE_NONE, False, None)
    entry = manager.controller.user_events[make_event_key(today, RECURRENCE_NONE)]
    assert REMINDER_FIELD not in entry


def test_a_junk_reminder_is_dropped_at_the_save_guard(manager):
    """The editor already saves a canonical dict; the store-side normalizer
    still guards the direct path, so junk never reaches the store."""
    today = jdatetime.date.today()
    manager._on_add_requested()
    manager._on_edit_saved("کلید خراب", RECURRENCE_NONE, False,
                           {"days_before": True, "time": "9:70"})
    entry = manager.controller.user_events[make_event_key(today, RECURRENCE_NONE)]
    assert REMINDER_FIELD not in entry


def test_the_manager_editor_blocks_only_a_changed_late_reminder(
        manager, monkeypatch, qtbot):
    """G1 through the host window: opening an event whose own reminder is
    already late keeps «ذخیره» live - its stored state is the baseline, and
    the text may be the whole edit. Retiming it is a new intent and greys the
    save, and a forced click emits nothing."""
    from tests.test_event_input import _freeze_editor_clock, _type_clock

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    today = jdatetime.date(1404, 7, 18)
    key = make_event_key(today, RECURRENCE_NONE)
    manager.controller.user_events[key] = {
        "text": "متن", "recurrence": RECURRENCE_NONE,
        "remove_after_finish": False,
        "reminder": {"days_before": 0, "time": "14:00"}}
    manager.refresh_list()
    manager._on_edit_requested(key)
    editor = manager.event_input_widget
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert editor.save_button.isEnabled()
    with qtbot.waitSignal(manager.events_changed, timeout=2000):
        QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    assert manager.controller.user_events[key]["text"] == "متن"

    manager._on_edit_requested(key)
    editor = manager.event_input_widget
    _type_clock(editor, "13:00")
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()
    editor.text_edit.setPlainText("متن تغییر‌یافته")
    editor.save_button.setEnabled(True)
    QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert manager.controller.user_events[key]["text"] == "متن"


def test_the_add_editor_inherits_the_pair_unticked(manager, monkeypatch):
    """E1: the manager's add flow reads the provider fresh at each open, and
    the inherited pair opens living - but unticked. On today with a fire
    time already behind the clock, the first tick starts from the advanced
    pair instead of arming a reminder nothing will fire for."""
    from tests.test_event_input import _freeze_editor_clock

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    manager.controller.note_reminder_prefill({"days_before": 1, "time": "09:00"})
    manager._on_add_requested()
    editor = manager.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()
    assert editor.reminder() is None
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == {"days_before": 0, "time": "14:04"}


def test_e1_sequence_one_manager_edit_daily_then_cancel_then_add(manager, monkeypatch):
    """E1 sequence 1: the edit shows the event's daily reminder; cancelling it
    and opening Add leaves both boxes unticked, the pair kept on the pickers."""
    from tests.test_event_input import _freeze_editor_clock

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    future = jdatetime.date(1404, 7, 28)
    daily = {"days_before": 2, "time": "23:59", REMINDER_DAILY_FIELD: True}
    manager.controller.add_user_event(future, "Daily thing", RECURRENCE_NONE,
                                      False, daily)
    manager.controller.note_reminder_prefill({"days_before": 0, "time": "23:59"})
    manager.refresh_list()
    manager._on_edit_requested(make_event_key(future, RECURRENCE_NONE))
    editor = manager.event_input_widget
    assert editor.reminder_checkbox.isChecked()
    assert editor.daily_checkbox.isChecked()
    assert editor.reminder() == daily
    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    manager._on_add_requested()
    editor = manager.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()
    assert editor.reminder() is None
    editor.date_row.set_date(future)
    assert editor.lead_picker.value() == 0
    assert editor.time_field.time() == "23:59"
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == {"days_before": 0, "time": "23:59"}
    assert not editor.daily_checkbox.isChecked()


def test_e1_sequence_two_manager_saved_reminder_comes_back_unticked(manager, monkeypatch):
    """E1 sequence 2: add, tick, save; the next Add opens unticked with the
    saved pair on the pickers, and ticking starts from it."""
    from tests.test_event_input import _freeze_editor_clock

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    future = jdatetime.date(1404, 7, 28)
    pair = {"days_before": 0, "time": "23:59"}
    manager.controller.note_reminder_prefill(pair)
    manager._on_add_requested()
    editor = manager.event_input_widget
    editor.date_row.set_date(future)
    QTest.mouseClick(editor.text_edit, Qt.MouseButton.LeftButton)
    QTest.keyClicks(editor.text_edit, "Wide saved")
    QApplication.processEvents()
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == pair
    QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    assert manager.controller.reminder_prefill() == pair
    manager._on_add_requested()
    editor = manager.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()
    assert editor.reminder() is None
    editor.date_row.set_date(future + datetime.timedelta(days=1))
    assert editor.lead_picker.value() == 0
    assert editor.time_field.time() == "23:59"
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == pair


def test_e1_sequence_three_manager_past_gate_crossings_then_add(manager, monkeypatch):
    """E1 sequence 3: with the reminder ticked, the past-date gate switches it
    off and back on; cancelling and opening Add still starts unticked."""
    from tests.test_event_input import _freeze_editor_clock

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    future = jdatetime.date(1404, 7, 28)
    yesterday = jdatetime.date(1404, 7, 17)
    pair = {"days_before": 0, "time": "23:59"}
    manager.controller.note_reminder_prefill(pair)
    manager._on_add_requested()
    editor = manager.event_input_widget
    editor.date_row.set_date(future)
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == pair
    editor.date_row.set_date(yesterday)
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.reminder_checkbox.isEnabled()
    editor.date_row.set_date(future)
    assert editor.reminder_checkbox.isChecked()
    assert editor.reminder() == pair
    editor.date_row.set_date(yesterday)
    assert not editor.reminder_checkbox.isChecked()
    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    manager._on_add_requested()
    editor = manager.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()
    editor.date_row.set_date(future)
    assert editor.lead_picker.value() == 0
    assert editor.time_field.time() == "23:59"
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == pair


def test_e1_sequence_four_manager_daily_tick_then_cancel_then_add(manager, monkeypatch):
    """E1 sequence 4: tick, turn «هر روز» on, cancel, then Add - both boxes
    unticked again, and the tick after it is a plain reminder."""
    from tests.test_event_input import _freeze_editor_clock

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    future = jdatetime.date(1404, 7, 28)
    pair = {"days_before": 0, "time": "23:59"}
    manager.controller.note_reminder_prefill(pair)
    manager._on_add_requested()
    editor = manager.event_input_widget
    editor.date_row.set_date(future)
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    QTest.mouseClick(editor.lead_picker._chips[1], Qt.MouseButton.LeftButton)
    QTest.mouseClick(editor.daily_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == {"days_before": 1, "time": "23:59",
                                 REMINDER_DAILY_FIELD: True}
    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    manager._on_add_requested()
    editor = manager.event_input_widget
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()
    editor.date_row.set_date(future)
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
    assert editor.reminder() == pair
    assert not editor.daily_checkbox.isChecked()


def test_the_delete_tooltip_is_the_warning_colour(manager):
    """The trash glyph is red, and so is the tooltip that explains it - the
    warning should land before the click does."""
    manager.controller.add_user_event(jdatetime.date.today(), "رویداد", "none", False)
    manager.refresh_list()
    button = manager.rows_layout.itemAt(0).widget().delete_button
    QCursor.setPos(button.mapToGlobal(button.rect().center()))

    button._show_custom_tooltip()

    palette = APP_CONFIG.get_current_palette()
    assert CustomTooltip.instance().isVisible()
    assert palette["HOLIDAY_COLOR"] in CustomTooltip.instance()._label.styleSheet()


def test_scrolling_the_list_dismisses_row_tooltips(manager, qtbot):
    """A wheel scroll slides a row out from under a stationary cursor without an
    enter/leave pair, so the list drops the tooltips itself."""
    today = jdatetime.date.today()
    for offset in range(25):
        manager.controller.add_user_event(today + datetime.timedelta(days=offset),
                                          f"رویداد {offset}", "none", False)
    manager.refresh_list()
    qtbot.wait(10)  # let the scroll area lay out so the bar has a range to move in

    row = manager.rows_layout.itemAt(0).widget()
    button = row.edit_button
    button._tooltip_timer.start(5000)                      # a hover still counting down
    CustomTooltip.instance().show_tooltip("ویرایش", QPoint(50, 50), owner=button)
    assert CustomTooltip.instance().isVisible()

    manager.scroll_area.verticalScrollBar().setValue(40)

    assert not CustomTooltip.instance().isVisible()
    assert not button._tooltip_timer.isActive()


def test_scroll_dismissal_runs_once_per_gesture(manager, qtbot):
    """Wheel scrolling arrives as a burst of valueChanged ticks, and the
    per-row dismissal costs O(rows) Python per call - measured ~9 ms per tick
    at 150 rows, most of a fast flick's budget, which is what lurched the
    list. One gesture runs the dismissal once; ticks inside it only restart
    the settle timer, and a tick after the settle window is a new gesture."""
    today = jdatetime.date.today()
    for offset in range(25):
        manager.controller.add_user_event(today + datetime.timedelta(days=offset),
                                          f"رویداد {offset}", "none", False)
    manager.refresh_list()
    qtbot.wait(10)  # let the scroll area lay out so the bar has a range to move in

    from ui.windows.event_manager_window import SCROLL_SETTLE_MS

    calls = []
    manager._dismiss_row_tooltips = lambda: calls.append(1)
    scrollbar = manager.scroll_area.verticalScrollBar()
    for _ in range(3):
        scrollbar.setValue(scrollbar.value() + 10)
    assert len(calls) == 1

    qtbot.wait(SCROLL_SETTLE_MS - 50)
    scrollbar.setValue(scrollbar.value() - 10)   # inside the settle window: restarts the timer
    qtbot.wait(SCROLL_SETTLE_MS - 50)
    scrollbar.setValue(scrollbar.value() + 10)   # same gesture only if the restart happened
    assert len(calls) == 1

    qtbot.wait(SCROLL_SETTLE_MS + 50)
    scrollbar.setValue(scrollbar.value() + 10)
    assert len(calls) == 2


def test_a_tooltip_shown_mid_gesture_drops_on_the_next_tick(manager):
    """A hover that arms DURING the gesture pops between ticks, where the
    first-tick sweep cannot have seen it: a later tick drops a visible one
    by its owner, while a tooltip owned outside the list is left alone."""
    today = jdatetime.date.today()
    for offset in range(25):
        manager.controller.add_user_event(today + datetime.timedelta(days=offset),
                                          f"رویداد {offset}", "none", False)
    manager.refresh_list()
    scrollbar = manager.scroll_area.verticalScrollBar()
    assert scrollbar.maximum() >= 12             # the ticks below are real valueChanged ticks
    row = manager._rows[0]

    scrollbar.setValue(10)                       # the gesture's first tick
    CustomTooltip.instance().show_tooltip(
        "رهنمون", row.mapToGlobal(row.rect().center()), owner=row.delete_button)
    assert CustomTooltip.instance().isVisible()
    scrollbar.setValue(11)                       # a later tick
    assert not CustomTooltip.instance().isVisible()

    outside = QLabel()
    CustomTooltip.instance().show_tooltip("بیرونی", QPoint(50, 50), owner=outside)
    scrollbar.setValue(12)
    assert CustomTooltip.instance().isVisible()
    CustomTooltip.instance().hide_if_owned_by(outside)


def test_dismissal_reads_the_rows_refresh_list_built(manager):
    """The scroll path reads the row cache refresh_list built - not a
    findChildren scan of the whole tree on every wheel tick."""
    today = jdatetime.date.today()
    for offset in range(3):
        manager.controller.add_user_event(today + datetime.timedelta(days=offset),
                                          f"رویداد {offset}", "none", False)
    manager.refresh_list()

    layout = manager.rows_layout
    shown = [layout.itemAt(i).widget() for i in range(layout.count() - 1)]
    assert manager._rows == shown


def test_rebuilding_the_list_drops_a_row_tooltip(manager):
    """Every filter change rebuilds the rows, and a row that is deleted would
    otherwise leave its tooltip floating over the list."""
    manager.controller.add_user_event(jdatetime.date.today(), "رویداد", "none", False)
    manager.refresh_list()
    button = manager.rows_layout.itemAt(0).widget().edit_button
    button._tooltip_timer.start(5000)
    CustomTooltip.instance().show_tooltip("ویرایش", QPoint(50, 50), owner=button)

    manager.refresh_list()

    assert not button._tooltip_timer.isActive()
    assert not CustomTooltip.instance().isVisible()



# --- confirmation dialog: quotes, choose/notify ---

def test_confirm_dialog_detail_box_keeps_text_verbatim():
    """No decorative «» around the preview - the rounded box already sets
    the text apart."""
    dialog = ConfirmDialog(None, "حذف رویداد", "این رویداد حذف شود؟", detail="جلسه پروژه")
    assert dialog.detail_label.text() == "جلسه پروژه"


def test_confirm_dialog_choose_returns_clicked_action(qtbot):
    """A three-way ask records the clicked label; ghost buttons still reject
    so Esc-style semantics survive, accent/danger buttons accept."""
    dialog = ConfirmDialog(
        None, "بروزرسانی جدید", "متن",
        actions=[("دانلود", "accent"), ("نادیده گرفتن", "danger"), ("فردا دوباره بپرس", "ghost")])
    qtbot.addWidget(dialog)
    QTest.mouseClick(dialog.buttons[1], Qt.MouseButton.LeftButton)
    assert dialog.choice == "نادیده گرفتن"
    assert dialog.result() == int(QDialog.DialogCode.Accepted)

    ghost = ConfirmDialog(
        None, "بروزرسانی جدید", "متن",
        actions=[("دانلود", "accent"), ("نادیده گرفتن", "danger"), ("فردا دوباره بپرس", "ghost")])
    qtbot.addWidget(ghost)
    QTest.mouseClick(ghost.buttons[2], Qt.MouseButton.LeftButton)
    assert ghost.choice == "فردا دوباره بپرس"
    assert ghost.result() == int(QDialog.DialogCode.Rejected)


def test_a_mixed_script_caption_paints_in_rtl_and_answers_in_its_own_wording(qtbot):
    """A styled button lays its caption out left to right whatever the app's
    direction says, so «صفحه Releases» painted with the Persian at the left
    edge. The display form is one RTL isolate around the caption, and the words
    a caller reads back stay the ones it passed - which is what the update
    flow's ``choice == "صفحه Releases"`` branch compares against."""
    dialog = ConfirmDialog(None, "بروزرسانی جدید", "متن",
                           actions=[("صفحه Releases", "ghost"), ("باشه", "accent")])
    qtbot.addWidget(dialog)
    button = dialog.buttons[0]
    assert button.text() == f"{RLI}صفحه Releases{PDI}"
    assert button.accessibleName() == "صفحه Releases"
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert dialog.choice == "صفحه Releases"


def test_a_replaced_notice_re_words_its_caption_the_same_way(qtbot):
    """`apply_notice` reads the caption it is re-wording from the button itself,
    so the re-word has to pass through the same display form."""
    dialog = ConfirmDialog(None, "قدیمی", "متن", actions=[("باشه", "accent")])
    qtbot.addWidget(dialog)
    dialog.apply_notice("جدید", "متن تازه", button_text="صفحه Releases")
    assert dialog.buttons[0].text() == f"{RLI}صفحه Releases{PDI}"
    assert dialog.buttons[0].accessibleName() == "صفحه Releases"


def test_a_replaced_notice_records_its_current_logical_caption(qtbot):
    """Clicking a re-worded notice answers with the replacement's logical
    caption, not the one the button was constructed with."""
    dialog = ConfirmDialog(None, "قدیمی", "متن", actions=[("باشه", "accent")])
    qtbot.addWidget(dialog)
    dialog.apply_notice("جدید", "متن تازه", button_text="صفحه Releases")
    QTest.mouseClick(dialog.buttons[0], Qt.MouseButton.LeftButton)
    assert dialog.choice == "صفحه Releases"


def test_confirm_dialog_choose_returns_none_when_dismissed(qtbot, monkeypatch):
    """Closing the dialog without a button yields None, not the first action."""
    widget = EventInputWidget()
    monkeypatch.setattr(ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    assert ConfirmDialog.choose(widget, "عنوان", "متن",
                                actions=[("دانلود", "accent"), ("بعداً", "ghost")]) is None


def test_confirm_dialog_notify_shows_single_button(qtbot, monkeypatch):
    """The single-button notice reports acceptance and carries one button."""
    dialogs = []
    real_init = ConfirmDialog.__init__

    def capturing_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        dialogs.append(self)

    monkeypatch.setattr(ConfirmDialog, "__init__", capturing_init)
    monkeypatch.setattr(ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    ConfirmDialog.notify(None, "بروز است", "برنامه و فایل تعطیلات بروز است.")
    assert len(dialogs) == 1
    assert len(dialogs[0].buttons) == 1


def test_confirm_dialog_notify_forwards_detail_to_the_dialog(qtbot, monkeypatch):
    """notify() is the only flow that had no detail line, so a notice could not
    show a breakdown under its headline. The detail must reach the dialog rather
    than be silently dropped on the way through choose()."""
    seen = {}

    def fake_choose(parent, title, message, **kwargs):
        seen.update(kwargs)
        seen["message"] = message

    monkeypatch.setattr(ConfirmDialog, "choose", staticmethod(fake_choose))
    ConfirmDialog.notify(None, "فاصله تا امروز", "۶۹ روز مانده",
                         detail="۲ ماه و ۹ روز مانده")
    assert seen["detail"] == "۲ ماه و ۹ روز مانده"
    assert seen["message"] == "۶۹ روز مانده"


def test_confirm_dialog_notify_without_detail_keeps_the_box_hidden(qtbot, monkeypatch):
    """The default stays empty so the existing notices keep their current height."""
    dialogs = []
    real_init = ConfirmDialog.__init__

    def capturing_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        dialogs.append(self)

    monkeypatch.setattr(ConfirmDialog, "__init__", capturing_init)
    monkeypatch.setattr(ConfirmDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    ConfirmDialog.notify(None, "بروز است", "برنامه و فایل تعطیلات بروز است.")
    assert not dialogs[0].detail_label.isVisible()
    assert dialogs[0].detail_label.text() == ""


# --- keyed notices: in-place replacement ---------------------------------------------

def test_keyed_notify_updates_open_notice_instead_of_stacking(monkeypatch):
    """A second result of the same key re-words the open notice and raises it;
    no second window is built."""
    built = []
    real_init = ConfirmDialog.__init__

    def capturing_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        built.append(self)

    monkeypatch.setattr(ConfirmDialog, "__init__", capturing_init)
    raised, activated = [], []

    def fake_exec_centered(self, parent=None, screen=None):
        """The modal wait, faked: the first notice experiences the newer
        keyed result arriving mid-exec (the popup's race), which must raise
        the already-open notice rather than build a second window."""
        if len(built) == 1:  # a newer result lands while this notice is up
            monkeypatch.setattr(self, "raise_", lambda: raised.append(True))
            monkeypatch.setattr(self, "activateWindow", lambda: activated.append(True))
            ConfirmDialog.notify(None, "بررسی بروزرسانی", "بررسی ناموفق بود.",
                                 danger=True, glyph="\uf071", key="update-check")
        return 0

    monkeypatch.setattr(ConfirmDialog, "exec_centered", fake_exec_centered)
    ConfirmDialog.notify(None, "بررسی بروزرسانی", "برنامه بروز است.",
                         glyph="\uf021", key="update-check")
    assert len(built) == 1
    assert built[0].message_label.text() == "بررسی ناموفق بود."
    assert raised == [True]
    assert activated == [True]


def test_keyed_notify_builds_fresh_notice_after_first_closes(monkeypatch):
    """Once the first notice closed, the next keyed call opens a new window."""
    built = []
    real_init = ConfirmDialog.__init__

    def capturing_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        built.append(self)

    monkeypatch.setattr(ConfirmDialog, "__init__", capturing_init)
    monkeypatch.setattr(ConfirmDialog, "exec_centered", lambda self, parent=None, screen=None: 0)
    ConfirmDialog.notify(None, "t", "first", key="update-check")
    assert ConfirmDialog._active_notice is None  # cleared by the finally
    ConfirmDialog.notify(None, "t", "second", key="update-check")
    assert len(built) == 2
    assert built[0] is not built[1]
    assert ConfirmDialog._active_notice is None


def test_unrelated_notify_does_not_overwrite_active_keyed_notice(monkeypatch):
    """An ordinary (unkeyed) notice must not touch the open keyed notice."""
    keyed = {}

    def fake_exec_centered(self, parent=None, screen=None):
        keyed["dialog"] = self
        ConfirmDialog.notify(None, "ذخیره رویدادها", "ذخیره رویدادها ناموفق بود.")
        return 0

    monkeypatch.setattr(ConfirmDialog, "exec_centered", fake_exec_centered)
    chosen = []
    monkeypatch.setattr(ConfirmDialog, "choose",
                        staticmethod(lambda *a, **k: chosen.append(a) or None))
    ConfirmDialog.notify(None, "بررسی بروزرسانی", "برنامه بروز است.",
                         key="update-check")
    assert chosen  # the ordinary notice went down its own choose() path
    assert keyed["dialog"].message_label.text() == "برنامه بروز است."


def test_dismiss_active_notice_is_idempotent():
    """Clearing is identity-based, so a repeated dismiss is a harmless no-op."""
    dialog = ConfirmDialog(None, "t", "m", actions=[("باشه", "accent")])
    ConfirmDialog._active_notice = dialog
    ConfirmDialog._active_notice_key = "update-check"
    rejects = []
    dialog.reject = lambda: rejects.append(True)
    assert ConfirmDialog.dismiss_active_notice("update-check") is True
    assert rejects == [True]
    assert ConfirmDialog._active_notice is None
    assert ConfirmDialog._active_notice_key is None
    assert ConfirmDialog.dismiss_active_notice("update-check") is False
    assert rejects == [True]  # never rejected twice


def test_clear_active_notice_ignores_an_older_dialog():
    """The identity guard stops an older dialog's cleanup from clearing a newer
    instance that already owns the slot."""
    older = ConfirmDialog(None, "t", "older", actions=[("باشه", "accent")])
    newer = ConfirmDialog(None, "t", "newer", actions=[("باشه", "accent")])
    ConfirmDialog._active_notice = newer
    ConfirmDialog._active_notice_key = "update-check"
    ConfirmDialog._clear_active_notice(older)
    assert ConfirmDialog._active_notice is newer
    assert ConfirmDialog._active_notice_key == "update-check"
    ConfirmDialog._clear_active_notice(newer)
    assert ConfirmDialog._active_notice is None
    assert ConfirmDialog._active_notice_key is None


def test_dismissed_notice_exec_finishes_without_stale_state(monkeypatch):
    """A notice dismissed by the popup lets its exec_centered return cleanly and
    leaves no tracked reference behind."""
    finished = []

    def fake_exec_centered(self, parent=None, screen=None):
        """The modal wait, faked: the notice is dismissed while it owns the
        loop (as the update popup dismisses it), and a dismissal must still
        let exec_centered return cleanly and clear the tracked state."""
        # The popup takes over while this notice is up.
        assert ConfirmDialog.dismiss_active_notice("update-check") is True
        finished.append(True)
        return 0

    monkeypatch.setattr(ConfirmDialog, "exec_centered", fake_exec_centered)
    ConfirmDialog.notify(None, "بررسی بروزرسانی", "برنامه بروز است.",
                         key="update-check")
    assert finished == [True]  # exec_centered returned normally
    assert ConfirmDialog._active_notice is None
    assert ConfirmDialog._active_notice_key is None


# --- update checker uses the themed dialogs ---
def _answer_update_popup(monkeypatch, choice):
    """Answer the update popup without entering its modal loop.

    The popup is built by hand and ends with ``exec_centered`` so a manual check
    landing mid-popup can RAISE it; patching ``ConfirmDialog.choose`` would leave
    that real modal unowned and block the test forever, so the seam is the
    present-tail itself.
    """
    def fake_exec_centered(self, parent=None, screen=None):
        self.choice = choice
        return 0

    monkeypatch.setattr(ConfirmDialog, "exec_centered", fake_exec_centered)


def test_update_popup_download_choice_starts_download(tray, monkeypatch):
    picked = {}
    _answer_update_popup(monkeypatch, "دانلود")
    monkeypatch.setattr(tray, "_download_update",
                        lambda version, url, sha: picked.update(version=version))
    tray._show_update_popup("1.4.1", "http://example.com/setup.exe", "abc")
    assert picked == {"version": "1.4.1"}


def test_update_popup_ignore_choice_records_version(tray, monkeypatch):
    _answer_update_popup(monkeypatch, "نادیده گرفتن")
    tray._show_update_popup("1.4.1", "http://example.com/setup.exe", "abc")
    assert tray.settings.value(APP_CONFIG.IGNORED_UPDATE_VERSION_SETTING_KEY) == "1.4.1"


def test_update_popup_remind_choice_does_nothing(tray, monkeypatch):
    _answer_update_popup(monkeypatch, "یادآوری بعداً")
    picked = {}
    monkeypatch.setattr(tray, "_download_update", lambda *a: picked.update(any=True))
    tray._show_update_popup("1.4.1", "http://example.com/setup.exe", "abc")
    assert picked == {}
    assert tray.settings.value(APP_CONFIG.IGNORED_UPDATE_VERSION_SETTING_KEY) in (None, "")


# --- day-cell hover residue and tooltip z-order ---

@pytest.fixture
def calendar(qtbot):
    window = PersianCalendarWidget({}, {})
    qtbot.addWidget(window)
    window.show()
    yield window


def test_normalize_day_hover_clears_stale_flag(calendar):
    """A cell whose under-mouse flag went stale (menus/overlays interrupt the
    enter/leave chain) is cleared when the cursor is genuinely elsewhere."""
    cell = calendar.day_labels[0][0]
    QCursor.setPos(cell.mapToGlobal(cell.rect().center()))
    cell.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
    calendar.normalize_day_hover()
    assert cell.underMouse()                       # cursor really is inside

    cell.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
    QCursor.setPos(0, 0)
    calendar.normalize_day_hover()
    assert not cell.underMouse()                   # stale flag cleared


def test_cancel_editor_clears_stale_day_hover(calendar):
    """The reported flow: right-click -> add event -> cancel must not leave
    a cell lit as if the cursor were still on it."""
    cell = calendar.day_labels[0][0]
    cell.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
    QCursor.setPos(0, 0)
    calendar._show_event_input_widget(jdatetime.date.today())
    calendar._hide_event_input_widget()
    assert not calendar.event_input_widget.isVisible()
    assert not cell.underMouse()


def test_day_cell_tooltip_skipped_when_cursor_is_elsewhere(calendar):
    """A stale tooltip timer must not pop a floating tooltip (it would even
    hover above the modal event editor) when the cursor has moved off."""
    cell = calendar.day_labels[0][0]
    cell.setToolTip("مناسبت")
    QCursor.setPos(0, 0)
    cell._show_custom_tooltip()
    assert not CustomTooltip.instance().isVisible()

    QCursor.setPos(cell.mapToGlobal(cell.rect().center()))
    cell._show_custom_tooltip()
    assert CustomTooltip.instance().isVisible()
    CustomTooltip.instance().hide()


# --- failure notices style their OK button as an error (#5) --------------------------


def test_notify_danger_styles_ok_button_as_danger(qtbot, monkeypatch):
    """(#5) A failed-operation notice must not look like a success: with
    danger=True the single OK button uses the destructive (holiday-red)
    style instead of the accent blue."""
    captured = {}

    def fake_choose(parent, title, message, *, actions, danger, glyph, width, **kwargs):
        captured['actions'] = actions
        captured['danger'] = danger
        return None

    monkeypatch.setattr(ConfirmDialog, "choose", staticmethod(fake_choose))
    ConfirmDialog.notify(None, "ذخیره رویدادها", "ذخیره رویدادها ناموفق بود.", danger=True)
    assert captured['actions'] == [("باشه", "danger")]
    ConfirmDialog.notify(None, "خروجی گرفتن از رویدادها", "موفق بود.")  # default danger=False
    assert captured['actions'] == [("باشه", "accent")]


def test_danger_notify_button_gets_danger_stylesheet(qtbot):
    """End-to-end visual check: the built dialog's OK button really carries
    the danger stylesheet (holiday red), not the accent one."""
    from config import APP_CONFIG
    from utils.ui_helpers import danger_button_stylesheet

    dialog = ConfirmDialog(None, "ذخیره رویدادها", "ناموفق", danger=True,
                           actions=[("باشه", "danger")])
    qtbot.addWidget(dialog)
    assert dialog.buttons[0].styleSheet() == danger_button_stylesheet(APP_CONFIG.get_current_palette())


# --- in-calendar confirm overlay ---

@pytest.fixture
def host(qtbot):
    """A plain widget to parent an overlay to; the calendar is only one host."""
    widget = QWidget()
    widget.resize(APP_CONFIG.CALENDAR_WIDTH, APP_CONFIG.CALENDAR_HEIGHT)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def test_overlay_is_a_child_card_not_a_window(qtbot, host):
    overlay = ConfirmOverlay(host, "حذف رویداد", detail="این رویداد حذف شود؟")
    overlay.show()
    assert overlay.parent() is host
    assert not overlay.isWindow()
    assert not isinstance(overlay, QDialog)
    # A child has no window flags of its own and must not be draggable.
    assert not hasattr(overlay, "handle_drag_press")


def test_overlay_reports_and_hides_on_choice(qtbot, host):
    overlay = ConfirmOverlay(host, "حذف رویداد", detail="x")
    overlay.show()
    seen = []
    overlay.chosen.connect(seen.append)
    QTest.mouseClick(overlay.confirm_button, Qt.MouseButton.LeftButton)
    assert seen == [overlay.confirm_button.text()]
    assert not overlay.isVisible()
    assert overlay.choice == overlay.confirm_button.text()


def test_overlay_ask_shape_has_a_cancel_button(qtbot, host):
    overlay = ConfirmOverlay(host, "حذف رویداد", confirm_text="حذف", cancel_text="انصراف")
    seen = []
    overlay.chosen.connect(seen.append)
    QTest.mouseClick(overlay.cancel_button, Qt.MouseButton.LeftButton)
    assert seen == ["انصراف"]


def test_overlay_notice_shape_is_single_button(qtbot, host):
    """The read-only notice shape has no cancel; `cancel_button` is None rather
    than a missing attribute a host could trip over."""
    overlay = ConfirmOverlay(host, "فاصله تا امروز", notice=True, danger=False)
    assert len(overlay.buttons) == 1
    assert overlay.cancel_button is None
    assert overlay.confirm_button is overlay.buttons[0]


def test_overlay_carries_no_message_line(qtbot, host):
    """An overlay starts with no description line, so a box-only notice leaves no
    dead air above it; a host that wants one raises it per use."""
    overlay = ConfirmOverlay(host, "حذف رویداد", detail="متن")
    overlay.show()
    assert overlay.message_label.text() == ""
    assert not overlay.message_label.isVisible()
    assert overlay.detail_label.isVisible()


def test_overlay_set_message_raises_the_description_line(qtbot, host):
    overlay = ConfirmOverlay(host, "حذف رویداد", detail="یادداشت")
    overlay.show()
    overlay.set_message("این رویداد حذف شود؟")
    assert overlay.message_label.isVisible()
    # Pinned to its real wrapped height, not Qt's inflated word-wrap hint.
    assert overlay.message_label.height() > 0
    assert overlay.message_label.height() < 60


def test_overlay_set_message_clears_the_line_for_the_next_use(qtbot, host):
    """Overlays are persistent: a stale question or a stale height pinned for the
    previous wording must not survive into the next card."""
    overlay = ConfirmOverlay(host, "حذف رویداد")
    overlay.show()
    overlay.set_message("این رویداد حذف شود؟")
    overlay.set_message("")
    assert overlay.message_label.text() == ""
    assert not overlay.message_label.isVisible()


def test_overlay_set_message_resets_the_choice(qtbot, host):
    """Refilling a reused card must not leave the previous answer behind, or a
    host could act on a click the user never made."""
    overlay = ConfirmOverlay(host, "حذف رویداد", detail="یادداشت")
    overlay.show()
    overlay.confirm_button.click()
    assert overlay.choice is not None
    overlay.set_message("این رویداد حذف شود؟")
    assert overlay.choice is None



def test_overlay_width_never_exceeds_its_host(qtbot, host):
    """The calendar is 305px; a caption that would push the card wider must not
    be able to overflow the popup."""
    overlay = ConfirmOverlay(host, "حذف رویداد", confirm_text="حذف", cancel_text="انصراف")
    overlay.show()
    assert overlay.width() <= host.width()


def test_overlay_reuse_refills_the_box_and_resets_the_choice(qtbot, host):
    """The overlay is persistent, so stale text or a stale choice from a previous
    question must not leak into the next one."""
    overlay = ConfirmOverlay(host, "حذف رویداد", detail="اولی")
    overlay.show()
    overlay.confirm_button.click()
    overlay.set_detail("دومی")
    assert overlay.detail_label.text() == "دومی"
    assert overlay.choice is None
    overlay.set_detail("")
    assert not overlay.detail_label.isVisible()


def test_overlay_centers_over_its_host(qtbot, host):
    overlay = ConfirmOverlay(host, "حذف رویداد", detail="متن")
    overlay.show()
    overlay.center_in(host)
    assert abs(overlay.x() - (host.width() - overlay.width()) // 2) <= 1
    assert abs(overlay.y() - (host.height() - overlay.height()) // 2) <= 1


def test_format_countdown_wording():
    """امروز / فردا / پس‌فردا, plain days under a month, then calendar units."""
    from ui.windows.holiday_viewer_window import format_countdown
    today = jdatetime.date(1405, 7, 29)
    cases = {
        (1405, 7, 29): "امروز",
        (1405, 7, 30): "فردا",
        (1405, 8, 1): "پس\u200cفردا",
        (1405, 8, 10): "۱۱ روز دیگر",
        (1405, 9, 3): "۱ ماه و ۴ روز دیگر",
        (1405, 10, 29): "۳ ماه دیگر",
        (1405, 11, 22): "۳ ماه و ۲۳ روز دیگر",
    }
    for ymd, expected in cases.items():
        assert format_countdown(jdatetime.date(*ymd), today) == expected


def _freeze_today(monkeypatch, ymd):
    from ui.windows import holiday_viewer_window as hv

    class FakeDate(jdatetime.date):
        @classmethod
        def today(cls):
            return cls(*ymd)

    monkeypatch.setattr(hv.jdatetime, "date", FakeDate)
    return hv


def test_holiday_viewer_opens_on_next_year_once_this_year_is_used_up(monkeypatch):
    """With every holiday of the current year behind us, the viewer opens on the
    year holding the nearest upcoming one and highlights it with its countdown;
    the other rows there stay untagged."""
    hv = _freeze_today(monkeypatch, (1405, 12, 20))
    window = hv.HolidayViewerWindow({
        1405: {(1, 1): ["گذشته"]},
        1406: {(1, 1): ["نوروز"], (1, 2): ["دوم فروردین"]},
    })
    assert window.year_combo.currentData() == 1406
    rows = {r.day_label.text(): r
            for r in window.list_container.findChildren(HolidayRowWidget)}
    assert rows["۱"].property("next") is True and rows["۱"].tag_label is not None
    assert rows["۲"].property("next") is False and rows["۲"].tag_label is None
    assert not rows["۱"].is_past
    window.close()


def test_holiday_viewer_stays_on_current_year_while_it_has_upcoming(monkeypatch):
    hv = _freeze_today(monkeypatch, (1405, 7, 26))
    window = hv.HolidayViewerWindow({
        1405: {(11, 22): ["انقلاب"]},
        1406: {(1, 1): ["نوروز"]},
    })
    assert window.year_combo.currentData() == 1405
    window.close()


def test_holiday_viewer_scroll_starts_on_the_month_name(monkeypatch):
    """The view starts past the header's hairline band, on the month name."""
    hv = _freeze_today(monkeypatch, (1405, 7, 26))
    window = hv.HolidayViewerWindow({1405: {(m, 28): [f"تعطیل {m}"] for m in range(1, 13)}})
    window.show()
    try:
        QApplication.processEvents()
        QTest.qWait(50)
        header = window._next_header
        assert header is not None
        scrollbar = window.scroll_area.verticalScrollBar()
        skip = header.layout().contentsMargins().top()
        assert skip > 0
        assert scrollbar.value() == min(scrollbar.maximum(), header.y() + skip)
    finally:
        window.close()


def test_holiday_viewer_opens_on_next_year_when_current_year_has_no_data(monkeypatch):
    """No data for today's year but a later year holds the nearest holiday:
    open on that year, highlighted, rather than on the empty state."""
    hv = _freeze_today(monkeypatch, (1405, 7, 26))
    window = hv.HolidayViewerWindow({1406: {(1, 1): ["نوروز"]}})
    assert window.year_combo.currentData() == 1406
    row = window.list_container.findChildren(HolidayRowWidget)[0]
    assert row.property("next") is True and row.tag_label is not None
    window.close()


def test_every_styled_combo_popup_scrolls_per_pixel(qtbot, manager):
    """Per-item popup scrolling clamps its end position to whole rows, so
    the screen-edge clamp band (fractional row counts) renders the leftover
    as a blank band under the last row. Every styled combo surface pins
    pixel scrolling instead, and a new styled-combo site that forgets it
    should fail here, not silently re-arm the blank."""
    surfaces = [
        manager,
        DateConverterWindow(),
        DateDistanceWindow(),
        EventInputWidget(),
        GoToDateWindow(),
        HolidayViewerWindow({}),
    ]
    for widget in surfaces:
        qtbot.addWidget(widget)
        combos = widget.findChildren(QComboBox)
        assert combos, f"{type(widget).__name__} should carry styled combos"
        for combo in combos:
            mode = combo.view().verticalScrollMode()
            assert mode == QAbstractItemView.ScrollMode.ScrollPerPixel, (
                f"{type(widget).__name__} combo popup not pixel-scrolled")


def test_every_app_combo_uses_the_shared_work_area_fit(qtbot, manager):
    from utils.ui_helpers import DigitsFirstCombo, FittingCombo, WorkAreaCombo

    surfaces = (manager, DateConverterWindow(), DateDistanceWindow(),
                EventInputWidget(), GoToDateWindow(), HolidayViewerWindow({}))
    for widget in surfaces:
        qtbot.addWidget(widget)
        combos = widget.findChildren(QComboBox)
        assert combos
        for combo in combos:
            assert isinstance(combo, (DigitsFirstCombo, FittingCombo, WorkAreaCombo))
