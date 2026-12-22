"""The F1 help page: the content module's shape and the window that lays it out.

The content tests are the guard that keeps the manual honest: every tray row
has to be named somewhere in it, because the quick-start page walks the menu
row by row, and every keyboard sequence the manual prints has to exist in the
surface that owns it. The window tests cover the rail, the page switch, the
search view, the keycap grid and the theme ink. The F1 tests fire the real
application-wide shortcut, so the binding is proven rather than the signal it
emits.
"""
import gc
import statistics
import time
import weakref
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QLabel,
                               QWidget)

from config import APP_CONFIG
from help_content import HELP_SECTIONS, HELP_TITLE
from ui.windows.help_window import (BODY_TARGET_RATIO, CARD_GAP_PX,
                                    CARD_RADIUS_PX, CARD_SIDE_PAD_PX,
                                    CARD_VERTICAL_PAD_PX, EMPTY_TITLE_TEXT,
                                    KEY_CELL_FIT_SLACK_PX,
                                    KEYCAP_EDGE_SEPARATION, LINE_PITCH_RATIO,
                                    RAIL_FONT_PX, RAIL_ITEM_MIN_HEIGHT_PX,
                                    RAIL_ITEM_PAD_PX,
                                    RAIL_ITEM_VERTICAL_PAD_PX, RAIL_RADIUS_PX,
                                    RESULTS_ACCESSIBLE_NAME,
                                    SCROLL_FADE_HEIGHT_PX, SCROLL_GUTTER_PX,
                                    SEARCH_DEBOUNCE_MS, TIP_MIN_RATIO,
                                    TIP_TARGET_RATIO, HelpWindow, _body_ink,
                                    _fold, _highlight_html, _keycap_colours,
                                    _normalize, _tip_ground, empty_icon_ink,
                                    empty_title_ink)
from tests.qt_mousing import move, press, release
from utils.date_utils import to_persian_digits
from utils.display_text import BIDI_CONTROLS, rtl_display_text
from utils.ui_helpers import (SCROLL_BOTTOM_PAD_PX, contrast_ratio, legible_on,
                              mix_colors, muted_ink, palette_on_accent_text)

ROOT = Path(__file__).resolve().parents[1]

# Every sequence the manual prints, and the source line that ships it. The
# tokens are grepped out of the tree on purpose: a surface that drops a binding
# must fail here, not just go out of date in the prose.
SHIPPED_SHORTCUTS = {
    "F1": [("src/core/app_controller.py", "Qt.Key.Key_F1")],
    "Esc": [("src/ui/windows/base_window.py", "Qt.Key.Key_Escape")],
    "Ctrl+W": [("src/ui/windows/base_window.py", "Qt.Key.Key_W")],
    "Ctrl+G": [("src/ui/windows/calendar_window.py",
                'add_keyboard_shortcut("Ctrl+G"')],
    "Ctrl+PageUp": [("src/ui/windows/calendar_window.py",
                     'add_keyboard_shortcut("Ctrl+PgUp"')],
    "Ctrl+PageDown": [("src/ui/windows/calendar_window.py",
                       'add_keyboard_shortcut("Ctrl+PgDown"')],
    "N": [("src/ui/widgets/calendar_day_cell.py", "Qt.Key.Key_N")],
    "Ctrl+N": [("src/ui/windows/event_manager_window.py",
                'add_keyboard_shortcut("Ctrl+N"')],
    "Ctrl+C": [("src/ui/widgets/calendar_day_cell.py", "Qt.Key.Key_C")],
    "Ctrl+D": [("src/ui/widgets/calendar_day_cell.py", "Qt.Key.Key_D")],
    "Delete": [("src/ui/widgets/calendar_day_cell.py", "Qt.Key.Key_Delete")],
    "Enter": [("src/ui/widgets/calendar_day_cell.py", "Qt.Key.Key_Return")],
    "Space": [("src/ui/widgets/calendar_day_cell.py", "Qt.Key.Key_Space")],
    "Home": [("src/ui/windows/calendar_window.py", "Qt.Key.Key_Home")],
    "End": [("src/ui/windows/calendar_window.py", "Qt.Key.Key_End")],
    "PageUp": [("src/ui/windows/calendar_window.py", "Qt.Key.Key_PageUp")],
    "PageDown": [("src/ui/windows/calendar_window.py", "Qt.Key.Key_PageDown")],
    "Ctrl+Home": [("src/ui/windows/calendar_window.py", "Qt.Key.Key_Home"),
                  ("src/ui/windows/calendar_window.py", "ControlModifier")],
    "Menu": [("src/ui/widgets/calendar_day_cell.py", "Qt.Key.Key_Menu")],
    "Shift+F10": [("src/ui/widgets/calendar_day_cell.py", "Qt.Key.Key_F10")],
    "Ctrl+Shift+C": [("src/ui/windows/converter_window.py",
                      'add_keyboard_shortcut("Ctrl+Shift+C"')],
    "Ctrl+F": [("src/ui/windows/event_manager_window.py",
                'add_keyboard_shortcut("Ctrl+F"')],
    "Ctrl+Right": [("src/ui/windows/holiday_viewer_window.py", '"Ctrl+Right"')],
    "Ctrl+Left": [("src/ui/windows/holiday_viewer_window.py", '"Ctrl+Left"')],
}


def _manifest_shortcuts() -> dict:
    found = {}
    for section in HELP_SECTIONS:
        for row in section.rows:
            for shortcut in row.shortcuts:
                for key in shortcut.keys:
                    found.setdefault(key, set()).add(section.key)
    return found


def _search(window, text: str):
    """Type a query and run the render the debounce defers to the timer."""
    window.search_input.setText(text)
    window.flush_search()
    QApplication.processEvents()


def _drag_calls(window, widget, start, delta=(40, 18)):
    """Press, move and release over ``widget``; answer the moves asked for.

    The window's own ``move`` is stood in for, so the test reads the drag's
    verdict without a real window walking across the desktop. A scroll-area
    view is pressed on its viewport, which is where the pointer really lands.
    """
    calls = []
    original = window.move
    window.move = lambda position: calls.append(QPoint(position))
    try:
        end = (start[0] + delta[0], start[1] + delta[1])
        QApplication.sendEvent(widget, press(widget, start))
        QApplication.sendEvent(widget, move(widget, end))
        QApplication.sendEvent(widget, release(widget, end))
    finally:
        window.move = original
    return calls


def _tray_row_texts(menu):
    texts = []
    for action in menu.actions():
        if action.isSeparator():
            continue
        widget = action.defaultWidget()
        if hasattr(widget, "label"):
            texts.append(widget.label.text())
        elif hasattr(widget, "text_label"):
            texts.append(widget.text_label.text())
    return texts


# --- content -----------------------------------------------------------------


def test_the_sections_are_well_formed_and_ordered():
    """The reading order a new user meets, pinned verbatim so a section cannot
    be silently dropped or shuffled. Every section carries a one-line summary,
    and a row is either a captioned entry or a bare tip. A captioned entry may
    carry only shortcuts and no body - the keyboard page's per-surface rows
    are key grids under a term."""
    assert [section.key for section in HELP_SECTIONS] == [
        "start", "dates", "events", "reminders", "holidays",
        "keyboard", "appearance", "updates", "data",
    ]
    assert [section.title for section in HELP_SECTIONS] == [
        "شروع سریع",
        "تاریخ‌ها",
        "رویدادها",
        "یادآوری",
        "تعطیلات و رنگ‌ها",
        "صفحه‌کلید",
        "ظاهر و تنظیمات",
        "بروزرسانی و نسخه پرتابل",
        "داده‌ها و رفع مشکل",
    ]
    keys = [section.key for section in HELP_SECTIONS]
    titles = [section.title for section in HELP_SECTIONS]
    assert len(keys) == len(set(keys))
    assert len(titles) == len(set(titles))
    for section in HELP_SECTIONS:
        assert section.title.strip()
        assert section.summary.strip(), section.key
        assert len(section.summary) <= 70, section.key  # one line at the page width
        assert section.rows, section.key
        for row in section.rows:
            if row.tip:
                assert row.term == "", (section.key, row.term)
                assert row.text.strip(), section.key
                assert not row.shortcuts, section.key
            else:
                assert row.term.strip(), section.key
                assert row.text.strip() or row.shortcuts, (section.key, row.term)


