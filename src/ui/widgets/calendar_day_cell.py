"""
Calendar Day Cell Widget
----------------------

This module provides `ClickableLabel`, a QLabel subclass that emits signals
for left-clicks and context menu requests. It's used for the calendar day
cells to handle date selection and event management.
"""
from typing import Optional

import jdatetime
from PySide6.QtCore import QPointF, QRectF, QTimer, Signal, Qt
from PySide6.QtGui import (QAccessible, QAction, QColor, QContextMenuEvent,
                           QCursor, QKeyEvent, QMouseEvent, QPainter, QPen)
from PySide6.QtWidgets import (QAccessibleWidget, QApplication, QLabel, QMenu,
                               QWidget, QWidgetAction)

from config import APP_CONFIG
from utils.date_utils import (
    format_gregorian_long,
    format_gregorian_numeric,
    format_jalali_long,
    format_jalali_numeric,
)
from utils.event_io import events_on_date
from utils.ui_helpers import (KeyboardFocusRingMixin, clamp_popup_to_work_area,
                              focus_ring_ink)
from .menu_widgets import (CenteredTextMenu, MenuActionWidget,
                           attach_centered_submenu)
from .tooltip import COPIED_TEXT, TOOLTIP_DELAY_MS, CustomTooltip

# Clipboard payloads of the «کپی تاریخ» submenu entries, built from the
# right-clicked day's own Jalali date (the Gregorian half derives from it).
_COPY_MODES = ("jalali", "jalali_full", "gregorian", "gregorian_full", "both", "both_full")

_COPY_ACTION_TEXTS = ("تاریخ شمسی", "تاریخ شمسی کامل", "تاریخ میلادی", "تاریخ میلادی کامل", "هر دو", "هر دو کامل")

# How long the morphed «کپی شد» row holds before both menus close: long enough
# to be read, short enough to still feel like the click answered.
COPY_MORPH_MS = 450

# Its own group, after «کپی تاریخ»: this asks a question about the day rather
# than acting on it, so it reads as a separate kind of row.
DISTANCE_ACTION_TEXT = "فاصله تا امروز"

# The bottom indicator row: one accent dot per event BEYOND the first (a single
# event is already said by the day's own accent ink), then one holiday dot when
# an official holiday coincides with Friday or with an event - the two reds the
# day number cannot tell apart. Three event dots is what a 35px cell holds next
# to a holiday dot (4 dots = 30px), so a fourth event and beyond read as «3».
EVENT_DOT_RADIUS_PX = 3
EVENT_DOT_GAP_PX = 2
MAX_EVENT_DOTS = 3
DOT_BASELINE_INSET_PX = 6


# A merged event stores its lines as one text, so the menu has to fold them back
# into a single row: Qt renders a "\n" inside QAction text as a line break, which
# would make one event a two-line item and stretch the submenu past the screen.
_MENU_LINE_SEPARATOR = " - "
_MENU_LABEL_MAX_CHARS = 30

# A date holds at most one event per recurrence mode, so two events on one day
# can carry the same text. Both surfaces that list them - the day menu's rows
# and the day tooltip - name the mode so the pair stays tellable apart; the
# one-time case is the unmarked default and adds nothing.
RECURRENCE_SUFFIX = {"yearly": " (سالانه)", "monthly": " (ماهانه)"}


def recurrence_suffix(mode: str) -> str:
    """The parenthetical a recurring event carries wherever events are listed."""
    return RECURRENCE_SUFFIX.get(mode, "")


def _event_menu_label(entry: dict) -> str:
    """One-line «ویرایش/حذف رویداد» row label for a stored event.

    Merged events hold several lines; they are joined, elided and given their
    recurrence suffix so one event stays one compact row. The stored text is
    untouched - only this presentation is shortened.
    """
    lines = [part.strip() for part in str(entry.get("text", "")).splitlines()]
    text = _MENU_LINE_SEPARATOR.join(part for part in lines if part)
    if len(text) > _MENU_LABEL_MAX_CHARS:
        text = text[:_MENU_LABEL_MAX_CHARS] + "…"
    return text + recurrence_suffix(entry.get("recurrence", "none"))


