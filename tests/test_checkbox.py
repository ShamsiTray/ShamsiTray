"""Tests for ui.widgets.checkbox: the FontAwesome custom checkboxes used in
the tray menu and the event editor."""
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QKeyEvent, QPainter,
                           QPixmap)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QWidget

import pytest

from config import APP_CONFIG
from tests.qt_mousing import press, release
from ui.widgets.checkbox import CustomCheckbox, IconCheckboxActionWidget
from utils.ui_helpers import contrast_ratio


def _ink_columns(label) -> list:
    """The glyph's ink columns inside a label, left to right.

    A label paints its own transparent background, so what survives a grab
    is the glyph - the box's real ink, not the slot it was given."""
    image = label.grab().toImage()
    columns = []
    for x in range(image.width()):
        for y in range(image.height()):
            color = image.pixelColor(x, y)
            if color.alpha() > 0 and color.value() > 90:
                columns.append(x)
                break
    return columns


class _Host(QWidget):
    """A box inside a real row: the widget inherits its direction (the wide
    editor is RTL, the app's LTR default is the other case)."""

    def __init__(self, text: str = "فعال",
                 direction=Qt.LayoutDirection.RightToLeft):
        super().__init__()
        self.setLayoutDirection(direction)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.box = CustomCheckbox(text)
        layout.addWidget(self.box)
        layout.addStretch()

    def show_and_settle(self):
        self.resize(240, 30)
        self.show()
        for _ in range(4):
            QApplication.processEvents()


def _left_press(widget):
    return press(widget)


def test_custom_checkbox_initial_state(qtbot):
    box = CustomCheckbox("label text", is_checked=False)
    qtbot.addWidget(box)
    assert not box.isChecked()
    box2 = CustomCheckbox("checked", is_checked=True)
    qtbot.addWidget(box2)
    assert box2.isChecked()


@pytest.mark.parametrize("kind", [CustomCheckbox, IconCheckboxActionWidget])
def test_checkbox_glyph_slot_fits_larger_point_font(qtbot, kind):
    box = kind("گزینه", False)
    qtbot.addWidget(box)
    font = QFont(box.icon_label.font())
    font.setPointSize(30)
    box.icon_label.setFont(font)
    box.update_visuals()
    box.show()
    for _ in range(2):
        assert box.icon_label.width() >= box.icon_label.fontMetrics().horizontalAdvance(
            box.icon_label.text()) + 2
        QTest.mouseClick(box, Qt.MouseButton.LeftButton)


@pytest.mark.parametrize("kind", [CustomCheckbox, IconCheckboxActionWidget])
def test_checkbox_glyph_slot_fits_its_configured_font(qtbot, kind):
    box = kind("گزینه", False)
    qtbot.addWidget(box)
    box.show()
    for _ in range(2):
        assert box.icon_label.width() >= box.icon_label.fontMetrics().horizontalAdvance(
            box.icon_label.text()) + 2
        QTest.mouseClick(box, Qt.MouseButton.LeftButton)


def test_tray_checkbox_and_caption_are_centered_as_a_group(tray, qtbot):
    menu = tray.contextMenu()
    menu.popup(QPoint(100, 100))
    qtbot.waitUntil(menu.isVisible)
    qtbot.wait(30)
    try:
        checks = [action.defaultWidget() for action in menu.actions()
                  if hasattr(action, "defaultWidget")
                  and isinstance(action.defaultWidget(), IconCheckboxActionWidget)]
        assert len(checks) >= 3
        for row in checks:
            icon = row.icon_label.geometry()
            caption = row.text_label.geometry()
            group = icon.united(caption)
            assert abs(group.center().x() - row.rect().center().x()) <= 1
    finally:
        menu.close()


def test_tray_checkbox_positions_follow_their_centered_captions(tray, qtbot):
    menu = tray.contextMenu()
    menu.popup(QPoint(100, 100))
    qtbot.waitUntil(menu.isVisible)
    qtbot.wait(30)
    try:
        rows = [action.defaultWidget() for action in menu.actions()
                if hasattr(action, "defaultWidget") and action.defaultWidget() is not None]
        checks = [row for row in rows if isinstance(row, IconCheckboxActionWidget)]
        assert len(checks) >= 3
        assert len({row.icon_label.mapTo(menu, QPoint()).x() for row in checks}) > 1
    finally:
        menu.close()


def test_custom_checkbox_left_click_toggles_and_emits(qtbot):
    box = CustomCheckbox("toggle me")
    qtbot.addWidget(box)
    seen = []
    box.toggled.connect(seen.append)
    box.mousePressEvent(_left_press(box))
    assert box.isChecked()
    assert seen == [True]
    box.mousePressEvent(_left_press(box))
    assert not box.isChecked()
    assert seen == [True, False]


