"""Tests for ui.widgets.event_input: the recurrence wording shared by the
calendar's delete card and the event manager's delete dialog, plus the
reminder row (یادآوری): the lead chip row with its «…» stepper, the HH:MM
time field and its meaning presets, the «هر روز» switch row, the prefill's
advance, the live hint and the gating."""
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import jdatetime
import pytest

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QKeyEvent,
                           QMouseEvent, QPainter, QPixmap, QWheelEvent)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QDialog, QLabel, QPushButton,
                               QStyle, QVBoxLayout, QWidget)

from ui.widgets.event_input import (DAY_ACCESSIBLE_NAME, DateSelectorRow,
                                    EVENT_TEXT_ACCESSIBLE_NAME,
                                    MONTH_ACCESSIBLE_NAME, REMINDER_DAILY_TEXT,
                                    REMINDER_PAST_HINT,
                                    RECURRENCE_ACCESSIBLE_NAME,
                                    YEAR_ACCESSIBLE_NAME,
                                    EventInputWidget, _ElidingLabel,
                                    _PinnedStack, _jalali_day_month,
                                    delete_confirmation_message,
                                    recurrence_label, reminder_lead_label)
from ui.windows.event_manager_window import EventManagerWindow
from ui.widgets.reminder_controls import (_CELL_BORDER_PX, _CELL_CARET_PX,
                                          _CELL_H_PAD_PX,
                                          _CELL_TEXT_MARGIN_PX,
                                          _CHIP_HEIGHT_PX,
                                          _CHIP_PADDING_PX,
                                          CUSTOM_CHIP_NAME,
                                          CUSTOM_LEAD_CAPTION,
                                          DailySwitchRow, HEADING_GAP_PX,
                                          LEAD_BOX_ACCESSIBLE_NAME,
                                          LEAD_PRESETS, LeadChipPicker,
                                          LIMIT_NOTICE_MS,
                                          ReminderPanel, SECTION_GAP_PX,
                                          TimeField, TimePresetRow,
                                          STEPPER_HOLD_DELAY_MS,
                                          STEPPER_REPEAT_INTERVALS_MS,
                                          chip_width_for_caption,
                                          lead_days_caption,
                                          lead_limit_message,
                                          daily_span_label,
                                          reminder_lead_short_label,
                                          reminder_span_color,
                                          reminder_summary_short_text,
                                          reminder_summary_text)
from utils.date_utils import format_jalali_long, to_persian_digits
from utils.event_io import (RECURRENCE_MODES, RECURRENCE_MONTHLY,
                            RECURRENCE_NONE, RECURRENCE_YEARLY,
                            REMINDER_DAILY_FIELD, REMINDER_MAX_DAYS_BEFORE,
                            make_event_key)
from utils.ui_helpers import (FittingCombo, contrast_ratio, error_color,
                              line_edit_stylesheet, palette_on_accent_text)
from config import APP_CONFIG
from tests.accessible_names import unnamed_controls

ONE_TIME_KEY = "1404-05-10"
MONTHLY_KEY = "0000-00-10"
YEARLY_KEY = "0000-05-10"


class _EscSpyHost(QWidget):
    """A parent that counts the Esc presses reaching it - the proof an
    editor-level Esc was consumed by the editor instead of closing the
    popup that hosts it."""

    def __init__(self):
        super().__init__()
        self.escapes = 0

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.escapes += 1
        event.accept()


def test_a_one_time_key_asks_the_plain_question():
    assert delete_confirmation_message([ONE_TIME_KEY]) == "این رویداد حذف شود؟"


@pytest.mark.parametrize("key,label", [(MONTHLY_KEY, "ماهانه"), (YEARLY_KEY, "سالانه")])
def test_a_recurring_key_names_its_recurrence_and_the_whole_series(key, label):
    """The card previews one occurrence, the answer removes the series: the
    question has to say so rather than read like a single-event deletion."""
    message = delete_confirmation_message([key])
    assert label in message
    assert "تمام تکرارهای آن حذف خواهند شد" in message
    assert message != "این رویداد حذف شود؟"


@pytest.mark.parametrize("mode", RECURRENCE_MODES)
def test_every_recurrence_mode_the_store_can_build_reads_as_itself(mode):
    """The wording is driven by the key model, so a mode added to the store
    cannot end up with another mode's label (``recurrence_label`` falls back to
    the first row for anything it does not know)."""
    key = make_event_key(jdatetime.date(1404, 5, 10), mode)
    message = delete_confirmation_message([key])
    if mode == RECURRENCE_NONE:
        assert message == "این رویداد حذف شود؟"
    else:
        assert recurrence_label(mode) in message
        assert "تمام تکرارهای آن حذف خواهند شد" in message


def test_several_keys_are_counted_and_their_kinds_named():
    """A date-level delete covers the day's whole key set, so the ask counts it
    in Persian digits and lists what is being lost."""
    message = delete_confirmation_message([ONE_TIME_KEY, MONTHLY_KEY, YEARLY_KEY])
    assert "۳ رویداد" in message
    for label in ("بدون تکرار", "ماهانه", "سالانه"):
        assert label in message
    assert "تکرار" in message


def test_an_unparseable_key_reads_as_one_time():
    """Fail closed: a key the model cannot read must never promise that a whole
    series is about to go."""
    assert delete_confirmation_message(["not-a-key"]) == "این رویداد حذف شود؟"


def test_no_keys_still_asks_the_plain_question():
    """The empty set is the store-moved-under-the-card edge: the ask stays a
    valid question instead of rendering a count of zero or an empty list."""
    assert delete_confirmation_message([]) == "این رویداد حذف شود؟"


def test_set_date_announces_one_complete_selection_per_call(qtbot):
    """set_date is one announcement, and it is whole: each call lands as a
    single `changed` whose emission already reads the complete anchor, not
    the year alone."""
    row = DateSelectorRow()
    qtbot.addWidget(row)
    seen = []
    row.changed.connect(lambda: seen.append(row.picked()))
    row.set_date(jdatetime.date(1405, 8, 1))
    row.set_date(jdatetime.date(1405, 9, 20))
    assert seen == [jdatetime.date(1405, 8, 1), jdatetime.date(1405, 9, 20)]


def test_set_date_fits_the_month_combo_it_refills(qtbot):
    """The month items exist only from set_date's refill on - the ctor-time
    fit in update_styles measures none - so the refill must fit them itself,
    or the pill and popup carry no measured minimum at all (the manager
    overlay opened its month combo at minimumWidth 0)."""
    row = DateSelectorRow()
    qtbot.addWidget(row)
    row.update_styles()
    assert row.month_combo.minimumWidth() == 0
    row.set_date(jdatetime.date(1405, 8, 1))
    assert row.month_combo.minimumWidth() > 0


def test_date_row_combos_fit_their_own_popups(qtbot):
    """The date row's plain combos carry the show-time popup fit, so their
    rows read whole on any machine's font raster."""
    row = DateSelectorRow()
    qtbot.addWidget(row)
    assert isinstance(row.month_combo, FittingCombo)
    assert isinstance(row.day_combo, FittingCombo)


def test_the_editor_builds_the_chip_and_time_controls(qtbot):
    """The reminder row's pickers are the shared panel's own: one lead chip
    row with the «…» stepper, the «هر روز» switch row, one HH:MM field and
    the quick clock chips. The recurrence combo keeps its fitting-combo
    popup guarantee."""
    editor = _make_editor(qtbot)
    assert isinstance(editor.lead_picker, LeadChipPicker)
    assert isinstance(editor.lead_panel, ReminderPanel)
    assert editor.lead_picker is editor.lead_panel.lead_picker
    assert editor.time_field is editor.lead_panel.time_field
    assert editor.daily_row is editor.lead_panel.daily_row
    assert editor.daily_checkbox is editor.daily_row.checkbox
    assert isinstance(editor.time_field, TimeField)
    assert isinstance(editor.time_presets, TimePresetRow)
    assert isinstance(editor.recurrence_combo, FittingCombo)


# --- the compact card (stack pages, pill, constant size) -----------------------------


EDITOR_WIDTH_PX = 265  # the calendar card's editor width: 305 - 2 x 20 side pads


def _make_editor(qtbot, prefill=None):
    editor = EventInputWidget(reminder_prefill=prefill)
    qtbot.addWidget(editor)
    return editor


def _chip_for(editor, days):
    """The preset chip whose lead is ``days``."""
    return editor.lead_picker._chips[days]


def _home_pill_row(editor):
    """The QHBoxLayout of the compact home page holding the checkbox, or None."""
    lay = editor._reminder_home_page.layout()
    for i in range(lay.count()):
        row = lay.itemAt(i).layout()
        if row is not None and row.indexOf(editor.reminder_checkbox) >= 0:
            return row
    return None


def test_the_compact_editor_folds_the_reminder_into_a_sub_page(qtbot):
    """The compact card keeps the checkbox row on its home page and folds
    the reminder panel into the sub-page the pill opens: the fixed popup
    window cannot give the home page a picker row of its own. The page
    carries the panel's section headings, the panel rides under them, and
    the stack pins each page to its own live content height (R8)."""
    editor = _make_editor(qtbot)
    home = editor._reminder_home_page
    row = _home_pill_row(editor)
    assert row is not None
    assert row.indexOf(editor._reminder_pill) >= 0
    # The compact shape keeps the checkbox's own caption (there is no row
    # label beside it to name the box).
    assert editor.reminder_checkbox.text_label.text() == "یادآوری"
    # The panel lives on the sub-page, never beside the checkbox.
    page = editor._reminder_page
    lay = page.layout()
    assert lay.indexOf(editor.lead_panel) >= 0
    # The panel owns the pickers and its two headings name the picks. The
    # rows ride the panel through nested heading-pair layouts (a heading
    # and its control share the small gap), so membership is by parent
    # widget, not the outer layout's flat index.
    assert editor.lead_panel.lead_heading.text() == "چند روز قبل؟"
    assert editor.lead_panel.time_heading.text() == "چه ساعتی؟"
    for row in (editor.lead_picker, editor.time_field, editor.time_presets):
        assert row.parentWidget() is editor.lead_panel
    assert home.layout().indexOf(editor.lead_panel) < 0
    # Each page carries its own copy of the live summary line: the home
    # page's own label, the sub-page's the panel's own.
    assert home.layout().indexOf(editor.reminder_hint_label) >= 0
    assert editor._subpage_summary_label is editor.lead_panel.summary_label
    assert editor.lead_panel.layout().indexOf(editor._subpage_summary_label) >= 0
    # The stack pins the current page to its own content height: the
    # card's height follows the state.
    assert isinstance(editor._reminder_stack, _PinnedStack)
    assert editor._reminder_stack.indexOf(home) == 0
    assert editor._reminder_stack.indexOf(editor._reminder_scroll) == 1
    assert editor._reminder_scroll.widget() is page
    # The text box is pinned: the card's height follows state, the text's
    # does not.
    assert editor.text_edit.minimumHeight() \
        == editor.text_edit.maximumHeight() \
        == EventInputWidget.COMPACT_TEXT_MAX_HEIGHT_PX
    # The summary boxes are the settle's, not a build constant: their
    # heights follow the wording wraps (test_the_summary_boxes_hold_
    # their_wording_wrap pins the numbers).


def test_the_summary_boxes_hold_their_live_wording_wrap(qtbot):
    """The summary line carries no reserved second line: both compact
    copies hold exactly their live wording's wrap at the stack width, so
    a one-line message costs one line. S7 removed the old rule that
    reserved the worst honest wording - its air was the loose gap around
    the summary - and moved the ceiling notice onto this same line, whose
    height follows the wording the same way the page follows its rows."""
    editor = _make_editor(qtbot)
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=8),
                    reminder={"days_before": 2, "time": "19:50"})
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    width = editor._stack_width
    home = editor.reminder_hint_label
    assert home.isVisible()
    # The home copy holds exactly its wording's wrap - no air above or
    # below a one-line summary.
    assert home.minimumHeight() == home.maximumHeight()
    assert home.height() == home.heightForWidth(home.width()) \
        == editor._summary_wrap_height(home.text(), width)
    # The sub-page copy reads the same wording and holds the same wrap:
    # no reserved worst-case line survives (S7).
    sub = editor._subpage_summary_label
    assert sub.text() == home.text()
    assert sub.minimumHeight() == sub.maximumHeight()
    assert sub.height() == editor._summary_wrap_height(sub.text(), width)


def test_the_compact_overlay_runs_the_tighter_budget(qtbot):
    """The ~265px calendar card holds the same rows as the 520px manager
    editor but inside the popup's fixed footprint, so the narrow variant
    runs the compact margins/spacing and the wide one keeps 15px/10px."""
    narrow = _make_editor(qtbot)
    margins = narrow.layout().contentsMargins()
    assert (margins.left(), margins.top(), margins.right(), margins.bottom()) \
        == EventInputWidget.COMPACT_MARGINS
    assert narrow.layout().spacing() == EventInputWidget.COMPACT_SPACING
    wide = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(wide)
    wide_margins = wide.layout().contentsMargins()
    assert (wide_margins.left(), wide_margins.top(),
            wide_margins.right(), wide_margins.bottom()) == (15, 15, 15, 15)
    assert wide.layout().spacing() == 10


def test_the_compact_card_follows_the_reminder_state(qtbot):
    """C2 relaxes the old constant-card rule: the compact card's height
    follows the reminder state - off, the checkbox row alone holds no
    empty stretch under it; on, the pill and the summary line grow the
    card; the sub-page carries its own content height - and the cycle
    lands back on each state's own height (the top edge stays anchored,
    so the bottom edge is the only edge that moves)."""
    editor = _make_editor(qtbot)
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    off = editor.fitted_height(EDITOR_WIDTH_PX)
    future = jdatetime.date.today() + jdatetime.timedelta(days=3)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    reminder={"days_before": 2, "time": "21:00"},
                    anchor=future)
    QApplication.processEvents()
    on = editor.fitted_height(EDITOR_WIDTH_PX)
    assert not editor.reminder_hint_label.isHidden()
    assert on > off
    editor._open_reminder_page()
    QApplication.processEvents()
    subpage = editor.fitted_height(EDITOR_WIDTH_PX)
    # The sub-page is its own content measure, not the home page's.
    assert subpage != on
    editor._close_reminder_page()
    QApplication.processEvents()
    assert editor.fitted_height(EDITOR_WIDTH_PX) == on
    editor.reminder_checkbox.setChecked(False)
    QApplication.processEvents()
    assert editor.fitted_height(EDITOR_WIDTH_PX) == off


def test_the_subpage_height_follows_the_daily_row(qtbot):
    """R8: the sub-page's height is its own live content, like the home
    page's - a page entered under «همان روز» carries no empty gap where
    the hidden daily row would be, picking a lead with days on the page
    grows the card, and picking «همان روز» again shrinks it back. Only
    the bottom edge moves: the top edge stays anchored (the hosts' fits
    never re-center)."""
    editor = _make_editor(qtbot)
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                    reminder={"days_before": 1, "time": "09:00"})
    editor._open_reminder_page()
    QApplication.processEvents()
    with_daily = editor.fitted_height(EDITOR_WIDTH_PX)
    editor.resize(EDITOR_WIDTH_PX, with_daily)
    QApplication.processEvents()
    assert not editor.daily_row.isHidden()
    # «همان روز» on the page: the daily row takes its height with it.
    _chip_for(editor, 0).setChecked(True)
    QApplication.processEvents()
    assert editor.daily_row.isHidden()
    without_daily = editor.fitted_height(EDITOR_WIDTH_PX)
    assert without_daily < with_daily
    editor.resize(EDITOR_WIDTH_PX, without_daily)
    QApplication.processEvents()
    # A lead with days re-opens the row and the height comes back.
    _chip_for(editor, 1).setChecked(True)
    QApplication.processEvents()
    assert not editor.daily_row.isHidden()
    assert editor.fitted_height(EDITOR_WIDTH_PX) == with_daily


def test_the_reminder_gap_is_one_shared_value(qtbot):
    """R8: the compact pages' row gap and the manager's reminder block
    ride the panel's SECTION_GAP_PX - one constant owning the reminder
    block's rhythm, never two that can drift apart - and a heading sits
    HEADING_GAP_PX over the control it names. The block's gap below the
    «یادآوری» row is SECTION_GAP_PX; above it the block is one row of
    the wide editor's own 10px main rhythm."""
    editor = _make_editor(qtbot)
    assert EventInputWidget.COMPACT_SPACING == SECTION_GAP_PX
    assert editor._reminder_home_page.layout().spacing() == SECTION_GAP_PX
    assert editor._reminder_page.layout().spacing() == SECTION_GAP_PX
    panel = editor.lead_panel
    assert panel.layout().spacing() == SECTION_GAP_PX
    assert panel.layout().itemAt(0).layout().spacing() == HEADING_GAP_PX
    assert panel.layout().itemAt(1).layout().spacing() == HEADING_GAP_PX
    wide = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(wide)
    block = _reminder_block(wide)
    assert block is not None
    assert block.spacing() == SECTION_GAP_PX
    assert wide.layout().spacing() == 10


def test_the_reminder_panel_reads_at_the_two_shared_gaps(qtbot):
    """S7's rhythm, measured: every heading sits one HEADING_GAP_PX over
    its control and every group one SECTION_GAP_PX from the next - the
    gap above/below the headings and around the summary line is the one
    shared value, never a locally tuned one."""
    editor = _make_editor(qtbot)
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder={"days_before": 2, "time": "19:50"})
    editor._open_reminder_page()
    editor._settle_compact_stack_height()
    QApplication.processEvents()
    panel = editor.lead_panel
    rows = [panel.lead_heading, panel.lead_picker, panel.time_heading,
            panel.time_field, panel.time_presets, panel.daily_row,
            panel.summary_label]
    assert all(row.isVisibleTo(panel) for row in rows)
    tops = [row.mapTo(panel, QPoint(0, 0)).y() for row in rows]
    gaps = [tops[i + 1] - (tops[i] + rows[i].height())
            for i in range(len(rows) - 1)]
    assert gaps == [HEADING_GAP_PX, SECTION_GAP_PX, HEADING_GAP_PX,
                    HEADING_GAP_PX, SECTION_GAP_PX, SECTION_GAP_PX]


def _run_compact_gap_probe(scale: str) -> dict:
    probe = Path(__file__).resolve().parent / "compact_gap_probe.py"
    root = probe.parent.parent
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["QT_SCALE_FACTOR"] = scale
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run([sys.executable, str(probe)], cwd=root,
                               env=env, capture_output=True, encoding="utf-8",
                               errors="replace", timeout=240)
    assert completed.returncode == 0, completed.stderr[-4000:]
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith("PROBE_JSON:"):
            return json.loads(line.removeprefix("PROBE_JSON:"))
    raise AssertionError("probe printed no PROBE_JSON line: "
                         + completed.stdout[-2000:])


@pytest.mark.parametrize("scale", ("1.25", "1.5625", "1.875"))
def test_the_compact_card_leaves_no_blank_line_at_every_scale(scale):
    """K4: the reported blank line was a fractional-DPR layout cache - a
    picker row's transient two-row hint stayed in the panel's nested
    section layout, so the sub-page carried an extra line under the
    summary until the next minute tick (which re-worded the summary and
    forced a re-fit). The real popup is walked through every path that
    changes the picker, the stepper, the daily row or the summary; after
    each one the gap between the lowest content row and the buttons must
    be the fresh card's own, the stack must be at its pin, and the
    summary must hold exactly the height its live wording needs."""
    shapes = _run_compact_gap_probe(scale)
    assert shapes["dpr"] == float(scale)
    fresh = shapes["fresh"]
    labels = [step["label"] for step in shapes["steps"]]
    assert labels == [
        "reminder on", "open page", "stepper open",
        "type+enter 5", "type+enter 30", "type+enter 29",
        "plus", "minus", "preset pick", "stepper reopen",
        "daily on", "daily off", "minute tick",
        "back", "open again", "back again", "open third",
    ]
    for step in shapes["steps"]:
        assert step["gap"] == fresh["gap"], (
            f"dpr {scale}: {step['label']} left a "
            f"{step['gap'] - fresh['gap']}px blank line")
        assert step["stack"] == step["pin"], (
            f"dpr {scale}: {step['label']} stack "
            f"{step['stack']}/{step['pin']}")
        if step["sub"]:
            assert step["summary_height"] == step["summary_needed"], (
                f"dpr {scale}: {step['label']} summary "
                f"{step['summary_height']}/{step['summary_needed']}")


def _color_near(first, second, tol: int = 8) -> bool:
    return (abs(first.red() - second.red()) <= tol
            and abs(first.green() - second.green()) <= tol
            and abs(first.blue() - second.blue()) <= tol)


@pytest.mark.parametrize("wide", (False, True))
def test_the_stepper_buttons_are_24px_circles(qtbot, wide):
    """K2: the minus and plus are 24x24 circles (radius = half the size), in
    both editor shapes and in the disabled state. Rendered pixels: the four
    corners show the card behind the button, while each side's midpoint
    meets the border/fill - the 26px chips' 13px radius left a rounded
    square instead (Qt clamps the radius to the short side, so the corner
    pixels painted the fill, not the card)."""
    editor = EventInputWidget(reminder_single_line=wide)
    qtbot.addWidget(editor)
    editor.show()
    QApplication.processEvents()
    editor.resize(editor.sizeHint().width(), editor.sizeHint().height())
    QApplication.processEvents()
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    if not wide:
        editor._open_reminder_page()
        QApplication.processEvents()
    picker = editor.lead_picker
    qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    palette = APP_CONFIG.get_current_palette()
    background = QColor(palette["BACKGROUND_COLOR"])
    fill = QColor(palette["INPUT_BG_COLOR"])
    border = QColor(palette["CALENDAR_BORDER_COLOR"])

    def assert_circle(image, button):
        rect = button.rect()
        assert (rect.width(), rect.height()) == (
            LeadChipPicker.STEP_BUTTON_SIZE_PX,
            LeadChipPicker.STEP_BUTTON_SIZE_PX)
        origin = button.mapTo(editor, QPoint(0, 0))
        mid_x, mid_y = rect.width() // 2, rect.height() // 2
        corners = [QPoint(0, 0), QPoint(rect.width() - 1, 0),
                   QPoint(0, rect.height() - 1),
                   QPoint(rect.width() - 1, rect.height() - 1)]
        sides = [QPoint(0, mid_y), QPoint(rect.width() - 1, mid_y),
                 QPoint(mid_x, 0), QPoint(mid_x, rect.height() - 1)]
        for corner in corners:
            pixel = image.pixelColor(origin + corner)
            assert _color_near(pixel, background), (
                f"corner {corner.toTuple()} shows {pixel.name()}, not the card")
        for side in sides:
            pixel = image.pixelColor(origin + side)
            assert (_color_near(pixel, fill) or _color_near(pixel, border)), (
                f"side {side.toTuple()} shows {pixel.name()}, not the button")

    image = editor.grab().toImage()
    assert_circle(image, picker._minus_button)
    assert_circle(image, picker._plus_button)

    # The disabled state keeps the same geometry: type 0, the stepper stays
    # open and the minus is disabled.
    QTest.mouseClick(picker._value_edit, Qt.MouseButton.LeftButton)
    QTest.keyClicks(picker._value_edit, "0")
    QTest.keyClick(picker._value_edit, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert picker.value() == 0
    assert picker._stepper.isVisibleTo(editor)
    assert not picker._minus_button.isEnabled()
    image = editor.grab().toImage()
    assert_circle(image, picker._minus_button)


def test_the_stepper_open_grows_the_card_and_closing_shrinks_it(qtbot):
    """R10: the chips row is always visible and the stepper row shows
    below it, so the card's height follows the mode - opening grows it,
    closing on the same value shrinks it back to the closed answer."""
    editor = _make_editor(qtbot)
    editor.resize(305, editor.fitted_height(EDITOR_WIDTH_PX))
    editor.show()
    QApplication.processEvents()
    editor.reminder_checkbox.setChecked(True)
    editor._open_reminder_page()
    QApplication.processEvents()
    closed_height = editor.fitted_height(EDITOR_WIDTH_PX)
    editor.lead_picker._custom_chip.setChecked(True)
    QApplication.processEvents()
    picker = editor.lead_picker
    assert picker._stepper.isVisibleTo(editor)
    # The chips row is always visible now: the «…» pick does not hide it.
    assert not picker._chips_host.isHidden()
    assert editor.fitted_height(EDITOR_WIDTH_PX) > closed_height
    # A preset pick is the return: the stepper hides and the card's
    # height lands back on the closed answer. The pick is «همان روز» -
    # the value the picker already held - so the daily row's eligibility
    # (lead >= 1) does not move with the round trip.
    picker._chips[0].click()
    QApplication.processEvents()
    assert not picker._stepper.isVisibleTo(editor)
    assert editor.fitted_height(EDITOR_WIDTH_PX) == closed_height


def test_the_summary_pill_reads_the_reminder_and_opens_the_sub_page(qtbot):
    """The pill is the compact card's door to the pickers: its caption
    mirrors the controls («۲ روز قبل، ۰۹:۰۰») and a click swaps the home
    page for the sub-page in place, the shared bottom buttons relabel to
    the page's work («تأیید»/«بازگشت») until «بازگشت» returns to the
    event page's own, and unchecking hides the pill so a fresh open never
    lands on a leftover sub-page."""
    editor = _make_editor(qtbot)
    future = jdatetime.date.today() + jdatetime.timedelta(days=3)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    reminder={"days_before": 2, "time": "09:00"}, anchor=future)
    editor.show()
    QApplication.processEvents()
    pill = editor._reminder_pill
    assert not pill.isHidden()
    caption = pill.caption_label.text()
    assert "۲ روز قبل" in caption
    assert "۰۹:۰۰" in caption
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    # The bottom buttons carry the home page's own work until the swap.
    assert editor.save_button.text() == "ذخیره"
    assert editor.cancel_button.text() == "لغو"
    qtbot.mouseClick(pill, Qt.MouseButton.LeftButton)
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    assert editor.save_button.text() == "تأیید"
    assert editor.cancel_button.text() == "بازگشت"
    qtbot.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert editor.save_button.text() == "ذخیره"
    assert editor.cancel_button.text() == "لغو"
    editor.reminder_checkbox.setChecked(False)
    assert pill.isHidden()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    reminder={"days_before": 2, "time": "09:00"}, anchor=future)
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page


def test_unticking_on_the_sub_page_lands_on_the_home_page(qtbot):
    """A loaded reminder cleared while the sub-page is open must not leave
    the hidden page current: the stack returns home with the home buttons
    and the pill down."""
    editor = _make_editor(qtbot)
    future = jdatetime.date.today() + jdatetime.timedelta(days=3)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    reminder={"days_before": 2, "time": "09:00"}, anchor=future)
    editor.show()
    QApplication.processEvents()
    qtbot.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    editor.reminder_checkbox.setChecked(False)
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert editor._reminder_pill.isHidden()
    assert editor.save_button.text() == "ذخیره"
    assert editor.cancel_button.text() == "لغو"


def test_both_stack_pages_carry_the_summary(qtbot):
    """The compact pages are one refresh apart from never: the pill opens
    the sub-page and its own summary line reads the same verdict."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                    reminder={"days_before": 2, "time": "09:00"})
    assert editor.reminder_hint_label.text() == editor._subpage_summary_label.text()
    assert "یادآوری: " in editor._subpage_summary_label.text()


def _editor_in_host(qtbot, host, reminder_single_line=False):
    editor = EventInputWidget(reminder_single_line=reminder_single_line)
    editor.setParent(host)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(editor)
    qtbot.addWidget(host)
    host.show()
    QApplication.processEvents()
    return editor


def test_esc_discards_the_sub_page_picks(qtbot):
    """Esc on the sub-page is the «بازگشت» button's keyboard twin: it lands
    back on the home page with the pickers RESTORED to the entry snapshot
    (a pick made on the page is discarded - the pill must never publish
    values the user backed out of), and the press is consumed - it never
    reaches the host that would close the popup."""
    host = _EscSpyHost()
    editor = _editor_in_host(qtbot, host)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                    reminder={"days_before": 2, "time": "10:30"})
    editor._open_reminder_page()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    # A pick of the user's own on the page: the lead moves to a week, the
    # clock forward and the daily chain on - then Esc discards all three.
    editor.lead_picker.set_value(7)
    editor.time_field.set_time("11:45")
    editor.daily_checkbox.setChecked(True)
    # The real bubble path: the press lands in the clock field, the only
    # keys it consumes are Up/Down, so Esc walks the panel up to the editor.
    QTest.keyClick(editor.time_field._hour_cell, Qt.Key.Key_Escape)
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert editor.lead_picker.value() == 2
    assert editor.time_field.time() == "10:30"
    assert editor.daily_checkbox.isChecked() is False
    assert editor.reminder() == {"days_before": 2, "time": "10:30"}
    assert host.escapes == 0


def test_the_sub_page_commit_publishes_the_picks_and_returns(qtbot):
    """«تأیید» is the sub-page's own action, not the event save: the picks
    become the draft reminder the pill re-reads, the editor lands back on
    the home page with the buttons relabeled to the event's work - and
    nothing here saves the event."""
    editor = _make_editor(qtbot)
    received = []
    editor.saved.connect(lambda *args: received.append(args))
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder={"days_before": 2, "time": "10:30"})
    editor.show()
    QApplication.processEvents()
    editor._open_reminder_page()
    editor.lead_picker.set_value(7)
    editor.time_field.set_time("11:45")
    editor.daily_checkbox.setChecked(True)
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert editor.save_button.text() == "ذخیره"
    assert editor.cancel_button.text() == "لغو"
    assert editor._reminder_page_snapshot is None
    assert editor.reminder() == _daily(7, "11:45")
    # The pill keeps reading the committed values: the caption mirrors the
    # picks the commit published.
    assert (editor._reminder_pill.caption_label.text()
            == reminder_summary_short_text(_daily(7, "11:45")))
    assert received == []


def test_the_sub_page_commit_ignores_the_event_text(qtbot):
    """S1: «تأیید» is the reminder page's own action, so the event text
    never gates it - an empty event may commit its reminder picks, and a
    text change landing while the page is up must not re-grey it. The
    home page's «ذخیره» reads the text again on the way back."""
    editor = _make_editor(qtbot)
    editor.set_data("", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder={"days_before": 2, "time": "09:00"})
    editor.show()
    QApplication.processEvents()
    # The home page gates the event save on its text.
    assert not editor.save_button.isEnabled()
    editor._open_reminder_page()
    assert editor.save_button.text() == "تأیید"
    assert editor.save_button.isEnabled()
    # textChanged still fires for programmatic writes; the page's rule
    # must ignore the text either way.
    editor.text_edit.setPlainText("")
    assert editor.save_button.isEnabled()
    editor.text_edit.setPlainText("   ")
    assert editor.save_button.isEnabled()
    # Back home the same blank text greys «ذخیره» again.
    editor._close_reminder_page()
    assert editor.save_button.text() == "ذخیره"
    assert not editor.save_button.isEnabled()
    # ... and a real text lands it enabled.
    editor.text_edit.setPlainText("متن")
    assert editor.save_button.isEnabled()