def _copy_text_for_mode(mode: str, jdate: jdatetime.date) -> str:
    """Clipboard text for one «کپی تاریخ» entry.

    «تاریخ شمسی» copies the Jalali date only, «تاریخ میلادی» the Gregorian one,
    and «هر دو» both on separate lines (ready to paste into a message).
    Formatting comes from the shared date_utils helpers - the same numeric
    convention the tray tooltip uses - not a format invented here.
    """
    if mode == "jalali":
        return format_jalali_numeric(jdate)
    if mode == "jalali_full":
        return format_jalali_long(jdate, persian_digits=False)
    if mode == "gregorian":
        return format_gregorian_numeric(jdate)
    if mode == "gregorian_full":
        return format_gregorian_long(jdate.togregorian(), persian_digits=False)
    if mode == "both_full":
        return (f"{format_jalali_long(jdate, persian_digits=False)}\n"
                f"{format_gregorian_long(jdate.togregorian(), persian_digits=False)}")
    return f"{format_jalali_numeric(jdate)}\n{format_gregorian_numeric(jdate)}"


class CopyDateMenu(CenteredTextMenu):
    """Copy submenu that keeps its copied row's feedback visible briefly."""

    def __init__(self, parent_menu: QMenu):
        super().__init__(parent_menu)
        self._copy_rows = []
        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.timeout.connect(self._finish_copy)

    def add_copy_action(self, text: str, mode: str) -> QAction:
        action = self.addAction(text)
        action.setData(mode)
        self._copy_rows.append((action, text, action.isEnabled(), mode))
        return action

    def mouseReleaseEvent(self, event: QMouseEvent):
        # A plain QMenu closes the popup when a row activates; triggering the
        # action here, before Qt's own release handling, keeps the submenu open
        # for the morphed row to be seen.
        action = self.actionAt(event.pos())
        if (event.button() == Qt.MouseButton.LeftButton and action is not None
                and not action.isSeparator() and action.isEnabled()):
            action.trigger()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        # The same keep-open semantics for the keyboard path.
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return, Qt.Key.Key_Space):
            action = self.activeAction()
            if action is not None and not action.isSeparator() and action.isEnabled():
                action.trigger()
                event.accept()
                return
        super().keyPressEvent(event)

    def show_copied_row(self, action: QAction):
        """Morph the triggered row into the copied state: the row itself is
        the feedback - accent caption on a soft pill, every other row greyed -
        and after ``COPY_MORPH_MS`` the menus close as the natural end of the
        interaction. A second copy during the hold restarts it, never stacks."""
        action.setText(COPIED_TEXT)
        action.setData("copy_done")
        for other, _text, _enabled, _mode in self._copy_rows:
            other.setEnabled(other is action)
        self.update()
        self._reset_timer.start(COPY_MORPH_MS)

    def _finish_copy(self):
        self._reset_timer.stop()
        self.close()
        self.parentWidget().close()
        # Restoring happens while nothing is on screen, so a reopened menu
        # (another context-menu open builds a fresh one anyway) arrives pristine.
        for action, text, enabled, mode in self._copy_rows:
            action.setText(text)
            action.setData(mode)
            action.setEnabled(enabled)


