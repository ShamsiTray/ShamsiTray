"""
UI Helper Functions
-------------------

This module contains utility functions related to creating or manipulating
UI elements, such as dynamically drawing pixmaps or building shared stylesheets.
"""
import ctypes
import sys
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QAbstractScrollArea,
                               QApplication, QComboBox,
                               QPushButton, QScrollArea, QStyle, QStyleOptionComboBox,
                               QStylePainter, QWidget)

from config import APP_CONFIG
from utils.date_utils import from_persian_digits
from utils.logger import setup_logging

logger = setup_logging(__name__)

# Gap kept between a popup menu and the edge of the work area, in logical
# pixels. Qt already flips or shifts a popup that would not fit, so nothing ever
# clips - this only stops the result from butting flat against the right or
# bottom wall with no breathing room, which reads as "cut off" even when the
# menu is fully visible.
MENU_EDGE_MARGIN = 8


def clamp_popup_to_work_area(popup, global_pos: QPoint, *, margin: int = MENU_EDGE_MARGIN) -> QPoint:
    """Return a position for ``popup`` at ``global_pos`` that keeps a margin.

    Qt keeps a popup on screen by flipping or shifting it, but a menu opened at
    a cursor already near the bottom-right corner ends up flush against the work
    area edge. This nudges the anchor back inside by ``margin`` logical pixels
    instead, which is what the user reads as a deliberate placement.

    The popup's own size is measured from ``sizeHint`` rather than ``width()``:
    a never-shown menu has no geometry yet, but its hint is what Qt will use.
    Falls back to the primary screen when the cursor is on none (RDP
    disconnect), and returns ``global_pos`` untouched if the popup is larger
    than the work area - clamping would then fight Qt's own centring.
    """
    screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
    if screen is None:
        return global_pos
    geo = screen.availableGeometry()

    width = popup.sizeHint().width() or popup.width()
    height = popup.sizeHint().height() or popup.height()
    if width >= geo.width() or height >= geo.height():
        return global_pos

    x = min(global_pos.x(), geo.right() - margin - width + 1)
    y = min(global_pos.y(), geo.bottom() - margin - height + 1)
    # Only the far edges move; a popup near the top-left must not be pushed
    # away from the cursor.
    x = max(x, geo.left() + margin)
    y = max(y, geo.top() + margin)
    return QPoint(int(x), int(y))