def test_the_sub_page_commit_verdict_is_the_pickers_own(qtbot):
    """S1's other half: the page's rule is "clock complete and lead
    whole" - a torn cell greys «تأیید» outright and the user's next
    digits re-enable it live, without a page round trip."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder={"days_before": 2, "time": "10:30"})
    editor.show()
    editor.activateWindow()
    QApplication.processEvents()
    editor._open_reminder_page()
    assert editor.save_button.isEnabled()
    editor.time_field._hour_cell.clear()
    assert not editor.save_button.isEnabled()
    # The user's own digits complete the hour cell ("1" alone may start
    # 10-19 and stays half-typed; the second digit completes it); the
    # verdict re-derives through the field's ``changed``.
    QTest.keyClicks(editor.time_field._hour_cell, "11")
    assert editor.time_field.time() == "11:30"
    assert editor.save_button.isEnabled()


def test_discarding_the_reminder_page_restores_a_torn_clock_raw(qtbot):
    """The page's entry snapshot keeps raw clock cells, so «بازگشت» puts a
    torn draft back torn instead of skipping the clock restore, and the
    page close's focus-out heal cannot normalize the restored cells."""
    editor = _make_editor(qtbot)
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=10)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=anchor,
                    reminder={"days_before": 2, "time": "10:30"})
    editor.show()
    editor.activateWindow()
    QApplication.processEvents()
    field = editor.time_field
    field._hour_cell.clear()
    assert field.time() is None
    editor._open_reminder_page()
    field.set_time("11:45")
    editor._discard_reminder_page()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert field._hour_cell.text() == ""
    assert field._minute_cell.text() == "۳۰"
    assert field.time() is None
    assert editor.reminder() is None

    # Esc while the torn cell holds focus: closing the page moves focus off
    # the cell, and the restored raw cells must survive that focus-out heal.
    editor._open_reminder_page()
    field._hour_cell.setFocus()
    QApplication.processEvents()
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert field._hour_cell.text() == ""
    assert field._minute_cell.text() == "۳۰"
    assert field.time() is None


def test_the_sub_page_discard_via_cancel_button_restores(qtbot):
    """«بازگشت» is Esc's twin on the button row: the pickers return to the
    entry snapshot, no `canceled` leaves the editor (the event itself is
    not cancelled - only the page's picks are), and the buttons relabel
    back to the event page's work."""
    editor = _make_editor(qtbot)
    cancelled = []
    editor.canceled.connect(lambda: cancelled.append(True))
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder=_daily(2, "10:30"))
    editor.show()
    QApplication.processEvents()
    editor._open_reminder_page()
    editor.lead_picker.set_value(7)
    editor.time_field.set_time("11:45")
    qtbot.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert editor.lead_picker.value() == 2
    assert editor.time_field.time() == "10:30"
    assert editor.daily_checkbox.isChecked() is True
    assert editor.reminder() == _daily(2, "10:30")
    assert editor.save_button.text() == "ذخیره"
    assert editor.cancel_button.text() == "لغو"
    assert editor._reminder_page_snapshot is None
    assert cancelled == []


def test_committing_the_sub_page_without_text_parks_focus_in_the_text_box(qtbot):
    """A6: with no event text the sub-page's «تأیید» is the enabled save
    (its rule is the pickers') while the home page's «ذخیره» is not;
    committing greys the focused button and Qt walks focus on to «لغو» with
    a Tab reason - the next Space would cancel the event. The commit must
    leave the cursor in the text box the user still has to fill, and no
    keyboard ring may stay on «لغو». A mouse «بازگشت» keeps its own focus:
    the click gives the cancel button focus, so the repair - keyed to the
    SAVE button's focus - must not move it."""
    host = QWidget()
    editor = _editor_in_host(qtbot, host)
    host.activateWindow()
    QApplication.processEvents()
    editor.set_data("", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder={"days_before": 2, "time": "09:00"})
    QApplication.processEvents()
    editor._open_reminder_page()
    assert editor.save_button.isEnabled()
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert not editor.save_button.isEnabled()
    assert QApplication.focusWidget() is editor.text_edit
    assert bool(editor.cancel_button.property("keyboardFocused")) is False
    # Open/close again on the mouse's own path: the cancel button took the
    # click's focus, so the repair keyed to the save button leaves it there.
    editor._open_reminder_page()
    assert editor.save_button.isEnabled()
    qtbot.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert QApplication.focusWidget() is editor.cancel_button


def test_a_torn_clock_refuses_the_sub_page_commit(qtbot):
    """«تأیید» refuses a torn clock the way the save does: the reminder is
    ticked but a half-typed cell canonicalizes to nothing, so the commit
    stays on the sub-page with the cursor in the field and the snapshot
    intact. The healing rides the app-level ``focusChanged`` hook - a
    focus move off the cells restores them - so the refusal is driven
    directly."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder={"days_before": 2, "time": "10:30"})
    editor.show()
    editor.activateWindow()
    QApplication.processEvents()
    editor._open_reminder_page()
    editor.time_field._hour_cell.clear()
    editor._commit_reminder_page()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    assert editor.save_button.text() == "تأیید"
    assert editor.cancel_button.text() == "بازگشت"
    assert editor._reminder_page_snapshot is not None
    assert QApplication.focusWidget() is editor.time_field._hour_cell


def test_the_clock_row_anchors_at_the_reading_edge(qtbot):
    """The compact panel's clock field and preset chips share the reading
    edge: the field keeps its own width (an unaligned box item stretches
    the widget over the cell), its cells span it edge to edge around the
    fixed colon, and the three presets carry one equal width so the row
    reads as a line of pills level with the chips above."""
    editor = _make_editor(qtbot)
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder={"days_before": 2, "time": "10:30"})
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    editor._open_reminder_page()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    panel = editor.lead_panel
    field = editor.time_field.geometry()
    assert field.right() == panel.width() - 1
    # The cells span the field widget edge to edge (margins 0) with the
    # fixed colon strictly between them - no centered float inside it.
    assert editor.time_field._hour_cell.geometry().left() == 0
    assert editor.time_field._minute_cell.geometry().right() == field.width() - 1
    assert (editor.time_field._colon.geometry().left()
            > editor.time_field._hour_cell.geometry().right())
    assert (editor.time_field._minute_cell.geometry().left()
            > editor.time_field._colon.geometry().right())
    chips = editor.time_presets._chips
    assert len({chip.width() for chip in chips}) == 1
    assert len({chip.geometry().y() for chip in chips}) == 1
    assert editor.time_presets.height() == chips[0].height()
    # The first chip in reading order (rightmost under the RTL flow) is
    # flush with the row's reading edge.
    first = max(chips, key=lambda chip: chip.geometry().right())
    assert first.geometry().right() == editor.time_presets.width() - 1


def test_the_daily_span_starts_at_the_caption_edge(qtbot):
    """The span line rides the reading edge like the checkbox caption: no
    indent - the paragraph starts where the caption's ink starts, and the
    old icon-width indent stranded it 26px in from nothing."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder=_daily(2, "10:30"))
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    row = editor.daily_row
    span = row.span_line.geometry()
    checkbox = row.checkbox
    caption_right = (checkbox.text_label.geometry().right()
                     + checkbox.geometry().x())
    assert span.right() == row.width() - 1
    assert caption_right == span.right()


def test_the_span_ink_clears_4_5_to_1_on_every_registered_theme():
    """The muted span grey is promoted only as far as the card fill
    demands: the shared walker floors it to 4.5:1 against the fill on
    every registered palette, dark and light, so the 12px normal face
    stays readable everywhere without becoming the primary text color."""
    palettes = [APP_CONFIG.DARK_PALETTE] + list(APP_CONFIG.EXTRA_THEMES.values())
    for index, palette in enumerate(palettes):
        ink = reminder_span_color(palette)
        ratio = contrast_ratio(QColor(ink), QColor(palette["BACKGROUND_COLOR"]))
        assert ratio >= 4.5, f"palette #{index} reads {ratio:.2f}:1"


def test_esc_on_the_home_page_cancels_the_editor(qtbot):
    """Both editor shapes cancel on Esc outside the sub-page: on the compact
    home page and in the wide panel layout the press is the «لغو» button's
    keyboard twin - the editor emits ``canceled`` and consumes the key, so
    the popup hosting it is not closed under the user's unfinished input."""
    for reminder_single_line in (False, True):
        host = _EscSpyHost()
        editor = _editor_in_host(qtbot, host,
                                 reminder_single_line=reminder_single_line)
        canceled = []
        editor.canceled.connect(lambda: canceled.append(True))
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        assert canceled == [True]
        assert host.escapes == 0


def test_the_summary_line_names_the_lead_then_the_clock():
    """The pill's caption and the summary wording live in one helper: the
    lead rides the shared wording owner («۱ هفته قبل» for a whole week)
    and the clock joins it after the Persian comma; anything unusable
    answers an empty string, so the pill reads as the checkbox's verdict."""
    text = reminder_summary_text({"days_before": 7, "time": "08:15"})
    assert text.startswith("\u200f")
    assert "۱ هفته قبل" in text
    assert "۰۸:۱۵" in text
    assert reminder_summary_text(None) == ""
    assert reminder_summary_text({"days_before": True, "time": "9:70"}) == ""


def test_the_short_summary_keeps_the_chain_and_the_distance():
    """The pill's short caption promises the two facts a fixed width can
    hold - the chain and its remaining distance - while a plain reminder
    (whose full form already fits) and a same-day lead (no chain at all)
    keep the full form, and anything unusable answers empty."""
    plain = {"days_before": 2, "time": "09:00"}
    assert reminder_summary_short_text(plain) == reminder_summary_text(plain)
    assert reminder_summary_short_text(
        {"days_before": 7, "time": "09:00", REMINDER_DAILY_FIELD: True}
    ) == "هر روز · ۱ هفته"
    assert reminder_summary_short_text(
        {"days_before": 30, "time": "09:00", REMINDER_DAILY_FIELD: True}
    ) == "هر روز · ۳۰ روز"
    same_day = {"days_before": 0, "time": "09:00", REMINDER_DAILY_FIELD: True}
    assert reminder_summary_short_text(same_day) == reminder_summary_text(same_day)
    assert reminder_summary_short_text(None) == ""


# --- the wide editor (the manager's labeled rows) ------------------------------------


def _reminder_block(editor):
    """The reminder block's QVBoxLayout of the wide editor, or None."""
    main = editor.layout()
    for i in range(main.count()):
        block = main.itemAt(i).layout()
        if block is None:
            continue
        for j in range(block.count()):
            item = block.itemAt(j)
            if item.widget() is editor.reminder_checkbox:
                return block
            row = item.layout()
            if row is not None and row.indexOf(editor.reminder_checkbox) >= 0:
                return block
    return None


def test_the_wide_editor_lays_the_reminder_on_labeled_rows(qtbot):
    """Manager layout: the gate is a captioned box on the content edge, and
    the panel is a bare block under it on that same edge, where the summary
    (the panel's own label) reads too."""
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    block = _reminder_block(editor)
    assert block is not None
    assert block.itemAt(0).widget() is editor.reminder_checkbox
    assert block.itemAt(1).widget() is editor.lead_panel
    # The panel's own summary IS the wide editor's hint label.
    assert editor.reminder_hint_label is editor.lead_panel.summary_label
    assert editor._subpage_summary_label is None
    # The gate names itself the way the auto-delete box does: caption and
    # accessible name on the widget, no label-column caption of its own.
    assert editor.reminder_checkbox.text_label.text() == "یادآوری"
    assert editor.reminder_checkbox.accessibleName() == "یادآوری"
    # The label column is one shared width: «تاریخ» and «تکرار:» hold it, so
    # their right edges align.
    label = editor._row_labels[0]
    assert label.minimumWidth() == editor.date_row.row_label.minimumWidth() > 0
    assert label.text() == "تکرار:"


# --- prefill flows -------------------------------------------------------------------


def test_add_flow_inherits_the_last_pair_without_ticking(qtbot):
    """E1: an Add opens with both boxes unticked; the remembered lead and
    clock are the starting values the moment the user ticks, and the stored
    daily flag does not ride along - «هر روز» starts off too."""
    for kwargs in ({}, {"reminder_single_line": True}):
        editor = EventInputWidget(
            reminder_prefill=lambda: {"days_before": 1, "time": "09:05",
                                      REMINDER_DAILY_FIELD: True},
            **kwargs)
        qtbot.addWidget(editor)
        editor.show()
        editor.set_data("", RECURRENCE_NONE, False,
                        anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                        prefill_last_reminder=True)
        assert not editor.reminder_checkbox.isChecked()
        assert not editor.daily_checkbox.isChecked()
        assert editor.reminder() is None
        QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
        assert editor.reminder() == {"days_before": 1, "time": "09:05"}
        assert not editor.daily_checkbox.isChecked()
        editor.close()


def test_edit_flow_keeps_the_stored_daily_reminder(qtbot):
    """An edit shows the event's own stored shape, daily flag included -
    only the Add flow starts plain."""
    for kwargs in ({}, {"reminder_single_line": True}):
        editor = EventInputWidget(**kwargs)
        qtbot.addWidget(editor)
        editor.show()
        editor.set_data("متن", RECURRENCE_MONTHLY, False,
                        anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                        reminder={"days_before": 2, "time": "09:30",
                                  REMINDER_DAILY_FIELD: True})
        assert editor.reminder_checkbox.isChecked()
        assert editor.daily_checkbox.isChecked()
        assert editor.reminder() == {"days_before": 2, "time": "09:30",
                                     REMINDER_DAILY_FIELD: True}
        editor.close()


def test_edit_flow_shows_the_events_own_reminder_not_the_prefill(qtbot):
    editor = _make_editor(qtbot, prefill=lambda: {"days_before": 1, "time": "09:05"})
    editor.set_data("متن", RECURRENCE_NONE, False,
                    reminder={"days_before": 2, "time": "10:00"})
    assert editor.reminder() == {"days_before": 2, "time": "10:00"}


def test_editing_a_reminderless_event_stays_unchecked(qtbot):
    """``reminder=None`` says the event has none: an edit must not surprise a
    pre-checked reminder onto an event that never carried one."""
    editor = _make_editor(qtbot, prefill=lambda: {"days_before": 1, "time": "09:05"})
    editor.set_data("متن", RECURRENCE_NONE, False)
    assert editor.reminder() is None
    assert not editor.reminder_checkbox.isChecked()


def test_a_malformed_prefill_reads_as_no_reminder(qtbot):
    editor = _make_editor(qtbot, prefill=lambda: {"days_before": True, "time": "9:70"})
    editor.set_data("", RECURRENCE_NONE, False, prefill_last_reminder=True)
    assert editor.reminder() is None
    assert not editor.reminder_checkbox.isChecked()


def test_an_absent_provider_leaves_the_add_editor_unchecked(qtbot):
    editor = _make_editor(qtbot)
    editor.set_data("", RECURRENCE_NONE, False, prefill_last_reminder=True)
    assert editor.reminder() is None


def test_unchecked_reminder_gates_the_pickers_and_saves_none(qtbot):
    editor = _make_editor(qtbot, prefill=lambda: {"days_before": 1, "time": "09:05"})
    editor.set_data("", RECURRENCE_NONE, False, prefill_last_reminder=True)
    editor.reminder_checkbox.setChecked(False)
    assert editor.reminder() is None
    # The checkbox line is the reminder's only visible truth while it is
    # off: the summary pill hides (isHidden() reads the widget's own state)
    # and the pickers stay inside the sub-page, which is a hidden
    # non-current page of the stack - so the widgets answer through
    # isVisibleTo.
    assert editor._reminder_pill.isHidden()
    assert editor._reminder_scroll.isHidden()
    assert not editor.lead_picker.isVisibleTo(editor)
    assert not editor.time_field.isVisibleTo(editor)
    assert not editor.time_presets.isVisibleTo(editor)
    # The wide editor hides its three controls outright.
    wide = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(wide)
    wide.set_data("", RECURRENCE_NONE, False, prefill_last_reminder=True)
    wide.reminder_checkbox.setChecked(False)
    assert not wide.lead_picker.isVisibleTo(wide)
    assert not wide.time_field.isVisibleTo(wide)
    assert not wide.time_presets.isVisibleTo(wide)


# --- the pickers build the reminder ---------------------------------------------------


def test_the_pickers_build_a_zero_padded_canonical_reminder(qtbot):
    editor = _make_editor(qtbot)
    editor.set_data("", RECURRENCE_NONE, False)
    editor.reminder_checkbox.setChecked(True)
    editor.lead_picker.set_value(2)
    editor.time_field.set_time("09:05")
    assert editor.reminder() == {"days_before": 2, "time": "09:05"}


def test_the_time_field_holds_any_minute(qtbot):
    """Every minute 00-59 is reachable: the field parses 09:13 verbatim -
    the 5-minute grid the old minute combo offered is gone."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    reminder={"days_before": 0, "time": "09:13"})
    assert editor.time_field.time() == "09:13"
    editor.time_field.set_time("23:59")
    assert editor.reminder() == {"days_before": 0, "time": "23:59"}


# --- the keyboard-only focus ring (C1) ---------------------------------------------------


def test_a_chip_click_never_draws_the_ring(qtbot):
    """C1: a chip lands focus from the mouse click without the outline -
    only Tab/Backtab/shortcut focus arms it (the shared ring mixin's
    verdict), and the recipe's gated ``:focus`` clause is what paints it."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.refresh_styles()
    picker.show()
    QApplication.processEvents()
    chip = picker._chips[1]
    chip.clearFocus()
    QApplication.processEvents()
    QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    # Offscreen windows are never activated, so whether the click's focus
    # lands in place or waits for an activation, the verdict must stay
    # ringless either way - that is exactly what the paint reads.
    assert chip._keyboard_focused is False

    chip.clearFocus()
    QApplication.processEvents()
    chip.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert chip._keyboard_focused is True
    assert bool(chip.property("keyboardFocused")) is True
    # The recipe owns the ring: the gated clause rides the shared sheet.
    assert 'QPushButton[keyboardFocused="true"]:focus' in chip.styleSheet()


def test_the_time_field_ring_is_keyboard_only(qtbot):
    """A clock cell follows the same rule: keyboard focus shows the accent
    border, a mouse click leaves the resting border."""
    editor = _make_editor(qtbot)
    editor.show()
    QApplication.processEvents()
    edit = editor.time_field._hour_cell
    edit.clearFocus()
    QApplication.processEvents()
    edit.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert edit._keyboard_focused is True
    edit.clearFocus()
    QApplication.processEvents()
    edit.setFocus(Qt.FocusReason.MouseFocusReason)
    QApplication.processEvents()
    assert edit._keyboard_focused is False
    assert 'QLineEdit[keyboardFocused="true"]:focus' in edit.styleSheet()


# --- S3: a mouse press clears a stale keyboard ring -----------------------------------


def _wide_reminder_editor(qtbot):
    """The wide editor with its reminder panel up and the stepper open."""
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    editor.show()
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=20),
                    reminder={"days_before": 0, "time": "09:00"})
    editor.lead_picker.set_value(15)
    QApplication.processEvents()
    return editor


_RING_CONTROLS = {
    "hour cell": lambda e: e.time_field._hour_cell,
    "minute cell": lambda e: e.time_field._minute_cell,
    "stepper box": lambda e: e.lead_picker._value_edit,
    "stepper minus": lambda e: e.lead_picker._minus_button,
    "stepper plus": lambda e: e.lead_picker._plus_button,
    "lead chip": lambda e: e.lead_picker._chips[1],
    "time preset": lambda e: e.time_presets._chips[0],
    "dialog button": lambda e: e.cancel_button,
}


def _restore_ring_control(editor, name):
    """Undo whatever the click itself changed, so the ring is the only
    difference between the two renders."""
    if name in ("stepper box", "stepper minus", "stepper plus", "lead chip"):
        editor.lead_picker.set_value(15)
        QApplication.processEvents()


def _control_image(widget, dpr):
    """The control's own paint at ``dpr`` device px per logical px.

    A DPR-stamped pixmap reproduces the window's backing-store painting at
    that scale (the offscreen suite always runs at 1.0), and the ring is a
    border-color swap, so the top edge is the whole verdict."""
    widget.ensurePolished()
    pixmap = QPixmap(int(round(widget.width() * dpr)),
                     int(round(widget.height() * dpr)))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    widget.render(painter, QPoint(0, 0))
    painter.end()
    return pixmap.toImage()


def _top_edge(image):
    """The colours across the top border, middle half of the width.

    The border is 1 logical px, so at a fractional scale it lands on the
    first device row or two; the same control compared against itself at
    the same scale is exact whatever the antialiasing does."""
    rows = max(1, int(round(image.devicePixelRatio())))
    left = image.width() // 4
    right = image.width() - left
    return tuple(image.pixelColor(x, y).rgba()
                 for y in range(rows) for x in range(left, right))


@pytest.mark.parametrize("dpr", [1.25, 1.5])
@pytest.mark.parametrize("name", list(_RING_CONTROLS))
def test_a_click_onto_a_keyboard_focused_control_clears_the_ring(qtbot, name, dpr):
    """S3: a press that lands on a control already holding keyboard focus
    never re-enters ``focusInEvent``, so the ring stayed painted over a
    pointer-driven control - the stepper box, both clock cells, −/+, a
    chip, a preset and a dialog button. The press itself must clear the
    verdict; Tab still arms it, and the edge pixels say so at 125% and
    150% where the border is a fractional device width."""
    editor = _wide_reminder_editor(qtbot)
    control = _RING_CONTROLS[name](editor)
    assert control.isVisible()
    control.clearFocus()
    QApplication.processEvents()
    resting = _top_edge(_control_image(control, dpr))

    control.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert control.hasFocus()
    assert control._keyboard_focused is True
    armed = _top_edge(_control_image(control, dpr))
    assert armed != resting

    QTest.mouseClick(control, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert control.hasFocus()
    assert control._keyboard_focused is False
    assert bool(control.property("keyboardFocused")) is False
    _restore_ring_control(editor, name)
    clicked = _top_edge(_control_image(control, dpr))
    assert clicked == resting


# --- S5: every control carries a name a reader can announce -------------------------------

# The controls with no visible caption of their own: a text box and a combo
# read their VALUE to a screen reader, never their purpose, so the accessible
# name is the only thing that says what they are. One owner per control - the
# same wording the editor's captions carry (the stepper's box shows a bare
# number while «روز قبل» rides the row beside it).
_NAMED_CONTROLS = {
    "text box": (lambda e: e.text_edit, EVENT_TEXT_ACCESSIBLE_NAME),
    "recurrence": (lambda e: e.recurrence_combo, RECURRENCE_ACCESSIBLE_NAME),
    "year": (lambda e: e.year_input, YEAR_ACCESSIBLE_NAME),
    "month": (lambda e: e.month_combo, MONTH_ACCESSIBLE_NAME),
    "day": (lambda e: e.day_combo, DAY_ACCESSIBLE_NAME),
    "lead stepper": (lambda e: e.lead_picker._value_edit,
                     LEAD_BOX_ACCESSIBLE_NAME),
}

# What the tree walk meets that is not a control of its own lives in
# tests/accessible_names.py, shared with the reminder-card walk.
def test_the_five_unnamed_controls_carry_one_wording_owner():
    """S5: the wording is the contract - one constant per control, spelled
    the way the editor's own captions spell it."""
    assert (EVENT_TEXT_ACCESSIBLE_NAME, RECURRENCE_ACCESSIBLE_NAME,
            YEAR_ACCESSIBLE_NAME, MONTH_ACCESSIBLE_NAME,
            DAY_ACCESSIBLE_NAME) == ("متن رویداد", "تکرار", "سال", "ماه", "روز")


def test_the_stepper_box_is_named_by_its_purpose(qtbot):
    """G10: the box shows a bare number («۱۵») and its caption «روز قبل» rides
    the row beside it, so the purpose is the name a reader needs. The name
    used to appear only once `_refresh_stepper` ran (a value had landed), so a
    fresh editor's box answered nothing at all."""
    editor = EventInputWidget()
    qtbot.addWidget(editor)
    box = editor.lead_picker._value_edit
    assert box.accessibleName() == LEAD_BOX_ACCESSIBLE_NAME
    assert LEAD_BOX_ACCESSIBLE_NAME == "تعداد روز قبل از رویداد"
    # The name is the purpose; the digits stay the value the box holds.
    editor.lead_picker.set_value(15)
    assert box.text() == to_persian_digits("15")
    assert box.accessibleName() == LEAD_BOX_ACCESSIBLE_NAME


@pytest.mark.parametrize("wide", [True, False], ids=["wide", "compact"])
def test_every_editor_control_has_a_name_a_reader_can_announce(qtbot, wide):
    """S5: walking the tree of either editor shape, every control that takes
    focus answers a name - the five the audit found (the text box, the
    recurrence combo and the date row's year/month/day) and the reminder
    stepper's number box, through their constants; everything else through
    its caption or the name it already had. The names are the reader's layer
    only: no visible text moves."""
    editor = EventInputWidget(reminder_single_line=wide)
    qtbot.addWidget(editor)
    editor.show()
    QApplication.processEvents()
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=20)
    editor.set_data("...", RECURRENCE_NONE, False, anchor=anchor,
                    reminder={"days_before": 0, "time": "09:00"})
    editor.date_row.set_date(anchor)
    QApplication.processEvents()

    assert unnamed_controls(editor) == []
    for label, (control, name) in _NAMED_CONTROLS.items():
        assert control(editor).accessibleName() == name, label

    # Nothing the user reads moved: the placeholder, the combo's answer and
    # the date row's three fields still show what they showed.
    assert editor.text_edit.toPlainText() == "..."
    assert editor.text_edit.placeholder_text == "رویداد خود را وارد کنید"
    assert editor.recurrence_combo.currentText() == recurrence_label(
        RECURRENCE_NONE)
    assert editor.year_input.text() == to_persian_digits(anchor.year)
    assert editor.month_combo.currentText().endswith(
        APP_CONFIG.PERSIAN_MONTHS[anchor.month - 1])
    assert editor.day_combo.currentText() == to_persian_digits(anchor.day)


# --- S6: opening the page parks focus on a control it shows ------------------------------

def _compact_editor_with_reminder(qtbot, days_before=0):
    """A shown compact editor holding a live reminder (its pill visible)."""
    editor = EventInputWidget(reminder_single_line=False)
    qtbot.addWidget(editor)
    editor.show()
    QApplication.processEvents()
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=20)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=anchor,
                    reminder={"days_before": days_before, "time": "10:30"})
    editor.date_row.set_date(anchor)
    QApplication.processEvents()
    return editor


def test_reopening_the_page_parks_focus_on_a_visible_control(qtbot):
    """S6, the fuzz's g-focus-hidden row (7 scans): the page remembers the
    stepper's box as its focus child, «بازگشت» restores a same-day lead and
    closes the stepper with it, and the next open restored that box - a
    control inside the closed stepper, so the keyboard sat on nothing the
    user could see, and a typed digit changed a lead nobody was watching."""
    editor = _compact_editor_with_reminder(qtbot)  # «همان روز»
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    editor.lead_picker._custom_chip.click()
    QApplication.processEvents()
    box = editor.lead_picker._value_edit
    box.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert QApplication.focusWidget() is box

    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    QTest.mouseClick(editor.remove_after_finish_checkbox,
                     Qt.MouseButton.LeftButton)
    QApplication.processEvents()

    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    focused = QApplication.focusWidget()
    assert focused is not None, "the page switch left no focus owner at all"
    assert focused.isVisible(), "focus sat on a control the switch hid"
    assert focused is editor._reminder_page_focus


