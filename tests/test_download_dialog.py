"""Tests for ui.widgets.download_dialog: the themed installer-download card."""
import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config import APP_CONFIG
from tests.qt_mousing import release
from ui.widgets.download_dialog import (DownloadProgressBubble,
                                        DownloadUpdateDialog, megabyte_text)
from utils.date_utils import to_persian_digits
from utils.ui_helpers import legible_on

_MB = 1024 * 1024
_DASHES = ("\u2014", "\u2013")


def _card_texts(dialog):
    """Every string the card shows the user, in whatever state it is in."""
    return (dialog.windowTitle(), dialog.title_label.text(),
            dialog.message_label.text(), dialog.status_label.text(),
            dialog.hide_button.text(), dialog.cancel_button.text())


def test_megabyte_text_persian_digits_one_decimal():
    assert megabyte_text(0) == "۰.۰"
    assert megabyte_text(_MB) == "۱.۰"
    assert megabyte_text(int(1.5 * _MB)) == "۱.۵"
    assert megabyte_text(int(12.34 * _MB)) == "۱۲.۳"


def test_dialog_initial_state_is_busy(qtbot):
    """A fresh card is the designed 340px wide, tray-owned modal (Application-
    Modal, topmost so the pinned calendar can never cover it), RTL, measuring
    nothing (busy) until the first reply total arrives, and naming the
    version."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    assert dialog.width() == 340  # fixed card width
    assert dialog.windowModality() == Qt.WindowModality.ApplicationModal
    # App-wide blocker over a window that can be pinned always-on-top: the
    # card must not exec below the pinned calendar it covers.
    assert bool(dialog.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
    assert dialog.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert (dialog.progress.minimum(), dialog.progress.maximum()) == (0, 0)  # busy
    assert "1.4.0" in dialog.message_label.text()
    assert dialog.progress.isTextVisible() is False


def test_dialog_narrows_inside_a_narrow_work_area(qtbot):
    """The 340px design width cannot fit a narrower work area: the card
    narrows to the margins-spent remainder, its labels wrapping the squeeze,
    so the progress bar never rides outside the screen."""
    class _NarrowScreen:
        def availableGeometry(self):
            return QRect(0, 0, 260, 400)

    dialog = DownloadUpdateDialog("1.4.0", screen=_NarrowScreen())
    qtbot.addWidget(dialog)
    assert dialog.width() == 220  # 260 - the 40 horizontal layout margins
    # Shown children report their real laid-out widths (pre-show they would
    # only report the default 640px QWidget width), so this is where the
    # progress bar and the cancel button can be caught inside the narrow
    # card: both must fit its inner 180px.
    dialog.show()
    QApplication.processEvents()
    inner = 220 - 40
    assert dialog.progress.width() <= inner
    assert dialog.cancel_button.width() <= inner


def test_dialog_carries_the_hover_driver(qtbot):
    """The dialog is a frameless surface too, so the tray-click hover repair
    reaches it: armed by show, disarmed by hide."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog._hover_timer.setInterval(10 ** 9)  # ticks fire only when a test calls them
    dialog.show()
    qtbot.waitExposed(dialog)

    assert dialog._hover_timer.isActive()

    dialog.hide()
    assert not dialog._hover_timer.isActive()


def test_set_progress_switches_to_determinate(qtbot):
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.set_progress(50 * _MB, 100 * _MB)
    assert (dialog.progress.minimum(), dialog.progress.maximum()) == (0, 100)
    assert dialog.progress.value() == 50
    # The percent is in the progress bar; the status only names the sizes.
    assert "٪" not in dialog.status_label.text()
    assert "۵۰.۰" in dialog.status_label.text() and "۱۰۰.۰" in dialog.status_label.text()


def test_set_progress_clamps_over_100(qtbot):
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.set_progress(150, 100)
    assert dialog.progress.value() == 100


