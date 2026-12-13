"""
Release Notes Block
-------------------

The update offer's changelog, laid out so it can be skimmed.

A release body reaches the app as the checker's structured excerpt
(``core.update_checker.release_notes_excerpt``): section headings marked with
``# `` and list items with ``- ``. Rendered as one flat paragraph it reads as a
wall - every row the same weight, no sections, and a hundred characters of
metadata crowding each change's own words. That is the shape a reader described
as "bland", and it is entirely a matter of typography, not of content.

This module is the one owner of that typography. Four levels, in the order the
eye should take them:

- a section caption (accent ink, larger than the rows, bold, with its own
  breathing room)
- what a row is about - the release's own bold lead-in («**Event manager**») -
  in the accent and bold, so a long list can be scanned by its terms
- the change itself, in the primary ink
- what only qualifies it - the commit kind (``fix(update):``) and the GitHub
  trailer (``by @someone in #12``) - in quieter inks, so the sentence a reader
  wants stays dominant

It is a pure function of (text, palette), which keeps the card free of layout
detail and lets the levels be tested without a window.
"""
import re
from html import escape

from core.update_checker import (NOTES_BULLET_MARK, NOTES_HEADING_MARK,
                                RELEASE_NOTE_PREFIX_RE)
from utils.display_text import isolate_rtl
from utils.ui_helpers import legible_on, muted_ink

# The caption's own size, deliberately above the change rows' 13px: a section
# name is a stop on the way down the list, and at the body size (or under it)
# the eye read it as one more row in the list.
CAPTION_FONT_PX = 14
# A bold run inside a row ("**Event manager** (مدیریت رویدادها): …"): the
# release's own emphasis, which names what the row is about.
_STRONG_RE = re.compile(r"\*\*(.+?)\*\*")
# The hanging indent a bullet's wrapped lines align to, in the box's own pixels.
BULLET_INDENT_PX = 14
# Space above a section caption: the gap that makes a heading read as a heading
# rather than as one more row in the list.
CAPTION_SPACE_PX = 10
# Space between the block's own rows. Small on purpose - a changelog is one
# list, and loose rows read as separate paragraphs.
ROW_SPACE_PX = 2
# The GitHub trailer on an auto-generated note ("by @someone in #12"): every
# character of it is metadata, and muting it is what lets the subject lead.
_TRAILING_REFERENCE_RE = re.compile(
    r"^(?P<body>.+?)\s+by\s+@(?P<author>[A-Za-z0-9-]+)\s+in\s+(?P<ref>#\d+)$")
# The one row that only says the list continues is not a bullet of its own.
_ELLIPSIS = "…"


def _split_kind(text: str):
    """``(kind_prefix, rest)`` for a commit-subject row, or ``("", text)``."""
    match = RELEASE_NOTE_PREFIX_RE.match(text)
    if not match:
        return "", text
    end = match.start("text")
    return text[:end].strip(), text[end:].strip()


def _split_reference(text: str):
    """``(subject, reference)`` for an auto-generated note's GitHub trailer."""
    match = _TRAILING_REFERENCE_RE.match(text)
    if not match:
        return text, ""
    return (match.group("body").strip(),
            text[match.end("body"):].strip())


def _inline_html(text: str, ink: str, strong_ink: str) -> str:
    """One run of a release's words: escaped, its bold lead-ins kept.

    The excerpt leaves emphasis in place as ``**…**`` (see
    ``release_notes_html``'s own note); this is where it becomes typography. A
    stray marker marks nothing and is dropped, so the text is never shown its
    own markup.

    Every run is prepared for the block's English base direction first: a
    release that quotes the app's Persian wording ("«بدون تکرار» «ماهانه» or
    «سالانه»") would otherwise have that wording's guillemets and parentheses
    resolved by the surrounding sentence and scatter across the row.
    """
    parts = []
    position = 0
    for match in _STRONG_RE.finditer(text):
        plain = text[position:match.start()].replace("**", "")
        if plain:
            parts.append(f'<span style="color:{ink};">'
                         f'{escape(isolate_rtl(plain), quote=False)}</span>')
        parts.append(f'<span style="color:{strong_ink}; font-weight:bold;">'
                     f'{escape(isolate_rtl(match.group(1)), quote=False)}</span>')
        position = match.end()
    tail = text[position:].replace("**", "")
    if tail:
        parts.append(f'<span style="color:{ink};">'
                     f'{escape(isolate_rtl(tail), quote=False)}</span>')
    return "".join(parts)


