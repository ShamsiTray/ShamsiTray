"""O5: one wording per job - a confirmation, a form, and the reminder chip.

The app words two different "get me out of here" buttons: a CONFIRMATION
declines («انصراف») and a FORM cancels («لغو»), and its submit caption
carries the hamza («تأیید»). The reminder chip's sentence is built by one
owner, ``reminder_chip_sentence``, so the manager row's tooltip, its segment
labels' accessible names and any later reader cannot drift.
"""
import inspect

from PySide6.QtWidgets import QWidget

from ui.widgets import reminder_controls
from ui.widgets.confirm_card import ConfirmCard
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.widgets.confirm_overlay import ConfirmOverlay
from ui.widgets.go_to_date import GoToDateWindow
from ui.widgets.reminder_controls import reminder_chip_sentence
from ui.windows.event_manager_window import EventRow
from utils.event_io import REMINDER_DAILY_FIELD, REMINDER_FIELD


# --- the submit caption and the two ways out --------------------------------------------

def test_a_confirmation_confirms_with_a_hamza(qtbot):
    """«تایید» was the one caption on the app's most-clicked surface that
    dropped the hamza every other Persian word in it keeps. A confirmation
    also declines rather than cancels an edit: «انصراف»."""
    dialog = ConfirmDialog(None, "عنوان", "متن")
    qtbot.addWidget(dialog)
    assert dialog.confirm_button.text() == "تأیید"
    assert dialog.cancel_button.text() == "انصراف"


def test_an_in_calendar_confirmation_reads_the_same(qtbot):
    """The calendar's own card is the same confirmation, so it cannot spell
    the pair differently from the dialog."""
    host = QWidget()
    qtbot.addWidget(host)
    overlay = ConfirmOverlay(host, "عنوان")
    assert overlay.confirm_button.text() == "تأیید"
    assert overlay.cancel_button.text() == "انصراف"


def test_every_card_constructor_defaults_to_the_hamza_caption():
    """The places the caption is spelled, so a new call site that passes no
    captions still gets the hamza: the card both hosts build from, the
    calendar's overlay, and the static two-way ask. The dialog's own
    constructor is read through a built dialog instead - the suite's
    static-dialog hold swaps its ``__init__`` for a tracker."""
    for build in (ConfirmCard.__init__,
                  ConfirmOverlay.__init__, ConfirmDialog.ask):
        parameters = inspect.signature(build).parameters
        assert parameters["confirm_text"].default == "تأیید", build
        assert parameters["cancel_text"].default == "انصراف", build


def test_a_form_submits_with_the_hamza_and_cancels(qtbot):
    """The go-to-date popup is a FORM, not a confirmation: the same submit
    caption, and a form's way out is «لغو»."""
    window = GoToDateWindow()
    qtbot.addWidget(window)
    assert window.confirm_button.text() == "تأیید"
    assert window.cancel_button.text() == "لغو"


def test_the_year_placeholder_names_the_range_the_field_accepts(qtbot, monkeypatch):
    """The placeholder's numbers were typed into the string while the
    validator read ``MIN_YEAR``/``MAX_YEAR``, so the field could advertise one
    span and enforce another. The wording is derived from the row's own
    bounds - and it stays the compact form: the shared ``year_range_hint``
    sentence is 166px in Vazirmatn against this field's 158px text area
    (measured at 1.25 DPR under the app's own input sheet), which renders as
    «سال باید بین ۱۲۰۰ تا ۱۶۰۰ با…»."""
    monkeypatch.setattr(GoToDateWindow, "MIN_YEAR", 1300)
    monkeypatch.setattr(GoToDateWindow, "MAX_YEAR", 1500)
    window = GoToDateWindow()
    qtbot.addWidget(window)
    assert window.year_input.placeholderText() == "سال (از ۱۳۰۰ تا ۱۵۰۰)"
    assert window._year_bounds() == (1300, 1500)


# --- the reminder chip's one sentence ---------------------------------------------------

def test_a_reminder_chip_sentence_is_one_owner():
    """The chip's tooltip and every segment's accessible name are ONE
    sentence built by ``reminder_chip_sentence``, so a re-word there reaches
    every surface at once. The clock joins «ساعت» the way the editor's
    summary line joins it - «، ساعت» and a no-break space - so a wrapped
    tooltip never strands the time."""
    assert reminder_chip_sentence({"days_before": 2, "time": "09:30"}) == (
        "یادآوری: ۲ روز قبل از رویداد، ساعت\u00a0۰۹:۳۰")
    assert reminder_chip_sentence({"days_before": 0, "time": "23:00"}) == (
        "یادآوری: همان روز، ساعت\u00a0۲۳:۰۰")
    # A chain names the span it repeats over instead of one lead.
    assert reminder_chip_sentence(
        {"days_before": 2, "time": "09:30", REMINDER_DAILY_FIELD: True}) == (
        "یادآوری: هر روز از ۲ روز قبل تا روز رویداد، ساعت\u00a0۰۹:۳۰")
    # No reminder, or a malformed one, says nothing: a row without a chip
    # must not wear a sentence about one.
    assert reminder_chip_sentence(None) == ""
    assert reminder_chip_sentence({"days_before": 99, "time": "09:30"}) == ""


def test_the_manager_chip_reads_the_owner_sentence():
    """The row delegates instead of assembling its own wording: what it
    hovers and what it hands a screen reader IS the owner's answer, for both
    shapes the chip has."""
    for reminder in ({"days_before": 2, "time": "09:30"},
                     {"days_before": 2, "time": "09:30",
                      REMINDER_DAILY_FIELD: True}):
        row = EventRow("1405-08-25",
                       {"text": "Doctor", "recurrence": "none",
                        "remove_after_finish": False,
                        REMINDER_FIELD: dict(reminder)},
                       False)
        sentence = reminder_chip_sentence(reminder)
        assert row._reminder_chip._tooltip_text == sentence
        assert row.bell_label.accessibleName() == sentence
        assert row.clock_label.accessibleName() == sentence
        assert row.lead_label.accessibleName() == sentence
        assert row._reminder_chip.accessibleDescription() == sentence


def test_the_summary_prefix_has_one_owner():
    """«یادآوری: » opens both the editor's summary line and the chip's
    sentence, so it lives in ``reminder_controls`` and the editor imports it
    instead of spelling a second copy."""
    import ui.widgets.event_input as event_input

    assert "REMINDER_SUMMARY_PREFIX" in vars(reminder_controls)
    assert reminder_controls.REMINDER_SUMMARY_PREFIX == "یادآوری: "
    assert (event_input.REMINDER_SUMMARY_PREFIX
            == reminder_controls.REMINDER_SUMMARY_PREFIX)
