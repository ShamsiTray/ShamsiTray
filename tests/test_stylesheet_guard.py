"""The one stylesheet seam: an identical text never reaches Qt.

``QWidget.setStyleSheet`` re-parses and re-polishes even for the sheet a
widget already carries, and the app re-applies identical sheets on every
window open (a calendar open measured 179 calls, all identical). These tests
pin the guard's two halves: identical text is dropped at the seam, and a
repeated style pass over a real window styles nothing again.
"""
import pytest
from PySide6.QtWidgets import QWidget

from utils import stylesheet_guard


@pytest.fixture
def counting_seam(monkeypatch):
    """Wrap Qt's setter with a counter and install the guard over it.

    Every text the guard lets through lands in the yielded list, so the tests
    measure what actually reached Qt rather than what was asked for. The
    fixture leaves the session's seam in place when it is done.
    """
    stylesheet_guard.remove_stylesheet_guard()      # start from Qt's own setter
    real = QWidget.setStyleSheet
    calls = []

    def spy(self, sheet):
        calls.append(sheet)
        return real(self, sheet)

    monkeypatch.setattr(QWidget, "setStyleSheet", spy)
    stylesheet_guard.install_stylesheet_guard()
    yield calls
    stylesheet_guard.remove_stylesheet_guard()      # back to the spy
    monkeypatch.undo()                              # back to Qt's own setter
    stylesheet_guard.install_stylesheet_guard()     # the app seam, restored


def test_an_identical_stylesheet_never_reaches_qt(qtbot, counting_seam):
    """The seam's contract: same text = no Qt call, different text = applied.

    The empty-sheet case is the one the app hits most (a widget handed "" on
    every pass); it is skipped exactly like any other identical text, and the
    widget still reports the sheet it carries.
    """
    calls = counting_seam
    widget = QWidget()
    qtbot.addWidget(widget)
    sheet = "QWidget { color: #123456; background-color: #ffffff; }"

    widget.setStyleSheet(sheet)
    assert calls == [sheet]
    assert widget.styleSheet() == sheet

    widget.setStyleSheet(sheet)
    assert calls == [sheet], "the identical sheet must not reach Qt"

    widget.setStyleSheet("QWidget { color: #654321; }")
    assert len(calls) == 2
    assert widget.styleSheet() == "QWidget { color: #654321; }"

    fresh = QWidget()
    qtbot.addWidget(fresh)
    fresh.setStyleSheet("")
    assert len(calls) == 2, "an empty sheet over an empty one is a no-op"
    assert fresh.styleSheet() == ""


def test_a_repeated_style_pass_styles_nothing_again(qtbot, counting_seam):
    """A real calendar keeps every sheet it just applied.

    ``update_styles()`` is idempotent in text for a fixed palette, so the
    second pass over the whole window must not reach Qt at all - this is the
    calendar-open cost the guard removes, measured on the real window.
    """
    from ui.windows.calendar_window import PersianCalendarWidget

    calls = counting_seam
    calendar = PersianCalendarWidget({}, set())
    qtbot.addWidget(calendar)
    calendar.update_styles()
    styled = len(calls)
    assert styled > 100, "the first pass styles the window"

    calendar.update_styles()
    assert len(calls) == styled, (
        "a repeated pass over an unchanged window must be a no-op")