def _row_html(text: str, inks: dict) -> str:
    """One bullet's own line: the change dominant, its qualifiers quiet."""
    kind, rest = _split_kind(text)
    subject, reference = _split_reference(rest)
    parts = []
    bullet = (f'<span style="color:{inks["kind"]};">'
              f'&#8226;&#160;&#160;</span>')
    if kind:
        parts.append(f'<span style="color:{inks["kind"]}; font-weight:bold;">'
                     f'{escape(kind, quote=False)}</span>&#160;')
    parts.append(_inline_html(subject, inks["ink"], inks["strong"]))
    if reference:
        parts.append(f'<span style="color:{inks["muted"]};">&#160;&#160;'
                     f'{escape(reference, quote=False)}</span>')
    return (f'<p style="margin-top:{ROW_SPACE_PX}px; margin-bottom:{ROW_SPACE_PX}px; '
            f'margin-left:{BULLET_INDENT_PX}px; text-indent:-{BULLET_INDENT_PX}px;">'
            f'{bullet}{"".join(parts)}</p>')


def release_notes_html(text: str, palette: dict) -> str:
    """The notes excerpt as the offer's rich-text block ("" when empty).

    Every row is a block of its own: caption rows carry the section names and
    the space that separates sections, bullet rows carry the changes with their
    own markers and hanging indent. Text that is neither (a publisher's closing
    paragraph) keeps the primary ink and no marker - it is prose, and marking it
    as a change would misquote the release.
    """
    source = str(text or "").strip()
    if not source:
        return ""
    ground = palette["INPUT_BG_COLOR"]
    inks = {
        "ink": palette["TEXT_COLOR"],
        # A caption is small bold text on the box's own fill, so it takes the
        # text-sized floor off that fill instead of the accent's raw
        # button-fill hue (which lands near 2:1 on the darker packs).
        "caption": legible_on(palette["ACCENT_COLOR"], ground, 4.5),
        # A row's own bold lead-in is the same promise at body size: the accent,
        # floored as body text. It is what makes «Event manager» / «Recurring
        # events» scannable down the list.
        "strong": legible_on(palette["ACCENT_COLOR"], ground, 4.5),
        "kind": legible_on(palette["ACCENT_COLOR"], ground, 3.0),
        "muted": muted_ink(palette, ground),
    }
    blocks = []
    for row in source.split("\n"):
        row = row.strip()
        if not row:
            continue
        if row.startswith(NOTES_HEADING_MARK):
            caption = row[len(NOTES_HEADING_MARK):].strip()
            if not caption:
                continue
            space = CAPTION_SPACE_PX if blocks else 0
            blocks.append(
                f'<p style="margin-top:{space}px; margin-bottom:{ROW_SPACE_PX}px;">'
                f'<span style="color:{inks["caption"]}; font-size:{CAPTION_FONT_PX}px;'
                f' font-weight:bold;">{escape(isolate_rtl(caption), quote=False)}</span></p>')
            continue
        if row.startswith(NOTES_BULLET_MARK):
            change = row[len(NOTES_BULLET_MARK):].strip()
            if change:
                blocks.append(_row_html(change, inks))
            continue
        if set(row) <= set("…."):
            blocks.append(
                f'<p style="margin-top:{ROW_SPACE_PX}px; margin-bottom:{ROW_SPACE_PX}px;">'
                f'<span style="color:{inks["muted"]};">{_ELLIPSIS}</span></p>')
            continue
        # A publisher's own paragraph: prose the release wrote, kept unmarked.
        blocks.append(
            f'<p style="margin-top:{ROW_SPACE_PX}px; margin-bottom:{ROW_SPACE_PX}px;">'
            f'{_inline_html(row, inks["ink"], inks["strong"])}</p>')
    return "\n".join(blocks)