class ClickableLabel(QLabel):
    """A QLabel that emits signals for clicks and context menu actions."""
    clicked = Signal(object)
    add_event_requested = Signal(object)
    remove_event_requested = Signal(object)
    edit_event_requested_specific = Signal(object, str, dict)
    remove_event_requested_specific = Signal(str)
    distance_requested = Signal(object)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.jalali_date: Optional[jdatetime.date] = None
        self.has_user_event = False
        self._tooltip_text = ""
        self._tooltip_timer = QTimer(self)
        self._tooltip_timer.setSingleShot(True)
        self._tooltip_timer.timeout.connect(self._show_custom_tooltip)
        self._context_menu_open = False
        # A shortcut can name the submenu its menu must land on (Delete →
        # «حذف رویداد», Ctrl+C → «کپی تاریخ»): the menu must be up before the
        # submenu can pop over it, so the ask rides one turn of a child timer.
        self._submenu_timer = QTimer(self)
        self._submenu_timer.setSingleShot(True)
        self._submenu_timer.timeout.connect(self._open_deferred_submenu)
        self._deferred_submenu = None

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.jalali_date)
        super().mousePressEvent(event)

    def setToolTip(self, text: str):
        self._tooltip_text = text

    def enterEvent(self, event):
        super().enterEvent(event)
        if self._tooltip_text and not self._context_menu_open:
            self._tooltip_timer.start(TOOLTIP_DELAY_MS)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._tooltip_timer.stop()
        CustomTooltip.instance().hide()

    def _cursor_inside(self) -> bool:
        """True only when the real cursor is inside this cell right now.

        Popup menus and overlay panels break the normal enter/leave chain, so
        the widget's own under-mouse state can go stale; the cursor position
        is the only source of truth (a stale pending timer must not pop a
        tooltip for a cell the user has long since moved off of - it would
        even float above the modal event editor).
        """
        return self.rect().contains(self.mapFromGlobal(QCursor.pos()))

    def _show_custom_tooltip(self):
        # The cursor check is what keeps a stale timer (menus and overlays
        # interrupt the enter/leave chain) from popping a tooltip for a cell
        # the cursor is no longer over - and from floating above the modal
        # event editor that opened since. The visibility check stops a timer
        # that outlived its whole window (calendar hidden mid-hover) from
        # floating the tooltip over unrelated applications.
        if not self.isVisible():
            return
        if self._tooltip_text and not self._context_menu_open and self._cursor_inside():
            global_pos = QCursor.pos()
            CustomTooltip.instance().show_tooltip(self._tooltip_text, global_pos)

    def cancel_pending_tooltip(self):
        """Stop a pending tooltip timer and dismiss the shared tooltip window.

        Closing the context menu re-arms the cell under the cursor (the menu's
        mouse grab interrupts the enter/leave chain), so a timer can fire while
        a modal surface - the event editor overlay or the delete confirmation -
        is already open, and the tooltip (a top-level ToolTip window) would
        float ON TOP of it. The host calendar calls this on every cell the
        moment such a surface opens; it is safe to call redundantly.
        """
        self._tooltip_timer.stop()
        CustomTooltip.instance().hide()

    def contextMenuEvent(self, event: QContextMenuEvent):
        self._show_day_menu(event)

    def _show_day_menu(self, event: QContextMenuEvent, *, open_submenu=None):
        if not self.jalali_date or not self.text():
            return

        menu_date = self.jalali_date
        self._context_menu_open = True
        CustomTooltip.instance().hide()

        menu = CenteredTextMenu(self)
        # Persian app: the day menu presents RTL, and the copy submenu inherits
        # the direction below (Qt mirrors the popup side, the submenu arrow and
        # keyboard navigation from it). Layout direction changes which *side* a
        # row sits on, not the order: insertion order is the reading order here,
        # so this block is the menu as the user reads it - first the two ways to
        # take the day away with them (its text, how far off it is), then the two
        # that change the day itself.
        menu.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

        copy_menu = self._build_copy_date_menu(menu, menu_date)

        menu.addSeparator()

        distance_widget = MenuActionWidget(DISTANCE_ACTION_TEXT, menu)
        distance_action = QWidgetAction(menu)
        distance_action.setDefaultWidget(distance_widget)
        distance_action.triggered.connect(distance_widget.triggered.emit)
        menu.addAction(distance_action)

        menu.addSeparator()

        from utils.event_io import events_on_date, free_recurrences_on_date  # local import to avoid cycle

        events = getattr(self.window(), "user_events", {})
        day_events = events_on_date(events, menu_date)
        self._day_events_list = day_events

        # Add / edit / delete are three different acts. The single row this used
        # to carry both "add" and "edit" is what left a day holding a recurring
        # event with no way to add a second, different one: the label flipped to
        # «ویرایش» and the editor opened prefilled on the existing event.
        if free_recurrences_on_date(events, menu_date):
            add_event_widget = MenuActionWidget("افزودن رویداد", menu)
            add_action = QWidgetAction(menu)
            add_action.setDefaultWidget(add_event_widget)
            add_action.triggered.connect(add_event_widget.triggered.emit)
            menu.addAction(add_action)
            add_event_widget.triggered.connect(
                lambda: self._emit_after_menu_close(menu, self.add_event_requested,
                                                    menu_date))

            if day_events:
                menu.addSeparator()

        # Only a day holding SEVERAL events gets a delete submenu (one event
        # deletes straight from the menu row; the Delete key skips the menu).
        delete_menu = None
        if len(day_events) == 1:
            key, entry = day_events[0]
            edit_event_widget = MenuActionWidget("ویرایش رویداد", menu)
            edit_action = QWidgetAction(menu)
            edit_action.setDefaultWidget(edit_event_widget)
            edit_action.triggered.connect(edit_event_widget.triggered.emit)
            menu.addAction(edit_action)
            edit_event_widget.triggered.connect(
                lambda k=key, e=entry: self._emit_after_menu_close(
                    menu, self.edit_event_requested_specific, menu_date, k, e))

            menu.addSeparator()

            remove_event_widget = MenuActionWidget("حذف رویداد", menu)
            remove_action = QWidgetAction(menu)
            remove_action.setDefaultWidget(remove_event_widget)
            remove_action.triggered.connect(remove_event_widget.triggered.emit)
            menu.addAction(remove_action)
            remove_event_widget.triggered.connect(
                lambda: self._emit_after_menu_close(menu, self.remove_event_requested,
                                                    menu_date))
        elif day_events:
            self._add_event_rows_submenu(
                menu, "ویرایش رویداد", day_events,
                lambda key, entry: self._emit_after_menu_close(
                    menu, self.edit_event_requested_specific, menu_date, key, entry))

            menu.addSeparator()

            delete_menu = self._add_event_rows_submenu(
                menu, "حذف رویداد", day_events,
                lambda key, _entry: self._emit_after_menu_close(
                    menu, self.remove_event_requested_specific, key))

        deferred = {"delete": delete_menu, "copy": copy_menu}.get(open_submenu)
        if deferred is not None:
            self._deferred_submenu = (menu, deferred)
            self._submenu_timer.start(0)

        distance_widget.triggered.connect(
            lambda: self._emit_after_menu_close(menu, self.distance_requested,
                                                menu_date))

        menu.exec(clamp_popup_to_work_area(menu, self.mapToGlobal(event.pos())))
        self._submenu_timer.stop()
        self._deferred_submenu = None
        # The menu and its submenus are parented on this cell, so without this
        # every right-click leaves a whole menu tree behind. The
        # feedback and deferred emissions outlive exec through their own child
        # timers, which the menu pair does not carry.
        menu.deleteLater()

        self._context_menu_open = False
        self.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
        self.update()
        # The menu's grab interrupted the enter/leave chain; let the calendar
        # re-sync every cell's hover flag against the real cursor position
        # (decoupled: the cell must not depend on its host's concrete type).
        normalize_hover = getattr(self.window(), "normalize_day_hover", None)
        if callable(normalize_hover):
            normalize_hover()

    def _open_deferred_submenu(self):
        """Open the submenu a shortcut named, once the menu is up."""
        if self._deferred_submenu is None:
            return
        menu, submenu = self._deferred_submenu
        if not menu.isVisible():
            return
        action = submenu.menuAction()
        menu.setActiveAction(action)
        rect = menu.actionGeometry(action)
        point = menu.mapToGlobal(rect.topLeft())
        submenu.popup(clamp_popup_to_work_area(submenu, point))
        first = next((item for item in submenu.actions()
                      if item.isEnabled() and not item.isSeparator()), None)
        if first is not None:
            submenu.setActiveAction(first)

    def _build_copy_date_menu(self, parent_menu: QMenu, jdate=None) -> QMenu:
        """Add the «کپی تاریخ» submenu as a plain Qt submenu of QActions.

        ``addMenu`` still gives Qt ownership of the row: hover-to-open, open/close,
        keyboard navigation, the submenu arrow, RTL mirroring and screen-edge
        placement are all native - no custom row widget and no click fallback (a
        hand-rolled arrow row proved unreliable at exactly these). The popup is
        built as a ``CopyDateMenu`` - a ``CenteredTextMenu``, so its rows' text is
        centered like the custom add/remove rows - and handed to ``addMenu``,
        because a class swap is impossible after ``addMenu(title)`` constructed
        the popup internally. It gets the shared menu stylesheet and its
        direction is pinned to the parent's (top-level popup windows do not
        reliably inherit it on every platform).

        The entries are separated by hairline separators so they read as
        distinct options. ``CopyDateMenu`` intercepts only leaf-row activation,
        so it can keep the submenu open briefly while the copied row is morphed.
        """
        copy_menu = attach_centered_submenu(parent_menu, CopyDateMenu(parent_menu), "کپی تاریخ")
        menu_date = self.jalali_date if jdate is None else jdate

        for index, (mode, text) in enumerate(zip(_COPY_MODES, _COPY_ACTION_TEXTS)):
            if index:
                copy_menu.addSeparator()
            action = copy_menu.add_copy_action(text, mode)
            action.triggered.connect(
                lambda checked=False, mode=mode, action=action:
                self._copy_date_and_close(copy_menu, mode, action, menu_date))
        return copy_menu

    def _add_event_rows_submenu(self, parent_menu: QMenu, title: str, rows,
                                on_row) -> QMenu:
        """Add the per-event «ویرایش رویداد» / «حذف رویداد» submenu to the day menu.

        Both submenus list exactly the same rows - one per event of the day,
        folded onto a single line by ``_event_menu_label`` - and differ only in
        what a row does, so they share this builder instead of carrying two
        copies of it. Rows are separated by the same hairline dividers the copy
        submenu uses, so each event reads as its own option. ``rows`` is the
        ``(key, entry)`` list for the day and ``on_row(key, entry)`` runs when a
        row is triggered.
        """
        submenu = attach_centered_submenu(parent_menu, CenteredTextMenu(parent_menu), title)

        for index, (key, entry) in enumerate(rows):
            if index:
                submenu.addSeparator()
            action = submenu.addAction(_event_menu_label(entry))
            action.triggered.connect(
                lambda checked=False, k=key, e=entry: on_row(k, e))
        return submenu

    def _copy_date_and_close(self, copy_menu: CopyDateMenu, mode: str,
                             action: QAction, jdate=None):
        """Copy the right-clicked day's date(s), then morph the triggered row.

        The payload belongs to the day the menu opened on, even if the grid
        is refilled while the menu is open.
        """
        jdate = self.jalali_date if jdate is None else jdate
        if not jdate:
            copy_menu.close()
            return
        QApplication.clipboard().setText(_copy_text_for_mode(mode, jdate))
        copy_menu.show_copied_row(action)

    def _emit_after_menu_close(self, menu: QMenu, signal, *args):
        menu.close()
        # Delay emission slightly to ensure the context menu fully closes
        # before opening any new dialogs or widgets: the editor and the
        # distance notice are modal, and a modal must not appear while the
        # menu still holds its grab.
        #
        # A child timer, never a static singleShot: a deferral's safety is
        # its sender's lifetime, and this sender dies with the cell - a
        # static singleShot has no owner, outlives the widget and fires
        # inside some later event loop. The slot is this cell's own bound
        # method (receiver-tied: the connection can never outlive its
        # receiver) with the payload parked on the cell.
        self._deferred_emit = (signal, args)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._emit_deferred_signal)
        self._deferral_timer = timer
        timer.start(50)

    def _emit_deferred_signal(self):
        signal, args = self._deferred_emit
        self._deferred_emit = None
        signal.emit(*args)


