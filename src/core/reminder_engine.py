"""
Reminder Engine
---------------

The pure, Qt-free half of event reminders: when a reminder fires, what an
acknowledgment looks like, and which reminders are due right now. The
controller layers the scheduling (a stateless ``evaluate`` called from its
timers and hooks) and the card on top; persistence lives in the settings
store and the entry field in ``utils.event_io``.

Time model
==========
``now`` is always a naive local datetime, passed in by the caller - the
module owns no clock, so tests inject one and the controller wraps its
single seam around it. Jalali calendar work goes through
``utils.event_io.next_occurrence_jdate`` (the one owner of occurrence and
clamping semantics); this module subtracts the lead days and attaches the
time of day.

Acknowledgment model
====================
An ack id names ONE occurrence of ONE reminder configuration:
``<key>|<occurrence>|<days_before>|<HH:MM>``. The reminder settings ride in
the id, so changing a reminder's time re-arms it for an occurrence the user
already dismissed (the change was made after the fact) while a text edit
never does - the id cannot see text. An ack means "I saw it"; nothing here
interprets it further.

Born-acknowledged
=================
A reminder whose fire time has already passed when it first appears in the
store was created late (a new event, an import, a time change); firing it
would greet the user with a card of late reminders they just caused. The
controller diffs its reminder snapshot through :func:`newly_armed_past` and
pre-acknowledges the ids it returns. The grace window (:data:`REMINDER_GRACE`)
is shared with the card's «گذشته» tag so a reminder the card is about to show
is never born-acknowledged out from under it. The editor's own late verdict is
a separate, minute-granular rule (:func:`fire_minute_passed`): it judges what
is about to be saved, not what already fired.

Daily chains
============
A reminder with ``daily: True`` («هر روز تا رویداد») is not one fire but a
CHAIN: every day from the lead through the event day fires at the same
clock. Each chain day is its own reminder occurrence with its own
contract-shaped ack id - the chain day IS the ``days_before`` half of the id
- so acking one day never suppresses the next (that is the point of the
feature), and the per-day ids need no new id format. The chain day's fire-at
is exactly :func:`reminder_fire_at` asked with ``days_before`` replaced, so
the occurrence and clamping semantics stay owned by the one occurrence
function.

Snooze
======
A row on the card can be deferred («بعداً») instead of acknowledged: the
choice is stored as the row's ack id mapped to the datetime it should come
back at, and :func:`due_reminders` withholds it until then. The reminder's
own fire time never moves - a resurfaced row reads «گذشته» like any late
reminder, and one snoozed day of a «هر روز» chain never touches the next,
which carries its own id. The card's collapsed rows defer their WHOLE id
group (one snooze entry per day), so «فردا» is an honest stored snooze for
a chain day too: tomorrow the successor fires at the same clock anyway,
and the collapse merges both into the one row they already share.
"""
from datetime import datetime, time, timedelta
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

import jdatetime

from utils.event_io import (
    REMINDER_DAILY_FIELD,
    REMINDER_FIELD,
    REMINDER_MAX_DAYS_BEFORE,
    next_occurrence_jdate,
    normalize_reminder,
    parse_event_key,
)
from utils.logger import setup_logging

logger = setup_logging(__name__)

# The card's lateness dial, shared by its two predicates: the «گذشته» tag
# (more than this late) and the born-ack verdict (fire_at < now - this). The
# card shows as soon as fire_at <= now - a superset of born-ack by
# construction - so a reminder is never born-acknowledged before its own row
# had a chance to surface.
REMINDER_GRACE = timedelta(minutes=2)


def _reminder_time(reminder: dict) -> Optional[time]:
    """The ``"HH:MM"`` string of a canonical reminder as a ``datetime.time``.

    Accepts the Persian-digit spellings the normalizer canonicalizes away -
    a caller handing an unnormalized reminder still gets the right clock.
    """
    raw = reminder.get("time") if isinstance(reminder, dict) else None
    if not isinstance(raw, str) or ":" not in raw:
        return None
    try:
        hour, minute = (int(part) for part in raw.split(":"))
    except ValueError:
        return None
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        return None
    return time(hour, minute)


