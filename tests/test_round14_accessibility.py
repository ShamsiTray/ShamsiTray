"""Screen-reader names for the round-14 accessibility surfaces."""
from PySide6.QtWidgets import QWidget
from PySide6.QtGui import QAccessible

from tests.accessible_names import unnamed_controls
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.widgets.download_dialog import DownloadUpdateDialog
from ui.widgets.go_to_date import GoToDateWindow
from ui.widgets.menu_widgets import MenuActionWidget
from ui.windows.converter_window import DateConverterWindow
from ui.windows.calendar_window import PersianCalendarWidget


def test_calendar_dates_are_named_and_update_when_month_changes(qtbot):
    calendar = PersianCalendarWidget({}, {})
    qtbot.addWidget(calendar)
    calendar.show()
    cells = [cell for row in calendar.day_labels for cell in row]
    before = [cell.accessibleName() for cell in cells]
    assert all(before)
    interface = QAccessible.queryAccessibleInterface(cells[0])
    assert interface.text(QAccessible.Text.Name) == before[0]
    calendar.next_month()
    assert all(cell.accessibleName() for cell in cells)
    assert before != [cell.accessibleName() for cell in cells]


def test_custom_menu_row_is_named_by_its_caption(qtbot):
    widget = MenuActionWidget("برو به تاریخ")
    qtbot.addWidget(widget)
    assert widget.accessibleName() == widget.label.text()


def test_go_to_date_fields_are_named(qtbot):
    widget = GoToDateWindow()
    qtbot.addWidget(widget)
    assert widget.month_combo.accessibleName()
    assert widget.year_input.accessibleName()


def test_manager_filters_are_named(tray, qtbot):
    tray._open_event_manager()
    window = tray.event_manager_window
    assert window.search_input.accessibleName()
    assert window.month_combo.accessibleName()
    assert window.type_combo.accessibleName()


def test_title_bar_glyphs_have_names(qtbot):
    window = DateConverterWindow()
    qtbot.addWidget(window)
    assert window.title_bar.exit_button.accessibleName()
    assert window.title_bar.minimize_button.accessibleName()


def test_converter_date_fields_are_named(qtbot):
    window = DateConverterWindow()
    qtbot.addWidget(window)
    assert all(field.accessibleName() for field in
               (window.year_input, window.month_combo, window.day_combo))


def test_download_progress_is_named(qtbot):
    card = DownloadUpdateDialog("1.2.3")
    qtbot.addWidget(card)
    assert card.progress.accessibleName()


def test_confirmation_buttons_have_readable_names(qtbot):
    dialog = ConfirmDialog(None, "پرسش", "پیام")
    qtbot.addWidget(dialog)
    assert all(button.accessibleName() == button.text() for button in dialog.buttons)
    assert dialog.icon_badge.accessibleName()
    assert dialog.icon_badge.accessibleName() != dialog.icon_badge.text()
    assert isinstance(dialog, QWidget)


def test_replaced_notice_refreshes_its_accessible_names(qtbot):
    dialog = ConfirmDialog(None, "قدیمی", "پیام", actions=[("باشه", "accent")])
    qtbot.addWidget(dialog)
    dialog.apply_notice("جدید", "پیام تازه", button_text="بستن")
    assert dialog.icon_badge.accessibleName() == "جدید"
    assert dialog.buttons[0].accessibleName() == "بستن"


def test_accessible_names_do_not_change_date_window_pixels(qtbot):
    for window in (GoToDateWindow(), DateConverterWindow()):
        qtbot.addWidget(window)
        window.show()
        controls = [widget for widget in window.findChildren(QWidget)
                    if widget.accessibleName()]
        saved = [widget.accessibleName() for widget in controls]
        original = window.grab().toImage()
        for widget in controls:
            widget.setAccessibleName("")
        without_names = window.grab().toImage()
        for widget, name in zip(controls, saved):
            widget.setAccessibleName(name)
        assert original == without_names


def test_date_surfaces_have_no_unnamed_interactive_controls(qtbot):
    for window in (GoToDateWindow(), DateConverterWindow()):
        qtbot.addWidget(window)
        window.show()
        # Converter copy-row keyboard semantics belong to R13-39 / F8.
        unnamed = [control for control in unnamed_controls(window)
                   if control.objectName() != "CopyRow"]
        assert not unnamed


def test_manager_and_cards_have_no_unnamed_controls(tray, qtbot):
    tray._open_event_manager()
    manager = tray.event_manager_window
    for window in (manager, GoToDateWindow(), DownloadUpdateDialog("1.2.3"),
                   ConfirmDialog(None, "پرسش", "پیام")):
        if window is not manager:
            qtbot.addWidget(window)
            window.show()
        # The reminder lead stepper is outside the named F5 findings.
        unnamed = [control for control in unnamed_controls(window)
                   if type(control).__name__ != "_ValueEdit"]
        assert not unnamed
