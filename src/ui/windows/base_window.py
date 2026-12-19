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
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath
from PySide6.QtWidgets import QApplication, QWidget

from config import APP_CONFIG
from utils.ui_helpers import (FramelessDragMixin, HoverDriverMixin,
                              win32_covered_by_foreign)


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
        # Supplied by the controller: "is the cursor over the tray icon right
        # now?". The answer is taken when a dismissal is RECORDED, not when the
        # tray icon's click is delivered - the press hides the popup and that
        # click arrives on the release up to a second later, by which time the
        # cursor position can no longer tell this click's own press from a
        # separate tray click.
        self.cursor_over_tray_probe: Optional[Callable[[], bool]] = None
        self._outside_dismissed_over_tray = False
        if self.TASKBAR_ICON:
            self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
            if APP_CONFIG.ICON_PATH.exists():
                self.setWindowIcon(QIcon(str(APP_CONFIG.ICON_PATH)))
        else:
            self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def set_always_on_top(self, enabled: bool) -> None:
        """Add or remove ``WindowStaysOnTopHint`` on this window.

        Qt re-evaluates a native window's flags only when it is shown again, so
        a window that is currently up is hidden and re-shown at the same
        geometry; calling this before the first ``show()`` (for example straight
        after construction) only updates the flags and never flickers.

        Unpinning a popup that is not the active window dismisses it instead of
        leaving it around: an unpinned popup only stays up while it holds
        activation (see ``changeEvent``), and the tray menu that flipped this
        setting is itself an outside click. Leaving it on screen would produce a
        window that no later click can dismiss — a click elsewhere only raises
        that other window over it, because the activation change it needs has
        already happened.
        """
        self._always_on_top = enabled
        flags = self.windowFlags()
        if enabled:
            updated = flags | Qt.WindowType.WindowStaysOnTopHint
        else:
            updated = flags & ~Qt.WindowType.WindowStaysOnTopHint
        if updated == flags:
            return
        was_visible = self.isVisible()
        was_active = self.isActiveWindow()
        geometry = self.geometry()
        self.setWindowFlags(updated)  # hides the native window when it is up
        if not was_visible:
            return
        if self._dismisses_when_unpinned() and not was_active:
            self.hide()
            return
        self.setGeometry(geometry)
        self.show()
        if was_active:
            # The flag change dropped the native window's activation. Without
            # restoring it the popup would sit there inactive while still
            # showing, which is exactly the state no click can dismiss.
            self.raise_()
            self.activateWindow()

    def _dismisses_when_unpinned(self) -> bool:
        """Whether this window is currently an unpinned popup."""
        return self.CLOSE_ON_OUTSIDE_CLICK_WHEN_UNPINNED and not self._always_on_top

    def is_covered_by_another_program(self) -> bool:
        """Whether another program's window sits above this one and over it.

        The tray click reads this to tell "the user asked me to close" from
        "the popup is behind something and the user is looking for it". Off
        Windows there is nothing to measure and the answer is False."""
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
        """Stamp the dismissal and the cursor-over-tray verdict at this moment."""
        self._outside_dismissed_at = time.monotonic()
        probe = self.cursor_over_tray_probe
        # No probe means no better knowledge: keep the historical conservative
        # reading, where the tray overlap is assumed (an invalid tray geometry
        # used to count as over-tray too).
        self._outside_dismissed_over_tray = probe() if probe is not None else True
        self.hide()

    def consume_outside_click_dismissal(self, max_age_s: float = 1.0) -> bool:
        """True once if the window was just dismissed from over the tray icon.

        Closing the popup with the tray icon deactivates it first (the mouse
        press hides it) and delivers the icon's click only afterwards (the
        release), so without this check that click reads as "open the calendar"
        and instantly reopens what the same press just closed. The verdict is
        the cursor-over-tray probe taken when the dismissal was RECORDED: by
        the time the icon's click arrives, the cursor position can no longer
        tell that click's own press from a separate tray click inside the age
        window. Both the timestamp and the verdict are cleared on read, so the
        next click opens normally.
        """
        at, self._outside_dismissed_at = self._outside_dismissed_at, None
        over_tray, self._outside_dismissed_over_tray = self._outside_dismissed_over_tray, False
        return at is not None and (time.monotonic() - at) <= max_age_s and over_tray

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
