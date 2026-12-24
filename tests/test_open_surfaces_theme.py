"""F10: a theme change must reach the surfaces ``_apply_theme`` cannot see.

R13-33: the tray menu and every day menu bake their stylesheet when they are
built, so a flip with one open repainted only the hairline (the painted parts
read the palette live). R13-46: the holiday viewer bakes the lunar date's muted
colour into the row's HTML, so a flip left it in the old pack's grey.
"""
import jdatetime
from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtGui import QColor, QContextMenuEvent, QImage
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from ui.widgets.calendar_day_cell import ClickableLabel
from ui.widgets.checkbox import IconCheckboxActionWidget
from ui.windows.holiday_viewer_window import HolidayRowWidget, HolidayViewerWindow
from ui.widgets.menu_widgets import CenteredTextMenu, MenuActionWidget
import ui.widgets.calendar_day_cell as _day_cell_module

DARK = APP_CONFIG.Theme.DARK
LIGHT = APP_CONFIG.SYSTEM_LIGHT_THEME


def _colors(theme_key: str):
    palette = APP_CONFIG._theme_map[theme_key]
    return palette


def _count_close(image: QImage, color: QColor, tol: int = 6) -> int:
    """Pixels of the image within `tol` of `color` on every channel."""
    total = 0
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if (abs(c.red() - color.red()) <= tol
                    and abs(c.green() - color.green()) <= tol
                    and abs(c.blue() - color.blue()) <= tol):
                total += 1
    return total


def _assert_ground_flipped(before: QImage, after: QImage,
                           old_ground: str, new_ground: str) -> None:
    """The menu's own ground went from the old pack's fill to the new one."""
    old, new = QColor(old_ground), QColor(new_ground)
    assert _count_close(before, old) > 100, "the old ground is not on screen at all"
    assert _count_close(before, new) == 0
    assert _count_close(after, new) > 100, "the open surface kept the old ground"
    assert _count_close(after, old) == 0


def _row_labels(menu):
    """Every baked row caption the menu carries (text rows and checkbox rows)."""
    labels = []
    for row in menu.findChildren(MenuActionWidget):
        labels.append(row.label)
    for row in menu.findChildren(IconCheckboxActionWidget):
        labels.extend([row.icon_label, row.text_label])
    return labels


class _PopupAndReturnMenu(CenteredTextMenu):
    """``exec()`` that pops the menu up and returns at once.

    Offscreen cannot run a modal popup while the test thread drives the flip,
    so the real open path builds and shows the menu, and the flip happens with
    it genuinely on screen.
    """

    def exec(self, *args, **kwargs):
        self.popup(QPoint(60, 60))
        return None


def _flush_deferred_deletes() -> None:
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_an_open_tray_menu_takes_the_new_ground_and_inks(qtbot, tray):
    """R13-33, tray menu: the flip reaches the menu the tray has open, frame,
    rows and caption inks - not only the painted hairline."""
    dark, light = _colors(DARK), _colors(LIGHT)
    # The menu is BUILT with the palette in force, so the boot host's pack is
    # what a menu composed before this point carries - a light host would hand
    # the test a light menu and the dark premise below would never hold.
    # Applying the theme rebuilds it; only then is it the dark menu the flip
    # is measured against.
    tray.current_theme = DARK
    tray._apply_theme()
    menu = tray.contextMenu()
    qtbot.addWidget(menu)
    menu.popup(QPoint(60, 60))
    qtbot.wait(20)
    assert menu.isVisible()
    before = menu.grab().toImage()
    labels = _row_labels(menu)
    assert labels, "the tray menu carries no rows"
    assert any(dark["TEXT_COLOR"] in label.styleSheet() for label in labels)

    tray.current_theme = LIGHT
    tray._apply_theme()
    after = menu.grab().toImage()

    assert light["BACKGROUND_COLOR"] in menu.styleSheet()
    assert dark["BACKGROUND_COLOR"] not in menu.styleSheet()
    assert any(light["TEXT_COLOR"] in label.styleSheet() for label in labels), \
        "a row caption kept the old pack's ink"
    assert not any(dark["TEXT_COLOR"] in label.styleSheet() for label in labels)
    _assert_ground_flipped(before, after, dark["BACKGROUND_COLOR"],
                           light["BACKGROUND_COLOR"])

    menu.close()
    _flush_deferred_deletes()


