"""Declarative arrow-key movement between controls that share a visual line.

Qt's own arrow walk is geometric and surface-blind: from the calendar's month
arrow it jumps into the date grid, from a header button into the sub-bar below
it. Each surface declares its visual lines here instead. A row is one line of
controls read left to right; every surface builds its rows and installs them
with :func:`install_arrow_rows`.

Only the four bare arrows are taken. Shift/Ctrl/Alt + arrow pass straight
through, and controls that own an arrow walk (text fields, combos, the date
grid, the clock cells, the calendar switch, the gallery) are simply never part
of a row.

The rule, stated once:

* Left/Right move to the neighbouring control of the same row. At the row's
  ends the key does nothing - focus stays, nothing wraps.
* Up/Down move to the closest control of the nearest row above/below, by
  horizontal centre. A member may name its own target explicitly where the
  geometric answer would depend on the caption's width, may refuse one with
  :data:`NO_TARGET` where the map has no way out, and may keep one with
  :data:`OWN_KEY` where the control has its own arrow handling.
* A row holding one visible member has no sideways neighbour; it is a column
  line, and Up/Down still cross it.
"""

from typing import Iterable, List, Optional
import weakref

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QWidget

from utils.logger import setup_logging
from utils.ui_helpers import arm_keyboard_focus

logger = setup_logging(__name__)

_ARROW_KEYS = {
    Qt.Key.Key_Left: "left",
    Qt.Key.Key_Right: "right",
    Qt.Key.Key_Up: "up",
    Qt.Key.Key_Down: "down",
}

# Any of these means the user is asking for a shortcut, not a walk: the key is
# left to whoever wired the combination.
_MODIFIER_MASK = (Qt.KeyboardModifier.ShiftModifier
                  | Qt.KeyboardModifier.ControlModifier
                  | Qt.KeyboardModifier.AltModifier
                  | Qt.KeyboardModifier.MetaModifier)


class _NoTarget:
    """The explicit "nothing on this side" verdict (see ``ArrowMember.up``)."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return "NO_TARGET"


class _OwnKey:
    """The explicit "this side is the control's own" verdict (``OWN_KEY``)."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return "OWN_KEY"


#: Names a vertical edge the map deliberately has no way out of. ``None``
#: means "not declared, fall back to the geometric answer"; this means "none".
NO_TARGET = _NoTarget()

#: Names a vertical direction the control handling owns. ``None`` means "not
#: declared, fall back to the geometric answer"; this means "leave the key
#: alone", so the widget's own arrow walk (the lead box's ↑/↓ steps) runs.
OWN_KEY = _OwnKey()


class ArrowMember:
    """One control in a row, with optional explicit vertical targets.

    ``up``/``down`` exist for the positions where the geometric answer would
    move with a caption's width (the converter's centred elapsed line), where
    the requested map deliberately is not the geometric one (the calendar's
    month label pointing at «امروز»), or where the map has no way out at all
    (:data:`NO_TARGET`). A target may be a callable returning the widget, for
    surfaces whose rows are rebuilt (the reminder card's last row under
    «باشه»).

    ``tab_chain=False`` names a member the walk reaches although Qt keeps it
    out of the Tab chain: an exclusive group's unchecked member (the reminder
    editor's lead chips) is NoFocus exactly like a radio button, and the
    arrows are the movement such a group has."""

    __slots__ = ("widget", "up", "down", "tab_chain")

    def __init__(self, widget: QWidget, *, up=None, down=None,
                 tab_chain: bool = True):
        self.widget = widget
        self.up = up
        self.down = down
        self.tab_chain = tab_chain


class ArrowRow:
    """One visual line of controls. Members are read left to right."""

    __slots__ = ("members",)

    def __init__(self, *members):
        self.members: List[ArrowMember] = [_as_member(member) for member in members]


