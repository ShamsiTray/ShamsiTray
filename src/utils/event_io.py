"""
User Event I/O
--------------

Persistence for user events as a JSON file under %LOCALAPPDATA%\\ShamsiTray,
plus import/export helpers used by the tray menu and the event manager.

Store format (versioned)
========================
Version 2 (current)::

    {"version": 2, "events": {"<key>": {"text": ..., "recurrence": ...,
                                        "remove_after_finish": ...}}}

Event keys encode the recurrence so a single mapping stays the runtime model:

- ``YYYY-MM-DD``  one-time event on that Jalali date
- ``0000-MM-DD``  yearly recurring event (repeats every year on month/day)
- ``0000-00-DD``  monthly recurring event (repeats every month on day DD)

Version 1 files were a bare ``{key: entry}`` mapping with a ``yearly`` bool
per entry; string entries predate that. ``load_user_events`` /
``normalize_events_mapping`` accept all three shapes, so old stores and old
export files migrate automatically and are rewritten in v2 on the next save.

All entry parsing is fault-isolated: one malformed entry is skipped with a
logged warning and never takes down the whole event set. Save failures are
reported to the caller and logged; the in-memory state stays valid.

A calendar date can show several events: they are told apart by their key, so a
one-time and a monthly event on one day are two entries, each edited and deleted
by its own key (see ``keys_matching_date``). The interactive add path follows
that model - it replaces only the event of the SAME recurrence. Import is the
deliberate exception: ``build_import_plan`` reconciles imported entries against
the store by *visible date* rather than by key string, so an import stays a
clean slate instead of stacking a second event on a day the user already filled
(and says what it would replace before doing so). Entries the store already
holds in the exact same form - same canonical key, same normalized entry - are
split out as ``unchanged`` no-ops before that fold, so re-importing a file the
store already reflects neither replaces events nor asks about them.

 The last load is tracked as trusted/untrusted: an unreadable store or one
 with malformed entries is never bulldozed with an empty save (see
 ``save_user_events``). The flag clears again on the first successful save, so
 the protection never outlives the state that triggered it.
"""
import functools
import json
import os
import re
import unicodedata
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

import jdatetime

from config import APP_CONFIG
from utils.display_text import LRM, RLM
from utils.logger import setup_logging

logger = setup_logging(__name__)

# --- Store format versioning -----------------------------------------------
EVENTS_STORE_VERSION = 2

# Recurrence modes (stored on every entry; "none" means a one-time event).
RECURRENCE_NONE = "none"
RECURRENCE_MONTHLY = "monthly"
RECURRENCE_YEARLY = "yearly"
RECURRENCE_MODES = (RECURRENCE_NONE, RECURRENCE_MONTHLY, RECURRENCE_YEARLY)

# Optional per-entry reminder. The field is OMITTED entirely when the event
# carries none - writing a null would change the entry shape every existing
# exact-shape test pins. Validation bounds live here (the store layer owns
# entry validity); the engine layers the firing semantics on top.
REMINDER_FIELD = "reminder"
REMINDER_MAX_DAYS_BEFORE = 30
# The «هر روز تا رویداد» flag inside a reminder: fire every day from the lead
# through the event day, each day its own ack. OMITTED when off, so a
# non-daily reminder's stored shape is byte-identical to the pre-daily form.
REMINDER_DAILY_FIELD = "daily"

# Key sentinels: "0000" marks an unanchored year (yearly), "00" an
# unanchored month (monthly).
_YEARLY_YEAR_SENTINEL = "0000"
_MONTHLY_MONTH_SENTINEL = "00"

_LAST_LOAD_TRUSTED = True

# Distinct keys the store holds at once: 2048 covers a very large event set
# with room for the keys a long import walks past on the way.
_PARSE_KEY_CACHE_SIZE = 2048


def make_event_key(jdate: jdatetime.date, recurrence: str = RECURRENCE_NONE) -> str:
    """Build the store key for an event on ``jdate`` with the given recurrence."""
    if recurrence == RECURRENCE_YEARLY:
        return jdate.strftime(f"{_YEARLY_YEAR_SENTINEL}-%m-%d")
    if recurrence == RECURRENCE_MONTHLY:
        return f"{_YEARLY_YEAR_SENTINEL}-{_MONTHLY_MONTH_SENTINEL}-{jdate.day:02d}"
    return jdate.strftime("%Y-%m-%d")


@functools.lru_cache(maxsize=_PARSE_KEY_CACHE_SIZE)
def _parse_event_key(key: str) -> Optional[Tuple[Optional[int], Optional[int], int]]:
    """The parse itself (``parse_event_key`` is the memoised front)."""
    parts = key.split("-")
    if len(parts) != 3:
        return None
    try:
        year, month, day = (int(p) for p in parts)
    except (ValueError, TypeError):
        return None
    if not 1 <= day <= 31:
        return None
    year = None if year == 0 else year
    month = None if month == 0 else month
    if year is not None and not 1 <= year <= 9999:
        return None
    if month is not None and not 1 <= month <= 12:
        return None
    return year, month, day


def parse_event_key(key: str) -> Optional[Tuple[Optional[int], Optional[int], int]]:
    """Parse an event key into (year, month, day).

    ``None`` marks the wildcard dimension: ``"1404-05-05"`` -> ``(1404, 5, 5)``,
    ``"0000-05-05"`` -> ``(None, 5, 5)`` (yearly), ``"0000-00-05"`` ->
    ``(None, None, 5)`` (monthly). Returns None for unparseable keys.

    Memoised: a month's grid asks the same handful of keys thousands of times
    per fill (a key scan per cell against every date), and the answer is an
    immutable tuple. The cache is bounded so a long import cannot grow it
    without limit; anything not a string is stringified first, exactly as the
    parse itself always did.
    """
    return _parse_event_key(str(key))