def test_the_page_opens_with_no_control_focused(qtbot):
    """The page opens on its own seat, not on the chip carrying the value: a
    control that already holds the focus is a control the first Tab skips, so
    the user's Tab walked on past the row they meant to enter."""
    editor = _compact_editor_with_reminder(qtbot)
    editor.lead_picker.set_value(14)
    QApplication.processEvents()
    editor._open_reminder_page()
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor._reminder_page_focus
    assert editor.lead_picker._value_edit.hasFocus() is False
    QTest.keyClick(editor._reminder_page_focus, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor.lead_picker._custom_chip
    assert editor.lead_picker._custom_chip.isChecked()


def test_a_pointer_opened_page_leaves_the_picker_to_the_first_tab(qtbot):
    """The same open by pointer: the click's own focus is gone with the home
    page, the seat holds nothing visible, and the first Tab enters the picker
    at the checked chip without arming a ring on the way."""
    editor = _compact_editor_with_reminder(qtbot)
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor._reminder_page_focus
    QTest.keyClick(editor._reminder_page_focus, Qt.Key.Key_Tab)
    QApplication.processEvents()
    target = QApplication.focusWidget()
    assert target is editor.lead_picker._chips[0]
    assert target.isVisible()
    assert target.property("keyboardFocused") is True


def test_a_click_on_a_lead_chip_keeps_the_keyboard_on_the_chip(qtbot):
    """A click has to leave the keyboard on the chip it picked. With the chips
    Tab-only the press landed on the page's scrolling host, so the next Tab
    walked out of the picker from there and arrived on «تأیید» - the row the
    user had just clicked was skipped."""
    editor = _compact_editor_with_reminder(qtbot)  # «همان روز»
    editor._open_reminder_page()
    QApplication.processEvents()
    chip = editor.lead_picker._chips[7]
    QTest.mouseClick(chip, Qt.MouseButton.LeftButton, pos=chip.rect().center())
    QApplication.processEvents()
    assert chip.isChecked()
    assert QApplication.focusWidget() is chip
    QTest.keyClick(chip, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor.time_field._hour_cell


def test_the_reminder_page_host_is_not_a_tab_stop(qtbot):
    """The scrolling page is a surface, not a control: as a Tab stop it took
    the click that landed on a chip and answered ↑/↓ by scrolling instead of
    walking the declared rows."""
    editor = _compact_editor_with_reminder(qtbot)
    editor._open_reminder_page()
    QApplication.processEvents()
    assert (editor._reminder_scroll.focusPolicy()
            == Qt.FocusPolicy.NoFocus)
    chip = editor.lead_picker._chips[7]
    chip.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    QTest.keyClick(chip, Qt.Key.Key_Down)
    QApplication.processEvents()
    # The closed stepper drops out, so the chip line's ↓ lands on the clock.
    assert QApplication.focusWidget() in (editor.time_field._hour_cell,
                                          editor.time_field._minute_cell)
    previous = editor._reminder_scroll.verticalScrollBar().value()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Up)
    QApplication.processEvents()
    assert QApplication.focusWidget() is not editor._reminder_scroll
    assert editor._reminder_scroll.verticalScrollBar().value() == previous


def test_enter_on_the_reminder_page_confirms_it(qtbot):
    """Enter on the sub-page is «تأیید»: the page had no keyboard way to
    commit, so a user who had picked a lead and a time had to find the button
    with the mouse or Tab to it."""
    editor = _compact_editor_with_reminder(qtbot)  # «همان روز»
    editor._open_reminder_page()
    QApplication.processEvents()
    editor.lead_picker.set_value(7)
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor._reminder_page_focus
    QTest.keyClick(editor._reminder_page_focus, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert editor.reminder()["days_before"] == 7


def test_return_on_the_focused_back_button_discards_the_page(qtbot):
    """Return on the focused «بازگشت» runs that button's own click, so it
    discards the page's picks instead of reaching the editor's confirm."""
    editor = _compact_editor_with_reminder(qtbot)  # «همان روز»
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    week = editor.lead_picker._chips[7]
    QTest.mouseClick(week, Qt.MouseButton.LeftButton,
                     pos=week.rect().center())
    QApplication.processEvents()
    assert editor.lead_picker.value() == 7
    cancel = editor.cancel_button
    assert cancel.text() == "بازگشت"
    cancel.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert QApplication.focusWidget() is cancel
    QTest.keyClick(cancel, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert editor.reminder()["days_before"] == 0
    assert editor.lead_picker.value() == 0


def test_held_return_on_a_lead_chip_never_confirms_the_page(qtbot):
    """A held Return on a chip activates it once: the repeat is consumed by
    the button, not passed to the editor as «تأیید»."""
    editor = _compact_editor_with_reminder(qtbot)  # «همان روز»
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    chip = editor.lead_picker._chips[1]  # «۱ روز»
    chip.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    QTest.keyClick(chip, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert chip.isChecked()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    repeated = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                         Qt.KeyboardModifier.NoModifier, "", True, 1)
    QApplication.sendEvent(chip, repeated)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    assert editor.lead_picker.value() == 1


def test_enter_on_a_lead_chip_picks_it_instead_of_confirming(qtbot):
    """The chip under the keyboard answers Enter itself: a button's one
    expected key must never fall through to the page's «تأیید»."""
    editor = _compact_editor_with_reminder(qtbot)  # «همان روز»
    editor._open_reminder_page()
    QApplication.processEvents()
    chip = editor.lead_picker._chips[1]  # «۱ روز»
    chip.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(chip, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert chip.isChecked()
    assert editor.lead_picker.value() == 1
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll


def test_arrow_focus_on_a_lead_chip_keeps_the_group_policies(qtbot):
    """Qt's native focus-in rewrites an exclusive group's focus policies; the
    arrow walk must leave the selected chip the row's Tab stop and restore
    the selection-derived policies after the move."""
    editor = _compact_editor_with_reminder(qtbot)  # «همان روز»
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    picker = editor.lead_picker
    selected, other = picker._chips[0], picker._chips[1]
    selected.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    QTest.keyClick(selected, Qt.Key.Key_Left)
    QApplication.processEvents()
    assert QApplication.focusWidget() is other
    assert selected.isChecked() and not other.isChecked()
    assert selected.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert other.focusPolicy() == Qt.FocusPolicy.ClickFocus
    assert picker._custom_chip.focusPolicy() == Qt.FocusPolicy.ClickFocus
    # Tab leaves the row at the clock and Shift+Tab comes back to the checked
    # chip, not to the arrow-focused unchecked one.
    QTest.keyClick(other, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor.time_field._hour_cell
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Backtab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is selected


def test_inline_lead_chip_arrow_focus_keeps_the_tab_stop(qtbot):
    """The wide editor's chips stay Tab-only: an arrow onto an unchecked chip
    must not turn it into the row's Tab stop or strip the checked chip."""
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    editor.show()
    QApplication.processEvents()
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=20)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=anchor,
                    reminder={"days_before": 0, "time": "10:30"})
    editor.date_row.set_date(anchor)
    QApplication.processEvents()
    picker = editor.lead_picker
    selected, other = picker._chips[0], picker._chips[1]
    selected.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    QTest.keyClick(selected, Qt.Key.Key_Left)
    QApplication.processEvents()
    assert QApplication.focusWidget() is other
    assert selected.focusPolicy() == Qt.FocusPolicy.TabFocus
    assert other.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert picker._custom_chip.focusPolicy() == Qt.FocusPolicy.NoFocus
    QTest.keyClick(other, Qt.Key.Key_Right)
    QApplication.processEvents()
    assert QApplication.focusWidget() is selected


def test_arrow_focus_lights_the_reminder_gate_ring(qtbot):
    """An arrow move onto the gate lights the ring it paints for itself.

    The gate is an ordinary captioned box now: one outline over the glyph and
    the caption, drawn by the widget, so the arrow walk and Tab light the same
    ring. An arrow move focuses with OtherFocusReason - a control that took
    the focus without arming its ring would read as unfocused, which is what
    this pins (Tab's reason alone is covered by the box's own suite)."""
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    editor.show()
    editor.reminder_checkbox.setChecked(True)
    QApplication.processEvents()
    editor.remove_after_finish_checkbox.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert editor.reminder_checkbox._keyboard_focused is False
    QTest.keyClick(editor.remove_after_finish_checkbox, Qt.Key.Key_Down)
    QApplication.processEvents()
    box = editor.reminder_checkbox
    assert QApplication.focusWidget() is box
    assert box._keyboard_focused is True
    ring = box._focus_ring_rect()
    for part in (box.icon_label, box.text_label):
        bounds = part.rect()
        bounds.moveTopLeft(part.mapTo(box, bounds.topLeft()))
        assert ring.contains(bounds), part.text()
    QTest.mouseClick(box, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert box._keyboard_focused is False


def test_closing_the_page_never_leaves_focus_on_a_hidden_control(qtbot):
    """The close side of the same invariant: the box holds the focus and
    the page hides under it (the dead-date gate closes the page the same
    way), so the keyboard must end on a control the home page shows."""
    editor = _compact_editor_with_reminder(qtbot, days_before=2)
    editor._open_reminder_page()
    QApplication.processEvents()
    box = editor.lead_picker._value_edit
    box.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert QApplication.focusWidget() is box

    editor._close_reminder_page()
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    focused = QApplication.focusWidget()
    assert focused is not None, "the close left no focus owner at all"
    assert focused.isVisible(), "focus sat on a control the close hid"


def test_the_time_field_selection_carries_the_theme_accent(qtbot):
    """C7: selected clock digits carry the theme's accent selection like
    every other input box - the platform highlight would read as a
    foreign control. Both cells ride the shared line-edit recipe's own
    clause, and a theme swap re-reads it."""
    editor = _make_editor(qtbot)
    hour = editor.time_field._hour_cell
    minute = editor.time_field._minute_cell
    dark = APP_CONFIG.get_current_palette()
    clause = (f"selection-background-color: {dark['ACCENT_COLOR']}"
              f"; selection-color: {palette_on_accent_text(dark)}")
    assert clause in hour.styleSheet()
    assert clause in minute.styleSheet()
    # «Match the others» is literal: the shared recipe spells the same pair.
    assert clause in line_edit_stylesheet(dark)

    APP_CONFIG.set_theme("catppuccin_latte")
    editor.update_styles()
    light = APP_CONFIG.get_current_palette()
    light_clause = (f"selection-background-color: {light['ACCENT_COLOR']}"
                    f"; selection-color: {palette_on_accent_text(light)}")
    assert light_clause in hour.styleSheet()
    assert light_clause in minute.styleSheet()


# --- the lead chip row (presets, «…» stepper) ------------------------------------------


def test_the_chip_captions_spell_the_presets(qtbot):
    """The row spells the preset leads through the shared wording owner in
    its short form, and «…» is the reveal chip - never a resting value. The
    custom chip spells days too («۲ روز»), never a week count: the row's one
    line is fitted on the widest days caption, and a week wording there
    would have to be swapped for days as soon as the lead left a multiple of
    seven."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    for days, caption in ((0, "همان روز"), (1, "۱ روز"), (7, "۱ هفته")):
        assert picker._chips[days].text() == reminder_lead_short_label(days)
        assert caption in picker._chips[days].text()
    assert tuple(picker._chips) == LEAD_PRESETS
    assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
    picker.set_value(2)
    assert picker._custom_chip.text() == lead_days_caption(2)
    assert "روز" in picker._custom_chip.text()
    picker.set_value(14)
    assert picker._custom_chip.text() == lead_days_caption(14)
    assert "هفته" not in picker._custom_chip.text()
    # The caption is punctuation, so the accessible name says what it is.
    picker.set_value(0)
    assert picker._custom_chip.accessibleName() == CUSTOM_CHIP_NAME


def test_the_chips_size_from_the_raster(qtbot):
    """Every chip is fixed at its caption's measured width (the same
    discipline the fitted combos followed) and one chip height."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    for chip in (*picker._chips.values(), picker._custom_chip):
        assert chip.minimumHeight() == chip.maximumHeight() \
            == LeadChipPicker.CHIP_HEIGHT_PX
        assert chip.minimumWidth() == chip.maximumWidth() > 0
        # A measured width cannot clip its own caption.
        assert chip.minimumWidth() > 2 * 10  # the padding alone


def test_the_stepper_steps_and_clamps_the_range(qtbot):
    """The −/+ buttons walk the box one day at a time and stop at the
    range's ends - the box carries Persian digits (the «روز قبل» label
    rides the row, not the box)."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.set_value(5)
    assert picker.value() == 5
    picker._minus_button.click()
    assert picker.value() == 4
    for _ in range(40):
        picker._plus_button.click()
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    # A4: the ceiling is a valid value, so its button stays live - a press
    # there is refused (the value holds) and the notice answers it.
    assert picker._plus_button.isEnabled()
    picker._plus_button.click()
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    assert picker._value_edit.text() == to_persian_digits("30")
    # The floor stops at «همان روز».
    for _ in range(40):
        picker._minus_button.click()
    assert picker.value() == 0
    assert not picker._minus_button.isEnabled()


def test_the_step_buttons_match_the_value_box_width(qtbot):
    """A3: the stepper is one metric row - the minus, the two-digit box and
    the plus all 24 wide, the buttons square at 24x24. The box's own width
    is the measured figure (two widest Persian digits plus padding and
    border), and the buttons take it as their one size rather than the
    chip recipe's 26."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.refresh_styles()
    QApplication.processEvents()
    assert LeadChipPicker.STEP_BUTTON_SIZE_PX == 24
    assert picker._value_edit.width() == 24
    for button in (picker._minus_button, picker._plus_button):
        assert button.width() == 24
        assert button.height() == 24


def test_the_step_buttons_carry_the_bundled_fa_glyphs(qtbot):
    """R9: the step buttons' captions are the app's own FontAwesome
    minus/plus glyphs (text characters read thin next to every other
    glyph the app paints), and their stylesheet rides the bundled FA
    family - the private-use code points fall back badly under the app
    font. Size, centering and hover are the chip recipe's, unchanged."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.refresh_styles()
    assert picker._minus_button.text() == APP_CONFIG.FAS.FA_MINUS
    assert picker._plus_button.text() == APP_CONFIG.FAS.FA_PLUS
    sheet = picker._minus_button.styleSheet()
    assert APP_CONFIG.FONT_AWESOME_FAMILY in sheet
    assert APP_CONFIG.FONT_FAMILY not in sheet
    assert picker._minus_button.width() == LeadChipPicker.STEP_BUTTON_SIZE_PX
    # The hover verdict is the recipe's own (no chip ever changes size).
    assert picker._plus_button.styleSheet() == sheet


def _ink_bbox(button):
    """The painted glyph's bounding box inside ``button``, in widget
    pixels: the button grabs twice, once with its caption made
    transparent, and the differing pixels are the ink."""
    sheet = button.styleSheet()
    inked = button.grab().toImage()
    button.setStyleSheet(sheet + " QPushButton { color: transparent; }")
    blank = button.grab().toImage()
    button.setStyleSheet(sheet)
    xs, ys = [], []
    for y in range(inked.height()):
        for x in range(inked.width()):
            if inked.pixel(x, y) != blank.pixel(x, y):
                xs.append(x)
                ys.append(y)
    assert xs, "the button painted no glyph"
    return min(xs), min(ys), max(xs), max(ys)


def test_the_step_button_glyphs_paint_whole_and_centred(qtbot):
    """S7's clip: the chip recipe's 10px side padding left ~4px of
    content box in the 26px step button, so both glyphs painted as
    slivers (the minus survived it as a dash, the plus lost its arms).
    The buttons ride the recipe with no side padding now: each glyph's
    ink spans its font's own advance, and both sit centred in the
    button's square."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.refresh_styles()
    QApplication.processEvents()
    minus = _ink_bbox(picker._minus_button)
    plus = _ink_bbox(picker._plus_button)
    minus_width = minus[2] - minus[0] + 1
    plus_width = plus[2] - plus[0] + 1
    advance = QFontMetrics(picker._plus_button.font()).horizontalAdvance(
        picker._plus_button.text())
    assert advance > 0
    # Whole, not clipped to a sliver: both clear 80% of the advance (the
    # pre-fix render was 4px against an 11px advance).
    assert minus_width >= 0.8 * advance
    assert plus_width >= 0.8 * advance
    assert plus_width >= minus_width
    # Centred in the button's own square: the ink's centre sits within a
    # pixel of the button's.
    width = picker._plus_button.width()
    height = picker._plus_button.height()
    for box in (minus, plus):
        assert abs((box[0] + box[2]) / 2 - (width - 1) / 2) <= 1
        assert abs((box[1] + box[3]) / 2 - (height - 1) / 2) <= 1


def test_a_preset_chip_highlights_only_on_its_exact_lead(qtbot):
    """S7 pins the preset rule: 7 lands on the «۱ هفته» chip, and any
    other value - 2, 14, 21 and 28 included - rides the «…» chip as its own
    spelled value with the stepper open. The week chip never takes
    another lead's digits."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    for days in LEAD_PRESETS:
        picker.set_value(days)
        assert picker._chips[days].isChecked()
        assert not any(picker._chips[other].isChecked()
                       for other in LEAD_PRESETS if other != days)
        assert not picker._stepper_open
        assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
    assert picker._chips[7].text() == reminder_lead_short_label(7)
    for days in (2, 3, 14, 21, 28, 30):
        picker.set_value(days)
        assert picker._custom_chip.isChecked()
        assert picker._custom_chip.text() == lead_days_caption(days)
        assert picker._stepper_open
        assert not any(picker._chips[other].isChecked()
                       for other in LEAD_PRESETS)
        # The «۱ هفته» chip keeps its own caption through it all.
        assert picker._chips[7].text() == reminder_lead_short_label(7)


def test_a_custom_chip_click_opens_the_stepper_holding_the_value(qtbot):
    """«…» opens the stepper below the visible chips, holding the current
    lead, and the pick reads as the user's own (the change fires)."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.set_value(1)
    seen = []
    picker.changed.connect(lambda: seen.append(picker.value()))
    picker._custom_chip.click()
    assert picker._stepper_open
    assert picker._stepper.isVisibleTo(picker)
    assert not picker._chips_host.isHidden()
    assert picker._value_edit.text() == to_persian_digits("1")
    assert seen == [1]


@pytest.mark.parametrize("single_line", [False, True])
def test_opening_the_stepper_keeps_the_lit_chip_on_the_lead(qtbot, single_line):
    """A7: the «…» click is a refinement of the current lead, not a new
    value - the lit chip must follow ``_days`` while the stepper is open,
    or a preset lead reads as if the punctuation had replaced it. At 0 and
    7 the preset chip stays lit; at the off-preset 3 the value chip is the
    honest one. Both editor shapes share the rule."""
    host = QWidget()
    editor = _editor_in_host(qtbot, host, reminder_single_line=single_line)
    host.activateWindow()
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=20),
                    reminder={"days_before": 0, "time": "09:00"})
    if not single_line:
        qtbot.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    picker = editor.lead_picker
    assert picker.value() == 0
    assert picker._chips[0].isChecked()
    assert not picker._custom_chip.isChecked()
    # At a preset lead the stepper opens BENEATH a still-lit preset chip.
    qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker.value() == 0
    assert picker._stepper_open
    assert picker._chips[0].isChecked()
    assert not picker._custom_chip.isChecked()
    assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
    # Three real steps land on the off-preset 3: the value chip carries it.
    for _ in range(3):
        qtbot.mouseClick(picker._plus_button, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
    assert picker.value() == 3
    assert picker._custom_chip.isChecked()
    assert picker._custom_chip.text() == lead_days_caption(3)
    assert not any(chip.isChecked() for chip in picker._chips.values())
    # A preset pick closes the stepper and takes the check back.
    qtbot.mouseClick(picker._chips[7], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker.value() == 7
    assert not picker._stepper_open
    assert picker._chips[7].isChecked()
    assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
    # Re-opening «…» at 7 refines the week without stealing its check.
    qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker._stepper_open
    assert picker.value() == 7
    assert picker._chips[7].isChecked()
    assert not picker._custom_chip.isChecked()
    # Open, pick a preset, open again: the second opening follows the new
    # preset (1) too, never the punctuation.
    qtbot.mouseClick(picker._chips[1], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker.value() == 1
    assert not picker._stepper_open
    qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker._stepper_open
    assert picker._chips[1].isChecked()
    assert not picker._custom_chip.isChecked()


@pytest.mark.parametrize("single_line", [False, True])
def test_the_lit_chip_follows_a_typed_preset_under_an_open_stepper(
        qtbot, single_line):
    """S1: the lead can move under an OPEN stepper - typing «۱۴» then «۰»
    walks it from an off-preset value back onto a preset - and a «…» click
    must still light the chip ``_days`` names, never the punctuation it was
    clicked on. The click re-opens nothing and closes nothing."""
    host = QWidget()
    editor = _editor_in_host(qtbot, host, reminder_single_line=single_line)
    host.activateWindow()
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=20),
                    reminder={"days_before": 0, "time": "09:00"})
    if not single_line:
        qtbot.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    picker = editor.lead_picker
    box = picker._value_edit

    def type_lead(text):
        qtbot.mouseClick(box, Qt.MouseButton.LeftButton)
        box.selectAll()
        QTest.keyClicks(box, text)
        QTest.keyClick(box, Qt.Key.Key_Return)
        QApplication.processEvents()

    qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker._stepper_open
    assert picker._chips[0].isChecked()
    type_lead("14")
    assert picker.value() == 14
    assert picker._custom_chip.isChecked()
    assert picker._custom_chip.text() == lead_days_caption(14)
    type_lead("0")
    assert picker.value() == 0
    assert picker._chips[0].isChecked()
    assert not picker._custom_chip.isChecked()
    assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
    qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker._stepper_open
    assert picker.value() == 0
    assert picker._chips[0].isChecked()
    assert not picker._custom_chip.isChecked()
    assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
    if single_line:
        # The click refines the lead; it must not take the cursor out of
        # the box the user is typing in. (The compact card's press hands
        # the focus to its scrolled sub-page first - a separate path.)
        assert QApplication.focusWidget() is box
    for days in (1, 7):
        type_lead(str(days))
        assert picker.value() == days
        qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert picker._stepper_open
        assert picker._chips[days].isChecked()
        assert not picker._custom_chip.isChecked()


@pytest.mark.parametrize("single_line", [False, True])
def test_a_preset_pick_lands_over_the_boxes_uncommitted_digits(
        qtbot, single_line):
    """S1: a chip click is the later intent, so it must land - never be
    undone by the value box's own focus-out.

    The open stepper's box holds the focus while the user types, and the
    pick closes the stepper, which hides the box: its focus-out commits
    whatever digits it shows. A pick that did not first write the picked
    lead into the box was therefore committed away - the box's stale
    digits came back as the value and the click read as a no-op. Both
    editor shapes hide the box the same way."""
    host = QWidget()
    editor = _editor_in_host(qtbot, host, reminder_single_line=single_line)
    host.activateWindow()
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=20),
                    reminder={"days_before": 7, "time": "09:00"})
    if not single_line:
        qtbot.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    picker = editor.lead_picker
    box = picker._value_edit
    qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker._stepper_open
    assert picker._chips[7].isChecked()
    # The open itself is a refinement (its own change); the pick below is
    # what this test counts.
    seen = []
    picker.changed.connect(lambda: seen.append(picker.value()))
    # A draft in the box - typed, not committed: the held lead is still 7.
    qtbot.mouseClick(box, Qt.MouseButton.LeftButton)
    box.selectAll()
    QTest.keyClicks(box, "0")
    QApplication.processEvents()
    assert QApplication.focusWidget() is box
    assert picker.value() == 7
    assert picker._chips[7].isChecked()
    # The pick is the later intent: it closes the stepper, hides the box
    # and takes the lead - the draft must not come back through the
    # focus-out commit.
    qtbot.mouseClick(picker._chips[1], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert not picker._stepper_open
    assert picker.value() == 1
    # The pick has the last word on the value. (The compact card's
    # scrolled sub-page hands the press's focus to the scroll area before
    # the chip's own handler runs, so the draft is committed once on the
    # way there - the pick still lands last.)
    assert seen[-1] == 1
    assert picker._chips[1].isChecked()
    assert not picker._chips[7].isChecked()
    assert not picker._custom_chip.isChecked()
    assert box.text() == to_persian_digits("1")
    # Re-opening reads the picked lead, not the draft it replaced.
    seen.clear()
    qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker._stepper_open
    assert picker.value() == 1
    assert picker._chips[1].isChecked()
    if single_line:
        # The already-lit chip is the return too: it closes the row, and a
        # fresh draft in the box must not survive that close. (The compact
        # card's press hands focus away before the chip's handler, so the
        # draft commits there first - see the note above.)
        seen.clear()
        qtbot.mouseClick(box, Qt.MouseButton.LeftButton)
        box.selectAll()
        QTest.keyClicks(box, "9")
        QApplication.processEvents()
        assert picker.value() == 1
        qtbot.mouseClick(picker._chips[1], Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert not picker._stepper_open
        assert picker.value() == 1
        # The close may re-emit the unchanged return, never another value.
        assert set(seen) <= {1}
        assert picker._chips[1].isChecked()
        assert box.text() == to_persian_digits("1")


def test_a_stored_off_preset_lead_opens_the_stepper(qtbot):
    """A stored lead 5 is not a preset: the «…» chip becomes the value
    chip («۵ روز») with the stepper open below the visible chips -
    editing never silently reshapes a lead - and a preset lead lands
    back on its chip."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    reminder={"days_before": 5, "time": "08:00"})
    picker = editor.lead_picker
    assert picker.value() == 5
    assert picker._value_edit.text() == to_persian_digits("5")
    assert picker._stepper_open
    assert picker._custom_chip.isChecked()
    assert picker._custom_chip.text() == lead_days_caption(5)
    assert not picker._chips_host.isHidden()
    assert editor.reminder() == {"days_before": 5, "time": "08:00"}
    # A preset lead lands on its chip and the stepper closes; the «…»
    # chip reads «…» again.
    editor.set_data("متن", RECURRENCE_NONE, False,
                    reminder={"days_before": 7, "time": "08:00"})
    assert picker._chips[7].isChecked()
    assert not picker._stepper_open
    assert picker._stepper.isHidden()
    assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
    assert not picker._custom_chip.isChecked()


def test_the_cap_hides_spent_chips_and_keeps_the_held_one(qtbot):
    """A lead above the firable ceiling cannot fire, so its chip hides
    outright - a dimmed row invites a pick that arms nothing - while the
    chip the picker holds refuses the hide: the stored value stays
    readable."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.set_value(1)
    picker.set_lead_cap(2)
    assert not picker._chips[0].isHidden()
    assert not picker._chips[1].isHidden()
    assert picker._chips[7].isHidden()
    # The held one survives a cap beneath it.
    picker.set_lead_cap(0)
    assert not picker._chips[1].isHidden()
    assert not picker._chips[0].isHidden()
    assert picker._chips[7].isHidden()
    # Nothing firable at all: the held chip is the only one left.
    picker.set_lead_cap(None)
    assert not picker._chips[1].isHidden()
    assert all(picker._chips[days].isHidden()
               for days in (0, 7))


def test_the_stepper_clamps_to_the_cap_and_holds_stored_above_it(qtbot):
    """Upward steps stop at the ceiling, but a held lead above the cap
    steps down honestly one day at a time instead of snapping to it."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.set_value(5)
    picker.set_lead_cap(2)
    picker._plus_button.click()
    assert picker.value() == 5
    assert not picker._plus_button.isEnabled()
    picker._minus_button.click()
    assert picker.value() == 4
    picker._minus_button.click()
    picker._minus_button.click()
    assert picker.value() == 2
    picker._minus_button.click()
    assert picker.value() == 1


def _host_picker(qtbot, picker, width):
    """Show ``picker`` at ``width`` inside a fixed-size host - the way the
    editor's sub-page dictates the picker's width. A bare top-level picker
    would size itself from its own hint and never see a narrow width.

    pytest-qt tracks its widgets weakly, so the host is pinned on the
    picker itself: a top-level wrapper held only inside this helper dies
    at return and takes the picker's whole C++ tree with it. The host is
    still returned, for tests that re-size it."""
    host = QWidget()
    host.setFixedSize(width, LeadChipPicker.CHIP_HEIGHT_PX)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(picker)
    picker._pinned_host = host
    qtbot.addWidget(host)
    host.show()
    QApplication.processEvents()
    return host


def test_a_narrow_row_shaves_the_chip_padding_not_the_chips(qtbot):
    """K3: width never drops a preset chip. A row narrower than its design
    padding allows keeps every chip on its one line and gives its air
    instead - evenly, since every chip measures through the same figure -
    and a widened picker restores the design padding at once."""
    picker = LeadChipPicker()
    design = picker._row_width(list(LEAD_PRESETS), True, _CHIP_PADDING_PX)
    narrow = design - 12
    host = _host_picker(qtbot, picker, narrow)
    assert all(not picker._chips[days].isHidden() for days in LEAD_PRESETS)
    assert not picker._custom_chip.isHidden()
    assert picker._chip_padding < _CHIP_PADDING_PX
    assert picker._row_width(list(LEAD_PRESETS), True,
                             picker._chip_padding) <= narrow
    # Every chip still measures its own caption at the shaved padding -
    # the stylesheet paints the same figure, so no caption clips.
    for days in LEAD_PRESETS:
        assert picker._chips[days].minimumWidth() == chip_width_for_caption(
            picker._chips[days].text(), picker._chip_padding)
    # Widening restores the design padding: the fit re-derives from scratch.
    host.setFixedSize(design + 20, LeadChipPicker.CHIP_HEIGHT_PX)
    QApplication.processEvents()
    assert picker._chip_padding == _CHIP_PADDING_PX
    assert all(not picker._chips[days].isHidden() for days in LEAD_PRESETS)


def test_the_row_fit_holds_across_every_value(qtbot):
    """The fit measures the widest caption the custom chip can spell, not
    the one on show: stepping 2..30 on a fitted row never moves the padding
    or re-measures the chips' air, so nothing resizes under the cursor."""
    picker = LeadChipPicker()
    design = picker._row_width(list(LEAD_PRESETS), True, _CHIP_PADDING_PX)
    _host_picker(qtbot, picker, design - 12)
    settled = picker._chip_padding
    assert settled < _CHIP_PADDING_PX
    for days in range(2, REMINDER_MAX_DAYS_BEFORE + 1):
        picker.set_value(days)
        assert picker._chip_padding == settled, days
        if days in LEAD_PRESETS:
            assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
            continue
        assert picker._custom_chip.minimumWidth() == \
            picker._widest_value_chip_width(), days
        assert picker._custom_chip.text() == lead_days_caption(days)


def test_an_absurdly_narrow_row_still_lists_every_chip(qtbot):
    """The fit bottoms out at zero padding and stops there: the row may
    overflow a host narrower than its bare captions, but no chip is ever
    dropped for width - «همان روز», «۱ روز», «۱ هفته» and the value chip
    stay listed."""
    picker = LeadChipPicker()
    picker.set_value(2)
    _host_picker(qtbot, picker, 60)
    assert picker._chip_padding == 0
    assert all(not picker._chips[days].isHidden() for days in LEAD_PRESETS)
    assert not picker._custom_chip.isHidden()


def test_the_custom_chip_appears_only_when_leads_are_uncovered(qtbot):
    """«…» stands for the leads the presets do not cover: with the full
    0-30 range firable it is needed, with a cap whose every lead is
    preset-covered it is not, and a held off-preset lead needs it on any
    day."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    assert not picker._custom_chip.isHidden()
    picker.set_lead_cap(1)
    assert picker._custom_chip.isHidden()
    picker.set_lead_cap(2)
    assert not picker._custom_chip.isHidden()
    picker.set_lead_cap(3)
    assert not picker._custom_chip.isHidden()
    # A held off-preset lead needs the chip even when nothing else fires:
    # set_value(5) puts the value chip on as the held chip.
    picker.set_value(5)
    picker.set_lead_cap(0)
    assert not picker._custom_chip.isHidden()


def _make_panel(qtbot, wide=False):
    panel = ReminderPanel(wide)
    qtbot.addWidget(panel)
    return panel


def test_a_preset_pick_returns_from_the_stepper(qtbot):
    """R10 removes the «پیشنهادها» return: picking any preset chip is the
    return - the stepper hides and the picked chip carries the
    selection. Both picks are user acts, so each fires the change even
    when the value comes back unchanged."""
    panel = _make_panel(qtbot)
    picker = panel.lead_picker
    picker.set_value(2)  # off-preset: the value chip, stepper open
    assert picker._stepper_open
    seen = []
    picker.changed.connect(lambda: seen.append(picker.value()))
    picker._chips[1].click()
    assert not picker._stepper_open
    assert picker._chips[1].isChecked()
    assert picker._stepper.isHidden()
    assert seen == [1]
    # A value the presets do not cover rides the value chip with the
    # stepper still open.
    picker._custom_chip.click()
    picker._plus_button.click()
    assert picker.value() == 2
    assert picker._stepper_open
    assert picker._custom_chip.isChecked()
    assert picker._custom_chip.text() == lead_days_caption(2)
    assert picker._value_edit.text() == to_persian_digits("2")


def test_a_step_onto_a_preset_syncs_the_chips_keeps_the_row(qtbot):
    """A step that lands on a value the presets cover mirrors it onto the
    chip row (the matching preset chip takes the check) while the
    stepper stays open - a step is a refinement, only a chip pick hides
    the row - and the step fires the change."""
    panel = _make_panel(qtbot)
    picker = panel.lead_picker
    picker.set_value(1)
    seen = []
    picker.changed.connect(lambda: seen.append(picker.value()))
    picker._custom_chip.click()
    seen.clear()
    picker._plus_button.click()
    assert picker.value() == 2
    assert seen == [2]
    assert picker._stepper_open
    assert picker._custom_chip.isChecked()
    assert picker._custom_chip.text() == lead_days_caption(2)
    assert not any(picker._chips[days].isChecked() for days in LEAD_PRESETS)
    # Stepping back onto a preset keeps the row open and re-checks «۱ روز».
    picker._minus_button.click()
    assert picker.value() == 1
    assert picker._stepper_open
    assert picker._chips[1].isChecked()
    assert not picker._custom_chip.isChecked()
    assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
    assert seen == [2, 1]
    # The user's return - picking a different preset chip - hides the row.
    picker._plus_button.click()
    picker._chips[7].click()
    assert not picker._stepper_open
    assert picker.value() == 7
    assert seen == [2, 1, 2, 7]


# --- C8: the stepper's hold, digits box, wheel and limit line ------------


def test_a_step_button_press_holds_and_repeats(qtbot):
    """A mouse press starts the hold: the first step lands on the press,
    the ramp timer carries the repeats, and a release stops it without a
    final step - the press owns the first step, the ramp the rest."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    QTest.mousePress(picker._plus_button, Qt.MouseButton.LeftButton)
    assert picker.value() == 3
    assert picker._hold_timer.isActive()
    assert picker._hold_timer.interval() == STEPPER_HOLD_DELAY_MS
    QTest.mouseRelease(picker._plus_button, Qt.MouseButton.LeftButton)
    assert not picker._hold_timer.isActive()
    assert picker.value() == 3


def test_the_keyboard_holds_a_step_button_with_space(qtbot):
    """Space holds a step button like the mouse: press starts the ramp,
    release stops it - one step per round trip, no stock clicked on top."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    QTest.keyPress(picker._plus_button, Qt.Key.Key_Space)
    assert picker.value() == 3
    assert picker._hold_timer.isActive()
    QTest.keyRelease(picker._plus_button, Qt.Key.Key_Space)
    assert not picker._hold_timer.isActive()
    assert picker.value() == 3


def test_a_hold_ends_when_its_button_leaves_focus_or_hides(qtbot):
    """A hold whose release will never arrive (focus moved away, or the
    picker hidden mid-hold) stops the ramp instead of repeating forever."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    button = picker._plus_button
    button.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    assert picker.value() == 3
    assert button.isDown()
    assert picker._hold_timer.isActive()

    picker._value_edit.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert not button.isDown()
    assert not picker._hold_timer.isActive()
    assert picker.value() == 3
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)

    button.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    assert picker.value() == 4
    assert button.isDown()
    assert picker._hold_timer.isActive()
    picker.hide()
    QApplication.processEvents()
    assert not button.isDown()
    assert not picker._hold_timer.isActive()
    assert picker.value() == 4
    picker.show()
    QApplication.processEvents()
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)


