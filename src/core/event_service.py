"""
Event Service (EVT-6)
---------------------

Single owner of the user-event store: the in-memory mapping, every path that
mutates it, and every path that persists it. The controller and the event
manager *request* operations from here and handle only application/UI state
(refreshes, dialogs) — the business rules (which key an edit lands on,
recurrence/expiry semantics, transactional saves) live in one place, so the
store, the calendar and the disk cannot disagree.

Every mutation follows the same shape (EVT-7)::

    snapshot = dict(events)
    mutate events in place
    if not save_user_events(events): restore snapshot in place; fail

The snapshot is restored IN PLACE (``clear()`` + ``update()``) rather than by
rebinding, because the calendar widget holds a live reference to this dict: a
rebinding rollback would restore ``service.events`` while the calendar kept
reading the mutated object.

Persistence failures are reported through ``on_save_error`` (a plain callable
the application points at its themed failure dialog); committed saves are
announced through ``on_store_changed`` (the application's refresh composition,
subscribed once) so no mutation caller re-composes "mutate then refresh".
A commit made from inside the running composition is announced by that
composition — re-entrant announcements are swallowed — so one user save
cannot run the refresh twice (the ride-along expiry cleanup would, when it
landed a removal).
Both hooks fire with no arguments and keep this module Qt-free and testable.
They sit after their transaction's outcome, so a listener that fails is
logged and skipped - it can never invert a verdict (a refresh failure
after a committed save leaves stale surfaces, not a failed save; a failed
save-failure notice after a rollback stays in the log, not the caller).
Interactive mutation paths pass ``notify=True``; background cleanup passes
``notify=False`` and only logs.
"""
from typing import Callable, Dict, List, Optional

import jdatetime

from utils.event_io import (
    REMINDER_FIELD,
    RECURRENCE_MODES,
    RECURRENCE_NONE,
    ImportPlan,
    build_import_plan,
    clean_expired_keys,
    keys_matching_date,
    load_user_events,
    normalize_reminder,
    recurrence_of_key,
    save_user_events,
    target_key_for,
)
from utils.logger import setup_logging

logger = setup_logging(__name__)


class _ReminderOmitted:
    """Sentinel marking an omitted ``reminder`` argument.

    Omitted means "leave an existing reminder alone" - pre-reminder callers
    never pass the argument. Explicit ``None`` is the caller asking to clear
    it, so the two cannot share a default.
    """
    __slots__ = ()


_REMINDER_OMITTED = _ReminderOmitted()


def _resolve_reminder(reminder, existing_entry):
    """The reminder a save lands on: omitted keeps the existing entry's,
    explicit ``None`` or a malformed value clears it, a valid dict replaces
    it."""
    if reminder is _REMINDER_OMITTED:
        raw = (existing_entry.get(REMINDER_FIELD)
               if isinstance(existing_entry, dict) else None)
        return normalize_reminder(raw)
    return normalize_reminder(reminder)


def _merge_text(existing: str, text: str) -> str:
    """Fold ``text`` into ``existing`` as a new line, never duplicating a line.

    A blank ``existing`` (the target key is gone by the time the merge runs) just
    yields the edited text, so a merge degrades into the plain edit rather than
    writing an empty event.
    """
    incoming = text.strip()
    if not existing:
        return incoming
    if any(line.strip() == incoming for line in existing.splitlines()):
        return existing
    return f"{existing}\n{incoming}"


