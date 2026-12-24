"""Native-HWND topmost behaviour of the reminder card.

The offscreen platform has no real window handles, so these tests only run on
a Windows desktop with ``QT_QPA_PLATFORM=windows``. The same code paths are
driven through the injected seam in ``test_reminder_wiring`` for every other
environment; what only a real HWND can answer is whether ``SetWindowPos``
actually re-claims ``WS_EX_TOPMOST`` and where the card lands in the real
Z order.
"""
import ctypes
import datetime
import os
import sys

import jdatetime
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from core import reminder_engine as engine
from ui.widgets.reminder_card import ReminderCard
from utils import ui_helpers

QT_PLATFORM = os.environ.get("QT_QPA_PLATFORM", "")

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="Win32 only"),
    pytest.mark.skipif(
        QT_PLATFORM != "windows",
        reason="needs real HWNDs (run with QT_QPA_PLATFORM=windows)"),
]

FAKE_NOW = datetime.datetime(2025, 10, 10, 12, 0, 0)
FAKE_TODAY = jdatetime.date(1404, 7, 18)
DUE_KEY = "1404-07-18"

GW_HWNDNEXT = 2


def _due(fire_at=None):
    if fire_at is None:
        fire_at = FAKE_NOW - datetime.timedelta(hours=3)
    row = engine.DueReminder(
        key=DUE_KEY, occurrence=FAKE_TODAY, text="Doctor", fire_at=fire_at,
        ack_id=engine.ack_id(DUE_KEY, FAKE_TODAY,
                             {"days_before": 0, "time": "09:00"}),
        days_remaining=0)
    return engine.collapse_due([row])[0]


def _card(qtbot):
    card = ReminderCard()
    qtbot.addWidget(card)
    card.reconcile([_due()], FAKE_NOW)
    card.show()
    QTest.qWait(60)
    return card


def _hwnd(widget) -> int:
    return int(widget.winId())


def _wait_for_style(widget, timeout_ms=100) -> bool:
    """Poll for ``WS_EX_TOPMOST`` the way a user would see it settle."""
    waited = 0
    while waited <= timeout_ms:
        if ui_helpers.win32_has_topmost_style(_hwnd(widget)):
            return True
        QTest.qWait(10)
        waited += 10
    return ui_helpers.win32_has_topmost_style(_hwnd(widget))


def _z_order() -> list:
    """Every top-level window's HWND, top of the Z order first."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetTopWindow.argtypes = [ctypes.c_void_p]
    user32.GetTopWindow.restype = ctypes.c_void_p
    user32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.GetWindow.restype = ctypes.c_void_p
    order = []
    hwnd = user32.GetTopWindow(None)
    while hwnd:
        order.append(hwnd)
        hwnd = user32.GetWindow(hwnd, GW_HWNDNEXT)
    return order


def _strip_topmost(widget) -> None:
    """Simulate another window taking the band: a plain HWND_NOTOPMOST move."""
    ui_helpers.win32_z_move(_hwnd(widget), -2,  # HWND_NOTOPMOST
                            ui_helpers._SWP_NOMOVE_NOSIZE_NOACTIVATE)


def test_the_ordering_under_the_calendar_keeps_the_card_above_a_full_size_window(
        qtbot):
    """P7's reported shape: the card kept its anchor while the calendar was
    open, but the old ``HWND_BOTTOM`` sink also stripped ``WS_EX_TOPMOST``,
    so a browser window covered the card and it looked as if it had gone.
    Ordered beneath the calendar the card stays in the calendar's band -
    below the calendar, above every ordinary window - with its geometry
    untouched, and the band is still its own once the popup closes."""
    card = _card(qtbot)
    browser = QWidget()
    qtbot.addWidget(browser)
    browser.setGeometry(0, 0, 1400, 900)
    browser.show()
    browser.raise_()
    QTest.qWait(80)

    calendar = QWidget()
    qtbot.addWidget(calendar)
    calendar.setWindowFlags(Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool)
    calendar.setGeometry(card.x() - 200, card.y() - 200, 340, 330)
    calendar.show()
    QTest.qWait(80)

    geometry = card.frameGeometry()
    card.order_below(calendar)
    QTest.qWait(80)
    order = _z_order()
    assert order.index(_hwnd(calendar)) < order.index(_hwnd(card))
    assert order.index(_hwnd(card)) < order.index(_hwnd(browser))
    assert card.isVisible()
    assert card.frameGeometry() == geometry
    assert ui_helpers.win32_has_topmost_style(_hwnd(card)) is True

    calendar.hide()
    QTest.qWait(40)
    card.raise_()
    assert _wait_for_style(card, timeout_ms=100)
    assert card.frameGeometry() == geometry


def _windows_of(pid: int) -> list:
    """Every visible top-level HWND the given process owns.

    Hidden windows are skipped: a Python process also owns its IME/TSF
    helper windows, and an enum can return one of those before the helper's
    real window, leaving the cover test with a handle that cannot cover
    anything."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found = []
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p,
                                       ctypes.c_void_p)
    user32.EnumWindows.argtypes = [callback_type, ctypes.c_void_p]
    user32.EnumWindows.restype = ctypes.c_bool
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p,
                                                ctypes.POINTER(ctypes.c_ulong)]
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.IsWindowVisible.restype = ctypes.c_bool

    def callback(hwnd, _lparam):
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    user32.EnumWindows(callback_type(callback), None)
    return found