def recurrence_of_key(key: str) -> str:
    """Recurrence mode implied by a store key (the key model's single owner).

    ``YYYY-MM-DD`` is one-time, ``0000-MM-DD`` yearly, ``0000-00-DD`` monthly;
    unparseable keys read as one-time so callers fail closed.
    """
    parsed = parse_event_key(key)
    if parsed is None:
        return RECURRENCE_NONE
    year, month, _day = parsed
    if year is None and month is None:
        return RECURRENCE_MONTHLY
    if year is None:
        return RECURRENCE_YEARLY
    return RECURRENCE_NONE


def key_matches_date(key: str, jdate: jdatetime.date) -> bool:
    """True when the event stored under ``key`` occurs on Jalali date ``jdate``.

    Recurring keys clamp the same way ``next_occurrence_jdate`` does: an anchor
    day that cannot exist in the target month (monthly day 31 in a 30-day
    month, yearly 30 Esfand in a non-leap year) matches the month's last day
    instead. One-time keys stay exact — they were built from a real date and
    can never be impossible.
    """
    parsed = parse_event_key(key)
    if parsed is None:
        return False
    year, month, day = parsed
    if year is not None and year != jdate.year:
        return False
    if month is not None and month != jdate.month:
        return False
    if day == jdate.day:
        return True
    # Only wildcard-dimension keys may slide to the month's last day; a key
    # with both year and month present is always a real date.
    if year is not None and month is not None:
        return False
    return jdate.day == _days_in_jalali_month_safe(jdate.year, jdate.month) and day > jdate.day


def is_exact_day_key(key: str, jdate: jdatetime.date) -> bool:
    """True when ``key`` pins exactly the month-day the user is looking at.

    A clamped match does not pin the visible date: monthly day 31 in a 30-day
    month, yearly 30 Esfand in a non-leap year. Among same-recurrence matches
    such a key must lose to one that pins the date exactly, because the exact
    one is the anchor the user can actually see - mapping order must not decide.
    """
    parsed = parse_event_key(key)
    if parsed is None:
        return False
    _year, month, day = parsed
    if month is None:  # monthly (0000-00-DD): only the day is pinned
        return day == jdate.day
    return month == jdate.month and day == jdate.day


def keys_matching_date(events: Dict[str, dict], jdate: jdatetime.date) -> List[str]:
    """All stored keys whose event occurs on ``jdate`` (at most one per mode)."""
    return [key for key in events if key_matches_date(key, jdate)]


def target_key_for(events: Dict[str, dict], jdate: jdatetime.date, recurrence: str) -> str:
    """The key an event of ``recurrence`` lands on for the visible date ``jdate``.

    The anchor rule, owned here so every caller that has to predict the save -
    the service's ``target_key()`` and the calendar's pre-save collision check -
    reaches the same verdict. Reuse a key of the SAME recurrence already on the
    date: ``jdate`` can be a clamped occurrence (a monthly day 31 shown on the
    30th, 30 Esfand on the 29th of a non-leap year), and re-deriving the key
    would walk that event's anchor one step further away on every save. Among
    same-recurrence matches the one pinning the shown month-day exactly wins
    over a clamped one, because that is the event the user is looking at.
    A fresh key is derived only when nothing of that recurrence lives there.
    """
    candidates = [key for key in keys_matching_date(events, jdate)
                  if recurrence_of_key(key) == recurrence]
    anchor = next((key for key in candidates if is_exact_day_key(key, jdate)),
                  candidates[0] if candidates else None)
    return anchor or make_event_key(jdate, recurrence)


def events_on_date(events: Dict[str, dict], jdate: jdatetime.date) -> List[Tuple[str, dict]]:
    """All stored (key, entry) pairs whose event occurs on ``jdate``.

    The returned list may contain multiple recurrence modes (e.g. one-time and
    monthly) on the same date.
    """
    matches = keys_matching_date(events, jdate)
    result: List[Tuple[str, dict]] = []
    for key in matches:
        entry = events.get(key)
        if entry is not None:
            result.append((key, entry))
    return result


def recurrences_on_date(events: Dict[str, dict],
                        jdate: jdatetime.date) -> Set[str]:
    """The recurrence modes already occupied on ``jdate``.

    A visible date can hold at most one event per mode - a one-time key *is*
    the date, a monthly key carries only a day and a yearly key a month+day -
    so this set is what decides whether a new event of some mode still fits
    there. A date holding all three has nothing left to add.
    """
    return {recurrence_of_key(key) for key in keys_matching_date(events, jdate)}


def free_recurrences_on_date(events: Dict[str, dict],
                             jdate: jdatetime.date) -> Set[str]:
    """The modes that can still be added on ``jdate``.

    Empty once the date holds an event of every mode - there is nothing left to
    create there, which is what the day's add row reports by being absent.
    """
    return set(RECURRENCE_MODES) - recurrences_on_date(events, jdate)