def nudge_popup_inside_work_area(popup, *, margin: int = MENU_EDGE_MARGIN) -> None:
    """Pull an already-positioned popup back from the work-area edges.

    For menus Qt shows itself rather than ones the app calls ``exec()`` on (the
    tray menu, via ``setContextMenu``): there is no anchor to adjust, so the
    only chance is to move the window once it has been placed. Call from
    ``showEvent`` - moving a hidden popup would be undone by the show itself.
    """
    if not popup.isVisible():
        return
    screen = QApplication.screenAt(popup.frameGeometry().center()) or QApplication.primaryScreen()
    if screen is None:
        return
    geo = screen.availableGeometry()
    frame = popup.frameGeometry()

    # A margin wider than the free space on its axis makes the two edge rules
    # fight: the left/top pair would overwrite the right/bottom pair and push
    # the popup back out of the work area. Shrink each margin to what that axis
    # actually has to give, so the rules agree - or the popup simply fills it.
    margin_x = min(margin, max(0, (geo.width() - frame.width()) // 2))
    margin_y = min(margin, max(0, (geo.height() - frame.height()) // 2))

    x, y = frame.x(), frame.y()
    if frame.right() > geo.right() - margin_x:
        x = geo.right() - margin_x - frame.width() + 1
    if frame.bottom() > geo.bottom() - margin_y:
        y = geo.bottom() - margin_y - frame.height() + 1
    if frame.left() < geo.left() + margin_x:
        x = geo.left() + margin_x
    if frame.top() < geo.top() + margin_y:
        y = geo.top() + margin_y

    if (x, y) != (frame.x(), frame.y()):
        popup.move(x, y)

def center_on_screen(widget, screen=None) -> None:
    """Center a never-shown top-level widget over a work area.

    The tray-owned dialog family (update popup, progress card, their notices)
    has no owner window: Qt's Dialog placement is only meaningful against a
    parent, so these surfaces decide their own geometry the way
    ``ConfirmDialog.center_over_parent(None)`` does for the themed cards.
    ``screen`` names the surface's own screen - the tray's, for the update
    family - so a tray on a secondary monitor presents there; None falls back
    to the primary work area. Call before ``show()`` with the widget already
    at its final size.

    The move is clamped inside the work area: a card wider or taller than it
    (a narrow work area) would otherwise park half outside, and the download
    card's progress bar is exactly the part that must stay visible there.
    """
    if screen is None:
        screen = QApplication.primaryScreen()
    if screen is None:
        return
    geo = screen.availableGeometry()
    # The half-open right()+1-width bound is the rule clamp_popup_to_work_area
    # already computes (its outer clamp is left+margin, so there the +1 is
    # load-bearing). Here the outer left/top max is the load-bearing clamp:
    # any width the inner bound would floor below left is floored by the max
    # with or without the +1 - the bound is kept for the one shared rule.
    widget.move(max(geo.left(), min(geo.center().x() - widget.width() // 2,
                                    geo.right() + 1 - widget.width())),
                max(geo.top(), min(geo.center().y() - widget.height() // 2,
                                   geo.bottom() + 1 - widget.height())))


def window_height_for_screen(widget, desired: int) -> int:
    """Keep a tool window's design height unless its screen cannot fit it."""
    screen = widget.screen()
    available = screen.availableGeometry().height() if screen else 0
    return min(desired, available) if available > 0 else desired


def paint_rounded_card(painter: QPainter, rect, fill_color, border_color, radius: float) -> QPainterPath:
    """Paint the app's rounded-card background (antialiased fill + 1px border).

    Shared by every frameless surface (base window, dialogs, popups) which used
    to carry four near-identical paintEvent bodies. Returns the path so callers
    that clip children to the card (the base window) can reuse it. ``rect`` is
    the widget rect; the card is inset by 1px on each side so the border is not
    clipped at the window edge.
    """
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(rect).adjusted(1, 1, -1, -1), radius, radius)
    painter.fillPath(path, QColor(fill_color))
    painter.setPen(QColor(border_color))
    painter.drawPath(path)
    return path


class FramelessDragMixin:
    """Shared drag logic and Qt mouse-event routing for frameless surfaces.

    Was duplicated in three places (base window, ConfirmDialog,
    DownloadUpdateDialog) with slightly different clamping; the mixin keeps one
    implementation. It also carries the ``mousePressEvent``/``mouseMoveEvent``/
    ``mouseReleaseEvent`` wrappers those hosts each repeated verbatim, so mixing
    this class in is the whole integration. Configure via the
    ``drag_strip_height`` class attribute: an int restricts dragging to a top
    strip of that many logical pixels (the calendar/tool windows drag by their
    title area only), ``None`` makes the whole blank surface draggable
    (dialogs). ``drag_bottom_keep_visible`` tunes the vertical clamp: ``None``
    keeps the window fully inside the work area, so a dialog's bottom buttons
    never come to rest behind the taskbar (dialogs), while an int N keeps only
    the top N px of the window reachable ABOVE the work area's bottom edge -
    the tool windows' historical rule, letting the body hang over the taskbar
    strip without ever losing the top behind it. A card can never be lost
    off-screen.

    Interactive children (buttons, inputs) consume their own mouse events, so a
    press on them never reaches these handlers and never starts a drag.
    ``handle_drag_press`` takes ``respect_strip=False`` for a host that hands
    the grab to an explicit handle instead (see ``FramelessDragForwarder``).
    """

    drag_strip_height: Optional[int] = None
    drag_bottom_keep_visible: Optional[int] = None
    _drag_position: Optional[QPoint] = None

    def handle_drag_press(self, event, *, respect_strip: bool = True) -> bool:
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        strip = self.drag_strip_height if respect_strip else None
        if strip is not None and event.position().y() >= strip:
            return False
        self._drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        event.accept()
        return True

    def handle_drag_move(self, event) -> bool:
        if not (event.buttons() & Qt.MouseButton.LeftButton) or self._drag_position is None:
            return False
        new_pos = event.globalPosition().toPoint() - self._drag_position
        # Clamp against the whole virtual desktop, not the screen under the
        # cursor: that screen flips as the cursor crosses a monitor boundary,
        # and clamping to the new one teleports the window to its left edge
        # while the window itself is still mostly on the old screen.
        primary = QApplication.primaryScreen()
        if primary is not None:
            # Both clamps ride the work area, union across monitors so a drag
            # between them keeps spanning the desktop (the taskbar strip is
            # not usable desktop for either rule), with the virtual geometry
            # as the fallback when the platform reports nothing usable.
            desktop = primary.availableVirtualGeometry()
            if desktop.isNull():
                desktop = primary.virtualGeometry()
            keep_visible = self.drag_bottom_keep_visible
            new_pos.setX(max(desktop.left(), min(new_pos.x(), desktop.right() - self.width())))
            y_max = desktop.bottom() - self.height() if keep_visible is None else desktop.bottom() - keep_visible
            new_pos.setY(max(desktop.top(), min(new_pos.y(), y_max)))
            self.move(new_pos)
        event.accept()
        return True

    def handle_drag_release(self, event) -> bool:
        if self._drag_position is None:
            return False
        self._drag_position = None
        event.accept()
        return True

    # --- Qt event routing ---------------------------------------------------------

    def mousePressEvent(self, event):
        if self.handle_drag_press(event):
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.handle_drag_move(event):
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.handle_drag_release(event):
            return
        super().mouseReleaseEvent(event)


class FramelessDragForwarder:
    """Hand a child surface's own mouse events to its window's drag handlers.

    ``FramelessDragMixin`` grabs a window from a strip at its own top edge. A
    surface whose content starts on that edge has no strip to spare - the
    presses belong to the content - so the host turns the strip off
    (``drag_strip_height = 0``) and this forwards the grab from the blank
    patches that should still drag. The move, the clamp and the grab stay in
    the mixin; only the entry point differs. A host that is mostly interactive
    (the help window's section rail) narrows the grip in
    ``_drag_press_is_grip`` and keeps its own presses everywhere else.
    """

    def _drag_host(self):
        host = self.window()
        return host if isinstance(host, FramelessDragMixin) else None

    def _drag_press_is_grip(self, event) -> bool:
        return True

    def mousePressEvent(self, event):
        host = self._drag_host()
        if (self._drag_press_is_grip(event) and host is not None
                and host.handle_drag_press(event, respect_strip=False)):
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        host = self._drag_host()
        if host is not None and host.handle_drag_move(event):
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        host = self._drag_host()
        if host is not None and host.handle_drag_release(event):
            return
        super().mouseReleaseEvent(event)


class FramelessDragHandle(FramelessDragForwarder, QWidget):
    """A blank patch of a frameless window that drags it - an explicit grip.

    Laid across the blank areas a window must still be movable by once no top
    strip can carry the drag (the help window's caption row beside its buttons).
    """


# The virtual-key codes of the mouse buttons the hover driver cross-checks
# against Windows (VK_LBUTTON, VK_RBUTTON, VK_MBUTTON). GetAsyncKeyState sets
# the 0x8000 bit of its answer for every key that is physically down.
_MOUSE_BUTTON_VKS = (0x01, 0x02, 0x04)

# A corner of a window where nothing lives (an inert spot on the drag strip):
# the target of the synthetic button releases and of the parked-cursor move.
_INERT_FEED_POS = QPoint(2, 2)


def _win32_capture_hwnd() -> int:
    """(Windows) The window that currently holds the mouse capture, or 0.

    Capture is thread-scoped, so this only answers for the GUI thread."""
    user32 = ctypes.windll.user32
    user32.GetCapture.restype = ctypes.c_void_p
    return user32.GetCapture() or 0


def _win32_release_capture() -> None:
    """(Windows) Release the calling thread's mouse capture."""
    ctypes.windll.user32.ReleaseCapture()


# Win32's "top of the topmost band". A plain Python -1 crosses a bare ctypes
# call as a 32-bit int and loses its sign extension on the way to the pointer
# argument - see ``_typed_user32``.
HWND_TOPMOST = -1
# The other half of the band: "back among the ordinary windows".
HWND_NOTOPMOST = -2
_SWP_NOMOVE_NOSIZE_NOACTIVATE = 0x2 | 0x1 | 0x10
_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
# GetWindow's "next window above this one in the Z order": the walk the
# covered-verdict climbs.
GW_HWNDPREV = 3
# GetWindow's owner query: a popup menu or a shell flyout has one, an ordinary
# application window does not.
GW_OWNER = 4
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000
# DwmGetWindowAttribute's cloak flag: a suspended UWP app or a virtual
# desktop's other windows keep a rect and stay "visible" to Win32, and only
# the DWM knows they paint nothing.
DWMWA_CLOAKED = 14

# The notification area's overflow panel - the only way to reach a tray icon
# that does not fit on the strip. It answers a second question besides the
# keep-alive's: reaching such an icon means opening this panel first, and that
# press takes the foreground before the icon's own click is delivered, so a
# popup dismissed by it must read the reach as the tray rather than as another
# program (``win32_foreground_is_tray_flyout``).
TRAY_FLYOUT_CLASSES = (
    "NotifyIconOverflowWindow",             # Windows 10's hidden-icons flyout
    "TopLevelWindowForOverflowXamlIsland",  # Windows 11's hidden-icons flyout
)
_TRAY_FLYOUT_CLASSES_CASEFOLD = frozenset(
    name.casefold() for name in TRAY_FLYOUT_CLASSES)

# The topmost keep-alive must never climb over a menu or one of the shell's own
# flyouts: they share the topmost band with the reminder card, and re-claiming
# the band while one is up puts the card on top of the menu the user just
# opened. The class names are Win32's stable identifiers. Probed on a Windows
# 11 (24H2) desktop with the overflow flyout open: the hidden-icons panel is
# "TopLevelWindowForOverflowXamlIsland" (titled "System tray overflow window.",
# owned by explorer.exe), and the Quick Settings/calendar flyouts ride
# "Xaml_WindowedPopupClass" (titled "PopupHost", owned by Shell_TrayWnd).
SHELL_POPUP_CLASSES = (
    *TRAY_FLYOUT_CLASSES,
    "#32768",                               # every Win32 popup menu
    "XamlExplorerHostIslandWindow",         # Windows 11's shell flyout host
    "Xaml_WindowedPopupClass",              # Windows 11's shell popup host
    "Windows.UI.Core.CoreWindow",           # UWP/shell flyouts
    "Shell_TrayWnd",                        # the taskbar
    "Shell_SecondaryTrayWnd",               # every secondary taskbar
    "DV2ControlHost",                       # taskbar jump lists
)
_SHELL_POPUP_CLASSES_CASEFOLD = frozenset(
    name.casefold() for name in SHELL_POPUP_CLASSES)


class _WIN32_RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

# The one typed user32 the Z movers share, built on first use. Declaring the
# prototypes is not bookkeeping: without ``argtypes`` ctypes passes Python ints
# as 32-bit C ints, so ``HWND_TOPMOST`` (-1) reaches the pointer argument as
# 0x00000000FFFFFFFF instead of a window handle, ``SetWindowPos`` refuses it,
# and the caller - which cannot see the error - believes the card was raised.
# That silent refusal is how the reminder card lost its band for good after the
# first sink. ``use_last_error`` makes a refusal nameable.
_typed_user32_dll = None


def _typed_user32():
    """The typed user32 singleton (lazily loaded, signatures declared once)."""
    global _typed_user32_dll
    if _typed_user32_dll is None:
        dll = ctypes.WinDLL("user32", use_last_error=True)
        dll.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int,
                                     ctypes.c_uint]
        dll.SetWindowPos.restype = ctypes.c_bool
        dll.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        dll.GetWindowLongW.restype = ctypes.c_long
        dll.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        dll.GetWindow.restype = ctypes.c_void_p
        dll.IsWindowVisible.argtypes = [ctypes.c_void_p]
        dll.IsWindowVisible.restype = ctypes.c_bool
        dll.GetWindowThreadProcessId.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        dll.GetWindowThreadProcessId.restype = ctypes.c_ulong
        dll.GetWindowRect.argtypes = [ctypes.c_void_p,
                                      ctypes.POINTER(_WIN32_RECT)]
        dll.GetWindowRect.restype = ctypes.c_bool
        dll.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                      ctypes.c_int]
        dll.GetClassNameW.restype = ctypes.c_int
        dll.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        dll.FindWindowW.restype = ctypes.c_void_p
        dll.GetForegroundWindow.argtypes = []
        dll.GetForegroundWindow.restype = ctypes.c_void_p
        _typed_user32_dll = dll
    return _typed_user32_dll


# The DWM query behind the cloak verdict: the one thing Win32's own
# ``IsWindowVisible`` cannot answer. Loaded lazily and separately, because a
# session without a compositor (or a very old Windows) has no dwmapi and the
# walk must still run.
_typed_dwmapi_dll = None


def _typed_dwmapi():
    """The typed dwmapi singleton (lazily loaded, signatures declared once)."""
    global _typed_dwmapi_dll
    if _typed_dwmapi_dll is None:
        dll = ctypes.WinDLL("dwmapi", use_last_error=True)
        dll.DwmGetWindowAttribute.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        dll.DwmGetWindowAttribute.restype = ctypes.c_long
        _typed_dwmapi_dll = dll
    return _typed_dwmapi_dll


def win32_z_move(hwnd: int, insert_after: int, flags: int) -> bool:
    """(Windows) One positionless Z move through the typed call.

    Returns the call's own verdict; a refusal is a DEBUG line carrying
    ``GetLastError``, never a raise - a card under something is still better
    than a dialog."""
    ok = bool(_typed_user32().SetWindowPos(hwnd, insert_after, 0, 0, 0, 0,
                                           flags))
    if not ok:
        logger.debug(
            "SetWindowPos(hwnd=%s, insert_after=%s, flags=%s) refused: "
            "GetLastError=%s", hwnd, insert_after, flags,
            ctypes.get_last_error())
    return ok


def win32_set_topmost(hwnd: int, enabled: bool) -> bool:
    """(Windows) Put ``hwnd`` in the topmost band, or take it back out of it.

    Positionless and activation-free like every Z move here: the window
    neither moves, resizes nor takes focus, so a popup can claim the band while
    the user is typing in it. Returns the call's verdict; off Windows there is
    nothing to move and the answer is False."""
    if sys.platform != "win32":
        return False
    return win32_z_move(hwnd, HWND_TOPMOST if enabled else HWND_NOTOPMOST,
                        _SWP_NOMOVE_NOSIZE_NOACTIVATE)


def win32_has_topmost_style(hwnd: int):
    """(Windows) Whether the window still carries ``WS_EX_TOPMOST``.

    ``None`` means the handle could not be read (a window Qt has not mapped
    yet, or a platform without real HWNDs), which is not the same verdict as
    "the style is missing": only a definite ``False`` may be reported as a
    lost band."""
    ctypes.set_last_error(0)
    style = _typed_user32().GetWindowLongW(hwnd, _GWL_EXSTYLE)
    if style == 0 and ctypes.get_last_error():
        return None
    return bool(style & _WS_EX_TOPMOST)


def win32_window_is_cloaked(hwnd: int) -> bool:
    """(Windows) Whether the DWM says the window paints nothing.

    A suspended UWP app or another virtual desktop's window still answers
    ``IsWindowVisible`` and still owns a rect, so a walk that only asked Win32
    would believe it covers the card. A machine whose DWM refuses the query
    (or has no dwmapi at all) answers "not cloaked" - the ordinary case."""
    if sys.platform != "win32":
        return False
    try:
        dwmapi = _typed_dwmapi()
    except OSError:
        return False
    cloaked = ctypes.c_int(0)
    result = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return result == 0 and cloaked.value != 0


@dataclass(frozen=True)
class AboveWindow:
    """One top-level window above the card in the Z order.

    The walk records every window above, visible or not: the keep-alive's
    verdict needs the visible ones, and the opt-in trace needs the rest to
    answer "what was actually above the card at that moment"."""
    hwnd: int
    class_name: str
    pid: int
    rect: tuple
    visible: bool
    cloaked: bool
    foreground: bool
    topmost: bool
    tool_window: bool
    has_owner: bool
    app_window: bool


@dataclass(frozen=True)
class CoverVerdict:
    """What the keep-alive sees above the card, and what it may do about it.

    ``foreign_cover`` is the ordinary case the keep-alive exists for: another
    program's window is over the card, so the band is worth re-claiming.
    ``shell_popups`` names the menu/shell windows above and over it - while
    any is up the card must stand down, because climbing would put it on top
    of the menu the user just opened. ``above`` is the raw walk, kept for the
    opt-in trace."""
    foreign_cover: bool = False
    shell_popups: tuple = ()
    above: tuple = ()

    @property
    def ordinary_cover(self) -> bool:
        """Whether another program's ordinary window is above and over this one.

        The shell's own surfaces are excluded, taskbar and tray flyouts first
        of all: a popup opened from the tray has the toolbar and its flyouts
        above it as a matter of course, so reading them as "another program
        covers it" turned the tray click into a raise instead of the close the
        user asked for."""
        return self.foreign_cover and not self.shell_popups


def _rect_tuple(rect: "_WIN32_RECT") -> tuple:
    return (rect.left, rect.top, rect.right, rect.bottom)


def _rects_overlap_tuple(first: tuple, second: tuple) -> bool:
    return (first[0] < second[2] and second[0] < first[2]
            and first[1] < second[3] and second[1] < first[3])


# The one typed kernel32 the trace's process names ride; the walk itself never
# needs it, so it is loaded only when a trace line is formatted.
_typed_kernel32_dll = None


def _typed_kernel32():
    """The typed kernel32 singleton (lazily loaded, signatures declared once)."""
    global _typed_kernel32_dll
    if _typed_kernel32_dll is None:
        dll = ctypes.WinDLL("kernel32", use_last_error=True)
        dll.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
        dll.OpenProcess.restype = ctypes.c_void_p
        dll.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_ulong)]
        dll.QueryFullProcessImageNameW.restype = ctypes.c_bool
        dll.CloseHandle.argtypes = [ctypes.c_void_p]
        dll.CloseHandle.restype = ctypes.c_bool
        _typed_kernel32_dll = dll
    return _typed_kernel32_dll


def process_exe_name(pid: int) -> str:
    """Best-effort image name behind a pid (the trace's readability aid)."""
    if sys.platform != "win32" or not pid:
        return "?"
    kernel32 = _typed_kernel32()
    handle = kernel32.OpenProcess(0x1000, 0, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return "?"
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(1024)
        if kernel32.QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(size)):
            return buffer.value.rsplit("\\", 1)[-1]
        return "?"
    finally:
        kernel32.CloseHandle(handle)


def _shell_process_id():
    """The pid of the process that owns the taskbar - the shell, by whatever
    name. ``None`` when there is no taskbar to ask."""
    if sys.platform != "win32":
        return None
    user32 = _typed_user32()
    tray = user32.FindWindowW("Shell_TrayWnd", None)
    if not tray:
        return None
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(tray, ctypes.byref(pid))
    return pid.value or None