def _cover_with(foreign_hwnd: int, widget) -> None:
    """Put a foreign window over ``widget``'s rect, topmost and not activated."""
    rect = widget.frameGeometry()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                    ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = ctypes.c_bool
    user32.SetWindowPos(foreign_hwnd, -1, rect.left(), rect.top(),
                        max(rect.width(), 120), max(rect.height(), 120),
                        0x0040)  # SWP_SHOWWINDOW


@pytest.fixture
def foreign_window(qtbot):
    """A real window of ANOTHER process (a console), killed at teardown."""
    import subprocess

    if sys.platform != "win32":
        pytest.skip("Win32 only")
    script = (
        "import ctypes\n"
        "from ctypes import wintypes\n"
        "u = ctypes.WinDLL('user32', use_last_error=True)\n"
        "u.CreateWindowExW.argtypes = [ctypes.c_ulong, ctypes.c_wchar_p,"
        " ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,"
        " ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,"
        " ctypes.c_void_p, ctypes.c_void_p]\n"
        "u.CreateWindowExW.restype = ctypes.c_void_p\n"
        "u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]\n"
        "h = u.CreateWindowExW(0, 'STATIC', 'ShamsiTrayTestHelper',"
        " 0x10CF0000, 60, 60, 240, 140, None, None, None, None)\n"
        "u.ShowWindow(h, 5)\n"
        # Pump messages: the cover's cross-process SetWindowPos waits for
        # this thread to process the window-position message, so a sleeping
        # helper hangs the parent (and one that wakes and exits early
        # leaves nothing to cover the card).
        "u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG),"
        " ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]\n"
        "u.GetMessageW.restype = ctypes.c_int\n"
        "u.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]\n"
        "u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]\n"
        "msg = wintypes.MSG()\n"
        "while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:\n"
        "    u.TranslateMessage(ctypes.byref(msg))\n"
        "    u.DispatchMessageW(ctypes.byref(msg))\n"
    )
    # A helper that owns its own top-level window: a console child's HWND can
    # belong to the host's terminal process instead of the child, leaving
    # this fixture with nothing to find and silently skipping the cover test.
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        creationflags=0x08000000)  # CREATE_NO_WINDOW
    try:
        hwnd = None
        for _ in range(100):
            handles = _windows_of(process.pid)
            if handles:
                hwnd = handles[0]
                break
            QTest.qWait(20)
        if hwnd is None:
            pytest.fail("the helper process never created its window",
                        pytrace=False)
        yield hwnd
    finally:
        process.kill()
        process.wait(timeout=10)


def test_a_stripped_card_with_nothing_foreign_over_it_is_left_alone(qtbot):
    """The keep-alive asks a narrower question than "am I topmost": a window
    of our OWN process above the card is not a cover, so the tick makes no
    Win32 call and the stripped style simply stays stripped - which is the
    point (the card's own «بعداً» menu is such a window)."""
    card = _card(qtbot)
    own = QWidget()
    qtbot.addWidget(own)
    own.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    own.setGeometry(card.frameGeometry())
    own.show()
    own.raise_()
    QTest.qWait(60)
    _strip_topmost(card)
    QTest.qWait(50)
    assert ui_helpers.win32_covered_by_foreign(_hwnd(card)) is False
    card._topmost_timer.timeout.emit()
    QTest.qWait(60)
    assert ui_helpers.win32_has_topmost_style(_hwnd(card)) is False