def test_the_hold_ramp_accelerates_and_holds_the_last_interval(qtbot):
    """The repeats ride a ramp: the first waits the press delay, the later
    ones walk the intervals to the floor and stay there."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.set_value(0)
    picker._custom_chip.click()
    picker._start_hold(1, picker._plus_button)
    assert picker._hold_timer.interval() == STEPPER_HOLD_DELAY_MS
    for expected in STEPPER_REPEAT_INTERVALS_MS:
        picker._fire_hold()
        assert picker._hold_timer.interval() == expected
    picker._fire_hold()
    assert picker._hold_timer.interval() == STEPPER_REPEAT_INTERVALS_MS[-1]
    picker._stop_hold()


def test_a_hold_at_a_bound_stops_the_ramp(qtbot):
    """A hold that runs into a range end stops: a step that no longer
    moves the value has nothing left to repeat. The ceiling's button stays
    live (A4 - a press there is refused and named), so the stop rides the
    no-change verdict; the floor's button disables itself."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.set_value(REMINDER_MAX_DAYS_BEFORE)
    picker._start_hold(1, picker._plus_button)
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    assert picker._plus_button.isEnabled()
    picker._fire_hold()
    assert not picker._hold_timer.isActive()
    picker.set_value(0)
    picker._start_hold(-1, picker._minus_button)
    assert picker.value() == 0
    assert not picker._minus_button.isEnabled()
    picker._fire_hold()
    assert not picker._hold_timer.isActive()


def test_the_hold_ramp_reaches_30_from_2_in_about_two_seconds():
    """The ramp is sized against the spec: the press lands the first step
    and the repeats carry the remaining 27 in ~1.9 s - slow enough to
    steer at the start, fast enough to travel."""
    repeats = REMINDER_MAX_DAYS_BEFORE - 2
    schedule = (STEPPER_HOLD_DELAY_MS
                + sum(STEPPER_REPEAT_INTERVALS_MS[:repeats])
                + STEPPER_REPEAT_INTERVALS_MS[-1]
                * max(0, repeats - len(STEPPER_REPEAT_INTERVALS_MS)))
    assert 1500 <= schedule <= 2000


def test_a_click_selects_the_box_digits(qtbot):
    """Clicking the box selects all its digits, so the first typed digit
    replaces the value - the click-type-Enter contract."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    edit = picker._value_edit
    QTest.mouseClick(edit, Qt.MouseButton.LeftButton)
    assert edit.hasFocus()
    assert edit.selectedText() == edit.text()


def test_the_box_commits_typed_digits_on_enter(qtbot):
    """Type 30, Enter: the typed digits land (the change fires) and the
    box reads the value's Persian digits."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    seen = []
    picker.changed.connect(lambda: seen.append(picker.value()))
    edit = picker._value_edit
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "30")
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert picker.value() == 30
    assert edit.text() == to_persian_digits("30")
    assert seen == [30]


def test_a_typed_lead_above_the_ceiling_clamps_live_with_the_limit_message(qtbot):
    """R10's warning is the ceiling's own wording, hosted by the editor's
    summary line since S7: the live clamp shows the ceiling's digits the
    moment they are typed (an out-of-range number never stands), the
    box's border swaps for the warning red through the limitHit property,
    the picker names the ceiling, and Enter then commits the clamped
    value."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    seen = []
    picker.changed.connect(lambda: seen.append(picker.value()))
    edit = picker._value_edit
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "99")
    assert edit.text() == to_persian_digits("30")
    assert picker.limit_message() == lead_limit_message(
        REMINDER_MAX_DAYS_BEFORE)
    assert edit.property("limitHit") is True
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    assert seen == [REMINDER_MAX_DAYS_BEFORE]


def test_the_ceiling_notice_waits_for_a_refused_attempt(qtbot):
    """A4: the notice names a refused attempt, never a valid value. The
    engine's own 30 is a real lead - typing exactly 30 reads it without a
    word or a red border. A typed value ABOVE the ceiling (31, 99) or a
    «+» pressed while the value already sits at it is the attempt the
    notice answers; a value back under the ceiling releases it, and a
    clean step up to the ceiling does not resurrect an older refusal."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(0)
    picker._custom_chip.click()
    edit = picker._value_edit
    edit.setFocus()
    # Exactly at the limit: a valid value, silently accepted.
    edit.selectAll()
    QTest.keyClicks(edit, "30")
    assert edit.text() == to_persian_digits("30")
    assert picker.limit_message() is None
    assert edit.property("limitHit") is False
    # One above: the live clamp shows 30 and names the ceiling.
    edit.selectAll()
    QTest.keyClicks(edit, "31")
    assert edit.text() == to_persian_digits("30")
    assert picker.limit_message() == lead_limit_message(
        REMINDER_MAX_DAYS_BEFORE)
    assert edit.property("limitHit") is True
    # One below releases it.
    edit.selectAll()
    QTest.keyClicks(edit, "29")
    assert picker.limit_message() is None
    assert edit.property("limitHit") is False
    # 99 clamps like 31, and the commit keeps the clamped value.
    edit.selectAll()
    QTest.keyClicks(edit, "99")
    assert edit.text() == to_persian_digits("30")
    assert picker.limit_message() == lead_limit_message(
        REMINDER_MAX_DAYS_BEFORE)
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    # A «+» at the ceiling is that same refused attempt.
    assert picker._plus_button.isEnabled()
    picker._plus_button.click()
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    assert picker.limit_message() == lead_limit_message(
        REMINDER_MAX_DAYS_BEFORE)
    assert edit.property("limitHit") is True
    # Stepping back below the ceiling releases the verdict, and a step
    # back up to the valid ceiling leaves it released.
    picker._minus_button.click()
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE - 1
    assert picker.limit_message() is None
    assert edit.property("limitHit") is False
    picker._plus_button.click()
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    assert picker.limit_message() is None


def test_the_resting_box_enter_is_a_no_op(qtbot):
    """Enter on the resting box (the text is the held value's digits)
    changes nothing and no ceiling notice is named: re-clamping a
    stored-above-cap value the user never touched would move it behind
    their back."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    seen = []
    picker.changed.connect(lambda: seen.append(picker.value()))
    edit = picker._value_edit
    edit.setFocus()
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert picker.value() == 2
    assert seen == []
    assert edit.text() == to_persian_digits("2")
    assert picker.limit_message() is None


def test_a_focus_out_commits_the_box_digits(qtbot):
    """R10 inverts the torn rule: the live clamp already kept the shown
    digits in range, so focus leaving commits them - no revert, no torn
    state. An emptied box has nothing to commit: focus-out restores the
    held value's digits instead."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    seen = []
    picker.changed.connect(lambda: seen.append(picker.value()))
    edit = picker._value_edit
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "12")
    edit.clearFocus()
    QApplication.processEvents()
    assert edit.text() == to_persian_digits("12")
    assert picker.value() == 12
    assert seen == [12]
    # An emptied box: focus-out restores the held value's digits.
    edit.setFocus()
    edit.selectAll()
    edit.setText("")
    edit.clearFocus()
    QApplication.processEvents()
    assert edit.text() == to_persian_digits("12")
    assert picker.value() == 12
    assert seen == [12]


def test_the_live_clamp_holds_the_value_until_enter(qtbot):
    """The clamp is display-deep until a commit: typing 45 reads «۳۰» at
    once (an out-of-range number never stands) while the value stays the
    held 2 - the digits land on Enter, the way the click-type-Enter
    contract promised. Latin digits normalize to Persian per keystroke."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    seen = []
    picker.changed.connect(lambda: seen.append(picker.value()))
    edit = picker._value_edit
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "45")
    assert edit.text() == to_persian_digits("30")
    assert picker.value() == 2
    assert seen == []
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    assert seen == [REMINDER_MAX_DAYS_BEFORE]


def test_the_limit_message_names_a_sub_cap_ceiling_after_a_refused_step(qtbot):
    """A ceiling below the engine's own range says so in days («تا رویداد
    فقط ۵ روز مانده است.») once the user has tried to go past it: a
    refused «+» at the ceiling is that attempt. Reaching 5 itself is a
    valid pick and reads silently, and a step back to 4 releases the
    verdict with its red border."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_lead_cap(5)
    picker.set_value(2)
    picker._custom_chip.click()
    assert picker.limit_message() is None
    for _ in range(3):
        picker._plus_button.click()
    assert picker.value() == 5
    assert picker.limit_message() is None
    assert picker._value_edit.property("limitHit") is False
    # «+» at the ceiling is refused and re-words the picker.
    picker._plus_button.click()
    assert picker.value() == 5
    assert picker.limit_message() == lead_limit_message(5)
    assert picker._value_edit.property("limitHit") is True
    picker._minus_button.click()
    assert picker.value() == 4
    assert picker.limit_message() is None
    assert picker._value_edit.property("limitHit") is False


def test_the_stepper_row_carries_no_limit_line_of_its_own(qtbot):
    """S7 removes the reserved limit row: the stepper is one row (the
    minus, the box, «روز قبل», the plus) and the ceiling's wording rides
    the editor's summary line instead, so the notice re-words it without
    growing the card - the picker's height is the same figure before the
    refused attempt and after it."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(REMINDER_MAX_DAYS_BEFORE - 1)
    picker._custom_chip.click()
    QApplication.processEvents()
    below_height = picker.sizeHint().height()
    below_stepper = picker._stepper.sizeHint()
    assert picker.limit_message() is None
    picker._plus_button.click()
    QApplication.processEvents()
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    # At the ceiling, still a valid pick: no notice yet.
    assert picker.limit_message() is None
    # The refused step names it.
    picker._plus_button.click()
    QApplication.processEvents()
    assert picker.limit_message() == lead_limit_message(
        REMINDER_MAX_DAYS_BEFORE)
    # No row appears for the notice: the picker's height is the same
    # figure at the ceiling and below it, and the stepper's is untouched.
    assert picker.sizeHint().height() == below_height
    assert picker._stepper.sizeHint() == below_stepper
    # The only label the stepper holds is the row's own word.
    assert [label.text() for label in picker._stepper.findChildren(QLabel)] \
        == ["روز قبل"]


def test_the_ceiling_notice_speaks_on_the_summary_line_in_the_warning_tone(
        qtbot, monkeypatch):
    """S7 moves the ceiling's notice onto the summary line: no dedicated
    row, the same warning red the past-time verdict carries, and the
    fire wording returns the moment the refusal is released. A4: the
    notice rides a REFUSED attempt - picking the ceiling itself keeps the
    fire wording, a «+» at the ceiling speaks it. A live clamp re-words
    the line mid-typing (the one move no ``changed`` carries), and
    closing the stepper on a preset silences it - a preset chip was
    vetted by the same cap, so its fire date is the one to read."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 10, 0),
                         today=today)
    editor = _make_editor(qtbot)
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    # The event is two days out, so leads 0..2 can still fire (the cap
    # is the fire DATE's verdict), lead 2 sits at the ceiling, and the
    # 12:00 clock is ahead of the frozen 10:00 so the fire wording is live.
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=today + jdatetime.timedelta(days=2),
                    reminder={"days_before": 0, "time": "12:00"})
    editor._open_reminder_page()
    QApplication.processEvents()
    picker = editor.lead_picker
    fire_wording = editor.reminder_hint_label.text()
    assert fire_wording
    palette = APP_CONFIG.get_current_palette()
    # «…» opens the stepper on the held value; stepping up to the
    # ceiling is a valid pick, so the line keeps the fire wording.
    picker._custom_chip.click()
    picker._plus_button.click()
    picker._plus_button.click()
    QApplication.processEvents()
    assert picker.value() == 2
    assert picker.limit_message() is None
    # The lead moved the fire date, so the wording is that of lead 2 -
    # never the ceiling's.
    assert editor.reminder_hint_label.text() != lead_limit_message(2)
    assert palette["TEXT_COLOR"] in editor.reminder_hint_label.styleSheet()
    # A «+» at the ceiling is the refused attempt: the line re-words in
    # the warning red on both stack pages.
    picker._plus_button.click()
    QApplication.processEvents()
    assert picker.value() == 2
    assert picker.limit_message() == lead_limit_message(2)
    assert editor.reminder_hint_label.text() == lead_limit_message(2)
    assert editor._subpage_summary_label.text() == lead_limit_message(2)
    assert error_color(palette) in editor.reminder_hint_label.styleSheet()
    # Typing is the one move with no other signal behind it: the live
    # clamp fires the verdict's flip, so the line re-words before the
    # commit. The typed «۹» clamps to the ceiling's «۲» without landing.
    edit = picker._value_edit
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "9")
    assert edit.text() == to_persian_digits("2")
    assert picker.value() == 2
    assert editor.reminder_hint_label.text() == lead_limit_message(2)
    # A step back below the ceiling returns the fire wording and tone.
    picker._minus_button.click()
    QApplication.processEvents()
    assert picker.value() == 1
    assert editor.reminder_hint_label.text() != lead_limit_message(2)
    assert palette["TEXT_COLOR"] in editor.reminder_hint_label.styleSheet()
    # Closing the stepper on the same-value preset silences the notice:
    # the preset chip was vetted by the same cap.
    _chip_for(editor, 1).click()
    QApplication.processEvents()
    assert not picker._stepper_open
    assert picker.limit_message() is None
    assert editor.reminder_hint_label.text() != lead_limit_message(2)


def test_the_wide_editor_summary_carries_only_a_refused_attempt(qtbot,
                                                               monkeypatch):
    """A4 applies to both editor shapes: the wide (manager) editor's own
    summary line hosts the ceiling wording only after the attempt is
    refused, and the fire wording is back once the value drops below the
    ceiling."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 10, 0),
                         today=today)
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=today + jdatetime.timedelta(days=2),
                    reminder={"days_before": 0, "time": "12:00"})
    picker = editor.lead_picker
    fire_wording = editor.reminder_hint_label.text()
    assert fire_wording
    palette = APP_CONFIG.get_current_palette()
    # The wide shape keeps the stepper inline; «…» is the way in.
    picker._custom_chip.click()
    QApplication.processEvents()
    picker._plus_button.click()
    picker._plus_button.click()
    QApplication.processEvents()
    assert picker.value() == 2
    assert picker.limit_message() is None
    # The lead moved the fire date, so the wording is that of lead 2 -
    # never the ceiling's.
    assert editor.reminder_hint_label.text() != lead_limit_message(2)
    assert palette["TEXT_COLOR"] in editor.reminder_hint_label.styleSheet()
    # The refused step is what the summary names.
    picker._plus_button.click()
    QApplication.processEvents()
    assert picker.value() == 2
    assert editor.reminder_hint_label.text() == lead_limit_message(2)
    assert error_color(palette) in editor.reminder_hint_label.styleSheet()
    picker._minus_button.click()
    QApplication.processEvents()
    assert picker.value() == 1
    assert editor.reminder_hint_label.text() != lead_limit_message(2)
    assert palette["TEXT_COLOR"] in editor.reminder_hint_label.styleSheet()


# --- R3: the ceiling notice's lifetime ------------------------------------------------
# The notice answers the attempt the user just made, so it lives on borrowed
# time: any OTHER action in the reminder panel ends it, and so does the clock.
# What the tests below pin is that the summary always returns to the reminder's
# own wording - a refusal must never stand as a verdict of the card.


def _limit_editor(qtbot, monkeypatch, wide: bool):
    """An editor holding a reminder whose firable ceiling is two days.

    Frozen at 10:00 with the event two days out: leads 0..2 can still fire at
    12:00, so lead 2 is the ceiling a refused «+» runs into. The compact shape
    opens its reminder sub-page, the only place its pickers live.
    """
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 10, 0),
                         today=today)
    editor = EventInputWidget(reminder_single_line=wide)
    qtbot.addWidget(editor)
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=today + jdatetime.timedelta(days=2),
                    reminder={"days_before": 0, "time": "12:00"})
    if not wide:
        _open_compact_subpage(qtbot, editor)
    return editor


def _refuse_past_the_ceiling(qtbot, editor, cap: int = 2) -> None:
    """Walk the lead to the ceiling, then try to pass it - the one attempt
    the notice answers. Answers with the picker whose notice is live."""
    picker = editor.lead_picker
    if not picker._stepper_open:
        qtbot.mouseClick(picker._custom_chip, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
    while picker.value() < cap:
        qtbot.mouseClick(picker._plus_button, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
    qtbot.mouseClick(picker._plus_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker.value() == cap
    assert picker.limit_message() == lead_limit_message(cap)
    assert editor.reminder_hint_label.text() == lead_limit_message(cap)
    assert _red_summary(editor)


def _assert_notice_gone(editor, cap: int = 2) -> None:
    """The summary reads the reminder again, in its own tone."""
    picker = editor.lead_picker
    assert picker.limit_message() is None
    assert picker._value_edit.property("limitHit") is False
    assert editor.reminder_hint_label.text() != lead_limit_message(cap)
    assert "یادآوری: " in editor.reminder_hint_label.text()
    assert not _red_summary(editor)


@pytest.mark.parametrize("wide", (False, True))
def test_the_ceiling_notice_clears_when_the_clock_moves(qtbot, monkeypatch,
                                                        wide):
    """R3: a clock edit is another action in the panel - stepped, picked from
    a preset and typed - so each one ends the refusal. The summary returns to
    the reminder's own wording, in both editor shapes."""
    editor = _limit_editor(qtbot, monkeypatch, wide)
    fields = editor.time_field

    _refuse_past_the_ceiling(qtbot, editor)
    fields._hour_cell.setFocus()
    # The compact sub-page declares the clock as an arrow line, so bare ↑
    # belongs to the walk there; PageUp/PageDown are its stepping keys.
    QTest.keyClick(fields._hour_cell,
                   Qt.Key.Key_Up if wide else Qt.Key.Key_PageUp)
    QApplication.processEvents()
    assert fields.time() == "13:00"
    _assert_notice_gone(editor)

    # A quick clock chip is the same user act, and it refreshes the line.
    _refuse_past_the_ceiling(qtbot, editor)
    qtbot.mouseClick(editor.time_presets._chips[2], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert fields.time() == "18:00"
    _assert_notice_gone(editor)

    # Typing through the two cells: the earlier minute keeps the notice
    # alive only until the value lands (the live clamp owns that verdict);
    # a whole new time ends it.
    _refuse_past_the_ceiling(qtbot, editor)
    _type_clock(editor, "12:30")
    assert fields.time() == "12:30"
    _assert_notice_gone(editor)


def test_the_ceiling_notice_clears_on_the_daily_toggle(qtbot, monkeypatch):
    """R3: the «هر روز» switch is a reminder action of its own, so ticking it
    ends the refusal instead of carrying a ceiling warning into a chain."""
    editor = _limit_editor(qtbot, monkeypatch, wide=True)
    _refuse_past_the_ceiling(qtbot, editor)
    assert not editor.daily_checkbox.isHidden()
    qtbot.mouseClick(editor.daily_checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor.daily_checkbox.isChecked()
    assert editor.reminder()["daily"] is True
    _assert_notice_gone(editor)


def test_the_ceiling_notice_never_outlives_the_date_it_spoke_for(
        qtbot, monkeypatch):
    """R3: moving the date is another action, and the refusal belongs to the
    ceiling it named. Stepping the day forward and back must not resurrect
    it - the flag records an attempt, not a standing verdict."""
    editor = _limit_editor(qtbot, monkeypatch, wide=True)
    # The manager's shape carries the date row; the calendar's hides it and
    # takes the anchor. Show it on the event's own day.
    editor.set_date_selector_visible(
        True, jdatetime.date(1404, 7, 20))
    _refuse_past_the_ceiling(qtbot, editor)
    day_combo = editor.date_row.day_combo
    day_combo.setFocus()
    QTest.keyClick(day_combo, Qt.Key.Key_Down)
    QApplication.processEvents()
    assert editor.date_row.picked() == jdatetime.date(1404, 7, 21)
    _assert_notice_gone(editor)
    QTest.keyClick(day_combo, Qt.Key.Key_Up)
    QApplication.processEvents()
    assert editor.date_row.picked() == jdatetime.date(1404, 7, 20)
    _assert_notice_gone(editor)


def test_the_ceiling_notice_never_outlives_a_recurrence_flip(qtbot,
                                                             monkeypatch):
    """R3: a recurrence flip is another action too. A monthly event's ceiling
    is the engine's own range (no date imposed one), so the flip alone would
    hide the wording - and flipping back must not bring it out of the past."""
    editor = _limit_editor(qtbot, monkeypatch, wide=True)
    _refuse_past_the_ceiling(qtbot, editor)
    combo = editor.recurrence_combo
    combo.setFocus()
    QTest.keyClick(combo, Qt.Key.Key_Down)
    QApplication.processEvents()
    assert editor.recurrence() == RECURRENCE_MONTHLY
    QTest.keyClick(combo, Qt.Key.Key_Up)
    QApplication.processEvents()
    assert editor.recurrence() == RECURRENCE_NONE
    _assert_notice_gone(editor)


def test_the_ceiling_notice_clears_when_the_reminder_page_closes(
        qtbot, monkeypatch):
    """R3: the sub-page's own actions count too. «تأیید» commits the picks and
    lands back on the home page with the notice gone from BOTH copies of the
    line, and reopening the page must not find it again."""
    editor = _limit_editor(qtbot, monkeypatch, wide=False)
    _refuse_past_the_ceiling(qtbot, editor)
    assert editor._subpage_summary_label.text() == lead_limit_message(2)
    # «تأیید» is the sub-page's commit on the shared button.
    assert editor.save_button.text() == "تأیید"
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is \
        editor._reminder_home_page
    _assert_notice_gone(editor)
    assert editor._subpage_summary_label.text() != lead_limit_message(2)
    # Reopening: the page arrives with the reminder's own wording.
    qtbot.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._subpage_summary_label.text() != lead_limit_message(2)
    assert "یادآوری: " in editor._subpage_summary_label.text()


def test_the_ceiling_notice_expires_on_its_own(qtbot, monkeypatch):
    """R3: the notice answers the move that just happened, so it also clears
    itself - about four seconds later the summary reads the reminder again and
    the box loses its warning border, with no user action at all."""
    editor = _limit_editor(qtbot, monkeypatch, wide=True)
    picker = editor.lead_picker
    assert picker._limit_timer.interval() == LIMIT_NOTICE_MS
    assert LIMIT_NOTICE_MS == 4000
    _refuse_past_the_ceiling(qtbot, editor)
    assert picker._limit_timer.isActive()
    qtbot.waitUntil(lambda: picker.limit_message() is None,
                    timeout=LIMIT_NOTICE_MS + 2000)
    QApplication.processEvents()
    assert not picker._limit_timer.isActive()
    _assert_notice_gone(editor)


def test_a_fresh_overshoot_restarts_the_notice_window(qtbot):
    """R3: a second refused attempt gets its own window instead of inheriting
    the first one's remaining time - the notice re-arms with the attempt."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(REMINDER_MAX_DAYS_BEFORE)
    picker._custom_chip.click()
    assert not picker._limit_timer.isActive()
    picker._plus_button.click()
    assert picker._limit_timer.isActive()
    assert picker.limit_message() == lead_limit_message(
        REMINDER_MAX_DAYS_BEFORE)
    first = picker._limit_timer.remainingTime()
    assert first > LIMIT_NOTICE_MS - 1000
    qtbot.wait(600)
    assert picker._limit_timer.remainingTime() < first - 300
    picker._plus_button.click()
    assert picker.limit_message() == lead_limit_message(
        REMINDER_MAX_DAYS_BEFORE)
    assert picker._limit_timer.remainingTime() > first - 300


def test_arabic_indic_digits_type_through_the_box(qtbot):
    """The digits arrive as key text in any script a Persian keyboard
    produces - the Arabic-Indic family types through the validator like
    the Persian and Latin ones, and the box answers in Persian digits
    either way."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    edit = picker._value_edit
    edit.setFocus()
    QApplication.processEvents()
    QApplication.sendEvent(edit, QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_4,
        Qt.KeyboardModifier.NoModifier, "٤"))
    QApplication.sendEvent(edit, QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_5,
        Qt.KeyboardModifier.NoModifier, "٥"))
    assert edit.text() == to_persian_digits("30")
    QApplication.sendEvent(edit, QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Return,
        Qt.KeyboardModifier.NoModifier, "\r"))
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE


def test_up_down_arrows_step_one_day(qtbot):
    """↑/↓ on the box walk the lead one day at a time (QSpinBox's
    direction), clamped at the ceiling like the buttons."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    edit = picker._value_edit
    edit.setFocus()
    QTest.keyClick(edit, Qt.Key.Key_Up)
    assert picker.value() == 3
    QTest.keyClick(edit, Qt.Key.Key_Down)
    assert picker.value() == 2
    picker.set_value(REMINDER_MAX_DAYS_BEFORE)
    QTest.keyClick(edit, Qt.Key.Key_Up)
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE


def test_the_value_chip_caption_rides_the_steps(qtbot):
    """The «…» chip is the value chip while the lead is not a preset: its
    caption spells the stepped value at its re-measured width, the
    tooltip stands down (the caption is self-describing) and the
    accessible name follows. A step onto a preset value reads «…»
    again - the preset chip carries the check."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.set_value(2)
    assert picker._stepper_open
    picker._plus_button.click()
    picker._plus_button.click()
    caption = lead_days_caption(4)
    assert picker._custom_chip.text() == caption
    assert picker._custom_chip.minimumWidth() == \
        picker._widest_value_chip_width()
    assert picker._custom_chip.accessibleName() == caption
    assert picker._custom_chip.toolTip() == ""
    # A step onto a preset value: «…» again, the matching preset chip
    # carries the check.
    picker._minus_button.click()
    picker._minus_button.click()
    picker._minus_button.click()
    assert picker.value() == 1
    assert picker._custom_chip.text() == CUSTOM_LEAD_CAPTION
    assert picker._chips[1].isChecked()
    assert not picker._custom_chip.isChecked()
    assert picker._custom_chip.accessibleName() == CUSTOM_CHIP_NAME


def test_the_wheel_steps_the_stepper_row(qtbot):
    """The wheel anywhere on the stepper row steps one day: up increases
    the lead, down decreases it (QSpinBox's direction)."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(5)
    picker._custom_chip.click()
    up = QWheelEvent(QPointF(10, 10), QPointF(100, 100), QPoint(0, 0),
                     QPoint(0, 120), Qt.MouseButton.NoButton,
                     Qt.KeyboardModifier.NoModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(picker._stepper, up)
    assert picker.value() == 6
    down = QWheelEvent(QPointF(10, 10), QPointF(100, 100), QPoint(0, 0),
                       QPoint(0, -120), Qt.MouseButton.NoButton,
                       Qt.KeyboardModifier.NoModifier,
                       Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(picker._stepper, down)
    assert picker.value() == 5


def test_page_up_and_down_walk_a_week(qtbot):
    """PageUp/PageDown on the readout walk the lead by a week, clamped at
    the range's ends."""
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.show()
    QApplication.processEvents()
    picker.set_value(2)
    picker._custom_chip.click()
    edit = picker._value_edit
    edit.setFocus()
    QTest.keyClick(edit, Qt.Key.Key_PageUp)
    assert picker.value() == 9
    QTest.keyClick(edit, Qt.Key.Key_PageDown)
    assert picker.value() == 2
    picker.set_value(REMINDER_MAX_DAYS_BEFORE)
    QTest.keyClick(edit, Qt.Key.Key_PageUp)
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE


def test_the_panel_has_no_return_button_and_emits_the_mode_flip(qtbot):
    """R10 removes the «پیشنهادها» return: the heading row is just the
    heading (the preset pick is the return), and the picker's mode flip
    still rides ``stepper_mode_changed`` - only on a real visibility
    flip, the editors' re-fit hook."""
    panel = _make_panel(qtbot)
    assert not hasattr(panel, "suggestions_button")
    panel.show()
    QApplication.processEvents()
    modes = []
    panel.lead_picker.stepper_mode_changed.connect(lambda on: modes.append(on))
    panel.lead_picker._custom_chip.click()
    QApplication.processEvents()
    assert modes == [True]
    panel.lead_picker._chips[0].click()
    QApplication.processEvents()
    assert modes == [True, False]
    assert panel.lead_picker._chips[0].isChecked()
    assert not panel.lead_picker._stepper.isVisibleTo(panel)


def test_the_wide_picker_keeps_the_stepper_on_the_chip_line(qtbot):
    """S8: the wide editor has the control column's width, so the stepper
    rides the chips' own line at its reading end. The picker's height is
    the chip line in both states - the row never grows the card - and the
    stepper sits to the chips' left under RTL."""
    picker = LeadChipPicker(inline_stepper=True)
    qtbot.addWidget(picker)
    picker.resize(436, picker.CHIP_HEIGHT_PX)
    picker.show()
    QApplication.processEvents()
    closed_height = picker.height()
    assert closed_height == picker.CHIP_HEIGHT_PX
    assert picker._stepper.isHidden()
    picker._custom_chip.click()
    QApplication.processEvents()
    assert picker._stepper.isVisibleTo(picker)
    assert picker.height() == closed_height
    assert (picker._stepper.geometry().y()
            == picker._chips_host.geometry().y())
    assert (picker._stepper.geometry().right()
            < picker._chips_host.geometry().left())
    assert picker._chips_host.height() == picker.CHIP_HEIGHT_PX
    picker._chips[0].click()
    QApplication.processEvents()
    assert picker.height() == closed_height
    assert picker._stepper.isHidden()


def test_the_inline_stepper_reserves_its_width_from_the_chips(qtbot):
    """S8/K3: the inline stepper owns part of the row while open, so the
    fit measures against the remainder - and it gives AIR, never a chip: the
    same narrow picker keeps every chip listed in both shapes, the inline
    one having shaved its padding and the compact one (whose stepper opens
    below) keeping its own."""
    picker = LeadChipPicker(inline_stepper=True)
    qtbot.addWidget(picker)
    picker.resize(320, picker.CHIP_HEIGHT_PX)
    picker.show()
    QApplication.processEvents()
    assert all(not chip.isHidden() for chip in picker._chips.values())
    closed_padding = picker._chip_padding
    picker._custom_chip.click()
    QApplication.processEvents()
    assert picker._stepper.isVisibleTo(picker)
    assert all(not chip.isHidden() for chip in picker._chips.values())
    assert picker._chip_padding < closed_padding
    assert picker.height() == picker.CHIP_HEIGHT_PX
    assert picker._chips_host.height() == picker.CHIP_HEIGHT_PX
    picker._chips[0].click()
    QApplication.processEvents()
    assert picker._chip_padding == closed_padding

    compact = LeadChipPicker()
    qtbot.addWidget(compact)
    compact.resize(320, compact.CHIP_HEIGHT_PX)
    compact.show()
    QApplication.processEvents()
    compact._custom_chip.click()
    QApplication.processEvents()
    assert all(not chip.isHidden() for chip in compact._chips.values())


def test_the_wide_panel_emits_no_stepper_mode_flip(qtbot):
    """S8: the inline flip moves no height, so the wide panel never asks
    the hosts to re-fit - ``stepper_mode_changed`` stays the
    below-the-chips shape's hook (pinned just above)."""
    panel = _make_panel(qtbot, wide=True)
    panel.show()
    QApplication.processEvents()
    height = panel.lead_picker.height()
    modes = []
    panel.lead_picker.stepper_mode_changed.connect(lambda on: modes.append(on))
    panel.lead_picker._custom_chip.click()
    QApplication.processEvents()
    assert modes == []
    assert panel.lead_picker.height() == height
    assert panel.lead_picker._stepper.isVisibleTo(panel)
    panel.lead_picker._chips[0].click()
    QApplication.processEvents()
    assert modes == []
    assert not panel.lead_picker._stepper.isVisibleTo(panel)


