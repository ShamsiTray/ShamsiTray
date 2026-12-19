"""Tests for utils.native_events: the WM_TIMECHANGE native event filter.

The filter runs on every platform (it is installed unconditionally), so the
parsing path can be exercised on Linux by feeding it hand-built MSG structs.
"""
import ctypes
import ctypes.wintypes

import pytest

from utils.native_events import TimeChangeEventFilter

WM_TIMECHANGE = 0x001E
WM_NOTHING = 0x0200  # WM_USER: an unrelated message id


def _win_msg(message_id: int):
    """Build a real Windows MSG struct.

    Returns the struct alongside its address: the filter dereferences that
    address, so the struct must stay alive for the whole call - the address of
    a function-local struct points at freed memory once this returns (CPython
    usually leaves the old bytes in place, which is why the tests ever passed).
    """
    msg = ctypes.wintypes.MSG()
    msg.message = message_id
    return msg, ctypes.addressof(msg)


def test_non_windows_events_are_ignored():
    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append(1))
    result = filt.nativeEventFilter("some_other_BUS", 1234)
    assert result == (False, 0)
    assert seen == []


def test_null_message_is_handled():
    filt = TimeChangeEventFilter(lambda: pytest.fail("must not fire"))
    assert filt.nativeEventFilter("windows_generic_MSG", None) == (False, 0)


def test_timechange_message_fires_callback():
    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append(1))
    msg, addr = _win_msg(WM_TIMECHANGE)
    assert filt.nativeEventFilter("windows_generic_MSG", addr) == (False, 0)
    assert seen == [1]


def test_other_windows_messages_do_not_fire():
    filt = TimeChangeEventFilter(lambda: pytest.fail("must not fire"))
    msg, addr = _win_msg(WM_NOTHING)
    assert filt.nativeEventFilter("windows_generic_MSG", addr) == (False, 0)


def test_dispatcher_message_type_is_also_watched():
    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append(1))
    msg, addr = _win_msg(WM_TIMECHANGE)
    filt.nativeEventFilter("windows_dispatcher_MSG", addr)
    assert seen == [1]


def test_pyside6_qbytearray_event_types_are_watched():
    """PySide6 hands the filter a QByteArray event type, not a str.

    The production path: a str-only compare never matched either watched
    message under the port, so the callbacks never ran. The str tests above
    keep covering the ctypes parsing; this one pins the binding's own type.
    """
    from PySide6.QtCore import QByteArray

    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append(1),
                                 on_setting_change_callback=seen.append)
    msg, section_buf, addr = _setting_msg(WM_SETTINGCHANGE, "ImmersiveColorSet")
    filt.nativeEventFilter(QByteArray(b"windows_generic_MSG"), addr)
    assert seen == ["ImmersiveColorSet"]

    msg, addr = _win_msg(WM_TIMECHANGE)
    filt.nativeEventFilter(QByteArray(b"windows_dispatcher_MSG"), addr)
    assert seen == ["ImmersiveColorSet", 1]


def test_pyside6_qbytearray_unrelated_type_is_ignored():
    from PySide6.QtCore import QByteArray

    filt = TimeChangeEventFilter(lambda: pytest.fail("must not fire"))
    msg, addr = _win_msg(WM_NOTHING)
    assert filt.nativeEventFilter(QByteArray(b"some_other_BUS"), addr) == (False, 0)


def test_zeroed_message_buffer_is_safe():
    """A pointer to an unexpected/zeroed buffer reads message=0: no fire.

    (A truly wild pointer cannot be guarded in userspace - ctypes deref
    would fault the process - so the reachable safety boundary is the null
    check plus benign parses of whatever memory a real OS hands over.)
    """
    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append(1))
    buf = ctypes.create_string_buffer(512)  # zeroed, readable, MSG-sized+
    result = filt.nativeEventFilter("windows_generic_MSG", ctypes.addressof(buf))
    assert result == (False, 0)
    assert seen == []


def test_non_callable_callback_is_safe():
    filt = TimeChangeEventFilter(None)
    msg, addr = _win_msg(WM_TIMECHANGE)
    assert filt.nativeEventFilter("windows_generic_MSG", addr) == (False, 0)