def _window_info(hwnd: int, foreground) -> AboveWindow:
    """Read one top-level window's Z-order-relevant facts."""
    user32 = _typed_user32()
    visible = bool(user32.IsWindowVisible(hwnd))
    cloaked = win32_window_is_cloaked(hwnd) if visible else False
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    rect = _WIN32_RECT()
    has_rect = bool(user32.GetWindowRect(hwnd, ctypes.byref(rect)))
    class_buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, class_buffer, 256)
    style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    return AboveWindow(
        hwnd=int(hwnd),
        class_name=class_buffer.value,
        pid=pid.value,
        rect=_rect_tuple(rect) if has_rect else (0, 0, 0, 0),
        visible=visible,
        cloaked=cloaked,
        foreground=hwnd == foreground,
        topmost=bool(style & _WS_EX_TOPMOST),
        tool_window=bool(style & _WS_EX_TOOLWINDOW),
        has_owner=bool(user32.GetWindow(hwnd, GW_OWNER)),
        app_window=bool(style & _WS_EX_APPWINDOW),
    )


def _windows_above(hwnd: int) -> tuple:
    """Every top-level window above ``hwnd`` in the Z order, nearest first."""
    user32 = _typed_user32()
    foreground = user32.GetForegroundWindow()
    windows = []
    above = user32.GetWindow(hwnd, GW_HWNDPREV)
    while above:
        windows.append(_window_info(above, foreground))
        above = user32.GetWindow(above, GW_HWNDPREV)
    return tuple(windows)


def win32_foreground_is_tray_flyout() -> bool:
    """(Windows) Did the hidden-icons flyout just take the foreground?

    A tray icon that does not fit on the strip can only be reached through that
    flyout, and opening it takes the foreground before the icon's own click
    arrives. A popup that dismissed itself on that press then read the icon's
    click as "open again" - which is how the calendar became impossible to close
    from the overflow. ``False`` off Windows or when nothing holds the
    foreground."""
    if sys.platform != "win32":
        return False
    user32 = _typed_user32()
    foreground = user32.GetForegroundWindow()
    if not foreground:
        return False
    class_name = _window_info(foreground, foreground).class_name
    return class_name.casefold() in _TRAY_FLYOUT_CLASSES_CASEFOLD


def _is_shell_popup(window: AboveWindow, shell_pid) -> bool:
    """Whether ``window`` is a menu or a shell flyout the card must not cover."""
    if window.class_name.casefold() in _SHELL_POPUP_CLASSES_CASEFOLD:
        return True
    if shell_pid is None or window.pid != shell_pid or not window.foreground:
        return False
    # A foreground window of the shell process is one of its flyouts unless it
    # is an ordinary application window - File Explorer is explorer.exe too,
    # and the card must still climb over one that covers it.
    return not (window.app_window
                or (not window.tool_window and not window.has_owner))


def cover_verdict_from_windows(windows, card_rect: tuple, own_pid: int,
                               shell_pid=None) -> CoverVerdict:
    """Classify a Z-order walk above the card (pure; the Win32 walk feeds it).

    Only a visible, non-cloaked window that overlaps the card counts. A shell
    popup suppresses the keep-alive whatever else is above; an ordinary
    foreign window is what earns a re-assert. ``shell_pid`` is the taskbar's
    process, so the shell's own flyouts are recognised even under a class name
    this build does not list."""
    foreign_cover = False
    shell_popups = []
    for window in windows:
        if not window.visible or window.cloaked:
            continue
        if not _rects_overlap_tuple(card_rect, window.rect):
            continue
        if window.pid != own_pid:
            foreign_cover = True
        if _is_shell_popup(window, shell_pid):
            shell_popups.append(window.class_name)
    return CoverVerdict(foreign_cover, tuple(shell_popups), tuple(windows))


def win32_cover_verdict(hwnd: int) -> CoverVerdict:
    """(Windows) The keep-alive's whole question: what is above the card?

    ``CoverVerdict()`` (nothing above) for an unreadable handle or a platform
    without real windows, which keeps a card Qt has not mapped yet from asking
    for a band it cannot join."""
    if sys.platform != "win32":
        return CoverVerdict()
    user32 = _typed_user32()
    card = _WIN32_RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(card)):
        return CoverVerdict()
    own_pid = ctypes.windll.kernel32.GetCurrentProcessId()
    return cover_verdict_from_windows(
        _windows_above(hwnd), _rect_tuple(card), own_pid, _shell_process_id())


def win32_covered_by_foreign(hwnd: int) -> bool:
    """(Windows) Is another program's ordinary window above ``hwnd`` and over it?

    The walk starts at the window directly above ``hwnd`` in the Z order and
    climbs. A window counts only when it is visible, not DWM-cloaked, owned by
    ANOTHER process, and its rect overlaps ``hwnd``'s. Our own windows never
    count: the card's own «بعداً» menu is a popup of this process, and a
    re-assert while it is open is exactly the bug this verdict exists to
    prevent - the menu would end up beneath the card it belongs to. The
    shell's own surfaces never count either (``CoverVerdict.ordinary_cover``):
    the taskbar and its tray flyouts sit above a popup opened from the tray every
    time, and the click that follows is the user closing it.

    ``False`` for an unreadable handle, which keeps a card that Qt has not
    mapped yet from asking for a band it cannot join."""
    return win32_cover_verdict(hwnd).ordinary_cover


class HoverDriverMixin:
    """Repairs Qt's mouse delivery for frameless surfaces opened by a tray click.

    Such a click's press hides (or opens) the popup and its release never
    reaches Qt, which then keeps believing a button is held; while it does,
    enter/leave and ``:hover`` stop responding to plain mouse moves - tooltips
    arm late and the cursor seems dead until the user clicks once. The mixin
    polls for a bounded stretch after every ``show()``: it cross-checks Qt's
    button state against the OS (Win32 ``GetAsyncKeyState``), gives Qt the
    synthetic releases a real click would have sent, feeds the cursor's real
    position into Qt's mouse pipeline as ordinary moves, and stops as soon as
    the state has healed - ordinary mouse moves carry hover from there.

    Mix it into any Qt window next to ``FramelessDragMixin`` with the mixin
    first in the bases (``class W(HoverDriverMixin, FramelessDragMixin,
    QWidget)``); the cooperative ``__init__``, ``showEvent`` and ``hideEvent``
    chain to whatever follows, and the whole thing parks the repair state per
    open so a host never manages it. Also used by the QDialog hosts
    (``ConfirmDialog``, ``DownloadUpdateDialog``) - the update popup can appear
    from a silent auto-check right after a tray interaction left the state
    stale, and its buttons deserve hover too.
    """
    # Ticks are only spent while the window is visible and the driver has not
    # converged yet - roughly the first third of a second after each open - so
    # a long-lived window pays nothing once it is healed.
    HOVER_TICK_MS = 30
    HOVER_STALE_BUTTON_TICKS = 3   # ~90 ms of Qt-says-down / OS-says-none
    HOVER_STALE_REPAIR_MAX = 3     # repair attempts per open before giving up
    HOVER_CAPTURE_TICKS = 15       # ~450 ms budget for the stray-capture sweep
    HOVER_CONVERGE_TICKS = 5       # clean ticks before the driver stops polling

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Per-open driver state (see _sync_hover). showEvent resets all of it,
        # so a prewarm show never shares its verdicts with a later real open.
        self._last_fed_cursor = None
        self._was_inside = False
        self._stale_button_ticks = 0
        self._stale_repairs = 0
        self._healthy_ticks = 0
        self._capture_checks = 0
        self._feeding = False
        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(self.HOVER_TICK_MS)
        self._hover_timer.timeout.connect(self._sync_hover)

    def showEvent(self, event):
        super().showEvent(event)
        self._reset_hover_driver()
        self._hover_timer.start()

    def hideEvent(self, event):
        self._hover_timer.stop()
        super().hideEvent(event)

    def _reset_hover_driver(self) -> None:
        """Start a fresh open: clear hover bookkeeping and the per-open budgets.

        The off-screen prewarm show runs through here too, deliberately - the
        prewarm's state must never hand a spent budget to the real open."""
        self._last_fed_cursor = None
        self._was_inside = False
        self._stale_button_ticks = 0
        self._stale_repairs = 0
        self._healthy_ticks = 0
        self._capture_checks = 0

    def _sync_hover(self) -> None:
        """One driver tick: repair Qt's mouse state, then feed the cursor in."""
        if not self.isVisible():
            return
        if self._mouse_button_physically_down():
            return  # mid-click / drag: real events are flowing, leave them alone
        self._release_stray_capture()
        cursor = QCursor.pos()
        under = QApplication.widgetAt(cursor)
        if under is None:
            # The cursor is over a foreign window or no window. Qt ignores
            # moves outside this window, so if it just left, park the pointer
            # on the inert corner to un-hover what it left hovered.
            if self._was_inside:
                self._was_inside = False
                self._last_fed_cursor = None
                self._feed_mouse_move(_INERT_FEED_POS)
        elif under.window() is self:
            # Feed when the cursor moved, or when Qt still has no hover state
            # for the widget under it (e.g. right after a stuck-button reset) -
            # that is what makes hover respond without ever being clicked.
            if cursor != self._last_fed_cursor or not under.underMouse():
                self._last_fed_cursor = cursor
                self._feed_mouse_move(self.mapFromGlobal(cursor))
            self._was_inside = True
        # else: another top-level of this process (menu, tooltip, dialog) is
        # under the cursor; it serves its own hover, so none is fed here.
        if self._healthy_ticks >= self.HOVER_CONVERGE_TICKS:
            self._hover_timer.stop()

    def _mouse_button_physically_down(self) -> bool:
        """Whether a mouse button is REALLY held, as the OS reports it.

        ``QApplication.mouseButtons()`` can be stale after a tray click (see
        the class docstring): Qt keeps claiming a button is held although the
        OS moved on. When the two disagree for ``HOVER_STALE_BUTTON_TICKS`` in
        a row, give Qt the synthetic releases a real click would have sent.
        The OS answer is returned either way - False is what clears this tick
        to feed hover moves.

        Convergence is gauged here: every tick whose states agree (or where a
        physical button truly is down, so real events flow) proves Qt's mouse
        bookkeeping healed or irrelevant; enough of those in a row stop the
        driver in ``_sync_hover``.
        """
        qt_down = QApplication.mouseButtons() != Qt.MouseButton.NoButton
        os_down = self._query_os_buttons()
        if qt_down and not os_down:
            if self._stale_repairs < self.HOVER_STALE_REPAIR_MAX:
                self._stale_button_ticks += 1
                self._healthy_ticks = 0
                if self._stale_button_ticks >= self.HOVER_STALE_BUTTON_TICKS:
                    self._stale_button_ticks = 0
                    self._stale_repairs += 1
                    self._reset_stale_qt_buttons()
            else:
                # The synthetic releases never unstuck it. Re-sending them
                # would only spin; accept the state instead - the tick counts
                # toward convergence, and hover feeding works either way.
                self._healthy_ticks += 1
            return False
        if os_down:
            # A genuine press Qt knows about (or will in a moment): real
            # events are flowing, so hover is not this driver's business.
            self._stale_button_ticks = 0
            self._healthy_ticks = 0
            return True
        self._stale_button_ticks = 0
        self._healthy_ticks += 1
        return False

    def _query_os_buttons(self) -> bool:
        """OS-level truth about pressed mouse buttons.

        Only Windows can answer honestly here - and only Windows suffers the
        tray-click quirk. Elsewhere mirror Qt, which keeps the mismatch (and
        with it the repair) unreachable but every tick healthy."""
        if sys.platform != "win32":
            return QApplication.mouseButtons() != Qt.MouseButton.NoButton
        try:
            get_state = ctypes.windll.user32.GetAsyncKeyState
            return bool(any(get_state(vk) & 0x8000 for vk in _MOUSE_BUTTON_VKS))
        except Exception as e:
            logger.warning(f"Mouse-state probe failed; falling back to Qt's record: {e}")
            return QApplication.mouseButtons() != Qt.MouseButton.NoButton

    def _reset_stale_qt_buttons(self) -> None:
        """Send Qt the releases it missed, at the window's inert corner.

        Nothing lives there that a release could trigger, but Qt's mouse
        bookkeeping gets the complete click it never saw."""
        held = QApplication.mouseButtons()
        self._last_fed_cursor = None  # re-report the cursor once Qt's state is clean
        try:
            from PySide6.QtTest import QTest
            handle = self.windowHandle()
            if handle is None:
                return
            for button in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton,
                           Qt.MouseButton.MiddleButton):
                if held & button:
                    QTest.mouseRelease(handle, button,
                                       Qt.KeyboardModifier.NoModifier, _INERT_FEED_POS)
        except Exception as e:
            logger.warning(f"Could not reset Qt mouse state: {e}")

    def _feed_mouse_move(self, local: QPoint) -> None:
        """Deliver one synthetic mouse move to this window at ``local``.

        ``QTest.mouseMove`` posts through the window system interface without
        touching the real pointer - the same pipeline real moves travel, which
        is what enter/leave and :hover resolve from."""
        handle = self.windowHandle()
        if handle is None or self._feeding:
            return
        self._feeding = True
        try:
            from PySide6.QtTest import QTest
            QTest.mouseMove(handle, local)
        except Exception as e:
            logger.warning(f"Could not feed mouse move: {e}")
        finally:
            self._feeding = False

    def _release_stray_capture(self) -> None:
        """Windows: drop the mouse capture THIS window still holds (e.g. from
        the tray menu that just closed). Checked briefly after each open.

        Scoped to the window's own handle: a capture another surface of this
        process holds (an open menu's modal loop) is doing its job and must
        survive this sweep."""
        if sys.platform != "win32" or self._capture_checks >= self.HOVER_CAPTURE_TICKS:
            return
        if not self._shown_on_screen():
            return  # the off-screen prewarm: no capture work, and no budget spent
        self._capture_checks += 1
        try:
            held = _win32_capture_hwnd()
            if held and held == int(self.winId()):
                _win32_release_capture()
        except Exception as e:
            logger.warning(f"Capture check failed: {e}")

    def _shown_on_screen(self) -> bool:
        """Whether some screen's work area actually shows this window."""
        frame = self.frameGeometry()
        return any(frame.intersects(screen.availableGeometry())
                   for screen in QApplication.screens())