def test_set_progress_unknown_total_returns_to_busy(qtbot):
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.set_progress(10, 100)          # determinate first
    dialog.set_progress(3 * _MB, -1)      # total became unknown
    assert dialog.progress.maximum() == 0  # back to the busy indicator
    assert "۳.۰" in dialog.status_label.text()


def test_the_status_line_does_not_repeat_the_percentage(qtbot):
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.set_progress(14 * _MB, 25 * _MB)   # exactly 56%
    assert dialog.status_label.text() == "۱۴.۰ از ۲۵.۰ مگابایت"
    assert dialog.progress.value() == 56
    assert dialog.progress.height() == 24


@pytest.mark.parametrize("state", ["idle", "unknown_total", "0", "56", "100",
                                   "done", "failure", "canceled"])
def test_no_card_text_uses_an_em_or_en_dash(qtbot, state):
    """G11: the card is Persian prose and counters, never a typographic dash -
    in any state it can be put in. Success and failure both close the card
    through `dismiss()` (the failure notice is a separate ConfirmDialog, not
    card text); «توقف» is the card's own stop path."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    if state == "unknown_total":
        dialog.set_progress(3 * _MB, -1)
    elif state == "done":
        dialog.set_progress(100 * _MB, 100 * _MB)
    elif state == "failure":
        dialog.set_progress(14 * _MB, 25 * _MB)
    elif state.isdigit():
        dialog.set_progress(int(state) * _MB // 100, _MB)
    if state in ("done", "failure"):
        dialog.show()
        dialog.dismiss()
    elif state == "canceled":
        dialog.reject()
    for text in _card_texts(dialog):
        for dash in _DASHES:
            assert dash not in text, (state, text)


def test_stop_button_emits_canceled_once(qtbot):
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    canceled, rejected = [], []
    dialog.canceled.connect(lambda: canceled.append(1))
    dialog.rejected.connect(lambda: rejected.append(1))
    assert dialog.cancel_button.text() == DownloadUpdateDialog.STOP_CAPTION
    assert dialog.cancel_button.accessibleName() == DownloadUpdateDialog.STOP_CAPTION
    assert DownloadUpdateDialog.STOP_CAPTION == "توقف"
    dialog.cancel_button.click()
    assert canceled == [1]
    assert rejected == [1]


def test_dismiss_does_not_emit_canceled(qtbot):
    """UPD-4: the controller's post-success/failure close must not re-fire
    `canceled` - Qt's closeEvent -> reject() chain used to emit it every
    time, misreporting successful downloads as user cancellations."""
    dialog = DownloadUpdateDialog("1.0.0")
    fired = []
    dialog.canceled.connect(lambda: fired.append(1))
    dialog.show()
    dialog.dismiss()
    assert fired == []
    assert not dialog.isVisible()


def test_dismiss_does_not_ask_for_the_bubble(qtbot):
    """A download that is over has nothing to collapse: the programmatic
    close must not leave a progress bubble behind."""
    dialog = DownloadUpdateDialog("1.0.0")
    hidden = []
    dialog.hide_requested.connect(lambda: hidden.append(1))
    dialog.show()
    dialog.dismiss()
    assert hidden == []


def test_esc_collapses_the_card_instead_of_stopping(qtbot):
    """Esc on a running card asks to hide it and keeps the transfer alive.

    Esc is the reflexive "get this out of my way" key; making it stop turned
    one keystroke into a stopped download. The controller answers the hide ask
    with the tray-corner bubble, which is the way back - and decides whether
    the card hides, so a standalone card stays visible with no bubble."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    hidden, canceled = [], []
    dialog.hide_requested.connect(lambda: hidden.append(1))
    dialog.canceled.connect(lambda: canceled.append(1))

    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    QApplication.processEvents()

    assert hidden == [1]
    assert canceled == []
    assert dialog.isVisible()