def test_raising_callback_is_contained():
    """A failing callback must be logged and swallowed, never crash the loop."""
    import logging

    def boom():
        raise RuntimeError("callback exploded")

    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    module_logger = logging.getLogger("utils.native_events")
    capture = Capture()
    module_logger.addHandler(capture)
    try:
        filt = TimeChangeEventFilter(boom)
        msg, addr = _win_msg(WM_TIMECHANGE)
        result = filt.nativeEventFilter("windows_generic_MSG", addr)
    finally:
        module_logger.removeHandler(capture)

    assert result == (False, 0)
    assert any("native event filter" in r for r in records)


# --- WM_SETTINGCHANGE / theme broadcast ---------------------------------------------

WM_SETTINGCHANGE = 0x001A


def _setting_msg(message_id: int, section: str):
    """A MSG with a real wide-string lParam, like Windows sends.

    Returns the MSG, the section buffer and the MSG's address. All three must
    outlive the filter call: lParam points INTO the buffer and the filter
    dereferences the MSG address.
    """
    msg = ctypes.wintypes.MSG()
    msg.message = message_id
    section_buf = ctypes.create_unicode_buffer(section)
    msg.lParam = ctypes.cast(section_buf, ctypes.c_void_p).value
    return msg, section_buf, ctypes.addressof(msg)


def test_settingchange_color_set_fires_callback_with_section():
    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append("time"),
                                 on_setting_change_callback=seen.append)
    msg, section_buf, addr = _setting_msg(WM_SETTINGCHANGE, "ImmersiveColorSet")
    filt.nativeEventFilter("windows_generic_MSG", addr)
    assert seen == ["ImmersiveColorSet"]


def test_settingchange_other_sections_are_ignored():
    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append("time"),
                                 on_setting_change_callback=seen.append)
    msg, section_buf, addr = _setting_msg(WM_SETTINGCHANGE, "Environment")
    filt.nativeEventFilter("windows_generic_MSG", addr)
    assert seen == []


def test_settingchange_section_is_read_with_a_cap_and_stops_at_the_terminator():
    """An unbounded c_wchar_p read walks an unterminated payload arbitrarily
    far, so the read is a wchar walk capped at 32 chars."""
    # 64 wchar of 'A' with no terminator anywhere inside the buffer.
    unterminated = (ctypes.c_wchar * 64)()
    for i in range(64):
        unterminated[i] = "A"
    assert TimeChangeEventFilter._setting_change_section(
        ctypes.addressof(unterminated)) == "A" * 32

    # A real, terminated section still reads back whole.
    buf = ctypes.create_unicode_buffer("ImmersiveColorSet")
    assert TimeChangeEventFilter._setting_change_section(
        ctypes.addressof(buf)) == "ImmersiveColorSet"


def test_settingchange_null_lparam_is_safe():
    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append("time"),
                                 on_setting_change_callback=seen.append)
    msg = ctypes.wintypes.MSG()
    msg.message = WM_SETTINGCHANGE
    msg.lParam = 0
    assert filt.nativeEventFilter("windows_generic_MSG", ctypes.addressof(msg)) == (False, 0)
    assert seen == []


def test_settingchange_without_callback_is_safe():
    filt = TimeChangeEventFilter(None)  # no second callback wired
    msg, section_buf, addr = _setting_msg(WM_SETTINGCHANGE, "ImmersiveColorSet")
    assert filt.nativeEventFilter("windows_generic_MSG", addr) == (False, 0)


# --- WM_POWERBROADCAST / resume ----------------------------------------------------
#
# A sleep can swallow the minute tick that was armed before it: the timer fires
# late, and a reminder that came due meanwhile waits for it. The resume broadcast
# is what puts the tick back on the wall clock, so it rides the same coalesced
# refresh a clock change does.

WM_POWERBROADCAST = 0x0218
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_APMSUSPEND = 0x0004


def _power_msg(wparam: int):
    msg = ctypes.wintypes.MSG()
    msg.message = WM_POWERBROADCAST
    msg.wParam = wparam
    return msg, ctypes.addressof(msg)


@pytest.mark.parametrize("wparam", [PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND])
def test_a_resume_broadcast_fires_the_time_refresh(wparam):
    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append(1))
    msg, addr = _power_msg(wparam)
    assert filt.nativeEventFilter("windows_generic_MSG", addr) == (False, 0)
    assert seen == [1]


def test_a_suspend_broadcast_does_not_fire_the_time_refresh():
    """Only the resume half matters: suspending is not a reason to reschedule."""
    seen = []
    filt = TimeChangeEventFilter(lambda: seen.append(1))
    msg, addr = _power_msg(PBT_APMSUSPEND)
    filt.nativeEventFilter("windows_generic_MSG", addr)
    assert seen == []