# --- the clock field and its presets --------------------------------------------------


def test_the_time_presets_carry_meaning_captions(qtbot):
    """The quick clock chips read as a sentence of choices, not a clock
    grid: «صبح ۰۸:۰۰ · ظهر ۱۲:۰۰ · عصر ۱۸:۰۰»."""
    row = TimePresetRow()
    qtbot.addWidget(row)
    assert [chip.text() for chip in row._chips] == [
        f"صبح {to_persian_digits('08:00')}",
        f"ظهر {to_persian_digits('12:00')}",
        f"عصر {to_persian_digits('18:00')}",
    ]
    captured = []
    row.chosen.connect(captured.append)
    row._chips[2].click()
    assert captured == ["18:00"]


def test_a_time_preset_writes_the_field_silently(qtbot):
    """A quick clock chip is one user act: it writes the field (a silent
    write, so the field's own changed does not read as a second pick) and
    the reminder carries the chosen clock."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3))
    editor.reminder_checkbox.setChecked(True)
    editor.time_presets._chips[1].click()
    assert editor.time_field.time() == "12:00"
    assert editor.reminder() == {"days_before": 0, "time": "12:00"}


def test_the_time_field_reads_hour_minute_left_to_right(qtbot):
    """«۰۹ : ۳۰» reads hour then minute in one field: the cells' LTR row
    keeps the reading order, so the surrounding RTL row cannot flip it -
    the hour cell is the field's left edge, the minute its right."""
    editor = _make_editor(qtbot)
    editor.set_data("", RECURRENCE_NONE, False,
                    reminder={"days_before": 0, "time": "09:30"})
    editor.show()
    editor._open_reminder_page()
    QApplication.processEvents()
    assert editor.time_field.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert editor.time_field._hour_cell.text() == "۰۹"
    assert editor.time_field._minute_cell.text() == "۳۰"


def test_a_torn_clock_restores_its_last_value_when_the_focus_leaves(qtbot):
    """Focus leaving the field with an incomplete cell heals that cell
    from the last valid value (the app-level ``focusChanged`` hook fires
    after the move, so walking between the two cells never reads as
    leaving) - a later save never reads a torn state by accident; only a
    still-focused torn state can block, which is what the save guard
    catches."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    # The shown field auto-focuses its first cell; a bare foreign widget
    # arriving as a second top-level window moves the app focus off the
    # cells - the same exit a click on a foreign window is.
    field.set_time("10:30")
    field._minute_cell.clear()
    assert field.time() is None
    foreign = QWidget()
    foreign.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    foreign.show()
    QApplication.processEvents()
    assert field.time() == "10:30"
    assert field._minute_cell.text() == "۳۰"


def test_enter_completes_a_single_digit_and_walks_to_the_minute(qtbot):
    """S5: Enter is a commit. A lone digit - the one that waits for its
    second - pads to «0X» instead of standing torn, and the focus walks
    to the minute, where the held digits already read a whole clock."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    field.set_time("10:30")
    field._hour_cell.setFocus()
    QApplication.processEvents()
    _type_digits(field, "1")
    assert field._hour_cell.text() == "۱"
    assert field.time() is None
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Return)
    assert field._hour_cell.text() == "۰۱"
    assert field._minute_cell.hasFocus()
    assert field.time() == "01:30"


def test_enter_on_the_minute_cell_completes_in_place(qtbot):
    """The minute is the last cell, so its Enter pads and stays there -
    the clock is whole either way, and the press never leaves the field."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    field.set_time("10:30")
    field._minute_cell.setFocus()
    QApplication.processEvents()
    _type_digits(field, "3", field._minute_cell)
    assert field._minute_cell.text() == "۳"
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Return)
    assert field._minute_cell.text() == "۰۳"
    assert field._minute_cell.hasFocus()
    assert field.time() == "10:03"


def test_enter_in_a_clock_cell_never_fires_a_dialog_default_button(qtbot):
    """S5's repro: both editor hosts are dialogs, and every QPushButton in
    a dialog is an auto-default candidate, so an ignored Return in a clock
    cell clicked a neighbouring action (a dialog-hosted field's Enter
    fired its default button before the fix). The cell consumes the
    press."""
    dialog = QDialog()
    qtbot.addWidget(dialog)
    layout = QVBoxLayout(dialog)
    action = QPushButton("ذخیره")
    action.setDefault(True)
    layout.addWidget(action)
    field = TimeField()
    layout.addWidget(field)
    clicks = []
    action.clicked.connect(lambda: clicks.append("clicked"))
    dialog.show()
    QApplication.processEvents()
    field._hour_cell.setFocus()
    QApplication.processEvents()
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Return)
    assert clicks == []


def test_enter_in_the_clock_does_not_save_the_event(qtbot):
    """The editor-level half of the same rule: Enter in a clock cell is a
    commit, never the editor's save."""
    editor = _make_editor(qtbot)
    received = []
    editor.saved.connect(lambda *args: received.append(args))
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=10),
                    reminder={"days_before": 2, "time": "10:30"})
    editor.show()
    QApplication.processEvents()
    editor._open_reminder_page()
    editor.time_field._hour_cell.clear()
    editor.time_field._hour_cell.setFocus()
    QApplication.processEvents()
    _type_digits(editor.time_field, "1",
                 editor.time_field._hour_cell)
    QTest.keyClick(editor.time_field._hour_cell, Qt.Key.Key_Return)
    assert received == []
    assert editor.time_field.time() == "01:30"


def test_tab_commits_the_cell_before_the_walk(qtbot):
    """Tab is a commitment too: the press lands its digits before Qt's
    focus walk spends the key, so a half-typed clock never leaves the
    field. An emptied cell comes back from the last valid value and a lone
    digit pads - and the padded clock reaches the save gating as a real
    ``changed``."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    field.set_time("10:30")
    seen = []
    field.changed.connect(lambda: seen.append(field.time()))
    field._hour_cell.setFocus()
    QApplication.processEvents()
    field._hour_cell.clear()
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert field._minute_cell.hasFocus()
    assert field._hour_cell.text() == "۱۰"
    assert field.time() == "10:30"
    # A lone digit pads the same way on the way out.
    field._hour_cell.setFocus()
    QApplication.processEvents()
    _type_digits(field, "1")
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert field._hour_cell.text() == "۰۱"
    assert field.time() == "01:30"
    assert seen[-1] == "01:30"


def test_backtab_commits_before_walking_back(qtbot):
    """The walk back is the same commitment - an emptied minute comes back
    from the last valid value as the focus lands on the hour."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    field.set_time("10:30")
    field._minute_cell.setFocus()
    QApplication.processEvents()
    field._minute_cell.clear()
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Backtab)
    QApplication.processEvents()
    assert field._hour_cell.hasFocus()
    assert field._minute_cell.text() == "۳۰"
    assert field.time() == "10:30"


def test_a_single_digit_pads_when_the_focus_leaves_the_field(qtbot):
    """S5: focus-out is the commit rule's third door - a lone digit pads
    rather than reverting, so the value the user typed is the value the
    save reads."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    field.set_time("10:30")
    field._hour_cell.setFocus()
    QApplication.processEvents()
    field._hour_cell.clear()
    _type_digits(field, "1")
    assert field._hour_cell.text() == "۱"
    foreign = QWidget()
    foreign.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    foreign.show()
    QApplication.processEvents()
    assert field._hour_cell.text() == "۰۱"
    assert field._minute_cell.text() == "۳۰"
    assert field.time() == "01:30"


def test_a_complete_cell_keeps_its_edit_when_the_focus_leaves(qtbot):
    """The torn rule is per cell: the user's complete two-digit hour
    survives the focus-out while the torn minute heals from the last
    valid value - the whole-field restore would have wiped the hour back
    to yesterday's value."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    field.set_time("09:00")
    # Tear the minute first so the completed hour cannot re-baseline the
    # last valid value; then edit the hour through the entry machine.
    field._minute_cell.clear()
    field._hour_cell.setFocus()
    QApplication.processEvents()
    field._accept_digit(field._hour_cell, 1)
    field._accept_digit(field._hour_cell, 4)
    assert field._hour_cell.text() == "۱۴" and field._minute_cell.text() == ""
    foreign = QWidget()
    foreign.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    foreign.show()
    QApplication.processEvents()
    assert field._hour_cell.text() == "۱۴"
    assert field._minute_cell.text() == "۰۰"
    assert field.time() == "14:00"


# --- the segmented clock (C10/C11) ------------------------------------------------------


def _type_digits(field, digits, cell=None):
    """Type a digit run through the field's entry machine - the route a
    real keystroke takes (a cell's keyPressEvent routes every digit
    here); answers the cell the NEXT digit belongs to."""
    current = cell if cell is not None else field._hour_cell
    for ch in digits:
        current = field._accept_digit(current, int(ch))
    return current


def test_the_clock_field_is_two_cells_around_a_fixed_colon(qtbot):
    """«[۱۹] : [۵۰]»: the hour cell is the field's left edge, the minute
    its right, the colon always visible between them; the display is
    Persian digits, a cell holds at most two digits, and a drop is
    refused - only the entry machine writes the cells."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    assert field.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert field._hour_cell.text() == "۰۹"
    assert field._minute_cell.text() == "۰۰"
    assert not field._colon.isHidden()
    assert field._hour_cell.maxLength() == 2
    assert field._minute_cell.maxLength() == 2
    assert field._hour_cell.acceptDrops() is False
    assert field._minute_cell.acceptDrops() is False
    assert field._hour_cell.accessibleName() == "ساعت"
    assert field._minute_cell.accessibleName() == "دقیقه"


def test_typing_two_digits_completes_and_advances(qtbot):
    """Two digits fill the cell and the caret walks on; the minute is the
    last cell, so a completed minute keeps the focus there."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    nxt = _type_digits(field, "1950")
    assert field._hour_cell.text() == "۱۹"
    assert field._minute_cell.text() == "۵۰"
    assert nxt is field._minute_cell
    assert field.time() == "19:50"
    assert field._minute_cell.hasFocus()


def test_a_first_digit_that_cannot_start_completes_as_zero_x(qtbot):
    """A first digit that cannot open a valid value completes the cell at
    once as «0X» and advances: hours 3-9, minutes 6-9. The clock is the
    half the user adjusts - «۹» means ۰۹, not a torn «۹»."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    assert _type_digits(field, "9") is field._minute_cell
    assert field._hour_cell.text() == "۰۹"
    assert _type_digits(field, "6", field._minute_cell) is field._minute_cell
    assert field._minute_cell.text() == "۰۶"
    assert field.time() == "09:06"


def test_a_pair_over_the_ceiling_restarts_through_the_zero_rule(qtbot):
    """A pair that would stand out of range never stands: the hour
    restarts through the first-digit rule, so «۲۵» completes as «۰۵» and
    «۲۹» as «۰۹» - «۲۵:۰۰» cannot exist on the display, typed or not."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    assert _type_digits(field, "25") is field._minute_cell
    assert field._hour_cell.text() == "۰۵"
    assert _type_digits(field, "29") is field._minute_cell
    assert field._hour_cell.text() == "۰۹"


def test_typing_into_a_complete_cell_starts_a_new_entry(qtbot):
    """A digit over a full cell opens a fresh entry in it - the held
    «۱۹» is replaced, not appended (the old «930» tear has no path)."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    _type_digits(field, "19")
    assert _type_digits(field, "2", field._hour_cell) is field._hour_cell
    assert field._hour_cell.text() == "۲"
    _type_digits(field, "3", field._hour_cell)
    assert field._hour_cell.text() == "۲۳"
    assert field._minute_cell.hasFocus()
    assert field.time() == "23:00"


def test_backspace_walks_back_from_an_empty_cell(qtbot):
    """Backspace on an empty minute walks back to the hour (and selects
    it); on content it deletes the last digit through the line edit; on
    an empty hour there is no cell before it, so the press stays."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    field._minute_cell.setFocus()
    QApplication.processEvents()
    field._write_cell(field._minute_cell, "")
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Backspace)
    assert field._hour_cell.hasFocus()
    assert field._hour_cell.selectedText() != ""
    # Content backspace deletes the last digit.
    field._write_cell(field._hour_cell, to_persian_digits("19"))
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Backspace)
    assert field._hour_cell.text() == "۱"
    # Empty hour: no cell before it, the press stays put.
    field._write_cell(field._hour_cell, "")
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Backspace)
    assert field._hour_cell.hasFocus()


def test_left_right_move_between_cells_and_select(qtbot):
    """Left/Right walk the two cells; every entry selects the contents;
    the hour has no cell before it and the minute none after, so a walk
    past an end stays put."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Left)
    assert field._hour_cell.hasFocus()
    assert field._hour_cell.selectedText() != ""
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Right)
    assert field._minute_cell.hasFocus()
    assert field._minute_cell.selectedText() != ""
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Right)
    assert field._minute_cell.hasFocus()
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Left)
    assert field._hour_cell.hasFocus()
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Left)
    assert field._hour_cell.hasFocus()


def test_tab_walks_hour_then_minute(qtbot):
    """Tab follows the field's own order (hour, then minute) and a
    BackTab walks back - the single box's tab order is kept. The colon
    sits between the cells in the chain but takes no focus, so the walk
    lands on the cells."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    assert field._colon.focusPolicy() == Qt.FocusPolicy.NoFocus
    field._minute_cell.setFocus()
    QApplication.processEvents()
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Backtab)
    QApplication.processEvents()
    assert field._hour_cell.hasFocus()
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert field._minute_cell.hasFocus()


def test_up_down_step_the_focused_cell_with_wrap(qtbot):
    """Up/Down step the focused cell by one and wrap at the ends (23->00,
    59->00, both directions); a torn cell first becomes the last valid
    value's own cell, then steps."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Up)
    assert field.time() == "10:00"
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Down)
    assert field.time() == "09:00"
    field._write_cell(field._hour_cell, to_persian_digits("23"))
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Up)
    assert field._hour_cell.text() == "۰۰"
    QTest.keyClick(field._hour_cell, Qt.Key.Key_Down)
    assert field._hour_cell.text() == "۲۳"
    field._write_cell(field._minute_cell, to_persian_digits("59"))
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Up)
    assert field._minute_cell.text() == "۰۰"
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Down)
    assert field._minute_cell.text() == "۵۹"
    # A torn cell seeds from the last valid value's own cell.
    field._write_cell(field._minute_cell, "")
    QTest.keyClick(field._minute_cell, Qt.Key.Key_Up)
    assert field._minute_cell.text() == "۰۰" and field.time() == "23:00"


def test_the_wheel_steps_the_cell_it_rolls_over(qtbot):
    """The wheel steps the cell it rolls over - up increases, QSpinBox's
    direction - with the same wrap, and each cell steps only its own
    half."""
    field = TimeField()
    qtbot.addWidget(field)
    up = QWheelEvent(QPointF(10, 10), QPointF(100, 100), QPoint(0, 0),
                     QPoint(0, 120), Qt.MouseButton.NoButton,
                     Qt.KeyboardModifier.NoModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    down = QWheelEvent(QPointF(10, 10), QPointF(100, 100), QPoint(0, 0),
                       QPoint(0, -120), Qt.MouseButton.NoButton,
                       Qt.KeyboardModifier.NoModifier,
                       Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(field._hour_cell, up)
    assert field.time() == "10:00"
    QApplication.sendEvent(field._minute_cell, down)
    assert field.time() == "10:59"


def test_paste_fills_both_cells_in_any_digit_script(qtbot):
    """A pasted «HH:MM» fills both cells in Latin, Persian or
    Arabic-Indic digits; a bare digit run types itself in from the
    receiving cell on, exactly as those keystrokes would."""
    field = TimeField()
    qtbot.addWidget(field)
    field._paste_text("09:30", field._hour_cell)
    assert field.time() == "09:30"
    field._paste_text("۹:۳۰", field._minute_cell)
    assert field.time() == "09:30"
    field._paste_text("١١:٤٥", field._hour_cell)
    assert field.time() == "11:45"
    field._paste_text("0700", field._hour_cell)
    assert field.time() == "07:00"


def test_persian_and_arabic_indic_digits_type_through(qtbot):
    """The digits arrive as key text in any script a Persian keyboard
    produces - Latin, Persian (U+06F0) and Arabic-Indic (U+0660) - and
    the display normalizes them all to Persian."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    field._hour_cell.setFocus()
    QApplication.processEvents()
    QApplication.sendEvent(field._hour_cell, QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_1,
        Qt.KeyboardModifier.NoModifier, "۱"))
    QApplication.sendEvent(field._hour_cell, QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_9,
        Qt.KeyboardModifier.NoModifier, "۹"))
    assert field._hour_cell.text() == "۱۹" and field._minute_cell.hasFocus()
    QApplication.sendEvent(field._minute_cell, QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_4,
        Qt.KeyboardModifier.NoModifier, "٤"))
    QApplication.sendEvent(field._minute_cell, QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_5,
        Qt.KeyboardModifier.NoModifier, "٥"))
    assert field._minute_cell.text() == "۴۵"
    assert field.time() == "19:45"


def test_set_time_stays_silent_and_junk_never_shows(qtbot):
    """``set_time`` is a programmatic write, not a user pick: no
    ``changed`` fires and the emitted value follows silently. A value
    that cannot parse, or stands out of range, never reaches the display
    - both cells empty, the invalid state the save blocks on - so
    «۲۵:۰۰» cannot be shown either way."""
    field = TimeField()
    qtbot.addWidget(field)
    seen = []
    field.changed.connect(lambda: seen.append(field.time()))
    field.set_time("21:07")
    assert field.time() == "21:07" and seen == []
    field.set_time("25:00")
    assert field.time() is None
    assert field._hour_cell.text() == "" and field._minute_cell.text() == ""
    field.set_time("9:5")
    assert field.time() == "09:05"
    assert seen == []


def test_the_lead_wording_carries_a_bidi_mark_when_it_leads_with_a_digit(qtbot):
    """The chip caption derives its paragraph base from the string and
    digits are not strong characters, so the unmarked wording rendered
    with the number at the wrong end (pixel-probed on the old combo pills
    and would on any button caption today). The mark is zero-width: the
    manager's QLabel renders identically, and «همان روز» opens with a
    strong RTL letter and never needs one."""
    assert reminder_lead_label(0) == "همان روز"
    assert reminder_lead_label(2).startswith("\u200f")


def test_clock_cells_fit_the_widest_two_digits(qtbot):
    """R3: a cell is sized at runtime from the widest two-digit string it
    can hold, with the stylesheet's own padding and border added. The old
    arithmetic measured «۰۰» (the narrowest pair) at 14px while the QSS
    painted 13px, leaving a text viewport too small for one digit - «۰۸»
    clipped to «۸». The polished font is what the refresh re-derives from,
    so the numbers below are the machine's own."""
    field = TimeField()
    qtbot.addWidget(field)
    field.show()
    QApplication.processEvents()
    field.refresh_styles()
    QApplication.processEvents()
    for cell in (field._hour_cell, field._minute_cell):
        metrics = cell.fontMetrics()
        widest = max(metrics.horizontalAdvance(ch)
                     for ch in to_persian_digits("0123456789"))
        needed = 2 * widest + 2 * (_CELL_H_PAD_PX + _CELL_BORDER_PX)
        assert cell.minimumWidth() >= needed
        assert cell.width() >= needed


def test_clock_field_height_matches_the_lead_chips(qtbot):
    """R3: the field rides the chips' height in both editor shapes - the
    wide manager editor dropped it to the chips' 26px with them, instead
    of the taller date-row fields beside it."""
    for wide in (True, False):
        panel = ReminderPanel(wide)
        qtbot.addWidget(panel)
        for cell in (panel.time_field._hour_cell,
                     panel.time_field._minute_cell):
            assert cell.minimumHeight() == _CHIP_HEIGHT_PX
            assert cell.maximumHeight() == _CHIP_HEIGHT_PX


# --- the save guard (the one torn state: the clock) -----------------------------------


def test_the_saved_signal_carries_the_reminder_fourth(qtbot):
    editor = _make_editor(qtbot)
    received = []
    editor.saved.connect(lambda t, r, a, rem: received.append((t, r, a, rem)))
    editor.set_data("متن", RECURRENCE_NONE, True,
                    reminder={"days_before": 1, "time": "09:00"})
    editor.save_button.click()
    assert received == [("متن", RECURRENCE_NONE, True, {"days_before": 1, "time": "09:00"})]


def test_an_unchecked_save_carries_none(qtbot):
    editor = _make_editor(qtbot)
    received = []
    editor.saved.connect(lambda *args: received.append(args))
    editor.set_data("متن", RECURRENCE_NONE, False)
    editor.save_button.click()
    assert received == [("متن", RECURRENCE_NONE, False, None)]


def test_a_torn_clock_blocks_the_save_and_focuses_the_field(qtbot):
    """A checked reminder with a half-typed clock must not fold into a
    silent unchecked save: the checkbox is ticked, the user meant the
    reminder. The save refuses, surfaces the sub-page and puts the cursor
    in the field - the stepper always holds a whole value, so the clock is
    the only torn state left."""
    editor = _make_editor(qtbot)
    received = []
    editor.saved.connect(lambda *args: received.append(args))
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3))
    editor.reminder_checkbox.setChecked(True)
    editor.time_field._hour_cell.clear()
    editor.show()
    editor.activateWindow()
    QApplication.processEvents()
    editor._on_save()
    assert received == []
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    assert QApplication.focusWidget() is editor.time_field._hour_cell


def test_a_torn_reminder_blocks_the_save_in_the_wide_editor(qtbot):
    """The guard is shape-wide: a checked reminder with a half-typed clock
    refuses the save in the manager editor too, and the cursor lands in
    the field; a whole clock saves."""
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    received = []
    editor.saved.connect(lambda *args: received.append(args))
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3))
    editor.reminder_checkbox.setChecked(True)
    editor.show()
    editor.activateWindow()
    QApplication.processEvents()
    editor.time_field._hour_cell.clear()
    editor._on_save()
    assert received == []
    assert QApplication.focusWidget() is editor.time_field._hour_cell
    editor.time_field.set_time("10:00")
    editor._on_save()
    assert received == [("متن", RECURRENCE_NONE, False,
                         {"days_before": 0, "time": "10:00"})]


def test_the_time_field_round_trips_a_torn_clock_raw(qtbot):
    """The draft snapshot keeps a half-typed clock torn (raw cell texts and
    the restore seed), instead of collapsing it through time()'s None."""
    field = TimeField()
    qtbot.addWidget(field)
    field.set_time("14:30")
    field._hour_cell.clear()
    raw = field.raw_cells()
    assert raw == ("", "۳۰", "14:30")
    assert field.time() is None

    field.set_time("09:00")
    assert field.time() == "09:00"
    field.restore_raw_cells(raw)
    assert field._hour_cell.text() == ""
    assert field._minute_cell.text() == "۳۰"
    assert field.time() is None
    assert field._last_valid == "14:30"


def test_restoring_raw_cells_ignores_junk_and_normalizes_the_seed(qtbot):
    field = TimeField()
    qtbot.addWidget(field)
    field.set_time("11:15")
    before = field.raw_cells()
    field.restore_raw_cells("junk")
    field.restore_raw_cells(("12", "34"))
    field.restore_raw_cells((1, "34", "11:15"))
    field.restore_raw_cells(("", "", None))
    assert field.raw_cells() == before
    field.restore_raw_cells(("", "", "فقط"))
    assert field.raw_cells()[2] == "09:00"
    field.restore_raw_cells(("", "", "۲۵:۰۰"))
    assert field.raw_cells()[2] == "09:00"
    field.restore_raw_cells(("", "", "07:05"))
    assert field.raw_cells()[2] == "07:05"


def test_the_draft_keeps_a_torn_clock_torn(qtbot):
    """The calendar's draft snapshot/restore keeps the half-typed cells as
    typed (and the seed they would restore from), not the stored clock."""
    editor = _make_editor(qtbot)
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=10)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=anchor,
                    reminder={"days_before": 2, "time": "10:30"})
    editor.reminder_checkbox.setChecked(True)
    field = editor.time_field
    field._hour_cell.selectAll()
    QTest.keyClicks(field._hour_cell, "1")
    state = editor.editor_state()
    assert state["reminder"] is None
    assert state["reminder_ticked"] is True
    assert state["clock_cells"] == ("۱", "۳۰", "10:30")

    restored = _make_editor(qtbot)
    restored.set_data("متن", RECURRENCE_NONE, False, anchor=anchor,
                      reminder={"days_before": 0, "time": "08:00"})
    restored.show()
    restored.apply_editor_state(state)
    QApplication.processEvents()
    assert restored.reminder_checkbox.isChecked()
    assert restored.time_field._hour_cell.text() == "۱"
    assert restored.time_field._minute_cell.text() == "۳۰"
    assert restored.reminder() is None
    assert restored.lead_picker.value() == 2


def test_a_draft_without_raw_clock_clears_the_clock_on_restore(qtbot):
    editor = _make_editor(qtbot)
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=10)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=anchor,
                    reminder={"days_before": 1, "time": "09:00"})
    editor.reminder_checkbox.setChecked(True)
    editor.time_field._hour_cell.clear()
    state = editor.editor_state()
    assert state["reminder"] is None and state["reminder_ticked"] is True
    state.pop("clock_cells")
    fresh = _make_editor(qtbot)
    fresh.set_data("متن", RECURRENCE_NONE, False, anchor=anchor,
                   reminder={"days_before": 0, "time": "08:00"})
    fresh.apply_editor_state(state)
    assert fresh.reminder_checkbox.isChecked()
    assert fresh.time_field._hour_cell.text() == ""
    assert fresh.time_field._minute_cell.text() == ""
    assert fresh.reminder() is None


# --- the live hint (the «یادآوری» summary line) ---------------------------------------


def _provider(lead=0, clock="00:00", daily=False):
    def provide():
        pair = {"days_before": lead, "time": clock}
        if daily:
            pair[REMINDER_DAILY_FIELD] = True
        return pair
    return provide


def _set_anchor(editor, jdate):
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=jdate,
                    prefill_last_reminder=True)


def _tick(editor):
    """Tick the reminder as the user does - a real press on the checkbox.

    The add flow opens unticked (E1), so a test that reads the inherited
    pair through ``reminder()`` ticks first; the tick does not re-aim it."""
    QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)


def test_a_future_fire_hint_names_the_date_and_the_clock(qtbot):
    """Occurrence ten days out, same-day reminder: the fire lands days ahead
    whatever the wall clock reads, so the wording is stable all day."""
    editor = _make_editor(qtbot, prefill=_provider())
    _set_anchor(editor, jdatetime.date.today() + jdatetime.timedelta(days=10))
    _tick(editor)
    hint = editor.reminder_hint_label.text()
    assert "یادآوری: " in hint
    # The clock joins «ساعت» with a no-break space so a wrapped hint never
    # strands the time on its own line - the display-only form the label
    # carries.
    # «ساعت\N{NO-BREAK SPACE}۰۰:۰۰» written out so the Persian digits stay
    # literal in the source.
    assert "ساعت\u00a0۰۰:۰۰" in hint
    # A fire this round carries no later-round marker.
    assert "(دوره بعد)" not in hint
    assert hint != REMINDER_PAST_HINT
    assert not editor.reminder_hint_label.isHidden()


def test_a_fire_time_already_behind_the_clock_says_only_that(
        qtbot, monkeypatch):
    """The event's own reminder never moves (the advance is the prefill's
    alone): a stored same-day fire already behind the clock reads as the
    past-time verdict verbatim - the wording never claims something fired."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=jdatetime.date.today(),
                    reminder={"days_before": 0, "time": "00:00"})
    assert editor.reminder() == {"days_before": 0, "time": "00:00"}
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.reminder_hint_label.isHidden()


def test_a_spent_round_on_a_recurring_event_names_the_next_round(
        qtbot, monkeypatch):
    """A yearly reminder whose fire time already passed today still has next
    year's round to come: the engine's occurrence walk answers it and the
    hint names it - the one-time past verdict would read like the reminder
    was lost (the born-ack swallows it silently)."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    next_year = jdatetime.date.today().year + 1
    editor.set_data("متن", RECURRENCE_YEARLY, False, anchor=jdatetime.date.today(),
                    reminder={"days_before": 0, "time": "00:00"})
    hint = editor.reminder_hint_label.text()
    assert "یادآوری: " in hint
    assert "ساعت\u00a0۰۰:۰۰" in hint
    # The walk landed on next year's occurrence, not a restatement of today,
    # and names it as a later round (S11's marker).
    assert to_persian_digits(str(next_year)) in hint
    assert "(دوره بعد)" in hint
    assert hint != REMINDER_PAST_HINT
    assert not editor.reminder_hint_label.isHidden()


def test_when_the_walk_runs_out_the_hint_hides(qtbot, monkeypatch):
    """A recurring event whose every in-bound round is already behind the
    clock gets no hint at all: a wrong date would be worse than none."""
    editor = _make_editor(qtbot)
    monkeypatch.setattr("ui.widgets.event_input.next_future_fire_at",
                        lambda *args, **kwargs: None)
    editor.set_data("متن", RECURRENCE_YEARLY, False, anchor=jdatetime.date.today(),
                    reminder={"days_before": 0, "time": "00:00"})
    assert editor.reminder_hint_label.isHidden()


def test_a_dead_date_switches_the_inherited_prefill_off_and_restores(qtbot):
    """A dead date gates the inherited pair off and disabled - its pickers
    keep the pair for an exact restore - instead of leaving a tick nothing
    can fire."""
    editor = _make_editor(qtbot, prefill=_provider())
    _set_anchor(editor, jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert not editor.reminder_checkbox.isEnabled()
    assert not editor.reminder_checkbox.isChecked()
    assert editor.reminder() is None
    # The inherited pair itself survives in the pickers for the restore.
    assert editor.lead_picker.value() == 0
    assert editor.time_field.time() == "00:00"


def test_no_date_and_no_anchor_hides_the_hint(qtbot):
    """A bare editor opened with nothing settled yet has nothing to measure."""
    editor = _make_editor(qtbot, prefill=_provider())
    editor.set_data("متن", RECURRENCE_NONE, False, prefill_last_reminder=True)
    assert editor.reminder_hint_label.isHidden()


def test_the_picked_date_outranks_a_stale_anchor(qtbot):
    """When the picker is visible it is the truth: the anchor was only ever a
    stand-in for the hidden-calendar flows - so the dead anchor gates the
    inherited pair off at open, and showing the picker on a live day wakes
    the box with the pair still on the pickers."""
    editor = _make_editor(qtbot, prefill=_provider())
    yesterday = jdatetime.date.today() - jdatetime.timedelta(days=1)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=yesterday,
                    prefill_last_reminder=True)
    # The dead anchor gates the inherited pair off and disables the box.
    assert not editor.reminder_checkbox.isEnabled()
    assert not editor.reminder_checkbox.isChecked()
    editor.set_date_selector_visible(True, jdatetime.date.today() + jdatetime.timedelta(days=10))
    assert editor.reminder_checkbox.isEnabled()
    assert not editor.reminder_checkbox.isChecked()
    # The pair is there for the tick the user now makes.
    _tick(editor)
    assert editor.reminder() == {"days_before": 0, "time": "00:00"}
    hint = editor.reminder_hint_label.text()
    assert "یادآوری: " in hint
    assert hint != REMINDER_PAST_HINT
    assert not editor.reminder_hint_label.isHidden()