class CalendarGrid(QWidget):
    """The named accessibility container for the calendar's day cells."""


def _paint_action_focus(widget, ground):
    if not widget.hasFocus() or not widget._keyboard_focused:
        return
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(focus_ring_ink(ground, ground)), 1))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(QRectF(widget.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 6, 6)
    painter.end()


class CalendarHeaderAction(KeyboardFocusRingMixin, QWidget):
    """Keyboard entry to the calendar's go-to-date control."""
    activated = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def activate(self):
        self.activated.emit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activate()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        _paint_action_focus(self, APP_CONFIG.get_current_palette()["BACKGROUND_COLOR"])


class CalendarDateAction(KeyboardFocusRingMixin, ClickableLabel):
    """The Gregorian date's existing format toggle, reachable from the keyboard."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def activate(self):
        self.clicked.emit(None)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activate()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        _paint_action_focus(self, APP_CONFIG.get_current_palette()["BACKGROUND_COLOR"])


class CalendarDayCell(KeyboardFocusRingMixin, ClickableLabel):
    def set_day_dots(self, *, events: int = 0, holiday: bool = False,
                     muted: bool = False) -> None:
        """The cell's bottom indicator row.

        ``events`` is how many user events the date holds and ``holiday``
        whether an official holiday needs its own mark; both kinds paint in
        the same row, event dots first. The first event needs no dot - the
        day's own accent ink already says it - so only the ones beyond it
        show, clamped to what the cell's width holds. ``muted`` fades the row
        on adjacent-month days the way the day number fades.
        """
        event_dots = min(max(0, events - 1), MAX_EVENT_DOTS)
        state = (event_dots, holiday, muted)
        if getattr(self, "_day_dots", None) != state:
            self._day_dots = state
            self.update()

    def mousePressEvent(self, event: QMouseEvent):
        day = self.jalali_date
        if (event.button() == Qt.MouseButton.LeftButton
                and isinstance(QApplication.focusWidget(), CalendarDayCell)):
            self.window().setFocus(Qt.FocusReason.OtherFocusReason)
        super().mousePressEvent(event)
        calendar = self.window()
        if (event.button() == Qt.MouseButton.LeftButton and day is not None
                and getattr(calendar, "selected_date", None) == day):
            target = next((cell for row in calendar.day_labels for cell in row
                           if cell.jalali_date == day), None)
            if target is not None:
                target.setFocus(Qt.FocusReason.MouseFocusReason)

    def keyPressEvent(self, event: QKeyEvent):
        if (event.key() == Qt.Key.Key_Delete
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            events = events_on_date(getattr(self.window(), "user_events", {}),
                                    self.jalali_date) if self.jalali_date else []
            if len(events) == 1:
                self.remove_event_requested.emit(self.jalali_date)
            elif len(events) > 1:
                pos = self.rect().center()
                self._show_day_menu(QContextMenuEvent(
                    QContextMenuEvent.Reason.Keyboard, pos, self.mapToGlobal(pos)),
                    open_submenu="delete")
            event.accept()
            return
        if (event.key() == Qt.Key.Key_C
                and event.modifiers() == Qt.KeyboardModifier.ControlModifier):
            # Ctrl+C takes the day's date with the user, so the menu opens
            # already on its copy rows - one keystroke, then the format's row.
            pos = self.rect().center()
            self._show_day_menu(QContextMenuEvent(
                QContextMenuEvent.Reason.Keyboard, pos, self.mapToGlobal(pos)),
                open_submenu="copy")
            focused = QApplication.focusWidget()
            if isinstance(focused, CalendarDayCell):
                focused._apply_keyboard_focus(True)
            event.accept()
            return
        if (event.key() == Qt.Key.Key_D
                and event.modifiers() == Qt.KeyboardModifier.ControlModifier):
            self.distance_requested.emit(self.jalali_date)
            event.accept()
            return
        if (event.key() == Qt.Key.Key_N
                and event.modifiers() in (Qt.KeyboardModifier.NoModifier,
                                          Qt.KeyboardModifier.ControlModifier)):
            self.add_event_requested.emit(self.jalali_date)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Space:
            self.clicked.emit(self.jalali_date)
            event.accept()
            return
        if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Menu)
                or (event.key() == Qt.Key.Key_F10
                    and event.modifiers() == Qt.KeyboardModifier.ShiftModifier)):
            pos = self.rect().center()
            self.contextMenuEvent(QContextMenuEvent(
                QContextMenuEvent.Reason.Keyboard, pos, self.mapToGlobal(pos)))
            focused = QApplication.focusWidget()
            if isinstance(focused, CalendarDayCell):
                focused._apply_keyboard_focus(True)
            event.accept()
            return
        navigate = getattr(self.window(), "navigate_day_focus", None)
        if callable(navigate) and navigate(self, event):
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        event_dots, holiday_dot, muted = getattr(self, "_day_dots",
                                                 (0, False, False))
        count = event_dots + (1 if holiday_dot else 0)
        if count:
            palette = APP_CONFIG.get_current_palette()
            accent = QColor(palette["ACCENT_COLOR"])
            holiday = QColor(palette["HOLIDAY_COLOR"])
            if muted:
                accent.setAlphaF(0.45)
                holiday.setAlphaF(0.45)
            diameter = 2 * EVENT_DOT_RADIUS_PX
            pitch = diameter + EVENT_DOT_GAP_PX
            x = (self.width() - (count * diameter
                                 + (count - 1) * EVENT_DOT_GAP_PX)) / 2 + EVENT_DOT_RADIUS_PX
            y = self.height() - DOT_BASELINE_INSET_PX
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            for index in range(count):
                painter.setBrush(accent if index < event_dots else holiday)
                painter.drawEllipse(QPointF(x, y),
                                    EVENT_DOT_RADIUS_PX, EVENT_DOT_RADIUS_PX)
                x += pitch
            painter.end()
        if self.hasFocus() and self._keyboard_focused:
            painter = QPainter(self)
            try:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                ring_color = getattr(self.window(), "day_focus_ring_color", None)
                ink = (ring_color(self) if callable(ring_color)
                       else APP_CONFIG.get_current_palette()["ACCENT_COLOR"])
                painter.setPen(QPen(QColor(ink), 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(QRectF(self.rect()).adjusted(2.5, 2.5, -2.5, -2.5), 6, 6)
            finally:
                painter.end()


class _AccessibleCalendarAction(QAccessibleWidget):
    def __init__(self, widget):
        super().__init__(widget, QAccessible.Role.Button)

    def actionNames(self):
        return [self.pressAction(), self.setFocusAction()]

    def doAction(self, action):
        if action == self.pressAction():
            self.object().activate()
        else:
            super().doAction(action)


def _calendar_accessibility_factory(_name, obj):
    if isinstance(obj, CalendarDayCell):
        return QAccessibleWidget(obj, QAccessible.Role.Cell)
    if isinstance(obj, CalendarGrid):
        return QAccessibleWidget(obj, QAccessible.Role.Table)
    if isinstance(obj, (CalendarHeaderAction, CalendarDateAction)):
        return _AccessibleCalendarAction(obj)
    return None


QAccessible.installFactory(_calendar_accessibility_factory)
