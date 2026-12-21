"""The reader's-name walk shared by the editor and reminder-card tests.

A control that takes focus must answer a name: the screen reader meets the
control itself, and a text box's or a combo's VALUE is not its purpose.
Buttons answer through the caption they show, so the walk reads the
accessible name first and falls back to the text.
"""
import unicodedata

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView,
                               QScrollArea, QWidget)

# What the walk meets that is not a control of its own: a combo's popup list
# is the surface its own combo's name covers, and a scroll area is a scrolling
# container (its rows are the controls).
NOT_A_CONTROL = (QAbstractItemView, QScrollArea)


def reader_name(widget) -> str:
    """What a screen reader announces for ``widget``: its accessible name,
    or - for a button - the caption it shows."""
    name = widget.accessibleName().strip()
    if not name and isinstance(widget, QAbstractButton):
        name = widget.text().strip()
    return name if any(unicodedata.category(char)[0] in ("L", "N") for char in name) else ""


def unnamed_controls(root) -> list:
    """Every control in ``root``'s tree a reader would meet with no name:
    anything that takes focus, minus the containers listed above."""
    unnamed = []
    for widget in root.findChildren(QWidget):
        if widget.focusPolicy() == Qt.FocusPolicy.NoFocus:
            continue
        if isinstance(widget, NOT_A_CONTROL):
            continue
        if not reader_name(widget):
            unnamed.append(widget)
    return unnamed