def test_no_row_is_left_without_a_term_unless_it_is_a_tip():
    """A captioned row needs a term; an empty term is only ever the callout's
    own shape, and a callout never carries shortcuts."""
    for section in HELP_SECTIONS:
        for row in section.rows:
            if not row.term.strip():
                assert row.tip, (section.key, row.text)


def test_every_alternative_tuple_has_no_duplicate_members():
    for section in HELP_SECTIONS:
        for row in section.rows:
            for shortcut in row.shortcuts:
                assert len(shortcut.keys) == len(set(shortcut.keys)), (
                    section.key, shortcut)
                assert shortcut.keys, (section.key, shortcut)


def test_a_key_sequence_is_never_listed_twice_in_one_section():
    """Outside the keyboard page a key runs one action, so a repeated
    sequence inside a section is a copy-paste error the reader would trip on;
    the keyboard page is the one place a sequence legitimately appears under
    two surface rows."""
    for section in HELP_SECTIONS:
        if section.key == "keyboard":
            continue
        seen = []
        for row in section.rows:
            for shortcut in row.shortcuts:
                seen.extend(shortcut.keys)
        assert len(seen) == len(set(seen)), section.key


def test_the_page_names_every_tray_row_in_menu_order(tray):
    """The quick-start section walks the menu's tools and says the settings
    follow, so a renamed, added or reordered row must reach the manual in the
    same change. Only the entries the row does name are checked, and they must
    keep the menu's order."""
    row = next(row for row in HELP_SECTIONS[0].rows
               if row.term == "منوی برنامه")
    named = ["تبدیل تاریخ", "فاصله دو تاریخ", "مدیریت رویدادها",
             "مشاهده تعطیلات", "تم‌ها", "بررسی بروزرسانی", "راهنما", "خروج"]
    menu_labels = _tray_row_texts(tray.contextMenu())
    for label in named:
        assert label in menu_labels, label
    menu_positions = [menu_labels.index(label) for label in named]
    assert menu_positions == sorted(menu_positions)
    position = -1
    for label in named:
        found = row.text.find(label)
        assert found > position, f"{label} is missing or out of order"
        position = found


def test_the_keyboard_section_lists_only_shipped_shortcuts():
    """Both directions: a printed key has to exist in a surface, and a surface
    key has to be printed - so neither side can drift from the other."""
    listed = _manifest_shortcuts()
    assert set(listed) == set(SHIPPED_SHORTCUTS), (
        set(listed) ^ set(SHIPPED_SHORTCUTS))
    for keys, sources in SHIPPED_SHORTCUTS.items():
        for path, token in sources:
            assert token in (ROOT / path).read_text(encoding="utf-8"), (
                keys, path, token)


def test_every_row_body_is_short_enough_to_stay_readable():
    """Rows lead with what the user can do, so no caption is a bare control
    name and no explanation is a one-word stub. A body is at most 200
    characters, which is what keeps the longest entry within three lines at the
    card's width (pinned at render below). A shortcut-only row has no body."""
    for section in HELP_SECTIONS:
        for row in section.rows:
            if not row.text:
                assert row.shortcuts or row.tip, (section.key, row.term)
                continue
            assert len(row.text) <= 200, (section.key, row.term, len(row.text))
            assert len(row.text) >= 30, (section.key, row.term)
            if row.term:
                assert len(row.term) >= 3, (section.key, row.term)


def test_enter_opens_the_day_menu_and_space_selects_the_day():
    """The day cell routes Return/Enter, Menu and Shift+F10 to the day menu and
    Space to a selection (`calendar_day_cell.keyPressEvent`), so the manual
    must not print «انتخاب روز» next to Enter - the wrong keystroke is worse
    than no row at all."""
    keyboard = next(section for section in HELP_SECTIONS
                    if section.key == "keyboard")
    calendar_row = next(row for row in keyboard.rows
                        if row.term == "کار با روز")
    labels = {shortcut.label: shortcut.keys
              for shortcut in calendar_row.shortcuts}
    assert "Enter" in labels["منوی روز"]
    assert "Space" in labels["انتخاب روز"]


def test_the_content_module_carries_no_raw_bidi_controls():
    """Direction is a render-time decision (`utils.display_text`), so the data
    file stays plain text: a hand-typed isolate in the prose would fight the
    helper and depend on someone remembering to close it."""
    for section in HELP_SECTIONS:
        strings = [section.title, section.summary]
        for row in section.rows:
            strings.extend([row.term, row.text])
            strings.extend(shortcut.label for shortcut in row.shortcuts)
            strings.extend(key for shortcut in row.shortcuts
                           for key in shortcut.keys)
        for string in strings:
            assert not (set(string) & BIDI_CONTROLS), (section.key, string)


# --- window ------------------------------------------------------------------


def test_the_rail_lists_every_section_in_order(qtbot):
    window = HelpWindow()
    qtbot.addWidget(window)
    assert window.windowTitle() == HELP_TITLE
    assert window.section_list.count() == len(HELP_SECTIONS)
    assert [window.section_list.item(i).text()
            for i in range(window.section_list.count())] == \
        [section.title for section in HELP_SECTIONS]


def test_the_first_section_is_the_one_on_screen(qtbot):
    """The first section is on screen at boot. No band above the page names it:
    the rail's highlight is the only visible name, and the scroll area carries
    the same name to a screen reader."""
    window = HelpWindow()
    qtbot.addWidget(window)
    assert window.section_list.currentRow() == 0
    assert window.scroll_area.widget() is window._pages[0]
    assert window.scroll_area.accessibleName() == HELP_SECTIONS[0].title
    # Nothing above the page repeats them inside the scroll area.
    texts = [label.text() for label in window._pages[0].findChildren(QLabel)]
    assert HELP_SECTIONS[0].title not in texts
    assert HELP_SECTIONS[0].summary not in texts


def test_choosing_a_section_shows_its_page_and_resets_the_scroll(qtbot):
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    scroll = window.scroll_area.verticalScrollBar()
    scroll.setValue(scroll.maximum())

    window.section_list.setCurrentRow(4)

    assert window.scroll_area.widget() is window._pages[4]
    assert scroll.value() == 0
    # The page that was on screen is kept, not rebuilt: returning to it shows
    # the same widget.
    window.section_list.setCurrentRow(0)
    assert window.scroll_area.widget() is window._pages[0]


def test_every_section_fits_the_page_width(qtbot):
    """No page may need horizontal scrolling: the window is fixed and the
    paragraphs wrap, so any overflow is a layout bug, not a narrow screen."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    viewport = window.scroll_area.viewport()
    for index, section in enumerate(HELP_SECTIONS):
        window.section_list.setCurrentRow(index)
        QApplication.processEvents()
        page = window.scroll_area.widget()
        assert window.scroll_area.horizontalScrollBar().maximum() == 0, section.key
        assert page.minimumSizeHint().width() <= viewport.width(), section.key
        assert page.width() <= viewport.width(), section.key


def test_every_body_renders_within_three_lines(qtbot):
    """The 200-character cap has to hold where the text actually prints: on
    every page, at the card's real width, no body or tip wraps past three
    lines (a fourth line pushed the row under the fold and read as a wall)."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    limit = 3 * window._body_pitch_px
    for index, section in enumerate(HELP_SECTIONS):
        window.section_list.setCurrentRow(index)
        QApplication.processEvents()
        page = window.scroll_area.widget()
        labels = (page.findChildren(QLabel, "HelpBody")
                  + page.findChildren(QLabel, "HelpTipBody"))
        for label in labels:
            assert label.height() <= limit + 2, (
                section.key, label.accessibleName()[:40], label.height(), limit)


