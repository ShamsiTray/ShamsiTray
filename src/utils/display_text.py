"""
Display Text
------------

The one place mixed Persian/Latin text is prepared for the surface that shows
it, in either direction.

A Latin token inside a Persian sentence has no isolation, so the neutral
characters around it - the guillemets, comma, colon, parentheses, the full
stop - resolve next to it in the wrong direction: «Esc,» reads with its comma
on the wrong side, and a Latin phrase's words come back in reverse. The fix is
Unicode's own isolation: every Latin run gets LRI…PDI, and the paragraph gets
an RTL base through a leading RLM (an RLI…PDI around the whole string does NOT
give the paragraph a base - the outer isolate hides its content from the
paragraph-direction rule, and Qt then falls back to LTR; an RLM is a strong
RTL character outside every isolate, so it does).

The same problem runs the other way, and so does the fix: a Persian phrase
inside an English sentence (the release notes) gets RLI…PDI, and a caption
whose painter forces a left-to-right paragraph - a styled ``QPushButton`` is
one - gets the whole string in an RTL isolate. Those two are ``isolate_rtl``
and ``rtl_base_text``.

Qt-free and dependency-free on purpose: the content module must stay clean
data, and the window applies this at render time.
"""
import re
import unicodedata
from typing import List, Tuple

LRI = "\u2066"  # left-to-right isolate
RLI = "\u2067"  # right-to-left isolate
PDI = "\u2069"  # pop directional isolate
RLM = "\u200f"  # right-to-left mark
LRM = "\u200e"  # left-to-right mark

# The scripts whose letters carry a direction of their own; everything else
# (spacing, punctuation, digits, symbols) is neutral and takes the direction of
# the text around it.
_RTL_BIDI_CLASSES = frozenset({"R", "AL"})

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


def is_rtl_letter(char: str) -> bool:
    """True when ``char`` is a letter of a right-to-left script."""
    return unicodedata.bidirectional(char) in _RTL_BIDI_CLASSES


def _rtl_run_stop(char: str) -> bool:
    """True when ``char`` ends an RTL phrase.

    ASCII alphanumerics are the surrounding English sentence's own material;
    Persian letters and Persian digits are the phrase's, so they never end it.
    An ASCII digit does: appending the «10» of «10 minutes» to a Persian phrase
    would move the number to the phrase's far side.
    """
    return char.isascii() and char.isalnum()


# What a phrase's edge may lose to the surrounding sentence: its spacing, and
# the ASCII sentence punctuation that belongs to the LTR sentence it sits in. A
# bracket or a quotation mark stays (the phrase opened it and closes it), and so
# does the Persian comma and semicolon - those are the phrase's own ink.
_EDGE_TRIM = " \t\u00a0.,;:!?…-–—"


def rtl_runs(text: str) -> List[Tuple[int, int]]:
    """The ``(start, end)`` intervals of the RTL phrases in ``text``.

    A phrase is anchored on an RTL letter and grows over everything that is not
    the text around it, then loses the spacing and sentence punctuation at its
    two ends. Neutral characters are what must stay INSIDE it: the parentheses
    of «(مدیریت رویدادها)» and the guillemets of «بدون تکرار» are resolved
    against whichever direction owns them, and left outside an RTL context they
    scatter («بدون تکرار» came back as «»بدون تکرار). Two Persian phrases
    separated by nothing but spacing therefore form ONE phrase, which is also
    how they read: the right-hand one first.
    """
    runs: List[Tuple[int, int]] = []
    position = 0
    length = len(text)
    while position < length:
        if not is_rtl_letter(text[position]):
            position += 1
            continue
        start = position
        while (start > 0 and not is_rtl_letter(text[start - 1])
               and not _rtl_run_stop(text[start - 1])):
            start -= 1
        while start < position and text[start] in _EDGE_TRIM:
            start += 1
        end = position + 1
        while end < length and not _rtl_run_stop(text[end]):
            end += 1
        while end > position and text[end - 1] in _EDGE_TRIM:
            end -= 1
        runs.append((start, end))
        position = end
    return runs


def isolate_rtl(text: str) -> str:
    """``text`` with every RTL phrase wrapped in RLI…PDI, for an LTR surface.

    The inverse of ``isolate_latin``: release notes are published in English
    and read left to right, so a Persian phrase inside one needs a direction of
    its own rather than the paragraph's - and so does a row that is Persian end
    to end, because an inline span takes the PARAGRAPH's base, not its own
    first strong character. See ``rtl_runs`` for what a phrase owns. Text with
    no RTL letter, or text that already carries bidi controls (and so was
    prepared already, by this module or by the publisher), comes back
    untouched.
    """
    if not text:
        return text
    runs = rtl_runs(text)
    if not runs:
        return text
    if any(char in BIDI_CONTROLS for char in text):
        return text
    pieces: List[str] = []
    cursor = 0
    for start, end in runs:
        pieces.append(text[cursor:start])
        pieces.append(f"{RLI}{text[start:end]}{PDI}")
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def rtl_base_text(text: str) -> str:
    """``text`` whose paragraph base must be RTL, for a painter that forces LTR.

    A styled ``QPushButton`` lays its caption out left to right whatever the
    widget's own direction is (measured: «صفحه Releases» painted with the
    Persian at the left edge), so a mixed caption needs its base stated in the
    string itself. One RTL isolate around the whole caption does that and
    changes nothing else: no ink, no width, and the wording stays byte-equal
    once ``strip_marks`` takes the isolate off. A caption that is not mixed -
    pure Persian already resolves RTL from its own letters, pure Latin has
    nothing to re-order - is returned unchanged.
    """
    if not text or not latin_runs(text):
        return text
    if not any(is_rtl_letter(char) for char in text):
        return text
    if any(char in BIDI_CONTROLS for char in text):
        return text
    return f"{RLI}{text}{PDI}"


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
