"""
Display Text
------------

The one place mixed Persian/Latin text is prepared for an RTL surface.

A Latin token inside a Persian sentence has no isolation, so the neutral
characters around it - the guillemets, comma, colon, parentheses, the full
stop - resolve next to it in the wrong direction: «Esc,» reads with its comma
on the wrong side, and a Latin phrase's words come back in reverse. The fix is
Unicode's own isolation: every Latin run gets LRI…PDI, and the paragraph gets
an RTL base through a leading RLM (an RLI…PDI around the whole string does NOT
give the paragraph a base - the outer isolate hides its content from the
paragraph-direction rule, and Qt then falls back to LTR; an RLM is a strong
RTL character outside every isolate, so it does).

Qt-free and dependency-free on purpose: the content module must stay clean
data, and the window applies this at render time.
"""
import re
from typing import List, Tuple

LRI = "\u2066"  # left-to-right isolate
PDI = "\u2069"  # pop directional isolate
RLM = "\u200f"  # right-to-left mark
LRM = "\u200e"  # left-to-right mark

# Any bidi control already in the string means it was prepared (by this module
# or by a caller that spelled its own isolates): re-preparing would nest
# isolates and break the pairing, so it is left alone.
BIDI_CONTROLS = frozenset("\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
                          "\u2066\u2067\u2068\u2069")

# The joiners that belong to a token: ``Ctrl+Shift+C``, ``Notification.Reminder``,
# ``shamsitray.log``, ``SHA-256``, ``MM/DD/YYYY``, a Windows path.
_JOINERS = "+._/\\-"
# A space only continues a run when more token material follows it, so
# ``ShamsiTray Portable`` (one name) stays one run while ``Esc همیشه`` splits.
_SPACE_GAP = re.compile(r" +(?=[A-Za-z0-9" + re.escape(_JOINERS) + "])")
# A comma inside a date format such as ``Mon DD, YYYY`` joins the two Latin
# pieces; a trailing ``Esc,`` keeps the comma outside the isolate.
_COMMA_GAP = re.compile(r", *(?=[A-Za-z0-9])")


def latin_runs(text: str) -> List[Tuple[int, int]]:
    """The ``(start, end)`` intervals of the Latin/ASCII tokens in ``text``.

    A run opens on an ASCII letter or digit and continues over letters,
    digits, the joiners above, spaces that are followed by more of the same,
    and a comma followed by more token material - so a two-word Latin name or
    a date format reads as one token while a Latin word followed by Persian
    text ends there. A trailing joiner or comma stays outside the run:
    ``«Esc,»`` isolates ``Esc`` and leaves the comma to the paragraph.
    """
    runs: List[Tuple[int, int]] = []
    position = 0
    length = len(text)
    while position < length:
        if not text[position].isascii() or not text[position].isalnum():
            position += 1
            continue
        end = position + 1
        while end < length:
            char = text[end]
            if char.isascii() and (char.isalnum() or char in _JOINERS):
                end += 1
                continue
            if char == ",":
                comma_gap = _COMMA_GAP.match(text, end)
                if comma_gap:
                    end = comma_gap.end()
                    continue
            if char == " " and _SPACE_GAP.match(text, end):
                end = _SPACE_GAP.match(text, end).end()
                continue
            break
        while end > position + 1 and text[end - 1] in _JOINERS:
            end -= 1
        runs.append((position, end))
        position = end
    return runs


def isolate_latin(text: str) -> str:
    """``text`` with every Latin run wrapped in LRI…PDI and nothing else."""
    runs = latin_runs(text)
    if not runs:
        return text
    pieces: List[str] = []
    cursor = 0
    for start, end in runs:
        pieces.append(text[cursor:start])
        pieces.append(f"{LRI}{text[start:end]}{PDI}")
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def rtl_display_text(text: str) -> str:
    """``text`` as an RTL surface must show it: RTL base, Latin runs isolated.

    Text with no Latin in it is returned unchanged - it already resolves to
    RTL from its own letters, and it is what the accessible names and the
    search index are built from. Text that already carries bidi controls is
    returned unchanged too, which is what makes the function idempotent and
    keeps every isolate pair balanced.
    """
    if not text or not latin_runs(text):
        return text
    if any(char in BIDI_CONTROLS for char in text):
        return text
    return RLM + isolate_latin(text)


def direction_mark(rtl: bool) -> str:
    """The zero-width mark that pins a paragraph base to one direction.

    A caption or row that opens on weak characters - digits, punctuation, a
    checklist dot - leaves its paragraph direction to the first strong
    character, and the platform's guess reads the words before the number.
    Leading a display string with the matching mark makes the base explicit;
    it carries no ink, so a label laid out in an explicitly directed widget
    renders identically with or without it.

    The mark is display-only: accessible names, clipboard payloads and
    logical comparisons read the unmarked wording (``strip_marks``).
    """
    return RLM if rtl else LRM


def strip_marks(text: str) -> str:
    """``text`` without the bidi controls a display form may carry.

    The counterpart of every mark this module and its callers insert: a
    sentence, an accessible name or a test compares the wording itself, and
    a zero-width control in it is noise a screen reader may or may not
    ignore. Strips isolates too, so a string prepared by
    ``rtl_display_text`` can be read as plain wording.
    """
    if not text:
        return text
    return "".join(char for char in text if char not in BIDI_CONTROLS)
