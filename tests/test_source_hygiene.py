"""O6: the members nothing called are gone - and their live neighbours stayed.

Dead code is cheap to delete and expensive to delete twice, so this file pins
both halves: the four removals, and the exports a careless sweep would have
taken with them (``draw_star`` is the theme gallery's own geometry).
"""
import inspect
import re

import ui.widgets.gallery_widgets as gallery_widgets
import utils.event_io as event_io
import ui.widgets.reminder_controls as reminder_controls
from ui.widgets.reminder_controls import ReminderPanel, TimeField


def _source(module) -> str:
    with open(module.__file__, encoding="utf-8") as handle:
        return handle.read()


def test_the_members_nothing_called_are_gone():
    """Four definitions had no reader anywhere in the tree: a star button the
    gallery renders with its own delegate, a date counter the manager's rows
    never asked for, the clock's second validity verdict (``time()`` already
    answers None for a torn one) and a stored constructor flag the panel never
    consulted."""
    assert not hasattr(gallery_widgets, "FavoriteStarButton")
    assert not hasattr(event_io, "count_events_on_date")
    assert not hasattr(TimeField, "is_valid")
    # ``_wide`` was an instance attribute, so the class answers False either
    # way: the assignment is what has to be gone.
    assert re.search(r"self\._wide\b", _source(reminder_controls)) is None


def test_the_removals_did_not_take_their_neighbours():
    """The gallery paints its star badge through ``draw_star``, the clock
    still answers its own time, and the panel still takes the shape flag -
    the neighbours a wider sweep would have deleted along with the dead
    ones."""
    assert hasattr(gallery_widgets, "draw_star")
    assert hasattr(TimeField, "time")
    assert "wide" in inspect.signature(ReminderPanel.__init__).parameters