def test_alt_f4_stops_the_running_download(qtbot):
    """Alt+F4 is a deliberate close: it stops the transfer.

    Qt's own ``QDialog.closeEvent`` routes into ``reject()``, which is the
    collapse path now - so the close is handled on its own, and the two ways
    out stay different acts."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    hidden, canceled = [], []
    dialog.hide_requested.connect(lambda: hidden.append(1))
    dialog.canceled.connect(lambda: canceled.append(1))

    dialog.close()
    QApplication.processEvents()

    assert canceled == [1]
    assert hidden == []
    assert not dialog.isVisible()


def test_the_collapse_button_is_the_way_out_of_the_way(qtbot):
    """«ادامه در پس‌زمینه» is the card's own collapse control: accent-filled
    (the default read) beside the destructive «توقف», and it asks to hide
    rather than stops; the controller owns the actual hide."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    assert dialog.hide_button.text() == DownloadUpdateDialog.HIDE_CAPTION
    assert dialog.hide_button.accessibleName() == DownloadUpdateDialog.HIDE_CAPTION
    assert DownloadUpdateDialog.HIDE_CAPTION == "ادامه در پس\u200cزمینه"
    palette = APP_CONFIG.get_current_palette()
    assert palette["ACCENT_COLOR"] in dialog.hide_button.styleSheet()
    hidden, canceled = [], []
    dialog.hide_requested.connect(lambda: hidden.append(1))
    dialog.canceled.connect(lambda: canceled.append(1))

    dialog.hide_button.click()

    assert hidden == [1]
    assert canceled == []
    assert dialog.isVisible()


def test_the_two_buttons_share_one_line_with_the_collapse_at_the_reading_edge(qtbot):
    """One row, the collapse on the RTL reading edge, and neither caption
    squeezed below its own width at the design size."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    assert dialog.hide_button.y() == dialog.cancel_button.y()
    assert dialog.hide_button.x() > dialog.cancel_button.x()
    assert dialog.hide_button.width() >= dialog.hide_button.sizeHint().width()
    assert dialog.cancel_button.width() >= dialog.cancel_button.sizeHint().width()


def test_the_two_buttons_walk_with_the_arrow_keys(qtbot):
    """The pair is one visual line: Left/Right move between them, the first
    action on the right under RTL."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    dialog.hide_button.setFocus(Qt.FocusReason.OtherFocusReason)
    QTest.keyClick(dialog.hide_button, Qt.Key.Key_Left)
    assert dialog.cancel_button.hasFocus()
    QTest.keyClick(dialog.cancel_button, Qt.Key.Key_Right)
    assert dialog.hide_button.hasFocus()


