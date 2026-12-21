"""
Base Frameless Window
---------------------

This module provides `BaseFramelessWindow`, a reusable base class for all
frameless windows in the application (e.g., Calendar, Tutorial, Converter).

It handles common functionality such as:
- A custom-painted rounded-rectangle background.
- Mouse events for dragging the frameless window.
- Translucent background.
- A taskbar presence for tool windows (see ``TASKBAR_ICON``).
- A hover driver that repairs Qt's mouse delivery for windows opened from the
  tray (see the class docstring).
- Optional popup semantics for windows that opt in with
  ``CLOSE_ON_OUTSIDE_CLICK_WHEN_UNPINNED`` while they are not pinned.
"""
import time
from contextlib import contextmanager
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPainterPath, QShortcut
from PySide6.QtWidgets import QApplication, QWidget

from config import APP_CONFIG
from utils.ui_helpers import (FramelessDragMixin, HoverDriverMixin,
                              win32_covered_by_foreign,
                              win32_foreground_is_tray_flyout)


# How long a recorded dismissal still counts as the press half of the tray
# click that follows (see ``consume_outside_click_dismissal``). A click on the
# icon itself is one press/release pair, so the window barely outlives it. A
# tray icon living in the hidden-icons overflow needs two presses - opening the
# flyout, then the icon inside it - and the flyout's press is the one that
# dismisses the popup, so that reach gets a window sized for aiming inside the
# open flyout.
TRAY_CLICK_MARKER_MAX_AGE_S = 1.0
TRAY_FLYOUT_MARKER_MAX_AGE_S = 10.0