def events_for_date(events: Dict[str, dict], jdate: jdatetime.date) -> Optional[Tuple[str, dict]]:
    """The event shown for ``jdate``, as (key, entry).

    Priority when several recurrence modes collide on one date: the specific
    one-time event wins, then the yearly, then the monthly one.
    """
    matches = keys_matching_date(events, jdate)
    if not matches:
        return None

    def rank(key: str) -> int:
        parsed = parse_event_key(key)
        if parsed is None:
            return 3
        year, month, _day = parsed
        if year is not None:
            return 0  # specific one-time
        if month is not None:
            return 1  # yearly
        return 2      # monthly

    best = min(matches, key=rank)
    return best, events[best]


def events_for_key(events: Dict[str, dict], key: str) -> Optional[dict]:
    """Return entry for a specific key, or None if missing."""
    return events.get(key) if key else None


EVENT_TEXT_PREVIEW_CHARS = 40


def truncate_preview(text: str, limit: int = EVENT_TEXT_PREVIEW_CHARS) -> str:
    """The one preview form for event text quoted in a themed card (the
    delete confirm, the merge ask, the import collision detail): the whole
    text when it fits, otherwise a hard cut with an ellipsis."""
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


# Word wrap breaks BETWEEN words but never inside one, so a single long token
# (a pasted URL) sets any label carrying event text to that token's width.
# The run threshold keeps ordinary words out of this: a zero-width space
# between Persian letters would break their joining, so only absurdly long
# runs are ever touched.
_BREAKABLE_RUN_CHARS = 25
_BREAKABLE_CHUNK_CHARS = 20
_UNBREAKABLE_RUN = re.compile(r"\S{%d,}" % _BREAKABLE_RUN_CHARS)
_COMBINING_CATEGORIES = ("Mn", "Mc", "Me")


def _cut_inside_glue(token: str, cut: int) -> bool:
    """Whether cutting before ``token[cut]`` would separate characters that
    render as one: a combining mark is drawn on the base character before
    it (a mark cut off its base renders standalone), and a ZWJ joins the
    pair around it."""
    return (unicodedata.category(token[cut]) in _COMBINING_CATEGORIES
            or token[cut] == "\u200d"
            or token[cut - 1] == "\u200d")


def breakable(text: str) -> str:
    """The one display form for event text in wrap-constrained surfaces (the
    event row title): long unbroken runs are re-chunked and joined with
    zero-width spaces so word wrap can break them, keeping the surface
    narrow. This is display text for a label pinned to PlainText (the event
    row does that), so text is never interpreted as markup. The stored text
    is never touched; the reader still gets the whole content - the label's
    accessible name carries the raw text - hence no cap and no tooltip."""
    def join_chunks(match: "re.Match") -> str:
        """One matched run, broken into pieces joined by zero-width spaces at
        small enough strides. A stride boundary that would cut glued
        characters apart walks back to a clean cut (the piece running
        slightly under the cap); a glued cluster wider than the whole walk
        has no clean cut in range, so the piece stays whole and runs past
        the cap rather than strand the accent on a separate piece."""
        token = match.group()
        pieces = []
        start = 0
        while len(token) - start > _BREAKABLE_CHUNK_CHARS:
            cut = start + _BREAKABLE_CHUNK_CHARS
            # The stride boundary lands wherever 20 chars fall; when that cut
            # is inside glued characters the boundary walks back to a clean
            # one, the chunk running a little under the cap. A glued cluster
            # wider than the whole walk (a base under a very long mark run)
            # has no clean cut in range, so it stays whole and runs past it.
            while cut > start and _cut_inside_glue(token, cut):
                cut -= 1
            if cut == start:
                cut = start + 1
                while cut < len(token) and _cut_inside_glue(token, cut):
                    cut += 1
            pieces.append(token[start:cut])
            start = cut
        if start < len(token):
            pieces.append(token[start:])
        return "\u200b".join(pieces)

    return _UNBREAKABLE_RUN.sub(join_chunks, text)


# Strong-directional characters decide a line's direction; the marks that pin
# it live in ``utils.display_text``.
_STRONG_BIDI_TYPES = ("L", "R", "AL")


def _last_strong_direction(line: str) -> Optional[str]:
    """``"L"`` or ``"R"`` for the line's last strong-directional character.

    Strong types only: digits (EN/AN) and neutrals never decide - a line of
    digits has no strong character at all, and a trailing number must not be
    mistaken for the line's direction (the manager row's bell glyph is the
    precedent for how badly a private-use L decides when nothing else does)."""
    for char in reversed(line):
        bidi = unicodedata.bidirectional(char)
        if bidi in _STRONG_BIDI_TYPES:
            return "L" if bidi == "L" else "R"
    return None


def anchored(text: str) -> str:
    """The one display form for preview text in an RTL plain-text label.

    Each line opens with RLM, so the paragraph is RTL whatever the text
    starts with (a Latin word, a number - the first strong character would
    otherwise decide the line's base direction against the reading order of
    the surface it sits on). A line whose last strong character is Latin
    also closes with LRM, so a trailing neutral (punctuation) resolves with
    the Latin run it follows instead of jumping to the line's RTL end -
    «Ali?» keeps its mark on the word's right side. A Persian line takes no
    suffix: a trailing neutral belongs at the line's left end there, which
    is exactly what the RTL base gives it.

    Marks are display-only: callers keep the raw text in accessible names
    and clipboard payloads, and logical tests read the un-anchored form.
    """
    anchored_lines = []
    for line in text.split("\n"):
        suffix = LRM if _last_strong_direction(line) == "L" else ""
        anchored_lines.append(RLM + line + suffix)
    return "\n".join(anchored_lines)


