"""G9: the calendar's header menu follows a theme flip while it is open.

The «برو به تاریخ» menu was a stock ``QMenu`` with its sheet baked at build
time, so ``restyle_open_menus`` - the hook the day and tray menus ride - never
reached it: flipping the theme left its frame and caption on the old pack.
"""
import pytest
from PySide6.QtCore import QPoint

from config import APP_CONFIG
from ui.windows import calendar_window as calendar_window_module
from ui.widgets.menu_widgets import MenuActionWidget, PlainMenu, restyle_open_menus

DARK = APP_CONFIG.Theme.DARK
LIGHT = APP_CONFIG.SYSTEM_LIGHT_THEME


@pytest.fixture(autouse=True)
def _restore_palette():
    original = type(APP_CONFIG).current_palette
    yield
    # `set_theme` writes the CLASS attribute; restoring through the instance
    # would leave an instance-level shadow behind (the gallery's own test
    # forbids exactly that).
    type(APP_CONFIG).current_palette = original
    vars(APP_CONFIG).pop("current_palette", None)


@pytest.fixture
def calendar(qtbot):
    widget = calendar_window_module.PersianCalendarWidget({}, {})
    qtbot.addWidget(widget)
    widget.show()
    return widget


class _NonBlockingMenu(PlainMenu):
    """The header menu with ``exec`` turned into a popup.

    A menu opened with ``exec()`` blocks its caller in a nested event loop, so
    a test can never reach it; the same object, rows and sheet open with
    ``popup()``. The menu stays on screen for the assertions (the calendar's
    own ``deleteLater`` only runs in an event loop, which these never spin).
    """

    opened = []

    def exec(self, *args, **kwargs):
        pos = next((arg for arg in args if isinstance(arg, QPoint)),
                   QPoint(120, 120))
        _NonBlockingMenu.opened.append(self)
        self.popup(pos)
        return None


def _open_header_menu(monkeypatch, calendar):
    monkeypatch.setattr(calendar_window_module, "PlainMenu", _NonBlockingMenu)
    _NonBlockingMenu.opened.clear()
    calendar._show_go_to_date_menu(QPoint(5, 5))
    assert len(_NonBlockingMenu.opened) == 1
    return _NonBlockingMenu.opened[0]


def _assert_dressed_for_the_live_palette(menu):
    palette = APP_CONFIG.get_current_palette()
    sheet = menu.styleSheet()
    assert f"QMenu {{ background-color: {palette['BACKGROUND_COLOR']}" in sheet
    assert f"border: 1px solid {palette['MENU_BORDER_COLOR']}" in sheet
    row = menu.actions()[0].defaultWidget()
    assert isinstance(row, MenuActionWidget)
    assert f"color: {palette['TEXT_COLOR']}" in row.label.styleSheet()


def test_the_header_menu_is_restyled_by_the_shared_hook(monkeypatch, calendar):
    APP_CONFIG.set_theme(DARK)
    menu = _open_header_menu(monkeypatch, calendar)

    assert isinstance(menu, PlainMenu)
    assert menu.isVisible()
    _assert_dressed_for_the_live_palette(menu)

    # The flip happens with the menu still on screen, then the app's own
    # post-flip hook runs - the exact two steps ``_apply_theme`` takes.
    APP_CONFIG.set_theme(LIGHT)
    restyle_open_menus()
    _assert_dressed_for_the_live_palette(menu)

    APP_CONFIG.set_theme(DARK)
    restyle_open_menus()
    _assert_dressed_for_the_live_palette(menu)

    menu.close()


def test_a_closed_header_menu_is_left_alone(monkeypatch, calendar):
    """The registry is weak and the hook is visibility-scoped: a menu that is
    gone or dismissed must never be touched after the flip."""
    APP_CONFIG.set_theme(DARK)
    menu = _open_header_menu(monkeypatch, calendar)
    menu.close()

    APP_CONFIG.set_theme(LIGHT)
    restyle_open_menus()

    assert f"background-color: {APP_CONFIG.get_current_palette()['BACKGROUND_COLOR']}" \
        not in menu.styleSheet()