def _is_daily(reminder: dict) -> bool:
    """Whether the reminder is a «هر روز تا رویداد» chain.

    Canonical store dicts carry the flag only as a literal ``True`` (the
    normalizer omits it otherwise); truthiness keeps hand-built dicts honest
    without admitting a junk string, which the normalizer drops upstream.
    """
    return bool(reminder.get(REMINDER_DAILY_FIELD))


def chain_days(reminder: dict) -> Tuple[int, ...]:
    """The chain's ``days_before`` values, earliest fire first.

    A daily reminder with lead ``N`` fires on every day ``N, N-1, ..., 0``
    before the occurrence; a plain reminder is a chain of one. Every per-day
    question in this module (fire-at, ack id, due row) asks
    :func:`reminder_fire_at` with the day substituted, so the semantics stay
    in the one fire-at owner. No reminder (``None``, the engine's universal
    "nothing armed" answer) or a malformed lead is an empty chain.
    """
    if not isinstance(reminder, dict):
        return ()
    lead = reminder.get("days_before")
    if type(lead) is not int or not 0 <= lead <= REMINDER_MAX_DAYS_BEFORE:
        return ()
    if _is_daily(reminder):
        return tuple(range(lead, -1, -1))
    return (lead,)


def _day_reminder(reminder: dict, days_before: int) -> dict:
    """The reminder dict rewritten for one chain day: the same clock, the
    day's own lead. ``ack_id`` reads ``days_before`` out of the dict, so the
    per-day ids ride the existing contract unchanged."""
    day = dict(reminder)
    day["days_before"] = days_before
    return day


def reminder_fire_at(key: str, reminder: dict,
                     today: Optional[jdatetime.date] = None) -> Optional[datetime]:
    """The naive local datetime the reminder under ``key``/``reminder`` fires.

    The single owner of the fire-at computation: ``due_reminders`` builds one
    per candidate row and the editor's hint asks this directly about an event
    that is not in the store yet (a key, not the dict). ``None`` when the key
    has no occurrence at all (unparseable, or the wildcard-month shape) or the
    reminder carries no usable clock.
    """
    if not isinstance(reminder, dict):
        return None
    days_before = reminder.get("days_before")
    if type(days_before) is not int or not 0 <= days_before <= REMINDER_MAX_DAYS_BEFORE:
        return None
    clock = _reminder_time(reminder)
    if clock is None:
        return None
    occurrence = next_occurrence_jdate(key, today)
    if occurrence is None:
        return None
    # A lead can reach back past a month or a year boundary; the lead
    # subtracts in the Gregorian calendar, which represents the whole allowed
    # lead from jdatetime's MINYEAR date where Jalali subtraction would raise.
    return (datetime.combine(occurrence.togregorian(), clock)
            - timedelta(days=days_before))


def is_late(fire_at: datetime, now: datetime) -> bool:
    """The «گذشته» verdict, owned here so the card and the born-ack diff
    measure lateness with the same dial: strictly more than the grace window
    behind ``now``."""
    return (now - fire_at) > REMINDER_GRACE


def minute_floor(moment: datetime) -> datetime:
    """``moment`` cut to its minute - the editor's late clock.

    The editor's clock field holds a whole minute and no seconds, so its
    verdict must not move while the seconds tick: the current minute is the
    last firable one, however far into it the save happens.
    """
    return moment.replace(second=0, microsecond=0)


def fire_minute_passed(fire_at: datetime, now: datetime) -> bool:
    """The editor's late verdict: the fire time's minute is behind now's.

    Deliberately not :func:`is_late`'s grace: the grace keeps a reminder the
    card is still about to show alive (its own purpose), while the editor
    judges what it is about to save - a time in an earlier minute can only
    fire late, and the current minute is still a real choice.
    """
    return minute_floor(fire_at) < minute_floor(now)


# How many recurring rounds the occurrence scan may walk. A 30-day lead on a
# monthly event can overlap up to three consecutive rounds (clamped month-end
# occurrences sit as close as 29 days apart); the bound stops a pathological
# key and leaves one round past the last candidate to prove the horizon.
_OCCURRENCE_SCAN_MAX_ROUNDS = 6