def ask_is_stale(live_facts: dict, shown_facts: dict) -> bool:
    """The store-at-ask vs store-now verdict, stated once.

    A confirm ask runs a nested loop over a store the rest of the app keeps
    writing, so its answer re-checks the facts it was shown: the ask stays
    valid only while the live side still equals them exactly. Which facts an
    ask snapshots is each surface's own call - the calendar's delete card
    covers one visible date and snapshots its key-to-text subjects (an event
    added beside the one the card named must stale the ask), the event
    manager's replace ask covers the whole store so its replace set stays
    complete against anything written inside the dialog's wait. What a stale
    ask leads to is the surface's own UX too: the calendar drops an emptied
    ask or re-asks from the live store; the manager refuses the save and
    keeps its editor up.
    """
    return live_facts != shown_facts


def next_occurrence_jdate(key: str, today: Optional[jdatetime.date] = None) -> Optional[jdatetime.date]:
    """The next Jalali date on which the event under ``key`` occurs.

    One-time events return their stored date even if it is in the past.
    Yearly/monthly events roll forward to the next occurrence strictly
    today-or-later; day numbers that do not exist in a target month clamp
    down to that month's last day (e.g. monthly day 31 -> 30 in a 30-day
    month). A key that can never mean a date returns None: unparseable
    keys, and the concrete-year wildcard-month shape ``normalize_event_key``
    keeps out of the store - no occurrence exists for it.
    """
    parsed = parse_event_key(key)
    if parsed is None:
        return None
    year, month, day = parsed
    if year is not None and month is None:
        # The wildcard notation parses a concrete year with a wildcard
        # month, but the shape carries no date at all (the store boundary
        # rejects it); answered here so the whole read surface stays total
        # instead of constructing date(year, None, day) inside jdatetime.
        return None
    today = today or jdatetime.date.today()

    if year is not None:
        try:
            return jdatetime.date(year, month, day)
        except ValueError:
            return None

    if month is not None:  # yearly
        candidate_year = today.year
        if (month, day) < (today.month, today.day):
            candidate_year += 1
        day = min(day, _days_in_jalali_month_safe(candidate_year, month))
        try:
            return jdatetime.date(candidate_year, month, day)
        except ValueError:
            return None

    year_i, month_i = today.year, today.month
    if day < today.day:
        month_i += 1
        if month_i > 12:
            month_i = 1
            year_i += 1
    safe_day = min(day, _days_in_jalali_month_safe(year_i, month_i))
    try:
        return jdatetime.date(year_i, month_i, safe_day)
    except ValueError:
        return None


def _days_in_jalali_month_safe(year: int, month: int) -> int:
    """Days in a Jalali month without range checks (returns 29 on bad input)."""
    from utils.date_utils import days_in_jalali_month

    try:
        return days_in_jalali_month(year, month)
    except (ValueError, TypeError):
        return 29


def events_sorted_by_next_occurrence(events: Dict[str, dict],
                                     today: Optional[jdatetime.date] = None) -> List[str]:
    """Event keys ordered by their next occurrence (soonest first).

    Upcoming events come first; past one-time events (and unparseable keys)
    sort to the end, grouped after everything that can still fire. Used by
    the event manager window so the list reads as "what fires next".
    """
    today = today or jdatetime.date.today()

    def sort_key(key: str):
        next_date = next_occurrence_jdate(key, today)
        if next_date is None:
            return (2, float("inf"), key)
        # One name owns the expired-one-time verdict (is_expired_one_time);
        # this grouping is that verdict expressed over the date in hand.
        group = 1 if next_date < today else 0
        return (group, next_date.toordinal(), key)

    return sorted(events, key=sort_key)


def is_expired_one_time(events: Dict[str, dict], key: str,
                        today: Optional[jdatetime.date] = None) -> bool:
    """Expired-one-time rule, stated once: ``key`` holds a one-time event
    whose date is strictly behind ``today``.

    Consumers layer their own conditions on the verdict: ``clean_expired_keys()``
    removes an event only when the entry ALSO carries the auto-delete flag;
    the manager's list marks every expired row past (from this verdict alone)
    and hands the same boolean to the row for its styling. Recurring events
    can never expire - their next occurrence always rolls forward to today
    or later - so the recurrence check is part of the rule, read from the
    entry the store keeps under the key.
    """
    today = today or jdatetime.date.today()

    def _past() -> bool:
        next_date = next_occurrence_jdate(key, today)
        return next_date is not None and next_date < today

    entry = events.get(key)
    if entry is None:
        return False
    if entry.get("recurrence", RECURRENCE_NONE) != RECURRENCE_NONE:
        return False
    parsed = parse_event_key(key)
    if parsed is None or parsed[0] is None:
        return False
    return _past()


# --- Entry normalization ----------------------------------------------------

def normalize_recurrence(value, legacy_yearly: bool = False) -> str:
    """Coerce a stored recurrence value to a valid mode.

    Invalid values fall back to ``"none"`` (or ``"yearly"`` when the legacy
    ``yearly`` flag says so) rather than dropping the user's event.
    """
    if value in RECURRENCE_MODES:
        return value
    if legacy_yearly:
        return RECURRENCE_YEARLY
    if value is not None:
        logger.warning(f"Unknown recurrence {value!r}; treating the event as one-time.")
    return RECURRENCE_NONE


