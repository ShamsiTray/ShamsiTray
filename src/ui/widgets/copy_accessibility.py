"""Accessible button semantics for text-shaped copy targets."""

from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import QAccessibleWidget


class AccessibleCopyMixin:
    """A copy target supplies its current wording and its copy action."""

    def accessible_copy_text(self):
        raise NotImplementedError

    def accessible_copy(self):
        raise NotImplementedError


class _AccessibleCopy(QAccessibleWidget):
    def __init__(self, widget):
        super().__init__(widget, QAccessible.Role.Button)

    def text(self, kind):
        if kind == QAccessible.Text.Name:
            text = self.object().accessible_copy_text()
            return text if self.object().property("copyable") is False else f"کپی {text}"
        return super().text(kind)

    def role(self):
        return (QAccessible.Role.StaticText if self.object().property("copyable") is False
                else QAccessible.Role.Button)

    def actionNames(self):
        if self.object().property("copyable") is False:
            return [self.setFocusAction()]
        return [self.pressAction(), self.setFocusAction()]

    def doAction(self, action):
        if action == self.pressAction() and self.object().property("copyable") is not False:
            self.object().accessible_copy()
        else:
            super().doAction(action)

    def keyBindingsForAction(self, action):
        return ["Enter", "Space"] if action == self.pressAction() else []


def _copy_accessibility_factory(_name, obj):
    return _AccessibleCopy(obj) if isinstance(obj, AccessibleCopyMixin) else None


QAccessible.installFactory(_copy_accessibility_factory)
