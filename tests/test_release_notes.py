"""The update offer's changelog block.

A release body reaches the app as ``update_checker.release_notes_excerpt``'s
structured plain text, and this module turns that structure into the typography
the offer shows: section captions, quiet commit kinds, and the change itself in
the primary ink. The reader's complaint was that the notes read "bland" - every
row the same weight with a hundred characters of metadata crowding it - so the
levels are what is pinned here, not just the presence of the text.
"""
import pytest

from PySide6.QtGui import QColor

from config import APP_CONFIG, THEMES
from ui.widgets.confirm_dialog import ConfirmDialog
from ui.widgets.release_notes import (BULLET_INDENT_PX, CAPTION_FONT_PX,
                                      release_notes_html)
from utils.display_text import PDI, RLI
from utils.ui_helpers import contrast_ratio, legible_on, muted_ink

# One release body, in the shape the app's own generated notes take: a section
# heading, a commit subject with its kind and GitHub trailer, a bullet with no
# trailer, a publisher's closing paragraph.
NOTES = (
    "# What's Changed\n"
    "- fix(update): report a rate limit as a pause by @someone in #42\n"
    "- A plain change with no trailer\n"
    "# Updating\n"
    "- Portable copy: replace the folder")

PALETTE = THEMES["dark"]


def test_a_bold_lead_in_is_the_accent_and_never_shown_as_markup():
    """The release's own ``**…**`` names what a row is about, so it survives
    the excerpt as a level: painted in the accent and bold, with the markers
    themselves never reaching the reader."""
    html = release_notes_html("- **Event manager**: browse your events", PALETTE)
    accent = legible_on(PALETTE["ACCENT_COLOR"], PALETTE["INPUT_BG_COLOR"], 4.5)
    assert "**" not in html
    assert f'color:{accent}; font-weight:bold;">Event manager<' in html
    # The sentence beside it stays the primary ink, at the body weight.
    assert f'color:{PALETTE["TEXT_COLOR"]};">: browse your events' in html


def test_a_stray_marker_marks_nothing():
    """An unbalanced ``**`` is a character the publisher typed, not a promise:
    it is dropped rather than shown or left to bold the rest of the block."""
    html = release_notes_html("- a **stray run", PALETTE)
    assert "**" not in html and "stray run" in html


def test_a_persian_phrase_in_a_row_keeps_its_own_direction():
    """The block reads in English, left to right, so a release that quotes the
    app's Persian wording hands each phrase its own direction - guillemets and
    brackets included. Left to the surrounding sentence they were resolved
    LTR: «بدون تکرار» painted as «»بدون تکرار and a closing parenthesis pointed
    the wrong way."""
    html = release_notes_html(
        "- **Recurring events** («بدون تکرار» «ماهانه» or «سالانه»)", PALETTE)
    assert f"{RLI}(«بدون تکرار» «ماهانه»{PDI}" in html
    assert f"{RLI}«سالانه»){PDI}" in html
    # The conjunction between them is the release's own English, untouched.
    assert f"{PDI} or {RLI}" in html


def test_a_caption_carrying_persian_is_isolated_like_a_row():
    html = release_notes_html("# Portable install (نسخه همراه)", PALETTE)
    assert f"{RLI}(نسخه همراه){PDI}" in html


def test_the_caption_outranks_the_body_size():
    """The caption is BIGGER than the change rows, not merely bold: at the body
    size (11px before this) the eye read a section name as one more row."""
    assert CAPTION_FONT_PX > 13


def test_headings_become_captions_and_bullets_become_rows():
    html = release_notes_html(NOTES, PALETTE)
    assert "What's Changed" in html and "Updating" in html
    # A caption is its own small bold row - the section names are not bullets.
    assert html.count(f"font-size:{CAPTION_FONT_PX}px; font-weight:bold") == 2
    # Every bullet carries the block's own marker, not the class's «•».
    assert html.count("&#8226;") == 3
    assert "•" not in html


def test_bullets_hang_indented_so_wrapped_lines_line_up():
    """A wrapped change lines up under the first word, not under the marker:
    that is a hanging indent, and it is what makes a long row read as one
    item instead of two."""
    html = release_notes_html(NOTES, PALETTE)
    assert f"margin-left:{BULLET_INDENT_PX}px; text-indent:-{BULLET_INDENT_PX}px" in html


