"""G7: the reminder card's keep-alive must never climb over a shell popup.

The classification is pure over a window list (``cover_verdict_from_windows``),
so the whole rule is driven here with fake windows on every platform. The real
Win32 walk (and the shell's own class names) is exercised in
``test_topmost_windows`` on a desktop; what these tests pin is the rule itself:
every listed class stands the keep-alive down, an ordinary foreign window does
not, and the next tick after the popup closes claims the band again.
"""
import datetime
import logging
import types

import jdatetime
import pytest
from PySide6.QtWidgets import QApplication

from core import reminder_engine as engine
from ui.widgets import reminder_card as card_module
from utils import ui_helpers
from utils.ui_helpers import (AboveWindow, CoverVerdict,
                              cover_verdict_from_windows)

FAKE_NOW = datetime.datetime(2025, 10, 10, 12, 0, 0)
FAKE_TODAY = jdatetime.date(1404, 7, 18)
DUE_KEY = "1404-07-18"
CARD_RECT = (100, 100, 400, 300)
SHELL_PID = 4242
OWN_PID = 9000


def _window(class_name, pid=SHELL_PID, rect=(120, 120, 380, 280), **kwargs):
    values = dict(
        hwnd=kwargs.pop("hwnd", 0x100),
        class_name=class_name,
        pid=pid,
        rect=rect,
        visible=True,
        cloaked=False,
        foreground=False,
        topmost=True,
        tool_window=True,
        has_owner=False,
        app_window=False,
    )
    values.update(kwargs)
    return AboveWindow(**values)


def _verdict(windows):
    return cover_verdict_from_windows(windows, CARD_RECT, OWN_PID, SHELL_PID)


@pytest.mark.parametrize("class_name", ui_helpers.SHELL_POPUP_CLASSES)
def test_every_listed_shell_popup_class_stands_the_keep_alive_down(class_name):
    """Each class the keep-alive must never climb over, one by one: the menu,
    both hidden-icons flyouts, the Windows 11 flyout hosts, the taskbar, a
    secondary taskbar and a jump list."""
    verdict = _verdict([_window(class_name)])
    assert verdict.shell_popups == (class_name,)
    assert verdict.foreign_cover is True


def test_a_shell_popup_outranks_an_ordinary_cover_in_the_same_walk():
    """A video player over the card would normally earn a re-assert; with the
    hidden-icons flyout also above it the card must stay put - climbing would
    put it over the flyout the user just opened."""
    verdict = _verdict([
        _window("MediaPlayerClassicW", pid=777, tool_window=False, topmost=False),
        _window("TopLevelWindowForOverflowXamlIsland"),
    ])
    assert verdict.foreign_cover is True
    assert verdict.shell_popups == ("TopLevelWindowForOverflowXamlIsland",)


def test_an_ordinary_foreign_topmost_window_earns_a_re_assert():
    verdict = _verdict([
        _window("MediaPlayerClassicW", pid=777, tool_window=False, topmost=True),
    ])
    assert verdict.foreign_cover is True
    assert verdict.shell_popups == ()
    assert verdict.ordinary_cover is True


@pytest.mark.parametrize("class_name", ui_helpers.TRAY_FLYOUT_CLASSES)
def test_a_tray_flyout_is_never_an_ordinary_cover(class_name):
    """The notification area's overflow panel is above a popup opened from the
    tray every time the user goes back for the icon, so it must not read as
    "another program covers it": the tray click there is the close, not a
    request to raise the popup over the flyout the user is standing in."""
    verdict = _verdict([_window(class_name)])
    assert verdict.foreign_cover is True
    assert verdict.ordinary_cover is False


def test_a_tray_flyout_stands_down_the_cover_even_beside_another_program():
    """The flyout means the user is at the tray, and the click that follows is a
    toggle: whatever else happens to be behind it earns no raise either."""
    verdict = _verdict([
        _window("MediaPlayerClassicW", pid=777, tool_window=False, topmost=False),
        _window("NotifyIconOverflowWindow"),
    ])
    assert verdict.ordinary_cover is False


def test_the_tray_flyouts_are_listed_among_the_shell_popups():
    """One owner for the class names: the panel the user reaches their icon
    through is a surface the keep-alive must not climb over either."""
    assert set(ui_helpers.TRAY_FLYOUT_CLASSES) <= set(ui_helpers.SHELL_POPUP_CLASSES)