# --- the minute timer's lifetime (O7) -------------------------------------------------


@pytest.mark.parametrize("wide", [False, True])
def test_the_hint_timer_runs_only_while_the_editor_is_shown(qtbot, wide):
    """O7: the minute timer keeps a VISIBLE hint honest, so a hidden editor - a
    closed popup, a dismissed manager card - must not wake every minute to
    re-word something nobody reads. It starts with the surface and stops with
    it, in both editor shapes, and open/close/open leaves it running."""
    editor = EventInputWidget(reminder_single_line=wide)
    qtbot.addWidget(editor)
    timer = editor._reminder_hint_timer
    assert timer.parent() is editor
    assert timer.interval() == 60 * 1000
    assert not timer.isActive()

    editor.show()
    QApplication.processEvents()
    assert timer.isActive()

    editor.hide()
    QApplication.processEvents()
    assert not timer.isActive()

    editor.show()
    QApplication.processEvents()
    assert timer.isActive()


def test_reopening_the_editor_catches_the_hint_up_at_once(qtbot, monkeypatch):
    """O7: a minute that passes while the card is closed is caught up on the
    next open, instead of waiting up to a minute for the timer's first tick."""
    editor = _make_editor(qtbot)
    early = datetime.datetime.combine(datetime.date.today(), datetime.time(0, 30))
    monkeypatch.setattr(editor, "_now", lambda: early)
    _set_anchor(editor, jdatetime.date.today())
    # The pick is the user's own, typed into the clock: the same-day lead the
    # prefill would have offered plus 00:45.
    QTest.keyClicks(editor.time_field._hour_cell, "00")
    QTest.keyClicks(editor.time_field._minute_cell, "45")
    _tick(editor)
    assert editor.reminder() == {"days_before": 0, "time": "00:45"}
    assert editor.reminder_hint_label.text() != REMINDER_PAST_HINT

    editor.show()
    QApplication.processEvents()
    editor.hide()
    QApplication.processEvents()

    late = datetime.datetime.combine(datetime.date.today(), datetime.time(0, 50))
    monkeypatch.setattr(editor, "_now", lambda: late)
    editor.show()
    QApplication.processEvents()
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT


def test_the_hint_re_reads_the_clock_on_a_child_minute_timer(qtbot):
    """A reminder picked a minute before its fire time flips to the past
    wording without a rebuild - and the timer dies with the editor. It runs
    while the editor is up (O7 owns the lifetime)."""
    editor = _make_editor(qtbot, prefill=_provider())
    editor.show()
    QApplication.processEvents()
    timer = editor._reminder_hint_timer
    assert timer.parent() is editor
    assert timer.interval() == 60 * 1000
    assert timer.isActive()


def test_a_recurrence_flip_keeps_the_hint_honest(qtbot):
    """A yearly event fires on NEXT year's occurrence, a one-time one is
    gated past its day: the same reminder over the same anchor answers
    differently by mode, through the engine's own fire-at."""
    editor = _make_editor(qtbot, prefill=_provider())
    # A one-time event dated next month may be past or future depending on the
    # day, so the stable pair is: yearly fires, one-time on a far-past date
    # reads as gated.
    editor.set_data("متن", RECURRENCE_YEARLY, False, anchor=jdatetime.date(1404, 1, 1),
                    prefill_last_reminder=True)
    _tick(editor)
    assert not editor.reminder_hint_label.isHidden()
    assert editor.reminder_checkbox.isChecked()
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=jdatetime.date(1200, 1, 1),
                    prefill_last_reminder=True)
    assert not editor.reminder_checkbox.isEnabled()
    assert not editor.reminder_checkbox.isChecked()


# --- the living prefill (the add flow's advance) --------------------------------------


def test_the_living_prefill_rolls_a_spent_clock_to_the_next_minute(qtbot, monkeypatch):
    """The inherited pair is the editor's own doing until the user picks:
    opening on today with a fire time already behind the clock rolls the
    clock one minute past now - any minute is reachable now, so the old
    5-minute grid's rounding is gone - instead of arming a reminder
    nothing will fire for (the born-ack would swallow it silently)."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot, prefill=_provider(0, "09:00"))
    _set_anchor(editor, jdatetime.date(1404, 7, 18))
    _tick(editor)
    assert editor.reminder() == {"days_before": 0, "time": "14:04"}
    assert editor.reminder_hint_label.text() != REMINDER_PAST_HINT
    assert not editor.reminder_hint_label.isHidden()


def test_the_roll_past_midnight_dissolves_the_prefill(qtbot, monkeypatch):
    """23:59 plus one minute is tomorrow: the roll would land the fire date
    outside today, so no firable slot is left and the inherited pair
    dissolves - an unchecked box on a live date is the honest verdict there,
    unlike a dead DATE which keeps the pair and warns."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59, 30),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot, prefill=_provider(0, "09:00"))
    _set_anchor(editor, jdatetime.date(1404, 7, 18))
    assert not editor.reminder_checkbox.isChecked()
    assert editor.reminder() is None


def test_the_living_prefill_shrinks_the_lead_and_keeps_the_clock(qtbot, monkeypatch):
    """The clock is the half of the habit the user keeps: a fire date the
    date move pushed behind today is fixed by the lead first, to the
    largest preset lead that still fires - not snapped to «همان روز» when
    more lead still fits."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot, prefill=_provider(7, "00:00"))
    _set_anchor(editor, jdatetime.date(1404, 7, 25))
    _tick(editor)
    # Lead 7 fires today at midnight (spent); lead 1 fires six days ahead.
    assert editor.reminder() == {"days_before": 1, "time": "00:00"}


def test_the_advance_reads_the_editors_own_clock(qtbot):
    """S7: the advance's clock is the editor's injectable seam, not the wall
    clock. A host (or a test) that pins ``_now`` to the inherited pair's own
    fire minute has spent it there, so the advance re-aims - the real clock
    still reads that fire as days ahead, and it used to win."""
    editor = _make_editor(qtbot, prefill=_provider(7, "10:30"))
    anchor = jdatetime.date.today() + jdatetime.timedelta(days=20)
    # Lead 7 fires 13 days out at 10:30: the seam's instant is that minute.
    fire_day = anchor - jdatetime.timedelta(days=7)
    editor._now = lambda: datetime.datetime.combine(
        fire_day.togregorian(), datetime.time(10, 30))
    _set_anchor(editor, anchor)
    _tick(editor)
    # The lead shrinks to the largest preset that still fires, clock kept.
    assert editor.reminder() == {"days_before": 1, "time": "10:30"}


def test_a_pair_live_at_the_seam_stays_put(qtbot):
    """The seam is the ONE clock: an instant before the pair's fire keeps it
    verbatim even though the real clock has long passed that fire time - the
    advance never re-aims a pair that is still ahead of the editor's own
    clock."""
    editor = _make_editor(qtbot, prefill=_provider(0, "00:00"))
    anchor = jdatetime.date.today()
    editor._now = lambda: datetime.datetime.combine(
        (anchor - jdatetime.timedelta(days=5)).togregorian(),
        datetime.time(9, 0))
    _set_anchor(editor, anchor)
    _tick(editor)
    assert editor.reminder() == {"days_before": 0, "time": "00:00"}


def test_the_stored_daily_flag_does_not_ride_the_add_prefill(qtbot, monkeypatch):
    """E1: the habit is the lead and the clock. The stored daily flag is
    ignored on Add, so a ticked reminder lands as a plain one even when the
    last save was a chain."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot, prefill=_provider(14, "23:59", daily=True))
    _set_anchor(editor, jdatetime.date(1404, 7, 21))
    _tick(editor)
    assert REMINDER_DAILY_FIELD not in editor.reminder()
    assert editor.reminder() == {"days_before": 1, "time": "23:59"}
    assert not editor.daily_checkbox.isChecked()


def test_the_advance_follows_a_date_change(qtbot, monkeypatch):
    """The prefill is alive across the flow: a date moved under a still-
    untouched pair re-aims with it, so the fire lands in the offered future
    instead of saving a silently born-acked reminder."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot, prefill=_provider(0, "09:00"))
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 23), prefill_last_reminder=True)
    _tick(editor)
    assert editor.reminder() == {"days_before": 0, "time": "09:00"}
    editor.set_date_selector_visible(True, jdatetime.date(1404, 7, 18))
    assert editor.reminder() == {"days_before": 0, "time": "14:04"}


def test_the_living_prefill_on_a_recurring_event_fires_this_round(qtbot, monkeypatch):
    """A yearly series anchored on today has its round today: the inherited
    pair whose fire time already passed is advanced into a slot that still
    fires THIS round, instead of the born-ack skipping it to next year."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot, prefill=_provider(0, "00:00"))
    editor.set_data("متن", RECURRENCE_YEARLY, False,
                    anchor=jdatetime.date(1404, 7, 18), prefill_last_reminder=True)
    _tick(editor)
    assert editor.reminder() == {"days_before": 0, "time": "14:04"}
    assert "یادآوری: " in editor.reminder_hint_label.text()


def test_a_user_pick_stops_the_advance(qtbot, monkeypatch):
    """Once the user picks a value of their own the exact pair is theirs,
    spent or not: later date changes never rewrite it - the gating hides
    what cannot fire and the hint says so instead."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot, prefill=_provider(1, "09:00"))
    editor.set_date_selector_visible(True, jdatetime.date(1404, 7, 19))
    editor.set_data("متن", RECURRENCE_NONE, False, prefill_last_reminder=True)
    _tick(editor)
    # The advance did its work on the untouched pair.
    assert editor.reminder() == {"days_before": 0, "time": "09:00"}
    # A pick of the user's own - the values freeze at what they chose, and
    # the spent fire reads as the past verdict instead of being re-aimed.
    _chip_for(editor, 1).setChecked(True)
    assert editor.reminder() == {"days_before": 1, "time": "09:00"}
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    # Later date changes never rewrite the frozen pair either.
    editor.set_date_selector_visible(True, jdatetime.date(1404, 7, 25))
    assert editor.reminder() == {"days_before": 1, "time": "09:00"}


def test_the_past_gate_restores_a_ticked_pair(qtbot, monkeypatch):
    """A date no lead can reach switches a ticked reminder off and disabled
    at a defined dead end; a later move to a live day restores the tick and
    the pair verbatim - the gate remembered them, the advance never rewrote
    the pair."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot, prefill=_provider(1, "09:00"))
    _set_anchor(editor, jdatetime.date(1404, 7, 28))
    _tick(editor)
    assert editor.reminder() == {"days_before": 1, "time": "09:00"}
    editor.set_date_selector_visible(True, jdatetime.date(1404, 7, 17))
    assert not editor.reminder_checkbox.isEnabled()
    assert not editor.reminder_checkbox.isChecked()
    assert editor.reminder() is None
    editor.set_date_selector_visible(True, jdatetime.date(1404, 7, 28))
    assert editor.reminder_checkbox.isChecked()
    assert editor.reminder() == {"days_before": 1, "time": "09:00"}
    hint = editor.reminder_hint_label.text()
    assert "یادآوری: " in hint
    assert hint != REMINDER_PAST_HINT


def test_the_edit_flow_never_advances(qtbot, monkeypatch):
    """The advance belongs to the inherited prefill alone: an event's own
    reminder is the user's stored shape and survives every date change
    verbatim, spent or not."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=jdatetime.date(1404, 7, 19),
                    reminder={"days_before": 1, "time": "09:00"})
    assert editor.reminder() == {"days_before": 1, "time": "09:00"}
    editor.set_date_selector_visible(True, jdatetime.date(1404, 7, 25))
    assert editor.reminder() == {"days_before": 1, "time": "09:00"}


# --- the gating (hide, don't dim) ------------------------------------------------------


def _freeze_editor_clock(monkeypatch, now, today=None):
    """Pin the wall clock the gating reads. The module's ``datetime`` name is
    swapped for a stand-in exposing ``datetime.now``; ``date``/``timedelta``
    stay the real classes, and jdatetime's today stays real so every anchor
    in these tests can stay relative to the real day. The advance reads both
    the clock and the day, so its tests pass ``today`` to pin the pair to
    one instant - anchors then spell absolute Jalali dates."""
    fake_datetime = SimpleNamespace(now=lambda: now)
    monkeypatch.setattr("ui.widgets.event_input.datetime",
                        SimpleNamespace(datetime=fake_datetime, date=datetime.date,
                                        timedelta=datetime.timedelta))
    if today is not None:
        monkeypatch.setattr("ui.widgets.event_input.jdatetime.date.today",
                            lambda: today)


def test_leads_that_overshoot_into_the_past_hide(qtbot):
    """An occurrence two days out spends every lead that reaches back past
    today: the chip hides outright - a dimmed row invites a pick that
    arms nothing - while «همان روز» and the day-before stay listed, and
    «…» covers the lead 2 the presets do not spell."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=2))
    assert not _chip_for(editor, 0).isHidden()
    assert not _chip_for(editor, 1).isHidden()
    assert _chip_for(editor, 7).isHidden()
    assert not editor.lead_picker._custom_chip.isHidden()


def test_a_recurring_occurrence_keeps_every_chip_listed(qtbot):
    """A yearly event anchored on a past day fires on next year's round, so
    no lead reaches back past today - the engine's clamping is the gate, not
    the anchor's own date."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_YEARLY, False, anchor=jdatetime.date(1404, 1, 1))
    assert all(not chip.isHidden() for chip in editor.lead_picker._chips.values())


def test_a_recurring_round_that_is_close_keeps_every_chip(qtbot, monkeypatch):
    """S11: a spent lead on a recurring event arms for the next round, so
    no date imposes a ceiling there - a monthly round two days out keeps
    the week chip the one-time twin of the same date hides, and «…» stays
    for the leads the presets do not cover."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    close = jdatetime.date(1404, 7, 20)  # two days out
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=close)
    assert not _chip_for(editor, 0).isHidden()
    assert not _chip_for(editor, 1).isHidden()
    assert _chip_for(editor, 7).isHidden()
    assert not editor.lead_picker._custom_chip.isHidden()
    for mode in (RECURRENCE_MONTHLY, RECURRENCE_YEARLY):
        editor.set_data("متن", mode, False, anchor=close)
        assert all(not chip.isHidden()
                   for chip in editor.lead_picker._chips.values()), mode
        assert not editor.lead_picker._custom_chip.isHidden(), mode


def test_a_recurring_stepper_stops_at_the_engine_range_without_a_notice(
        qtbot, monkeypatch):
    """S11: the recurring cap is the engine's own range - the stepper stops
    at 30 and the ceiling notice never speaks there, because no date
    imposed a ceiling (a spent lead arms for the next round)."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_MONTHLY, False,
                    anchor=jdatetime.date(1404, 7, 20),
                    reminder={"days_before": 29, "time": "09:00"})
    picker = editor.lead_picker
    assert picker._firable_ceiling() == REMINDER_MAX_DAYS_BEFORE
    picker._plus_button.click()
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    # A4: the button stays live at the range's top; a press there is
    # refused, and with no date-imposed ceiling nothing speaks.
    assert picker._plus_button.isEnabled()
    picker._plus_button.click()
    assert picker.value() == REMINDER_MAX_DAYS_BEFORE
    assert picker.limit_message() is None
    assert editor.reminder_hint_label.text() != lead_limit_message(
        REMINDER_MAX_DAYS_BEFORE)


def test_a_recurrence_flip_keeps_the_selected_lead(qtbot, monkeypatch):
    """S11: the chip set follows the recurrence live and never touches the
    picked value - the held chip stays listed in both directions (a spent
    lead on the one-time side, simply a valid one on a recurring side)."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 18),
                    reminder={"days_before": 7, "time": "09:00"})
    assert editor.lead_picker.value() == 7
    assert not _chip_for(editor, 7).isHidden()
    assert _chip_for(editor, 1).isHidden()
    editor.recurrence_combo.setCurrentIndex(1)  # monthly
    assert editor.recurrence() == RECURRENCE_MONTHLY
    assert editor.lead_picker.value() == 7
    assert all(not chip.isHidden()
               for chip in editor.lead_picker._chips.values())
    editor.recurrence_combo.setCurrentIndex(0)  # back to one-time
    assert editor.recurrence() == RECURRENCE_NONE
    assert editor.lead_picker.value() == 7
    assert not _chip_for(editor, 7).isHidden()
    assert _chip_for(editor, 1).isHidden()


def test_the_next_round_fire_is_marked_as_such(qtbot, monkeypatch):
    """S11: a spent lead on a monthly round fires next month, and the
    summary names that date with «(دوره بعد)» after it - the reader knows
    the reminder is armed for a later round, where the one-time twin of
    the same pair reads the plain past verdict."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    next_round = jdatetime.date(1404, 8, 13)
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_MONTHLY, False,
                    anchor=jdatetime.date(1404, 7, 20),
                    reminder={"days_before": 7, "time": "09:00"})
    expected = (f"یادآوری: {format_jalali_long(next_round, with_weekday=False)}"
                f" (دوره بعد)، ساعت\u00a0۰۹:۰۰")
    assert editor.reminder_hint_label.text() == expected
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 20),
                    reminder={"days_before": 7, "time": "09:00"})
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT


def test_the_selected_chip_refuses_to_hide(qtbot, monkeypatch):
    """The picker's own value must stay readable: even a spent selected lead
    keeps its chip visible - the summary line carries its verdict
    instead - while the rest of its spent peers hide."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today(),
                    reminder={"days_before": 7, "time": "09:00"})
    assert editor.lead_picker.value() == 7
    assert not _chip_for(editor, 7).isHidden()
    assert _chip_for(editor, 1).isHidden()
    # The verdict for the held pair reads on the summary line, not on a
    # vanished control.
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT


def test_the_stepper_is_never_gated(qtbot):
    """The stepper always holds a whole value in range: a dead date spends
    every preset chip but the stepper's own readout stays reachable, so
    the stored lead stays readable on any day."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1),
                    reminder={"days_before": 5, "time": "09:00"})
    assert all(chip.isHidden() for chip in editor.lead_picker._chips.values())
    assert not editor.lead_picker._stepper.isHidden()
    assert editor.lead_picker._custom_chip.isChecked()


def test_the_clock_is_never_gated_against_the_wall_clock(qtbot, monkeypatch):
    """Any minute of the day is a real choice: the field never dims - a fire
    time behind the clock reads the summary's past wording instead of a
    locked control."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=jdatetime.date.today(),
                    reminder={"days_before": 0, "time": "00:00"})
    assert editor.time_field.isEnabled()
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT


def test_the_past_verdict_reads_the_error_red_on_every_copy(qtbot, monkeypatch):
    """The summary line's tone rides the verdict: the past-time wording
    paints the shared error red on every copy the shape holds (the compact
    card's two page labels), and a live wording paints the primary text
    color again - the hint is content, not chrome - one flip re-themes
    once, so a re-wording never leaves a stale tone."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=jdatetime.date.today(),
                    reminder={"days_before": 0, "time": "00:00"})
    red = f"color: {error_color(APP_CONFIG.get_current_palette())}"
    plain = f"color: {APP_CONFIG.get_current_palette()['TEXT_COLOR']}"
    for label in (editor.reminder_hint_label, editor._subpage_summary_label):
        assert label.styleSheet().startswith(red)
    # A live wording flips the tone back to the content color.
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=1),
                    reminder={"days_before": 0, "time": "00:00"})
    for label in (editor.reminder_hint_label, editor._subpage_summary_label):
        assert label.styleSheet().startswith(plain)


def test_a_fire_date_ahead_keeps_the_whole_clock_open(qtbot):
    """The wall clock only constrains a today fire: tomorrow's reminder may
    start at midnight - the field stays open and the summary names the
    fire."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=1),
                    reminder={"days_before": 0, "time": "00:00"})
    assert editor.time_field.isEnabled()
    assert editor.time_field.time() == "00:00"
    assert editor.reminder_hint_label.text() != REMINDER_PAST_HINT


def test_a_stored_reminder_on_a_dead_one_time_is_switched_off(qtbot):
    """The stored reminder cannot fire on a past one-time date, so the editor
    opens gated: the box off and disabled, the stored shape still held by
    the pickers for an exact restore."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1),
                    reminder={"days_before": 0, "time": "09:00"})
    assert not editor.reminder_checkbox.isEnabled()
    assert not editor.reminder_checkbox.isChecked()
    assert editor.reminder() is None
    assert editor.lead_picker.value() == 0
    assert editor.time_field.time() == "09:00"


def test_the_dead_prefill_is_switched_off_and_restored(qtbot):
    """A dead date inherits the last saved reminder, then the gate switches
    it off and disables the box - arming a pair nothing can fire would only
    be born-acknowledged - while the pickers keep it for the restore."""
    editor = _make_editor(qtbot, prefill=lambda: {"days_before": 1, "time": "09:05"})
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1),
                    prefill_last_reminder=True)
    assert not editor.reminder_checkbox.isEnabled()
    assert not editor.reminder_checkbox.isChecked()
    assert editor.reminder() is None
    assert editor.lead_picker.value() == 1
    assert editor.time_field.time() == "09:05"


def test_the_ticked_checkbox_is_remembered_through_the_past_move(qtbot):
    """Ticking a reminder on a future day and moving to a past one gates the
    box off and disabled, and moving back restores the tick and the pickers
    exactly - the user's act is remembered, not rewritten."""
    editor = _make_editor(qtbot)
    editor.set_date_selector_visible(
        True, jdatetime.date.today() + jdatetime.timedelta(days=3))
    editor.reminder_checkbox.setChecked(True)
    _chip_for(editor, 1).setChecked(True)
    editor.set_date_selector_visible(
        True, jdatetime.date.today() - jdatetime.timedelta(days=3))
    assert not editor.reminder_checkbox.isEnabled()
    assert not editor.reminder_checkbox.isChecked()
    editor.set_date_selector_visible(
        True, jdatetime.date.today() + jdatetime.timedelta(days=3))
    assert editor.reminder_checkbox.isEnabled()
    assert editor.reminder_checkbox.isChecked()
    assert editor.reminder() == {"days_before": 1, "time": "09:00"}


def test_the_past_date_gate_carries_no_red_line(qtbot):
    """A1: the gate's verdict is the two intent boxes switched off and
    disabled - no red line above the buttons in either editor shape. The
    label (and its wording) is gone from the widget entirely, so nothing
    can resurrect it as a hidden row that still spends height."""
    yesterday = jdatetime.date.today() - jdatetime.timedelta(days=1)
    for kwargs in ({}, {"reminder_single_line": True}):
        editor = EventInputWidget(**kwargs)
        qtbot.addWidget(editor)
        editor.set_data("متن", RECURRENCE_NONE, True, anchor=yesterday,
                        reminder={"days_before": 2, "time": "09:00"})
        assert not hasattr(editor, "past_date_hint_label")
        assert not editor.reminder_checkbox.isChecked()
        assert not editor.reminder_checkbox.isEnabled()
        assert not editor.remove_after_finish_checkbox.isChecked()
        assert not editor.remove_after_finish_checkbox.isEnabled()
        # The reminder's own summary line stays quiet: the box is off.
        assert editor.reminder_hint_label.isHidden()


def test_a_past_one_time_save_drops_the_unfireable_reminder(qtbot):
    """Save on a dead one-time stores no reminder and no auto-delete: the
    gate switched both off, and saving keeps them off - a stored reminder
    that could never fire is silently dropped on this edit by design."""
    editor = _make_editor(qtbot, prefill=_provider(1, "09:05"))
    editor.set_data("متن", RECURRENCE_NONE, True,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1),
                    prefill_last_reminder=True)
    assert not editor.remove_after_finish_checkbox.isChecked()
    seen = []
    editor.saved.connect(lambda *args: seen.append(args))
    editor._on_save()
    assert seen == [("متن", RECURRENCE_NONE, False, None)]


def test_saving_a_past_one_time_keeps_the_text_rule_only(qtbot):
    """S2's first rule: a past date saves as it always did - the text is
    the only gate, and neither gated box blocks or rewrites the save."""
    editor = _make_editor(qtbot)
    editor.set_data("", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert not editor.save_button.isEnabled()
    editor.text_edit.setPlainText("متن")
    assert editor.save_button.isEnabled()
    seen = []
    editor.saved.connect(lambda *args: seen.append(args))
    editor._on_save()
    assert seen == [("متن", RECURRENCE_NONE, False, None)]


def test_a_time_behind_the_clock_today_is_not_past_dated(qtbot, monkeypatch):
    """Only a past DATE counts: a reminder whose fire time already passed
    earlier today keeps its tick and its enabled box, and the summary line
    carries the past-time wording instead of the gate."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today())
    editor.reminder_checkbox.setChecked(True)
    editor.time_field.set_time("00:00")
    editor._update_reminder_hint()
    assert editor.reminder_checkbox.isEnabled()
    assert editor.reminder_checkbox.isChecked()
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT


def test_the_past_gate_re_evaluates_on_the_day_rollover(qtbot, monkeypatch):
    """An editor left open across midnight re-derives the gate on the next
    minute tick: yesterday's live today becomes a past date and both boxes
    switch off without a reopen."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=today)
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=today)
    editor.reminder_checkbox.setChecked(True)
    editor.remove_after_finish_checkbox.setChecked(True)
    assert editor.reminder_checkbox.isEnabled()
    # Midnight passes under the open editor; the child timer calls the same
    # refresh.
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 11, 0, 1),
                         today=today + jdatetime.timedelta(days=1))
    editor._update_reminder_hint()
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.reminder_checkbox.isEnabled()
    assert not editor.remove_after_finish_checkbox.isChecked()
    assert not editor.remove_after_finish_checkbox.isEnabled()


def test_the_daily_flag_rides_the_past_gate_restore(qtbot):
    """The gate's snapshot restores the reminder's tick, lead and clock; the
    daily flag lives in its own box and travels with them - hidden while
    gated, ticked again on the way back."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1),
                    reminder=_daily(2, "09:00"))
    assert not editor.reminder_checkbox.isChecked()
    assert editor.daily_checkbox.isChecked()
    assert editor.daily_row.isHidden()
    editor.set_date_selector_visible(
        True, jdatetime.date.today() + jdatetime.timedelta(days=2))
    assert editor.reminder() == {"days_before": 2, "time": "09:00",
                                 "daily": True}
    assert not editor.daily_row.isHidden()


def test_moving_the_date_forward_re_enables_the_checkbox(qtbot):
    """The verdict re-derives on every input: the same dead editor opens up
    the moment the picked date lands on a live day."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert not editor.reminder_checkbox.isEnabled()
    editor.set_date_selector_visible(True, jdatetime.date.today() + jdatetime.timedelta(days=10))
    assert editor.reminder_checkbox.isEnabled()
    assert editor.reminder_hint_label.isHidden()


def test_a_visible_date_selector_installs_before_the_reminder_loads(qtbot):
    """The manager's editor keeps its date row visible: reloading it with a
    live date must move the row before the reminder gate and baseline read
    it, or the stale previous day gates the incoming reminder off."""
    editor = _make_editor(qtbot)
    today = jdatetime.date.today()
    past = today - jdatetime.timedelta(days=5)
    live = today + jdatetime.timedelta(days=10)
    editor.set_date_selector_visible(True, past)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=past)
    assert not editor.reminder_checkbox.isEnabled()

    editor.set_data("متن", RECURRENCE_NONE, False, anchor=live,
                    reminder={"days_before": 0, "time": "10:30"})
    assert editor.event_date() == live
    assert editor.reminder_checkbox.isEnabled()
    assert editor.reminder_checkbox.isChecked()
    assert editor.reminder() == {"days_before": 0, "time": "10:30"}


def test_installing_the_visible_date_precedes_the_recurrence_gate(qtbot):
    """The date row is installed before the recurrence combo write too: a
    mode change fires currentIndexChanged -> _on_recurrence_changed, whose
    hint refresh runs the past-date gate. Against the stale previous date a
    one-time incoming event would gate the reminder off and snapshot it
    unchecked, then restore that snapshot after the new live date lands."""
    editor = _make_editor(qtbot)
    today = jdatetime.date.today()
    past = today - jdatetime.timedelta(days=5)
    live = today + jdatetime.timedelta(days=10)
    editor.set_date_selector_visible(True, past)
    editor.set_data("رویداد ماهانه", RECURRENCE_MONTHLY, False, anchor=past)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=live,
                    reminder={"days_before": 0, "time": "10:30"})
    assert editor.event_date() == live
    assert editor.reminder_checkbox.isChecked()
    assert editor.reminder() == {"days_before": 0, "time": "10:30"}
    assert editor._reminder_baseline is not None
    assert editor._reminder_baseline[2] == {"days_before": 0, "time": "10:30"}


def test_a_recurrence_flip_un_deads_a_past_one_time(qtbot):
    """A monthly series on a past day still has next month's round: the flip
    re-derives the verdict, the checkbox wakes up and the gate lifts."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert not editor.reminder_checkbox.isEnabled()
    editor.set_data("متن", RECURRENCE_MONTHLY, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert editor.reminder_checkbox.isEnabled()


# --- the auto-delete gate (a dead one-time's own checkbox verdict) -------------------


def test_a_dead_one_time_disables_an_unchecked_auto_delete(qtbot):
    """Auto-delete sweeps a one-time event the moment its day has passed,
    and the save's own store change triggers that sweep - so on a dead date
    the unchecked box disables itself: checking it there would only arm a
    deletion the save itself performs."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert not editor.remove_after_finish_checkbox.isEnabled()


def test_a_stored_dead_auto_delete_is_switched_off_and_remembered(qtbot):
    """A stored auto-delete on a past one-time is gated off and disabled -
    keeping it would arm a sweep that already applies - and the flag comes
    back on a live date. Today itself is not dead: tonight's sweep is the
    feature working."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, True,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert not editor.remove_after_finish_checkbox.isEnabled()
    assert not editor.remove_after_finish_checkbox.isChecked()
    editor.set_data("متن", RECURRENCE_NONE, True, anchor=jdatetime.date.today())
    assert editor.remove_after_finish_checkbox.isEnabled()
    assert editor.remove_after_finish_checkbox.isChecked()


def test_a_date_move_un_deads_the_auto_delete_box(qtbot):
    """The verdict re-derives with the picked date: a box the dead date
    greyed out wakes the moment the date moves to a live day, without a
    reopen."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert not editor.remove_after_finish_checkbox.isEnabled()
    editor.set_date_selector_visible(
        True, jdatetime.date.today() + jdatetime.timedelta(days=1))
    assert editor.remove_after_finish_checkbox.isEnabled()


