"""
Tray Menu Builder
-----------------

The tray context menu's composition: one builder assembles the menu the
controller shows (row order, separators, the checkbox rows and the
«close, then open» deferral so a tray click can still open nested dialogs).
It sits beside the row widgets in menu_widgets.py, while the state those
rows drive keeps its controller-side owner (the ``_toggle_*`` callbacks).

The builder reaches the controller's own methods - including the private
toggles - by design: it is the composition layer for exactly those
callbacks, the same localized reach the event manager takes on controller
state through ``event_service``.
"""
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidgetAction

from ui.widgets.checkbox import IconCheckboxActionWidget
from ui.widgets.menu_widgets import MenuActionWidget, TrayMenu


def close_menu_then(tray, callback):
    """Close the popup menu, then run callback once it has fully dismissed.
    Windows refuses to show modal dialogs (e.g. native file dialogs) while a
    popup menu is still tracking, so dialogs must be opened after the close."""
    menu = tray.contextMenu()
    if menu:
        menu.close()
    # A child timer, not a static singleShot: the deferral dies with the tray
    # instead of opening a dialog inside some later event loop. The callback
    # is parked on the tray and the slot is that tray's own bound method -
    # the receiver-aware deferral shape (CalendarDayCell._emit_after_menu_close
    # documents the rule).
    tray._menu_deferral_payload = callback
    timer = QTimer(tray)
    timer.setSingleShot(True)
    timer.timeout.connect(tray._run_menu_deferral)
    tray._menu_deferral = timer
    timer.start(50)


def add_menu_action(tray, menu, text, slot):
    action = QWidgetAction(menu)
    widget = MenuActionWidget(text, parent=menu)
    widget.activate_on_release = True
    widget.triggered.connect(slot)
    action.triggered.connect(slot)
    action.setDefaultWidget(widget)
    menu.addAction(action)


def add_theme_gallery_action(tray, menu):
    """The gallery row: opens the theme browser.

    The full theme catalogue is browsable with the live calendar preview
    beside it - the one place a theme is picked now that the old
    system/light/dark cycle row is retired.
    """
    add_menu_action(tray, menu, "تم‌ها",
                    lambda: close_menu_then(tray, tray._open_theme_gallery))


def add_help_action(tray, menu):
    """The manual's tray door: same page as F1, reachable without the keys."""
    add_menu_action(tray, menu, "راهنما",
                    lambda: close_menu_then(tray, tray._open_help))


def add_startup_action(tray, menu):
    if not sys.platform.startswith('win'):
        return
    action = QWidgetAction(menu)
    # The tick is a claim about Windows' Run key, and the write behind it can be
    # refused (a locked-down hive, an access-denied delete): the row re-reads
    # the application setting after the handler ran, so a refusal leaves the
    # tick showing what is actually true.
    widget = IconCheckboxActionWidget("راه اندازی همراه با سیستم", tray.is_open_at_login,
                                      parent=menu,
                                      state_source=lambda: tray.is_open_at_login)
    action.setProperty("keepMenuOpen", True)
    widget.toggled.connect(tray._toggle_open_at_boot)
    action.triggered.connect(widget.toggle)
    action.setDefaultWidget(widget)
    menu.addAction(action)


def add_always_on_top_action(tray, menu):
    action = QWidgetAction(menu)
    widget = IconCheckboxActionWidget("تقویم همیشه در بالا", tray.always_on_top, parent=menu)
    action.setProperty("keepMenuOpen", True)
    widget.toggled.connect(tray._toggle_always_on_top)
    action.triggered.connect(widget.toggle)
    action.setDefaultWidget(widget)
    menu.addAction(action)


def add_reminder_sound_action(tray, menu):
    """The tray toggle for the reminder card's ping.

    The sound itself is Windows' own notification scheme
    (utils/notification_sound.py), so this row is the one off switch. Like
    the other checkbox rows, the widget keeps the menu open on click and
    paints its own new state.
    """
    action = QWidgetAction(menu)
    widget = IconCheckboxActionWidget("صدای یادآوری", tray._reminder_sound_enabled(), parent=menu)
    action.setProperty("keepMenuOpen", True)
    widget.toggled.connect(tray._toggle_reminder_sound)
    action.triggered.connect(widget.toggle)
    action.setDefaultWidget(widget)
    menu.addAction(action)


def add_auto_check_action(tray, menu):
    """The tray toggle for the automatic update check.

    The row sits right above the manual «بررسی بروزرسانی» action it
    complements. Like the other checkbox rows, the widget keeps the menu
    open on click and paints its own new state.
    """
    action = QWidgetAction(menu)
    widget = IconCheckboxActionWidget("بررسی خودکار بروزرسانی", tray._auto_check_enabled(), parent=menu)
    action.setProperty("keepMenuOpen", True)
    widget.toggled.connect(tray._toggle_auto_update_check)
    action.triggered.connect(widget.toggle)
    action.setDefaultWidget(widget)
    menu.addAction(action)


def build_tray_menu(tray):
    """Compose the tray context menu; row order and separators live here.
    The reading order is deliberate - opener rows, then the settings block and
    the update check, then the manual and exit last - and pinned verbatim by
    test_app_controller. The manual sits beside Exit rather than in the opener
    run: the top block is the tools, and a reference door is not one."""
    menu = TrayMenu()
    add_menu_action(tray, menu, "تبدیل تاریخ",
                    lambda: close_menu_then(tray, tray._open_date_converter))
    menu.add_divider()
    add_menu_action(tray, menu, "فاصله دو تاریخ",
                    lambda: close_menu_then(tray, tray._open_date_distance))
    menu.add_divider()
    add_menu_action(tray, menu, "مدیریت رویدادها",
                    lambda: close_menu_then(tray, tray._open_event_manager))
    menu.add_divider()
    add_menu_action(tray, menu, "مشاهده تعطیلات",
                    lambda: close_menu_then(tray, tray._open_holiday_viewer))
    menu.add_divider()
    add_theme_gallery_action(tray, menu)
    menu.add_divider()
    add_startup_action(tray, menu)
    menu.add_divider()
    add_always_on_top_action(tray, menu)
    menu.add_divider()
    add_reminder_sound_action(tray, menu)
    menu.add_divider()
    add_auto_check_action(tray, menu)
    menu.add_divider()
    add_menu_action(tray, menu, "بررسی بروزرسانی",
                    lambda: close_menu_then(tray, lambda: tray._check_for_updates(manual=True)))
    menu.add_divider()
    add_help_action(tray, menu)
    menu.add_divider()
    add_menu_action(tray, menu, "خروج", QApplication.quit)
    return menu