def test_custom_checkbox_right_click_does_nothing(qtbot):
    box = CustomCheckbox("stay")
    qtbot.addWidget(box)
    seen = []
    box.toggled.connect(seen.append)
    box.mousePressEvent(press(box, button=Qt.MouseButton.RightButton))
    assert not box.isChecked()
    assert seen == []


def test_custom_checkbox_set_checked_only_emits_on_change(qtbot):
    box = CustomCheckbox("set")
    qtbot.addWidget(box)
    seen = []
    box.toggled.connect(seen.append)
    box.setChecked(True)
    box.setChecked(True)  # no change: no duplicate signal
    assert seen == [True]
    box.setChecked(False)
    assert seen == [True, False]


def test_custom_checkbox_disabled_is_greyed_and_inert(qtbot):
    box = CustomCheckbox("disabled")
    qtbot.addWidget(box)
    box.setChecked(True)
    box.setEnabled(False)
    box.update_visuals()
    palette = APP_CONFIG.get_current_palette()
    # Disabled only greys the box: the glyph still has to agree with
    # isChecked(), or a checked box that gets disabled draws an empty square
    # while isChecked() stays True.
    assert box.isChecked() is True
    assert box.icon_label.text() == APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID
    assert palette["GREY_COLOR"] in box.icon_label.styleSheet()
    assert palette["GREY_COLOR"] in box.text_label.styleSheet()
    assert palette["ACCENT_COLOR"] not in box.icon_label.styleSheet()
    seen = []
    box.toggled.connect(seen.append)
    box.mousePressEvent(_left_press(box))  # click on a disabled checkbox
    assert box.isChecked() is True          # unchanged
    assert seen == []                       # no toggled signal


def test_custom_checkbox_disabled_unchecked_keeps_the_empty_square(qtbot):
    box = CustomCheckbox("disabled")
    qtbot.addWidget(box)
    box.setEnabled(False)
    box.update_visuals()
    assert box.isChecked() is False
    assert box.icon_label.text() == APP_CONFIG.FAS.FA_SQUARE_REGULAR


def test_custom_checkbox_checked_glyph_is_accent(qtbot):
    box = CustomCheckbox("accent")
    qtbot.addWidget(box)
    box.setChecked(True)
    box.update_visuals()
    palette = APP_CONFIG.get_current_palette()
    assert box.icon_label.text() == APP_CONFIG.FAS.FA_SQUARE_CHECK_SOLID
    assert palette["ACCENT_COLOR"] in box.icon_label.styleSheet()


def test_icon_checkbox_action_toggles_on_release_and_keeps_menu_open(qtbot):
    """Press arms, the release over the row toggles, and the release is
    swallowed: toggling a tray-menu checkbox may not activate-and-close the
    containing context menu."""
    widget = IconCheckboxActionWidget("menu item", is_checked=False)
    qtbot.addWidget(widget)
    seen = []
    widget.toggled.connect(seen.append)

    widget.mousePressEvent(_left_press(widget))
    assert not widget.isChecked()
    assert seen == []

    release_event = release(widget)
    widget.mouseReleaseEvent(release_event)
    assert release_event.isAccepted()  # swallowed, never propagated to the menu
    assert widget.isChecked()
    assert seen == [True]


def test_icon_checkbox_action_release_outside_cancels(qtbot):
    """A press dragged off the row before release must not toggle it."""
    widget = IconCheckboxActionWidget("menu item", is_checked=False)
    qtbot.addWidget(widget)
    seen = []
    widget.toggled.connect(seen.append)

    widget.mousePressEvent(_left_press(widget))
    release_event = release(widget, (-5, -5))
    widget.mouseReleaseEvent(release_event)
    assert not widget.isChecked()
    assert seen == []


def test_icon_checkbox_action_set_checked_does_not_emit(qtbot):
    """Unlike CustomCheckbox, the menu variant's setChecked is silent (the
    menu rebuilds its own state when reopened)."""
    widget = IconCheckboxActionWidget("menu item", is_checked=False)
    qtbot.addWidget(widget)
    seen = []
    widget.toggled.connect(seen.append)
    widget.setChecked(True)
    assert widget.isChecked()
    assert seen == []


def test_icon_checkbox_action_disabled_click_inert(qtbot):
    widget = IconCheckboxActionWidget("menu item", is_checked=False)
    qtbot.addWidget(widget)
    widget.setEnabled(False)
    widget.mousePressEvent(_left_press(widget))
    assert widget.isChecked() is False