def test_a_foreign_window_over_the_card_earns_the_band_back(
        qtbot, foreign_window):
    """The case the keep-alive exists for: another program's topmost window
    sits over the card, the card lost its band, and one tick puts it back."""
    card = _card(qtbot)
    _cover_with(foreign_window, card)
    QTest.qWait(120)
    assert ui_helpers.win32_covered_by_foreign(_hwnd(card)) is True
    _strip_topmost(card)
    QTest.qWait(50)
    assert ui_helpers.win32_has_topmost_style(_hwnd(card)) is False
    card._topmost_timer.timeout.emit()
    QTest.qWait(80)
    assert ui_helpers.win32_has_topmost_style(_hwnd(card)) is True


def test_the_snooze_menu_ends_up_above_the_card(qtbot):
    """P1: the popup the card owns is placed at the top of the band once it
    has a handle, so the card's own keep-alive cannot cover it."""
    card = _card(qtbot)
    row = card._rows[0]
    menu = row._build_snooze_menu()
    try:
        menu.popup(card.mapToGlobal(card.rect().center()))
        QTest.qWait(120)  # aboutToShow, then the 0 ms placement
        order = _z_order()
        assert order.index(_hwnd(menu)) < order.index(_hwnd(card))
    finally:
        menu.close()
        menu.deleteLater()


def test_the_raised_card_sits_above_a_topmost_and_a_full_size_window(qtbot):
    """The visible cost from the log: a non-topmost full-size window (a
    browser) and another always-on-top window both above the card. A raised
    card must end above both."""
    card = _card(qtbot)
    peer = QWidget()
    qtbot.addWidget(peer)
    peer.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    peer.setGeometry(20, 20, 200, 120)
    peer.show()
    peer.raise_()
    QTest.qWait(60)
    browser = QWidget()
    qtbot.addWidget(browser)
    browser.setGeometry(0, 0, 1400, 900)
    browser.show()
    browser.raise_()
    QTest.qWait(80)

    card.raise_()
    QTest.qWait(120)  # the raise's 0 ms re-settle plus the Z move

    order = _z_order()
    card_index = order.index(_hwnd(card))
    assert ui_helpers.win32_has_topmost_style(_hwnd(card)) is True
    assert card_index < order.index(_hwnd(peer))
    assert card_index < order.index(_hwnd(browser))


def test_the_real_verdict_treats_an_ordinary_cover_as_no_shell_popup(
        qtbot, foreign_window):
    """G7's real half: another program's ordinary window is still a cover - the
    verdict excludes only the shell's own surfaces - so the keep-alive still
    beats it. The flyout classes themselves cannot be opened headless;
    ``test_reminder_card_shell_popups`` pins them over a fake window list."""
    card = _card(qtbot)
    _cover_with(foreign_window, card)
    QTest.qWait(120)
    verdict = ui_helpers.win32_cover_verdict(_hwnd(card))
    assert verdict.foreign_cover is True
    assert ui_helpers.win32_covered_by_foreign(_hwnd(card)) is True
    assert verdict.shell_popups == ()


def test_the_shell_process_and_its_classes_resolve_on_a_real_desktop():
    """The flyout catch-all keys on the process that owns the taskbar, so it
    must resolve on a real desktop - and the taskbar's own class is a shell
    popup under it, while a File Explorer window of that same process is an
    ordinary app window, not a flyout."""
    shell_pid = ui_helpers._shell_process_id()
    assert isinstance(shell_pid, int) and shell_pid > 0
    taskbar = ui_helpers.AboveWindow(
        hwnd=0, class_name="Shell_TrayWnd", pid=shell_pid, rect=(0, 0, 10, 10),
        visible=True, cloaked=False, foreground=False, topmost=True,
        tool_window=True, has_owner=False, app_window=False)
    assert ui_helpers._is_shell_popup(taskbar, shell_pid) is True
    explorer = ui_helpers.AboveWindow(
        hwnd=0, class_name="CabinetWClass", pid=shell_pid,
        rect=(0, 0, 10, 10), visible=True, cloaked=False, foreground=True,
        topmost=False, tool_window=False, has_owner=False, app_window=True)
    assert ui_helpers._is_shell_popup(explorer, shell_pid) is False
    overflow = ui_helpers.AboveWindow(
        hwnd=0, class_name="TopLevelWindowForOverflowXamlIsland", pid=shell_pid,
        rect=(0, 0, 10, 10), visible=True, cloaked=False, foreground=False,
        topmost=True, tool_window=True, has_owner=False, app_window=False)
    assert ui_helpers._is_shell_popup(overflow, shell_pid) is True