def test_the_rail_rows_are_compact_and_fit_without_a_scrollbar(qtbot):
    """A row is its painted line plus the design's 6px padding a side, not a
    share of the column (stretching the nine rows to fill the height spread
    them ~11px apart and read as a stack of boxes); all nine still fit."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    rail = window.section_list
    font = QFont(APP_CONFIG.FONT_FAMILY)
    font.setPixelSize(RAIL_FONT_PX)
    expected = max(RAIL_ITEM_MIN_HEIGHT_PX,
                   QFontMetrics(font).lineSpacing()
                   + 2 * RAIL_ITEM_VERTICAL_PAD_PX)
    assert rail.item(0).sizeHint().height() == expected
    assert rail.visualItemRect(rail.item(0)).height() == expected
    # A stretched row would be at least the column's share.
    assert expected < rail.viewport().height() // rail.count()
    assert rail.verticalScrollBar().maximum() == 0
    last = rail.visualItemRect(rail.item(rail.count() - 1))
    assert last.bottom() <= rail.viewport().height()


def test_tip_rows_render_as_a_callout(qtbot):
    """A tip is a callout on the pages that carry one - the events page explains
    why a recurring event is never auto-deleted, the reminders page why its
    snooze menu narrows."""
    window = HelpWindow()
    qtbot.addWidget(window)
    tip_sections = [(index, [row for row in section.rows if row.tip])
                    for index, section in enumerate(HELP_SECTIONS)]
    tip_sections = [(index, tips) for index, tips in tip_sections if tips]
    assert tip_sections
    for index, tips in tip_sections:
        callouts = window._pages[index].findChildren(QFrame, "HelpTip")
        assert len(callouts) == len(tips), HELP_SECTIONS[index].key
        for callout, tip in zip(callouts, tips):
            badge = callout.findChild(QLabel, "HelpTipBadge")
            assert badge.text() == "نکته"
            body = callout.findChild(QLabel, "HelpTipBody")
            assert tip.text in body.accessibleName()


def _show_keyboard_page(window) -> QWidget:
    index = next(i for i, section in enumerate(HELP_SECTIONS)
                 if section.key == "keyboard")
    window.section_list.setCurrentRow(index)
    QApplication.processEvents()
    QApplication.processEvents()
    return window.scroll_area.widget()


def _cell_span(cell: QWidget):
    grid = cell.parentWidget().findChild(QGridLayout)
    return grid.getItemPosition(grid.indexOf(cell))


def test_a_shortcut_cell_keeps_its_half_of_the_card(qtbot):
    """The grid is two equal halves: a cell whose entry fits keeps half the card
    instead of stretching and stranding its keycap at the far edge. An entry
    too wide for that half spans both columns instead (see the width tests
    below), so only half-width cells answer the halving rule here."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    page = _show_keyboard_page(window)
    cells = page.findChildren(QFrame, "HelpKeyRow")
    assert len(cells) == sum(len(row.shortcuts) for row in HELP_SECTIONS[
        window._current_index].rows)
    for cell in cells:
        card = cell.parentWidget()
        _row, _column, _rowspan, column_span = _cell_span(cell)
        keycaps = cell.findChildren(QLabel, "HelpKeycap")
        assert keycaps
        for keycap in keycaps:
            # The sequence rides an LTR isolate so it cannot be reordered
            # inside the RTL paragraph, while the accessible name stays plain.
            assert keycap.text().startswith("\u2066")
            assert keycap.accessibleName() in SHIPPED_SHORTCUTS
        if column_span == 1:
            assert 0.4 * card.width() <= cell.width() <= 0.6 * card.width()


def test_a_wide_entry_takes_the_whole_card_and_a_fitting_one_keeps_its_half(qtbot):
    """Whether an entry spans both columns is measured from the styled font:
    the key group plus the action label against a half column. «منوی روز»
    carries three alternatives, so its group alone no longer fits half a card;
    «حذف رویداد روز» is long but its single keycap leaves it a half."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    page = _show_keyboard_page(window)
    spans = {}
    for cell in page.findChildren(QFrame, "HelpKeyRow"):
        grid = cell.parentWidget().findChild(QGridLayout)
        _row, _column, _rowspan, column_span = _cell_span(cell)
        keys = cell.findChild(QWidget, "HelpKeyGroup")
        action = cell.findChild(QLabel, "HelpKeyAction")
        margins = cell.layout().contentsMargins()
        half = (grid.geometry().width() - grid.horizontalSpacing()) // 2
        needed = (margins.left() + margins.right()
                  + keys.sizeHint().width() + cell.layout().spacing()
                  + QFontMetrics(action.font()).horizontalAdvance(action.text()))
        if needed > half - KEY_CELL_FIT_SLACK_PX:
            assert column_span == 2, action.text()
            assert cell.width() > half
        else:
            assert column_span == 1, action.text()
        spans[action.text()] = column_span
    assert next(span for text, span in spans.items() if "منوی روز" in text) == 2
    assert next(span for text, span in spans.items()
                if "حذف رویداد روز" in text) == 1
    assert 2 in spans.values()


def test_every_keycap_is_the_same_fixed_height_across_theme_and_section(qtbot):
    """A keycap is one fixed pill: the same height in every section and on
    every theme, so a taller neighbour can never stretch it out of shape."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    original = APP_CONFIG.current_palette
    heights = set()
    try:
        for slug in ("dark", "dracula", "catppuccin_latte", "cobalt2"):
            APP_CONFIG.set_theme(slug)
            window.update_styles()
            QApplication.processEvents()
            for index in range(len(HELP_SECTIONS)):
                window.section_list.setCurrentRow(index)
                QApplication.processEvents()
                QApplication.processEvents()
                page = window.scroll_area.widget()
                for keycap in page.findChildren(QLabel, "HelpKeycap"):
                    assert keycap.minimumHeight() == keycap.maximumHeight(), slug
                    heights.add(keycap.height())
    finally:
        type(APP_CONFIG).current_palette = original
    assert len(heights) == 1


def test_no_shortcut_label_wraps_while_full_width_is_available(qtbot):
    """A label that does not fit its half column makes the entry span both
    columns instead of wrapping. With today's content every label fits beside
    its keys; a future entry too long even for the full card may wrap, but only
    then - and its keycaps stay fixed and centred."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    checked = 0
    for index in range(len(HELP_SECTIONS)):
        window.section_list.setCurrentRow(index)
        QApplication.processEvents()
        QApplication.processEvents()
        page = window.scroll_area.widget()
        for cell in page.findChildren(QFrame, "HelpKeyRow"):
            action = cell.findChild(QLabel, "HelpKeyAction")
            grid = cell.parentWidget().findChild(QGridLayout)
            _row, _column, _rowspan, column_span = _cell_span(cell)
            line = action.fontMetrics().lineSpacing()
            if action.height() > line:
                # Wrapping is only honest when the full card is still too narrow.
                assert column_span == 2, action.text()
                margins = cell.layout().contentsMargins()
                keys = cell.findChild(QWidget, "HelpKeyGroup")
                full = (grid.geometry().width() - margins.left()
                        - margins.right() - keys.sizeHint().width()
                        - cell.layout().spacing())
                assert action.fontMetrics().horizontalAdvance(action.text()) > full, \
                    action.text()
            else:
                checked += 1
    assert checked == sum(len(row.shortcuts) for section in HELP_SECTIONS
                          for row in section.rows)


def test_a_keycap_is_vertically_centred_in_its_cell(qtbot):
    """The fixed pill sits on the row's centre line, not stranded at its top
    when the cell is taller than the key."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    page = _show_keyboard_page(window)
    for cell in page.findChildren(QFrame, "HelpKeyRow"):
        for keycap in cell.findChildren(QLabel, "HelpKeycap"):
            centre = keycap.mapTo(cell, keycap.rect().center()).y()
            assert abs(centre - cell.rect().center().y()) <= 1