def test_a_recurrence_flip_keeps_the_auto_delete_verdicts(qtbot):
    """Recurring events never expire, so the flip keeps the box disabled
    and unchecked; flipping back to a live one-time re-opens it."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert not editor.remove_after_finish_checkbox.isEnabled()
    editor.set_data("متن", RECURRENCE_MONTHLY, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1))
    assert not editor.remove_after_finish_checkbox.isEnabled()
    assert not editor.remove_after_finish_checkbox.isChecked()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=1))
    assert editor.remove_after_finish_checkbox.isEnabled()


@pytest.mark.parametrize("single_line", [False, True])
def test_the_auto_delete_tick_survives_a_recurrence_flip(qtbot, single_line):
    """S2: the auto-delete box keeps ONE remembered intent across both
    gates - the recurrence flip and the past-date verdict.

    A repeating event never expires and a one-time date behind today is
    already spent, so neither affords the tick: the box reads off and
    disabled there. The user's tick is not lost with it - flipping back to
    «بدون تکرار», or moving the date forward, shows it again exactly as
    they left it, and an untick rides the same paths just as faithfully.
    """
    host = QWidget()
    editor = _editor_in_host(qtbot, host, reminder_single_line=single_line)
    host.activateWindow()
    QApplication.processEvents()
    box = editor.remove_after_finish_checkbox
    live = jdatetime.date.today() + jdatetime.timedelta(days=3)
    past = jdatetime.date.today() - jdatetime.timedelta(days=1)

    def tick():
        QTest.mouseClick(box, Qt.MouseButton.LeftButton)
        QApplication.processEvents()

    def flip(index):
        editor.recurrence_combo.setCurrentIndex(index)
        QApplication.processEvents()

    def move(jdate):
        editor.set_date_selector_visible(True, jdate)
        QApplication.processEvents()

    editor.set_data("متن", RECURRENCE_NONE, False, anchor=live)
    QApplication.processEvents()
    assert box.isEnabled()
    assert not box.isChecked()
    # Tick, monthly, back: the flip takes the box off and disabled, and
    # the return to a live one-time restores the tick.
    tick()
    assert box.isChecked()
    flip(1)
    assert editor.recurrence() == RECURRENCE_MONTHLY
    assert not box.isEnabled()
    assert not box.isChecked()
    flip(0)
    assert box.isEnabled()
    assert box.isChecked()
    # Tick, past date, monthly, future date, one-time: the dead date
    # takes the tick down, and the recurrence flip does not spend it.
    move(past)
    assert not box.isEnabled()
    assert not box.isChecked()
    flip(1)
    assert not box.isEnabled()
    assert not box.isChecked()
    move(live)
    assert not box.isEnabled()
    assert not box.isChecked()
    flip(0)
    assert box.isEnabled()
    assert box.isChecked()
    # Tick, monthly, past date, one-time: the dead one-time keeps the
    # tick remembered behind the disabled pair, and the future date
    # brings it back.
    flip(1)
    move(past)
    flip(0)
    assert not box.isEnabled()
    assert not box.isChecked()
    move(live)
    assert box.isEnabled()
    assert box.isChecked()
    # The untick rides the same paths: nothing resurrects it.
    tick()
    assert not box.isChecked()
    flip(1)
    flip(0)
    assert box.isEnabled()
    assert not box.isChecked()
    move(past)
    move(live)
    assert box.isEnabled()
    assert not box.isChecked()
    # The saved payload is the state the box shows: a live one-time
    # carries the tick, a dead one carries the gated-off value.
    saved = []
    editor.saved.connect(lambda *args: saved.append(args))
    tick()
    assert box.isChecked()
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert saved[-1][2] is True
    move(past)
    assert not box.isChecked()
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert saved[-1][2] is False


# --- the daily chain («هر روز یادآوری کن») --------------------------------------------


def _daily(days, hhmm):
    return {"days_before": days, "time": hhmm, "daily": True}


def test_the_daily_row_names_the_span_it_repeats_over(qtbot):
    """The switch's second line spells the chain's span - the shared
    daily-span wording - and hides for a same-day lead, which has nothing
    to repeat."""
    row = DailySwitchRow()
    qtbot.addWidget(row)
    row.set_span(2)
    assert not row.span_line.isHidden()
    assert row.span_line.text() == "از ۲ روز قبل تا روز رویداد"
    assert row.span_line.text() == daily_span_label(2)
    row.set_span(0)
    assert row.span_line.isHidden()
    row.set_span(None)
    assert row.span_line.isHidden()


def test_the_daily_row_lives_on_the_compact_sub_page(qtbot):
    """The compact card keeps the toggle inside the pickers' sub-page - the
    reminder's whole shape (lead, clock, repeat) is picked there, all of it
    inside the shared panel."""
    editor = _make_editor(qtbot)
    page = editor._reminder_page
    assert editor.lead_panel.layout().indexOf(editor.daily_row) >= 0
    assert page.layout().indexOf(editor.lead_panel) >= 0
    assert editor._reminder_home_page.layout().indexOf(editor.daily_row) < 0


def test_an_off_reminder_hides_the_daily_row_keeping_its_state(qtbot):
    """No reminder, nothing to repeat: the row hides and keeps its tick, so
    re-checking the reminder re-opens the remembered intent. (The one tick
    a hide does claim is the same-day pair - a «همان روز» reminder cannot
    repeat, and its flag dies with the hide.)"""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3))
    assert not editor.reminder_checkbox.isChecked()
    assert editor.daily_row.isHidden()
    # The hide is not a verdict on the flag itself: the tick survives.
    editor.daily_checkbox.setChecked(True)
    assert editor.daily_checkbox.isChecked()
    # With a lead that has days, re-checking the reminder re-opens the row
    # with the remembered intent.
    _chip_for(editor, 1).setChecked(True)
    editor.reminder_checkbox.setChecked(True)
    assert not editor.daily_row.isHidden()
    assert editor.daily_checkbox.isChecked()


def test_the_wide_daily_row_waits_for_a_lead_with_days(qtbot):
    """The resting segment is «همان روز», so the row stays hidden even with
    the reminder on - a same-day reminder has no days to repeat over. A
    segment click with days re-derives the gate and shows the row."""
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3))
    editor.reminder_checkbox.setChecked(True)
    assert editor.daily_row.isHidden()
    _chip_for(editor, 1).setChecked(True)
    assert not editor.daily_row.isHidden()


def test_a_same_day_reminder_hides_the_daily_row_and_unchecks_it(qtbot):
    """A «همان روز» reminder has no days to repeat over: the flag dies with
    the hide, the same verdict a recurrence flip gives auto-delete - and a
    forced tick cannot survive the gate."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3))
    editor.reminder_checkbox.setChecked(True)
    assert editor.daily_row.isHidden()
    editor.daily_checkbox.setChecked(True)
    assert not editor.daily_checkbox.isChecked()
    _chip_for(editor, 1).setChecked(True)
    editor.daily_checkbox.setChecked(True)
    assert not editor.daily_row.isHidden()
    assert editor.daily_checkbox.isChecked()
    # Back to «همان روز»: the tick dies with the hide.
    _chip_for(editor, 0).setChecked(True)
    assert editor.daily_row.isHidden()
    assert not editor.daily_checkbox.isChecked()


def test_a_dead_one_time_hides_the_daily_row_keeping_its_state(qtbot):
    """A chain over an occurrence no reminder can ever reach is spent: the
    row hides but a stored flag stays ticked - unchecking is not the
    editor's job there."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() - jdatetime.timedelta(days=1),
                    reminder=_daily(2, "09:00"))
    assert editor.daily_checkbox.isChecked()
    assert editor.daily_row.isHidden()
    # The date move to a live day re-derives the verdict in place.
    editor.set_date_selector_visible(
        True, jdatetime.date.today() + jdatetime.timedelta(days=2))
    assert not editor.daily_row.isHidden()


def test_the_span_line_rides_the_picked_lead(qtbot):
    """The second line re-words with every lead change: a silent write
    through ``set_value`` is not a user pick, so the refresh runs manually
    here - the editor's own drivers (segment click, field write) run it."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3))
    editor.reminder_checkbox.setChecked(True)
    _chip_for(editor, 1).setChecked(True)
    assert editor.daily_row.span_line.text() == "از ۱ روز قبل تا روز رویداد"
    editor.lead_picker.set_value(7)
    editor._update_reminder_hint()
    assert editor.daily_row.span_line.text() == "از ۱ هفته قبل تا روز رویداد"


def test_reminder_carries_the_daily_flag_only_when_ticked(qtbot):
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3))
    editor.reminder_checkbox.setChecked(True)
    _chip_for(editor, 1).setChecked(True)
    editor.time_field.set_time("09:00")
    assert editor.reminder() == {"days_before": 1, "time": "09:00"}
    editor.daily_checkbox.setChecked(True)
    assert editor.reminder() == {"days_before": 1, "time": "09:00", "daily": True}


def test_a_stored_daily_reminder_round_trips_through_the_editor(qtbot):
    """An edit shows the event's own chain: the switch reads ticked; the
    plain neighbor next door reads unticked; a removed reminder unticks
    both."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False, reminder=_daily(2, "09:00"))
    assert editor.daily_checkbox.isChecked()
    assert editor.reminder() == _daily(2, "09:00")
    editor.set_data("متن", RECURRENCE_NONE, False,
                    reminder={"days_before": 2, "time": "09:00"})
    assert not editor.daily_checkbox.isChecked()
    editor.set_data("متن", RECURRENCE_NONE, False, reminder=None)
    assert not editor.reminder_checkbox.isChecked()
    assert not editor.daily_checkbox.isChecked()


def test_the_pill_summary_prefixes_the_daily_mark(qtbot):
    """The compact card's pill summarizes the reminder's shape - the chain
    is part of it: «هر روز، ۲ روز قبل، ۰۹:۰۰»."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                    reminder=_daily(2, "09:00"))
    pill = editor._reminder_pill
    assert "هر روز" in pill.caption_label.text()
    assert "یادآوری: هر روز" in pill.accessibleName()


def test_the_pill_caption_reads_the_short_daily_form(qtbot):
    """A daily chain's full wording clips at the card's fixed width: the
    caption rides the short form and the full wording rides the
    accessible name."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                    reminder=_daily(7, "09:00"))
    pill = editor._reminder_pill
    full = reminder_summary_text(_daily(7, "09:00"))
    assert pill.caption_label.text() == "هر روز · ۱ هفته"
    assert pill.accessibleName() == f"یادآوری: {full}"


def test_the_plain_pill_caption_is_its_own_full_wording(qtbot):
    """A plain reminder's full form already fits: the caption is the
    summary wording itself and the accessible name prefixes it."""
    editor = _make_editor(qtbot)
    today = jdatetime.date.today()
    occurrence = today + jdatetime.timedelta(days=3)
    reminder = {"days_before": 2, "time": "09:00"}
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=occurrence, reminder=reminder)
    pill = editor._reminder_pill
    full = reminder_summary_text(reminder)
    assert pill.caption_label.text() == full
    assert pill.accessibleName() == f"یادآوری: {full}"


@pytest.mark.parametrize("reminder", [
    {"days_before": 2, "time": "09:00"},
    {"days_before": 0, "time": "09:00"},
    _daily(7, "09:00"),
])
def test_the_compact_pill_carries_no_hover_wording(qtbot, reminder):
    """S6: the pill sits beside the summary line that already words the
    reminder, so a hover would only repeat it - the pill carries no
    tooltip at all, in every reminder shape (plain, same-day, daily
    chain), and the live wording stays on the accessible name. The
    manager's chip has no summary line beside it and keeps its own full
    sentence (pinned in ``test_new_windows``)."""
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                    reminder=reminder)
    pill = editor._reminder_pill
    assert not hasattr(pill, "_tooltip_text")
    assert not hasattr(pill, "_init_hover_tooltip")
    assert pill.toolTip() == ""
    assert pill.accessibleName() == f"یادآوری: {reminder_summary_text(reminder)}"


def test_the_eliding_caption_paints_the_elided_text(qtbot):
    """Paint-time elision: the visible caption is the elided form the
    assigned width forces, while ``text()`` keeps the full wording for
    the tooltip and the accessible name.

    The paint opens the line with an explicit base mark (RLM under RTL,
    LRM under LTR): a digits-led caption would otherwise leave the
    paragraph base to the platform. The mark is zero-width and
    display-only - ``text()`` stays clean - so the reference draw carries
    it and a mark-free reference must paint differently. Which mark is
    load-bearing is pinned where the two bases genuinely split: the
    manager counter's Persian wordings (``test_new_windows``)."""
    label = _ElidingLabel()
    qtbot.addWidget(label)
    font = QFont()
    font.setPixelSize(12)
    label.set_measure_font(font)
    label.set_ink(QColor(0, 0, 0))
    full = "abcdef ghij"
    label.setText(full)
    label.resize(46, 20)
    elided = QFontMetrics(font).elidedText(full, Qt.TextElideMode.ElideRight,
                                           label.width())
    assert elided != full          # the width genuinely forces the elision

    def reference(mark):
        expected = QPixmap(label.size())
        expected.fill(QColor(255, 255, 255))
        painter = QPainter(expected)
        painter.setFont(font)
        painter.setPen(QColor(0, 0, 0))
        alignment = QStyle.visualAlignment(label.layoutDirection(),
                                           Qt.AlignmentFlag.AlignLeft)
        painter.drawText(label.rect(),
                         alignment | Qt.AlignmentFlag.AlignVCenter,
                         mark + elided)
        painter.end()
        return expected.toImage()

    pixmap = QPixmap(label.size())
    pixmap.fill(QColor(255, 255, 255))
    # Children-only: the default DrawWindowBackground would wash the whole
    # rect with the palette's Window fill under the ink.
    label.render(pixmap, renderFlags=QWidget.RenderFlag.DrawChildren)
    rtl = label.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert pixmap.toImage() == reference("\u200f" if rtl else "\u200e")
    assert pixmap.toImage() != reference("")
    assert label.text() == full


def test_the_tab_walk_reaches_the_three_checkboxes(qtbot):
    """The editor's checkboxes are keyboard citizens in both shapes: the
    walk reaches the auto-delete, the reminder and the daily switch in
    creation order."""
    for reminder_single_line in (False, True):
        editor = EventInputWidget(reminder_single_line=reminder_single_line)
        qtbot.addWidget(editor)
        editor.set_data("متن", RECURRENCE_NONE, False,
                        anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                        reminder=_daily(2, "09:00"))
        editor.show()
        QApplication.processEvents()
        walk = []
        widget = editor
        while True:
            widget = widget.nextInFocusChain()
            if widget is editor:
                break
            walk.append(widget)
        assert editor.remove_after_finish_checkbox in walk
        assert editor.reminder_checkbox in walk
        assert editor.daily_row.checkbox in walk
        assert (walk.index(editor.remove_after_finish_checkbox)
                < walk.index(editor.reminder_checkbox)
                < walk.index(editor.daily_row.checkbox))


def test_a_daily_chain_hint_names_the_span_still_ahead(qtbot, monkeypatch):
    """Day 2 fired this morning: the summary names the span the chain still
    covers - «یادآوری: هر روز از {tomorrow} تا {the event day}، ساعت
    ۰۹:۰۰» - not the stored lead's spent fire and not the one-time past
    verdict, a mid-chain day never reads as if the reminder was lost. Both
    editor shapes build the wording through the one owner."""
    noon = datetime.datetime.combine(jdatetime.date.today().togregorian(),
                                     datetime.time(12, 0))
    _freeze_editor_clock(monkeypatch, noon)
    tomorrow = jdatetime.date.today() + jdatetime.timedelta(days=1)
    occurrence = jdatetime.date.today() + jdatetime.timedelta(days=2)
    for reminder_single_line in (False, True):
        editor = EventInputWidget(reminder_single_line=reminder_single_line)
        qtbot.addWidget(editor)
        editor.set_data("متن", RECURRENCE_NONE, False,
                        anchor=occurrence,
                        reminder=_daily(2, "09:00"))
        hint = editor.reminder_hint_label.text()
        assert hint == (f"یادآوری: {REMINDER_DAILY_TEXT} از {_jalali_day_month(tomorrow)}"
                        f" تا {_jalali_day_month(occurrence)}"
                        f"، ساعت\u00a0۰۹:۰۰")
        assert hint != REMINDER_PAST_HINT


def test_a_fully_spent_one_time_chain_reads_the_past_verdict(qtbot, monkeypatch):
    """Both chain days fired (yesterday and this morning): the whole chain
    is spent, and the one-time verdict says so - the same wording a plain
    reminder reads, no «بعدی» for a chain that cannot walk on."""
    noon = datetime.datetime.combine(jdatetime.date.today().togregorian(),
                                     datetime.time(12, 0))
    _freeze_editor_clock(monkeypatch, noon)
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today(),
                    reminder=_daily(1, "09:00"))
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT


def test_toggling_the_daily_switch_never_resizes_the_compact_card(qtbot):
    """The switch's toggle is height-neutral by design: the row stays
    visible either way (only the flag flips), so the sub-page's live
    content height never moves for it - on, off, and back, the card
    measures one height."""
    editor = _make_editor(qtbot)
    editor.show()
    QApplication.processEvents()
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                    reminder=_daily(2, "09:00"))
    editor._open_reminder_page()
    QApplication.processEvents()
    # The calendar host re-fits the overlay on the shape change the page
    # switch emits; the bare editor only moves when told.
    editor.resize(EDITOR_WIDTH_PX, editor.fitted_height(EDITOR_WIDTH_PX))
    QApplication.processEvents()
    settled = editor.fitted_height(EDITOR_WIDTH_PX)
    editor.daily_checkbox.setChecked(False)
    QApplication.processEvents()
    editor.daily_checkbox.setChecked(True)
    QApplication.processEvents()
    assert editor.fitted_height(EDITOR_WIDTH_PX) == settled
    assert editor.height() == settled





# --- the late-reminder save gate (G1) -------------------------------------------------


def _type_clock(editor, hhmm):
    """Type a whole clock through the field's two cells.

    The route a real keystroke takes: every cell completion re-derives the
    hint and the save gate, where the programmatic ``set_time`` is silent by
    contract.
    """
    field = editor.time_field
    hour, minute = hhmm.split(":")
    field._hour_cell.selectAll()
    QTest.keyClicks(field._hour_cell, hour)
    field._minute_cell.selectAll()
    QTest.keyClicks(field._minute_cell, minute)
    QApplication.processEvents()


def _red_summary(editor) -> bool:
    """Whether the summary line paints the shared error red."""
    red = f"color: {error_color(APP_CONFIG.get_current_palette())}"
    return editor.reminder_hint_label.styleSheet().startswith(red)


def _open_compact_subpage(qtbot, editor):
    """Open the compact card's reminder sub-page the way the pill does."""
    editor.show()
    editor.activateWindow()
    QApplication.processEvents()
    qtbot.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def test_a_late_changed_one_time_reminder_blocks_both_editor_shapes(
        qtbot, monkeypatch):
    """G1 + K6: a reminder ticked in an earlier minute on a one-time event has
    nothing left to fire, so the save refuses - the compact card's home
    «ذخیره» and its sub-page «تأیید» alike, and the manager's narrow shape -
    while the summary reads the red past wording and the picks stay exactly
    as picked."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    compact = _make_editor(qtbot)
    compact.set_data("متن", RECURRENCE_NONE, False,
                     anchor=jdatetime.date(1404, 7, 18))
    _tick(compact)
    _type_clock(compact, "14:00")
    assert compact.reminder() == {"days_before": 0, "time": "14:00"}
    assert compact.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert _red_summary(compact)
    assert not compact.save_button.isEnabled()
    _open_compact_subpage(qtbot, compact)
    assert compact._reminder_stack.currentWidget() is compact._reminder_scroll
    assert not compact.save_button.isEnabled()
    assert compact.lead_picker.value() == 0
    assert compact.time_field.time() == "14:00"

    wide = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(wide)
    wide.set_data("متن", RECURRENCE_NONE, False,
                  anchor=jdatetime.date(1404, 7, 18))
    _tick(wide)
    _type_clock(wide, "14:00")
    assert wide.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert _red_summary(wide)
    assert not wide.save_button.isEnabled()


@pytest.mark.parametrize(
    "clock,blocks",
    [("14:02", True), ("14:03", False), ("14:04", False)],
    ids=["one minute past", "the current minute", "one minute ahead"])
def test_the_late_minute_draws_the_boundary(
        qtbot, monkeypatch, clock, blocks):
    """K6's boundary: the editor compares the fire time's minute with the
    clock's minute. At 14:03 a fire at 14:02 is late - red wording and a
    closed save - while the current minute (14:03) and anything ahead stay
    firable, so the minute rolling over never blocks a time the user just
    typed in."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 18))
    _tick(editor)
    _type_clock(editor, clock)
    hint = editor.reminder_hint_label.text()
    if blocks:
        assert hint == REMINDER_PAST_HINT
        assert _red_summary(editor)
        assert not editor.save_button.isEnabled()
    else:
        assert hint != REMINDER_PAST_HINT
        assert "یادآوری: " in hint
        assert to_persian_digits(clock) in hint
        assert not _red_summary(editor)
        assert editor.save_button.isEnabled()


def test_the_late_minute_ignores_the_seconds(qtbot, monkeypatch):
    """The current minute stays open at its last second, and the minute tick
    is what closes it: at 14:03:59 a 14:03 fire saves, at 14:04:00 the same
    fire reads late."""
    _freeze_editor_clock(monkeypatch,
                         datetime.datetime(2025, 10, 10, 14, 3, 59),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 18))
    _tick(editor)
    _type_clock(editor, "14:03")
    assert editor.reminder_hint_label.text() != REMINDER_PAST_HINT
    assert editor.save_button.isEnabled()
    editor._now = lambda: datetime.datetime(2025, 10, 10, 14, 4, 0)
    editor._reminder_hint_timer.timeout.emit()
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()


def test_an_unchanged_stored_late_reminder_still_saves(qtbot, monkeypatch):
    """G1 decision 4: the event's own reminder is the baseline, so opening a
    late one and fixing the text saves as before - only a retime makes the
    late verdict a new intent and closes the save."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 18),
                    reminder={"days_before": 0, "time": "14:00"})
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert editor.save_button.isEnabled()
    editor.text_edit.setPlainText("متن ویرایش")
    assert editor.save_button.isEnabled()
    editor.show()
    QApplication.processEvents()
    seen = []
    editor.saved.connect(lambda *args: seen.append(args))
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    assert seen == [("متن ویرایش", RECURRENCE_NONE, False,
                     {"days_before": 0, "time": "14:00"})]
    _type_clock(editor, "13:59")
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()


def test_a_recurring_late_reminder_is_never_blocked(qtbot, monkeypatch):
    """G1 decision 4: a recurring event's spent round arms for its next one,
    so the block never applies there - plain and daily chain alike."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_YEARLY, False,
                    anchor=jdatetime.date(1404, 7, 18),
                    reminder={"days_before": 0, "time": "14:00"})
    hint = editor.reminder_hint_label.text()
    assert "دوره بعد" in hint
    assert hint != REMINDER_PAST_HINT
    assert editor.save_button.isEnabled()
    _type_clock(editor, "13:00")
    assert editor.save_button.isEnabled()
    editor.set_data("متن", RECURRENCE_YEARLY, False,
                    anchor=jdatetime.date(1404, 7, 18),
                    reminder=_daily(2, "14:00"))
    assert editor.daily_checkbox.isChecked()
    assert editor.save_button.isEnabled()


def test_a_fully_spent_one_time_chain_blocks_a_pending_one_does_not(
        qtbot, monkeypatch):
    """G1 decision 4's chain rule: a «هر روز» chain is blocked only when its
    whole round is spent. On today's one-time event at 14:03 a 14:00 chain
    has fired every day (blocked); moving the clock to 15:00 leaves the
    chain's last fire ahead (open)."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 18))
    _tick(editor)
    _open_compact_subpage(qtbot, editor)
    qtbot.mouseClick(_chip_for(editor, 1), Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    _type_clock(editor, "14:00")
    assert not editor.daily_checkbox.isHidden()
    qtbot.mouseClick(editor.daily_checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor.reminder() == {"days_before": 1, "time": "14:00",
                                 "daily": True}
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()
    _type_clock(editor, "15:00")
    hint = editor.reminder_hint_label.text()
    assert hint != REMINDER_PAST_HINT
    assert REMINDER_DAILY_TEXT in hint
    assert editor.save_button.isEnabled()


def test_a_chain_is_blocked_only_when_its_last_fire_minute_passed(
        qtbot, monkeypatch):
    """K6's chain rule: the chain shares the plain reminder's minute
    boundary, read off its LAST fire (the occurrence day's). At 14:03 a
    14:03 chain still has its last fire inside the current minute - the
    normal span wording, save open - while 14:02 is fully spent."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 18))
    _tick(editor)
    _open_compact_subpage(qtbot, editor)
    qtbot.mouseClick(_chip_for(editor, 1), Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    _type_clock(editor, "14:03")
    qtbot.mouseClick(editor.daily_checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor.reminder()["daily"] is True
    hint = editor.reminder_hint_label.text()
    assert hint != REMINDER_PAST_HINT
    assert REMINDER_DAILY_TEXT in hint
    assert editor.save_button.isEnabled()
    _type_clock(editor, "14:02")
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()


def test_the_minute_tick_re_evaluates_the_late_gate(qtbot):
    """K6: the gate re-derives on every hint refresh, the child 60 s timer
    included, so an editor left open crosses its fire minute without a
    rebuild - the current minute stays open through its last second, the
    tick into the next minute closes it, and a clock correction back
    inside it reopens."""
    editor = _make_editor(qtbot)
    today = jdatetime.date.today()
    day = today.togregorian()
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=today)
    _tick(editor)
    _type_clock(editor, "14:00")
    editor._now = lambda: datetime.datetime.combine(day, datetime.time(14, 0, 30))
    editor._reminder_hint_timer.timeout.emit()
    assert editor.reminder_hint_label.text() != REMINDER_PAST_HINT
    assert editor.save_button.isEnabled()
    editor._now = lambda: datetime.datetime.combine(day, datetime.time(14, 1, 0))
    editor._reminder_hint_timer.timeout.emit()
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()
    editor._now = lambda: datetime.datetime.combine(day, datetime.time(14, 0, 59))
    editor._reminder_hint_timer.timeout.emit()
    assert editor.reminder_hint_label.text() != REMINDER_PAST_HINT
    assert editor.save_button.isEnabled()


def test_the_save_backstops_refuse_a_forced_late_save(qtbot, monkeypatch):
    """G1 decision 5: the disabled button is the visible verdict, and both
    save paths re-check it - a forced «ذخیره» on the home page and a forced
    «تأیید» on the sub-page emit nothing and leave the page up; a live pick
    reopens both."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 18))
    _tick(editor)
    _type_clock(editor, "14:00")
    editor.show()
    editor.activateWindow()
    QApplication.processEvents()
    seen = []
    editor.saved.connect(lambda *args: seen.append(args))
    assert not editor.save_button.isEnabled()
    editor.save_button.setEnabled(True)
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert seen == []
    qtbot.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    assert not editor.save_button.isEnabled()
    editor.save_button.setEnabled(True)
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert seen == []
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    _type_clock(editor, "15:00")
    assert editor.save_button.isEnabled()
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert seen == []
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page
    assert editor.save_button.isEnabled()
    qtbot.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert seen == [("متن", RECURRENCE_NONE, False,
                     {"days_before": 0, "time": "15:00"})]

    wide = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(wide)
    wide.set_data("متن", RECURRENCE_NONE, False,
                  anchor=jdatetime.date(1404, 7, 18))
    _tick(wide)
    _type_clock(wide, "14:00")
    wide.show()
    QApplication.processEvents()
    wide_seen = []
    wide.saved.connect(lambda *args: wide_seen.append(args))
    assert not wide.save_button.isEnabled()
    wide.save_button.setEnabled(True)
    qtbot.mouseClick(wide.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert wide_seen == []


def test_changing_the_date_makes_a_stored_late_reminder_a_new_intent(
        qtbot, monkeypatch):
    """G1 decision 2: the baseline is the triple (shown date, recurrence,
    reminder), so moving a stored late reminder's date is a new intent the
    save refuses - and moving it back restores the untouched baseline."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 14, 3),
                         today=jdatetime.date(1404, 7, 18))
    today = jdatetime.date(1404, 7, 18)
    tomorrow = today + jdatetime.timedelta(days=1)
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=today,
                    reminder={"days_before": 1, "time": "14:00"})
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert editor.save_button.isEnabled()
    editor.set_date_selector_visible(True, today)
    assert editor.event_date() == today
    assert editor.save_button.isEnabled()
    editor.set_date_selector_visible(True, tomorrow)
    assert editor.event_date() == tomorrow
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()
    editor.set_date_selector_visible(True, today)
    assert editor.save_button.isEnabled()