class EventService:
    """Owns the user-event store and every mutation/persistence path."""

    def __init__(self):
        self.events: Dict[str, dict] = {}
        # UI hooks: called (no arguments) at the two edges of a save. The
        # application points ``on_save_error`` at its themed failure dialog and
        # ``on_store_changed`` at the one refresh composition every committed
        # save pushes to the surfaces through; tests point both at recorders.
        self.on_save_error: Optional[Callable[[], None]] = None
        self.on_store_changed: Optional[Callable[[], None]] = None
        # Announcements never re-enter while one is dispatching (see
        # _announce_changed): a commit that the composition itself makes is
        # announced by the composition already in flight.
        self._announcing = False
        self.reload()

    # --- state ------------------------------------------------------------------

    def reload(self) -> None:
        """(Re)load the store from disk.

        The refresh happens IN PLACE (``clear()`` + ``update()``) for the same
        reason the rollback in ``_commit`` does: the calendar widget holds a live
        reference to this dict, so rebinding would leave the calendar reading a
        stale object that nothing ever mutates again.
        """
        loaded = load_user_events()
        self.events.clear()
        self.events.update(loaded)
        logger.info(f"Loaded {len(self.events)} user events.")

    # Reads are event_io's pure query helpers over the live ``events`` dict (the
    # same functions this service uses for its own internal reads) - a second,
    # delegated query surface here was half-dead: nothing outside tests called
    # one, while the windows read the helpers over the live dict view directly.

    def __len__(self) -> int:
        return len(self.events)

    # --- persistence core -------------------------------------------------------

    def _commit(self, snapshot: Dict[str, dict], *, notify: bool = True) -> bool:
        """Persist the store; on failure restore ``snapshot`` in place and fail.

        The save is the ONLY disk write in every mutation path, so a save either
        leaves the complete new state on disk or the previous state — a
        half-applied file can never exist.
        """
        if save_user_events(self.events):
            self._announce_changed()
            return True
        logger.error("Failed to persist user events (in-memory state restored).")
        self.events.clear()
        self.events.update(snapshot)
        if notify and self.on_save_error is not None:
            try:
                self.on_save_error()
            except Exception:
                logger.exception(
                    "Save-failure notice could not be shown; the rollback already restored the store.")
        return False

    def _announce_changed(self) -> None:
        """Fire the store hook for one committed save.

        A commit performed by the composition itself dispatches during its own
        announcement and is swallowed there: the composition already running is
        that commit's announcement, and the final steps of its remaining pass
        read the settled store — no re-entrant pass, no duplicate UI work.
        A failure inside the composition is logged, not propagated: the save
        already committed, so the verdict cannot be revised.
        """
        if self.on_store_changed is None or self._announcing:
            return
        self._announcing = True
        try:
            self.on_store_changed()
        except Exception:
            logger.exception("Post-commit refresh failed; surfaces may be stale.")
        finally:
            self._announcing = False

    # --- mutations --------------------------------------------------------------

    def target_key(self, jdate: jdatetime.date, recurrence: str) -> str:
        """The key an event with ``recurrence`` takes when added on ``jdate``.

        Reusing an existing key of the SAME recurrence keeps a re-added
        recurring event on its own anchor: ``jdate`` can be a clamped occurrence
        — a day-31 monthly event is shown on the 30th, 30 Esfand on the 29th of
        a non-leap year — and re-deriving the key from it would walk the
        event's anchor one step further away on every save.

        Any other recurrence is a different logical event, so it gets its own
        key: a date may carry a one-time and a monthly event at once, which is
        what the calendar's per-event menus exist for.

        Public because the event manager adds through its own editor and must
        reach the same verdict as ``add()`` - a visible-date match there would
        call every event on the date a duplicate. The rule itself lives in
        ``utils.event_io.target_key_for``, shared with the calendar's pre-save
        collision check so the two can never disagree.
        """
        return target_key_for(self.events, jdate, recurrence)

    def add(self, jdate: jdatetime.date, text: str, recurrence: str = RECURRENCE_NONE,
            remove_after_finish: bool = False,
            reminder: Optional[dict] | _ReminderOmitted = _REMINDER_OMITTED) -> bool:
        """Add the event for ``jdate``, replacing the same-recurrence one if any.

        Keyed, not date-scoped: an existing event of the SAME recurrence is
        replaced (so re-adding is still an edit, never a duplicate), while
        events of other recurrences stay where they are. Recurring events ignore
        the auto-delete flag because they repeat forever.

        ``reminder`` is the optional canonical reminder dict (see
        ``normalize_reminder``); a malformed one is dropped with a warning, an
        explicit ``None`` clears it, and omitting the argument preserves a
        reminder the replaced same-recurrence entry already carried so
        pre-reminder callers never strip one. A brand-new entry with no
        reminder still omits the field entirely.

        Recurrence is validated HERE, not only in the UI: an arbitrary value
        would otherwise fall through key generation as a one-time key while
        being stored under its own recurrence — a key/entry mismatch.
        """
        if not jdate:
            return False
        if recurrence not in RECURRENCE_MODES:
            logger.warning(f"Unsupported recurrence {recurrence!r}; storing the event as one-time.")
            recurrence = RECURRENCE_NONE
        if not text or not text.strip():
            logger.warning("Ignoring attempt to add a user event with empty text.")
            return False
        snapshot = dict(self.events)
        key = self.target_key(jdate, recurrence)
        existing = self.events.get(key)
        if recurrence != RECURRENCE_NONE:
            remove_after_finish = False
        entry = {
            "text": text,
            "recurrence": recurrence,
            "remove_after_finish": remove_after_finish,
        }
        normalized_reminder = _resolve_reminder(reminder, existing)
        if normalized_reminder is not None:
            entry[REMINDER_FIELD] = normalized_reminder
        self.events[key] = entry
        return self._commit(snapshot)

    def update_key(self, key: str, jdate: jdatetime.date, text: str,
                   recurrence: str = RECURRENCE_NONE, remove_after_finish: bool = False,
                   merge_into: Optional[str] = None,
                   reminder: Optional[dict] | _ReminderOmitted = _REMINDER_OMITTED) -> bool:
        """Edit the entry stored at ``key``, leaving every other event alone.

        The key-scoped sibling of :meth:`add`, for editing ONE of the events
        visible on a date. ``jdate`` is the occurrence the user was looking at.

        The target key is ``key`` itself while the recurrence is unchanged:
        ``jdate`` can be a clamped occurrence — a day-31 monthly event is shown
        on the 30th, 30 Esfand on the 29th of a non-leap year — and re-deriving
        the key would walk the anchor one step further away on every edit.

        A changed recurrence is a different logical event, so the entry moves to
        that recurrence's key on ``jdate`` and only ``key`` is removed. If that
        target is already occupied the edit is REFUSED rather than overwriting
        whoever lives there: an edit must never silently destroy another event.
        The caller asks the user first and passes ``merge_into`` to go ahead.

        ``merge_into`` folds the edited text into the entry at that key as a new
        line (skipped when the text is already one of its lines) instead of
        replacing it, so merging never loses either event's text. The edited
        event's reminder wins on a merge, like ``remove_after_finish`` - the
        target's own reminder dies with its entry.

        ``reminder`` carries through like in :meth:`add`: normalized here, an
        explicit ``None`` clears it, and omitting the argument preserves the
        edited entry's own reminder even when the edit moves or merges it.
        """
        if key not in self.events:
            logger.debug(f"Ignoring edit of unknown event key {key!r}.")
            return False
        existing = self.events.get(key)
        if not jdate:
            return False
        if not text or not text.strip():
            logger.warning("Ignoring attempt to save a user event with empty text.")
            return False
        if recurrence not in RECURRENCE_MODES:
            logger.warning(f"Unsupported recurrence {recurrence!r}; storing the event as one-time.")
            recurrence = RECURRENCE_NONE
        target_key = merge_into or (
            key if recurrence_of_key(key) == recurrence else self.target_key(jdate, recurrence))
        if merge_into is None and target_key != key and target_key in self.events:
            logger.warning(
                f"Refusing to edit {key!r} onto the occupied key {target_key!r}; "
                "pass merge_into to fold the events together.")
            return False
        snapshot = dict(self.events)
        if merge_into:
            text = _merge_text(self.events.get(merge_into, {}).get("text", ""), text)
        if target_key != key:
            del self.events[key]
        entry = {
            "text": text,
            "recurrence": recurrence,
            "remove_after_finish": remove_after_finish if recurrence == RECURRENCE_NONE else False,
        }
        normalized_reminder = _resolve_reminder(reminder, existing)
        if normalized_reminder is not None:
            entry[REMINDER_FIELD] = normalized_reminder
        self.events[target_key] = entry
        return self._commit(snapshot)

    def remove_for_date(self, jdate: jdatetime.date, *, commit: bool = True) -> bool:
        """Remove every event variant matching ``jdate`` (specific, yearly, monthly).

        ``commit=False`` mutates in memory only (no save, no rollback).
        """
        if not jdate:
            return False
        matching = keys_matching_date(self.events, jdate)
        if not matching:
            return False
        snapshot = dict(self.events)
        for key in matching:
            del self.events[key]
        if not commit:
            return True
        return self._commit(snapshot)

    def delete_key(self, key: str) -> bool:
        """Delete one store entry by key (the event manager's delete)."""
        if key not in self.events:
            return False
        snapshot = dict(self.events)
        del self.events[key]
        return self._commit(snapshot)

    def upsert(self, key: str, entry: dict, *, replace_keys=()) -> bool:
        """Insert/replace one entry, first removing ``replace_keys``.

        The event manager's add/edit path: ``replace_keys`` carries the old key
        when an edit moved the event onto a new date (already confirmed by the
        caller when the target was occupied).
        """
        snapshot = dict(self.events)
        for old_key in replace_keys:
            self.events.pop(old_key, None)
        self.events[key] = entry
        return self._commit(snapshot)

    def clean_expired(self, *, notify: bool = False) -> List[str]:
        """Drop expired auto-delete events; returns the removed keys.

        Background cleanup (startup / midnight / time-change / minute tick) runs
        with ``notify=False``: a modal firing from a timer is dialog spam.
        """
        expired = clean_expired_keys(self.events)
        if not expired:
            return []
        logger.info(f"Removing {len(expired)} expired events.")
        snapshot = dict(self.events)
        for key in expired:
            del self.events[key]
        if self._commit(snapshot, notify=notify):
            return expired
        return []

    # --- import (EVT-5) ---------------------------------------------------------

    def plan_import(self, imported: Dict[str, dict]) -> ImportPlan:
        """Reconcile an import against the current store, mutating nothing.

        The returned plan carries the exact set of existing events the import
        would replace (same-event takeovers: exact-key overwrites and
        same-text same-date representation upgrades), so the UI can confirm
        before anything is applied. Entries the store already holds exactly
        ride through as the plan's ``unchanged`` no-ops.
        """
        return build_import_plan(self.events, imported)

    def apply_import(self, plan: ImportPlan) -> bool:
        """Apply a planned import atomically: ONE in-memory computation, ONE save.

        Replaced existing events are removed, the folded import entries are
        added, and expiry cleanup runs — all in memory first; the complete
        resulting state is then persisted exactly once. Saving once means a
        failed write can never leave a half-imported file on disk.
        """
        snapshot = dict(self.events)
        for key in plan.replaced_existing:
            self.events.pop(key, None)
        self.events.update(plan.applied)
        for key in clean_expired_keys(self.events):
            self.events.pop(key, None)
        return self._commit(snapshot)