def test_shortcut_rows_share_one_height_and_the_card_gap(qtbot):
    """Every row in a grid is as tall as its tallest cell and the next row
    starts exactly the card's 6px gap below it, so the grid reads as one
    aligned table rather than a ragged stack - on every page that carries one."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    checked = 0
    for index in range(len(HELP_SECTIONS)):
        window.section_list.setCurrentRow(index)
        QApplication.processEvents()
        QApplication.processEvents()
        page = window.scroll_area.widget()
        for card in page.findChildren(QFrame, "HelpCard"):
            cells = card.findChildren(QFrame, "HelpKeyRow")
            if not cells:
                continue
            grid = card.findChild(QGridLayout)
            rows = {}
            for cell in cells:
                row = grid.getItemPosition(grid.indexOf(cell))[0]
                rows.setdefault(row, []).append(cell)
            ordered = [rows[row] for row in sorted(rows)]
            for members in ordered:
                assert len({cell.y() for cell in members}) == 1
                assert len({cell.height() for cell in members}) == 1
            for previous, following in zip(ordered, ordered[1:]):
                bottom = max(cell.y() + cell.height() - 1 for cell in previous)
                top = min(cell.y() for cell in following)
                assert top - bottom - 1 == CARD_GAP_PX
            checked += 1
    assert checked == sum(1 for section in HELP_SECTIONS
                          for row in section.rows if row.shortcuts)


def test_an_alternative_group_stays_on_one_line(qtbot):
    """One action may have several equivalent sequences. They render as one
    unbreakable run of keycaps separated by a muted «یا», so an alternative can
    never be split across lines: the group is one widget and every keycap in it
    sits on the same line."""
    shortcut = next(shortcut for section in HELP_SECTIONS
                    for row in section.rows
                    for shortcut in row.shortcuts if len(shortcut.keys) > 1)
    window = HelpWindow()
    qtbot.addWidget(window)
    group = window._build_key_group(shortcut)
    qtbot.addWidget(group)
    group.show()
    QApplication.processEvents()
    keycaps = group.findChildren(QLabel, "HelpKeycap")
    assert [keycap.accessibleName() for keycap in keycaps] == list(shortcut.keys)
    separators = group.findChildren(QLabel, "HelpKeyOr")
    assert len(separators) == len(shortcut.keys) - 1
    assert all(label.text() == "یا" for label in separators)
    assert len({keycap.geometry().top() for keycap in keycaps}) == 1


def test_a_row_with_only_shortcuts_puts_the_grid_under_its_term(qtbot):
    """A keyboard-page surface row has a term and a key grid but no body, so
    the grid follows the term directly - no empty body label leaves a blank
    line between them."""
    section = next(section for section in HELP_SECTIONS
                   if section.key == "keyboard")
    bare = next(row for row in section.rows
                if row.term and not row.text and row.shortcuts)
    window = HelpWindow()
    qtbot.addWidget(window)
    card = window._build_row(bare)
    assert not card.findChildren(QLabel, "HelpBody")
    assert card.findChildren(QFrame, "HelpKeyRow")
    # The term line and the grid are the card's only two layout items.
    assert card.layout().count() == 2


def test_search_indexes_every_alternative_sequence(qtbot):
    """A user who remembers the second key of an action must find it: the
    search indexes each sequence in the tuple, not just the first."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    for query, term in (("shift+f10", "کار با روز"),
                        ("pageup", "حرکت در تقویم")):
        _search(window, query)
        rows = {row.term for _index, _section, row, _match in window._search_hits(query)}
        assert term in rows, query