class YearRangeValidationMixin:
    """Shared 'red border + hint' validation for a year QLineEdit.

    The host class provides:

    - ``self.year_input``: the QLineEdit to validate
    - ``self._year_bounds() -> (min, max)``: the allowed year range
    - optionally ``self.year_hint_label``: a label shown while errored
    - optionally ``self._year_hint_text()``: builds that label's text from the
      live bounds (the converter's range depends on the calendar mode)
    - optionally ``self._year_style_kwargs(errored) -> dict``: extra kwargs for
      the shared line-edit stylesheet builders
    - optionally ``self._on_year_error_changed(errored)``: called when the state
      flips (the go-to-date window resizes its fixed-size card)

    ``_year_is_submittable`` is the answer for a host that gates a confirm
    button on the year (both the converter and go-to-date do).
    """

    _year_error: bool = False

    def _year_is_out_of_range(self) -> bool:
        """True when the text forms a complete year but outside the bounds."""
        text = self.year_input.text().strip()
        if not text:
            return False
        try:
            year = int(from_persian_digits(text))
        except (ValueError, TypeError):
            return False
        lo, hi = self._year_bounds()
        return not lo <= year <= hi

    def _year_is_submittable(self) -> bool:
        """True when the current input can actually be submitted.

        Distinct from ``_year_is_out_of_range``: an EMPTY (or non-numeric) field
        is not "out of range" - the red-border hint must not claim otherwise -
        but it is definitely not submittable, so a host's confirm button takes
        its enabled state from here. The mixin only owns the red border, which
        is why this is a separate predicate rather than a negation of the other.
        """
        text = self.year_input.text().strip()
        if not text:
            return False
        try:
            year = int(from_persian_digits(text))
        except (ValueError, TypeError):
            return False
        lo, hi = self._year_bounds()
        return lo <= year <= hi

    def _update_year_error_state(self, *_args):
        """Keep the red 'invalid year' border in sync with the typed text."""
        self._set_year_error(self._year_is_out_of_range())

    def _set_year_error(self, errored: bool):
        if getattr(self, "_year_error", False) == errored:
            return
        self._year_error = errored
        self._apply_year_style()
        hint = getattr(self, "year_hint_label", None)
        if hint is not None:
            if errored and hasattr(self, "_year_hint_text"):
                hint.setText(self._year_hint_text())
            hint.setVisible(errored)
        self._on_year_error_changed(errored)

    def _on_year_error_changed(self, errored: bool):
        """Host hook: the error state just flipped. Default no-op."""

    def _apply_year_style(self):
        """Style the year input, switching to the shared error look when flagged."""
        palette = APP_CONFIG.get_current_palette()
        errored = getattr(self, "_year_error", False)
        kwargs = self._year_style_kwargs(errored) if hasattr(self, "_year_style_kwargs") else {}
        builder = error_line_edit_stylesheet if errored else line_edit_stylesheet
        self.year_input.setStyleSheet(builder(palette, **kwargs))


# The design em, the transparent edge a fitted day keeps, and the most width
# a wide pair may give up before the em itself steps down. A two-digit day is
# wider than the slot; the eye reads height as size, so it narrows a little
# instead of shrinking, and only a day that would need more squeeze than this
# is drawn smaller.
TRAY_GLYPH_TO_ICON_RATIO = 0.868
TRAY_GLYPH_INSET_PX = 1
TRAY_GLYPH_MAX_SQUEEZE_PERCENT = 6

# The nominal taskbar grounds the tray glyph is judged against. The strip's
# real colour is a shell setting, not part of the app palette, and these two
# stand in for the light and dark strips Windows ships.
NOMINAL_TASKBAR_LIGHT_GROUND = "#f3f3f3"
NOMINAL_TASKBAR_DARK_GROUND = "#202020"

# The floor for an ink the app DERIVES (see ``tray_ink``): a 20px glyph is
# small text, so it takes the normal-text ratio rather than the large-text one.
TRAY_INK_MIN_CONTRAST = 4.5


def tray_ink(choice: str, palette: dict, ground_hex: str,
             custom: str = "") -> str:
    """The plain day's ink under the user's gallery pick.

    «خودکار» answers the polarity the taskbar itself has; «تم» wears the
    applied accent. Those two are DERIVED, so both are floored away from the
    ground until they read - the dark theme's accent alone is about 2:1 on a
    dark strip. «سفید», «سیاه» and «دلخواه» are the ink the user named and are
    honoured exactly, even where they nearly vanish: the gallery's picker says
    so instead of quietly painting something else.
    """
    if choice == "theme":
        return legible_on(palette.get("ACCENT_COLOR", "#398439"), ground_hex,
                          TRAY_INK_MIN_CONTRAST)
    if choice == "white":
        return "#ffffff"
    if choice == "black":
        return "#000000"
    if choice == "custom":
        ink = QColor(custom)
        return ink.name() if custom and ink.isValid() else "#ffb300"
    light_ground = _luminance(QColor(ground_hex)) > 0.5
    base = (APP_CONFIG.TRAY_ICON_LIGHT_COLOR if light_ground
            else APP_CONFIG.TRAY_ICON_DARK_COLOR)
    return legible_on(base, ground_hex, TRAY_INK_MIN_CONTRAST)



def create_tray_pixmap(day_str: str, color_hex: str) -> QPixmap:
    """
    Creates a square QPixmap with the given day number drawn in the center.

    This function handles DPI scaling to ensure the icon looks crisp on
    high-resolution displays: the glyph em rides the pixmap side in pixels
    (TRAY_GLYPH_TO_ICON_RATIO), never a point size. A wide pair (۲۳) fits
    the slot by giving up a little width (TRAY_GLYPH_MAX_SQUEEZE_PERCENT),
    so it keeps the height a single digit has; squeezing it further visibly
    flattened the digits, and shrinking the em instead made the pair read
    small.
    """
    screen = QApplication.primaryScreen()
    dpi = screen.logicalDotsPerInch() if screen else 96

    icon_size = 36 if dpi >= 110 else 38
    font_px = round(icon_size * TRAY_GLYPH_TO_ICON_RATIO)

    pixmap = QPixmap(icon_size, icon_size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    if not painter.isActive():
        return pixmap
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor(color_hex))
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(font_px)
    font.setBold(True)
    max_width = icon_size - 2 * TRAY_GLYPH_INSET_PX
    _fit_tray_glyph(font, day_str, max_width)
    painter.setFont(font)

    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, day_str)
    painter.end()

    return pixmap


def _fit_tray_glyph(font: QFont, day_str: str, max_width: int) -> None:
    """Narrows, then shrinks, ``font`` until the day's ink fits ``max_width``.

    The glyphs' own ink is what has to fit; the advance carries side
    bearings and would squeeze the pair a size wider than it paints. A
    squeeze is re-measured after it is asked for, because the raster does
    not scale a hinting-sized glyph exactly by the requested percentage -
    an honoured-by-the-numbers squeeze that still paints past the slot
    steps the em down instead.
    """
    floor_stretch = 100 - TRAY_GLYPH_MAX_SQUEEZE_PERCENT

    def ink_width() -> int:
        return QFontMetrics(font).boundingRect(day_str).width()

    while font.pixelSize() > 1:
        width = ink_width()
        if width <= max_width:
            return
        # Ask for the squeeze the width arithmetic wants, then walk it back
        # until the raster agrees the glyphs really fit.
        stretch = max(floor_stretch, (max_width * 100) // width)
        font.setStretch(stretch)
        while stretch > floor_stretch and ink_width() > max_width:
            stretch -= 1
            font.setStretch(stretch)
        if ink_width() <= max_width:
            return
        font.setStretch(100)
        font.setPixelSize(font.pixelSize() - 1)


def center_combo_items(combo: QComboBox) -> None:
    """Center every item text of a combo box, both in the dropdown and closed.

    The dropdown rows honor the per-item TextAlignmentRole; the closed combo
    draws its current text centered through ``combo_stylesheet(center_text=
    True)``, so pair this helper with that flag for a fully centered control.
    Call it again whenever the items are repopulated (clear() drops the roles).

    The role MUST combine the horizontal and vertical flags: a horizontal-only
    alignment leaves the popup painting an empty band under the last option
    (the dead-space bug). ``AlignCenter`` is the same as the two OR'd together.
    """
    for i in range(combo.count()):
        combo.setItemData(i, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, Qt.ItemDataRole.TextAlignmentRole)


def set_popup_pixel_scroll(combo: QComboBox) -> None:
    """Scroll the combo popup in pixels so the last row sits flush.

    Qt may cap the popup to a fractional row count when the placement
    clamps it against the screen edge (the band where the popup no longer
    fits below but has not flipped above yet) - at fractional-DPI ratios
    that cap is almost never a whole number of rows. The default per-item
    scroll lines its end position up with whole items, and the leftover
    fraction renders as a blank band under the last item. Pixel scroll
    clamps to the content instead, so the end position is exact at any
    height. Call once per styled combo at setup.
    """
    combo.view().setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)