def _occurrence_fires_up_to(key: str, reminder: dict, today: jdatetime.date,
                            horizon: datetime
                            ) -> List[Tuple[jdatetime.date, int, datetime]]:
    """Every ``(occurrence, days_before, fire_at)`` from the next occurrence
    onward whose fire time is at or before ``horizon``.

    One occurrence is not enough for a long lead on a recurring event: a
    monthly event with a 30-day lead arms the NEXT round's fire before the
    current occurrence passes, so both rounds can be due at once. The walk
    steps to the next occurrence until a round's earliest chain fire is past
    ``horizon`` (fire times only move forward with the occurrence), and stops
    on a dead or one-time key.
    """
    chain = chain_days(reminder)
    if not chain:
        return []
    parsed = parse_event_key(key)
    one_time = parsed is not None and parsed[0] is not None
    found: List[Tuple[jdatetime.date, int, datetime]] = []
    anchor = today
    for _ in range(_OCCURRENCE_SCAN_MAX_ROUNDS):
        occurrence = next_occurrence_jdate(key, anchor)
        if occurrence is None or occurrence < anchor:
            break
        fires: List[Tuple[int, datetime]] = []
        for days_before in chain:
            fire_at = reminder_fire_at(
                key, _day_reminder(reminder, days_before), anchor)
            if fire_at is None:
                return []
            fires.append((days_before, fire_at))
        if min(fire_at for _, fire_at in fires) > horizon:
            break
        for days_before, fire_at in fires:
            if fire_at <= horizon:
                found.append((occurrence, days_before, fire_at))
        if one_time:
            break
        anchor = occurrence + timedelta(days=1)
    return found


NEXT_FIRE_MAX_STEPS = 4


def next_future_fire_at(key: str, reminder: dict, now: datetime,
                        today: Optional[jdatetime.date] = None) -> Optional[datetime]:
    """The first fire time still ahead of ``now``, stepping recurring
    occurrences forward one round at a time.

    ``reminder_fire_at`` answers only about the next occurrence (or a
    one-time event's single date), so a reminder whose current round's fire
    time is already behind the clock - a yearly event edited days before its
    date, an imported 30-day lead on a monthly event - reads as «past» when
    the truth is «fires again next round». The walk re-anchors
    ``next_occurrence_jdate`` on the day after the current occurrence, so
    every clamp (30 Esfand in a common year, day 31 in a 30-day month) stays
    owned by the one occurrence function; the only arithmetic here is that
    one day. One-time events never advance - their stored date re-answers
    the same past fire - and stop the walk at once.

    A daily reminder's round holds a whole chain of fires, so each round is
    scanned through :func:`chain_days` for its first still-future fire: a
    chain whose early days already fired answers the next day of the same
    occurrence, and only a round whose chain is entirely spent moves on.

    Four steps bound the walk, which a 30-day lead on a monthly event fits
    in two. ``None`` when the bound runs out keeps every caller honest: no
    hint beats a wrong date.
    """
    today = today or jdatetime.date.today()
    chain = chain_days(reminder)
    if not chain:
        return None
    for _ in range(NEXT_FIRE_MAX_STEPS + 1):
        for days_before in chain:
            fire_at = reminder_fire_at(
                key, _day_reminder(reminder, days_before), today)
            if fire_at is None:
                return None
            if fire_at > now:
                return fire_at
        occurrence = next_occurrence_jdate(key, today)
        if occurrence is None or occurrence < today:
            # A one-time event's stored date never advances: nothing left to
            # wait for.
            return None
        today = occurrence + timedelta(days=1)
    return None


def daily_chain_span(key: str, reminder: dict, now: datetime,
                     today: Optional[jdatetime.date] = None
                     ) -> Optional[Tuple[datetime, datetime]]:
    """The daily chain's live span: ``(first pending fire, occurrence-day
    fire)`` of the round the next fire belongs to.

    The summary's «هر روز از … تا …» wording needs both ends: the first
    fire still ahead of the clock and the round's own day-0 fire. Within
    a round the chain fires run chronologically earliest-first (lead
    first, day 0 last), so only a PREFIX can be spent - any round with a
    pending fire at all still has its day-0 fire ahead, and it is the
    last pending one. The walk mirrors :func:`next_future_fire_at` round
    for round (the same ``today`` re-anchoring, so every clamp stays in
    the one occurrence owner) and answers ``None`` under the same
    conditions: no chain, an unparseable key, or the step bound run out -
    a one-time event's spent chain included, which is the caller's past
    verdict."""
    today = today or jdatetime.date.today()
    chain = chain_days(reminder)
    if not chain:
        return None
    for _ in range(NEXT_FIRE_MAX_STEPS + 1):
        pending: List[datetime] = []
        for days_before in chain:
            fire_at = reminder_fire_at(
                key, _day_reminder(reminder, days_before), today)
            if fire_at is None:
                return None
            if fire_at > now:
                pending.append(fire_at)
        if pending:
            return (pending[0], pending[-1])
        occurrence = next_occurrence_jdate(key, today)
        if occurrence is None or occurrence < today:
            return None
        today = occurrence + timedelta(days=1)
    return None