def test_the_keycap_leads_its_action_on_the_cell_reading_edge(qtbot):
    """A cell is one pair: the key group at the reading edge, its action beside
    it. Built the other way round the two sat at opposite ends of the cell and
    a key read as belonging to whichever label happened to end near it."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    index = next(i for i, section in enumerate(HELP_SECTIONS)
                 if section.key == "keyboard")
    window.section_list.setCurrentRow(index)
    QApplication.processEvents()
    page = window.scroll_area.widget()
    cells = page.findChildren(QFrame, "HelpKeyRow")
    assert cells
    for cell in cells:
        group = cell.findChild(QWidget, "HelpKeyGroup")
        action = cell.findChild(QLabel, "HelpKeyAction")
        # RTL: the reading edge is the right one, so the key group holds it.
        assert group.geometry().right() > action.geometry().right()
        gap = group.geometry().left() - (action.geometry().left()
                                         + action.geometry().width())
        assert gap == cell.layout().spacing()
        assert group.geometry().right() <= cell.width() - cell.layout().contentsMargins().right()


def test_every_pack_lifts_a_keycap_off_its_card():
    """The card is INPUT_BG, so a keycap sharing that fill would be a bare
    string on the card - and on the dark packs the calendar border is the same
    shade again. Every pack must answer a fill and an edge that read."""
    for slug, _name, palette in APP_CONFIG.theme_catalog():
        fill, edge = _keycap_colours(palette)
        assert (contrast_ratio(QColor(fill), QColor(palette["INPUT_BG_COLOR"]))
                > 1.0), slug
        assert contrast_ratio(QColor(fill), QColor(edge)) >= KEYCAP_EDGE_SEPARATION, slug


def test_every_pack_carries_a_readable_tip_badge():
    """«نکته» prints on the tip's own accent wash, not on the page, so its ink
    is floored against that wash (the raw accent lands near 2.7:1 there)."""
    for slug, _name, palette in APP_CONFIG.theme_catalog():
        ground = mix_colors(palette["BACKGROUND_COLOR"],
                            palette["ACCENT_COLOR"], 0.12)
        ink = legible_on(palette["ACCENT_COLOR"], ground, 4.5)
        assert contrast_ratio(QColor(ink), QColor(ground)) >= 4.5, slug


def test_every_pack_keeps_the_body_and_tip_readable():
    """The body prints on the card fill, the summary and placeholder on the
    page and the field, the tip on its accent tint. Body and tip aim for 7:1
    and fall back to the full TEXT_COLOR where the pack cannot reach it; the
    hard floor everywhere is 4.5:1."""
    for slug, _name, palette in APP_CONFIG.theme_catalog():
        fill = palette["INPUT_BG_COLOR"]
        text = palette["TEXT_COLOR"]
        background = palette["BACKGROUND_COLOR"]

        body_ratio = contrast_ratio(QColor(_body_ink(palette)), QColor(fill))
        assert body_ratio >= 4.5, (slug, body_ratio)
        full_on_card = contrast_ratio(QColor(text), QColor(fill))
        if full_on_card >= BODY_TARGET_RATIO:
            assert body_ratio >= BODY_TARGET_RATIO, (slug, body_ratio)

        summary = muted_ink(palette, background)
        assert contrast_ratio(QColor(summary), QColor(background)) >= 4.5, slug
        placeholder = muted_ink(palette, fill)
        assert contrast_ratio(QColor(placeholder), QColor(fill)) >= 4.5, slug

        ground, _tint = _tip_ground(palette)
        tip_ratio = contrast_ratio(QColor(text), QColor(ground))
        assert tip_ratio >= TIP_MIN_RATIO, (slug, tip_ratio)
        full_on_page = contrast_ratio(QColor(text), QColor(background))
        if full_on_page >= TIP_TARGET_RATIO:
            assert tip_ratio >= TIP_TARGET_RATIO, (slug, tip_ratio)


def test_mixed_text_is_isolated_when_the_window_renders_it(qtbot):
    """Latin runs are wrapped in an isolate and the paragraph gets an RTL base
    at render time, so a comma or «» beside a key name cannot jump sides. A
    row with no Latin is left exactly as written."""
    window = HelpWindow()
    qtbot.addWidget(window)
    latin_rows = [row for section in HELP_SECTIONS for row in section.rows
                  if any(ch.isascii() and ch.isalpha() for ch in row.text)]
    assert latin_rows, "the manual should mention at least one Latin token"
    for row in latin_rows:
        html_text = window._body_html(row.text)
        assert "\u2066" in html_text and "\u2069" in html_text, row.term
        assert "\u200f" in html_text, row.term
    for section in HELP_SECTIONS:
        for row in section.rows:
            if not any(ch.isascii() and ch.isalpha() for ch in row.text):
                assert rtl_display_text(row.text) == row.text


def test_a_latin_term_takes_the_reading_edge(qtbot):
    """A Latin-only term (the keyboard page's «Tab») is prefixed with an RLM so
    the RTL paragraph starts at the reading edge, and its token is isolated."""
    window = HelpWindow()
    qtbot.addWidget(window)
    index = next(i for i, section in enumerate(HELP_SECTIONS)
                 if section.key == "keyboard")
    window.section_list.setCurrentRow(index)
    QApplication.processEvents()
    page = window.scroll_area.widget()
    latin_terms = [label for label in page.findChildren(QLabel, "HelpTerm")
                   if label.text().startswith("\u200f")]
    assert latin_terms, "the keyboard page should carry a Latin term"
    for label in latin_terms:
        assert "\u2066" in label.text() and "\u2069" in label.text()


def test_the_body_line_pitch_is_a_whole_pixel_size_not_a_percentage(qtbot):
    """Qt resolves a percentage line-height against the font's natural line
    spacing (about 1.5x its size on Vazirmatn), which tripled the pitch. The
    pitch is now an absolute pixel value derived from the painted font size,
    so the visual line gap tracks the font instead of a magic per-font number."""
    window = HelpWindow()
    qtbot.addWidget(window)
    pitch = window._body_pitch_px
    # 13.5px resolves to pixelSize 14 on this raster; the design is 1.7x.
    assert pitch == round(14 * LINE_PITCH_RATIO)
    html_text = window._body_html("یک خط")
    assert f"line-height:{pitch}px" in html_text
    assert "%" not in html_text


def test_the_card_metrics_are_compact(qtbot):
    """The card geometry and rail padding are the mockup's tighter rhythm: the
    page reads as one set of rows, not a stack of padded boxes."""
    window = HelpWindow()
    qtbot.addWidget(window)
    row = next(row for row in HELP_SECTIONS[0].rows if not row.tip)
    card = window._build_row(row)
    margins = card.layout().contentsMargins()
    assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == \
        (CARD_SIDE_PAD_PX, CARD_VERTICAL_PAD_PX,
         CARD_SIDE_PAD_PX, CARD_VERTICAL_PAD_PX)
    # The keycap grid keeps the same 6px vertical rhythm.
    shortcut_row = next(row for section in HELP_SECTIONS
                        for row in section.rows if row.shortcuts)
    grid = window._build_shortcut_grid(shortcut_row.shortcuts)
    assert grid.verticalSpacing() == 6
    assert RAIL_RADIUS_PX == 10
    assert RAIL_ITEM_PAD_PX == 12
    assert RAIL_ITEM_VERTICAL_PAD_PX == 6
    assert CARD_RADIUS_PX == 12
    assert CARD_GAP_PX == 6


def test_the_page_column_starts_on_the_caption_buttons_line(qtbot):
    """The page column is the scroll area alone: it begins on the window's own
    top margin, level with the caption buttons, and runs to the bottom margin.
    Its first card sits on that line - there is no band above it and no extra
    inset between the glass and the page."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    margin = window.layout().contentsMargins().top()
    button_top = window.title_bar.exit_button.mapTo(window, QPoint(0, 0)).y()
    scroll_top = window.scroll_area.mapTo(window, QPoint(0, 0)).y()
    assert scroll_top == margin == button_top
    # The column fills the window from that line to the bottom margin.
    bottom = window.height() - window.layout().contentsMargins().bottom()
    assert scroll_top + window.scroll_area.height() == bottom
    # The rail keeps the caption row: its search field starts below it.
    search = window.search_frame
    assert search.mapTo(window, QPoint(0, 0)).y() > margin
    # The first card sits on the page's own top line, with no extra gap.
    card = window.scroll_area.widget().findChildren(QFrame, "HelpCard")[0]
    assert card.mapTo(window, QPoint(0, 0)).y() == margin


def test_the_page_band_is_gone_and_the_summary_rides_the_rail(qtbot):
    """No fixed header: the section's one-line summary left the visible band
    and rides the rail row instead - its hover text and its screen-reader
    description - so the manual's prose is still reachable where the reader
    meets the section."""
    window = HelpWindow()
    qtbot.addWidget(window)
    for name in ("page_header", "page_title", "page_summary"):
        assert not hasattr(window, name), name
    assert window.findChildren(QLabel, "HelpPageTitle") == []
    assert window.findChildren(QLabel, "HelpSummary") == []
    for index, section in enumerate(HELP_SECTIONS):
        item = window.section_list.item(index)
        assert item.toolTip() == section.summary, section.key
        assert (item.data(Qt.ItemDataRole.AccessibleDescriptionRole)
                == section.summary), section.key


def test_the_scroll_area_is_named_for_the_page_on_screen(qtbot):
    """With no visible title band, the rail's highlight is the sighted reader's
    name for the page; the scroll area carries the same name to a screen
    reader, and both search outcomes carry the search view's name."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    for index, section in enumerate(HELP_SECTIONS):
        window.section_list.setCurrentRow(index)
        QApplication.processEvents()
        assert window.scroll_area.accessibleName() == section.title, section.key
    _search(window, "ctrl")
    assert window.scroll_area.accessibleName() == RESULTS_ACCESSIBLE_NAME
    _search(window, "zzzz-not-in-the-manual")
    assert window.scroll_area.accessibleName() == RESULTS_ACCESSIBLE_NAME


def test_the_page_edge_fades_only_while_the_page_is_scrolled(qtbot):
    """The page column now ends on the window's own top edge, so a scrolled
    card would be sliced mid-glyph there. A short ground-coloured band softens
    that edge; it is a paint only - no clicks, no layout - and at rest it is
    not up, so the first card keeps its whole top edge."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    longest = max(range(len(HELP_SECTIONS)),
                  key=lambda i: sum(len(row.text) for row in HELP_SECTIONS[i].rows))
    window.section_list.setCurrentRow(longest)
    QApplication.processEvents()
    scroll = window.scroll_area.verticalScrollBar()
    assert scroll.maximum() > 0, "the longest section should scroll"
    assert window.top_fade.isHidden()
    assert window.top_fade.testAttribute(
        Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    scroll.setValue(scroll.maximum() // 2)
    QApplication.processEvents()
    assert window.top_fade.isVisible()
    assert window.top_fade.height() == SCROLL_FADE_HEIGHT_PX
    assert window.top_fade.width() == window.scroll_area.viewport().width()
    assert window.top_fade.y() == 0

    # A section switch lands at the top: the band goes with the scroll.
    window.section_list.setCurrentRow(0)
    QApplication.processEvents()
    assert scroll.value() == 0
    assert window.top_fade.isHidden()


def test_the_blank_caption_space_drags_the_window(qtbot):
    """The caption row is the window's grip now that the page starts on its own
    top margin: the blank space beside the two buttons drags it."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    handle = window.caption_bar
    middle = handle.height() // 2
    blank = next(QPoint(x, middle) for x in range(4, handle.width() - 4, 4)
                 if handle.childAt(QPoint(x, middle)) is None)
    calls = _drag_calls(window, handle, (blank.x(), blank.y()))
    assert calls


def test_the_rail_foot_drags_the_window(qtbot):
    """The rail fills its column to the bottom, and the empty space under the
    last section row is the window's second grip."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    rail = window.section_list
    last = rail.visualItemRect(rail.item(rail.count() - 1))
    foot = QPoint(rail.viewport().width() // 2, last.bottom() + 8)
    assert foot.y() < rail.viewport().height()
    assert not rail.indexAt(foot).isValid()
    calls = _drag_calls(window, rail.viewport(), (foot.x(), foot.y()))
    assert calls


def test_the_page_and_rail_rows_never_start_a_drag(qtbot):
    """Only the two blank grips drag: a press on a card (which propagates up to
    the window when the card ignores it), on a rail row or in the search field
    must leave the window where it stands."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    page = window.scroll_area.widget()
    card = page.findChildren(QFrame, "HelpCard")[0]
    body = card.findChildren(QLabel, "HelpBody")[0]
    rail = window.section_list
    row = rail.visualItemRect(rail.item(2)).center()
    targets = (
        (card, card.rect().center()),
        (body, body.rect().center()),
        (rail.viewport(), row),
        (window.search_input, window.search_input.rect().center()),
    )
    for widget, point in targets:
        calls = _drag_calls(window, widget, (point.x(), point.y()))
        assert calls == [], widget
        assert window._drag_position is None, widget


def test_the_page_clears_the_scroll_track_like_the_event_manager(qtbot):
    """The rail's track hangs out at the glass, so the page keeps the event
    manager's own gutter by it: the track is chrome, not a neighbour. Both
    insets are that window's one constant - the content's bottom pad and the
    track's bottom margin - so the thumb arrives with the last card instead of
    sailing past it. Under this RTL window the track sits on the left."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()

    longest = max(range(len(HELP_SECTIONS)),
                  key=lambda i: sum(len(row.text) for row in HELP_SECTIONS[i].rows))
    window.section_list.setCurrentRow(longest)
    QApplication.processEvents()

    bar = window.scroll_area.verticalScrollBar()
    page = window.scroll_area.widget()
    card = page.findChildren(QFrame, "HelpCard")[0]
    track_edge = bar.mapTo(window, QPoint(0, 0)).x() + bar.width()
    assert card.mapTo(window, QPoint(0, 0)).x() - track_edge == SCROLL_GUTTER_PX
    assert page.layout().contentsMargins().left() == SCROLL_GUTTER_PX
    assert page.layout().contentsMargins().bottom() == SCROLL_BOTTOM_PAD_PX

    # The results view is the same page with other rows on it.
    _search(window, "ctrl")
    results = window.scroll_area.widget()
    row = window._result_rows()[0]
    assert row.mapTo(window, QPoint(0, 0)).x() - track_edge == SCROLL_GUTTER_PX
    assert results.layout().contentsMargins().left() == SCROLL_GUTTER_PX
    assert results.layout().contentsMargins().bottom() == SCROLL_BOTTOM_PAD_PX
    assert f"margin: 0px 0px {SCROLL_BOTTOM_PAD_PX}px 0px" in window.scroll_area.styleSheet()

    # At the bottom the thumb stops level with the last card.
    _search(window, "ا")
    bar = window.scroll_area.verticalScrollBar()
    bar.setValue(bar.maximum())
    QApplication.processEvents()
    rows = window._result_rows()
    viewport = window.scroll_area.viewport()
    viewport_bottom = (viewport.mapTo(window, QPoint(0, 0)).y()
                       + viewport.height())
    last_bottom = rows[-1].mapTo(window, QPoint(0, 0)).y() + rows[-1].height()
    assert viewport_bottom - last_bottom == SCROLL_BOTTOM_PAD_PX


def test_the_section_index_label_is_gone(qtbot):
    """The page opens with its title and one-line summary; the «بخش N از M»
    line above them was removed with the footer navigation that used it."""
    window = HelpWindow()
    qtbot.addWidget(window)
    assert not hasattr(window, "index_label")
    for page in window._pages:
        assert not any("بخش " in label.text() and " از " in label.text()
                       for label in page.findChildren(QLabel))


def test_the_tab_chain_runs_search_rail_page_buttons(qtbot):
    """The removed footer left the walk: search → rail → page → minimize →
    close, with nothing after the page but the window's own buttons."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()

    stops = [window.search_input]
    walker = window.search_input
    for _ in range(60):
        walker = walker.nextInFocusChain()
        if walker is window.search_input:
            break
        if walker.focusPolicy() & Qt.FocusPolicy.TabFocus:
            stops.append(walker)
    assert stops == [
        window.search_input,
        window.section_list,
        window.scroll_area,
        window.title_bar.minimize_button,
        window.title_bar.exit_button,
    ]


# --- search ------------------------------------------------------------------


def test_search_matches_across_sections_and_names_the_section(qtbot):
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    _search(window, "ctrl")

    assert window.scroll_area.widget() is window._results_page
    assert "نتیجه" in window.results_count.text()
    rows = window._result_rows()
    assert rows
    sections = {label.text() for row in rows
                for label in row.findChildren(QLabel, "HelpResultSection")}
    assert len(sections) > 1
    # The count names the same number of rows the view holds.
    assert window.results_count.text().startswith(to_persian_digits(len(rows)))


def test_a_closed_searched_window_is_released():
    """Result cards must not keep a closed help window alive: a lambda that
    captures the window would leave every searched window allocated."""
    window = HelpWindow()
    window.show()
    _search(window, "ctrl")
    assert window._result_rows()
    reference = weakref.ref(window)
    window.close()
    del window
    gc.collect()
    QApplication.processEvents()
    gc.collect()
    assert reference() is None


def test_the_results_count_rides_the_top_of_the_scrolled_results(qtbot):
    """The count is the results page's first row, not a fixed band above the
    column: it scrolls away with the rows it counts. It is a quiet 13px line
    in the body's own colour family."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    _search(window, "ا")
    page = window.scroll_area.widget()
    assert page is window._results_page
    assert page.layout().itemAt(0).widget() is window.results_count
    assert window.results_count.parent() is page
    assert not window.results_count.font().bold()
    assert window.results_count.font().pixelSize() == 13

    scroll = window.scroll_area.verticalScrollBar()
    assert scroll.maximum() > 0
    scroll_top = window.scroll_area.mapTo(window, QPoint(0, 0)).y()
    scroll.setValue(scroll.maximum())
    QApplication.processEvents()
    assert window.results_count.mapTo(window, QPoint(0, 0)).y() < scroll_top

    scroll.setValue(0)
    QApplication.processEvents()
    assert window.results_count.mapTo(window, QPoint(0, 0)).y() == scroll_top


def test_search_folds_persian_and_arabic_letters_and_latin_case(qtbot):
    """A user typing Arabic yeh/kaf on a Persian keyboard must find the same
    page, and a Latin query must ignore case."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    for query in ("يادآوري", "یادآوری", "CTRL", "Ctrl"):
        _search(window, query)
        assert window._search_hits(query), query
        assert window._result_rows()
    # Arabic kaf finds the Persian text that spells the same word with kaf.
    _search(window, "كليد")
    assert window._search_hits("كليد")


def test_a_missing_query_says_so(qtbot):
    """No hit is the empty state, not a results page with one line of text on
    it: the notice names the query, no card is shown, and no count line rides
    the page - the empty state carries the notice alone."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    _search(window, "zzzz-not-in-the-manual")
    assert window.scroll_area.widget() is window._empty_page
    assert not window._empty_page.findChildren(QLabel, "HelpResultsCount")
    assert not window.results_count.isVisible()
    assert window._result_rows() == []
    assert "zzzz-not-in-the-manual" in window.empty_message.text()

def test_clearing_the_query_returns_to_the_current_section(qtbot):
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    window.section_list.setCurrentRow(3)
    _search(window, "ctrl")
    assert window.scroll_area.widget() is window._results_page

    window.search_input.clear()
    QApplication.processEvents()

    assert window._search_active is False
    assert window.scroll_area.widget() is window._pages[3]
    assert window.section_list.currentRow() == 3


def test_clicking_a_result_opens_its_section(qtbot):
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    _search(window, "ctrl")
    row = window._result_rows()[0]
    # The first hit is the converter's copy shortcut, in the dates section.
    qtbot.mouseClick(row, Qt.MouseButton.LeftButton)
    QApplication.processEvents()

    assert window._search_active is False
    assert window.search_input.text() == ""
    assert window.section_list.currentRow() == 1
    assert window.scroll_area.widget() is window._pages[1]


def test_the_keyboard_reaches_every_result_row(qtbot):
    """Results are clickable cards, so they must also be Tab stops: the window's
    published chain ends the scroll area on the minimize button, and without an
    explicit chain no result row was reachable at all."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    _search(window, "ctrl")
    rows = window._result_rows()
    assert len(rows) > 2

    def tab_stops_after(widget):
        stops = []
        walker = widget
        for _ in range(40):
            walker = walker.nextInFocusChain()
            if walker is widget:
                break
            if walker.focusPolicy() & Qt.FocusPolicy.TabFocus:
                stops.append(walker)
        return stops

    chain = tab_stops_after(window.scroll_area)
    assert chain[:len(rows)] == rows
    assert chain[len(rows)] is window.title_bar.minimize_button

    # Leaving the view hands the chain back: no pooled row stays a Tab stop.
    window.search_input.clear()
    QApplication.processEvents()
    assert tab_stops_after(window.scroll_area)[0] is window.title_bar.minimize_button


def test_escape_in_the_search_field_clears_before_it_closes(qtbot):
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    _search(window, "ctrl")
    window.search_input.setFocus()
    QTest.keyClick(window.search_input, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert window.search_input.text() == ""
    assert window._search_active is False
    assert window.isVisible()

    QTest.keyClick(window.search_input, Qt.Key.Key_Escape)
    assert not window.isVisible()


def test_the_matcher_folds_every_spelling_of_one_word():
    """The manual writes «نمی‌شود» and a reader may write «نمی شود» or
    «نمیشود»: matching drops what carries no ink - whitespace and the Unicode
    format characters, the zero-width non-joiner above all - so all three
    spellings become one needle. The letters and the case still fold."""
    spelled = {_normalize(text) for text in ("نمی‌شود", "نمی شود", "نمیشود")}
    assert spelled == {_normalize("نمیشود")}
    assert _normalize("نمی\u00a0شود") == _normalize("نمیشود")
    assert _normalize("نمی\u200bشود") == _normalize("نمیشود")
    assert _normalize("يادآوري") == _normalize("یادآوری")
    assert _normalize("CTRL") == _normalize("ctrl")


def test_a_folded_character_names_the_span_it_came_from():
    """The matched form and the reader's form differ only by what was dropped,
    so every kept character must remember where it sat in the original string:
    that mapping is what paints a match back onto the author's spelling."""
    text = "می شود"
    folded, spans = _fold(text)
    assert folded == "میشود"
    assert len(spans) == len(folded)
    assert [text[start:end] for start, end in spans] == list(folded)
    # The dropped space is inside the run's span, not a character of its own.
    assert spans[1] == (1, 2) and spans[2] == (3, 4)


def test_a_match_across_a_separator_marks_the_word_whole():
    """A word matched across the separator is marked as one run: the ZWNJ (or
    the space) stays inside the wash instead of splitting it, and the run ends
    on the word's own edges - no neighbouring character is dragged in."""
    for text in ("برای این کار نمی‌شود.", "برای این کار نمی شود."):
        marked = _highlight_html(text, _normalize("نمی شود"), "#123456")
        start = marked.index('style="background-color:#123456;">') + len(
            'style="background-color:#123456;">')
        end = marked.index("</span>", start)
        assert marked[start:end] in ("نمی\u200cشود", "نمی شود")


def test_a_character_folded_to_several_is_marked_once():
    """Case folding can expand one source character (ß -> ss); a single-letter
    match inside that expansion marks the source character once, never twice."""
    marked = _highlight_html("Straße", _normalize("s"), "#123456")
    opening = '<span style="background-color:#123456;">'
    assert marked.replace(opening, "").replace("</span>", "") == "Straße"
    assert f"{opening}S</span>" in marked
    assert f"{opening}ß</span>" in marked


def test_search_answers_the_same_wherever_the_word_is_spaced(qtbot):
    """Typed into the field, the three spellings must find the same pages -
    including «یادآوری با تأخیر», whose sentence prints «نمی‌شود»."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    _search(window, "نمی‌شود")
    expected = window._search_hits("نمی‌شود")
    assert expected
    assert any(row.term == "یادآوری با تأخیر"
               for _, _, row, _ in expected)
    assert len(window._result_rows()) == len(expected)
    for query in ("نمی شود", "نمیشود"):
        found = window._search_hits(query)
        assert {(index, id(row)) for index, _, row, _ in found} == {
            (index, id(row)) for index, _, row, _ in expected}, query
        _search(window, query)
        assert len(window._result_rows()) == len(expected), query


def test_an_empty_search_field_puts_its_caret_at_the_right_edge(qtbot):
    """An RTL line edit left to itself starts typing at the visual left. The
    field pins AlignRight|AlignAbsolute with an explicit RTL direction, which
    is the one combination the probe put at the right for empty, Latin and
    Persian text alike - the caret and the placeholder sit at the right edge."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    field = window.search_input
    assert field.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert field.alignment() & Qt.AlignmentFlag.AlignAbsolute
    field.setFocus()
    QApplication.processEvents()
    assert field.text() == ""
    assert field.cursorRect().x() > field.width() // 2


def test_typing_a_latin_character_keeps_the_caret_at_the_right_edge(qtbot):
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    field = window.search_input
    field.setFocus()
    QTest.keyClicks(field, "a")
    QApplication.processEvents()
    assert field.text() == "a"
    assert field.cursorRect().x() > field.width() // 2


def test_the_search_selection_lifts_the_text_off_the_accent(qtbot):
    """The field's fill is transparent, so Qt's default selection drew the
    platform's own highlight. It now selects in the app-wide pair - the pack's
    accent with the ink that reads on it - the same one every other input and
    combo uses."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    palette = APP_CONFIG.get_current_palette()
    field_palette = window.search_input.palette()
    assert (field_palette.color(QPalette.ColorRole.Highlight).name()
            == QColor(palette["ACCENT_COLOR"]).name())
    assert (field_palette.color(QPalette.ColorRole.HighlightedText).name()
            == QColor(palette_on_accent_text(palette)).name())


def test_the_results_rows_are_laid_out_before_the_page_shows(qtbot):
    """The page is measured from its rows the moment it appears, so a row's
    labels must already hold the height their width needs: a first frame that
    measures a word-wrapped label for another width clips every line."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    _search(window, "یادآوری")
    rows = window._result_rows()
    assert rows
    for row in rows:
        for name in ("HelpResultSection", "HelpResultTerm", "HelpResultBody"):
            label = row.findChild(QLabel, name)
            assert label.height() >= label.heightForWidth(label.width()), name


def test_a_hit_in_the_term_quotes_the_body_below_it(qtbot):
    """The term already reads in bold; repeating it as the snippet showed the
    same words twice and pushed the real context out of the result."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    _search(window, "تم سیستم")
    row = window._result_rows()[0]
    term = row.findChild(QLabel, "HelpResultTerm").text()
    snippet = row.findChild(QLabel, "HelpResultBody").text()
    assert "تم سیستم" in term
    assert snippet != term
    assert "روشن یا تاریک" in snippet  # the body's own wording


def test_a_keystroke_waits_for_the_debounce_and_then_renders(qtbot):
    """One letter matches half the manual, so the render waits for the typing
    to pause: a keystroke alone changes nothing on screen, and the timer is
    what puts the results up."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    window.search_input.setText("ctrl")
    assert window._result_rows() == []
    assert window.results_count.text() == ""

    qtbot.wait(SEARCH_DEBOUNCE_MS + 120)
    assert window._result_rows()
    assert window.scroll_area.widget() is window._results_page


def test_the_folded_index_is_built_once_for_every_query(qtbot):
    """Folding every candidate (Arabic/Persian letters, Latin case) per
    keystroke was a pass over the whole manual per letter. The manual does not
    change while the window lives, so the index is built once and re-used."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    assert window._search_index is None

    _search(window, "ctrl")
    index = window._search_index
    assert index
    for query in ("ا", "یادآوری", "e", "zzzz-not-in-the-manual"):
        _search(window, query)
        assert window._search_index is index, query


def test_typing_stays_responsive_on_the_broadest_query(qtbot):
    """The broadest query matched 55 rows; its render used to freeze the window
    for seconds per keystroke. The first render still builds and measures the
    card pool once, and every render after that re-texts cards that already
    exist."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()

    start = time.perf_counter()
    _search(window, "ا")
    cold = (time.perf_counter() - start) * 1000
    assert len(window._result_rows()) > 40
    assert cold < 2000, cold

    warm = []
    for index in range(3):
        text = "ا" if index % 2 == 0 else "ا "
        start = time.perf_counter()
        window.search_input.setText(text)
        window.flush_search()
        QApplication.processEvents()
        warm.append((time.perf_counter() - start) * 1000)
    assert statistics.median(warm) < 150, warm


def test_the_rail_shows_no_selected_row_while_results_stand(qtbot):
    """The rail's highlight is the page the search replaced: leaving it lit
    while the results (or the empty state) stand says the reader is looking at
    a section they are not."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    window.section_list.setCurrentRow(2)
    QApplication.processEvents()

    _search(window, "ctrl")
    assert window.section_list.currentRow() == -1
    assert window.section_list.selectedItems() == []

    _search(window, "zzzz-not-in-the-manual")
    assert window.section_list.currentRow() == -1
    assert window.section_list.selectedItems() == []

    window.search_input.clear()
    QApplication.processEvents()
    assert window.section_list.currentRow() == 2


def test_the_empty_state_is_a_centred_notice_not_an_empty_page(qtbot):
    """What a miss leaves behind reads as an answer, not as a page that failed
    to load: the notice sits in the middle of the whole page column - the full
    height the title band used to take - its headline outweighs the sentence
    under it, no count line rides it, and there is nothing to scroll."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    _search(window, "zzzz-not-in-the-manual")
    page = window.scroll_area.widget()
    assert page is window._empty_page

    margins = page.layout().contentsMargins()
    assert margins.bottom() == 0
    inner = page.rect().adjusted(margins.left(), margins.top(),
                                 -margins.right(), -margins.bottom())
    centre = inner.center()
    for widget in (window.empty_icon, window.empty_title, window.empty_message):
        assert abs(widget.geometry().center().x() - centre.x()) <= 2
    column_centre = (window.empty_icon.geometry().top()
                     + window.empty_message.geometry().bottom()) // 2
    assert abs(column_centre - centre.y()) <= 2

    assert window.empty_title.text() == EMPTY_TITLE_TEXT
    assert (window.empty_title.font().pixelSize()
            > window.empty_message.font().pixelSize())
    assert page.findChildren(QFrame, "HelpResult") == []
    assert not page.findChildren(QLabel, "HelpResultsCount")
    assert window.scroll_area.verticalScrollBar().maximum() == 0


def test_a_long_query_wraps_inside_the_empty_page(qtbot):
    """The echoed query is what makes the notice specific, so it is quoted and
    elided rather than dropped - and it wraps inside the page instead of
    pushing a horizontal scrollbar at the reader."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()

    for query in ("sal" * 40, "یادآوری " * 12):
        _search(window, query)
        page = window.scroll_area.widget()
        assert page is window._empty_page, query
        message = window.empty_message
        assert message.width() <= page.width()
        assert message.height() > message.fontMetrics().height()   # it wrapped
        assert window.scroll_area.horizontalScrollBar().maximum() == 0
        assert "…" in message.text()

    # A Latin query is isolated: its paragraph base and its run cannot merge
    # with the Persian sentence around them.
    _search(window, "sal" * 40)
    assert "\u2066" in window.empty_message.text()
    assert "\u2069" in window.empty_message.text()


def test_every_pack_holds_the_empty_state_ink():
    """The notice prints on the page itself: its mark is a glyph (3:1), its
    sentence is body text (4.5:1) and its headline is the loudest line on the
    page (7:1) - on every pack, not only the stock dark one."""
    for slug, _name, palette in APP_CONFIG.theme_catalog():
        ground = QColor(palette["BACKGROUND_COLOR"])
        assert contrast_ratio(QColor(empty_title_ink(palette)), ground) >= 7.0, slug
        assert contrast_ratio(QColor(_body_ink(palette)), ground) >= 4.5, slug
        assert contrast_ratio(QColor(empty_icon_ink(palette)), ground) >= 3.0, slug


# --- chrome and theme --------------------------------------------------------


def test_the_help_window_paints_the_current_palette(qtbot):
    window = HelpWindow()
    qtbot.addWidget(window)
    original = APP_CONFIG.current_palette
    try:
        other = next(key for key in APP_CONFIG.THEME_CHOICES
                     if key != APP_CONFIG.Theme.SYSTEM
                     and APP_CONFIG._theme_map[key] is not original)
        APP_CONFIG.set_theme(other)
        palette = APP_CONFIG.get_current_palette()
        window.update_styles()

        sheet = window.scroll_area.styleSheet()
        assert palette["INPUT_BG_COLOR"] in sheet
        assert palette["CALENDAR_BORDER_COLOR"] in sheet
        assert legible_on(palette["ACCENT_COLOR"],
                          palette["BACKGROUND_COLOR"], 3.0) in sheet
        assert window.rail_delegate._palette is palette
        assert 'keyboardFocused="true"' in window.section_list.styleSheet()
    finally:
        type(APP_CONFIG).current_palette = original


def test_the_version_reads_at_the_rail_foot(qtbot):
    """The build's version is an occasional question, so it rides the rail's
    foot - the window's bottom-right corner, on the rail's own text column -
    instead of costing the tray menu a row on every open."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    label = window.version_label
    expected = f"نسخه {to_persian_digits(APP_CONFIG.APP_VERSION)}"
    assert label.text() == expected
    assert label.accessibleName() == expected
    assert label.focusPolicy() == Qt.FocusPolicy.NoFocus  # reading matter
    assert label.objectName() == "HelpVersionLabel"

    rail = window.section_list
    right = label.mapTo(window, QPoint(label.width(), 0)).x()
    top = label.mapTo(window, QPoint(0, 0)).y()
    assert right > window.width() // 2  # the reading-start edge of the window
    assert top >= rail.mapTo(window, QPoint(0, rail.height())).y()

    # Centred across the column rather than aligned to its reading edge: the
    # rail's rows are sections the reader picks, and an edge-aligned footer read
    # as one more row.
    assert label.alignment() & Qt.AlignmentFlag.AlignHCenter
    label_centre = label.mapTo(window, QPoint(label.width() // 2, 0)).x()
    rail_centre = rail.mapTo(window, QPoint(rail.width() // 2, 0)).x()
    assert abs(label_centre - rail_centre) <= 2

    palette = APP_CONFIG.get_current_palette()
    assert muted_ink(palette, palette["BACKGROUND_COLOR"]) in label.styleSheet()
    assert "font-size: 11px" in label.styleSheet()


def test_the_window_starts_on_its_body_not_on_a_control(qtbot):
    """Tab enters at the search field; the window owns the first focus so no
    control opens already ringed."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(10)
    assert window.focusPolicy() == Qt.FocusPolicy.ClickFocus
    assert QApplication.focusWidget() is not window.search_input


def test_the_section_rail_rings_for_the_keyboard_only(qtbot):
    """The rail's outline is the shared keyboard gate: a Tab arrival paints it,
    the pointer driving the list does not."""
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    rail = window.section_list
    rail.clearFocus()
    rail.setFocus(Qt.FocusReason.TabFocusReason)
    assert rail.property("keyboardFocused") is True
    assert 'keyboardFocused="true"' in rail.styleSheet()

    QTest.mouseClick(rail.viewport(), Qt.MouseButton.LeftButton,
                     pos=rail.visualItemRect(rail.item(0)).center())
    assert rail.property("keyboardFocused") is False


def test_escape_closes_the_help_window(qtbot):
    window = HelpWindow()
    qtbot.addWidget(window)
    window.show()
    QApplication.setActiveWindow(window)
    QTest.keyClick(window, Qt.Key.Key_Escape)
    assert not window.isVisible()


def test_an_applied_theme_restyles_an_open_help_window(tray, monkeypatch):
    """The controller's theme pass walks every open tool window; a help window
    left out would keep the previous pack's ink until it was reopened."""
    tray._open_help()
    window = tray.help_window
    assert window is not None
    window.show()
    calls = []
    monkeypatch.setattr(window, "update_styles", lambda: calls.append(1))
    tray._apply_theme()
    assert calls == [1]


# --- doors -------------------------------------------------------------------


def test_the_tray_row_opens_the_same_window(tray, qtbot):
    menu = tray.contextMenu()
    menu.popup(menu.pos())
    qtbot.wait(20)
    row = next(action.defaultWidget() for action in menu.actions()
               if hasattr(action, "defaultWidget")
               and getattr(action.defaultWidget(), "label", None) is not None
               and action.defaultWidget().label.text() == "راهنما")
    try:
        assert menu.isVisible()
        QTest.mouseClick(row, Qt.MouseButton.LeftButton,
                         pos=row.rect().center())
        # close_menu_then defers the open past the menu's dismissal.
        assert tray.help_window is None
        qtbot.wait(160)
        assert tray.help_window is not None
        assert tray.help_window.isVisible()
    finally:
        menu.close()


def test_f1_opens_the_help_window_from_the_calendar(tray, qtbot):
    tray.calendar_widget.show()
    QApplication.setActiveWindow(tray.calendar_widget)
    qtbot.wait(20)
    QTest.keyClick(tray.calendar_widget, Qt.Key.Key_F1)
    assert tray.help_window is not None
    assert tray.help_window.isVisible()
    # F1 is a door, not a toggle: a second press raises the same window.
    window = tray.help_window
    QTest.keyClick(tray.calendar_widget, Qt.Key.Key_F1)
    assert tray.help_window is window


def test_f1_works_before_the_popup_was_ever_shown(tray, qtbot):
    """A boot that never opened the popup must still answer F1.

    This is the regression a QShortcut could not cover: one parented to a
    widget whose window has never been shown is not in Qt's shortcut map, and
    the calendar is a popup that only appears on the first tray click.
    """
    tray._open_event_manager()
    manager = tray.event_manager_window
    assert not tray.calendar_widget.isVisible()  # the premise: never opened
    QApplication.setActiveWindow(manager)
    qtbot.wait(20)
    QTest.keyClick(manager, Qt.Key.Key_F1)
    assert tray.help_window is not None
    assert tray.help_window.isVisible()


def test_f1_stays_out_of_a_modal_ask(tray, qtbot):
    """The manual is not the ask's child: opening it over a modal card would
    put the help window behind a dialog that blocks it."""
    from ui.widgets.confirm_dialog import ConfirmDialog

    dialog = ConfirmDialog(None, "بروزرسانی", "نسخه تازه‌ای هست. دانلود شود؟")
    dialog.show()
    try:
        qtbot.wait(20)
        QTest.keyClick(dialog, Qt.Key.Key_F1)
        assert tray.help_window is None
    finally:
        dialog.reject()