def test_the_theme_walk_reaches_app_menus_without_sweeping_every_widget(
        qtbot, monkeypatch, tray):
    """R13-33: the sweep must find the app's own menus by itself.

    ``QApplication.allWidgets()`` would also hand Qt a fresh, uninitialized
    Python instance for any C++ widget whose wrapper already died - and the
    next event delivered to that shell raises from the Python override (a
    leaked gallery tree's filter did it in a full run: ``hideEvent`` on a shell
    with no ``_animation``). The walk therefore goes through the menus' own
    weak registry, which is what this pins.
    """
    from ui.widgets import menu_widgets

    def _sweep(*args, **kwargs):
        raise AssertionError("the theme walk swept every widget again")

    monkeypatch.setattr(QApplication, "allWidgets", staticmethod(_sweep))
    APP_CONFIG.set_theme(DARK)
    tray.current_theme = DARK
    menu = tray.contextMenu()
    qtbot.addWidget(menu)
    menu.popup(QPoint(60, 60))
    qtbot.wait(20)
    assert menu.isVisible()

    tray.current_theme = LIGHT
    tray._apply_theme()

    light = _colors(LIGHT)["BACKGROUND_COLOR"]
    assert light in menu.styleSheet(), "the walk lost the open menu"
    assert any(menu_widgets._OPEN_MENUS), "no menu registered itself"
    menu.close()


def test_an_open_day_menu_takes_the_new_ground_and_inks(qtbot, monkeypatch, tray):
    """R13-33, day menu: the same flip reaches a menu the tray does not own."""
    dark, light = _colors(DARK), _colors(LIGHT)
    APP_CONFIG.set_theme(DARK)
    tray.current_theme = DARK
    monkeypatch.setattr(_day_cell_module, "CenteredTextMenu", _PopupAndReturnMenu)

    cell = ClickableLabel()
    qtbot.addWidget(cell)
    cell.jalali_date = jdatetime.date(1405, 9, 10)
    cell.setText("۱۰")
    cell.show()
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5),
                              cell.mapToGlobal(QPoint(5, 5)))
    cell.contextMenuEvent(event)

    menu = QApplication.activePopupWidget()
    assert isinstance(menu, CenteredTextMenu), "the day menu did not stay on screen"
    before = menu.grab().toImage()
    labels = _row_labels(menu)
    assert labels, "the day menu carries no rows"
    assert any(dark["TEXT_COLOR"] in label.styleSheet() for label in labels)

    tray.current_theme = LIGHT
    tray._apply_theme()
    after = menu.grab().toImage()

    assert light["BACKGROUND_COLOR"] in menu.styleSheet()
    assert dark["BACKGROUND_COLOR"] not in menu.styleSheet()
    assert any(light["TEXT_COLOR"] in label.styleSheet() for label in labels), \
        "a day-menu row kept the old pack's ink"
    assert not any(dark["TEXT_COLOR"] in label.styleSheet() for label in labels)
    _assert_ground_flipped(before, after, dark["BACKGROUND_COLOR"],
                           light["BACKGROUND_COLOR"])

    menu.close()
    cell.close()
    _flush_deferred_deletes()


def test_the_open_viewer_rebakes_its_lunar_ink(qtbot):
    """R13-46: the lunar date's muted grey lives inside the row's rich text, so
    the theme seam has to rebuild that HTML - restyling the list is not enough."""
    dark, light = _colors(DARK), _colors(LIGHT)
    APP_CONFIG.set_theme(DARK)
    year = jdatetime.date.today().year
    window = HolidayViewerWindow({year: {(12, 29): ["تاسوعای حسینی [ ۹ محرم ]"]}})
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(20)
    rows = window.list_container.findChildren(HolidayRowWidget)
    assert len(rows) == 1
    row = rows[0]

    baked_dark = row.title_label.text()
    assert f"color:{dark['GREY_COLOR']}" in baked_dark
    before = row.title_label.grab().toImage()

    APP_CONFIG.set_theme(LIGHT)
    window.update_styles()

    baked_light = row.title_label.text()
    assert f"color:{light['GREY_COLOR']}" in baked_light, \
        "the lunar span kept the old pack's grey"
    assert dark["GREY_COLOR"] not in baked_light
    after = row.title_label.grab().toImage()

    old_grey, new_grey = QColor(dark["GREY_COLOR"]), QColor(light["GREY_COLOR"])
    # Antialiased glyph edges can land on a neighbouring pack's grey by a few
    # pixels, so the verdict is which grey the lunar ink is *made of*: the
    # wrong pack's grey was the whole run (101 px here) in the old build.
    assert _count_close(before, old_grey, tol=3) > 10 * _count_close(before, new_grey, tol=3)
    assert _count_close(after, new_grey, tol=3) > 10 * _count_close(after, old_grey, tol=3), \
        "the lunar ink is not in the new pack's grey"

    window.close()
