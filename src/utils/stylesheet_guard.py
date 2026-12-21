"""Skip stylesheet re-applications that would change nothing.

``QWidget.setStyleSheet()`` re-parses the sheet and re-polishes the widget
even when the text equals the sheet the widget already carries, and the app
re-applies the same sheets for every widget when a window opens or the theme
is re-applied (a calendar open was measured at 179 calls, all of them
identical). The guard wraps Qt's setter once at boot so that an identical
text returns without reaching Qt.

Only an identical text is skipped. A different text applies as always, and a
widget that wants a property-driven re-polish keeps using
``style().unpolish()/polish()`` - re-setting the same text was never that
mechanism anywhere in the app. The guard is a Python-side patch on the class,
so C++-internal propagation of a parent's sheet is unaffected.
"""
from PySide6.QtWidgets import QWidget

_ORIGINAL_SETTER = None


def install_stylesheet_guard() -> None:
    """Patch ``QWidget.setStyleSheet`` once; a second call is a no-op."""
    global _ORIGINAL_SETTER
    if _ORIGINAL_SETTER is not None:
        return
    original = QWidget.setStyleSheet

    def setStyleSheet(self, sheet):
        if sheet == self.styleSheet():
            return
        original(self, sheet)

    QWidget.setStyleSheet = setStyleSheet
    _ORIGINAL_SETTER = original


def remove_stylesheet_guard() -> None:
    """Restore Qt's own setter (the test suite's per-test isolation)."""
    global _ORIGINAL_SETTER
    if _ORIGINAL_SETTER is None:
        return
    QWidget.setStyleSheet = _ORIGINAL_SETTER
    _ORIGINAL_SETTER = None


def is_installed() -> bool:
    """Whether Qt's setter is currently wrapped by the guard."""
    return _ORIGINAL_SETTER is not None