def _accent_box(image, colour: QColor, tolerance: int = 12):
    """The bounding box of ``colour``'s pixels, in device pixels, or None.

    ``QRect``'s right/bottom are inclusive, so the size is computed from the
    extremes rather than read off the rect."""
    xs: list = []
    ys: list = []
    for y in range(image.height()):
        for x in range(image.width()):
            pixel = image.pixelColor(x, y)
            if (abs(pixel.red() - colour.red()) <= tolerance
                    and abs(pixel.green() - colour.green()) <= tolerance
                    and abs(pixel.blue() - colour.blue()) <= tolerance):
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return QRect(min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


def test_the_fill_spans_the_bar_and_rounds_at_every_percentage(qtbot):
    """One shape from the first percent to the last.

    The fill covers the groove's whole inner height - the look the stock
    ``::chunk`` had - and folds into a dot while it is narrower than that
    height, so 1% is never the square sliver the chunk rule painted. Nothing
    is filled at 0%, and the groove's border still shows through."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    bar = dialog.progress
    palette = APP_CONFIG.get_current_palette()
    accent = QColor(palette["ACCENT_COLOR"])
    border = QColor(palette["CALENDAR_BORDER_COLOR"])
    inner_height = bar.height() - 2

    dialog.set_progress(0, 100)
    QApplication.processEvents()
    image = bar.grab().toImage()
    scale = image.devicePixelRatio()
    assert _accent_box(image, accent) is None
    assert image.pixelColor(image.width() // 2, 0) == border

    dialog.set_progress(1, 100)
    QApplication.processEvents()
    image = bar.grab().toImage()
    box = _accent_box(image, accent)
    # Full height, and a dot as wide as the track is tall.
    assert abs(box.height() / scale - inner_height) <= 2
    assert abs(box.width() / scale - inner_height) <= 3
    # Rounded: the dot's top-left corner is outside it.
    assert image.pixelColor(box.left() + 1, box.top() + 1) != accent

    dialog.set_progress(50, 100)
    QApplication.processEvents()
    image = bar.grab().toImage()
    box = _accent_box(image, accent)
    assert abs(box.height() / scale - inner_height) <= 2
    # Still the full height, and filling from the right edge (RTL).
    assert box.right() >= image.width() - 3


def _is_colour(pixel, colour: QColor, tolerance: int = 12) -> bool:
    return (abs(pixel.red() - colour.red()) <= tolerance
            and abs(pixel.green() - colour.green()) <= tolerance
            and abs(pixel.blue() - colour.blue()) <= tolerance)


def _column_span(image, x, colour: QColor) -> int:
    """The accent pixels in one column, as a contiguous height estimate."""
    ys = [y for y in range(image.height())
          if _is_colour(image.pixelColor(x, y), colour)]
    return max(ys) - min(ys) + 1 if ys else 0


def test_the_fill_meets_the_groove_edge_without_a_crescent(qtbot):
    """The anchored end of the determinate fill reaches the groove's own edge.

    The fill used to be a stadium at both ends, so its right end rounded off
    roughly five pixels early and left a crescent of empty groove above and
    below - the sliver a download showed at the right edge of every
    percentage. The anchored end is now squared, extended past the track and
    clipped by the groove, so only the groove's own corner rounding remains."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    bar = dialog.progress
    accent = QColor(APP_CONFIG.get_current_palette()["ACCENT_COLOR"])
    inner_height = bar.height() - 2

    dialog.set_progress(50, 100)
    QApplication.processEvents()
    image = bar.grab().toImage()
    scale = image.devicePixelRatio()
    box = _accent_box(image, accent)
    assert box is not None
    assert box.right() >= image.width() - round(3 * scale)
    # A stadium here left ~18% of the inner height in its last column; the
    # groove clip leaves over half of it.
    assert _column_span(image, box.right(), accent) / scale >= 0.4 * inner_height

    # A whole track is the track: both ends ride the groove's clip.
    dialog.set_progress(100, 100)
    QApplication.processEvents()
    full = bar.grab().toImage()
    full_box = _accent_box(full, accent)
    assert _column_span(full, full_box.right(), accent) / scale >= 0.4 * inner_height
    assert _column_span(full, full_box.left(), accent) / scale >= 0.4 * inner_height


def test_the_busy_bar_is_the_same_pill_and_never_a_square(qtbot):
    """The second before the first byte lands.

    Qt's own busy chunk ignored the sheet's radius and painted a full-height
    square sliding across the bar; the sweep is the determinate fill's own pill
    so the shape never changes between the two states."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    bar = dialog.progress
    bar._busy_timer.stop()
    accent = QColor(APP_CONFIG.get_current_palette()["ACCENT_COLOR"])
    inner_height = bar.height() - 2

    lefts = []
    for phase in (0.25, 0.6):
        bar._busy_phase = phase
        image = bar.grab().toImage()
        scale = image.devicePixelRatio()
        box = _accent_box(image, accent)
        assert box is not None
        assert abs(box.height() / scale - inner_height) <= 2
        assert image.pixelColor(box.left() + 1, box.top() + 1) != accent
        lefts.append(box.left())
    # It sweeps right to left, the direction the fill grows.
    assert lefts[0] > lefts[1]


def test_the_busy_sweep_runs_only_while_it_can_be_seen(qtbot):
    """A hidden bar has nothing to animate, and a determinate one has no
    sweep at all - one timer, started and stopped by the states that need it."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    assert not dialog.progress._busy_timer.isActive()
    dialog.show()
    QApplication.processEvents()
    assert dialog.progress._busy_timer.isActive()
    dialog.set_progress(1, 100)
    assert not dialog.progress._busy_timer.isActive()
    dialog.set_progress(1, -1)  # unknown total: busy again
    assert dialog.progress._busy_timer.isActive()
    dialog.hide()
    assert not dialog.progress._busy_timer.isActive()


def test_update_styles_and_paint(qtbot):
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.resize(340, 180)
    palette = APP_CONFIG.get_current_palette()
    dialog.update_styles()
    assert palette["ACCENT_COLOR"] in dialog.status_label.styleSheet()
    # The bar's sheet carries the groove only; the fill is painted (its accent
    # is pinned by the pixel tests above).
    assert palette["INPUT_BG_COLOR"] in dialog.progress.styleSheet()
    assert palette["CALENDAR_BORDER_COLOR"] in dialog.progress.styleSheet()
    assert dialog.cancel_button.styleSheet()
    pixmap = dialog.grab()  # exercises paintEvent's rounded card
    assert not pixmap.isNull()


def test_message_label_uses_readable_text_color(qtbot):
    """The download card's one explanatory sentence must read as normal text,
    not the de-emphasised grey reserved for secondary/minor metadata."""
    palette = APP_CONFIG.get_current_palette()
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    assert palette["TEXT_COLOR"] in dialog.message_label.styleSheet()
    assert palette["GREY_COLOR"] not in dialog.message_label.styleSheet()


def test_message_label_height_fits_its_wrapped_text(qtbot):
    """Spacing regression: a one-line message must sit compactly under the
    title — the word-wrapped label's inflated sizeHint used to leave a band
    of dead air around it (title 25px + message 21px need rendered as
    28px + 29px inside a taller card)."""
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.adjustSize()
    dialog.show()
    margins = dialog.layout().contentsMargins()
    inner_width = dialog.width() - margins.left() - margins.right()
    needed = dialog.message_label.heightForWidth(inner_width)
    assert needed > 0
    assert dialog.message_label.height() == needed


def test_drag_from_blank_surface_moves_dialog(qtbot):
    """Dragging the blank card tracks the cursor 1:1 (unclamped)."""
    from PySide6.QtCore import QPoint, QPointF, QEvent
    from PySide6.QtGui import QMouseEvent
    dialog = DownloadUpdateDialog("1.4.0")
    qtbot.addWidget(dialog)
    dialog.resize(340, 180)
    dialog.show()
    dialog.move(100, 100)
    start = QPoint(dialog.x(), dialog.y())
    press_global = dialog.mapToGlobal(dialog.rect().center())
    press_event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(170, 90),
                              QPointF(press_global),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                              Qt.KeyboardModifier.NoModifier)
    dialog.handle_drag_press(press_event)
    move_global = press_global + QPoint(25, 15)
    move_event = QMouseEvent(QEvent.Type.MouseMove, QPointF(170, 90),
                             QPointF(move_global),
                             Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                             Qt.KeyboardModifier.NoModifier)
    dialog.handle_drag_move(move_event)
    dialog.handle_drag_release(release(dialog))
    # 1:1 cursor tracking; a ±1px tolerance absorbs offscreen frame rounding.
    assert abs((dialog.x() - start.x()) - 25) <= 1
    assert abs((dialog.y() - start.y()) - 15) <= 1