def chain_last_fire_at(key: str, reminder: dict,
                       today: Optional[jdatetime.date] = None
                       ) -> Optional[datetime]:
    """The chain's last fire: its day 0, on the occurrence's own date.

    The one fire that decides a chain's spent verdict (the editor's late
    rule), asked through the same per-day substitution every other per-day
    question uses. ``None`` when there is no chain at all.
    """
    if not chain_days(reminder):
        return None
    return reminder_fire_at(key, _day_reminder(reminder, 0), today=today)


def ack_id(key: str, occurrence: jdatetime.date, reminder: dict) -> str:
    """The acknowledgment id of one reminder occurrence.

    The occurrence is stringified explicitly - ``f"{occurrence}"`` passes an
    empty format spec, and jdatetime renders itself as an EMPTY STRING under
    one (the same trap ``update_tray_icon``'s comment records), which would
    make every occurrence of a key share one id and let a single ack suppress
    a yearly event forever.
    """
    return f"{key}|{occurrence.strftime('%Y-%m-%d')}|{int(reminder['days_before'])}|{reminder['time']}"


def parse_ack_id(value) -> Optional[Tuple[str, jdatetime.date, int, str]]:
    """Validate one ack id, returning ``(key, occurrence, days_before, time)``.

    ``None`` when malformed - the prune drops those, it never crashes. The
    shape is checked strictly (four ``|``-separated parts, a canonical
    ``YYYY-MM-DD`` Jalali date, a canonical unpadded day 0-30, a canonical
    zero-padded ``HH:MM``) so the builder and the parser are two ends of one
    format contract: an id this rejects could never have been built by
    :func:`ack_id`.
    """
    if not isinstance(value, str):
        return None
    parts = value.split("|")
    if len(parts) != 4:
        return None
    key, occurrence_text, days_text, time_text = parts
    if parse_event_key(key) is None:
        return None
    date_parts = occurrence_text.split("-")
    if len(date_parts) != 3:
        return None
    try:
        occurrence = jdatetime.date(*(int(part) for part in date_parts))
    except ValueError:
        return None
    if occurrence.strftime("%Y-%m-%d") != occurrence_text:
        return None
    try:
        days_before = int(days_text)
    except ValueError:
        return None
    if not 0 <= days_before <= REMINDER_MAX_DAYS_BEFORE:
        return None
    if str(days_before) != days_text:
        return None
    if ":" not in time_text:
        return None
    try:
        hour, minute = (int(part) for part in time_text.split(":"))
    except ValueError:
        return None
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        return None
    if f"{hour:02d}:{minute:02d}" != time_text:
        return None
    return key, occurrence, days_before, time_text


def prune_ack_ids(ids: Sequence, today: Optional[jdatetime.date] = None) -> List[str]:
    """The stored ack list reduced to what can still matter.

    Drops ids whose occurrence is strictly behind ``today`` (nothing can
    re-fire for a passed occurrence - a recurring event's next occurrence
    carries its own fresh id) and ids that are malformed (wrong shape, a
    hand-edited file). Order-preserving, so the stored list never churns.
    """
    today = today or jdatetime.date.today()
    kept: List[str] = []
    for value in ids:
        parsed = parse_ack_id(value)
        if parsed is None:
            logger.warning(f"Dropping malformed ack id {value!r}.")
            continue
        _key, occurrence, _days, _time = parsed
        if occurrence < today:
            continue
        kept.append(value)
    return kept


class DueReminder(NamedTuple):
    """One reminder that should be on the card right now.

    ``days_remaining`` counts to the OCCURRENCE, not to the fire time - a
    «۷ روز قبل» reminder firing today is still seven days from the event,
    which is exactly what makes a late reminder self-explanatory.
    """
    key: str
    occurrence: jdatetime.date
    text: str
    fire_at: datetime
    ack_id: str
    days_remaining: int