def normalize_reminder(value) -> Optional[dict]:
    """Coerce a stored/imported reminder into the canonical form, or None.

    Canonical shape: ``{"days_before": int 0-30, "time": "HH:MM"}``, plus an
    optional ``"daily": True`` (the «هر روز تا رویداد» chain) that is OMITTED
    when absent or False, so a non-daily reminder's canonical form is exactly
    the pre-daily shape. ``None``
    means "no reminder" AND "malformed reminder" alike - the caller omits the
    field either way, so the event survives a malformed one (fault isolation,
    same policy as the entry itself) while an absent one never emits a key.
    ``days_before`` is checked with ``type() is int`` on purpose: ``True``
    passes ``isinstance(x, int)`` and a bool lead time would silently arm.
    ``time`` accepts any valid ``HH:MM`` - int() reads Persian digits, so
    ``"۰۹:۰۰"`` is normalized onto the canonical ASCII form the ack id and
    the editor's time field both rely on. A ``daily`` that is neither
    absent nor a bool is junk the same way, and drops the whole reminder -
    half a reminder must never reach the store.
    """
    if not isinstance(value, dict):
        if value is not None:
            logger.warning(f"Dropping malformed reminder {value!r}.")
        return None
    days_before = value.get("days_before")
    if type(days_before) is not int or not 0 <= days_before <= REMINDER_MAX_DAYS_BEFORE:
        logger.warning(f"Dropping malformed reminder {value!r}.")
        return None
    hhmm = _parse_hhmm(value.get("time"))
    if hhmm is None:
        logger.warning(f"Dropping malformed reminder {value!r}.")
        return None
    daily_present = REMINDER_DAILY_FIELD in value
    if daily_present:
        daily = value[REMINDER_DAILY_FIELD]
        if type(daily) is not bool:
            logger.warning(f"Dropping malformed reminder {value!r}.")
            return None
    else:
        daily = False
    canonical = {"days_before": days_before, "time": hhmm}
    if daily:
        canonical[REMINDER_DAILY_FIELD] = True
    return canonical


def _parse_hhmm(value) -> Optional[str]:
    """Validate a ``"HH:MM"`` time string, returning its canonical form.

    Persian digits are accepted (int() reads them) and the answer is always
    the zero-padded ASCII form, so one stored time cannot exist under two
    spellings.
    """
    if not isinstance(value, str):
        return None
    parts = value.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = (int(p) for p in parts)
    except ValueError:
        return None
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def normalize_event_entry(value) -> Tuple[Optional[dict], bool]:
    """Coerce a stored/imported entry into the canonical v2 dict form.

    Returns ``(entry, dropped_reminder)``: the canonical entry, or None when
    the value is unusable, plus whether the value carried a reminder field
    the normalizer rejected - the signal the import accounting counts into
    the manager's summary. An absent reminder is not a drop (an explicit
    null reads as "no reminder" the same way).

    Accepted shapes:
    - plain string (oldest form) -> one-time event
    - v1 dict: text/yearly/remove_after_finish
    - v2 dict: text/recurrence/remove_after_finish (unknown recurrence falls
      back to the legacy ``yearly`` flag, then to ``"none"``)

    The optional ``reminder`` field rides through its own normalizer: a
    malformed one is dropped with a warning and the event survives, an absent
    one is never emitted (no null - the entry shape is pinned elsewhere).

    Both text shapes are trimmed, and a blank text is not an event in either of
    them — the calendar otherwise shows an unnamed event that nothing can
    display. The ``remove_after_finish`` invariant is enforced here too:
    recurring events can never auto-delete, so the flag is forced off for them.
    """
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None, False
        return {"text": text, "recurrence": RECURRENCE_NONE,
                "remove_after_finish": False}, False
    if isinstance(value, dict):
        text = value.get("text")
        if not isinstance(text, str) or not text.strip():
            return None, False
        legacy_yearly = bool(value.get("yearly", False))
        recurrence = normalize_recurrence(value.get("recurrence"), legacy_yearly)
        remove_after_finish = bool(value.get("remove_after_finish", False))
        if recurrence != RECURRENCE_NONE:
            remove_after_finish = False
        entry = {
            "text": text,
            "recurrence": recurrence,
            "remove_after_finish": remove_after_finish,
        }
        raw_reminder = value.get(REMINDER_FIELD)
        reminder = normalize_reminder(raw_reminder)
        if reminder is not None:
            entry[REMINDER_FIELD] = reminder
        return entry, reminder is None and raw_reminder is not None
    return None, False