def test_the_commit_kind_and_the_github_trailer_are_quieter():
    """The subject leads. ``fix(update):`` is bold in the accent, the
    ``by @someone in #42`` trailer is muted - both are qualifiers, and at the
    primary ink they crowded the sentence a reader actually wants."""
    html = release_notes_html(NOTES, PALETTE)
    muted = muted_ink(PALETTE, PALETTE["INPUT_BG_COLOR"])
    assert "fix(update):" in html
    assert "by @someone in #42</span>" in html
    assert f"color:{muted};" in html
    # The kind is bold, the subject is the primary ink.
    assert "font-weight:bold;\">fix(update):" in html
    assert f"color:{PALETTE['TEXT_COLOR']};\">report a rate limit as a pause" in html


def test_a_plain_paragraph_keeps_the_primary_ink_and_no_marker():
    """A publisher's closing prose is not a change: marking it with a bullet
    would misquote the release."""
    html = release_notes_html("The same list rides this release as SHA256SUMS.txt.",
                              PALETTE)
    assert "&#8226;" not in html
    assert f"color:{PALETTE['TEXT_COLOR']};" in html


def test_a_truncation_row_is_quiet_and_carries_no_marker():
    html = release_notes_html("# Section\n…", PALETTE)
    assert "…" in html
    assert "&#8226;" not in html


def test_release_text_is_escaped_not_interpreted():
    """The notes are a publisher's text, never markup the app trusts: an angle
    bracket in a release body must show as a character."""
    html = release_notes_html("- add <b>bold</b> & <script>x</script>", PALETTE)
    assert "<b>" not in html and "<script>" not in html
    assert "&lt;b&gt;" in html and "&amp;" in html


def test_empty_notes_render_nothing():
    assert release_notes_html("", PALETTE) == ""
    assert release_notes_html(None, PALETTE) == ""


def test_every_pack_keeps_the_captions_readable():
    """The caption is small bold text on the box's own fill, and the muted
    trailer is body text there: both take the text-sized floor, on every
    registered pack rather than only the stock dark one."""
    for key, palette in THEMES.items():
        html = release_notes_html(NOTES, palette)
        ground = QColor(palette["INPUT_BG_COLOR"])
        for ink in (palette["TEXT_COLOR"],
                    muted_ink(palette, palette["INPUT_BG_COLOR"]),
                    *_inks_of(html)):
            assert contrast_ratio(QColor(ink), ground) >= 3.0, (key, ink)
        assert contrast_ratio(
            QColor(_inks_of(html)[0]), ground) >= 4.5, (key, _inks_of(html)[0])


def _inks_of(html):
    """The colours the block actually painted, in document order."""
    colors = []
    marker = "color:"
    index = 0
    while True:
        found = html.find(marker, index)
        if found < 0:
            return colors
        end = html.find(";", found)
        colors.append(html[found + len(marker):end].strip())
        index = end


# --- the offer card -------------------------------------------------------------


def test_the_offer_renders_the_notes_as_rich_text(qtbot):
    """The card's detail box asks the renderer for the block instead of showing
    the excerpt's own markers."""
    dialog = ConfirmDialog(None, "بروزرسانی جدید", "message", detail=NOTES,
                           detail_ltr=True, detail_rich=True,
                           detail_max_lines=10,
                           actions=[("دانلود", "accent"), ("بعداً", "ghost")])
    qtbot.addWidget(dialog)
    try:
        dialog._refit()
        assert "&#8226;" in dialog.detail_label.text()
        assert "# What's Changed" not in dialog.detail_label.text()
    finally:
        dialog.close()


def test_a_plain_detail_is_never_interpreted(qtbot):
    """An event preview stays literal: a user's own «<b>» must not become bold
    just because the offer's box learned to render rich text."""
    dialog = ConfirmDialog(None, "حذف", "message", detail="<b>my event</b>")
    qtbot.addWidget(dialog)
    try:
        dialog._refit()
        assert dialog.detail_label.textFormat().name == "PlainText"
        assert dialog.detail_label.text() == "<b>my event</b>"
    finally:
        dialog.close()


@pytest.mark.parametrize("theme", ["dark", "catppuccin_latte"])
def test_the_offer_re_renders_its_notes_on_a_theme_change(theme, qtbot, tray):
    """A theme applied while the offer is up re-inks the changelog: the block is
    rendered from the live palette, not frozen at construction."""
    tray._gallery_commit_theme("dark")
    dialog = ConfirmDialog(None, "بروزرسانی جدید", "message", detail=NOTES,
                           detail_ltr=True, detail_rich=True,
                           actions=[("دانلود", "accent"), ("بعداً", "ghost")])
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        before = dialog.detail_label.text()
        tray._gallery_commit_theme(theme)
        dialog.update_styles()
        after = dialog.detail_label.text()
        assert "&#8226;" in after
        if theme != "dark":
            assert after != before
            palette = APP_CONFIG.get_current_palette()
            assert muted_ink(palette, palette["INPUT_BG_COLOR"]) in after
    finally:
        dialog.close()