def ensure_popup_fits(combo: QComboBox) -> None:
    """Widen a combo's popup right before it opens so no row is elided.

    ``fit_combo_width`` pre-measures the text with one fixed pixel size and a
    tuned ``extra`` chrome allowance - numbers fitted on one host, so a wider
    font raster elsewhere (another Windows DPI, a different font plug-in)
    still elides popup rows to «...». This answers at the only moment the
    popup's own numbers are settled - immediately before it opens:
    ``view().sizeHintForColumn`` measures every item in the font the view
    will actually paint in on THIS machine, and the chrome between that text
    and the viewport is the scrollbar plus the popup frame, both sized by
    this app's own stylesheet. Nothing is ever narrowed: a popup that
    already fits keeps its width, and the measurement needs no geometry, so
    a still-hidden view is fine.
    """
    view = combo.view()
    content = view.sizeHintForColumn(0)
    if content <= 0:
        return
    scrollbar = view.verticalScrollBar()
    # The scrollbar rides between the content and the viewport whenever the
    # popup scrolls, and the frame draws a border on each side; charging the
    # scrollbar while it is hidden only leaves a couple of spare pixels.
    chrome = ((scrollbar.sizeHint().width() if scrollbar is not None else 0)
              + 2 * max(view.frameWidth(), 1))
    need = content + chrome
    if view.minimumWidth() < need:
        view.setMinimumWidth(need)


# A combo list keeps opening downward while at least this many rows fit on the
# screen below its field; below that it flips up when the space above is
# larger. Five rows is the smallest list that still reads as a list rather
# than a sliver of one. This floor also covers the rule's eight-row band: a
# list with eight or more rows below never flips.
POPUP_MIN_DOWNWARD_ROWS = 5


def popup_placement(anchor: QPoint, combo_height: int, popup_size: QSize,
                    row_height: int, screen_rect: QRect,
                    work_area: QRect, popup_x: Optional[int] = None) -> QRect:
    """Where a combo popup opens, and how tall.

    Direction is judged against the screen, like Qt's own placement (and the
    tree before 7ac96e4): a popup opens downward whenever the whole list or
    at least ``POPUP_MIN_DOWNWARD_ROWS`` rows fit below, and flips up only
    when fewer fit and the space above is larger. Height and position are then
    clamped to the work area, so the popup never covers the taskbar and its
    last row stays reachable by scrolling. Width and the horizontal alignment
    follow the field (``popup_x`` keeps Qt's own alignment when the popup is
    wider than it, as in RTL).
    """
    field_bottom = anchor.y() + combo_height
    below_screen = max(0, screen_rect.bottom() + 1 - field_bottom)
    above_screen = max(0, anchor.y() - screen_rect.top())
    below_area = max(0, work_area.bottom() + 1 - field_bottom)
    above_area = max(0, anchor.y() - work_area.top())
    if row_height > 0:
        rows_below = below_screen // row_height
    else:
        rows_below = 0
    fits_below = popup_size.height() <= below_screen
    downward = (fits_below
                or rows_below >= POPUP_MIN_DOWNWARD_ROWS
                or above_screen <= below_screen)
    if downward:
        height = min(popup_size.height(), below_area)
        y = field_bottom
    else:
        height = min(popup_size.height(), above_area)
        y = anchor.y() - height
    height = max(0, min(height, work_area.height()))
    if height <= 0:
        return QRect()
    width = min(popup_size.width(), work_area.width())
    x = anchor.x() if popup_x is None else popup_x
    x = max(work_area.left(),
            min(x, work_area.right() + 1 - width))
    y = max(work_area.top(), min(y, work_area.bottom() + 1 - height))
    return QRect(x, y, width, height)


def fit_popup_to_work_area(combo: QComboBox) -> None:
    """Place a combo's popup by :func:`popup_placement` and apply it."""
    screen = combo.screen()
    if screen is None:
        return
    view = combo.view()
    rect = view.window().geometry()
    row_height = view.sizeHintForRow(0) if combo.count() else 0
    if row_height > 0:
        visible_rows = min(combo.maxVisibleItems() or combo.count(),
                           combo.count())
        frame = max(0, rect.height() - view.viewport().height())
        full_size = QSize(rect.width(), visible_rows * row_height + frame)
    else:
        full_size = rect.size()
    placed = popup_placement(
        combo.mapToGlobal(QPoint(0, 0)), combo.height(), full_size,
        row_height, screen.geometry(), screen.availableGeometry(),
        popup_x=rect.x())
    if placed.isEmpty():
        return
    view.window().setGeometry(placed)


class _PopupFitMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._popup_scroll_timer = QTimer(self)
        self._popup_scroll_timer.setSingleShot(True)
        self._popup_scroll_timer.timeout.connect(self._show_current_popup_item)
        self.view().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Show and watched is self.view():
            # Qt may lay out the view after showPopup returns and the container
            # was shortened; wait for that layout before locating its selection.
            self._popup_scroll_timer.start(0)
        elif (watched is self.view() and event.type() == QEvent.Type.KeyPress
              and self.view().isVisible()
              and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            if event.key() == Qt.Key.Key_Escape:
                self.hidePopup()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                index = self.view().currentIndex()
                if index.isValid() and index.flags() & Qt.ItemFlag.ItemIsEnabled:
                    self.setCurrentIndex(index.row())
                    self.activated.emit(index.row())
                    self.textActivated.emit(self.currentText())
                    self.hidePopup()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if (event.modifiers() == Qt.KeyboardModifier.NoModifier
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)):
            self.showPopup()
            event.accept()
            return
        super().keyPressEvent(event)

    def _show_current_popup_item(self):
        view = self.view()
        if view.isVisible():
            view.doItemsLayout()
            view.scrollTo(view.currentIndex(), QAbstractItemView.ScrollHint.EnsureVisible)

    def showPopup(self):
        super().showPopup()
        fit_popup_to_work_area(self)


class WorkAreaCombo(_PopupFitMixin, QComboBox):
    """A plain combo with a popup that fits beside its field."""


class DigitsFirstCombo(_PopupFitMixin, QComboBox):
    """Combo whose mixed «digits - month» labels always render digits-first.

    Items like «۰۶ - شهریور» are bidi-ambiguous: their visual order depends on
    the base direction of whatever paints them, and the style used for the
    closed field differs per platform/style from the popup's - which is how
    «شهریور - ۰۶» (closed) ever disagreed with «۰۶ - شهریور» (dropdown rows).
    Painting the closed label here with an explicit RTL base pins the
    digits-first order on every platform (an RTL base lays the number at the
    left), and centers it like the dropdown rows. The popup view is pinned to
    the same base in ``showPopup`` so rows can never flip either.
    """

    def paintEvent(self, event):
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        painter = QStylePainter(self)
        # Frame, background and arrow; the label is drawn manually below.
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, opt, QStyle.SubControl.SC_ComboBoxEditField, self)
        palette = APP_CONFIG.get_current_palette()
        enabled = bool(opt.state & QStyle.StateFlag.State_Enabled)
        painter.setLayoutDirection(Qt.LayoutDirection.RightToLeft)  # digits-first bidi base
        painter.setPen(QColor(palette['GREY_COLOR'] if not enabled else palette['TEXT_COLOR']))
        painter.setFont(self.font())
        painter.drawText(rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                         opt.currentText)

    def showPopup(self):
        # Top-level popup windows do not reliably inherit the widget direction
        # on every platform; pin it so the rows render digits-first as well.
        self.view().setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        ensure_popup_fits(self)
        super().showPopup()


class FittingCombo(_PopupFitMixin, QComboBox):
    """A plain combo whose popup is guaranteed never to elide a row.

    ``ensure_popup_fits`` runs at every ``showPopup`` with the popup's own
    font metrics, so the rows read whole on any machine's raster without a
    per-surface width tune. Every styled combo whose labels need no pinned
    bidi base takes this over ``QComboBox``; labels that do belong to
    ``DigitsFirstCombo``, which carries the same guarantee.
    """

    def showPopup(self):
        ensure_popup_fits(self)
        super().showPopup()

def fit_combo_width(combo: QComboBox, *, font_size: int = 14, bold: bool = False,
                    extra: int = 46, safety: float = 1.12) -> None:
    """Grow a styled combo box so its longest item is never elided.

    Stylesheet fonts are applied after Qt measures ``sizeHint``, so a combo
    with ``AdjustToContents`` plus a QSS ``font-size`` under-measures its own
    text and the closed combo shows ellipses ("بدو...رار"). We measure the
    widest item with the same pixel size the QSS uses and enforce it as a
    minimum width. ``extra`` covers the worst side of the chrome: the closed
    combo's padding + border, or the popup's item padding + vertical scrollbar
    + frame, whichever is larger. A small ``safety`` factor absorbs the
    per-platform font raster differences (a couple of pixels per glyph on
    some Windows DPI settings) that would elide «همه ماه‌ها» to "همه...ه ها"
    and «۱۴۰۸» to "۱..۸". The popup view inherits the same
    minimum so list rows never clip either. Call this after the items are
    filled and the stylesheet is applied, and again whenever the items are
    repopulated.
    """
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(font_size)
    font.setBold(bold)
    metrics = QFontMetrics(font)
    widest = max((metrics.horizontalAdvance(combo.itemText(i))
                  for i in range(combo.count())), default=0)
    if widest > 0:
        min_width = int(widest * safety) + extra
        combo.setMinimumWidth(min_width)
        # The dropdown is as wide as the combo by default; keep it wide enough
        # for item padding plus the scrollbar so no row is ever elided.
        combo.view().setMinimumWidth(min_width)


# The focus reasons that mean "the keyboard put me here" (a Tab walk, a
# Shift-Tab walk, or a mnemonic/shortcut). The focus ring shows only for
# these - a mouse click, a window activation and a programmatic
# ``setFocus()`` leave it off, so clicking a control never outlines it.
KEYBOARD_FOCUS_REASONS = frozenset((
    Qt.FocusReason.TabFocusReason,
    Qt.FocusReason.BacktabFocusReason,
    Qt.FocusReason.ShortcutFocusReason,
))
# The dynamic property the gated ``:focus`` QSS clauses read; a bool change
# needs unpolish/polish to re-evaluate them.
KEYBOARD_FOCUS_PROPERTY = "keyboardFocused"


class KeyboardFocusRingMixin:
    """Track why focus arrived: the focus ring shows only for keyboard focus.

    Mixed into the editor's clickables (checkboxes, chips, the time field,
    the dialog buttons): ``focusInEvent`` records whether the reason was
    one of ``KEYBOARD_FOCUS_REASONS``, mirrors it into the
    ``KEYBOARD_FOCUS_PROPERTY`` dynamic property the ``:focus`` QSS
    clauses are gated on, and repaints for the paint-only widgets.
    """

    _keyboard_focused = False

    def focusInEvent(self, event) -> None:
        self._apply_keyboard_focus(event.reason() in KEYBOARD_FOCUS_REASONS)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self._apply_keyboard_focus(False)
        super().focusOutEvent(event)

    def mousePressEvent(self, event) -> None:
        # A press that lands on a control which already holds keyboard focus
        # never re-enters focusInEvent, so the stale verdict would keep the
        # ring painted over a pointer-driven control. Any press means the
        # pointer is now driving; the next Tab arms the ring again.
        self._apply_keyboard_focus(False)
        super().mousePressEvent(event)

    def arm_keyboard_ring(self) -> None:
        """Show the ring for a keyboard move that carried no Tab reason.

        The arrow walk focuses its target with ``OtherFocusReason``, which
        ``KEYBOARD_FOCUS_REASONS`` deliberately excludes (programmatic focus
        must not outline). An arrow key IS the keyboard driving, so the walk
        asks for the ring explicitly once the target has focus.
        """
        self._apply_keyboard_focus(True)

    def _apply_keyboard_focus(self, on: bool) -> None:
        if self._keyboard_focused == on:
            return
        self._keyboard_focused = on
        self.setProperty(KEYBOARD_FOCUS_PROPERTY, on)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()


class FocusRingButton(KeyboardFocusRingMixin, QPushButton):
    """A button whose stylesheet can distinguish keyboard from mouse focus."""

    activate_on_return = True

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.activate_on_return and not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)