def normalize_event_key(key) -> Optional[str]:
    """Coerce a stored/imported key into the canonical ``YYYY-MM-DD`` form.

    Accepts the canonical one-time/yearly/monthly shapes, normalizes the legacy
    slash-separated format (``1403/07/07`` -> ``1403-07-07``), pads each
    dimension and validates the date parts: month 00-12 (0 = wildcard), day
    1-31, year 0 (wildcard) or 1-9999. A wildcard month needs a wildcard year
    to mean anything — the only recurring shapes are ``0000-MM-DD`` (yearly)
    and ``0000-00-DD`` (monthly) — while ``1403-00-31`` reached jdatetime as
    ``date(1403, None, 31)`` and raised inside ``next_occurrence_jdate``. A
    fully-specified key must form a real Jalali date. Returns None for anything
    else — an invalid key would otherwise become an event that exists in the
    store but is invisible to the calendar.
    """
    text = str(key).strip().replace("/", "-")
    parts = text.split("-")
    if len(parts) != 3:
        return None
    try:
        year, month, day = (int(p) for p in parts)
    except (ValueError, TypeError):
        return None
    if not 1 <= day <= 31:
        return None
    if month != 0 and not 1 <= month <= 12:
        return None
    if year != 0 and not 1 <= year <= 9999:
        return None
    if year != 0 and month == 0:
        return None
    if year != 0 and month != 0:
        try:
            jdatetime.date(year, month, day)
        except ValueError:
            return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _key_for_recurrence(parsed: Tuple[Optional[int], Optional[int], int],
                        recurrence: str) -> Optional[str]:
    """Rebuild a store key from parsed (year, month, day) for a recurrence.

    The recurrence decides which dimensions become wildcards; dimensions the
    parsed key did not carry (already wildcard) stay None. Returns None when the
    recurrence cannot be encoded — a one-time event needs a full date, so a
    wildcard key can never become one.
    """
    year, month, day = parsed
    if recurrence == RECURRENCE_YEARLY:
        if month is None:
            return None
        return f"{_YEARLY_YEAR_SENTINEL}-{month:02d}-{day:02d}"
    if recurrence == RECURRENCE_MONTHLY:
        if day is None:
            return None
        return f"{_YEARLY_YEAR_SENTINEL}-{_MONTHLY_MONTH_SENTINEL}-{day:02d}"
    if recurrence == RECURRENCE_NONE:
        if year is None or month is None:
            return None
        return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def normalize_events_mapping(raw) -> Tuple[Dict[str, dict], int, int]:
    """Normalize a raw events mapping, skipping malformed entries.

    Returns (events, skipped, dropped_reminders): the unusable entries
    counted, plus the reminder fields that surviving entries carried
    malformed - the entry survives them by fault isolation, and the count
    travels to the import accounting rather than being silent. Only the
    reminder a surviving entry actually keeps counts: a skipped entry's
    dropped reminder never counts, and a collision that replaces an earlier
    entry drops that entry's drop count with it.

    Every surviving entry has a canonical, parseable key: unparseable keys (and
    legacy slash formats after normalization) go through ``normalize_event_key``,
    so an event can never exist in the store without the calendar being able to
    see it. When a key and its entry disagree about the recurrence the pair is
    reconciled symmetrically from the entry's declared recurrence: a specific key
    on a recurring entry is re-keyed to the recurrence's wildcard shape (the
    legacy v1 case), and a recurring key on a one-time entry gets the entry
    re-flagged when there is no full date to re-key with. Either way the key
    (what matching uses) and the entry (what expiry uses) encode the same mode.

    Canonical-key COLLISIONS are counted and logged, never silent: two source
    keys can normalize onto one canonical form (``1405/01/01`` and
    ``1405-01-01``), and a recurrence re-key can land on a key already present.
    The policy is deterministic last-write-wins (file order), and the losing
    entry is reported through the ``skipped`` accounting - so a load that folded
    a collision is marked untrusted and never bulldozed with an empty save.
    """
    if not isinstance(raw, dict):
        return {}, 1 if raw is not None else 0, 0
    events: Dict[str, dict] = {}
    dropped_keys = set()
    skipped = 0
    dropped_reminders = 0
    for key, value in raw.items():
        entry, reminder_dropped = normalize_event_entry(value)
        canonical_key = normalize_event_key(key) if entry is not None else None
        if entry is None or canonical_key is None:
            skipped += 1
            logger.warning(f"Skipping malformed user event entry {key!r}.")
            continue
        key_recurrence = recurrence_of_key(canonical_key)
        if key_recurrence != entry["recurrence"]:
            parsed = parse_event_key(canonical_key)
            rekeyed = _key_for_recurrence(parsed, entry["recurrence"]) if parsed else None
            if rekeyed is not None:
                canonical_key = rekeyed
            else:
                # The entry's recurrence cannot be encoded as a key (wildcard
                # key, one-time entry): make the entry agree with the key
                # instead, so expiry never silently diverges from matching.
                entry["recurrence"] = key_recurrence
                if key_recurrence != RECURRENCE_NONE:
                    entry["remove_after_finish"] = False
        if canonical_key in events:
            # Two source entries landed on one canonical key. The loss must be
            # visible, not silent - count it and say which form won.
            skipped += 1
            if canonical_key in dropped_keys:
                dropped_reminders -= 1
                dropped_keys.discard(canonical_key)
            logger.warning(
                f"User event key collision on {canonical_key!r}: entry {key!r} "
                f"replaces an earlier normalized entry (last write wins).")
        if reminder_dropped:
            dropped_reminders += 1
            dropped_keys.add(canonical_key)
        events[canonical_key] = entry
    return events, skipped, dropped_reminders


def _parse_store_payload(raw) -> Tuple[Dict[str, dict], int, int]:
    """Split a loaded JSON payload into (events, skipped, dropped_reminders)
    for both store versions."""
    if isinstance(raw, dict) and isinstance(raw.get("events"), dict):
        return normalize_events_mapping(raw.get("events"))
    return normalize_events_mapping(raw)


# --- File I/O ----------------------------------------------------------------