def test_a_clamped_monthly_shown_date_is_the_baseline(qtbot, monkeypatch):
    """G1 decision 7: a monthly day 31 shows the clamped occurrence (the
    30th in a 30-day month), and the baseline holds that shown date - so
    only the recurrence flip, not a phantom date mismatch, turns the stored
    late reminder into a new intent."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 21, 14, 3),
                         today=jdatetime.date(1404, 7, 29))
    shown = jdatetime.date(1404, 7, 30)
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_MONTHLY, False, anchor=shown,
                    reminder={"days_before": 2, "time": "14:00"})
    editor.set_date_selector_visible(True, shown)
    assert editor.day_combo.currentData() == 30
    assert editor.event_date() == shown
    # A recurring event is never blocked on its stored late reminder.
    assert editor.save_button.isEnabled()
    # The recurrence flip keeps the shown date; that date's fire is late
    # now and the recurrence is a changed baseline component.
    editor.recurrence_combo.setCurrentIndex(0)  # بدون تکرار
    assert editor.recurrence() == RECURRENCE_NONE
    assert editor.event_date() == shown
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()


def test_an_add_at_the_midnight_edge_opens_blocked_until_a_live_time(
        qtbot, monkeypatch):
    """G1's midnight edge: the living prefill cannot dissolve a spent pair
    once the next minute crosses midnight, so the tick adopts the spent
    09:00 pair and the Add opens blocked and red - a live clock pick
    reopens it."""
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=jdatetime.date(1404, 7, 18))
    editor = _make_editor(qtbot, prefill=_provider(0, "09:00"))
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=jdatetime.date(1404, 7, 18),
                    prefill_last_reminder=True)
    # The advance dissolved its own tracking (no firable slot is left) but
    # the pickers still hold the inherited pair for the user's tick.
    assert editor.lead_picker.value() == 0
    assert editor.time_field.time() == "09:00"
    _tick(editor)
    assert editor.reminder() == {"days_before": 0, "time": "09:00"}
    assert editor.reminder_hint_label.text() == REMINDER_PAST_HINT
    assert not editor.save_button.isEnabled()
    _type_clock(editor, "23:59")
    assert editor.reminder_hint_label.text() != REMINDER_PAST_HINT
    assert editor.save_button.isEnabled()


def _ink_columns(label) -> list:
    """The glyph's ink columns inside a label, left to right (a label paints
    no ground of its own, so what survives a grab is the glyph)."""
    image = label.grab().toImage()
    columns = []
    for x in range(image.width()):
        for y in range(image.height()):
            color = image.pixelColor(x, y)
            if color.alpha() > 0 and color.value() > 90:
                columns.append(x)
                break
    return columns


def test_the_gate_is_a_captioned_box_whose_caption_is_its_own(qtbot):
    """O3 + R1 + the toggle parity: the wide editor's gate carries the
    «یادآوری» caption itself, like the auto-delete box.

    It used to be a captionless box named by a caption in the form's label
    column, with the host painting a second outline around both - so the two
    toggles read as two kinds of control (and the caption's press bypassed
    the widget's own press path). One widget now: the caption leads the row at
    the editor's reading edge, the glyph takes its one 4px beat left of it,
    and the caption is part of every press, focus and ring the box answers.
    R2's guard keeps the glyph's own border one pixel inside its ink instead
    of clipping it."""
    host = QWidget()
    editor = _editor_in_host(qtbot, host, reminder_single_line=True)
    gate = editor.reminder_checkbox
    label = gate.text_label
    assert label.isVisible()
    assert label.text() == "یادآوری"
    assert gate.accessibleName() == "یادآوری"
    assert label.x() > gate.icon_label.x()
    assert label.x() - (gate.icon_label.x() + gate.icon_label.width()) == 4
    ink = _ink_columns(gate.icon_label)
    assert ink
    assert max(ink) < gate.icon_label.width()
    gate_edge = gate.mapTo(editor, QPoint(gate.width() - 1, 0)).x()
    assert gate.icon_label.mapTo(editor, QPoint(max(ink), 0)).x() <= gate_edge - 1
    # The caption reads on the content edge, not in the label column.
    label_edge = label.mapTo(editor, QPoint(label.width() - 1, 0)).x()
    assert gate_edge - label_edge == 3


def test_the_gate_caption_toggles_the_box_in_one_press(qtbot, monkeypatch):
    """A press on «یادآوری» is a press on the box, so the card moves with it.

    The old gate's caption was the row's own label with a press handler wired
    to the box: that path bypassed the widget's ``mouse_toggle_in_progress``
    flag, so the parked shape signal was never flushed - the panel vanished at
    the press and the host re-fitted the card one release later (the flick).
    The caption is the widget's own caption now, so both halves land in the
    same frame: one shape emission, while the button is still held. A gate
    that cannot act (a one-time event behind today) answers nothing."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(
        monkeypatch, datetime.datetime(2025, 10, 10, 10, 0), today=today)
    editor = EventInputWidget(reminder_single_line=True)
    qtbot.addWidget(editor)
    editor.show()
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=today)
    QApplication.processEvents()
    box = editor.reminder_checkbox
    assert box.isEnabled() and not box.isChecked()

    held = []
    editor.reminder_shape_changed.connect(
        lambda: held.append(bool(QApplication.mouseButtons())))
    QTest.mousePress(box.text_label, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert box.isChecked()
    assert held == [True], held  # flushed with the press, not after it
    assert editor.lead_panel.isVisible()
    QTest.mouseRelease(box.text_label, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert held == [True], held  # nothing left to re-fit a frame later
    assert QApplication.focusWidget() is box
    assert not box._keyboard_focused  # the pointer did not arrive by keyboard

    QTest.mouseClick(box.text_label, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert not box.isChecked()
    assert not editor.lead_panel.isVisible()

    # A dead date greys the gate; its caption must not tick it anyway.
    editor.set_data("متن", RECURRENCE_NONE, False,
                    anchor=today - jdatetime.timedelta(days=3))
    QApplication.processEvents()
    assert not box.isEnabled()
    QTest.mouseClick(box.text_label, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert not box.isChecked()


def test_both_editors_keep_their_captioned_checkboxes_as_they_were(qtbot):
    """Every checkbox in both editors is the same captioned control - the
    compact gate, the daily row, the wide auto-delete row and the wide gate:
    its caption at the reading edge, its BOX_SLOT slot and its one 4px beat.
    (The captionless case is the widget's own, still pinned by
    test_checkbox; no editor builds one.)"""
    host = QWidget()
    compact = _editor_in_host(qtbot, host)
    compact.set_data("متن", RECURRENCE_NONE, False,
                     anchor=jdatetime.date.today() + jdatetime.timedelta(days=3),
                     reminder={"days_before": 2, "time": "09:00"})
    QApplication.processEvents()

    def check(box):
        assert not box.text_label.isHidden()
        assert box.icon_label.width() == box.BOX_SLOT_PX
        assert box.text_label.x() > box.icon_label.x()
        assert box.text_label.x() - (box.icon_label.x()
                                     + box.icon_label.width()) == 4
        ink = _ink_columns(box.icon_label)
        assert min(ink) == 0
        assert max(ink) < box.icon_label.width() - 1

    check(compact.reminder_checkbox)
    check(compact.daily_checkbox)

    wide_host = QWidget()
    wide = _editor_in_host(qtbot, wide_host, reminder_single_line=True)
    check(wide.remove_after_finish_checkbox)
    check(wide.reminder_checkbox)


# --- F2: the clock's digits hold their place under the mouse ---------------

CLOCK_CROP_PAIRS = ("11", "24", "54", "59")


def _clock_cell_image(cell, dpr=None):
    """The cell's paint with no caret, in device px.

    Qt hides the caret in a read-only line edit and the digits' layout does
    not move with the flag, so this is where the user sees them. ``dpr``
    renders that same paint into a device-pixel-ratio-stamped pixmap - the
    suite's own way of asking what a fractional scale shows (it always runs
    at 1.0; real windows run at 1.25 on this machine)."""
    readonly = cell.isReadOnly()
    cell.setReadOnly(True)
    QApplication.processEvents()
    if dpr is None:
        image = cell.grab().toImage()
    else:
        pixmap = QPixmap(int(round(cell.width() * dpr)),
                         int(round(cell.height() * dpr)))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        cell.render(painter, QPoint(0, 0))
        painter.end()
        image = pixmap.toImage()
    cell.setReadOnly(readonly)
    QApplication.processEvents()
    return image


def _clock_ink_box(image):
    """The bright ink's column extent in image px: (left, right).

    Only the digits qualify - the ground is dark and the border sits outside
    the scanned band - so the pair answers where its text was drawn."""
    width, height = image.width(), image.height()
    left = right = None
    for x in range(3, max(4, width - 3)):
        for y in range(4, max(5, height - 4)):
            colour = image.pixelColor(x, y)
            if colour.alpha() < 120:
                continue
            if max(colour.red(), colour.green(), colour.blue()) > 90:
                left = x if left is None else left
                right = x
                break
    return left, right


def _clock_digit_boxes(image):
    """The ink box of each digit, in image px, left to right.

    The clock's digits are the only near-grey bright ink inside the cell's
    padding (the ground, the border and the accent selection band are not);
    a one-column hole is a glyph counter, not the gap between two digits."""
    width, height = image.width(), image.height()
    columns = [0] * width
    for y in range(4, max(5, height - 4)):
        for x in range(3, max(4, width - 3)):
            colour = image.pixelColor(x, y)
            if colour.alpha() < 160:
                continue
            peak = max(colour.red(), colour.green(), colour.blue())
            low = min(colour.red(), colour.green(), colour.blue())
            if peak > 120 and peak - low < 42:
                columns[x] += 1
    runs, start = [], None
    for x, count in enumerate(columns):
        if count:
            if start is None:
                start = x
        elif start is not None:
            runs.append((start, x - 1))
            start = None
    if start is not None:
        runs.append((start, width - 1))
    boxes = []
    for run in runs:
        if boxes and run[0] - boxes[-1][1] <= 2:
            boxes[-1] = [boxes[-1][0], run[1]]
        elif sum(columns[run[0]:run[1] + 1]) >= 2:
            boxes.append([run[0], run[1]])
    return boxes


def _clock_drag_paths(cell):
    """The drags the report names, as cell coordinates: a small walk inside
    the text, then out past each of the four edges."""
    rect = cell.rect()
    centre = rect.center()
    return {
        "inside": [QPoint(centre.x() - 3, centre.y()),
                   QPoint(centre.x() - 5, centre.y()),
                   QPoint(centre.x() + 3, centre.y())],
        "left": [QPoint(-24, centre.y())],
        "right": [QPoint(rect.right() + 24, centre.y())],
        "up": [QPoint(centre.x(), -20)],
        "down": [QPoint(centre.x(), rect.bottom() + 20)],
    }


def _clock_real_drag(cell, points):
    """A mouse drag through the real path: press, held-button moves, release.

    The moves carry LeftButton in their ``buttons`` field, which is the one
    thing a synthetic move can get wrong and the reason the cell's own move
    handler is what this exercises."""
    QTest.mousePress(cell, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, cell.rect().center())
    for point in points:
        QApplication.sendEvent(cell, QMouseEvent(
            QEvent.Type.MouseMove, QPointF(point),
            QPointF(cell.mapToGlobal(point)), Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        QApplication.processEvents()
    QTest.mouseRelease(cell, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier, points[-1])
    QApplication.processEvents()


def _clock_editors(qtbot):
    """Both real editor shapes, with the clock field on screen.

    The hosts come back too: a editor's C++ side dies with its parent, and
    the callers keep the pair alive for the whole test."""
    compact_host = QWidget()
    compact = _editor_in_host(qtbot, compact_host)
    compact._open_reminder_page()
    QApplication.processEvents()
    assert compact.time_field._hour_cell.isVisible()
    assert compact.time_field._minute_cell.isVisible()
    wide_host = QWidget()
    wide = _editor_in_host(qtbot, wide_host, reminder_single_line=True)
    wide.set_data("", RECURRENCE_NONE, False,
                  reminder={"days_before": 0, "time": "09:00"})
    wide.show()
    QApplication.processEvents()
    assert wide.time_field._hour_cell.isVisible()
    assert wide.time_field._minute_cell.isVisible()
    return (("compact", compact, compact_host), ("wide", wide, wide_host))


@pytest.mark.parametrize("cell_attr,values", [
    ("_hour_cell", [f"{hour:02d}:00" for hour in range(24)]),
    ("_minute_cell", [f"09:{minute:02d}" for minute in range(60)]),
])
def test_the_clock_digits_hold_their_place_through_every_drag(
        qtbot, cell_attr, values):
    """F2 (the report's new problem): a press-drag moved the digits.

    The press selects the whole cell; the drag then re-selected from the
    press point and left the caret where the drag ended - at the far left
    when it left the cell - and Qt re-drew the text around that caret, three
    to four px away, where it stayed. Every value, every drag path, both
    editors: the digits do not move one device pixel, and the caret keeps
    the cell's own selection at its end."""
    failures = []
    for name, editor, host in _clock_editors(qtbot):
        assert host.isVisible()
        field = editor.time_field
        cell = getattr(field, cell_attr)
        paths = _clock_drag_paths(cell)
        for value in values:
            for path_name, points in paths.items():
                field.set_time(value)
                cell.deselect()
                QApplication.processEvents()
                rest = _clock_digit_boxes(_clock_cell_image(cell))
                _clock_real_drag(cell, points)
                after = _clock_digit_boxes(_clock_cell_image(cell))
                if after != rest:
                    failures.append((name, value, path_name, rest, after))
                assert cell.cursorPosition() == len(cell.text()), (
                    f"{name} {value} {path_name}: the drag left the caret at "
                    f"{cell.cursorPosition()} of {len(cell.text())}")
                assert cell.selectedText() == cell.text(), (
                    f"{name} {value} {path_name}: the press's whole-cell "
                    f"selection was collapsed by the drag")
    assert failures == [], f"the digits moved: {failures[:6]}"


@pytest.mark.parametrize("dpr", [1.25, 1.5])
def test_the_clock_paints_the_same_digits_at_fractional_scales(qtbot, dpr):
    """F2: the report's four crop values (11, 24, 54, 59), rendered at 1.25
    and 1.5 device px per logical px, are identical before and after the
    drag that used to move them - in both editors."""
    for name, editor, host in _clock_editors(qtbot):
        assert host.isVisible()
        field = editor.time_field
        cell = field._minute_cell
        for pair in CLOCK_CROP_PAIRS:
            field.set_time(f"11:{pair}")
            cell.deselect()
            QApplication.processEvents()
            rest = _clock_digit_boxes(_clock_cell_image(cell, dpr))
            assert rest, f"{name} {pair}: no ink at {dpr}"
            _clock_real_drag(cell, _clock_drag_paths(cell)["left"])
            after = _clock_digit_boxes(_clock_cell_image(cell, dpr))
            assert after == rest, f"{name} {pair} at {dpr}: {rest} -> {after}"


def test_the_clock_cell_is_sized_for_its_pair_and_the_caret(qtbot):
    """F2: the cell holds the widest pair, the caret and Qt's own margins.

    The report's second half («the left 3 is a bit chipped»): a full cell
    with the caret at its end scrolled the text under the content edge and
    the leading column of «۳۳» was gone. The width arithmetic must therefore
    leave room for the pair, one caret column, QLineEdit's two-pixel text
    margin on each side, and the QSS padding and border. The figures stay
    the font's own (no tabular slots) - the width fix needs no changed
    look."""
    host = QWidget()
    field = TimeField(host)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(field)
    qtbot.addWidget(host)
    host.show()
    field.refresh_styles()
    cell = field._minute_cell
    cell.ensurePolished()
    assert not cell.font().isFeatureSet(QFont.Tag("tnum"))

    chrome = 2 * (_CELL_H_PAD_PX + _CELL_BORDER_PX + _CELL_TEXT_MARGIN_PX)

    class _Metrics:
        def __init__(self, advance):
            self._advance = advance

        def horizontalAdvance(self, text):
            return self._advance(text)

    uniform = _Metrics(lambda text: 9 * len(text))
    assert field._cell_width(uniform) == 18 + _CELL_CARET_PX + chrome
    # A pair wider than two digits (negative kerning, a fallback family)
    # widens the cell: the pair is the widest string it can show.
    tight = _Metrics(lambda text: 22 if len(text) == 2 else 11)
    assert field._cell_width(tight) == 22 + _CELL_CARET_PX + chrome
    # A pair narrower than two digits must not shrink it.
    narrow = _Metrics(lambda text: 16 if len(text) == 2 else 9)
    assert field._cell_width(narrow) == 18 + _CELL_CARET_PX + chrome


@pytest.mark.parametrize("cell_attr,values", [
    ("_hour_cell", [f"{hour:02d}:00" for hour in range(24)]),
    ("_minute_cell", [f"09:{minute:02d}" for minute in range(60)]),
])
def test_the_clock_cell_never_scrolls_a_full_pair(qtbot, cell_attr, values):
    """F2: no value's text is scrolled out from under the content edge.

    The oracle is the caret: a cell that fits its text paints the same ink
    box whether the caret sits at the end (where every edit leaves it) or at
    the start. Before the width fix the widest pair moved two device pixels
    and lost its leading column when the caret was at the end."""
    failures = []
    editors = _clock_editors(qtbot)
    for name, editor, host in editors:
        field = editor.time_field
        cell = getattr(field, cell_attr)
        for value in values:
            field.set_time(value)
            cell.deselect()
            QApplication.processEvents()
            cell.setCursorPosition(len(cell.text()))
            QApplication.processEvents()
            at_end = _clock_ink_box(_clock_cell_image(cell))
            cell.setCursorPosition(0)
            QApplication.processEvents()
            at_start = _clock_ink_box(_clock_cell_image(cell))
            if at_end != at_start:
                failures.append((name, value, at_start, at_end))
        assert not failures, failures[:4]
    # And the widest pair sits centred, clear of both edges.
    field = editors[0][1].time_field
    cell = field._minute_cell
    field.set_time("11:33")
    cell.deselect()
    cell.setCursorPosition(len(cell.text()))
    QApplication.processEvents()
    image = _clock_cell_image(cell)
    left, right = _clock_ink_box(image)
    width = image.width()
    assert left >= 6 and width - 1 - right >= 6, (left, right, width)
    assert abs(left - (width - 1 - right)) <= 3, (left, right, width)


def test_the_reminder_pill_takes_focus_and_opens_the_page_from_the_keyboard(
        qtbot):
    """R12-1: the pill is the compact card's door to the reminder page, and it
    was NoFocus - a keyboard user could not reach the page at all. Space and
    Enter are the two keys a button answers."""
    editor = _compact_editor_with_reminder(qtbot)
    pill = editor._reminder_pill
    assert pill.focusPolicy() & Qt.FocusPolicy.TabFocus

    pill.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert QApplication.focusWidget() is pill
    assert pill.property("keyboardFocused") is True, "no ring for the keyboard"

    QTest.keyClick(pill, Qt.Key.Key_Space)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll

    QTest.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_home_page

    pill.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    QTest.keyClick(pill, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll


def test_tab_walks_from_the_reminder_tick_into_the_pill(qtbot):
    """R12-1: the pill sits beside the reminder tick, so Tab must step from the
    tick onto the pill - the focus policy alone would leave it out of reach."""
    editor = _compact_editor_with_reminder(qtbot)
    tick = editor.reminder_checkbox
    tick.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert QApplication.focusWidget() is tick
    QTest.keyClick(tick, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor._reminder_pill


def test_tab_leaves_the_text_box_instead_of_typing_a_tab(qtbot):
    """R12-2: the event text box swallowed Tab (it inserted a tab character),
    so the keyboard could not leave it forward or back."""
    editor = _compact_editor_with_reminder(qtbot)
    box = editor.text_edit
    box.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert QApplication.focusWidget() is box

    QTest.keyClick(box, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert "\t" not in box.toPlainText()
    moved = QApplication.focusWidget()
    assert moved is not None and moved is not box

    QTest.keyClick(moved, Qt.Key.Key_Backtab)
    QApplication.processEvents()
    assert QApplication.focusWidget() is box


def test_the_late_reminder_verdict_reads_the_day_from_the_editor_clock(
        qtbot, monkeypatch):
    """R12-4: `_reminder_late` took `now` from the editor's clock seam but
    `today` from the wall clock, so a recurring event measured its next round
    from a day the verdict was not standing on. Here the seam's clock sits
    past the occurrence, so the yearly event's next round is next year's and
    nothing is late; the wall day still points at this year's round, whose
    fire time is behind that clock, so the old read calls it late."""
    occurrence = jdatetime.date(1404, 10, 10)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2026, 1, 10, 10, 0),
                         today=jdatetime.date(1404, 10, 1))
    editor = _make_editor(qtbot)
    editor.set_data("متن", RECURRENCE_YEARLY, False,
                    anchor=occurrence,
                    reminder={"days_before": 2, "time": "09:00"})
    editor.date_row.set_date(occurrence)
    QApplication.processEvents()
    assert editor._reminder_late() is False
    assert editor.save_button.isEnabled()


# --- pointer-driven focus leaves without arming a neighbour's ring -------------

def _activate_for_focus(widget):
    widget.show()
    widget.activateWindow()
    QApplication.processEvents()
    if (QApplication.platformName() == "offscreen"
            and QApplication.activeWindow() is not widget.window()):
        QApplication.setActiveWindow(widget.window())
    QApplication.processEvents()


def _visible_ringed_controls(widget):
    return [child for child in widget.findChildren(QWidget)
            if child.isVisible()
            and child.property("keyboardFocused") is True]


def _shown_stepper_picker(qtbot):
    picker = LeadChipPicker()
    qtbot.addWidget(picker)
    picker.resize(300, picker.sizeHint().height())
    picker.show()
    _activate_for_focus(picker)
    picker.set_value(1)
    picker._open_stepper()
    QApplication.processEvents()
    return picker


def test_pointer_minus_at_the_floor_rings_nothing(qtbot):
    """Disabling the focused minus at the floor must not arm the box's ring.

    A pointer press clears the button's keyboard verdict before the step
    disables it; Qt's own Tab walk from the disabled button would otherwise
    ring the value box after a click the pointer never meant as keyboard
    focus.
    """
    picker = _shown_stepper_picker(qtbot)
    minus = picker._minus_button
    QTest.mouseClick(minus, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert picker.value() == 0
    assert not minus.isEnabled()
    assert picker.focusWidget() is None
    assert picker._value_edit.hasFocus() is False
    assert _visible_ringed_controls(picker) == []


def test_keyboard_minus_at_the_floor_rings_the_next_step_control(qtbot):
    """The keyboard walk keeps its ring and its Tab chain: a keyboard-held
    minus at the floor advances onto the value box with the ring armed."""
    picker = _shown_stepper_picker(qtbot)
    minus = picker._minus_button
    minus.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert minus.property("keyboardFocused") is True
    QTest.keyClick(minus, Qt.Key.Key_Space)
    QApplication.processEvents()
    assert picker.value() == 0
    assert not minus.isEnabled()
    assert picker.focusWidget() is picker._value_edit
    assert picker._value_edit.property("keyboardFocused") is True


def test_pointer_checkbox_disabled_at_midnight_rings_nothing(qtbot, monkeypatch):
    """Crossing midnight under a pointer-clicked reminder tick disables the
    box; it must not pass Qt's Tab walk onto a ringed neighbour."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=today)
    editor = _make_editor(qtbot)
    _activate_for_focus(editor)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=today)
    QApplication.processEvents()
    checkbox = editor.reminder_checkbox
    QTest.mouseClick(checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert checkbox.isChecked()
    assert editor.focusWidget() is checkbox
    assert checkbox.property("keyboardFocused") is not True

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 11, 0, 0),
                         today=today + jdatetime.timedelta(days=1))
    editor._update_reminder_hint()
    QApplication.processEvents()
    assert not checkbox.isChecked()
    assert not checkbox.isEnabled()
    assert editor.focusWidget() is None
    assert _visible_ringed_controls(editor) == []


def test_keyboard_checkbox_disabled_at_midnight_keeps_its_tab_ring(
        qtbot, monkeypatch):
    """The keyboard half of the same midnight disable still advances with a
    ring: only pointer-driven focus is dropped."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=today)
    editor = _make_editor(qtbot)
    _activate_for_focus(editor)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=today)
    QApplication.processEvents()
    checkbox = editor.reminder_checkbox
    checkbox.setChecked(True)
    checkbox.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert checkbox.property("keyboardFocused") is True

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 11, 0, 0),
                         today=today + jdatetime.timedelta(days=1))
    editor._update_reminder_hint()
    QApplication.processEvents()
    assert not checkbox.isEnabled()
    focused = editor.focusWidget()
    assert focused is not None and focused.isVisible()
    assert focused.property("keyboardFocused") is True


def test_pointer_auto_delete_box_disabled_at_midnight_rings_nothing(
        qtbot, monkeypatch):
    """The auto-delete box crosses the same midnight gate; a pointer-focused
    box must clear without ringing the next control."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=today)
    editor = _make_editor(qtbot)
    _activate_for_focus(editor)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=today)
    QApplication.processEvents()
    checkbox = editor.remove_after_finish_checkbox
    QTest.mouseClick(checkbox, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert checkbox.isChecked()
    assert editor.focusWidget() is checkbox
    assert checkbox.property("keyboardFocused") is not True

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 11, 0, 0),
                         today=today + jdatetime.timedelta(days=1))
    editor._update_reminder_hint()
    QApplication.processEvents()
    assert not checkbox.isChecked()
    assert not checkbox.isEnabled()
    assert editor.focusWidget() is None
    assert _visible_ringed_controls(editor) == []


def test_pointer_sub_page_chip_returned_home_at_midnight_rings_nothing(
        qtbot, monkeypatch):
    """A pointer-focused sub-page chip is dropped when midnight closes the
    page, instead of letting the page swap arm a ringed home-page control."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=today)
    editor = _make_editor(qtbot)
    _activate_for_focus(editor)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=today,
                    reminder={"days_before": 2, "time": "10:00"})
    QApplication.processEvents()
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    chip = editor.lead_picker._custom_chip
    QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor.focusWidget() is chip
    assert chip.property("keyboardFocused") is not True

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 11, 0, 0),
                         today=today + jdatetime.timedelta(days=1))
    editor._update_reminder_hint()
    QApplication.processEvents()
    assert (editor._reminder_stack.currentWidget()
            is editor._reminder_home_page)
    assert editor.focusWidget() is None
    assert _visible_ringed_controls(editor) == []


def test_pointer_daily_box_hidden_at_midnight_rings_nothing(qtbot, monkeypatch):
    """The «هر روز» row hides when the event day becomes past; a pointer-held
    daily switch is cleared before the hide instead of arming a neighbour -
    even while the reminder sub-page stays open, so the page closure cannot
    mask the daily row's own focus repair."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=today)
    editor = _make_editor(qtbot)
    _activate_for_focus(editor)
    editor.set_data("متن", RECURRENCE_NONE, False, anchor=today,
                    reminder={"days_before": 2, "time": "10:00"})
    QApplication.processEvents()
    QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
    assert editor.daily_row.isVisible()
    daily = editor.daily_checkbox
    QTest.mouseClick(daily, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert editor.focusWidget() is daily
    assert daily.property("keyboardFocused") is not True

    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 11, 0, 0),
                         today=today + jdatetime.timedelta(days=1))
    editor._refresh_daily_row(True)
    QApplication.processEvents()
    assert (editor._reminder_stack.currentWidget()
            is editor._reminder_scroll)
    assert editor.daily_row.isHidden()
    assert editor.focusWidget() is None
    assert _visible_ringed_controls(editor) == []


def _assert_calendar_overlay_fits(calendar, editor):
    width = calendar.width() - 2 * calendar.EDITOR_SIDE_PAD_PX
    band = (calendar.height() - calendar.EDITOR_TOP_PAD_PX
            - calendar.EDITOR_BOTTOM_PAD_PX)
    height = int(min(editor.fitted_height(width), band))
    assert editor.geometry().getRect() == (
        (calendar.width() - width) // 2, calendar.EDITOR_TOP_PAD_PX,
        width, height)
    assert editor.geometry().bottom() <= (
        calendar.height() - calendar.EDITOR_BOTTOM_PAD_PX)


def _assert_manager_overlay_fits(manager, editor):
    margin = manager.EDITOR_OVERLAY_MARGIN_PX
    width = manager.width() - 60
    cap = manager.height() - 2 * margin
    height = int(min(cap, editor.fitted_height(width)))
    expected_y = min(manager.EDITOR_PREFERRED_TOP_PX,
                     manager.height() - margin - height)
    assert editor.geometry().getRect() == (
        (manager.width() - width) // 2, expected_y, width, height)
    geom = editor.geometry()
    assert geom.left() >= margin
    assert manager.width() - geom.right() >= margin
    assert geom.top() >= margin
    assert manager.height() - geom.bottom() >= margin


def _open_manager_add_editor(qtbot, tray):
    manager = EventManagerWindow(tray)
    qtbot.addWidget(manager)
    manager.show()
    _activate_for_focus(manager)
    manager._on_add_requested()
    QApplication.processEvents()
    return manager, manager.event_input_widget


def test_calendar_host_midnight_closes_page_and_refits_overlay(
        tray, qtbot, monkeypatch):
    """Host flow: a calendar editor left open across midnight with the reminder
    sub-page up closes the page, disables the reminder/auto-delete gates and
    hides the daily row, drops a pointer-held daily focus without ringing a
    host control, and re-fits the overlay inside the fixed popup."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=today)
    calendar = tray.calendar_widget
    calendar.show()
    _activate_for_focus(calendar)
    calendar._show_event_input_widget(today)
    QApplication.processEvents()
    editor = calendar.event_input_widget
    try:
        QTest.mouseClick(editor.remove_after_finish_checkbox,
                         Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert editor.remove_after_finish_checkbox.isChecked()
        QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert editor.reminder_checkbox.isChecked()
        QTest.mouseClick(editor._reminder_pill, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert editor._reminder_stack.currentWidget() is editor._reminder_scroll
        chip = editor.lead_picker._chips[7]
        QTest.mouseClick(chip, Qt.MouseButton.LeftButton,
                         pos=chip.rect().center())
        QApplication.processEvents()
        assert editor.lead_picker.value() == 7
        assert editor.daily_row.isVisible()
        daily = editor.daily_checkbox
        QTest.mouseClick(daily, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert daily.isChecked()
        assert QApplication.focusWidget() is daily
        assert daily.property("keyboardFocused") is not True
        _assert_calendar_overlay_fits(calendar, editor)

        _freeze_editor_clock(monkeypatch,
                             datetime.datetime(2025, 10, 11, 0, 0),
                             today=today + jdatetime.timedelta(days=1))
        editor._reminder_hint_timer.timeout.emit()
        QApplication.processEvents()
        assert (editor._reminder_stack.currentWidget()
                is editor._reminder_home_page)
        assert not editor.reminder_checkbox.isChecked()
        assert not editor.reminder_checkbox.isEnabled()
        assert not editor.remove_after_finish_checkbox.isChecked()
        assert not editor.remove_after_finish_checkbox.isEnabled()
        assert editor.daily_row.isHidden()
        assert QApplication.focusWidget() is None
        assert _visible_ringed_controls(calendar) == []
        _assert_calendar_overlay_fits(calendar, editor)
    finally:
        calendar._hide_event_input_widget()


def test_manager_host_midnight_checkbox_gate_clears_pointer_focus(tray, qtbot,
                                                                   monkeypatch):
    """Host flow: the manager's wide editor crosses midnight with a pointer-held
    reminder checkbox; the past-date gate disables it, the daily row and
    auto-delete box, clears focus without ringing the manager's controls, and
    re-fits the overlay with its margins whole."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=today)
    manager, editor = _open_manager_add_editor(qtbot, tray)
    try:
        QTest.mouseClick(editor.remove_after_finish_checkbox,
                         Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert editor.remove_after_finish_checkbox.isChecked()
        QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert editor.reminder_checkbox.isChecked()
        chip = editor.lead_picker._chips[7]
        QTest.mouseClick(chip, Qt.MouseButton.LeftButton,
                         pos=chip.rect().center())
        QApplication.processEvents()
        assert editor.lead_picker.value() == 7
        assert editor.daily_row.isVisible()
        # The chip click takes focus; two pointer clicks return it to the
        # checkbox without leaving the tick off at the end.
        for _ in range(2):
            QTest.mouseClick(editor.reminder_checkbox,
                             Qt.MouseButton.LeftButton)
            QApplication.processEvents()
        assert editor.reminder_checkbox.isChecked()
        assert QApplication.focusWidget() is editor.reminder_checkbox
        assert editor.reminder_checkbox.property("keyboardFocused") is not True
        _assert_manager_overlay_fits(manager, editor)

        _freeze_editor_clock(monkeypatch,
                             datetime.datetime(2025, 10, 11, 0, 0),
                             today=today + jdatetime.timedelta(days=1))
        editor._reminder_hint_timer.timeout.emit()
        QApplication.processEvents()
        assert not editor.reminder_checkbox.isChecked()
        assert not editor.reminder_checkbox.isEnabled()
        assert not editor.remove_after_finish_checkbox.isChecked()
        assert not editor.remove_after_finish_checkbox.isEnabled()
        assert editor.daily_row.isHidden()
        assert QApplication.focusWidget() is None
        assert _visible_ringed_controls(manager) == []
        _assert_manager_overlay_fits(manager, editor)
    finally:
        manager.close()


def test_manager_host_midnight_daily_hide_clears_pointer_focus(tray, qtbot,
                                                              monkeypatch):
    """Host flow for the daily row's own midnight hide: the wide manager editor
    keeps its panel inline (no page close to mask the hide), so the fix's
    ordering is exercised on the real host - focus clears before the row hides,
    no manager control rings, and the overlay re-fits inside its margins."""
    today = jdatetime.date(1404, 7, 18)
    _freeze_editor_clock(monkeypatch, datetime.datetime(2025, 10, 10, 23, 59),
                         today=today)
    manager, editor = _open_manager_add_editor(qtbot, tray)
    try:
        QTest.mouseClick(editor.remove_after_finish_checkbox,
                         Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        QTest.mouseClick(editor.reminder_checkbox, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        chip = editor.lead_picker._chips[7]
        QTest.mouseClick(chip, Qt.MouseButton.LeftButton,
                         pos=chip.rect().center())
        QApplication.processEvents()
        assert editor.daily_row.isVisible()
        daily = editor.daily_checkbox
        QTest.mouseClick(daily, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert daily.isChecked()
        assert QApplication.focusWidget() is daily
        assert daily.property("keyboardFocused") is not True
        _assert_manager_overlay_fits(manager, editor)
        before_height = editor.height()

        _freeze_editor_clock(monkeypatch,
                             datetime.datetime(2025, 10, 11, 0, 0),
                             today=today + jdatetime.timedelta(days=1))
        editor._reminder_hint_timer.timeout.emit()
        QApplication.processEvents()
        assert editor.daily_row.isHidden()
        assert not editor.reminder_checkbox.isChecked()
        assert not editor.reminder_checkbox.isEnabled()
        assert not editor.remove_after_finish_checkbox.isEnabled()
        assert QApplication.focusWidget() is None
        assert _visible_ringed_controls(manager) == []
        _assert_manager_overlay_fits(manager, editor)
        assert editor.height() < before_height
    finally:
        manager.close()