# --- the collapsed download's tray-corner bubble -----------------------------------


def test_bubble_is_a_compact_tray_corner_pill(qtbot):
    """A collapse has to leave something behind: a small, focus-free,
    always-on-top pill that never becomes a taskbar entry of its own."""
    bubble = DownloadProgressBubble()
    qtbot.addWidget(bubble)
    assert (bubble.width(), bubble.height()) == (164, 42)
    assert bubble.layoutDirection() == Qt.LayoutDirection.RightToLeft
    flags = bubble.windowFlags()
    assert bool(flags & Qt.WindowType.Tool)
    assert bool(flags & Qt.WindowType.WindowStaysOnTopHint)
    assert bool(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
    assert bubble.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert bubble.cursor().shape() == Qt.CursorShape.PointingHandCursor


def test_bubble_names_the_percentage_and_the_size(qtbot):
    """The two facts a collapsed download owes: how far along it is and how
    much of the asset that is - the same pair the card's bar and status line
    show, in the same Persian digits."""
    bubble = DownloadProgressBubble()
    qtbot.addWidget(bubble)
    received, total = int(29.4 * _MB), int(70.0 * _MB)
    bubble.set_progress(received, total)
    percent = received * 100 // total
    assert bubble.percent_label.text() == f"{to_persian_digits(percent)}٪"
    assert bubble.size_label.text() == (f"{megabyte_text(received)} از "
                                        f"{megabyte_text(total)} مگابایت")
    assert "درصد" in bubble.accessibleName()
    assert megabyte_text(total) in bubble.accessibleName()


def test_bubble_without_a_content_length_says_what_arrived(qtbot):
    """No total: a percentage would be a guess, so the bubble shows the bytes
    that have landed and a busy ellipsis, exactly like the card's busy bar."""
    bubble = DownloadProgressBubble()
    qtbot.addWidget(bubble)
    bubble.set_progress(3 * _MB, -1)
    assert bubble.percent_label.text() == "…"
    assert "دریافت شد" in bubble.size_label.text()
    assert megabyte_text(3 * _MB) in bubble.size_label.text()


def test_bubble_rail_fills_from_the_right(qtbot):
    """The rail is the card's own progress language: empty at zero, growing
    from the right edge, and never taller than its 3px band."""
    bubble = DownloadProgressBubble()
    qtbot.addWidget(bubble)
    bubble.show()
    QApplication.processEvents()
    accent = QColor(bubble._ink(APP_CONFIG.get_current_palette()))
    # Below the text line, where the rail's band lives: the percent is painted
    # in the same ink, so the whole pill would otherwise measure as a box.
    rail_top = bubble.height() - bubble.PAD_BOTTOM - bubble.RAIL_HEIGHT - 2

    def rail():
        image = bubble.grab().toImage()
        scale = image.devicePixelRatio()
        top = round(rail_top * scale)
        crop = image.copy(0, top, image.width(), image.height() - top)
        return _accent_box(crop, accent), image, scale

    bubble.set_progress(0, 100)
    QApplication.processEvents()
    assert rail()[0] is None

    bubble.set_progress(50, 100)
    QApplication.processEvents()
    box, image, scale = rail()
    assert box is not None
    assert box.height() / scale <= bubble.RAIL_HEIGHT + 2
    # Its end stands on the rail's own right end, inside the card's padding.
    assert abs(box.right() / scale - (bubble.width() - bubble.PAD_X)) <= 2
    # Half the track, not the whole of it.
    assert box.width() / scale <= (bubble.width() - 2 * bubble.PAD_X) / 2 + 2


def test_bubble_click_is_the_way_back(qtbot):
    """The bubble carries no buttons on purpose - a stray click can never
    cancel a download - so its whole surface is one ask: bring the card back."""
    bubble = DownloadProgressBubble()
    qtbot.addWidget(bubble)
    bubble.show()
    clicks = []
    bubble.clicked.connect(lambda: clicks.append(1))
    qtbot.mouseClick(bubble, Qt.MouseButton.LeftButton,
                     pos=bubble.rect().center())
    assert clicks == [1]


def test_bubble_restyles_with_the_theme(qtbot):
    """The percent ink is the palette's accent floored on the bubble's own
    fill, so a theme pass has to reach the labels too."""
    bubble = DownloadProgressBubble()
    qtbot.addWidget(bubble)
    palette = APP_CONFIG.get_current_palette()
    bubble.update_styles()
    assert bubble._ink(palette) in bubble.percent_label.styleSheet()
    assert legible_on(palette["GREY_COLOR"], palette["BACKGROUND_COLOR"],
                      4.5) in bubble.size_label.styleSheet()

