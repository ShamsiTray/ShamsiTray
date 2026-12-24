"""Keyboard focus must be visible without leaving a ring after a click."""

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest


def _tab_to(window, target, qtbot):
    from PySide6.QtWidgets import QApplication

    window.activateWindow()
    if QApplication.platformName() == "offscreen" and QApplication.activeWindow() is None:
        QApplication.setActiveWindow(window.window())
    window.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.wait(10)
    if target.hasFocus():
        QTest.keyClick(target, Qt.Key.Key_Tab)
        qtbot.wait(1)
    for _ in range(80):
        modal = QApplication.activeModalWidget()
        if (QApplication.platformName() == "offscreen"
                and QApplication.activeWindow() is None
                and modal in (None, window.window())
                and window.isVisible()):
            # A modal dialog that is itself the surface under test can show
            # without taking the active window on a loaded machine; the walk
            # must be able to seat it, or Tab orders nothing at all.
            QApplication.setActiveWindow(window.window())
        QTest.keyClick(window.focusWidget() or window, Qt.Key.Key_Tab)
        qtbot.wait(1)
        if target.hasFocus():
            return
    pytest.fail(
        f"Tab did not reach {target!r}; visible={window.isVisible()}, "
        f"active={QApplication.activeWindow()!r}, "
        f"modal={QApplication.activeModalWidget()!r}, "
        f"popup={QApplication.activePopupWidget()!r}, "
        f"focus={QApplication.focusWidget()!r}")


def test_tab_walk_after_offscreen_activation_is_cleared(tray, qtbot):
    from PySide6.QtWidgets import QApplication

    if QApplication.platformName() != "offscreen":
        pytest.skip("offscreen activation is not a native-window behavior")
    calendar = tray.calendar_widget
    calendar.set_always_on_top(True)
    calendar.show()
    qtbot.wait(20)
    QApplication.setActiveWindow(None)
    qtbot.wait(10)
    _tab_to(calendar, calendar.today_btn, qtbot)
    assert calendar.today_btn.property("keyboardFocused") is True


def test_segmented_filter_can_hide_before_animation_is_ready(qtbot):
    from ui.widgets.gallery_widgets import SegmentedFilter

    control = SegmentedFilter()
    qtbot.addWidget(control)
    control.show()
    animation = control._animation
    del control._animation
    try:
        control.hide()
    finally:
        control._animation = animation


@pytest.mark.parametrize("attribute", ["left_arrow_btn", "right_arrow_btn", "today_btn"])
def test_calendar_header_keyboard_focus_and_mouse(tray, qtbot, attribute):
    calendar = tray.calendar_widget
    calendar.show()
    qtbot.wait(20)
    button = getattr(calendar, attribute)
    button.clearFocus()
    before = button.grab().toImage()
    geometry = button.geometry()
    _tab_to(calendar, button, qtbot)
    focused = button.grab().toImage()
    assert button.property("keyboardFocused") is True
    assert focused != before
    assert button.geometry() == geometry
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    assert button.property("keyboardFocused") is False
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)


def test_converter_copy_row_keyboard_focus_and_mouse(tray, qtbot):
    from PySide6.QtGui import QAccessible
    from PySide6.QtWidgets import QApplication

    tray._open_date_converter()
    window = tray.converter_window
    QTest.mouseClick(window.convert_button, Qt.MouseButton.LeftButton)
    row = window.gregorian_date_value_1
    row.clearFocus()
    before = row.grab().toImage()
    geometry = row.geometry()
    _tab_to(window, row, qtbot)
    assert row.property("keyboardFocused") is True
    assert row.grab().toImage() != before
    assert row.geometry() == geometry
    accessible = QAccessible.queryAccessibleInterface(row)
    assert accessible.role() == QAccessible.Role.Button
    action = accessible.actionInterface()
    assert action is not None
    assert accessible.text(QAccessible.Text.Name)
    assert action.pressAction() in action.actionNames()
    QApplication.clipboard().clear()
    action.doAction(action.pressAction())
    assert QApplication.clipboard().text() == window._copy_payloads[id(row)]
    QTest.mouseClick(row, Qt.MouseButton.LeftButton)
    assert row.property("keyboardFocused") is False