def due_reminders(events: Dict[str, dict], now: datetime,
                  acked: Optional[Sequence[str]] = None,
                  snoozed: Optional[Dict[str, datetime]] = None,
                  today: Optional[jdatetime.date] = None) -> List[DueReminder]:
    """Every reminder due at ``now``: fire time reached, occurrence today or
    later, not acknowledged, and not snoozed into the future.

    Pure and idempotent - the controller calls it from the minute tick, the
    midnight and time-change handlers, the store-change hook and the delayed
    startup check, and every call answers the same question against the same
    facts. Reminders whose occurrence has passed are skipped, not shown as
    late: the event itself is gone from the calendar's future. Every upcoming
    round whose fire time has arrived is surfaced, including an overlapping
    monthly round (a 30-day lead can arm the next occurrence before the
    current one passes). A daily reminder contributes one row per DUE chain
    day - each day is its own reminder with its own ack id, so an
    unacknowledged yesterday keeps its row while today's fires alongside it.

    ``snoozed`` maps an ack id to the resurface time a «بعداً» choice stored:
    such a row is withheld while that time is still ahead of ``now`` and
    re-enters the due set the moment it is not. The row's own fire time never
    moved - the resurface is the user's own deferral, not lateness, and
    :func:`allowed_snooze_kinds` keeps the offered kinds from landing past
    the event day, where a resurface could never surface at all.
    """
    today = today or jdatetime.date.today()
    acked_set = set(acked or ())
    snoozed_map = snoozed or {}
    due: List[DueReminder] = []
    for key, entry in events.items():
        reminder = entry.get(REMINDER_FIELD)
        if not reminder:
            continue
        for occurrence, days_before, fire_at in _occurrence_fires_up_to(
                key, reminder, today, now):
            days_remaining = (occurrence - today).days
            reminder_id = ack_id(key, occurrence,
                                 _day_reminder(reminder, days_before))
            if reminder_id in acked_set:
                continue
            until = snoozed_map.get(reminder_id)
            if until is not None and until > now:
                continue
            due.append(DueReminder(
                key=key,
                occurrence=occurrence,
                text=entry.get("text", ""),
                fire_at=fire_at,
                ack_id=reminder_id,
                days_remaining=days_remaining,
            ))
    return due


class CollapsedDue(NamedTuple):
    """The card's one presentation row per ``(key, occurrence)``.

    A daily chain's accumulated due days are merged so the card shows one
    row per event, not one per day - 11 identical rows for one event carry
    no information the row could lose (every chain day of an occurrence
    shares the row's own date line and countdown; only the invisible ack id
    differed). ``ids`` names every ack id the row stands for: acking or
    snoozing the row acts on the whole group, and the days still ahead of
    their fire time are never part of it, so the chain keeps firing on
    schedule. ``fire_at`` is the newest due day's fire time; every chain
    day shares the reminder's clock, so it answers the row's per-day
    questions (the «بعداً» narrowing, the day-kind resurface) for the whole
    group."""

    key: str
    occurrence: jdatetime.date
    text: str
    fire_at: datetime
    days_remaining: int
    ids: Tuple[str, ...]


def collapse_due(due: List[DueReminder]) -> List[CollapsedDue]:
    """Merge per-day due rows into the card's one row per ``(key,
    occurrence)``.

    The presentation half of the chain model: :func:`due_reminders` stays
    the per-day truth the stores and the re-checks ask (an ack id, a born-
    ack, a snooze all name one day), and this fold is what the card sees.
    Grouping order follows the input's, so a group's ``ids`` read earliest
    fire first. A plain reminder is a chain of one and collapses to itself,
    so a single-row card is byte-for-byte the old presentation."""
    groups: Dict[Tuple[str, jdatetime.date], List[DueReminder]] = {}
    for item in due:
        groups.setdefault((item.key, item.occurrence), []).append(item)
    collapsed = []
    for (key, occurrence), members in groups.items():
        collapsed.append(CollapsedDue(
            key=key,
            occurrence=occurrence,
            text=members[0].text,
            # The newest day's fire time: the group's due rows arrive chain
            # order, so the last member is the freshest fire.
            fire_at=members[-1].fire_at,
            days_remaining=members[0].days_remaining,
            ids=tuple(item.ack_id for item in members),
        ))
    return collapsed