def arm_keyboard_focus(widget) -> None:
    """Focus ``widget`` for an arrow-driven move and show its ring.

    ``OtherFocusReason`` keeps the move from being read as an initial seat or
    a programmatic jump; the ring is then armed through the widget's own
    keyboard-ring hook, so paint-only controls (the copy rows, the day cells)
    light up exactly like the stylesheet ones.
    """
    reveal_within_scroll_area(widget)
    widget.setFocus(Qt.FocusReason.OtherFocusReason)
    hook = getattr(widget, "arm_keyboard_ring", None)
    if callable(hook):
        hook()
        return
    widget.setProperty(KEYBOARD_FOCUS_PROPERTY, True)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def reveal_within_scroll_area(widget) -> None:
    """Scroll the nearest list host so a keyboard-driven target is on screen.

    A row focused below its list's viewport is focus nobody can see: the arrow
    walked, and it reads as if nothing happened. Only an ancestor scroll area
    is scrolled, so a target in an ordinary window costs one parent walk.
    """
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QAbstractScrollArea):
            parent.ensureWidgetVisible(widget)
            return
        parent = parent.parentWidget()


def focus_next_within(root, forward: bool) -> bool:
    """Keep a Tab walk inside a visible in-window overlay."""
    current = QApplication.focusWidget()
    start = current if current is not None and root.isAncestorOf(current) else root
    candidate = start
    while True:
        candidate = (candidate.nextInFocusChain() if forward
                     else candidate.previousInFocusChain())
        if candidate is start:
            return True
        if (root.isAncestorOf(candidate) and candidate.isVisible()
                and candidate.isEnabled()
                and candidate.focusPolicy() & Qt.FocusPolicy.TabFocus):
            reason = Qt.FocusReason.TabFocusReason if forward else Qt.FocusReason.BacktabFocusReason
            candidate.setFocus(reason)
            return True


def keyboard_focus_ring_css(selector: str, palette: dict,
                            color: Optional[str] = None, *,
                            fill: Optional[str] = None,
                            ground: Optional[str] = None) -> str:
    """The ``:focus`` clause gated to keyboard focus: a mouse click never
    draws the ring. The widget carries a 1px base border (transparent when
    its resting look has none) so the ring swaps the border color without
    moving any geometry.

    ``color`` overrides the ink; otherwise it is resolved through
    ``focus_ring_ink`` from the control's ``fill`` and the ``ground`` it sits
    on (both defaulting to the window background)."""
    if color is not None:
        ink = color
    else:
        surface = ground if ground is not None else palette['BACKGROUND_COLOR']
        ink = focus_ring_ink(fill if fill is not None else surface, surface)
    native_outline = " outline: none;" if selector == "QPushButton" else ""
    return (f'{selector}[{KEYBOARD_FOCUS_PROPERTY}="true"]:focus '
            f'{{ border-color: {ink};{native_outline} }}')


def accent_button_stylesheet(palette: dict, *, padding: str = "8px 18px",
                             font_size: Optional[int] = None,
                             radius: int = 8,
                             ground: Optional[str] = None) -> str:
    """Shared primary (accent) button style: lightens on hover, darkens on press,
    dimmed when disabled.

    The label color is decided by ``on_accent_text_color`` - gallery themes
    with light accents (Graphite, yellows, mints) get near-black labels, and a
    light accent then darkens on hover instead of lightening, so the states
    keep moving away from the resting fill in the legible direction. A dark
    accent RE-solves its label against the hover fill: the lighter hover
    ground can lose the white the resting one cleared. ``radius`` lets a
    caller trace a larger corner curve (the gallery's action dock buttons)
    without forking this whole recipe.
    """
    base = QColor(palette['ACCENT_COLOR'])
    text_color = on_accent_text_color(palette['ACCENT_COLOR'])
    light_accent = _luminance(base) >= 0.5
    hover_color = base.darker(108) if light_accent else base.lighter(110)
    # The lighter hover ground a dark accent paints picks its own label
    # through the same solver: white that cleared the 2.4:1 floor on the
    # resting fill can fall under it there. Light accents darken on hover -
    # their near-black label only gains contrast, so it stays.
    hover_text = (text_color if light_accent
                  else on_accent_text_color(hover_color.name()))
    pressed_color = base.darker(120)
    # One disabled recipe for both accent polarities: wash the fill toward the
    # background (darker(150) would turn a light accent olive) and fade the
    # label, keeping the shape readable as "this button exists but is off".
    disabled_bg = QColor(mix_colors(palette['ACCENT_COLOR'],
                                    palette['BACKGROUND_COLOR'], 0.45))
    disabled_text = rgba_string(text_color, 0.43)
    font_rule = f" font-size: {font_size}px;" if font_size else ""
    surface = ground if ground is not None else palette['BACKGROUND_COLOR']
    return (
        f"QPushButton {{ background-color: {base.name()}; color: {text_color}; border: 2px solid transparent; border-radius: {radius}px; padding: {padding};{font_rule} font-family: '{APP_CONFIG.FONT_FAMILY}'; font-weight: bold; }}"
        f"QPushButton:hover {{ background-color: {hover_color.name()}; color: {hover_text}; }}"
        f"QPushButton:pressed {{ background-color: {pressed_color.name()}; }}"
        f"QPushButton:disabled {{ background-color: {disabled_bg.name()}; color: {disabled_text}; }}"
        # The border sits at the button's outside edge, against the window,
        # not just against the button fill.
        + keyboard_focus_ring_css(
            "QPushButton", palette,
            color=focus_ring_ink(base.name(), surface)))


def ghost_button_stylesheet(palette: dict, *, padding: str = "8px 18px",
                            ground: Optional[str] = None) -> str:
    """Shared neutral outline button (accent on hover) for secondary actions.

    Destructive actions keep ``danger_button_stylesheet``; import/export and
    similar low-emphasis buttons use this so red never implies "click me".
    """
    surface = ground if ground is not None else palette['BACKGROUND_COLOR']
    return (
        f"QPushButton {{ background-color: transparent; color: {palette['TEXT_COLOR']}; border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; border-radius: 8px; padding: {padding}; font-family: '{APP_CONFIG.FONT_FAMILY}'; font-weight: bold; }}"
        f"QPushButton:hover {{ border-color: {palette['ACCENT_COLOR']}; color: {palette['ACCENT_COLOR']}; }}"
        f"QPushButton:pressed {{ background-color: {palette['HOVER_BG']}; }}"
        + keyboard_focus_ring_css("QPushButton", palette, ground=surface))


def danger_button_stylesheet(palette: dict, *, ground: Optional[str] = None) -> str:
    """Shared destructive (holiday-red) button style for cancel/delete actions."""
    base = QColor(palette['HOLIDAY_COLOR'])
    surface = ground if ground is not None else palette['BACKGROUND_COLOR']
    return (
        f"QPushButton {{ background-color: {base.darker(120).name()}; color: white; border: 1px solid transparent; border-radius: 8px; padding: 8px 18px; font-family: '{APP_CONFIG.FONT_FAMILY}'; font-weight: bold; }}"
        f"QPushButton:hover {{ background-color: {base.darker(110).name()}; }}"
        f"QPushButton:pressed {{ background-color: {base.darker(140).name()}; }}"
        + keyboard_focus_ring_css(
            "QPushButton", palette,
            color=focus_ring_ink(base.darker(120).name(), surface)))


# One value owns both bottom insets of a scrolled tool-window list: the
# content column's bottom pad and the scrollbar track's bottom margin. They
# must move together - the pad keeps the last card above the container's
# bottom edge, and a track that still spans the full viewport would let the
# thumb's edge sail past that same card at max scroll.
SCROLL_BOTTOM_PAD_PX = 10


def _scrollbar_rules(palette: dict, *, width: int, selector: str, min_handle: int,
                     bottom_margin: int = 0, top_margin: int = 0) -> str:
    """Core rounded-scrollbar rules shared by every scrollbar in the app.

    ``selector`` is ``QScrollBar`` for plain scroll areas and
    ``QAbstractItemView::verticalScrollBar`` for combo-box popups. The groove
    is painted with ``SCROLLBAR_GROOVE_COLOR`` so the track reads as one round
    pill, the handle is a rounded bar that lights up in the accent color on
    hover and press, and the corner arrow buttons are removed entirely.
    ``bottom_margin`` insets the track's bottom edge so the thumb stops where
    the content pad ends. ``top_margin`` does the same for the top edge, for
    lists whose first row starts below the viewport's top (the theme gallery's
    cards sit under a pad); it defaults to 0, where the thumb opens flush with
    a list whose first row is flush too. Scrolled lists pass their pad
    (``SCROLL_BOTTOM_PAD_PX``) so the two insets cannot drift apart.
    """
    radius = width // 2
    return (
        f"{selector}:vertical {{ border: none; background-color: {palette['SCROLLBAR_GROOVE_COLOR']}; width: {width}px; margin: {top_margin}px 0px {bottom_margin}px 0px; border-radius: {radius}px; }}"
        f"{selector}::handle:vertical {{ background-color: {palette['SCROLLBAR_HANDLE_COLOR']}; border-radius: {radius}px; min-height: {min_handle}px; }}"
        f"{selector}::handle:vertical:hover {{ background-color: {palette['ACCENT_COLOR']}; }}"
        f"{selector}::handle:vertical:pressed {{ background-color: {palette['ACCENT_COLOR']}; }}"
        f"{selector}::add-line:vertical, {selector}::sub-line:vertical {{ height: 0px; }}"
        f"{selector}::add-page:vertical, {selector}::sub-page:vertical {{ background: none; }}")


def scrollbar_stylesheet(palette: dict, *, width: int = 10,
                         bottom_margin: int = 0, top_margin: int = 0) -> str:
    """Shared vertical QScrollBar style for the scroll areas of the tool windows.

    Same round pill look the combo-box popups already used (grooved round
    track, rounded handle) plus the accent-color hover reaction that every
    scrollbar in the app now shares. ``bottom_margin`` stops the thumb at the
    caller's content bottom pad instead of letting it run to the track's end;
    ``top_margin`` starts it at the caller's content top pad.
    """
    return _scrollbar_rules(palette, width=width, selector="QScrollBar",
                            min_handle=24, bottom_margin=bottom_margin,
                            top_margin=top_margin)


def global_scrollbar_stylesheet(palette: dict) -> str:
    """App-wide scrollbar style applied at the QApplication level.

    Building the rounded rules here keeps every scrollbar rule in one place so a
    theme tweak cannot drift between the app-wide and per-widget styles.
    """
    return _scrollbar_rules(palette, width=10, selector="QScrollBar", min_handle=20)


class ReservedRailScrollArea(QScrollArea):
    """A scroll area whose vertical rail is always reserved but only painted
    when the content can actually scroll.

    ``ScrollBarAlwaysOn`` reserves the rail column permanently, which is what
    keeps the viewport width stable while rows are inserted during a rebuild —
    the AsNeeded policy reflows the viewport by the rail's width every time the
    content crosses the scrollability threshold, and that reflow is the twitch
    seen when a tool window opens. But a rail that is always *painted* reads as
    an empty groove on short lists. This class splits the two: the policy stays
    ``AlwaysOn`` (stable geometry), while the rail's paint falls back to
    transparent whenever the scrollbar's range is empty — groove fill *and*
    handle, because an empty range draws the handle across the whole track and
    a groove-only override still leaves a full-length pill. A per-widget sheet
    on the scrollbar itself outranks the theme's rules from the scroll area,
    and the handle's hover rules stay cascading through untouched for real
    content.
    """

    # The sheet handed to the scrollbar while its range is empty: the groove
    # fill and the handle both go transparent (hover and press too, so a dead
    # rail cannot light in the accent color under the cursor).
    _RAIL_HIDDEN_SHEET = ("QScrollBar:vertical { background-color: transparent; }"
                          "QScrollBar::handle:vertical { background-color: transparent; }"
                          "QScrollBar::handle:vertical:hover { background-color: transparent; }"
                          "QScrollBar::handle:vertical:pressed { background-color: transparent; }")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        # Empty until proven otherwise: a fresh area has a zero range, and
        # rangeChanged only fires on actual changes, so the never-scrollable
        # case would otherwise keep the theme's groove color.
        self.verticalScrollBar().setStyleSheet(self._RAIL_HIDDEN_SHEET)
        self.verticalScrollBar().rangeChanged.connect(self._on_range_changed)

    def _on_range_changed(self, _minimum: int, maximum: int):
        sheet = "" if maximum > 0 else self._RAIL_HIDDEN_SHEET
        if self.verticalScrollBar().styleSheet() != sheet:
            # Skip the no-op set: re-polishing an unchanged sheet churns the
            # scrollbar's layout for nothing.
            self.verticalScrollBar().setStyleSheet(sheet)