def test_converter_today_text_does_not_advertise_copy(tray, qtbot):
    from PySide6.QtGui import QAccessible

    tray._open_date_converter()
    window = tray.converter_window
    QTest.mouseClick(window.convert_button, Qt.MouseButton.LeftButton)
    row = window.elapsed_text
    assert row.property("copyable") is False
    accessible = QAccessible.queryAccessibleInterface(row)
    assert accessible.role() == QAccessible.Role.StaticText
    assert accessible.text(QAccessible.Text.Name) == row.text()
    actions = accessible.actionInterface()
    assert not actions or actions.pressAction() not in actions.actionNames()
    window.year_input.selectAll()
    QTest.keyClicks(window.year_input, "1400")
    QTest.mouseClick(window.convert_button, Qt.MouseButton.LeftButton)
    assert row.property("copyable") is True
    assert accessible.role() == QAccessible.Role.Button
    assert actions.pressAction() in actions.actionNames()


def test_gallery_picker_shows_keyboard_focus(tray, qtbot):
    tray._open_theme_gallery()
    window = tray.theme_gallery_window
    grid = window.grid
    # The ring is painted on the CURRENT card, so the premise of a pixel
    # comparison is that the card is on screen. The picker restores a pick
    # without scrolling to it (a reopen must not jump), and the current theme
    # can sit far down the catalog - a ring below the fold would leave both
    # grabs identical. State the premise instead of inheriting it from the
    # host's boot theme.
    assert grid.currentIndex().isValid(), "the picker restored no current card"
    grid.scrollTo(grid.currentIndex())
    window.apply_button.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.wait(20)
    before = grid.viewport().grab().toImage()
    _tab_to(window, grid, qtbot)
    keyboard = grid.viewport().grab().toImage()
    assert keyboard != before
    rect = grid.visualRect(grid.currentIndex())
    QTest.mousePress(grid.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    qtbot.wait(10)
    assert grid.property("keyboardFocused") is False
    assert grid.viewport().grab().toImage() != keyboard
    QTest.mouseRelease(grid.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())


def test_tabbing_into_the_picker_reveals_the_ringed_card(tray, qtbot):
    """The ring is painted on the current card, and the picker restores a pick
    without scrolling to it (a reopen must not jump) - so a current card below
    the fold would carry the ring where a keyboard user cannot see it."""
    tray._open_theme_gallery()
    window = tray.theme_gallery_window
    grid = window.grid
    last = grid.model().index(grid.count() - 1, 0)
    with grid.hold_viewport():
        grid.setCurrentIndex(last)
    assert not grid.viewport().rect().intersects(grid.visualRect(last))

    _tab_to(window, grid, qtbot)

    assert grid.viewport().rect().intersects(grid.visualRect(grid.currentIndex()))


def test_empty_gallery_picker_shows_keyboard_focus(tray, qtbot):
    from ui.widgets.gallery_widgets import FILTER_FAVORITES

    tray._open_theme_gallery()
    window = tray.theme_gallery_window
    window.filter_control.set_filter(FILTER_FAVORITES)
    grid = window.grid
    assert grid.count() == 0
    window.apply_button.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.wait(20)
    before = grid.viewport().grab().toImage()
    _tab_to(window, grid, qtbot)
    assert grid.viewport().grab().toImage() != before


@pytest.mark.parametrize("attribute", ["confirm_button", "cancel_button"])
def test_go_to_date_buttons_show_keyboard_focus(tray, qtbot, attribute):
    from ui.widgets.go_to_date import GoToDateWindow

    tray.calendar_widget.show()
    window = GoToDateWindow(tray.calendar_widget)
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(20)
    button = getattr(window, attribute)
    button.clearFocus()
    before = button.grab().toImage()
    geometry = button.geometry()
    _tab_to(window, button, qtbot)
    assert button.property("keyboardFocused") is True
    assert button.grab().toImage() != before
    assert button.geometry() == geometry
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    assert button.property("keyboardFocused") is False
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton, pos=button.rect().bottomRight() + QPoint(10, 10))