def test_a_window_of_our_own_process_is_neither_a_cover_nor_a_shell_popup():
    """The card's own «بعداً» menu rides a Qt popup class; it must never make
    the card re-assert over itself, and it is not a shell popup either."""
    verdict = _verdict([
        _window("Qt6120QWindowPopupSaveBits", pid=OWN_PID, has_owner=True),
    ])
    assert verdict.foreign_cover is False
    assert verdict.shell_popups == ()


def test_a_shell_popup_that_does_not_overlap_the_card_does_not_suppress():
    verdict = _verdict([_window("#32768", rect=(0, 0, 10, 10))])
    assert verdict.foreign_cover is False
    assert verdict.shell_popups == ()


@pytest.mark.parametrize("hidden", [
    {"visible": False},
    {"cloaked": True},
])
def test_a_hidden_or_cloaked_shell_popup_does_not_suppress(hidden):
    """A closed flyout keeps its HWND; only a visible, painted one may stand
    the keep-alive down, or the card would never return to its band."""
    verdict = _verdict([_window("TopLevelWindowForOverflowXamlIsland", **hidden)])
    assert verdict.shell_popups == ()


def test_an_unnamed_shell_foreground_flyout_still_suppresses():
    """The catch-all: a foreground window of the shell process that is not an
    ordinary app window is one of its flyouts, whatever class it uses."""
    verdict = _verdict([
        _window("SomeFutureFlyoutClass", foreground=True, has_owner=True),
    ])
    assert verdict.shell_popups == ("SomeFutureFlyoutClass",)


def test_a_shell_process_normal_app_window_does_not_suppress():
    """File Explorer is explorer.exe too: a normal app window of the shell
    process is an ordinary cover, not a flyout."""
    verdict = _verdict([
        _window("CabinetWClass", foreground=True, tool_window=False,
                has_owner=False, app_window=True),
    ])
    assert verdict.foreign_cover is True
    assert verdict.shell_popups == ()


def test_a_non_shell_foreground_window_is_ordinary():
    verdict = _verdict([
        _window("Chrome_WidgetWin_1", pid=777, foreground=True,
                tool_window=False, topmost=False),
    ])
    assert verdict.foreign_cover is True
    assert verdict.shell_popups == ()


# --- the card's tick over the injected seam ---------------------------------

class _Seam:
    def __init__(self):
        self.calls = []
        self.verdict = CoverVerdict()

    def move(self, hwnd, insert_after, flags):
        self.calls.append((hwnd, insert_after, flags))
        return True

    def style(self, hwnd):
        return True

    def cover(self, hwnd):
        return self.verdict


def _seam(monkeypatch):
    seam = _Seam()
    monkeypatch.setattr(card_module, "win32_z_move", seam.move)
    monkeypatch.setattr(card_module, "win32_has_topmost_style", seam.style)
    monkeypatch.setattr(card_module, "win32_cover_verdict", seam.cover)
    monkeypatch.setattr(card_module, "sys",
                        types.SimpleNamespace(platform="win32"))
    return seam


def _due():
    row = engine.DueReminder(
        key=DUE_KEY, occurrence=FAKE_TODAY, text="Doctor",
        fire_at=FAKE_NOW - datetime.timedelta(hours=3),
        ack_id=engine.ack_id(DUE_KEY, FAKE_TODAY,
                             {"days_before": 0, "time": "09:00"}),
        days_remaining=0)
    return engine.collapse_due([row])[0]


def _shown_card(qtbot, monkeypatch):
    seam = _seam(monkeypatch)
    card = card_module.ReminderCard()
    qtbot.addWidget(card)
    card.reconcile([_due()], FAKE_NOW)
    card.show()
    QApplication.processEvents()
    seam.calls.clear()
    return card, seam


@pytest.mark.parametrize("class_name", ui_helpers.SHELL_POPUP_CLASSES)
def test_every_listed_class_stands_the_cards_tick_down(qtbot, monkeypatch,
                                                       class_name):
    """The same sweep through the card's own re-assert: each class, classified
    from a fake walk, leaves ``SetWindowPos`` uncalled."""
    card, seam = _shown_card(qtbot, monkeypatch)
    seam.verdict = cover_verdict_from_windows(
        [_window(class_name)], CARD_RECT, OWN_PID, SHELL_PID)
    card._reassert_topmost()
    assert seam.calls == []