class BaseFramelessWindow(HoverDriverMixin, FramelessDragMixin, QWidget):
    """A base class for frameless windows with custom drag and paint logic.

    Subclasses set ``TASKBAR_ICON = True`` to opt into a real top-level window
    type: plain ``Qt.WindowType.Tool`` windows never get a taskbar entry, so a
    minimized tool window cannot be brought back. The calendar popup and tutorial
    keep the Tool behaviour (a taskbar button for a quick popup would be noise);
    the converter and the other tool windows show in the taskbar.

    Dragging comes from ``FramelessDragMixin`` - including the Qt mouse-event
    routing: the top ``DRAGGABLE_AREA_HEIGHT`` pixels act as the grab strip, and
    the window keeps its historical vertical clamp (only the top 50 px must stay
    above the screen's bottom edge).

    The hover driver (``_sync_hover``) repairs Qt's mouse delivery for windows
    opened by a tray click: that click's release never reaches Qt, so Qt keeps
    believing a button is held and hover stops responding to plain moves. It is
    mixed in from ``ui_helpers.HoverDriverMixin`` - which the QDialog hosts
    (``ConfirmDialog``, ``DownloadUpdateDialog``) inherit too - and its full
    mechanism is documented there.
    """
    TASKBAR_ICON = False
    drag_strip_height = APP_CONFIG.DRAGGABLE_AREA_HEIGHT
    drag_bottom_keep_visible = 50

    # Windows that behave like a dropdown (the calendar popup) set this True so
    # that, once always-on-top is switched off, losing activation to something
    # outside them closes them like any other popup. Real tool windows (event
    # manager, holiday viewer, converter) leave it off: those are forms someone
    # can be mid-edit in, and losing focus to another app is routine there.
    CLOSE_ON_OUTSIDE_CLICK_WHEN_UNPINNED = False

    # Form windows set this True so a field never keeps its :focus accent ring
    # once the user clicks away: clicking a no-focus surface (a label, a card,
    # blank margins) moves keyboard focus nowhere on its own, so only something
    # in this class can answer it. The press target that takes focus itself (a
    # field, a button, a widget with click focus) is left to Qt's normal path.
    CLEAR_FOCUS_ON_BLANK_CLICK = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Armed only while the opt-in applies: the application-level filter is
        # no-op for every event this window is not the press site of, and is
        # removed again in closeEvent (the controller rebuilds this window per
        # open, so it must not survive the instance).
        self._focus_clearer_armed = False
        if self.CLEAR_FOCUS_ON_BLANK_CLICK:
            QApplication.instance().installEventFilter(self)
            self._focus_clearer_armed = True
        # Tracks the WindowStaysOnTopHint state this window was built with (Tool
        # windows start pinned, taskbar windows do not) so callers can toggle it
        # later without having to know which style they are looking at.
        self._always_on_top = not self.TASKBAR_ICON
        # When the last outside-click dismissal happened (see
        # consume_outside_click_dismissal).
        self._outside_dismissed_at = None
        # Set while the app shows the popup for its own off-screen prewarm: that
        # synthetic show is not a user dismissal and must leave no marker.
        self._outside_dismissal_suspended = False
        # Supplied by the controller: "is the cursor over the tray icon right
        # now?". The answer is taken when a dismissal is RECORDED, not when the
        # tray icon's click is delivered - the press hides the popup and that
        # click arrives on the release up to a second later, by which time the
        # cursor position can no longer tell this click's own press from a
        # separate tray click.
        self.cursor_over_tray_probe: Optional[Callable[[], bool]] = None
        self._outside_dismissed_over_tray = False
        # A dismissal caused by the hidden-icons flyout also counts as the tray:
        # the icon inside it cannot be reached any other way.
        self._outside_dismissed_through_flyout = False
        if self.TASKBAR_ICON:
            self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
            if APP_CONFIG.ICON_PATH.exists():
                self.setWindowIcon(QIcon(str(APP_CONFIG.ICON_PATH)))
        else:
            self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def chain_tab_order(self, *widgets: QWidget) -> None:
        for first, second in zip(widgets, widgets[1:]):
            QWidget.setTabOrder(first, second)

    def add_keyboard_shortcut(self, sequence: str, callback) -> None:
        shortcut = QShortcut(QKeySequence(sequence), self)
        shortcut.activated.connect(callback)

    def set_keyboard_entry_seat(self, first_control: QWidget) -> None:
        """Start on the window itself; Tab enters at the primary control."""
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        QWidget.setTabOrder(self, first_control)
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def keyPressEvent(self, event):
        if ((event.key() == Qt.Key.Key_Escape
             and event.modifiers() == Qt.KeyboardModifier.NoModifier)
                or (event.key() == Qt.Key.Key_W
                    and event.modifiers() == Qt.KeyboardModifier.ControlModifier)):
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def set_always_on_top(self, enabled: bool) -> None:
        """Add or remove ``WindowStaysOnTopHint`` on this window.

        A window that is already up changes the band on its live native handle.
        ``setWindowFlags`` has to hide the window to re-create it with the new
        flag, and hiding the application's active window deactivates the
        application, which Qt turns into a close for every open popup: the tray
        menu the setting was clicked in went away with it, alone among the
        menu's checkbox rows. The handle move flips the same native
        window's band in place, so the window keeps its activation, its geometry
        and whatever is open around it. Called before the first ``show()`` (for
        example straight after construction) it only records the flags and never
        flickers.

        Unpinning a popup that is not the active window dismisses it instead of
        leaving it around: an unpinned popup only stays up while it holds
        activation (see ``changeEvent``), and the tray menu that flipped this
        setting is itself an outside click. Leaving it on screen would produce a
        window that no later click can dismiss — a click elsewhere only raises
        that other window over it, because the activation change it needs has
        already happened.
        """
        self._always_on_top = enabled
        handle = self.windowHandle()
        flags = self.windowFlags()
        if handle is not None and self.isVisible():
            # Qt only re-applies the widget's flag record when the native window
            # is created, so a previous live move leaves it stale: a visible
            # window's band bit is read back off the handle that carries it.
            # A hidden one has no live band to read - Qt re-applies the record
            # at the next show - and its handle still carries whatever the last
            # show had, which would make the record the truthful of the two.
            flags = ((flags & ~Qt.WindowType.WindowStaysOnTopHint)
                     | (handle.flags() & Qt.WindowType.WindowStaysOnTopHint))
        if enabled:
            updated = flags | Qt.WindowType.WindowStaysOnTopHint
        else:
            updated = flags & ~Qt.WindowType.WindowStaysOnTopHint
        if updated == flags:
            return
        if not self.isVisible() or handle is None:
            self.setWindowFlags(updated)
            return
        if self._dismisses_when_unpinned() and not self.isActiveWindow():
            self.hide()
            self.setWindowFlags(updated)
            return
        handle.setFlags(updated)

    @contextmanager
    def suspend_outside_dismissal(self):
        """Keep activation changes from arming the outside-click marker.

        The prewarm shows an unpinned popup off-screen with
        ``WA_ShowWithoutActivating``; Qt's resulting activation change would
        otherwise read as a user dismissal and swallow the next tray click.
        """
        previous = self._outside_dismissal_suspended
        self._outside_dismissal_suspended = True
        try:
            yield
        finally:
            self._outside_dismissal_suspended = previous

    def _dismisses_when_unpinned(self) -> bool:
        """Whether this window is currently an unpinned popup."""
        return (self.CLOSE_ON_OUTSIDE_CLICK_WHEN_UNPINNED
                and not self._always_on_top
                and not self._outside_dismissal_suspended)

    def is_covered_by_another_program(self) -> bool:
        """Whether another program's ordinary window sits above this one.

        The tray click reads this to tell "the user asked me to close" from
        "the popup is behind something and the user is looking for it". The
        shell's own toolbar and tray flyouts never count: they are above a popup
        opened from the tray as a matter of course, and reading them as a cover
        turned the click into a raise of the very popup the user was closing.
        Off Windows there is nothing to measure and the answer is False."""
        if not self.isVisible():
            return False
        return win32_covered_by_foreign(int(self.winId()))

    def bring_to_front(self) -> None:
        """Raise this window over whatever covers it, without touching geometry."""
        self.raise_()
        self.activateWindow()

    def has_open_sub_window(self) -> bool:
        """Whether a sub-window of this popup is open and must outlive focus loss.

        A flyout that hosts its own editing surfaces (the calendar's event
        editor, go-to-date window and confirm cards) must not dismiss itself
        when focus moves away: closing the window would take the user's
        unfinished input with it. While this answers True, ``changeEvent``
        ignores the activation change a click elsewhere produces, and normal
        click-away behavior returns once the sub-window is gone.
        """
        return False

    def _restore_popup_activation(self) -> None:
        """Take activation back once a popup's sub-window is done with it.

        While a sub-window was open, an outside click was deliberately ignored
        (``has_open_sub_window``), which can leave an unpinned popup visible and
        inactive - the state no later click can dismiss, because the activation
        change it needs has already been delivered. Re-activating the popup
        when its sub-window closes is what puts the next click-away back in
        charge.
        """
        if (self._dismisses_when_unpinned() and self.isVisible()
                and not self.isActiveWindow()):
            self.raise_()
            self.activateWindow()

    @staticmethod
    def _is_owned_by(widget, owner) -> bool:
        """True when ``owner`` is ``widget`` or anywhere in its parent chain.

        Walks ``parentWidget()`` rather than ``QWidget.isAncestorOf``: the
        latter only looks inside one top-level window, while a themed dialog is
        its own top-level window that merely has this window as its Qt parent.
        """
        while widget is not None:
            if widget is owner:
                return True
            widget = widget.parentWidget()
        return False

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == QEvent.Type.ActivationChange
                and self._dismisses_when_unpinned()
                and self.isVisible()
                and not self.isActiveWindow()):
            # A dialog this window opened takes activation as well; only a
            # genuinely foreign window - or nothing at all - dismisses the popup.
            # A sub-window still open is unfinished work, not a dismissal: the
            # popup waits for it (``has_open_sub_window``).
            active = QApplication.activeWindow()
            if active is None or not self._is_owned_by(active, self):
                if self.has_open_sub_window():
                    return
                self._record_outside_dismissal()

    def _record_outside_dismissal(self) -> None:
        """Stamp the dismissal and the tray verdict at this moment."""
        self._outside_dismissed_at = time.monotonic()
        probe = self.cursor_over_tray_probe
        # No probe means no better knowledge: keep the historical conservative
        # reading, where the tray overlap is assumed (an invalid tray geometry
        # used to count as over-tray too).
        at_tray = probe() if probe is not None else True
        # A tray icon in the overflow is reachable only through the hidden-icons
        # flyout, and that press is what took activation. The cursor is over the
        # flyout's chevron there, never over the icon, so without this the icon's
        # own click read as "open the calendar again" and the popup could not be
        # closed from the overflow at all.
        through_flyout = (not at_tray) and win32_foreground_is_tray_flyout()
        self._outside_dismissed_over_tray = at_tray or through_flyout
        self._outside_dismissed_through_flyout = through_flyout
        self.hide()

    def consume_outside_click_dismissal(self, max_age_s: float = TRAY_CLICK_MARKER_MAX_AGE_S) -> bool:
        """True once if the window was just dismissed from over the tray icon.

        Closing the popup with the tray icon deactivates it first (the mouse
        press hides it) and delivers the icon's click only afterwards (the
        release), so without this check that click reads as "open the calendar"
        and instantly reopens what the same press just closed. The verdict is
        the probe taken when the dismissal was RECORDED: by the time the icon's
        click arrives, the cursor position can no longer tell that click's own
        press from a separate tray click inside the age window. Both the
        timestamp and the verdict are cleared on read, so the next click opens
        normally.

        A dismissal the hidden-icons flyout caused is the same gesture with one
        more press in it, and is judged against the longer reach instead
        (``TRAY_FLYOUT_MARKER_MAX_AGE_S``): the window is generous because a
        slow aim at the icon inside the open flyout must not fall out of it, and
        the cost of that choice is the cheaper one - an open click inside the
        window reads as the reach's completion and the click after it opens,
        where a window too short would hand back the bug this exists to fix.
        """
        at, self._outside_dismissed_at = self._outside_dismissed_at, None
        over_tray, self._outside_dismissed_over_tray = self._outside_dismissed_over_tray, False
        through_flyout, self._outside_dismissed_through_flyout = (
            self._outside_dismissed_through_flyout, False)
        if at is None or not over_tray:
            return False
        limit = TRAY_FLYOUT_MARKER_MAX_AGE_S if through_flyout else max_age_s
        return (time.monotonic() - at) <= limit

    def _query_focused_widget(self):
        """Where Qt holds keyboard focus right now. A seam like the hover
        driver's ``_query_os_buttons``: offscreen test builds cannot activate
        windows, so tests stand in for the query instead."""
        return QApplication.focusWidget()

    def eventFilter(self, obj, event):
        # An application-level filter, but scoped to this window: the object's
        # window must be this one (an open combo popup is its own top-level, so
        # its press never claims to belong here) and it must not take focus
        # itself - otherwise the code below would fight the press that is about
        # to grant it. Together with the flag that means only no-focus surfaces
        # of an opted-in form window reach the clearFocus() call.
        if (self._focus_clearer_armed
                and event.type() == QEvent.Type.MouseButtonPress
                and obj.isWidgetType()
                and obj.window() is self
                and not obj.focusPolicy() & (Qt.FocusPolicy.ClickFocus | Qt.FocusPolicy.StrongFocus)):
            focused = self._query_focused_widget()
            if focused is not None:
                focused.clearFocus()
        return False

    def closeEvent(self, event):
        super().closeEvent(event)
        # A destroyed QObject auto-drops its filters, but a closed window can
        # live on (the controller keeps the reference until it replaces it), so
        # drop the application-level one here instead.
        if self._focus_clearer_armed:
            QApplication.instance().removeEventFilter(self)
            self._focus_clearer_armed = False

    def _painted_palette(self) -> dict:
        """The palette the window's own painted chrome (rounded background,
        border) dresses in. Windows that keep a stable stage while a preview
        repaints everything else override this - see the split gallery, whose
        surround stays in the theme the session started on so the previewed
        calendar panel is judged against a constant backdrop."""
        return APP_CONFIG.current_palette

    def paintEvent(self, event):
        if self.rect().isEmpty():
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = QPainterPath()
            rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            radius = APP_CONFIG.CALENDAR_BORDER_RADIUS_PX
            palette = self._painted_palette()
            path.addRoundedRect(rect, radius, radius)
            painter.fillPath(path, QColor(palette['BACKGROUND_COLOR']))
            painter.setPen(QColor(palette['CALENDAR_BORDER_COLOR']))
            painter.drawPath(path)
            painter.setClipPath(path)
            super().paintEvent(event)
        finally:
            painter.end()