def reminder_map(events: Dict[str, dict]) -> Dict[str, Optional[dict]]:
    """The per-key reminder view the born-ack snapshot stores: the reminder
    dict where the entry carries one, ``None`` where it does not. Reading the
    store through one helper keeps the snapshot and the diff on the same
    shape."""
    return {key: entry.get(REMINDER_FIELD) for key, entry in events.items()}


def occurrence_acked(key: str, entry: dict, acked: Sequence[str],
                     today: Optional[jdatetime.date] = None) -> bool:
    """True when the reminder's CURRENT occurrence is already acknowledged.

    The verdict a reminder row's spent state reads: the ack ids of the
    occurrence ``next_occurrence_jdate`` names are in the stored list - the
    same ids a due row on the card would carry. A lead/time edit changes
    the ids and re-lights the row; a text edit cannot (the id cannot see
    text); the prune dropping a passed occurrence re-arms the next round
    through the same walk. No reminder, no usable occurrence - never
    acked.

    A daily chain reads spent only when EVERY fire of the round is
    acknowledged - acknowledging a day that has already fired never spends
    a chain whose later days still have to come. A plain reminder is a
    chain of one, so its own id is the whole rule; the days still ahead
    live on the card when they fire and are acknowledged in turn.
    """
    reminder = (normalize_reminder(entry.get(REMINDER_FIELD))
                if isinstance(entry, dict) else None)
    if not reminder:
        return False
    occurrence = next_occurrence_jdate(key, today)
    if occurrence is None:
        return False
    acked_set = set(acked or ())
    ids = [ack_id(key, occurrence, _day_reminder(reminder, days_before))
           for days_before in chain_days(reminder)]
    return bool(ids) and all(value in acked_set for value in ids)


def newly_armed_past(old: Dict[str, Optional[dict]], new: Dict[str, Optional[dict]],
                     now: datetime,
                     today: Optional[jdatetime.date] = None) -> List[str]:
    """Ack ids to pre-acknowledge: reminders that are new or changed since the
    snapshot and whose fire time has already passed beyond the grace.

    A reminder added or retimed AFTER its fire time passed was created late;
    firing it would greet the user with a card of late reminders they just
    caused, so it is born acknowledged instead. An unchanged reminder never
    appears here (a text edit cannot re-arm), a REMOVED reminder has nothing
    to arm, and one whose fire time is still ahead fires normally later.

    A daily reminder created mid-chain was late for only PART of its chain:
    the chain days whose fire already passed beyond the grace are born
    acknowledged, and the days still ahead fire on schedule - acking the
    whole chain here would mute the very feature the user just asked for.
    Every upcoming round whose fire time has passed beyond the grace is
    included, matching :func:`due_reminders`' overlapping-round scan.
    """
    today = today or jdatetime.date.today()
    cutoff = now - REMINDER_GRACE
    armed: List[str] = []
    for key in set(old) | set(new):
        old_reminder = old.get(key)
        new_reminder = new.get(key)
        if old_reminder == new_reminder:
            continue
        if not new_reminder:
            continue
        for occurrence, days_before, fire_at in _occurrence_fires_up_to(
                key, new_reminder, today, cutoff):
            if fire_at >= cutoff:
                continue
            day = _day_reminder(new_reminder, days_before)
            armed.append(ack_id(key, occurrence, day))
    return armed


# --- snooze ------------------------------------------------------------------------

# The «بعداً» kinds the card's menu offers: two relative steps and the
# «فردا» deferral to tomorrow at the reminder's own clock.
SNOOZE_MINUTES_KIND = "10m"
SNOOZE_HOUR_KIND = "1h"
SNOOZE_DAY_KIND = "day"
SNOOZE_KINDS = (SNOOZE_MINUTES_KIND, SNOOZE_HOUR_KIND, SNOOZE_DAY_KIND)

# The «زمان دلخواه…» row's id. Deliberately not a member of SNOOZE_KINDS: a
# kind names a fixed resurface rule, while this one names an ask - the user
# picks the clock, so the target rides the ask instead.
SNOOZE_CUSTOM_KIND = "at"

SNOOZE_MINUTES = 10