@pytest.mark.parametrize("surface", ["confirm", "confirm_cancel", "download", "gallery", "tutorial"])
def test_dialog_and_window_buttons_show_keyboard_focus(tray, qtbot, surface):
    from ui.widgets.confirm_dialog import ConfirmDialog
    from ui.widgets.download_dialog import DownloadUpdateDialog
    from ui.windows.tutorial_window import TutorialWindow

    if surface in ("confirm", "confirm_cancel"):
        window = ConfirmDialog(None, "Test", "Test")
        button = window.confirm_button if surface == "confirm" else window.cancel_button
        qtbot.addWidget(window)
        window.show()
    elif surface == "download":
        window = DownloadUpdateDialog("1.2.3")
        button = window.cancel_button
        qtbot.addWidget(window)
        window.show()
    elif surface == "tutorial":
        window = TutorialWindow()
        button = window.close_button
        qtbot.addWidget(window)
        window.show()
    else:
        tray._open_theme_gallery()
        window = tray.theme_gallery_window
        button = window.apply_button
    qtbot.wait(20)
    button.clearFocus()
    before = button.grab().toImage()
    geometry = button.geometry()
    _tab_to(window, button, qtbot)
    assert button.property("keyboardFocused") is True
    assert button.grab().toImage() != before
    assert button.geometry() == geometry
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    assert button.property("keyboardFocused") is False
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton, pos=button.rect().bottomRight() + QPoint(10, 10))


def test_custom_menu_row_tracks_keyboard_selection(qtbot):
    from PySide6.QtWidgets import QWidgetAction

    from ui.widgets.menu_widgets import CenteredTextMenu, MenuActionWidget

    menu = CenteredTextMenu()
    qtbot.addWidget(menu)
    menu.addAction("First")
    row = MenuActionWidget("Second", menu)
    action = QWidgetAction(menu)
    action.setDefaultWidget(row)
    menu.addAction(action)
    menu.popup(menu.pos())
    qtbot.wait(20)
    before = row.grab().toImage()
    QTest.keyClick(menu, Qt.Key.Key_Down)
    QTest.keyClick(menu, Qt.Key.Key_Down)
    assert menu.activeAction() is action
    assert row.grab().toImage() != before


@pytest.mark.parametrize("attribute", ["prev_year_btn", "next_year_btn"])
def test_holiday_year_buttons_show_keyboard_focus(qtbot, attribute):
    from ui.windows.holiday_viewer_window import HolidayViewerWindow

    window = HolidayViewerWindow({
        1400: {(1, 1): ["A"]},
        1401: {(1, 1): ["B"]},
        1402: {(1, 1): ["C"]},
    })
    qtbot.addWidget(window)
    window.show()
    window.year_combo.setCurrentIndex(1)
    qtbot.wait(20)
    button = getattr(window, attribute)
    assert button.isEnabled()
    button.clearFocus()
    before = button.grab().toImage()
    _tab_to(window, button, qtbot)
    assert button.property("keyboardFocused") is True
    assert button.grab().toImage() != before


@pytest.mark.parametrize("attribute", ["hero_row", "result_breakdown"])
def test_distance_copy_lines_expose_copy_action(qtbot, attribute):
    from PySide6.QtGui import QAccessible
    from PySide6.QtWidgets import QApplication

    from ui.windows.date_distance_window import DateDistanceWindow

    window = DateDistanceWindow()
    qtbot.addWidget(window)
    window.show()
    window.from_row.year_input.selectAll()
    QTest.keyClicks(window.from_row.year_input, "1400")
    window.to_row.year_input.selectAll()
    QTest.keyClicks(window.to_row.year_input, "1405")
    qtbot.wait(20)
    row = getattr(window, attribute)
    assert row.isVisible()
    _tab_to(window, row, qtbot)
    accessible = QAccessible.queryAccessibleInterface(row)
    assert accessible.role() == QAccessible.Role.Button
    action = accessible.actionInterface()
    assert action is not None and action.pressAction() in action.actionNames()
    assert accessible.text(QAccessible.Text.Name)
    QApplication.clipboard().clear()
    action.doAction(action.pressAction())
    assert QApplication.clipboard().text()
    QTest.mousePress(row, Qt.MouseButton.LeftButton)
    assert row.property("keyboardFocused") is False
    QTest.mouseRelease(row, Qt.MouseButton.LeftButton, pos=row.rect().bottomRight() + QPoint(10, 10))


@pytest.mark.parametrize("theme", ["dark", "catppuccin_latte"])
def test_converter_focus_ring_contrasts_with_its_real_grounds(theme):
    from PySide6.QtGui import QColor

    from config import APP_CONFIG
    from utils.ui_helpers import contrast_ratio, legible_on

    palette = APP_CONFIG._theme_map[theme]
    for ground in ("INPUT_BG_COLOR", "BACKGROUND_COLOR"):
        ink = legible_on(palette["ACCENT_COLOR"], palette[ground])
        assert contrast_ratio(QColor(ink), QColor(palette[ground])) >= 3
