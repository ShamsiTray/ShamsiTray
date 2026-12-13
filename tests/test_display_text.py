"""The mixed-direction display helper: isolation, RTL base and stability.

The manual prints Persian prose with Latin tokens inside it (key names, file
names, an app name). Without isolation the neutral characters around a token
resolve to the wrong side, and without an explicit RTL base a paragraph whose
first strong character is Latin lays its words out left to right.
"""
import pytest

from help_content import HELP_SECTIONS
from utils.display_text import (BIDI_CONTROLS, LRM, LRI, PDI, RLI, RLM,
                                direction_mark, isolate_latin, isolate_rtl,
                                latin_runs, rtl_base_text, rtl_display_text,
                                strip_marks)

PERSIAN = "یادآوری برای ساعت ۰۹:۳۰"


def _isolated_body(text: str) -> str:
    return text[len(RLM):]


def test_latin_free_text_is_left_alone():
    assert rtl_display_text(PERSIAN) == PERSIAN
    assert rtl_display_text("") == ""
    assert rtl_display_text("۱۲۳ ۴۵۶") == "۱۲۳ ۴۵۶"


@pytest.mark.parametrize("token", [
    "Esc", "F1", "PgUp", "Ctrl+Shift+C", "Ctrl+PageUp", "Notification.Reminder",
    "shamsitray.log", "SHA-256", "MM/DD/YYYY", "ShamsiTraySetup", "user_events",
])
def test_every_latin_token_takes_its_own_isolate(token):
    text = f"کلید {token} را بزنید."
    display = rtl_display_text(text)
    assert display.startswith(RLM)
    assert f"{LRI}{token}{PDI}" in display
    # Nothing was added besides the mark and the isolate pair.
    stripped = _isolated_body(display).replace(LRI, "").replace(PDI, "")
    assert stripped == text


def test_the_base_mark_comes_first_and_the_isolate_never_closes_inside_a_token():
    display = rtl_display_text("کلید Esc")
    assert display.startswith(RLM)
    assert display[-1] == PDI
    assert display.count(LRI) == display.count(PDI) == 1


@pytest.mark.parametrize("left,right", [
    ("«", "»"), ("(", ")"), ("(", ")"), ("،", "؛"), ("«", "»"),
])
def test_surrounding_punctuation_stays_outside_the_isolate(left, right):
    """The mark exists for the neutrals next to it: a guillemet or a comma
    swallowed into the isolate would move with the token's direction again."""
    text = f"{left}Esc{right}"
    display = rtl_display_text(text)
    assert display == f"{RLM}{left}{LRI}Esc{PDI}{right}"


def test_two_tokens_separated_by_persian_are_two_isolates():
    text = "Ctrl+PageUp و Ctrl+PageDown"
    display = rtl_display_text(text)
    assert display == (f"{RLM}{LRI}Ctrl+PageUp{PDI} و {LRI}Ctrl+PageDown{PDI}")


def test_two_keys_joined_by_a_slash_are_one_isolate():
    """``Ctrl+PageUp / Ctrl+PageDown`` is one key pair, and a slash between
    them is token material: isolating each side would let the RTL paragraph
    order the pair right to left."""
    text = "Ctrl+PageUp / Ctrl+PageDown"
    assert latin_runs(text) == [(0, len(text))]
    assert rtl_display_text(text) == f"{RLM}{LRI}{text}{PDI}"


def test_a_multi_word_latin_name_is_one_run():
    text = "ShamsiTray Portable"
    assert latin_runs(text) == [(0, len(text))]
    assert rtl_display_text(text) == f"{RLM}{LRI}{text}{PDI}"


def test_a_trailing_joiner_stays_out_of_the_isolate():
    text = "پوشه ShamsiTraySetup-…"
    assert latin_runs(text) == [(5, 5 + len("ShamsiTraySetup"))]
    assert f"{LRI}ShamsiTraySetup{PDI}-" in rtl_display_text(text)


def test_a_date_format_with_a_comma_is_one_isolate():
    """``Mon DD, YYYY`` is one date token: splitting at the comma lets the RTL
    paragraph put the year before the month and day."""
    token = "Mon DD, YYYY"
    text = f"قالب {token} عوض می‌شود."
    start = text.index(token)
    assert latin_runs(text) == [(start, start + len(token))]
    display = rtl_display_text(text)
    assert f"{LRI}{token}{PDI}" in display
    stripped = _isolated_body(display).replace(LRI, "").replace(PDI, "")
    assert stripped == text


def test_a_space_only_continues_a_run_into_more_token_material():
    assert latin_runs("Esc همیشه") == [(0, 3)]
    assert latin_runs("Esc: پس") == [(0, 3)]
    assert latin_runs("Esc (F1)") == [(0, 3), (5, 7)]
    assert latin_runs("Esc,") == [(0, 3)]
    assert rtl_display_text("«Esc,»") == f"{RLM}«{LRI}Esc{PDI},»"


def test_preparation_is_idempotent_and_balanced():
    text = "حذف فایل shamsitray.log پس از Esc؛ سپس (Ctrl+W)."
    once = rtl_display_text(text)
    assert rtl_display_text(once) == once
    assert once.count(LRI) == once.count(PDI)
    assert once.count(RLM) == 1


def test_a_string_that_already_carries_controls_is_not_re_wrapped():
    prepared = f"{RLM}کلید {LRI}Esc{PDI}"
    assert rtl_display_text(prepared) == prepared


def test_isolate_latin_leaves_the_base_to_the_caller():
    assert isolate_latin("کلید Esc") == f"کلید {LRI}Esc{PDI}"
    assert isolate_latin(PERSIAN) == PERSIAN


