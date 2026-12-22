"""Tests for utils.ui_helpers: rounded-card painting, the frameless drag
mixin (shared by every frameless surface), tray pixmaps, combo fitting and
the shared stylesheet builders."""
import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontInfo, QFontMetrics, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox,
                             QWidget)

from config import APP_CONFIG
from themes import THEMES
from tests.qt_mousing import press, release
from utils.asset_loader import load_fonts
from utils.date_utils import to_persian_digits
from utils.ui_helpers import (COPIED_WASH_ALPHA, ERROR_RED_DARK,
                              ERROR_RED_MIN_CONTRAST, KEYBOARD_FOCUS_PROPERTY,
                              MENU_EDGE_MARGIN, TRAY_GLYPH_TO_ICON_RATIO,
                              DigitsFirstCombo, FittingCombo,
                              FramelessDragMixin, KeyboardFocusRingMixin,
                              FocusRingButton,
                              ReservedRailScrollArea, _error_floor_walk,
                              accent_button_stylesheet, center_combo_items,
                              center_on_screen, clamp_popup_to_work_area,
                              combo_stylesheet, contrast_ratio,
                              copied_pill_ground, create_tray_pixmap,
                              danger_button_stylesheet, error_color,
                              error_line_edit_stylesheet,
                              ensure_popup_fits, fit_combo_width,
                              focus_ring_ink,
                              ghost_button_stylesheet, hover_border_color,
                              keyboard_focus_ring_css, line_edit_stylesheet,
                              mix_colors, nav_button_stylesheet,
                              nudge_popup_inside_work_area,
                              on_accent_text_color, paint_rounded_card,
                              palette_on_accent_text, plain_menu_stylesheet,
                              rgba_string, scrollbar_stylesheet,
                              set_popup_pixel_scroll,
                              window_title_button_stylesheets)


@pytest.fixture
def palette():
    return APP_CONFIG.get_current_palette()


# --- paint_rounded_card -------------------------------------------------------

def test_paint_rounded_card_returns_inset_path(qtbot):
    from PySide6.QtGui import QPainter
    pixmap = QPixmap(60, 40)
    pixmap.fill(Qt.GlobalColor.white)
    painter = QPainter(pixmap)
    path = paint_rounded_card(painter, pixmap.rect(), "#2c2c2c", "#3B3B3B", 8)
    painter.end()
    assert not path.isEmpty()
    # The card is inset by 1px on each side so the border is never clipped.
    # (Qt6 QRectF.right() == left + width.)
    assert path.boundingRect().left() == 1.0
    assert path.boundingRect().top() == 1.0
    assert path.boundingRect().width() == 58.0
    assert path.boundingRect().height() == 38.0


# --- FramelessDragMixin ---------------------------------------------------------

class DragSurface(FramelessDragMixin, QWidget):
    """Minimal mixin host: whole-surface draggable, fully keep-visible clamp."""


def _surface(qtbot) -> DragSurface:
    surface = DragSurface()
    surface.resize(120, 80)
    qtbot.addWidget(surface)
    surface.show()
    surface.move(200, 200)
    return surface


def _pin_screen(monkeypatch, virtual, available):
    """Pin the screen lookup to a known desktop/work area, so the clamp maths is
    assertable (and the taskbar strip is 40px wherever CI runs).

    ``virtualGeometry`` is the whole desktop, taskbar strip included;
    ``availableVirtualGeometry`` is the work area both clamp rules respect.
    """
    from PySide6.QtWidgets import QApplication

    class FakeScreen:
        def virtualGeometry(self):
            return virtual

        def availableVirtualGeometry(self):
            return available

    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: FakeScreen()))


def test_drag_press_ignores_non_left_button(qtbot):
    surface = _surface(qtbot)
    event = press(surface, button=Qt.MouseButton.RightButton)
    assert surface.handle_drag_press(event) is False
    assert surface._drag_position is None


def test_drag_press_starts_drag_on_left_button(qtbot):
    surface = _surface(qtbot)
    event = press(surface, local=(10, 10))
    assert surface.handle_drag_press(event) is True
    assert surface._drag_position is not None
    assert event.isAccepted()


def test_drag_move_without_press_is_ignored(qtbot):
    surface = _surface(qtbot)
    event = press(surface)
    assert surface.handle_drag_move(event) is False