def test_custom_checkbox_is_tab_reachable_and_named(qtbot):
    """The widget paints its own state, so it carries QCheckBox's reader
    contract explicitly: Tab reaches it and the caption is its name."""
    box = CustomCheckbox("فعال")
    qtbot.addWidget(box)
    assert box.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert box.accessibleName() == "فعال"
    box.setText("یادآوری")
    assert box.accessibleName() == "یادآوری"


def test_custom_checkbox_space_and_return_toggle(qtbot):
    box = CustomCheckbox("toggle me")
    qtbot.addWidget(box)
    seen = []
    box.toggled.connect(seen.append)
    QTest.keyClick(box, Qt.Key.Key_Space)
    assert box.isChecked() and seen == [True]
    QTest.keyClick(box, Qt.Key.Key_Return)
    assert not box.isChecked() and seen == [True, False]
    QTest.keyClick(box, Qt.Key.Key_Enter)
    assert box.isChecked() and seen == [True, False, True]


def test_custom_checkbox_keys_do_not_toggle_when_disabled(qtbot):
    box = CustomCheckbox("disabled")
    qtbot.addWidget(box)
    box.setChecked(True)
    box.setEnabled(False)
    seen = []
    box.toggled.connect(seen.append)
    QTest.keyClick(box, Qt.Key.Key_Space)
    assert box.isChecked() is True and seen == []


def test_custom_checkbox_ignores_auto_repeat(qtbot):
    """A held Space must not machine-gun the toggle: only a fresh press
    toggles, the way QCheckBox waits for the release."""
    box = CustomCheckbox("hold me")
    qtbot.addWidget(box)
    held = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space,
                     Qt.KeyboardModifier.NoModifier, text=" ", autorep=True)
    box.keyPressEvent(held)
    assert not box.isChecked()


def test_custom_checkbox_paints_the_focus_ring_on_keyboard_focus(qtbot):
    """The ring is the inputs' ``:focus`` accent border, painted inside the
    widget rect - keyboard focus renders differently from an unfocused box
    and the ring stays inside the row the widget was given."""
    box = CustomCheckbox("فعال")
    qtbot.addWidget(box)
    box.resize(box.sizeHint())

    def render():
        pixmap = QPixmap(box.size())
        # The ground the widget really sits on: the ring is resolved against
        # the window background (a white fill here would hide a white ink and
        # the comparison would pass for the wrong reason).
        pixmap.fill(QColor(APP_CONFIG.get_current_palette()["BACKGROUND_COLOR"]))
        # Children-only: the default DrawWindowBackground would wash the
        # whole rect with the palette's Window fill under the ink.
        box.render(pixmap, renderFlags=QWidget.RenderFlag.DrawChildren)
        return pixmap.toImage()

    # The baseline renders while hidden: showing an offscreen top-level
    # auto-focuses its first focusable child, so the ring would already
    # be up in the baseline otherwise.
    unfocused = render()
    assert not box.hasFocus()
    box.show()
    QApplication.processEvents()
    box.clearFocus()
    QApplication.processEvents()
    box.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert box.hasFocus()
    focused = render()
    assert focused != unfocused
    ring = box._focus_ring_rect()
    assert box.rect().adjusted(0, 0, -1, -1).contains(ring)
    # The ink the eye follows clears the ground floor.
    ground = QColor(APP_CONFIG.get_current_palette()["BACKGROUND_COLOR"])
    ink = focused.pixelColor(ring.center().x(), ring.top())
    assert contrast_ratio(ink, ground) >= 4.5, ink.name()