def nav_button_stylesheet(palette: dict, bg_color: str, *, is_today_button: bool = False) -> str:
    """Calendar header buttons (month arrows, «امروز») shared style.

    Arrow buttons sit on the transparent header (hover = the palette's hover
    fill); the today button is a solid accent pill that lightens on hover and
    darkens on press. Was a private method on the calendar window, moved here so
    theme-driven button styles stay centralized.
    """
    text_color = palette['TEXT_COLOR']
    if is_today_button:
        base_color = QColor(bg_color)
        # The today pill is an accent fill: the label polarity follows the
        # accent (see on_accent_text_color), and a light accent hovers darker.
        label_color = on_accent_text_color(bg_color)
        light_accent = _luminance(base_color) >= 0.5
        hover_color = (base_color.darker(108) if light_accent
                       else base_color.lighter(120)).name()
        pressed_color = base_color.darker(120).name()
        return (f"QPushButton {{ background-color: {base_color.name()}; color: {label_color}; border: 1px solid transparent; border-radius: 8px; }}"
                f"QPushButton:hover {{ background-color: {hover_color}; }}"
                f"QPushButton:pressed {{ background-color: {pressed_color}; }}"
                + keyboard_focus_ring_css(
                    "QPushButton", palette,
                    color=focus_ring_ink(base_color.name(),
                                         palette['BACKGROUND_COLOR'])))
    hover_color = QColor(bg_color).darker(120).name() if bg_color != "transparent" else palette['HOVER_BG']
    return (f"QPushButton {{ background-color: {bg_color}; color: {text_color}; border: 1px solid transparent; border-radius: 8px; }}"
            f"QPushButton:hover {{ background-color: {hover_color}; }}"
            + keyboard_focus_ring_css("QPushButton", palette))


def line_edit_stylesheet(palette: dict, *, padding: str = "8px", center_text: bool = False,
                         placeholder_color: Optional[str] = None) -> str:
    """Shared single-line input style: accent border on hover/focus, greyed
    out while disabled (e.g. the event date-picker's year field for recurring
    events, which need no year). The disabled state dims the text, the border
    and the fill so the field clearly reads as "not editable". Pass
    ``placeholder_color`` to pin the placeholder text's color (QSS placeholders
    otherwise fall back to a platform-chosen grey)."""
    align_rule = " text-align: center;" if center_text else ""
    # A `QLineEdit::placeholder { color: ... }` block never matches in a Qt
    # style sheet - the glyphs keep the platform's grey - so the placeholder
    # color has to ride on the QLineEdit rule itself as `placeholder-text-color`.
    placeholder_rule = f" QLineEdit {{ placeholder-text-color: {placeholder_color}; }}" if placeholder_color else ""
    accent_text = palette_on_accent_text(palette)
    return (
        f"QLineEdit {{ background-color: {palette['INPUT_BG_COLOR']}; color: {palette['TEXT_COLOR']}; border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; border-radius: 8px; padding: {padding};{align_rule} font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: 14px; selection-background-color: {palette['ACCENT_COLOR']}; selection-color: {accent_text}; }}"
        f"QLineEdit:hover {{ border: 1px solid {palette['ACCENT_COLOR']}; }}"
        f"QLineEdit:focus {{ border: 1px solid {palette['ACCENT_COLOR']}; }}"
        f"QLineEdit:disabled {{ background-color: {palette['SCROLLBAR_GROOVE_COLOR']}; color: {palette['GREY_COLOR']}; border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; }}"
        + placeholder_rule)


def error_line_edit_stylesheet(palette: dict, *, padding: str = "8px", center_text: bool = False) -> str:
    """The shared line-edit style with the invalid-input look: the error red
    from ``error_color`` on border and text, staying red on hover/focus.

    Appended over ``line_edit_stylesheet`` so every date-error field carries
    the one shared voice - revert to a normal year input by applying the
    plain ``line_edit_stylesheet`` again.
    """
    red = error_color(palette)
    return (line_edit_stylesheet(palette, padding=padding, center_text=center_text)
            + f"QLineEdit {{ border: 1px solid {red}; color: {red}; }}"
              f"QLineEdit:hover, QLineEdit:focus {{ border: 1px solid {red}; }}")


def window_title_button_stylesheets(palette: dict) -> tuple[str, str]:
    """Shared (close, minimize) caption-button styles used by the frameless windows."""
    close_style = (
        f"QPushButton {{ background-color: transparent; border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; border-radius: 8px; color: {palette['TEXT_COLOR']}; font-size: 13px; }}"
        f"QPushButton:hover {{ background-color: #E81123; border-color: #E81123; color: white; }}"
        f"QPushButton:pressed {{ background-color: #C50F1F; border-color: #C50F1F; color: white; }}"
        + keyboard_focus_ring_css("QPushButton", palette))
    minimize_style = (
        f"QPushButton {{ background-color: transparent; border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; border-radius: 8px; color: {palette['TEXT_COLOR']}; font-size: 13px; }}"
        f"QPushButton:hover {{ background-color: {palette['HOVER_BG']}; }}"
        f"QPushButton:pressed {{ background-color: {palette['HOVER_BG']}; }}"
        + keyboard_focus_ring_css("QPushButton", palette))
    return close_style, minimize_style


ERROR_RED_DARK = "#E5484D"    # mid-weight red: firmer than a pastel, calmer than #ff0000
ERROR_RED_LIGHT = "#C92A2A"   # the same voice for light input fills
# A tuned 3:1 floor, deliberately under the WCAG normal-text 4.5:1 (same dial
# philosophy as _ON_ACCENT_MIN_RATIO): at 4.5 the dark grounds push any red to
# pastel salmon - a contrast-driven artefact of WCAG math, not a design. Every
# error surface rides bold ink next to a same-coloured border, so 3:1 keeps
# the voice firm; per-theme outliers still get nudged to the floor.
ERROR_RED_MIN_CONTRAST = 3.0


def _error_floor_walk(base: QColor, toward: QColor, ground: QColor) -> QColor:
    """Step ``base`` toward ``toward`` until the error-red floor is reached.

    mix, not HSV lighter(): saturated reds sit at max value, where lighter()
    is a no-op and the floor would be returned unmet.
    """
    color = QColor(base)
    for _ in range(12):
        if contrast_ratio(color, ground) >= ERROR_RED_MIN_CONTRAST:
            break
        color = QColor(mix_colors(color.name(), toward.name(), 0.15))
    return color


def error_color(palette: dict) -> str:
    """The one invalid-input red, floored to ``ERROR_RED_MIN_CONTRAST`` on the
    theme's input fill.

    Deliberately neither ``#ff0000`` (harsh, and near-invisible as text on
    dark fills) nor the palette's ``HOLIDAY_COLOR`` (which is not red on every
    theme), so an out-of-range year reads as an error under a theme whose
    holiday tone never drifted true red. Every date-error surface resolves
    through this so the borders and the message labels cannot disagree.

    Only the ground's own polarity is probed first - the direction the input
    fill's lightness implies. Should that walk never reach the floor (a
    mid-tone fill sits exactly between the two bases; no shipped theme does,
    so real themes never take this), the opposite polarity gets one fallback
    walk, and failing both the closer candidate wins - the answer never
    undershoots silently.
    """
    ground = QColor(palette["INPUT_BG_COLOR"])
    dark_ground = _luminance(ground) < 0.5
    primary, secondary = (
        ((QColor(ERROR_RED_DARK), QColor("#ffffff")),
         (QColor(ERROR_RED_LIGHT), QColor("#000000"))) if dark_ground
        else ((QColor(ERROR_RED_LIGHT), QColor("#000000")),
              (QColor(ERROR_RED_DARK), QColor("#ffffff"))))
    color = _error_floor_walk(*primary, ground)
    if contrast_ratio(color, ground) >= ERROR_RED_MIN_CONTRAST:
        return color.name()
    opposite = _error_floor_walk(*secondary, ground)
    if contrast_ratio(opposite, ground) >= ERROR_RED_MIN_CONTRAST:
        return opposite.name()
    best = color if contrast_ratio(color, ground) >= contrast_ratio(
        opposite, ground) else opposite
    return best.name()


def rgba_string(color_hex: str, alpha: float, *, channel_max: int = 255) -> str:
    """The one ``rgba()`` builder for stylesheet text. ``channel_max`` names
    the alpha channel's notation: Qt's QSS keeps the classic integer form in
    the calendar's day styles (tuned over 0-255), while the holiday viewer's
    rows use the CSS 0-1 float form - each stylesheet keeps the notation it
    was tuned with, one builder stops the forms from drifting."""
    color = QColor(color_hex)
    alpha_value = int(alpha * channel_max) if channel_max != 1 else alpha
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha_value})"


def _luminance(color: QColor) -> float:
    """WCAG relative luminance of an opaque colour."""
    def channel(value: float) -> float:
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    return (0.2126 * channel(color.redF()) + 0.7152 * channel(color.greenF())
            + 0.0722 * channel(color.blueF()))


def contrast_ratio(first: QColor, second: QColor) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def legible_on(color_hex: str, background_hex: str, min_ratio: float = 3.0) -> str:
    """``color_hex`` nudged lighter (dark ground) or darker (light ground) until
    it clears ``min_ratio`` against the background; unchanged when it already does.

    The accent is tuned as a button fill with white text on it (the dark
    theme's #398439 reads about 2:1 on the card), so text that borrows the
    accent's hue reaches it through this instead of using it raw. The verdict
    reads the hex the function RETURNS: ``name()`` truncates the working
    QColor to 6-digit channels, and a nudge judged at full precision could
    truncate a hair below the floor it just cleared."""
    color, background = QColor(color_hex), QColor(background_hex)
    lighten = _luminance(background) < 0.5
    for _ in range(12):
        returned = color.name()
        if contrast_ratio(QColor(returned), background) >= min_ratio:
            return returned
        color = color.lighter(112) if lighten else color.darker(112)
    return color.name()


# The focus ring's two floors. The ring is a 1px line on the control's outer
# edge with TWO neighbours: the control's own fill inside it and the ground
# outside it. Text-sized ink needs 4.5:1 against the ground - that outline is
# what the eye follows - while 1.5:1 against the fill keeps it from dissolving
# into the button it surrounds. Where fill and ground sit at opposite extremes
# no single ink clears both, and the ground wins: the ring reads as a halo on
# the control's silhouette.
FOCUS_RING_GROUND_MIN = 4.5
FOCUS_RING_FILL_MIN = 1.5


def focus_ring_ink(fill: Optional[str], ground: str) -> str:
    """The one ink for a keyboard focus ring.

    Replaces the three competing policies the app grew (ground-only black or
    white, white floored against a danger button's red fill, and the button's
    own label ink): the ring touches both colours, so both get a vote. For any
    ground one of black/white clears 4.58:1, so the ground floor is always
    satisfiable; the fill floor then picks between the two when it can.

    ``fill`` may be ``None``, ``"transparent"`` or an ``rgba(...)`` string - the
    control has no opaque fill of its own and the ground is its inside
    neighbour too.
    """
    ground_color = QColor(ground)
    fill_color = QColor(fill) if fill and fill != "transparent" and QColor(fill).isValid() else ground_color

    def ground_ratio(ink: str) -> float:
        return contrast_ratio(QColor(ink), ground_color)

    def fill_ratio(ink: str) -> float:
        return contrast_ratio(QColor(ink), fill_color)

    candidates = ("#000000", "#ffffff")
    best = max(candidates, key=ground_ratio)
    if ground_ratio(best) >= FOCUS_RING_GROUND_MIN and fill_ratio(best) >= FOCUS_RING_FILL_MIN:
        return best
    alternative = "#ffffff" if best == "#000000" else "#000000"
    if (ground_ratio(alternative) >= FOCUS_RING_GROUND_MIN
            and fill_ratio(alternative) >= FOCUS_RING_FILL_MIN):
        return alternative
    return best