def snooze_until(kind: str, now: datetime, fire_at: datetime) -> datetime:
    """The naive local datetime a snoozed row resurfaces at.

    The relative kinds step ``now`` forward. The day kind lands tomorrow at
    the row's own fire clock - the reminder's clock, not ``now``'s, so a
    09:00 reminder snoozed at 23:00 comes back at 09:00 the next morning,
    which is what "remind me tomorrow" reads as. ``fire_at`` is the row's
    own fire time; only its clock is read. An unknown kind is a caller bug
    and raises.
    """
    if kind == SNOOZE_MINUTES_KIND:
        return now + timedelta(minutes=SNOOZE_MINUTES)
    if kind == SNOOZE_HOUR_KIND:
        return now + timedelta(hours=1)
    if kind == SNOOZE_DAY_KIND:
        return datetime.combine(now.date() + timedelta(days=1), fire_at.time())
    raise ValueError(f"unknown snooze kind {kind!r}")


def snooze_target_for_clock(clock: str, now: datetime) -> Optional[datetime]:
    """The next datetime at ``clock`` ("HH:MM"): today when that time is
    still ahead of ``now``, tomorrow when it is not.

    A target has to be strictly ahead of the clock it is measured against: a
    resurface time equal to ``now`` is already due, so it would come back at
    once and read as if the snooze never happened. None for anything that is
    not a whole time of day.
    """
    try:
        hour_text, minute_text = str(clock).split(":")
        hour, minute = int(hour_text), int(minute_text)
    except (AttributeError, TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    target = datetime.combine(now.date(), time(hour, minute))
    if target > now:
        return target
    return target + timedelta(days=1)


def snooze_target_allowed(occurrence: jdatetime.date, until: datetime,
                          now: datetime) -> bool:
    """Whether a resurface time is honest for this row.

    A target is honest exactly when it is still ahead of the clock - an
    arrived target is already due, so storing it would do nothing - and lands
    on or before the occurrence's own date: a snooze past the event day could
    never surface its row again, because :func:`due_reminders` skips passed
    occurrences. One rule for both a kind's computed resurface and a target
    the user named.
    """
    return until > now and until.date() <= occurrence.togregorian()


def custom_snooze_available(occurrence: jdatetime.date, now: datetime) -> bool:
    """Whether the «زمان دلخواه…» row has any honest target left.

    Today's last clock (23:59) is reachable while it is still ahead of
    ``now``; once the day has spent it only tomorrow's clocks remain, and
    those are honest only while tomorrow is still on or before the event day.
    """
    if now < datetime.combine(now.date(), time(23, 59)):
        return True
    return now.date() + timedelta(days=1) <= occurrence.togregorian()


def prune_snoozes(snoozes: Dict[str, datetime],
                  now: datetime) -> Dict[str, datetime]:
    """The stored snooze map reduced to what still holds a row back.

    An entry whose resurface time has arrived no longer blocks anything -
    the reminder is due again - so it is dropped instead of lingering, the
    way :func:`prune_ack_ids` drops a passed occurrence. The map is keyed
    by ack id, so an entry whose reminder was edited or removed lingers at
    most until its own resurface time (a day, at most) and then goes."""
    return {value: until for value, until in snoozes.items() if until > now}


def allowed_snooze_kinds(occurrence: jdatetime.date, fire_at: datetime,
                         now: datetime) -> Tuple[str, ...]:
    """The «بعداً» kinds that may still be offered for this row, in
    :data:`SNOOZE_KINDS` order.

    A kind is allowed exactly when :func:`snooze_until`'s resurface is an
    honest target for the row (:func:`snooze_target_allowed`): a snooze past
    the event day could never surface its row again (``due_reminders`` skips
    passed occurrences), so offering it would promise a return the evaluate
    could never keep. On the event day the relative kinds die as midnight
    approaches - ten minutes stops at 23:50, the hour at 23:00 - and «فردا»
    is gone all day; a day before, all three still hold, since a «فردا»
    landing on the event day at the reminder's own clock is still on time.
    The verdict is per (occurrence, clock), which a collapsed chain row's
    whole id group shares - one narrowing answers every day of the group.
    """
    allowed = []
    for kind in SNOOZE_KINDS:
        resurface = snooze_until(kind, now, fire_at)
        if snooze_target_allowed(occurrence, resurface, now):
            allowed.append(kind)
    return tuple(allowed)