def test_the_keep_alive_stands_down_for_the_flyout_and_resumes_after(
        qtbot, monkeypatch):
    card, seam = _shown_card(qtbot, monkeypatch)
    seam.verdict = CoverVerdict(
        foreign_cover=True,
        shell_popups=("TopLevelWindowForOverflowXamlIsland",))
    card._reassert_topmost()
    assert seam.calls == []

    seam.verdict = CoverVerdict(foreign_cover=True)
    card._reassert_topmost()
    assert len(seam.calls) == 1
    assert seam.calls[0][1] == card_module.HWND_TOPMOST


def test_a_menu_above_the_card_also_stands_the_keep_alive_down(qtbot,
                                                              monkeypatch):
    card, seam = _shown_card(qtbot, monkeypatch)
    seam.verdict = CoverVerdict(foreign_cover=True, shell_popups=("#32768",))
    card._topmost_timer.timeout.emit()
    assert seam.calls == []


def test_the_show_and_raise_path_stands_down_for_a_shell_popup(qtbot,
                                                               monkeypatch):
    """The unconditional asks (show, raise, the 0 ms re-settle) must yield to
    a flyout too: opening the card or raising it while the hidden-icons panel
    is up may not climb over the panel."""
    card, seam = _shown_card(qtbot, monkeypatch)
    seam.verdict = CoverVerdict(
        foreign_cover=True,
        shell_popups=("TopLevelWindowForOverflowXamlIsland",))
    card._claim_topmost()
    assert seam.calls == []

    seam.verdict = CoverVerdict()
    card._claim_topmost()
    assert len(seam.calls) == 1
    assert seam.calls[0][1] == card_module.HWND_TOPMOST


def test_the_skip_names_the_classes_at_debug(qtbot, monkeypatch):
    card, seam = _shown_card(qtbot, monkeypatch)
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture(level=logging.DEBUG)
    card_module.logger.addHandler(handler)
    previous = card_module.logger.level
    card_module.logger.setLevel(logging.DEBUG)
    try:
        seam.verdict = CoverVerdict(
            foreign_cover=True,
            shell_popups=("NotifyIconOverflowWindow", "#32768"))
        card._reassert_topmost()
    finally:
        card_module.logger.setLevel(previous)
        card_module.logger.removeHandler(handler)
    text = "\n".join(r.getMessage() for r in records
                     if r.levelno == logging.DEBUG)
    assert "NotifyIconOverflowWindow" in text
    assert "#32768" in text


def test_the_zorder_trace_is_off_unless_asked(qtbot, monkeypatch):
    monkeypatch.delenv(card_module.ZORDER_TRACE_ENV, raising=False)
    card, seam = _shown_card(qtbot, monkeypatch)
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    card_module.logger.addHandler(handler)
    try:
        seam.verdict = CoverVerdict(foreign_cover=True)
        card._reassert_topmost()
    finally:
        card_module.logger.removeHandler(handler)
    assert not any("Z-ORDER TRACE" in r.getMessage() for r in records)


def test_the_zorder_trace_dumps_every_window_above_when_asked(qtbot,
                                                              monkeypatch):
    monkeypatch.setenv(card_module.ZORDER_TRACE_ENV, "1")
    card, seam = _shown_card(qtbot, monkeypatch)
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    card_module.logger.addHandler(handler)
    try:
        seam.verdict = CoverVerdict(
            foreign_cover=True,
            shell_popups=("TopLevelWindowForOverflowXamlIsland",),
            above=(_window("MediaPlayerClassicW", pid=777, tool_window=False),
                   _window("TopLevelWindowForOverflowXamlIsland")),
        )
        card._reassert_topmost()
    finally:
        card_module.logger.removeHandler(handler)
    lines = [r.getMessage() for r in records
             if "Z-ORDER TRACE" in r.getMessage()]
    assert lines
    assert any("class=MediaPlayerClassicW" in line for line in lines)
    assert any("class=TopLevelWindowForOverflowXamlIsland" in line
               for line in lines)
    assert any("verdict=stand down" in line for line in lines)


def test_the_trace_verdict_names_the_re_assert(qtbot, monkeypatch):
    monkeypatch.setenv(card_module.ZORDER_TRACE_ENV, "true")
    card, seam = _shown_card(qtbot, monkeypatch)
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    card_module.logger.addHandler(handler)
    try:
        seam.verdict = CoverVerdict(foreign_cover=True)
        card._reassert_topmost()
    finally:
        card_module.logger.removeHandler(handler)
    lines = [r.getMessage() for r in records
             if "Z-ORDER TRACE" in r.getMessage()]
    assert any("verdict=re-assert" in line for line in lines)