def test_a_persian_phrase_inside_an_english_sentence_takes_its_own_direction():
    """The other way round: release notes are English, and the app's own
    Persian wording quoted inside one needs a direction of its own. The
    brackets and guillemets belong to the phrase - left outside an RTL context
    they are resolved by the English sentence and scatter («بدون تکرار» was
    painted as «»بدون تکرار)."""
    text = 'named «بدون تکرار» «ماهانه» or «سالانه» in the picker'
    display = isolate_rtl(text)
    assert f"{RLI}«بدون تکرار» «ماهانه»{PDI}" in display
    assert f"{RLI}«سالانه»{PDI}" in display
    assert display.startswith("named ")
    # Only isolate pairs were added, and they are balanced.
    assert display.replace(RLI, "").replace(PDI, "") == text
    assert display.count(RLI) == display.count(PDI) == 2


def test_a_bracket_ahead_of_the_phrase_stays_inside_it():
    """``(«مدیریت رویدادها»)`` is one Persian phrase with its own bracket:
    isolating the letters alone would leave the bracket to the English
    sentence, where a mirroring character points the wrong way."""
    text = "changes («مدیریت رویدادها»): done"
    display = isolate_rtl(text)
    assert f"{RLI}(«مدیریت رویدادها»){PDI}" in display


def test_an_ascii_number_stays_out_of_a_persian_phrase():
    """«10» belongs to the English sentence: inside the isolate it would be
    drawn on the phrase's far side, so the run ends before it."""
    display = isolate_rtl("snoozed «فردا» 10 minutes later")
    assert f"{RLI}«فردا»{PDI} 10 minutes" in display


def test_persian_digits_stay_inside_a_persian_phrase():
    """The app's own clock wording is one phrase, digits and all: splitting at
    the digits would re-order «۰۹:۳۰» against «ساعت»."""
    text = "at ساعت ۰۹:۳۰ today"
    display = isolate_rtl(text)
    assert f"{RLI}ساعت ۰۹:۳۰{PDI}" in display


def test_rtl_isolation_leaves_text_that_needs_none_alone():
    assert isolate_rtl("") == ""
    assert isolate_rtl("no persian here at all") == "no persian here at all"


def test_a_persian_row_is_isolated_even_with_no_english_in_it():
    """An inline span takes the PARAGRAPH's base direction, not its own first
    strong character, so a wholly Persian row in the English block still needs
    the isolate - it is the paragraph that is left to right."""
    assert isolate_rtl(PERSIAN) == f"{RLI}{PERSIAN}{PDI}"


def test_rtl_isolation_is_idempotent_and_never_nests():
    text = "«فردا» and «امروز»"
    once = isolate_rtl(text)
    assert isolate_rtl(once) == once
    assert once.count(RLI) == once.count(PDI)


def test_a_mixed_caption_is_wrapped_whole_so_its_painter_takes_an_rtl_base():
    """A styled ``QPushButton`` lays its caption out left to right whatever the
    widget's direction says (measured: «صفحه Releases» painted with the Persian
    at the left edge). One isolate around the whole caption states the base,
    and the wording a reader - or a ``choice`` comparison - sees is unchanged."""
    assert rtl_base_text("صفحه Releases") == f"{RLI}صفحه Releases{PDI}"
    # A caption that is all one script already resolves its own direction.
    assert rtl_base_text("تأیید") == "تأیید"
    assert rtl_base_text("Releases") == "Releases"
    assert strip_marks(rtl_base_text("صفحه Releases")) == "صفحه Releases"


def test_the_caption_forms_agree_with_the_reading_of_the_paragraph_helper():
    """Both directions come from the same module, so a mixed caption prepared
    for an RTL surface and one prepared for a forced-LTR painter name the same
    wording and neither nests."""
    caption = "صفحه Releases"
    assert strip_marks(rtl_display_text(caption)) == strip_marks(
        rtl_base_text(caption)) == caption
    # Already-prepared text is left alone rather than wrapped a second time.
    prepared = rtl_display_text("Github")
    assert rtl_base_text(prepared) == prepared


def test_the_content_module_stays_clean_data():
    """The helper works at render time, so no control character may leak into
    the prose the manual is reviewed and edited as."""
    for section in HELP_SECTIONS:
        strings = [section.title, section.summary]
        for row in section.rows:
            strings.extend([row.term, row.text])
            strings.extend(shortcut.label for shortcut in row.shortcuts)
        for value in strings:
            assert not any(char in BIDI_CONTROLS for char in value), value


def test_the_direction_mark_names_the_direction_it_pins():
    """A caption that opens on digits has no strong character to take a base
    from, so the surface pins it: RLM for an RTL reading, LRM for an LTR one."""
    assert direction_mark(rtl=True) == RLM
    assert direction_mark(rtl=False) == LRM
    assert not direction_mark(rtl=True).isprintable()
    assert not direction_mark(rtl=False).isprintable()


def test_stripping_marks_leaves_the_wording_a_reader_hears():
    """Accessible names and sentences read the wording, never the display
    marks: both the mark and a prepared isolate pair come off, and text that
    carries none is returned unchanged."""
    assert strip_marks(f"{RLM}۲ روز قبل") == "۲ روز قبل"
    assert strip_marks(f"{LRM}08 - August") == "08 - August"
    prepared = f"{RLM}کلید {LRI}Esc{PDI}"
    assert strip_marks(prepared) == "کلید Esc"
    assert strip_marks("همان روز") == "همان روز"
    assert strip_marks("") == ""