def _write_events(path, events: Dict[str, dict]) -> bool:
    """Atomically write events as versioned JSON; returns success.

    The ``.tmp`` side file is removed in a ``finally`` so an interrupted write
    (disk full, AV lock) never leaves debris next to the store.
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": EVENTS_STORE_VERSION, "events": events},
                      f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except (OSError, TypeError) as e:
        # TypeError: a non-JSON-serializable value snuck into the store.
        logger.error(f"Failed to write events file {path}: {e}")
        return False
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def load_user_events() -> Dict[str, dict]:
    """Load and normalize user events from the store; {} when missing or corrupt.

    Also records how trustworthy the load was: a missing or clean file is
    trusted; an unreadable one, or one with malformed entries skipped, is not
    (so ``save_user_events`` refuses to bulldoze it with an empty set). The
    clean case actively RESETS the flag: a malformed load followed by an
    externally repaired file must become trusted again, or the repaired store
    could never be saved to.
    """
    global _LAST_LOAD_TRUSTED
    try:
        with open(APP_CONFIG.USER_EVENTS_FILE_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        _LAST_LOAD_TRUSTED = True
        return {}
    except (OSError, ValueError) as e:
        # ValueError covers JSONDecodeError and UnicodeDecodeError: a store that
        # is not valid UTF-8 is unreadable in the same way, so both fall back to
        # an empty set instead of raising out of startup.
        logger.error(f"Events file unreadable, starting with an empty event set: {e}")
        _LAST_LOAD_TRUSTED = False
        return {}
    events, skipped, _dropped = _parse_store_payload(raw)
    if skipped:
        logger.warning(f"Loaded user events with {skipped} malformed entr{'y' if skipped == 1 else 'ies'} skipped.")
        _LAST_LOAD_TRUSTED = False
    else:
        _LAST_LOAD_TRUSTED = True
    return events


def last_load_trusted() -> bool:
    """Whether the most recent load can be overwritten safely (introspection hook)."""
    return _LAST_LOAD_TRUSTED


def save_user_events(events: Dict[str, dict]) -> bool:
    """Persist user events atomically in the versioned format; returns success.

    Refuses to write an empty set when the last load was untrusted (foreign
    format, unreadable, or malformed entries skipped) so an unreadable store
    is never bulldozed with {}.
    """
    global _LAST_LOAD_TRUSTED
    if not events and not _LAST_LOAD_TRUSTED:
        logger.critical("Refusing to persist an empty event set after an untrusted load; events file left untouched.")
        return False
    if not APP_CONFIG.ensure_user_data_dirs():
        logger.error("User data directory unavailable; events not persisted.")
        return False
    ok = _write_events(APP_CONFIG.USER_EVENTS_FILE_PATH, events)
    if ok:
        # The on-disk store now mirrors what we were handed, so whatever made
        # the last load untrusted is healed: without this, one corrupt load
        # would block every future empty save forever.
        _LAST_LOAD_TRUSTED = True
        logger.info(f"Saved {len(events)} user events (store v{EVENTS_STORE_VERSION}).")
    return ok


def export_events_to_file(events: Dict[str, dict], path) -> bool:
    """Write a copy of the current events to an arbitrary path (tray-menu export).

    Exports use the current versioned format; imports still accept legacy
    files so events can round-trip through older app versions.
    """
    return _write_events(path, events)


def import_events_from_file(path) -> Optional[Tuple[Dict[str, dict], int, int]]:
    """Read events from an arbitrary path with per-entry fault isolation.

    Accepts both the versioned v2 envelope and legacy bare-mapping files.
    Returns (events, skipped_count, dropped_reminders), or None when the file
    itself is unreadable or is not a JSON object.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        logger.error(f"Failed to read events file {path}: {e}")
        return None
    if not isinstance(raw, dict):
        logger.error(f"Events file {path} has unexpected root type ({type(raw).__name__}).")
        return None
    return _parse_store_payload(raw)


# --- Import reconciliation (EVT-5) -------------------------------------------
#
# The store may legally hold several events per visible date - one per
# recurrence mode (``AGENTS`` says a date's events are told apart by key). An
# import therefore never treats a busy day as one slot: an imported entry takes
# an existing one over only when they are recognizably THE SAME EVENT - the
# same canonical key (the slot itself; dict.update's last write wins) or the
# same text under another key shape (a representation upgrade, e.g. a yearly
# key over a one-time one). Same-date entries with different texts are
# strangers: they are imported side by side without an ask, so re-importing a
# file can neither evict the event it merely shares a day with nor lose its
# own copy to file order.

# Years sampled for recurring-vs-recurring collision checks: one leap and one
# non-leap Jalali year. Recurring keys carry no year of their own, so every date
# they can ever match is (month, effective day); month lengths are fixed except
# Esfand, which the pair of sample years covers exactly.
_RECURRING_SAMPLE_YEARS = (1403, 1404)


def _recurring_key_matches_one_time_date(recurring_key: str,
                                         one_time_key: str) -> bool:
    """True when ``recurring_key`` fires on the one-time key's own date."""
    parsed = parse_event_key(one_time_key)
    if parsed is None or parsed[0] is None or parsed[1] is None:
        return False
    year, month, day = parsed
    try:
        date = jdatetime.date(year, month, day)
    except ValueError:
        return False
    return key_matches_date(recurring_key, date)


def _recurring_keys_share_date(key_a: str, key_b: str) -> bool:
    """True when two recurring keys fire on at least one common date."""
    for year in _RECURRING_SAMPLE_YEARS:
        for month in range(1, 13):
            for day in range(1, 32):
                try:
                    date = jdatetime.date(year, month, day)
                except ValueError:
                    continue
                if key_matches_date(key_a, date) and key_matches_date(key_b, date):
                    return True
    return False