def test_drag_move_shifts_window_by_cursor_delta(qtbot):
    surface = _surface(qtbot)
    start = QPoint(surface.x(), surface.y())
    surface.handle_drag_press(press(surface, local=(10, 10)))
    # Move the cursor 30px right / 20px down from where the press landed.
    press_global = surface.mapToGlobal(QPoint(10, 10))
    target_global = press_global + QPoint(30, 20)
    event = press(surface, local=(10, 10), global_pos=target_global)
    event = type(event)(  # rebuild as a genuine move event
        __import__("PySide6.QtCore", fromlist=["QEvent"]).QEvent.Type.MouseMove,
        QPointF(10, 10), QPointF(target_global),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    assert surface.handle_drag_move(event) is True
    assert QPoint(surface.x(), surface.y()) == start + QPoint(30, 20)


def test_drag_move_clamps_inside_screen(qtbot):
    """The dragged window is clamped to the desktop while it is pushed past the
    edge; on the single-screen offscreen desktop that is the geometry the
    primary screen reports, available area included."""
    from PySide6.QtWidgets import QApplication
    surface = _surface(qtbot)
    surface.handle_drag_press(press(surface, local=(10, 10)))
    geo = QApplication.primaryScreen().availableGeometry()
    # Cursor near the screen's bottom-right, still on screen; the window
    # (120x80) follows it and must be clamped fully inside.
    cursor = QPoint(geo.right() - 5, geo.bottom() - 5)
    event = press(surface, local=(10, 10), global_pos=cursor)
    event = type(event)(
        __import__("PySide6.QtCore", fromlist=["QEvent"]).QEvent.Type.MouseMove,
        QPointF(10, 10), QPointF(cursor),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    surface.handle_drag_move(event)
    assert surface.x() <= geo.right() - surface.width()
    assert surface.y() == geo.bottom() - surface.height()  # keep_visible=None


def test_drag_move_clamps_against_the_whole_desktop(qtbot, monkeypatch):
    """The clamp anchored on the screen under the cursor, so the moment the
    cursor crossed into the next monitor the window teleported to that screen's
    left edge even while the window itself was still mostly on the first one.
    It must span the virtual desktop instead."""
    from PySide6.QtCore import QEvent, QRect

    desktop = QRect(0, 0, 3000, 1000)
    _pin_screen(monkeypatch, desktop, desktop)

    surface = _surface(qtbot)
    surface.handle_drag_press(press(surface, local=(10, 10)))
    # Far to the right of the single real screen: the desktop, not the screen
    # under the cursor, decides where the window may land.
    cursor = QPoint(5000, 500)
    event = type(press(surface, local=(10, 10), global_pos=cursor))(
        QEvent.Type.MouseMove, QPointF(10, 10), QPointF(cursor),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    surface.handle_drag_move(event)

    assert surface.x() == 2999 - surface.width()  # desktop right() is inclusive


def test_drag_move_keeps_a_dialog_above_the_taskbar(qtbot, monkeypatch):
    """``virtualGeometry`` includes the taskbar strip, so a dialog clamped
    "fully on screen" could still come to rest with its bottom buttons behind
    the taskbar. The work area is where fully visible has to stop."""
    from PySide6.QtCore import QEvent, QRect

    # A 1000x800 desktop with a 40px taskbar along its bottom edge.
    _pin_screen(monkeypatch, QRect(0, 0, 1000, 800), QRect(0, 0, 1000, 760))

    surface = _surface(qtbot)          # drag_bottom_keep_visible is None
    surface.handle_drag_press(press(surface, local=(10, 10)))
    cursor = QPoint(500, 9999)
    event = type(press(surface, local=(10, 10), global_pos=cursor))(
        QEvent.Type.MouseMove, QPointF(10, 10), QPointF(cursor),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    surface.handle_drag_move(event)

    assert surface.y() == 759 - surface.height()  # the work area's bottom, not 799


def test_drag_move_stops_a_tool_window_above_the_taskbar(qtbot, monkeypatch):
    """The tool windows may hang over the taskbar - their body may cover the
    strip - but the top 50px must stay reachable ABOVE the work area's bottom
    edge: a top resting behind the taskbar is unrecoverable."""
    from PySide6.QtCore import QEvent, QRect

    class ToolWindow(DragSurface):
        drag_bottom_keep_visible = 50

    _pin_screen(monkeypatch, QRect(0, 0, 1000, 800), QRect(0, 0, 1000, 760))

    surface = ToolWindow()
    qtbot.addWidget(surface)
    surface.resize(300, 400)
    surface.show()
    surface.move(200, 200)
    surface.handle_drag_press(press(surface, local=(10, 10)))
    cursor = QPoint(500, 9999)
    event = type(press(surface, local=(10, 10), global_pos=cursor))(
        QEvent.Type.MouseMove, QPointF(10, 10), QPointF(cursor),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    surface.handle_drag_move(event)

    assert surface.y() == 759 - 50, "above the work area's bottom, not the desktop's"


def test_drag_release_ends_drag(qtbot):
    surface = _surface(qtbot)
    surface.handle_drag_press(press(surface))
    assert surface.handle_drag_release(release(surface)) is True
    assert surface._drag_position is None
    assert surface.handle_drag_move(press(surface)) is False  # no longer dragging


def test_drag_strip_height_restricted_to_top_band(qtbot):
    class StripWindow(DragSurface):
        drag_strip_height = 40

    surface = StripWindow()
    qtbot.addWidget(surface)
    surface.resize(200, 300)
    surface.show()
    # Press below the 40px strip: not a drag.
    below = press(surface, local=(100, 60))
    assert surface.handle_drag_press(below) is False
    # Press inside the strip: drag starts.
    inside = press(surface, local=(100, 20))
    assert surface.handle_drag_press(inside) is True


def test_base_window_keep_visible_clamp_holds_top_visible(qtbot):
    """The tool-window rule: only the top 50px must stay on screen."""
    from PySide6.QtCore import QEvent
    from ui.windows.base_window import BaseFramelessWindow

    window = BaseFramelessWindow()
    qtbot.addWidget(window)
    window.resize(300, 400)
    window.show()
    window.move(200, 200)
    geo = window.screen().availableGeometry()
    window.handle_drag_press(press(window, local=(10, 10)))
    # Cursor stays on screen near the bottom edge; the 400px-tall window
    # chasing it is clamped so its top 50px remain visible.
    cursor = QPoint(geo.center().x(), geo.bottom() - 2)
    event = press(window, local=(10, 10), global_pos=cursor)
    event = type(event)(
        QEvent.Type.MouseMove, QPointF(10, 10), QPointF(cursor),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    window.handle_drag_move(event)
    # y_max = geo.bottom() - keep_visible(50): the top 50px stay visible.
    assert window.y() == geo.bottom() - 50


# --- create_tray_pixmap ---------------------------------------------------------

def test_create_tray_pixmap_draws_day_text():
    pixmap = create_tray_pixmap("۱۴", "#FFFFFF")
    assert not pixmap.isNull()
    assert pixmap.width() in (36, 38)  # DPI-dependent icon size
    image = pixmap.toImage()
    painted = 0
    for x in range(0, image.width(), 2):
        for y in range(0, image.height(), 2):
            if (image.pixel(x, y) >> 24) & 0xFF > 0:  # QRgb alpha byte
                painted += 1
    assert painted > 0, "the day number must be painted onto the pixmap"


def _paint_day(day_str, icon, em):
    pixmap = QPixmap(icon, icon)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor("#FFFFFF"))
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(em)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, day_str)
    painter.end()
    return pixmap


def _tray_intended_ink_width(day_str, icon, em):
    """Ink width the day would need, measured 4x wide so nothing can clip."""
    pm = _paint_day(day_str, icon * 4, round(em * 4))
    image = pm.toImage()
    lo, hi = icon * 4, -1
    for y in range(image.height()):
        for x in range(image.width()):
            if (image.pixel(x, y) >> 24) & 0xFF > 60:  # QRgb alpha byte
                lo = min(lo, x)
                hi = max(hi, x)
    return (hi - lo + 1) / 4 if hi >= 0 else 0


def test_create_tray_pixmap_two_digit_days_stay_within_the_canvas(qapp):
    """Single-digit days keep the original design em while wide pairs fit."""
    load_fonts()
    if QFontInfo(QFont(APP_CONFIG.FONT_FAMILY)).family() != APP_CONFIG.FONT_FAMILY:
        pytest.skip("the bundled font is not available on this Qt platform")
    for icon in (38, 36):
        em = round(icon * TRAY_GLYPH_TO_ICON_RATIO)
        for day in range(1, 32):
            intended = _tray_intended_ink_width(to_persian_digits(day), icon, em)
            assert intended <= icon + 0.6, (
                f"em {em} on a {icon}px canvas needs {intended:.2f}px for day {day}")
    production = create_tray_pixmap("۳", "#FFFFFF").toImage()
    replica = _paint_day("۳", production.width(),
                         round(production.width() * TRAY_GLYPH_TO_ICON_RATIO))
    assert production == replica.toImage()


@pytest.mark.parametrize("dpi", [96, 120])
def test_tray_day_ink_keeps_a_clear_column_on_each_side(qapp, monkeypatch, dpi):
    load_fonts()
    class Screen:
        def logicalDotsPerInch(self):
            return dpi

    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(Screen))
    for day in range(1, 32):
        image = create_tray_pixmap(to_persian_digits(day), "#FFFFFF").toImage()
        for y in range(image.height()):
            assert image.pixelColor(0, y).alpha() == 0, (day, y, "left")
            assert image.pixelColor(image.width() - 1, y).alpha() == 0, (day, y, "right")



# --- combo helpers ---------------------------------------------------------------

def test_center_combo_items_sets_alignment_role():
    combo = QComboBox()
    for item in ("a", "b", "c"):
        combo.addItem(item)
    center_combo_items(combo)
    role = Qt.ItemDataRole.TextAlignmentRole
    expected = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
    for i in range(combo.count()):
        assert int(combo.itemData(i, role)) == expected


def test_center_combo_items_empty_combo_is_noop():
    combo = QComboBox()
    center_combo_items(combo)  # must not raise


def test_set_popup_pixel_scroll_pins_pixel_mode():
    combo = QComboBox()
    combo.addItems(["a", "b", "c"])
    set_popup_pixel_scroll(combo)
    assert combo.view().verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel


def test_digits_first_combo_pins_popup_to_rtl():
    combo = DigitsFirstCombo()
    combo.addItem("۰۶ - شهریور")
    combo.showPopup()
    assert combo.view().layoutDirection() == Qt.LayoutDirection.RightToLeft
    combo.hidePopup()


def test_digits_first_combo_paints_offscreen(qtbot):
    combo = DigitsFirstCombo()
    combo.addItem("۰۶ - شهریور")
    qtbot.addWidget(combo)
    combo.resize(120, 30)
    pixmap = combo.grab()
    assert not pixmap.isNull()


def test_fit_combo_width_enforces_widest_item():
    combo = QComboBox()
    items = ["۱۲۳۴", "کلمه‌ی-بلند-برای-سنجش", "x"]
    for item in items:
        combo.addItem(item)
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(14)
    metrics = QFontMetrics(font)
    widest = max(metrics.horizontalAdvance(t) for t in items)
    fit_combo_width(combo, font_size=14)
    assert combo.minimumWidth() == int(widest * 1.12) + 46
    assert combo.view().minimumWidth() == combo.minimumWidth()


def test_fit_combo_width_empty_combo_untouched():
    combo = QComboBox()
    fit_combo_width(combo)
    assert combo.minimumWidth() == 0  # default untouched


def test_ensure_popup_fits_widens_view_past_widest_row():
    """The show-time fit raises the popup view's minimum to at least the
    widest item's measured hint, so the viewport can never clip a row - the
    guarantee the static fit_combo_width cannot make on a wider raster."""
    combo = QComboBox()
    combo.addItems(["a", "b", "کلمه‌ی-بلند-برای-سنجش"])
    content = combo.view().sizeHintForColumn(0)
    assert content > 0
    assert combo.view().minimumWidth() < content
    ensure_popup_fits(combo)
    assert combo.view().minimumWidth() >= content


def test_ensure_popup_fits_never_narrows_or_churns():
    combo = QComboBox()
    combo.addItems(["x", "y"])
    ensure_popup_fits(combo)
    first = combo.view().minimumWidth()
    ensure_popup_fits(combo)
    assert combo.view().minimumWidth() == first


def test_ensure_popup_fits_empty_combo_is_noop():
    combo = QComboBox()
    ensure_popup_fits(combo)
    assert combo.view().minimumWidth() == 0  # no items, no measurement


def test_fitting_combo_runs_the_fit_at_show():
    combo = FittingCombo()
    combo.addItem("۳۰ روز قبل")
    combo.showPopup()
    assert combo.view().minimumWidth() > 0
    combo.hidePopup()


def test_digits_first_combo_fits_its_popup_at_show():
    combo = DigitsFirstCombo()
    combo.addItem("۰۶ - شهریور")
    combo.showPopup()
    assert combo.view().minimumWidth() > 0
    combo.hidePopup()


# --- stylesheet builders ----------------------------------------------------------

def test_accent_button_stylesheet_states(palette):
    style = accent_button_stylesheet(palette, font_size=16)
    base = QColor(palette["ACCENT_COLOR"])
    assert base.name() in style
    assert base.lighter(110).name() in style   # hover
    assert base.darker(120).name() in style    # pressed
    assert "QPushButton:disabled" in style
    assert "font-size: 16px" in style
    assert APP_CONFIG.FONT_FAMILY in style


# --- the keyboard-only focus ring ---------------------------------------------------

def test_keyboard_focus_ring_css_gates_the_focus_clause(palette):
    """The ring clause matches only when the widget's focus-reason property
    says keyboard, and swaps a 1px base border's color (no geometry). With
    no ink given it resolves through ``focus_ring_ink`` against the window
    background."""
    css = keyboard_focus_ring_css("QLineEdit", palette)
    assert css.startswith(f'QLineEdit[{KEYBOARD_FOCUS_PROPERTY}="true"]:focus {{ border-color: ')
    ink = css.split("border-color:", 1)[1].split(";", 1)[0].strip()
    assert ink == focus_ring_ink(palette["BACKGROUND_COLOR"],
                                 palette["BACKGROUND_COLOR"])
    assert contrast_ratio(QColor(ink), QColor(palette["BACKGROUND_COLOR"])) >= 4.5


def test_keyboard_focus_ring_mixin_verdict(qtbot):
    """Only Tab, Backtab and shortcut reasons arm the ring; a mouse click,
    a window activation and a programmatic ``setFocus()`` do not. The
    verdict is mirrored into the dynamic property the QSS clauses read."""
    from PySide6.QtWidgets import QPushButton

    class RingButton(KeyboardFocusRingMixin, QPushButton):
        pass

    button = RingButton("x")
    qtbot.addWidget(button)
    button.show()
    QApplication.processEvents()
    button.clearFocus()
    QApplication.processEvents()
    assert button._keyboard_focused is False
    for reason, expected in ((Qt.FocusReason.TabFocusReason, True),
                             (Qt.FocusReason.BacktabFocusReason, True),
                             (Qt.FocusReason.ShortcutFocusReason, True),
                             (Qt.FocusReason.MouseFocusReason, False),
                             (Qt.FocusReason.OtherFocusReason, False),
                             (Qt.FocusReason.ActiveWindowFocusReason, False)):
        button.clearFocus()
        QApplication.processEvents()
        button.setFocus(reason)
        QApplication.processEvents()
        assert button._keyboard_focused is expected, reason
        assert bool(button.property(KEYBOARD_FOCUS_PROPERTY)) is expected


def test_a_mouse_press_clears_the_keyboard_ring(qtbot):
    """S3: the ring is decided by how focus arrived, but a press that lands
    on a control which ALREADY holds keyboard focus never re-enters
    ``focusInEvent`` - the stale verdict kept the accent border painted over
    a control the pointer is now driving. A real Tab press arms the ring and
    a real click on the same control clears it."""
    from PySide6.QtWidgets import QPushButton

    class RingButton(KeyboardFocusRingMixin, QPushButton):
        pass

    host = QWidget()
    qtbot.addWidget(host)
    first = RingButton("a", host)
    second = RingButton("b", host)
    first.setGeometry(0, 0, 50, 30)
    second.setGeometry(60, 0, 50, 30)
    for button in (first, second):
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    host.resize(120, 40)
    host.show()
    QApplication.processEvents()
    first.setFocus(Qt.FocusReason.OtherFocusReason)
    QApplication.processEvents()
    # The real Tab walk arms the ring on the second button.
    QTest.keyClick(first, Qt.Key.Key_Tab)
    QApplication.processEvents()
    assert second.hasFocus()
    assert second._keyboard_focused is True
    assert bool(second.property(KEYBOARD_FOCUS_PROPERTY)) is True
    # The press that lands on the control already holding focus is the
    # stale case: no focus-in runs, so the press itself must clear it.
    QTest.mouseClick(second, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert second.hasFocus()
    assert second._keyboard_focused is False
    assert bool(second.property(KEYBOARD_FOCUS_PROPERTY)) is False


def test_accent_button_stylesheet_carries_the_keyboard_only_ring(palette):
    """Filled buttons reserve a visible two-pixel keyboard-only ring."""
    style = accent_button_stylesheet(palette)
    assert "border: 2px solid transparent;" in style
    assert 'QPushButton[keyboardFocused="true"]:focus' in style
    ring_line = style.split("QPushButton[", 1)[1]
    ink = ring_line.split("border-color:", 1)[1].split(";", 1)[0].strip()
    assert contrast_ratio(QColor(ink), QColor(palette["BACKGROUND_COLOR"])) >= 4.5


def test_accent_button_focus_ring_contrasts_across_themes():
    for theme, palette in THEMES.items():
        style = accent_button_stylesheet(palette)
        ring = style.split('QPushButton[keyboardFocused="true"]:focus', 1)[1]
        ink = ring.split("border-color:", 1)[1].split(";", 1)[0].strip()
        assert contrast_ratio(QColor(ink), QColor(palette["BACKGROUND_COLOR"])) >= 4.5, theme


def test_danger_button_stylesheet_carries_the_keyboard_only_ring(palette):
    style = danger_button_stylesheet(palette)
    assert "border: 1px solid transparent;" in style
    assert 'QPushButton[keyboardFocused="true"]:focus' in style


def _ring_ink_from(sheet: str) -> str:
    """The ink a stylesheet gives a keyboard-focused control."""
    clause = sheet.split(f'{KEYBOARD_FOCUS_PROPERTY}="true"]:focus', 1)[1]
    return clause.split("border-color:", 1)[1].split(";", 1)[0].strip()


def _resting_fill_from(sheet: str) -> str:
    """The fill of a sheet's first (resting) rule, or ``"transparent"``."""
    rule = sheet.split("{", 1)[1]
    return rule.split("background-color:", 1)[1].split(";", 1)[0].strip()


def test_every_shared_ring_clears_the_ground_it_sits_on_in_every_theme(monkeypatch):
    """One resolver, one floor: every keyboard ring the shared builders paint
    must clear 4.5:1 against the ground beside it. The Cyberpunk today pill
    was invisible because its ring was the label ink on its own accent fill;
    the sweep walks all 73 themes through every ringed builder so a new theme
    (or a builder that forgets its ground) fails here instead of on screen.

    The fill floor is conditional by design: where fill and ground sit at
    opposite extremes no single ink clears both, and the ground wins."""
    from ui.widgets.reminder_card import undo_button_stylesheet
    from ui.widgets.reminder_controls import _chip_stylesheet

    failures = []
    for theme, _, palette in APP_CONFIG.theme_catalog():
        ground = palette["BACKGROUND_COLOR"]
        monkeypatch.setattr(type(APP_CONFIG), "current_palette", palette)
        sheets = {
            "accent": accent_button_stylesheet(palette),
            "danger": danger_button_stylesheet(palette),
            "ghost": ghost_button_stylesheet(palette),
            "today": nav_button_stylesheet(
                palette, palette["ACCENT_COLOR"], is_today_button=True),
            "arrow": nav_button_stylesheet(palette, "transparent"),
            "close": window_title_button_stylesheets(palette)[0],
            "minimize": window_title_button_stylesheets(palette)[1],
            "chip": _chip_stylesheet(),
            "undo": undo_button_stylesheet(palette),
        }
        for name, sheet in sheets.items():
            ink = QColor(_ring_ink_from(sheet))
            fill = QColor(_resting_fill_from(sheet))
            if contrast_ratio(ink, QColor(ground)) < 4.5:
                failures.append((theme, name, "ground", ink.name(), ground))
            achievable = [(candidate, contrast_ratio(QColor(candidate), QColor(ground)),
                           contrast_ratio(QColor(candidate), fill))
                          for candidate in ("#000000", "#ffffff")]
            if any(g >= 4.5 and f >= 1.5 for _, g, f in achievable):
                if contrast_ratio(ink, fill) < 1.5:
                    failures.append((theme, name, "fill", ink.name(), fill.name()))
    assert not failures, failures


def test_calendar_switch_rings_clear_their_own_ground_in_every_theme(qtbot, monkeypatch):
    """The switch's two segments ring on two different fills - the unchecked
    one sits on the switch's own input fill, the checked one on the accent -
    and both must clear the floor against that switch ground."""
    from ui.widgets.calendar_switch import CalendarSwitch

    switch = CalendarSwitch()
    qtbot.addWidget(switch)
    failures = []
    for theme, _, palette in APP_CONFIG.theme_catalog():
        monkeypatch.setattr(type(APP_CONFIG), "current_palette", palette)
        switch.update_styles()
        sheet = switch.styleSheet()
        assert f'QPushButton[{KEYBOARD_FOCUS_PROPERTY}="true"]:focus {{' in sheet, theme
        assert (f'QPushButton[{KEYBOARD_FOCUS_PROPERTY}="true"]:focus:checked {{'
                in sheet), theme
        clauses = sheet.split(f'{KEYBOARD_FOCUS_PROPERTY}="true"]:focus')[1:]
        assert len(clauses) == 2, (theme, clauses)
        ground = QColor(palette["INPUT_BG_COLOR"])
        for index, clause in enumerate(clauses):
            ink = QColor(clause.split("border-color:", 1)[1].split(";", 1)[0].strip())
            if contrast_ratio(ink, ground) < 4.5:
                failures.append((theme, index, ink.name()))
    assert not failures, failures


@pytest.mark.parametrize("theme", ["cyberpunk_2077", "catppuccin_latte",
                                   "graphite", "solarized_light"])
def test_a_painted_ring_is_visible_against_the_window_it_sits_on(qtbot, theme):
    """The pixel the eye actually sees: the stylesheet's ring column at the
    control's top edge, grabbed from a real render. Both controls are the
    audit's worst cases - a filled pill whose ink used to match its own fill,
    and a danger button whited out against its red."""
    palette = THEMES[theme]
    ground = palette["BACKGROUND_COLOR"]
    for name, sheet in (
            ("today", nav_button_stylesheet(
                palette, palette["ACCENT_COLOR"], is_today_button=True)),
            ("danger", danger_button_stylesheet(palette))):
        window = QWidget()
        qtbot.addWidget(window)
        window.resize(200, 90)
        window.setStyleSheet(f"background-color: {ground};")
        button = FocusRingButton("x", window)
        button.setGeometry(20, 20, 160, 48)
        button.setStyleSheet(sheet)
        window.show()
        QApplication.setActiveWindow(window)
        button.clearFocus()
        button.setFocus(Qt.FocusReason.TabFocusReason)
        qtbot.waitUntil(button.hasFocus)
        image = button.grab().toImage()
        ink = image.pixelColor(image.width() // 2, 0)
        assert contrast_ratio(ink, QColor(ground)) >= 4.5, (
            theme, name, ink.name(), ground)


def _accent_button_hover_rule(palette, accent: str) -> tuple:
    """The stylesheet's :hover line for ``accent`` over a real palette, and
    the hover fill the recipe derives for it."""
    base = QColor(accent)
    hover = base.lighter(110)
    style = accent_button_stylesheet(dict(palette, ACCENT_COLOR=accent))
    line = next(rule for rule in style.split("}}")
                if "QPushButton:hover" in rule)
    return line + "}}", hover.name()


def test_accent_hover_label_resolves_on_the_hover_fill(palette):
    """A dark accent whose lighter hover fill can no longer carry the resting
    white label does not keep it: the hover ground re-solves its label
    through the same on-accent solver, so a midtone never drops under the
    floor the moment the fill is hovered."""
    # A mid gray is the flip band: white clears 2.4:1 on the resting fill,
    # and lighter(110) pushes the fill just bright enough to lose it.
    line, hover = _accent_button_hover_rule(palette, "#A0A0A0")
    resting = on_accent_text_color("#A0A0A0")
    assert resting == "#ffffff", "the premise: white holds at rest"
    assert on_accent_text_color(hover) != resting, (
        "the premise: the lighter hover fill loses white")
    assert f"background-color: {hover}; color: {on_accent_text_color(hover)}; }}" in line


def test_accent_hover_label_keeps_white_when_hover_still_carries_it(palette):
    """A strong dark accent's hover fill still clears the floor for white, so
    the label the resting solve chose (white) is exactly what hover keeps."""
    accent = APP_CONFIG.DARK_PALETTE["ACCENT_COLOR"]
    line, hover = _accent_button_hover_rule(palette, accent)
    resting = on_accent_text_color(accent)
    assert on_accent_text_color(hover) == resting
    assert f"color: {resting}; }}" in line


def test_ghost_button_stylesheet_outline_with_accent_hover(palette):
    style = ghost_button_stylesheet(palette)
    assert "background-color: transparent" in style
    assert palette["CALENDAR_BORDER_COLOR"] in style
    assert palette["ACCENT_COLOR"] in style


def test_danger_button_stylesheet_uses_holiday_color(palette):
    style = danger_button_stylesheet(palette)
    base = QColor(palette["HOLIDAY_COLOR"])
    assert base.darker(120).name() in style  # base fill
    assert base.darker(110).name() in style  # hover


def test_scrollbar_stylesheet_shape_and_hover(palette):
    style = scrollbar_stylesheet(palette)
    assert "QScrollBar:vertical" in style
    assert "width: 10px" in style
    assert "min-height: 24px" in style
    assert palette["ACCENT_COLOR"] in style  # hover/press accent
    assert "add-line" in style  # arrow buttons removed


def test_scrollbar_stylesheet_bottom_margin_is_caller_driven(palette):
    """The shared rules default to a full track; a caller with a content pad
    passes the pad in and both bottoms shorten together."""
    from utils.ui_helpers import global_scrollbar_stylesheet
    assert "margin: 0px 0px 0px 0px" in global_scrollbar_stylesheet(palette)
    assert "margin: 0px 0px 10px 0px" in scrollbar_stylesheet(palette, bottom_margin=10)


def test_line_edit_stylesheet_variants(palette):
    plain = line_edit_stylesheet(palette)
    assert "QLineEdit:hover" in plain
    assert "QLineEdit:disabled" in plain
    assert "text-align: center" not in plain
    centered = line_edit_stylesheet(palette, center_text=True, placeholder_color="#808080")
    assert "text-align: center" in centered
    # A `QLineEdit::placeholder { color: ... }` block never matches in a Qt
    # style sheet; the property the parser honours is `placeholder-text-color`.
    assert "QLineEdit { placeholder-text-color: #808080; }" in centered


def test_line_edit_placeholder_rule_actually_recolors_the_glyphs(qtbot, palette):
    """The rule must reach the widget, not just the string: after polish the
    PlaceholderText palette role carries the requested color."""
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QLineEdit

    widget = QLineEdit()
    widget.setPlaceholderText("سال")
    qtbot.addWidget(widget)
    widget.setStyleSheet(line_edit_stylesheet(palette, placeholder_color="#123456"))
    widget.ensurePolished()
    color = widget.palette().color(QPalette.ColorRole.PlaceholderText)
    assert color.name().upper() == "#123456"


def test_error_line_edit_stylesheet_extends_plain_with_red(palette):
    """The error sheet is the plain sheet extended, overriding the border
    with the shared error red (never the palette's holiday colour) that
    survives hover and focus."""
    plain = line_edit_stylesheet(palette)
    error = error_line_edit_stylesheet(palette)
    assert plain in error  # appended over the shared style
    # The red override is the shared error voice from error_color, not the
    # palette's holiday colour.
    assert error_color(palette) in error
    assert "QLineEdit:hover, QLineEdit:focus" in error  # stays red on hover/focus


def test_error_color_floors_on_each_polarity():
    """One voice per background polarity, always clearing the tuned floor."""
    for key in ("dark", "catppuccin_latte"):
        pal = THEMES[key]
        red = error_color(pal)
        ratio = contrast_ratio(QColor(red), QColor(pal["INPUT_BG_COLOR"]))
        assert ratio >= ERROR_RED_MIN_CONTRAST, key


def test_error_color_mixes_only_when_the_floor_needs_it():
    """Firm on the darkest grounds, softened only on grounds the raw base
    cannot clear - never a blanket lightening."""
    assert error_color(THEMES["github_dark"]) == "#e5484d"  # already clears raw
    # stock dark sits just under the floor, so a mix must have happened
    assert error_color(THEMES["dark"]) != "#e5484d"


def test_error_color_meets_the_floor_on_every_theme():
    """The floor is a real guarantee across the shipped catalogue, not a
    dark-theme-only property: every pack's input fill gets an error red
    that clears it - and the two-direction fallback must not change a
    real theme's answer, since every shipped ground sits far from the
    polarity boundary (low-40s to 0.15 dark, 0.76+ light)."""
    for name, pal in THEMES.items():
        ratio = contrast_ratio(QColor(error_color(pal)),
                               QColor(pal["INPUT_BG_COLOR"]))
        assert ratio >= ERROR_RED_MIN_CONTRAST, name


def test_error_color_probes_the_opposite_polarity_when_the_walk_stalls():
    """A mid-tone fill classifies dark, but its toward-white walk ends far
    under the floor - the answer used to undershoot silently there. The
    opposite polarity gets one fallback walk, which clears the floor on
    this ground, so the fallback result is what comes back."""
    palette = {"INPUT_BG_COLOR": "#B4B4B4"}  # luminance ~0.46, so classified dark
    ground = QColor("#B4B4B4")
    stalled = _error_floor_walk(QColor(ERROR_RED_DARK), QColor("#ffffff"), ground)
    assert contrast_ratio(stalled, ground) < ERROR_RED_MIN_CONTRAST  # stall proven
    red = error_color(palette)
    assert QColor(red) != stalled  # the fallback walk took over
    assert contrast_ratio(QColor(red), ground) >= ERROR_RED_MIN_CONTRAST


def test_error_color_distinct_from_pure_red_and_holiday():
    """Neither #ff0000 nor the holiday colour: pastel-holiday packs still
    present a red error, and the pure red never rides a border verbatim."""
    pal = THEMES["dark"]
    red = error_color(pal).upper()
    assert red != "#FF0000"
    assert red != pal["HOLIDAY_COLOR"].upper()


def test_window_title_button_stylesheets_pair(palette):
    close_style, minimize_style = window_title_button_stylesheets(palette)
    assert "#E81123" in close_style  # Windows-red close hover
    assert palette["HOVER_BG"] in minimize_style
    assert "border-radius: 8px" in close_style and "border-radius: 8px" in minimize_style


def test_combo_stylesheet_dropdown_variants(palette):
    zeroed = combo_stylesheet(palette)
    assert "drop-down" in zeroed
    assert "border: 0px; width: 0px; height: 0px;" in zeroed
    custom = combo_stylesheet(palette, dropdown_bg="#123456",
                              dropdown_border_key="MENU_BORDER_COLOR",
                              zero_drop_down=False, center_text=True)
    assert "#123456" in custom
    assert palette["MENU_BORDER_COLOR"] in custom
    assert "text-align: center" in custom
    # The popup scrollbar shares the round-pill rules with its own selector.
    assert "QAbstractItemView::verticalScrollBar" in custom


def test_combo_popup_selected_row_uses_the_on_accent_text(palette):
    """(Bug 4) The popup's selected row sits ON the accent fill, so its label
    polarity is the shared on-accent rule - hardcoded white turned unreadable
    on bright accents."""
    on_accent = palette_on_accent_text(palette)
    sheet = combo_stylesheet(palette)
    # Both the base :selected rule and its :hover twin carry it.
    selected_rule = ("QAbstractItemView::item:selected { background-color: "
                     f"{palette['ACCENT_COLOR']}; color: {on_accent};"
                     " border-radius: 4px; }")
    assert selected_rule in sheet
    hover_rule = ("QAbstractItemView::item:selected:hover {background-color: "
                  f"{palette['ACCENT_COLOR']}; color: {on_accent}; }}")
    assert hover_rule in sheet
    assert "color: white" not in sheet


def test_center_on_screen_centers_on_the_primary_work_area(qtbot):
    """(Bug 2) The tray-owned dialog family has no owner window: centering is
    decided against the primary work area's center, never a parent's."""
    widget = QWidget()
    widget.resize(100, 40)
    widget.move(10, 10)  # wherever it was born
    qtbot.addWidget(widget)

    center_on_screen(widget)

    geo = QApplication.primaryScreen().availableGeometry()
    assert widget.x() == geo.center().x() - widget.width() // 2
    assert widget.y() == geo.center().y() - widget.height() // 2


def test_center_on_screen_accepts_a_named_screen(qtbot):
    """The tray-owned surfaces name their screen (the tray's) when the tray
    icon lives on a secondary monitor; centering runs inside that work area."""
    widget = QWidget()
    widget.resize(100, 40)
    qtbot.addWidget(widget)

    class FakeScreen:
        def availableGeometry(self):
            return QRect(2000, 0, 1920, 1040)

    center_on_screen(widget, FakeScreen())

    geo = QRect(2000, 0, 1920, 1040)
    assert widget.x() == geo.center().x() - widget.width() // 2
    assert widget.y() == geo.center().y() - widget.height() // 2


def test_center_on_screen_clamps_inside_a_tiny_work_area(qtbot):
    """A card wider or taller than its work area parks at the edge instead of
    centering half of itself off-screen - the download card's progress bar
    must stay visible even there."""
    widget = QWidget()
    widget.resize(100, 40)
    qtbot.addWidget(widget)

    class FakeScreen:
        def availableGeometry(self):
            return QRect(2000, 0, 50, 30)

    center_on_screen(widget, FakeScreen())

    geo = QRect(2000, 0, 50, 30)
    assert widget.x() == geo.left()
    assert widget.y() == geo.top()


def test_center_on_screen_treats_the_work_area_bounds_as_half_open(qtbot):
    """A card exactly the size of its work area lands flush at (left, top) -
    the outer left/top max clamps it there even on negative-coordinate
    screens, where the half-open right()+1-size inner bound and the raw
    right()-size bound would both drop under left."""
    widget = QWidget()
    widget.resize(340, 120)
    qtbot.addWidget(widget)

    class FakeScreen:
        def availableGeometry(self):
            return QRect(-10, 40, 340, 120)

    center_on_screen(widget, FakeScreen())

    assert widget.x() == -10
    assert widget.y() == 40


# --- mouse-event routing lives on the mixin itself (REF-7) -------------------------


def test_mixin_mouse_press_starts_drag_without_per_host_wrappers(qtbot):
    """REF-7: BaseFramelessWindow / ConfirmDialog / DownloadUpdateDialog used
    to repeat identical mousePressEvent/mouseMoveEvent/mouseReleaseEvent
    wrappers around the handle_drag_* helpers; the routing is now part of the
    mixin, so a plain host gets full drag behaviour with zero extra code."""
    from tests.qt_mousing import press as raw_press
    surface = _surface(qtbot)
    event = raw_press(surface, local=(10, 10))
    surface.mousePressEvent(event)  # inherited from FramelessDragMixin
    assert surface._drag_position is not None
    assert event.isAccepted()


def test_mixin_mouse_release_ends_drag_without_per_host_wrappers(qtbot):
    from tests.qt_mousing import press as raw_press, release
    surface = _surface(qtbot)
    surface.mousePressEvent(raw_press(surface, local=(10, 10)))
    surface.mouseReleaseEvent(release(surface))
    assert surface._drag_position is None


# --- centralized stylesheets (REF-4) -------------------------------------------------


def test_global_scrollbar_stylesheet_uses_shared_rules(palette):
    from utils.ui_helpers import global_scrollbar_stylesheet
    qss = global_scrollbar_stylesheet(palette)
    assert "QScrollBar:vertical" in qss
    assert palette['SCROLLBAR_GROOVE_COLOR'] in qss
    assert palette['SCROLLBAR_HANDLE_COLOR'] in qss
    assert palette['ACCENT_COLOR'] in qss  # hover reaction


def test_controller_global_stylesheet_delegates_to_ui_helpers(palette):
    """The controller must not re-inline scrollbar rules (REF-4)."""
    from core.app_controller import SystemTrayIcon
    from utils.ui_helpers import global_scrollbar_stylesheet
    from config import APP_CONFIG
    assert SystemTrayIcon._build_global_stylesheet() == \
        global_scrollbar_stylesheet(APP_CONFIG.get_current_palette())


# --- ReservedRailScrollArea ------------------------------------------------------

def test_reserved_rail_scroll_area_keeps_the_rail_reserved_and_quiet(qtbot, palette):
    """The rail column stays reserved across the scrollability threshold (the
    viewport can never reflow by its width) while the rail's paint follows
    the scrollbar's range: hidden sheet when empty, theme paint when full."""
    area = ReservedRailScrollArea()
    qtbot.addWidget(area)
    area.resize(320, 200)
    area.setWidgetResizable(True)
    content = QWidget()
    content.setMinimumHeight(500)
    area.setWidget(content)
    area.setStyleSheet(scrollbar_stylesheet(palette, bottom_margin=10))
    area.show()
    QApplication.processEvents()
    scrollbar = area.verticalScrollBar()
    assert scrollbar.isVisible()
    assert scrollbar.styleSheet() == ""

    reserved_width = scrollbar.width()
    viewport_width = area.viewport().width()
    assert scrollbar.width() > 0

    # Now the content fits - the rail keeps its column but paints nothing.
    # Sheet presence alone is not the proof: an empty range renders the
    # handle across the whole track, so the override must cover the handle
    # as well (the paint below pins that).
    content.setMinimumHeight(40)
    QApplication.processEvents()
    assert scrollbar.maximum() == 0
    assert scrollbar.styleSheet() == ReservedRailScrollArea._RAIL_HIDDEN_SHEET
    assert scrollbar.width() == reserved_width
    assert area.viewport().width() == viewport_width
    pm = QPixmap(area.size())
    area.render(pm)
    img = pm.toImage()
    rail = img.width() - 5   # the 10px rail's column (offscreen renders LTR)
    hidden = {img.pixelColor(rail, y).name() for y in (40, 120, 190)}
    assert not hidden & {palette['SCROLLBAR_GROOVE_COLOR'],
                         palette['SCROLLBAR_HANDLE_COLOR']}

    # And crossing back re-opens the theme paint (with no redundant restyle
    # churn, covered by the styleSheet-equality guard in the hook).
    content.setMinimumHeight(500)
    QApplication.processEvents()
    assert scrollbar.maximum() > 0
    assert scrollbar.styleSheet() == ""


def test_reserved_rail_scroll_area_starts_hidden_for_a_never_scrollable_list(qtbot):
    """rangeChanged never fires when the range stays (0, 0), so the initial
    hidden sheet is what keeps an always-short list from showing a groove."""
    area = ReservedRailScrollArea()
    qtbot.addWidget(area)
    area.resize(120, 80)
    area.setWidgetResizable(True)
    area.setWidget(QWidget())
    area.show()
    QApplication.processEvents()
    assert area.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn
    assert area.verticalScrollBar().styleSheet() == \
        ReservedRailScrollArea._RAIL_HIDDEN_SHEET


def test_nav_button_stylesheet_variants(palette):
    from utils.ui_helpers import nav_button_stylesheet
    ghost = nav_button_stylesheet(palette, "transparent")
    assert "background-color: transparent" in ghost
    assert palette['HOVER_BG'] in ghost  # hover fill for the arrows
    today = nav_button_stylesheet(palette, palette['ACCENT_COLOR'], is_today_button=True)
    assert palette['ACCENT_COLOR'] in today
    assert ":pressed" in today  # accent pill lightens/darkens

# --- popup work-area clamping ---------------------------------------------------

@pytest.fixture
def work_area(monkeypatch):
    """Pin every screen lookup to a known 1000x800 work area at the origin, so
    the clamping maths is assertable regardless of the CI desktop's size."""
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication

    rect = QRect(0, 0, 1000, 800)

    class FakeScreen:
        def availableGeometry(self):
            return rect

    screen = FakeScreen()
    monkeypatch.setattr(QApplication, "screenAt", staticmethod(lambda pos: screen))
    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: screen))
    return rect


@pytest.fixture
def menu(qtbot):
    from PySide6.QtWidgets import QMenu
    popup = QMenu()
    popup.addAction("a")
    return popup


def _hint(menu):
    return menu.sizeHint().width(), menu.sizeHint().height()


def test_clamp_leaves_a_mid_screen_popup_untouched(work_area, menu):
    """The helper must be a no-op in the common case - a menu opened well
    inside the work area keeps the cursor position Qt asked for."""
    width, height = _hint(menu)
    anchor = QPoint(400, 400)
    assert clamp_popup_to_work_area(menu, anchor) == anchor
    assert anchor.x() + width < 1000 and anchor.y() + height < 800


def test_clamp_pulls_back_from_the_right_edge(work_area, menu):
    """A menu anchored so it would hang off the right wall is moved left far
    enough that a margin of breathing room survives - the whole point being
    that a flush-against-the-edge menu reads as clipped even when it is not."""
    width, height = _hint(menu)
    result = clamp_popup_to_work_area(menu, QPoint(work_area.right() - width + 2, 400))
    assert result.x() + width - 1 == work_area.right() - MENU_EDGE_MARGIN


def test_clamp_pulls_back_from_the_bottom_edge(work_area, menu):
    width, height = _hint(menu)
    result = clamp_popup_to_work_area(menu, QPoint(400, work_area.bottom() - height + 2))
    assert result.y() + height - 1 == work_area.bottom() - MENU_EDGE_MARGIN


def test_clamp_keeps_the_top_left_anchor_against_the_edges(work_area, menu):
    """Only the far edges are clamped: a menu at the very top-left of the
    work area must NOT be shoved away from the cursor by the margin floor."""
    result = clamp_popup_to_work_area(menu, QPoint(0, 0))
    assert result == QPoint(MENU_EDGE_MARGIN, MENU_EDGE_MARGIN)


def test_clamp_defers_to_qt_when_the_popup_is_larger_than_the_screen(work_area, qtbot):
    """A popup bigger than the work area cannot be made to fit, so clamping
    would fight Qt's own centring; the anchor is returned unchanged."""
    from PySide6.QtWidgets import QMenu
    from PySide6.QtCore import QSize
    big = QMenu()
    big.addAction("x")
    big.setFixedSize(QSize(2000, 1200))
    qtbot.addWidget(big)
    anchor = QPoint(10, 10)
    assert clamp_popup_to_work_area(big, anchor) == anchor


def test_clamp_falls_back_to_the_primary_screen_when_the_cursor_is_off_screen(work_area, menu):
    """After an RDP disconnect there may be no screen under the cursor; the
    helper falls back to the primary screen rather than raising."""
    from PySide6.QtWidgets import QApplication
    QApplication.screenAt = staticmethod(lambda pos: None)
    assert isinstance(clamp_popup_to_work_area(menu, QPoint(99999, 99999)), QPoint)


def test_nudge_leaves_an_interior_popup_alone(work_area, qtbot):
    """nudge_popup_inside_work_area is the post-show counterpart of the clamp and
    must not move a menu that is already comfortably inside."""
    from PySide6.QtWidgets import QMenu
    popup = QMenu()
    popup.addAction("a")
    qtbot.addWidget(popup)
    popup.setFixedSize(100, 60)
    popup.show()
    popup.move(300, 300)
    before = popup.pos()
    nudge_popup_inside_work_area(popup)
    assert popup.pos() == before


def test_nudge_pulls_a_flush_popup_off_the_edge(work_area, qtbot):
    """A tray menu shown by Qt lands flush against the work-area edge; the
    nudge must pull it back in by the margin without otherwise relocating it."""
    from PySide6.QtWidgets import QMenu
    popup = QMenu()
    popup.addAction("a")
    qtbot.addWidget(popup)
    popup.setFixedSize(100, 60)
    popup.show()
    popup.move(work_area.right() - 100 + 1, 300)  # flush right
    nudge_popup_inside_work_area(popup)
    assert popup.x() + 100 - 1 == work_area.right() - MENU_EDGE_MARGIN


def test_nudge_keeps_both_edges_inside_a_snug_work_area(work_area, qtbot):
    """When the work area is barely wider than the popup, a full-width margin on
    both edges makes the left/top rules overwrite the right/bottom ones and push
    the popup back out; each axis's margin must shrink to the free space."""
    from PySide6.QtWidgets import QMenu
    popup = QMenu()
    popup.addAction("x")
    popup.setFixedSize(work_area.width() - 3, 60)
    qtbot.addWidget(popup)
    popup.show()
    popup.move(work_area.right() - popup.width() + 1, 300)  # flush right
    nudge_popup_inside_work_area(popup)
    assert popup.x() >= work_area.left()
    assert popup.x() + popup.width() - 1 <= work_area.right()


def test_nudge_is_a_no_op_while_hidden(work_area, qtbot):
    """Called from showEvent, so a hidden popup must return immediately rather
    than moving a window the show is about to place itself."""
    from PySide6.QtWidgets import QMenu
    popup = QMenu()
    popup.addAction("a")
    qtbot.addWidget(popup)
    popup.move(9999, 9999)
    before = popup.pos()
    nudge_popup_inside_work_area(popup)
    assert popup.pos() == before


def test_rgba_string_integer_form_is_the_calendar_default():
    """The calendar's day styles were tuned over the classic 0-255 alpha
    channel; the default keeps emitting it."""
    assert rgba_string("#ff0000", 0.2) == "rgba(255, 0, 0, 51)"


def test_rgba_string_float_form_for_the_viewers_rows():
    """channel_max=1 keeps the CSS 0-1 float notation the holiday viewer's
    rows were tuned with, unchanged in the emitted text."""
    assert rgba_string("#00ff00", 0.14, channel_max=1) == "rgba(0, 255, 0, 0.14)"


def test_copied_pill_ground_blends_the_menu_pill_wash():
    """The one pill colour behind «✓ کپی شد» is the background blended toward
    the accent at the copy menu's own tuned fraction (opacity 36/255), so the
    two surfaces of the confirmation - the floating flash and the calendar's
    morphed copy row - paint the same ground."""
    palette = APP_CONFIG.get_current_palette()
    expected = mix_colors(palette["BACKGROUND_COLOR"], palette["ACCENT_COLOR"],
                          COPIED_WASH_ALPHA / 255)
    assert copied_pill_ground(palette) == expected != palette["BACKGROUND_COLOR"]


def test_hover_border_color_never_hands_back_the_idle_border():
    """The event row's hover border is derived from each pack's own border
    blended toward its text colour, so the hover verdict must read as
    different from the idle border in every registered pack - the
    scrollbar-handle colour it replaced IS the border colour on packs like
    Gruvbox, which merged the hover into the idle state."""
    for key, pack in THEMES.items():
        hover = hover_border_color(pack)
        assert QColor(hover).name() != QColor(pack["CALENDAR_BORDER_COLOR"]).name(), key


def test_plain_menu_stylesheet_emits_the_separator_clause_once(palette):
    """The spacing rows are one clause whatever the flags: a caller passing
    both (or either) gets the 11px no-paint separator exactly once - the
    duplicated clause Qt kept re-parsing was the second silent copy."""
    for dividers, items in ((False, False), (True, False), (False, True),
                            (True, True)):
        sheet = plain_menu_stylesheet(palette, dividers=dividers, items=items)
        expected = 1 if (dividers or items) else 0
        assert sheet.count("QMenu::separator") == expected, (dividers, items)


def test_plain_menu_stylesheet_braces_balance(palette):
    """The items=True sheet is the one Qt refused to parse: a plain (non-f)
    fragment closed its selector with ``}}``, so the sheet carried a stray
    top-level brace. Balanced braces are the parse precondition, and the
    item rule must end on exactly one closing brace."""
    for dividers, items in ((False, False), (True, False), (False, True),
                            (True, True)):
        sheet = plain_menu_stylesheet(palette, dividers=dividers, items=items)
        assert sheet.count("{") == sheet.count("}"), (dividers, items)
        assert "}}" not in sheet, (dividers, items)