class ArrowGroup:
    """The rows of one surface, top to bottom.

    A surface whose rows are rebuilt (the event manager's list, the reminder
    card's rows) calls :meth:`set_rows` after the rebuild instead of building
    a new group: the group's one filter is parented to the host, so a group
    per rebuild would leak a filter on every list refresh.
    """

    def __init__(self, rows: Iterable[ArrowRow]):
        self.rows: List[ArrowRow] = list(rows)
        self._filter: Optional[_ArrowFilter] = None
        self._watched: "weakref.WeakSet[QWidget]" = weakref.WeakSet()

    def install(self, host: QWidget) -> None:
        """Watch every declared member. The filter dies with ``host``."""
        if self._filter is not None:
            return
        self._filter = _ArrowFilter(host, self)
        self._watch()

    def set_rows(self, rows: Iterable[ArrowRow]) -> None:
        """Replace the declared rows; new members start watching at once."""
        self.rows = list(rows)
        if self._filter is not None:
            self._watch()

    def _watch(self) -> None:
        for member in self.members():
            if member.widget not in self._watched:
                member.widget.installEventFilter(self._filter)
                self._watched.add(member.widget)

    def members(self) -> Iterable[ArrowMember]:
        for row in self.rows:
            for member in row.members:
                yield member

    # --- the walk ---------------------------------------------------------

    def handle(self, widget: QWidget, key, modifiers) -> bool:
        """Answer one key for ``widget``; True when the group consumed it."""
        if modifiers & _MODIFIER_MASK:
            return False
        direction = _ARROW_KEYS.get(key)
        if direction is None:
            return False
        location = self._locate(widget)
        if location is None:
            return False
        row_index, member = location
        if member not in self._visible_members(self.rows[row_index]):
            # The key can arrive from a member that just left its own line -
            # a chip the lead ceiling hid, the stepper's box while its row
            # closes. It has no neighbours to walk to, and a line without it
            # must not read as "the row's ends".
            return True
        if direction in ("left", "right"):
            return self._move_sideways(row_index, member, direction)
        return self._move_vertically(row_index, member, direction)

    def _locate(self, widget: QWidget):
        for row_index, row in enumerate(self.rows):
            for member in row.members:
                if member.widget is widget:
                    return row_index, member
        return None

    def _move_sideways(self, row_index: int, member: ArrowMember,
                       direction: str) -> bool:
        line = self._visible_members(self.rows[row_index])
        if len(line) < 2:
            # A lone declared button is a dead end, never a launch pad.
            return True
        current = line.index(member)
        step = -1 if direction == "left" else 1
        target = current + step
        if 0 <= target < len(line):
            arm_keyboard_focus(line[target].widget)
        return True

    def _move_vertically(self, row_index: int, member: ArrowMember,
                         direction: str) -> bool:
        override = member.up if direction == "up" else member.down
        if callable(override):
            override = override()
        if override is OWN_KEY:
            # The control's own arrow handling is the movement here (the
            # lead box's ↑/↓ steps the lead): the key is left alone.
            return False
        if override is NO_TARGET:
            return True
        if override is not None:
            # An explicit target that cannot take focus right now (the
            # converter's hidden results before the first conversion) is the
            # same dead end as NO_TARGET: the key stays with the current
            # control instead of arming a ring nobody can see.
            target = self._locate(override)
            if _focusable(override, target[1] if target else None):
                arm_keyboard_focus(override)
            return True
        step = -1 if direction == "up" else 1
        index = row_index + step
        while 0 <= index < len(self.rows):
            line = self._visible_members(self.rows[index])
            if line:
                centre = _centre_x(member.widget)
                closest = min(line, key=lambda candidate: abs(_centre_x(candidate.widget) - centre))
                arm_keyboard_focus(closest.widget)
                return True
            index += step
        return True

    @staticmethod
    def _visible_members(row: ArrowRow) -> List[ArrowMember]:
        """The row's members that can actually receive focus right now."""
        return [member for member in row.members
                if _focusable(member.widget, member)]


class _ArrowFilter(QObject):
    """One receiver per surface: a key for a member, answered by its group."""

    def __init__(self, host: QWidget, group: ArrowGroup):
        super().__init__(host)
        self._group = group

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.KeyPress:
            return self._group.handle(watched, event.key(), event.modifiers())
        return False


def _focusable(widget: QWidget,
               member: Optional["ArrowMember"] = None) -> bool:
    """Whether a declared member can take focus right now.

    Normally the widget's own policy decides: a member Qt keeps out of the
    reachable controls (the converter's elapsed span while it reads «تاریخ
    امروز است.») must not become an arrow target the Tab chain never reaches.
    A member declared with ``tab_chain=False`` is the deliberate exception -
    an exclusive group's unchecked member, which Qt keeps out of the Tab chain
    exactly like a radio button, and whose movement IS this walk.
    """
    try:
        if not widget.isVisible() or not widget.isEnabled():
            return False
        if member is not None and not member.tab_chain:
            return True
        policy = widget.focusPolicy()
    except RuntimeError:
        # A row list rebuilt without set_rows can leave a dead wrapper.
        return False
    return bool(policy & (Qt.FocusPolicy.TabFocus | Qt.FocusPolicy.ClickFocus))


def _centre_x(widget: QWidget) -> int:
    return widget.mapToGlobal(widget.rect().center()).x()


def _as_member(member) -> ArrowMember:
    return member if isinstance(member, ArrowMember) else ArrowMember(member)


def install_arrow_rows(host: QWidget, rows: Iterable[ArrowRow]) -> ArrowGroup:
    """Declare ``rows`` for ``host``'s controls and start watching them."""
    group = ArrowGroup(rows)
    group.install(host)
    return group