def keys_share_visible_date(key_a: str, key_b: str) -> bool:
    """True when the two store keys land on at least one common Jalali date.

    Identical keys trivially share every occurrence. One-time keys only ever
    match their own exact date, so a one-time/recurring pair collides exactly
    when the recurring key matches that date (clamping included: yearly
    ``0000-12-30`` collides with one-time Esfand 29 of a non-leap year). Two
    different one-time keys never collide — they are different real dates.
    """
    if key_a == key_b:
        return True
    rec_a, rec_b = recurrence_of_key(key_a), recurrence_of_key(key_b)
    if rec_a == RECURRENCE_NONE and rec_b == RECURRENCE_NONE:
        return False
    if rec_a == RECURRENCE_NONE:
        return _recurring_key_matches_one_time_date(key_b, key_a)
    if rec_b == RECURRENCE_NONE:
        return _recurring_key_matches_one_time_date(key_a, key_b)
    return _recurring_keys_share_date(key_a, key_b)


def entries_claim_the_same_event(key_a: str, entry_a: dict,
                                 key_b: str, entry_b: dict) -> bool:
    """True when one entry takes the other over in an import.

    Both conditions must hold: the two keys land on at least one shared
    visible date (``keys_share_visible_date``), and they are recognizably the
    same event - the same canonical key (one store slot) or the same text
    (the same words under another key shape). A different text on a shared
    date is an independent event; the fold and the replace accounting both
    load the definition from here so neither can gain a second vocabulary.
    """
    if not keys_share_visible_date(key_a, key_b):
        return False
    return key_a == key_b or entry_a.get("text", "") == entry_b.get("text", "")


def dedupe_events_by_visible_date(events: Dict[str, dict]) -> Tuple[Dict[str, dict], int]:
    """Fold an events mapping so no two entries claim the same event.

    Later entries shadow earlier ones that land on the same visible date and
    are the same event (same key, or same text under another key shape).
    Different-text same-date entries are independent and both survive the
    fold - the store's one-event-per-recurrence-per-date invariant never
    makes them competitors. Returns (folded, replaced).
    """
    result: Dict[str, dict] = {}
    replaced = 0
    for key, entry in events.items():
        shadowed = [k for k, old_entry in result.items()
                    if entries_claim_the_same_event(k, old_entry, key, entry)]
        for old_key in shadowed:
            del result[old_key]
            replaced += 1
        result[key] = entry
    return result, replaced


class ImportPlan(NamedTuple):
    """What applying an import will do to the store, computed BEFORE any
    mutation so the UI can confirm it (EVT-5).

    ``applied``            entries that will enter the store (already folded so
                           no two of them claim the same event; later entries
                           won internal collisions)
    ``replaced_existing``  existing entries that will be removed because an
                           imported event takes them over (exact-key overwrites
                           and same-text same-date representation upgrades)
    ``internal_replaced``  import-internal same-event duplicates folded into
                           ``applied`` (later entry won)
    ``unchanged``          entries skipped as exact copies of what the store
                           already holds: they never reach the confirmation,
                           so re-importing an already reflected file is a
                           0-work plan, not a round of self-replacements
    """
    applied: Dict[str, dict]
    replaced_existing: Dict[str, dict]
    internal_replaced: int
    unchanged: Dict[str, dict]


def build_import_plan(existing: Dict[str, dict],
                      imported: Dict[str, dict]) -> ImportPlan:
    """Reconcile an import against the current store without mutating either.

    Every entry in ``replaced_existing`` is an event the user currently has that
    would no longer show (or exist) after the import — the exact count the
    confirm dialog promises to replace. An entry the store already holds in the
    exact same form (same canonical key, same normalized entry - one
    normalizer produced both sides) reaches none of that: it lands in
    ``unchanged`` and the rest of the file applies as if it were absent, so
    the same text under a DIFFERENT key shape (e.g. a yearly file key over a
    one-time store key) stays a confirmed replace. The fold covers the whole
    file first, so the skips take part in it: an identical entry folds the
    same-text strays that arrived before it, keeping the user's own copy -
    and every other-text same-date entry rides through the fold untouched,
    because a shared date alone claims nothing.
    """
    applied, internal_replaced = dedupe_events_by_visible_date(imported)
    unchanged: Dict[str, dict] = {}
    for key in list(applied):
        if existing.get(key) == applied[key]:
            unchanged[key] = applied.pop(key)
    replaced_existing: Dict[str, dict] = {}
    for new_key in applied:
        new_entry = applied[new_key]
        for existing_key, entry in existing.items():
            if entries_claim_the_same_event(existing_key, entry,
                                            new_key, new_entry):
                replaced_existing[existing_key] = entry
    return ImportPlan(applied=applied,
                      replaced_existing=replaced_existing,
                      internal_replaced=internal_replaced,
                      unchanged=unchanged)


def clean_expired_keys(events: Dict[str, dict],
                       today: Optional[jdatetime.date] = None) -> List[str]:
    """Keys of expired auto-delete events inside ``events`` (not mutated).

    Only one-time events with ``remove_after_finish`` whose date is strictly
    before ``today`` expire; the expired-one-time verdict itself is
    ``is_expired_one_time``, and this layer adds the flag it removes on.
    """
    today = today or jdatetime.date.today()
    expired: List[str] = []
    for key, entry in events.items():
        if not entry.get("remove_after_finish", False):
            continue
        if is_expired_one_time(events, key, today):
            expired.append(key)
    return expired