def test_custom_checkbox_mouse_click_focus_never_paints_the_ring(qtbot):
    """The C1 rule: a mouse click lands focus without the outline - only
    Tab/Backtab/shortcut focus draws it. A real mouse press is the honest
    probe; the reason verdict is what the paint reads."""
    box = CustomCheckbox("فعال")
    qtbot.addWidget(box)
    box.resize(box.sizeHint())

    def render():
        pixmap = QPixmap(box.size())
        pixmap.fill(QColor(APP_CONFIG.get_current_palette()["BACKGROUND_COLOR"]))
        box.render(pixmap, renderFlags=QWidget.RenderFlag.DrawChildren)
        return pixmap.toImage()

    box.show()
    QApplication.processEvents()
    box.clearFocus()
    QApplication.processEvents()
    unfocused = render()
    QTest.mouseClick(box, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert box.hasFocus()
    assert box._keyboard_focused is False
    # The click toggled the box; un-toggle so the icon stops differing and
    # the render compares the ring alone.
    box.setChecked(False)
    QApplication.processEvents()
    assert render() == unfocused

    # The verdict is reason-keyed, not click-keyed: a programmatic focus
    # with the mouse reason is just as ringless.
    box.clearFocus()
    QApplication.processEvents()
    box.setFocus(Qt.FocusReason.MouseFocusReason)
    QApplication.processEvents()
    assert box._keyboard_focused is False
    assert render() == unfocused


# --- the captionless row ---------------------------------------------------------------

def test_an_empty_caption_gives_its_slot_back_to_the_box(qtbot):
    """O3: the wide editor's «یادآوری:» gate carries no caption of its own -
    the row's label beside it names it. An empty caption must therefore cost
    nothing: today the blank label keeps its slot and its 4px spacing, so
    the box inks ~10px inside the row's reading edge. Hidden, the box takes
    the edge and its slot shrinks to the glyph - plus R2's one-device-pixel
    guard each side, which keeps the box's own border inside the slot."""
    host = _Host()
    qtbot.addWidget(host)
    host.show_and_settle()
    box = host.box
    captioned_hint = box.sizeHint().width()
    box.setText("")
    QApplication.processEvents()

    assert not box.text_label.isVisible()
    assert box.sizeHint().width() < captioned_hint
    assert box.icon_label.geometry().right() == box.rect().right()
    icon = box.icon_label
    assert icon.width() == (
        icon.fontMetrics().horizontalAdvance(icon.text()) + 2)
    ink = _ink_columns(icon)
    assert min(ink) == 0
    assert max(ink) == icon.width() - 2


def test_a_captioned_box_keeps_its_caption_right_of_the_box(qtbot):
    """O3 leaves every captioned checkbox exactly as it is: under RTL the
    caption stays at the reading edge and the 22px box sits to its left, one
    4px beat away, its glyph at the slot's leading edge."""
    host = _Host()
    qtbot.addWidget(host)
    host.show_and_settle()
    box = host.box

    assert box.text_label.isVisible()
    assert box.icon_label.width() == 22
    assert box.text_label.x() > box.icon_label.x()
    assert box.text_label.x() - (box.icon_label.x()
                                 + box.icon_label.width()) == 4
    ink = _ink_columns(box.icon_label)
    assert min(ink) == 0
    assert max(ink) < box.icon_label.width() - 1


def test_clearing_then_restoring_a_caption_relays_the_row(qtbot):
    """The two states are live both ways: clearing the caption hands the edge
    to the box, and a caption coming back reclaims its slot, its spacing and
    its accessible name."""
    host = _Host()
    qtbot.addWidget(host)
    host.show_and_settle()
    box = host.box
    slot = box.icon_label.width()

    box.setText("")
    QApplication.processEvents()
    assert not box.text_label.isVisible()
    assert box.icon_label.geometry().right() == box.rect().right()

    box.setText("یادآوری")
    QApplication.processEvents()
    assert box.text_label.isVisible()
    assert box.icon_label.width() == slot == 22
    assert box.text_label.x() - (box.icon_label.x() + slot) == 4
    assert box.accessibleName() == "یادآوری"


def test_a_captionless_box_in_ltr_lands_on_its_own_edge(qtbot):
    """The reading edge is the direction's edge: a captionless box under LTR
    sits at the row's x=0 with its ink starting there."""
    host = _Host(direction=Qt.LayoutDirection.LeftToRight)
    qtbot.addWidget(host)
    host.show_and_settle()
    box = host.box
    box.setText("")
    QApplication.processEvents()
    assert box.icon_label.x() == 0
    assert min(_ink_columns(box)) == 0


def test_a_captionless_box_re_composes_when_the_direction_flips(qtbot):
    """A direction flip (a parent that changes it while the row is laid out)
    re-reads the reading edge instead of keeping the old one."""
    host = _Host()
    qtbot.addWidget(host)
    host.show_and_settle()
    box = host.box
    box.setText("")
    QApplication.processEvents()
    assert box.icon_label.geometry().right() == box.rect().right()

    host.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
    QApplication.processEvents()
    assert box.icon_label.x() == 0


def test_a_captionless_focus_ring_hugs_the_box(qtbot):
    """The ring is painted round the control's ink: with no caption that is
    the box, so the ring may not reach into the caption's old space."""
    host = _Host()
    qtbot.addWidget(host)
    host.show_and_settle()
    box = host.box
    box.setText("")
    QApplication.processEvents()
    box.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()

    ring = box._focus_ring_rect()
    icon = box.icon_label.geometry()
    # The 3px air rides the box's own sides - no caption space is unioned in
    # - and the widget-edge clamp keeps the ring 1px inside the row.
    assert ring.left() == icon.left() - 3
    assert ring.right() == box.rect().right() - 1
    assert ring.width() <= icon.width() + 6


# --- R2: the captionless box's own border at fractional scales -------------------

def _label_image(label, dpr):
    """The label's own paint at ``dpr`` device px per logical px.

    Rendering into a DPR-stamped pixmap reproduces what the window's backing
    store does at that scale - same paint engine, same fractional glyph
    positions, same clipping to the widget rect - without needing a screen at
    that DPR. The offscreen test platform is always 1.0."""
    label.ensurePolished()
    pixmap = QPixmap(int(round(label.width() * dpr)),
                     int(round(label.height() * dpr)))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    label.render(painter, QPoint(0, 0))
    painter.end()
    return pixmap.toImage()


def _ink_alpha(image):
    """The glyph's total painted coverage - the whole box, border included."""
    total = 0
    for y in range(image.height()):
        for x in range(image.width()):
            total += image.pixelColor(x, y).alpha()
    return total


def _unclipped_glyph_alpha(glyph, color, dpr):
    """The same glyph with room all round it: nothing can be cut."""
    font = QFont(APP_CONFIG.FONT_AWESOME_FAMILY, 14)
    metrics = QFontMetrics(font)
    width = metrics.horizontalAdvance(glyph) + 40
    pixmap = QPixmap(int(round(width * dpr)), int(round(30 * dpr)))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(QPointF(20.5, metrics.ascent() + 4), glyph)
    painter.end()
    return _ink_alpha(pixmap.toImage())


def _ink_color(label):
    """The colour the label's stylesheet paints the glyph in."""
    sheet = label.styleSheet()
    return sheet.split("color:", 1)[1].split(";", 1)[0].strip()


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 2.0])
def test_the_captionless_box_keeps_its_whole_border_at_every_scale(qtbot, dpr):
    """R2: the box hugs the row's reading edge, and at a fractional scale the
    glyph's ink runs a fraction of a device pixel past its advance - flush
    against the widget edge, its outer antialiased border column fell outside
    the label and was clipped (a 125% desktop showed a chipped right side).

    The verdict is coverage, not column count: a subpixel shift redistributes
    antialiased ink across columns, so comparing the painted glyph's total
    alpha against the same glyph drawn where nothing can cut it is what
    states "the whole border is there" at every scale, state and theme.
    """
    host = _Host()
    qtbot.addWidget(host)
    host.show_and_settle()
    box = host.box
    box.setText("")
    QApplication.processEvents()

    for theme_key in ("dark", APP_CONFIG.SYSTEM_LIGHT_THEME):
        APP_CONFIG.set_theme(theme_key)
        for checked in (False, True):
            box.setChecked(checked)
            for enabled in (True, False):
                box.setEnabled(enabled)
                box.update_visuals()
                QApplication.processEvents()
                icon = box.icon_label
                wanted = _unclipped_glyph_alpha(icon.text(),
                                                _ink_color(icon), dpr)
                painted = _ink_alpha(_label_image(icon, dpr))
                assert painted >= wanted * 0.995, (
                    f"{theme_key} checked={checked} enabled={enabled} "
                    f"dpr={dpr}: {painted} of the unclipped {wanted}")