# The contrast floor a MUTED ink must clear: small, normal-weight text (the
# WCAG normal-text 4.5:1), which is what every quiet label in this app is.
MUTED_MIN_CONTRAST = 4.5


def muted_ink(palette, ground_hex: str, *,
              minimum: float = MUTED_MIN_CONTRAST,
              base: str = None) -> str:
    """The pack's quiet grey, floored against the ground it prints on.

    Every pack ships ONE ``GREY_COLOR``, tuned for some other surface; the
    labels that read it as ink sit on fills the pack never judged it against
    (a spent chip's wash, a row's field fill, a card's own ground) and the
    measured ratio fell to 1.63:1 on some packs. The floor lifts the grey
    only as far as its own ground demands, so a pack whose grey already
    reads keeps the colour it was designed with - the same walk
    ``legible_on`` gives the accent, with the grey as its base.

    ``base`` names a different starting ink (the hover walk's idea); the
    default is the palette's own grey.
    """
    return legible_on(base or palette["GREY_COLOR"], ground_hex, minimum)


# The near-black candidate the gallery palettes were rendered with (see
# themes.py): an accent that cannot carry white text carries this instead.
# Pure black reads harsh next to the palettes' soft text colors.
ON_ACCENT_DARK_CANDIDATE = "#16161a"

# The contrast floor an on-accent label must clear. Deliberately under the
# WCAG large-text 3:1: the labels are big bold captions, and 3.0 hands every
# pastel accent the gallery carries to the near-black. 2.4 keeps the
# brand-canonical white on ~50 of the 73 accents (the lowest carrier is
# Dracula's purple at 2.41) while the true highlighter yellows and limes
# still fall to the near-black. A separate dial from legible_on()'s 3:1,
# which serves small UI ink on washed grounds.
_ON_ACCENT_MIN_RATIO = 2.4

_ON_ACCENT_CACHE: dict = {}


def on_accent_text_color(accent_hex: str) -> str:
    """White or near-black - whichever reads on ``accent_hex``.

    White is the label accents have always carried in this app, so it stays
    while it clears the 2.4 floor: mid-tone accents (Nord's steel blue,
    Solarized Dark's blue, Tokyo Night Day's blue) keep their brand-canonical
    white label instead of flipping to a muddy near-black the moment a bare
    ratio comparison calls black "better" - the flip that made those themes'
    buttons look wrong. Only when white genuinely fails - the highlighter
    accents the gallery packs carry (Graphite's near-white, High Contrast
    Dark's yellow, Monokai's green, Poimandres' mint) - does the near-black
    candidate step in, and if neither clears the floor the better of the two
    limps home (no registry accent lands there today). Every surface that
    paints text ON the accent - accent buttons, the today pill,
    combo/line-edit selections, the calendar switch's checked half, the
    holiday viewer's next-holiday tag, the gallery's action dock - decides
    through here, so one contrast rule covers all of them.
    """
    cached = _ON_ACCENT_CACHE.get(accent_hex)
    if cached is None:
        accent = QColor(accent_hex)
        white = contrast_ratio(accent, QColor("#ffffff"))
        dark = contrast_ratio(accent, QColor(ON_ACCENT_DARK_CANDIDATE))
        if white >= _ON_ACCENT_MIN_RATIO:
            cached = "#ffffff"
        elif dark >= _ON_ACCENT_MIN_RATIO:
            cached = ON_ACCENT_DARK_CANDIDATE
        else:
            cached = "#ffffff" if white >= dark else ON_ACCENT_DARK_CANDIDATE
        _ON_ACCENT_CACHE[accent_hex] = cached
    return cached


def palette_on_accent_text(palette: dict) -> str:
    """The readable text color for the palette's accent fill."""
    return on_accent_text_color(palette['ACCENT_COLOR'])


def mix_colors(first_hex: str, second_hex: str, weight: float = 0.5) -> str:
    """``first`` blended toward ``second`` by ``weight`` (0 = first, 1 = second)."""
    a, b = QColor(first_hex), QColor(second_hex)
    return QColor(round(a.red() + (b.red() - a.red()) * weight),
                  round(a.green() + (b.green() - a.green()) * weight),
                  round(a.blue() + (b.blue() - a.blue()) * weight)).name()


# Weights the hover-border walk tries (first distinct candidate wins): per
# channel the blend is rounded, so near a pack's own border/text pair a small
# weight can round straight back onto the idle colour - the walk is what
# guarantees a visible hover on the closest pair.
_HOVER_BORDER_WEIGHTS = (0.2, 0.3, 0.4, 0.5)


def hover_border_color(palette: dict) -> str:
    """The event row's hover border: the pack's own idle border blended toward
    its text colour, so the hover verdict is derived from the pack itself and
    can never hand back the idle border (the scrollbar-handle colour it
    replaced IS the border colour on some packs, like Gruvbox, which merged
    the hover into the idle state)."""
    idle = QColor(palette["CALENDAR_BORDER_COLOR"]).name()
    candidate = idle
    for weight in _HOVER_BORDER_WEIGHTS:
        candidate = mix_colors(idle, palette["TEXT_COLOR"], weight)
        if candidate != idle:
            return candidate
    return candidate  # totality floor: only a pack whose border IS its text


# The copy confirmation's accent fraction: the calendar copy menu's morphed row
# was tuned with accent at alpha 36/255 over its box ground, and the floating
# flash needs an opaque surface (it hovers over anything), so both blend the
# accent into the background at this fraction instead of floating a wash.
COPIED_WASH_ALPHA = 36


def copied_pill_ground(palette: dict) -> str:
    """The one pill colour behind «✓ کپی شد»: the calendar's morphed menu row
    and the floating flash blend the same wash from here, so the two surfaces
    of one confirmation cannot drift apart."""
    return mix_colors(palette["BACKGROUND_COLOR"], palette["ACCENT_COLOR"],
                      COPIED_WASH_ALPHA / 255)


PLAIN_MENU_ITEM_PADDING_V = 6
PLAIN_MENU_ITEM_PADDING_H = 14


def plain_menu_stylesheet(palette: dict, *, dividers: bool = False,
                          items: bool = False) -> str:
    """The stock-QMenu popup look shared by the tray menu, the calendar's
    go-to-date popup and the reminder card's «بعداً» menu: one rounded
    frame clause, optionally followed by the 11px no-paint separator clause
    the spacing rows need (the tray menu's separator rows provide spacing
    only - TrayMenu paints the actual divider lines, so the clause must not
    draw anything itself).

    ``items`` is for a menu whose rows are plain actions (no custom row
    widgets to paint themselves): the app font at the day menus' 14px bold,
    the padded row, the rounded MENU_HOVER_COLOR hover, and the same 11px
    spacing rows between the items - the hairline is painted by the menu
    itself (PaintedSeparatorMenu) exactly like the tray and day menus'
    dividers, so QSS never draws a line at a fractional device position.
    The item text is ``transparent`` because QSS has no ``text-align: center``
    for ``QMenu::item``: the menu paints the captions centered in the row's
    content rect (the box this padding defines), so the padding constants are
    shared with that painter."""
    sheet = (f"QMenu {{ background-color: {palette['BACKGROUND_COLOR']}; "
             f"border: 1px solid {palette['MENU_BORDER_COLOR']}; "
             f"border-radius: 8px; padding: 5px; }}")
    # One separator clause for either flag: a caller may pass both (the
    # spacing rows are one thing, and Qt parses a repeated rule as a second
    # silent copy of itself).
    if dividers or items:
        sheet += "QMenu::separator { height: 11px; background-color: transparent; }"
    if items:
        hover = palette["MENU_HOVER_COLOR"]
        hover_css = f"rgba({hover[0]}, {hover[1]}, {hover[2]}, {hover[3]})"
        sheet += (f"QMenu {{ font-family: '{APP_CONFIG.FONT_FAMILY}';"
                  " font-size: 14px; font-weight: bold; }"
                  f"QMenu::item {{ padding: {PLAIN_MENU_ITEM_PADDING_V}px "
                  f"{PLAIN_MENU_ITEM_PADDING_H}px; color: transparent; }}"
                  f"QMenu::item:selected {{ background-color: {hover_css};"
                  " border-radius: 6px; }")
    return sheet


def combo_stylesheet(
    palette: dict,
    *,
    padding: str = "8px 5px",
    center_text: bool = False,
    dropdown_bg: Optional[str] = None,
    dropdown_border_key: str = 'CALENDAR_BORDER_COLOR',
    scrollbar_width: int = 10,
    zero_drop_down: bool = True,
) -> str:
    """
    Builds the shared QComboBox stylesheet used by the converter and the
    go-to-date popup. Parameters cover the small per-window visual differences.
    """
    dropdown_color = dropdown_bg if dropdown_bg is not None else palette['INPUT_BG_COLOR']
    dropdown_border_rule = "border: 0px; width: 0px; height: 0px;" if zero_drop_down else "border: 0px;"
    # Same round scrollbar as the scroll areas (shared rules), including the
    # accent-color hover so every scrollbar in the app reacts identically.
    scrollbar_style = _scrollbar_rules(
        palette, width=scrollbar_width,
        selector="QAbstractItemView::verticalScrollBar", min_handle=20)
    text_align_rule = " text-align: center;" if center_text else ""
    accent_text = palette_on_accent_text(palette)
    return (
        f"QComboBox {{ background-color: {palette['INPUT_BG_COLOR']}; color: {palette['TEXT_COLOR']}; border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; border-radius: 8px; padding: {padding}; font-family: '{APP_CONFIG.FONT_FAMILY}'; font-size: 14px;{text_align_rule} selection-background-color: {palette['ACCENT_COLOR']}; selection-color: {accent_text};}}"
        f"QComboBox:hover, QComboBox:focus, QComboBox::on {{ border: 1px solid {palette['ACCENT_COLOR']}; }}"
        f"QComboBox:disabled {{ background-color: {palette['SCROLLBAR_GROOVE_COLOR']}; color: {palette['GREY_COLOR']}; border: 1px solid {palette['CALENDAR_BORDER_COLOR']}; }}"
        f"QComboBox::drop-down {{ {dropdown_border_rule} }}"
        f"QComboBox QAbstractItemView {{ background-color: {dropdown_color}; color: {palette['TEXT_COLOR']}; selection-background-color: {palette['ACCENT_COLOR']}; border: 1px solid {palette[dropdown_border_key]}; border-radius: 8px; outline: none;}}"
        f"QComboBox QAbstractItemView::item {{ background-color: transparent; padding: 5px 10px; min-height: 25px; border: none; }}"
        f"QComboBox QAbstractItemView::item:hover {{ background-color: {palette['HOVER_BG']}; border-radius: 4px; }}"
        # The popup's selected row sits ON the accent, so its label polarity is
        # the same on-accent rule the combo field's selection uses - hardcoded
        # white turned unreadable on bright accents (pastels, highlighter tones).
        f"QComboBox QAbstractItemView::item:selected {{ background-color: {palette['ACCENT_COLOR']}; color: {accent_text}; border-radius: 4px; }}"
        f"QComboBox QAbstractItemView::item:selected:hover {{background-color: {palette['ACCENT_COLOR']}; color: {accent_text}; }}" + scrollbar_style)