def test_the_guard_leaves_a_captioned_box_pixel_for_pixel_alone(qtbot):
    """R2 touches the captionless slot only: a captioned box keeps its 22px
    slot, its default composition and every painted pixel - the guard's
    margin and extra width never reach it."""
    host = _Host()
    qtbot.addWidget(host)
    host.show_and_settle()
    box = host.box
    icon = box.icon_label
    assert icon.contentsMargins().isNull()
    assert icon.width() == CustomCheckbox.BOX_SLOT_PX

    reference = QLabel(icon.text())
    reference.setFont(QFont(APP_CONFIG.FONT_AWESOME_FAMILY, 14))
    reference.setFixedSize(icon.size())
    reference.setAlignment(Qt.AlignmentFlag.AlignLeft
                           | Qt.AlignmentFlag.AlignVCenter)
    reference.setStyleSheet(icon.styleSheet())
    reference.show()
    QApplication.processEvents()
    for dpr in (1.0, 1.25):
        painted = _label_image(icon, dpr)
        expected = _label_image(reference, dpr)
        assert painted.size() == expected.size()
        for y in range(painted.height()):
            for x in range(painted.width()):
                assert painted.pixelColor(x, y) == expected.pixelColor(x, y), (
                    f"captioned box changed at ({x}, {y}) dpr {dpr}")
    reference.deleteLater()
