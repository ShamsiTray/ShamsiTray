"""
Notification sound pins
-----------------------

The reminder ping's resolution chain and its play contract, without the module
ever touching the host's sound scheme or its audio device: the winreg surface is
faked in the module's own namespace (winreg may not even exist off Windows) the
way the theme backend's tests fake theirs, and the player is replaced wholesale.
"""
import logging
import os
import struct
import threading
import time
from types import SimpleNamespace

import pytest

import utils.notification_sound as ns


class _FakeWinReg:
    """Stand-in for the winreg surface the probe reads through.

    ``scheme_opened`` answers the scheme-existence read; ``assignment`` is
    the .Current default value (None reads missing - the FileNotFoundError
    winreg raises for a missing subkey or value); a denial set on either
    read stands for an unreadable registry."""
    HKEY_CURRENT_USER = None
    scheme_opened = False
    scheme_denial = None
    assignment = None
    assignment_denial = None
    queries = ()

    @staticmethod
    def OpenKey(root, path):
        if _FakeWinReg.scheme_denial is not None:
            raise _FakeWinReg.scheme_denial
        _FakeWinReg.queries = _FakeWinReg.queries + (path,)
        if _FakeWinReg.scheme_opened:
            return object()
        raise FileNotFoundError(path)

    @staticmethod
    def CloseKey(key):
        pass

    @staticmethod
    def QueryValue(root, path):
        if _FakeWinReg.assignment_denial is not None:
            raise _FakeWinReg.assignment_denial
        _FakeWinReg.queries = _FakeWinReg.queries + (path,)
        if _FakeWinReg.assignment is None:
            raise FileNotFoundError(path)
        return _FakeWinReg.assignment


class _RecordingPlayer:
    """Records every route the ping asks for; can refuse on demand.

    ``refuse`` names the methods that raise (``alias`` optionally limited to one
    event name through ``refuse_alias``), and ``block`` makes ``play_mci`` wait
    on an event so a test can prove the UI thread was not the one waiting."""
    def __init__(self):
        self.calls = []
        self.refuse = set()
        self.refuse_alias = None
        self.block = None
        self.started = None

    def _record(self, route, target):
        self.calls.append((route, target))
        if route in self.refuse and not (
                route == "alias" and self.refuse_alias not in (None, target)):
            raise RuntimeError("refused: %s" % route)

    def play_alias(self, alias):
        self._record("alias", alias)

    def play_wav(self, path):
        self._record("wav", path)

    def play_memory(self, path):
        self._record("memory", path)

    def play_mci(self, path):
        if self.started is not None:
            self.started.set()
        if self.block is not None:
            self.block.wait(5)
        self._record("mci", path)


class _FakeWinSound:
    """Records what the real player hands winsound; raises on demand."""
    SND_ALIAS = 0x00010000
    SND_ASYNC = 0x0001
    SND_NODEFAULT = 0x0002
    SND_FILENAME = 0x00020000
    SND_MEMORY = 0x0004
    calls = ()

    @classmethod
    def PlaySound(cls, name, flags):
        cls.calls = cls.calls + ((name, flags),)


class _FakeWaveBackend:
    """Fake winmm waveOut calls: records the lifecycle, opens no device."""
    handle = 0x5A5A

    def __init__(self):
        self.lock = threading.Lock()
        self.opened = []
        self.writes = []
        self.leases = []
        self.unprepared = []
        self.resets = []
        self.closed = []
        self.playing = set()
        self.open_error = None
        self.write_error = None
        self.open_gate = None
        self.auto_complete = True
        self.opened_event = threading.Event()

    def open(self, fmt):
        with self.lock:
            self.opened.append(fmt)
        self.opened_event.set()
        if self.open_gate is not None:
            self.open_gate.wait(5)
        if self.open_error is not None:
            raise self.open_error
        return self.handle

    def write(self, handle, samples):
        if self.write_error is not None:
            raise self.write_error
        with self.lock:
            lease = (samples, len(self.writes))
            self.writes.append((handle, samples))
            self.leases.append(lease)
            if not self.auto_complete:
                self.playing.add(lease)
        return lease

    def unprepare(self, handle, lease):
        with self.lock:
            self.unprepared.append((handle, lease))
            return lease not in self.playing

    def reset(self, handle):
        with self.lock:
            self.resets.append(handle)
            self.playing.clear()

    def close(self, handle):
        with self.lock:
            self.closed.append(handle)


@pytest.fixture(autouse=True)
def fake_sound_stack(monkeypatch):
    _FakeWinReg.scheme_opened = False
    _FakeWinReg.scheme_denial = None
    _FakeWinReg.assignment = None
    _FakeWinReg.assignment_denial = None
    _FakeWinReg.queries = ()
    _FakeWinSound.calls = ()
    ns._MEMORY_CACHE = None
    ns._MEMORY_BUFFERS.clear()
    ns._PLAY_FAILURE_LOGGED = False
    device = ns._PersistentWaveOut(backend_factory=_FakeWaveBackend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    monkeypatch.setattr(ns, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ns, "winreg", _FakeWinReg, raising=False)
    monkeypatch.setattr(ns, "winsound", _FakeWinSound, raising=False)
    monkeypatch.delenv("SystemRoot", raising=False)
    yield
    device.close()


class _Captured(logging.Handler):
    """Collects the module's own records: its logger sets propagate = False."""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    @property
    def warnings(self):
        return [record.getMessage() for record in self.records
                if record.levelno >= logging.WARNING]


@pytest.fixture
def captured():
    handler = _Captured()
    previous_level = ns.logger.level
    ns.logger.setLevel(logging.DEBUG)
    ns.logger.addHandler(handler)
    try:
        yield handler
    finally:
        ns.logger.removeHandler(handler)
        ns.logger.setLevel(previous_level)


ASSIGNED = r"C:\Windows\media\Windows Notify Calendar.wav"
STOCK = r"C:\Windows\media\Windows Notify Calendar.wav"


def _assigned(path=ASSIGNED):
    _FakeWinReg.scheme_opened = True
    _FakeWinReg.assignment = path


def _ping(**kwargs):
    """Run one ping and wait for its off-thread worker to finish."""
    worker = ns.play_reminder_sound(**kwargs)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive(), "the reminder sound worker did not finish"
    return worker


# --- the names and the chosen method ---------------------------------------------


def test_the_reminder_event_and_the_chosen_playback_method_are_pinned():
    """The exact registry names, pinned because the verdict logic alone cannot
    catch a typo'd name: Windows would resolve nothing and every route would
    stay silent. `memory` is the default because the samples, by ear, sound
    clearly closer to the file in a media player than the alias does."""
    assert ns.REMINDER_ALIAS == "Notification.Reminder"
    assert ns.FALLBACK_ALIAS == "Notification.Default"
    assert ns.STOCK_WAV_NAME == "Windows Notify Calendar.wav"
    assert ns.SCHEME_PATH == "\\".join(
        [r"AppEvents\Schemes\Apps\.Default", ns.REMINDER_ALIAS])
    assert ns.PLAYBACK_METHOD == "memory"
    assert ns.PLAYBACK_METHODS == ("alias", "file", "memory", "mci")


def test_the_stock_wav_follows_the_system_root(monkeypatch):
    assert ns._stock_wav_path().endswith(
        r"Windows\media\Windows Notify Calendar.wav")
    monkeypatch.setenv("SystemRoot", r"D:\Win")
    assert ns._stock_wav_path() == r"D:\Win\media\Windows Notify Calendar.wav"


# --- the probe reads -----------------------------------------------------------------


def test_an_assigned_scheme_names_the_reminder_event():
    _assigned()
    assert ns.reminder_alias(ns.default_probe) == ns.REMINDER_ALIAS
    assert ns.reminder_wav(ns.default_probe) == ASSIGNED


def test_a_system_without_the_scheme_falls_back_to_the_generic_event():
    assert ns.reminder_alias(ns.default_probe) == ns.FALLBACK_ALIAS
    assert ns.reminder_wav(ns.default_probe) is None


@pytest.mark.parametrize("assignment", ["", "(None)", "(none)"])
def test_an_empty_assignment_is_a_muted_reminder(assignment):
    """The real-world muted shape: the Sounds panel writes the .Current default
    as (None), and honoring it must beat the fallback - falling back to the
    generic event would un-mute what the user muted."""
    _assigned(assignment)
    assert ns.reminder_alias(ns.default_probe) is None
    assert ns.reminder_wav(ns.default_probe) is None


def test_a_missing_assignment_on_an_existing_scheme_is_muted():
    """Scheme key present, .Current gone: the user's assignment vanished -
    that is their mute, not a system to fall back on."""
    _FakeWinReg.scheme_opened = True
    assert ns.reminder_alias(ns.default_probe) is None


def test_a_non_string_assignment_reads_as_unset():
    _assigned(42)
    assert ns.reminder_alias(ns.default_probe) is None


def test_the_probe_reads_the_scheme_and_the_current_subkey():
    """The probe walks both reads on the one scheme path - and nothing else on
    the host's registry."""
    _assigned()
    ns.reminder_alias(ns.default_probe)
    assert _FakeWinReg.queries == (
        ns.SCHEME_PATH,
        ns.SCHEME_PATH + "\\" + ns.CURRENT_SUBKEY,
    )


def test_an_unreadable_registry_leaves_the_play_silent():
    """A denied read is not a reason to beep: both reads failing answers None
    (silence), never the fallback."""
    _FakeWinReg.scheme_denial = PermissionError("denied")
    _FakeWinReg.assignment_denial = PermissionError("denied")
    assert ns.reminder_alias(ns.default_probe) is None


def test_a_scheme_value_carrying_system_root_is_expanded(monkeypatch):
    """Scheme values may hold %SystemRoot% rather than a literal path (the
    stock Looping Alarm entry does), and a media player resolves it."""
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    _assigned(r"%SystemRoot%\media\Windows Notify Calendar.wav")
    assert ns.reminder_wav(ns.default_probe) == ASSIGNED


# --- the resolution chain -------------------------------------------------------------


def test_a_file_method_resolves_the_assigned_wav():
    _assigned()
    plan = ns.reminder_plan(ns.default_probe, "file", exists=lambda path: True)
    assert plan == ("file", ASSIGNED, "file")


@pytest.mark.parametrize("method", ["memory", "mci"])
def test_the_other_file_routes_keep_the_same_wav(method):
    """One wav, different route: the plan only changes the route it names."""
    _assigned()
    plan = ns.reminder_plan(ns.default_probe, method, exists=lambda path: True)
    assert plan == ("file", ASSIGNED, method)


def test_a_missing_assigned_file_falls_back_to_the_stock_wav(monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    _assigned(r"C:\gone\missing.wav")
    plan = ns.reminder_plan(ns.default_probe, "file",
                            exists=lambda path: path == STOCK)
    assert plan == ("file", STOCK, "file")


def test_a_system_without_the_scheme_uses_the_stock_wav(monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    plan = ns.reminder_plan(ns.default_probe, "file", exists=lambda path: True)
    assert plan == ("file", STOCK, "file")


def test_no_readable_wav_at_all_falls_back_to_the_event_alias(monkeypatch):
    """The file chain's last step before the alias: nothing on disk plays, so
    the event name goes to winsound (which resolves it through the scheme)."""
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    _assigned()
    plan = ns.reminder_plan(ns.default_probe, "file", exists=lambda path: False)
    assert plan == ("alias", ns.REMINDER_ALIAS, "alias")


def test_the_alias_method_never_touches_the_file_system():
    _assigned()
    plan = ns.reminder_plan(ns.default_probe, "alias",
                            exists=lambda path: pytest.fail("no file lookup"))
    assert plan == ("alias", ns.REMINDER_ALIAS, "alias")


@pytest.mark.parametrize("method", ns.PLAYBACK_METHODS)
@pytest.mark.parametrize("assignment", ["", "(None)"])
def test_a_muted_reminder_is_silent_in_every_method(method, assignment):
    """The user's own mute is honored whichever route the app would take: a
    mute is not a missing file to be replaced by the stock wav."""
    _assigned(assignment)
    plan = ns.reminder_plan(ns.default_probe, method, exists=lambda path: True)
    assert plan == ("silent", "", "")


# --- the play -------------------------------------------------------------------------


def test_the_ping_plays_the_assigned_wav_once():
    """The default route hands over the assigned wav's samples, one play per
    reminder - never the event alias beside it."""
    _assigned()
    player = _RecordingPlayer()
    _ping(player=player, exists=lambda path: True)
    assert player.calls == [("memory", ASSIGNED)]


def test_the_file_method_hands_over_the_path():
    _assigned()
    player = _RecordingPlayer()
    _ping(player=player, method="file", exists=lambda path: True)
    assert player.calls == [("wav", ASSIGNED)]


def test_the_memory_method_reads_the_same_wav():
    _assigned()
    player = _RecordingPlayer()
    _ping(player=player, method="memory",
          exists=lambda path: True)
    assert player.calls == [("memory", ASSIGNED)]


def test_the_alias_method_plays_the_event_name():
    _assigned()
    player = _RecordingPlayer()
    _ping(player=player, method="alias")
    assert player.calls == [("alias", ns.REMINDER_ALIAS)]


def test_a_generic_system_plays_the_fallback_event():
    player = _RecordingPlayer()
    _ping(player=player, method="alias")
    assert player.calls == [("alias", ns.FALLBACK_ALIAS)]


def test_a_refused_event_name_steps_to_the_generic_one():
    """The chain's last resort: an event Windows does not know raises from
    winsound, and the generic notification event is played instead."""
    _assigned()
    player = _RecordingPlayer()
    player.refuse = {"alias"}
    player.refuse_alias = ns.REMINDER_ALIAS
    _ping(player=player, method="alias")
    assert player.calls == [("alias", ns.REMINDER_ALIAS),
                            ("alias", ns.FALLBACK_ALIAS)]


def test_a_refused_generic_event_is_only_logged():
    player = _RecordingPlayer()
    player.refuse = {"alias"}
    _ping(player=player, method="alias")
    assert player.calls == [("alias", ns.FALLBACK_ALIAS)]


@pytest.mark.parametrize("method", ns.PLAYBACK_METHODS)
def test_a_muted_reminder_makes_no_play_at_all(method):
    """SND_NODEFAULT would already keep a failed lookup silent; the muted
    verdict short-circuits before any player is asked."""
    _assigned("")
    player = _RecordingPlayer()
    _ping(player=player, method=method)
    assert player.calls == []


def test_the_mci_route_does_not_block_the_caller(monkeypatch):
    """A blocking MCI play never runs on the caller's thread: the ping returns
    while the sound is still going, which is what keeps the card responsive."""
    import threading
    import time

    _assigned()
    # No host WAV dependency: the MCI route's up-front readability check must
    # not fail on a machine without the stock calendar sound.
    monkeypatch.setattr(ns, "_wav_bytes", lambda path: b"RIFF")
    player = _RecordingPlayer()
    player.block = threading.Event()
    player.started = threading.Event()
    began = time.perf_counter()
    worker = ns.play_reminder_sound(player=player, method="mci",
                                    exists=lambda path: True)
    elapsed = time.perf_counter() - began
    assert elapsed < 0.25, "the caller waited for the sound"
    assert player.started.wait(2), "the worker thread never started"
    assert player.calls == []          # still playing when the caller returned
    player.block.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert player.calls == [("mci", ASSIGNED)]


def test_a_refused_memory_buffer_falls_back_to_the_file_route():
    """S10: the default route's first failure step - the same wav, handed
    over by path, so a buffer winmm refuses still pings."""
    _assigned()
    player = _RecordingPlayer()
    player.refuse = {"memory"}
    _ping(player=player, exists=lambda path: True)
    assert player.calls == [("memory", ASSIGNED), ("wav", ASSIGNED)]


def test_a_refused_file_route_falls_back_to_the_event_alias():
    _assigned()
    player = _RecordingPlayer()
    player.refuse = {"memory", "wav"}
    _ping(player=player, exists=lambda path: True)
    assert player.calls == [("memory", ASSIGNED), ("wav", ASSIGNED),
                            ("alias", ns.REMINDER_ALIAS)]


def test_a_refused_event_alias_falls_back_to_the_generic_one():
    """The chain's end: memory, the file route, the reminder event, then the
    generic notification event - and nothing raises through the card."""
    _assigned()
    player = _RecordingPlayer()
    player.refuse = {"memory", "wav", "alias"}
    _ping(player=player, exists=lambda path: True)
    assert player.calls == [("memory", ASSIGNED), ("wav", ASSIGNED),
                            ("alias", ns.REMINDER_ALIAS),
                            ("alias", ns.FALLBACK_ALIAS)]


def test_an_unreadable_wav_falls_back_to_the_file_route(monkeypatch, tmp_path):
    """The real player's read is the first thing that can fail (a locked or
    vanished file): the memory route raises, and the ping degrades instead of
    going silent."""
    missing = tmp_path / "gone.wav"
    _assigned(str(missing))
    handed = []
    monkeypatch.setattr(ns, "_winmm_play",
                        lambda data, flags: handed.append(data) or True)
    player = ns.ReminderSoundPlayer()
    calls = []
    monkeypatch.setattr(player, "play_wav",
                        lambda path: calls.append(("wav", path)))
    _ping(player=player, exists=lambda path: True)
    assert calls == [("wav", str(missing))]
    assert handed == []


def test_a_failing_play_is_swallowed():
    """An audio device gone is a debug line, not an error through the
    controller's reconcile round."""
    _assigned()
    player = _RecordingPlayer()
    player.refuse = {"memory", "wav", "alias"}
    _ping(player=player, exists=lambda path: True)
    assert player.calls == [("memory", ASSIGNED), ("wav", ASSIGNED),
                            ("alias", ns.REMINDER_ALIAS),
                            ("alias", ns.FALLBACK_ALIAS)]


def test_a_mid_ping_mute_keeps_the_last_refusal(captured):
    """Memory and file both fail, then the scheme reads muted before the alias
    step: the one warning still names the last refusal instead of losing it
    with the empty fallback."""
    _assigned()

    class _MutingPlayer(_RecordingPlayer):
        def _record(self, route, target):
            if route == "wav":
                _FakeWinReg.assignment = "(None)"
            super()._record(route, target)

    player = _MutingPlayer()
    player.refuse = {"memory", "wav"}
    _ping(player=player, exists=lambda path: True)
    assert player.calls == [("memory", ASSIGNED), ("wav", ASSIGNED)]
    assert len(captured.warnings) == 1
    assert "refused: wav" in captured.warnings[0]


def test_a_plan_failure_is_logged_and_warned(captured):
    """A probe or file-existence check that raises while building the plan is
    still a swallowed garnish failure: a debug line and the session's one
    WARNING, never an unhandled worker exception."""
    _assigned()

    def explode(path):
        raise RuntimeError("probe exploded")

    player = _RecordingPlayer()
    _ping(player=player, exists=explode)
    assert player.calls == []
    messages = [record.getMessage() for record in captured.records]
    assert any("Reminder sound skipped: probe exploded" in message
               for message in messages)
    assert len(captured.warnings) == 1
    assert "could not be played" in captured.warnings[0]
    assert "probe exploded" in captured.warnings[0]


def test_parallel_failed_pings_warn_only_once(captured):
    """Two failed pings can finish together on their workers: only one spends
    the session's warning."""
    _assigned()
    party = 8
    barrier = threading.Barrier(party)

    class _BarrierPlayer(_RecordingPlayer):
        def __init__(self):
            super().__init__()
            self.refuse = {"memory", "wav", "alias"}

        def play_alias(self, alias):
            if alias == ns.FALLBACK_ALIAS:
                barrier.wait(timeout=5)
            super().play_alias(alias)

    player = _BarrierPlayer()
    workers = []
    for _ in range(party):
        worker = ns.play_reminder_sound(player=player,
                                        exists=lambda path: True)
        assert worker is not None
        workers.append(worker)
    for worker in workers:
        worker.join(timeout=5)
        assert not worker.is_alive()
    assert not barrier.broken, "a worker never reached the fallback barrier"
    assert sum(1 for route, target in player.calls
               if route == "alias" and target == ns.FALLBACK_ALIAS) == party
    assert len(captured.warnings) == 1


def test_a_ping_that_played_nothing_warns_once_per_session(captured):
    """A trimmed Windows image (the Media folder wiped, the sound scheme gone)
    leaves every route refused, and silence then has to be readable from the
    shipped INFO log: one WARNING names the plan and the last refusal, and a
    later silent ping in the same session stays at debug level so a daily
    reminder's card cannot fill the log."""
    _assigned()
    player = _RecordingPlayer()
    player.refuse = {"memory", "wav", "alias"}
    _ping(player=player, exists=lambda path: True)
    _ping(player=player, exists=lambda path: True)

    assert len(captured.warnings) == 1, "the warning repeated"
    line = captured.warnings[0]
    assert "could not be played" in line
    assert "file route" in line and ASSIGNED in line
    assert "refused: alias" in line, "the last refusal is not in the line"


def test_a_played_ping_warns_nothing(captured):
    _assigned()
    _ping(player=_RecordingPlayer(), exists=lambda path: True)
    assert captured.warnings == []


@pytest.mark.parametrize("method", ns.PLAYBACK_METHODS)
def test_a_muted_reminder_warns_nothing(method, captured):
    """The user's own mute is the answer, not a fault - and the plan never
    reaches a player, so nothing attempted and nothing failed."""
    _assigned("(None)")
    _ping(player=_RecordingPlayer(), method=method)
    assert captured.warnings == []


def test_the_memory_ping_does_not_wait_for_the_sound():
    """The default route is asynchronous: the ping returns while the sound is
    still going, which is what keeps the card responsive."""
    _assigned()
    player = _RecordingPlayer()
    began = time.perf_counter()
    worker = ns.play_reminder_sound(player=player, exists=lambda path: True)
    assert time.perf_counter() - began < 0.25
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert player.calls == [("memory", ASSIGNED)]


def test_the_whole_ping_runs_on_the_worker_thread(monkeypatch):
    """A slow registry read or wav probe would stall the GUI if it ran on
    the caller: the plan, the probe and the playback all ride the worker."""
    import threading

    caller = threading.get_ident()
    seen = []
    _assigned()
    real_plan = ns.reminder_plan

    def spy_plan(probe, method, exists):
        seen.append(("plan", threading.get_ident()))
        return real_plan(probe, method, exists)

    class ThreadPlayer(_RecordingPlayer):
        def _record(self, route, target):
            seen.append((route, threading.get_ident()))
            super()._record(route, target)

    monkeypatch.setattr(ns, "reminder_plan", spy_plan)
    player = ThreadPlayer()
    worker = ns.play_reminder_sound(player=player, exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert player.calls == [("memory", ASSIGNED)]
    assert [what for what, _ in seen] == ["plan", "memory"]
    assert all(ident != caller for _, ident in seen)
    assert all(ident == worker.ident for _, ident in seen)


def test_off_windows_the_ping_touches_nothing(monkeypatch):
    monkeypatch.setattr(ns.sys, "platform", "linux")
    player = _RecordingPlayer()
    assert ns.play_reminder_sound(player=player,
                                  exists=lambda path: True) is None
    assert _FakeWinReg.queries == ()
    assert player.calls == []


# --- prewarm and the synchronous memory fast path ------------------------------------


def test_prewarm_caches_the_plan_and_wav_samples(monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    _assigned(str(wav))
    reads = []
    monkeypatch.setattr(ns, "_read_wav",
                        lambda path: reads.append(path) or b"RIFF....WAVEfmt ")
    ns.prewarm_reminder_sound(exists=lambda path: True)
    assert reads == [str(wav)]
    assert ns._MEMORY_CACHE is not None
    assert ns._MEMORY_CACHE[0][0] == str(wav)


def test_a_warmed_memory_ping_plays_on_the_caller_thread(monkeypatch, tmp_path):
    """Prewarmed, the default memory ping skips the worker: no thread sits
    between the caller and winmm, and the cached samples are not read again."""
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    _assigned(str(wav))
    reads = []
    monkeypatch.setattr(ns, "_read_wav",
                        lambda path: reads.append(path) or b"RIFF....WAVEfmt ")
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    ns.prewarm_reminder_sound(exists=lambda path: True)
    caller = threading.get_ident()
    seen = []

    class ThreadPlayer(ns.ReminderSoundPlayer):
        def play_memory(self, path):
            seen.append(threading.get_ident())
            super().play_memory(path)

    player = ThreadPlayer()
    assert ns.play_reminder_sound(player=player,
                                  exists=lambda path: True) is None
    assert seen == [caller]
    assert reads == [str(wav)]
    assert ns._MEMORY_BUFFERS == [b"RIFF....WAVEfmt "]


def test_a_cache_for_another_wav_still_uses_the_worker(monkeypatch, tmp_path):
    """The fast path only covers a cache hit for the planned wav: a stale
    cache from another file must not play the wrong sound."""
    old = tmp_path / "old.wav"
    new = tmp_path / "new.wav"
    old.write_bytes(b"RIFFold")
    new.write_bytes(b"RIFFnew")
    _assigned(str(old))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    ns.prewarm_reminder_sound(exists=lambda path: True)
    _assigned(str(new))
    player = _RecordingPlayer()
    worker = ns.play_reminder_sound(player=player,
                                    exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert player.calls == [("memory", str(new))]


def test_a_non_memory_method_uses_a_worker_even_when_warmed(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    ns.prewarm_reminder_sound(exists=lambda path: True)
    player = _RecordingPlayer()
    worker = ns.play_reminder_sound(player=player, method="alias",
                                    exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert player.calls == [("alias", ns.REMINDER_ALIAS)]


def test_a_muted_ping_after_prewarm_returns_none_and_plays_nothing(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    ns.prewarm_reminder_sound(exists=lambda path: True)
    _assigned("(None)")
    player = _RecordingPlayer()
    assert ns.play_reminder_sound(player=player,
                                  exists=lambda path: True) is None
    assert player.calls == []


def test_a_warmed_plan_failure_logs_and_warns_without_a_worker(
        monkeypatch, tmp_path, captured):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    ns.prewarm_reminder_sound(exists=lambda path: True)

    def explode(path):
        raise RuntimeError("probe exploded")

    player = _RecordingPlayer()
    assert ns.play_reminder_sound(player=player, exists=explode) is None
    assert player.calls == []
    assert len(captured.warnings) == 1
    assert "probe exploded" in captured.warnings[0]


def test_a_prewarm_failure_is_debug_only(captured, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(ns, "reminder_plan", explode)
    ns.prewarm_reminder_sound()
    assert ns._MEMORY_CACHE is None
    assert captured.warnings == []
    assert any("Reminder sound prewarm skipped: registry unavailable"
               in record.getMessage() for record in captured.records)


def test_off_windows_prewarm_touches_nothing(monkeypatch):
    monkeypatch.setattr(ns.sys, "platform", "linux")
    calls = []
    monkeypatch.setattr(ns, "reminder_plan", lambda *a, **k: calls.append(1))
    ns.prewarm_reminder_sound()
    assert calls == []
    assert ns._MEMORY_CACHE is None


# --- the memory route's cache ---------------------------------------------------------


def test_the_wav_is_read_once_and_cached(monkeypatch, tmp_path):
    """The memory route's one disk touch: the second ping of the same file
    never opens it again."""
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    reads = []
    monkeypatch.setattr(ns, "_read_wav",
                        lambda path: reads.append(path) or b"RIFF....WAVEfmt ")
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    player = ns.ReminderSoundPlayer()
    player.play_memory(str(wav))
    player.play_memory(str(wav))
    assert reads == [str(wav)]
    assert ns._MEMORY_BUFFERS[-1] == b"RIFF....WAVEfmt "


def test_a_replaced_wav_is_read_again(monkeypatch, tmp_path):
    """A new mtime is a new file: the cache is keyed by (path, mtime), so a
    replaced sound is heard instead of the samples read before it."""
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFFold")
    reads = []
    monkeypatch.setattr(ns, "_read_wav",
                        lambda path: reads.append(path) or b"RIFFnew")
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    player = ns.ReminderSoundPlayer()
    player.play_memory(str(wav))
    assert reads == [str(wav)]
    stat = wav.stat()
    os.utime(wav, (stat.st_atime, stat.st_mtime + 5))
    player.play_memory(str(wav))
    assert reads == [str(wav), str(wav)]
    assert ns._MEMORY_BUFFERS[-1] == b"RIFFnew"


def test_the_cache_holds_one_entry(monkeypatch, tmp_path):
    """One entry, so a long-lived process cannot grow a wav cache: the last
    file read is the only one kept."""
    first = tmp_path / "a.wav"
    second = tmp_path / "b.wav"
    first.write_bytes(b"RIFFa")
    second.write_bytes(b"RIFFb")
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    player = ns.ReminderSoundPlayer()
    player.play_memory(str(first))
    player.play_memory(str(second))
    assert ns._MEMORY_CACHE is not None
    assert ns._MEMORY_CACHE[0][0] == str(second)


# --- the real player's flags ----------------------------------------------------------


def test_the_alias_route_is_async_and_never_defaults():
    ns.ReminderSoundPlayer().play_alias(ns.REMINDER_ALIAS)
    assert _FakeWinSound.calls == ((
        ns.REMINDER_ALIAS,
        _FakeWinSound.SND_ALIAS | _FakeWinSound.SND_ASYNC
        | _FakeWinSound.SND_NODEFAULT),)


def test_the_file_route_is_async_and_never_defaults():
    ns.ReminderSoundPlayer().play_wav(ASSIGNED)
    assert _FakeWinSound.calls == ((
        ASSIGNED,
        _FakeWinSound.SND_FILENAME | _FakeWinSound.SND_ASYNC
        | _FakeWinSound.SND_NODEFAULT),)


def test_the_memory_route_keeps_its_bytes_alive(monkeypatch, tmp_path):
    """winmm reads an SND_MEMORY buffer after the call returns in async mode,
    so the samples have to outlive `play_memory` whatever the caller does."""
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt " + b"x" * 64)
    seen = {}

    def fake_winmm_play(data, flags):
        seen["flags"] = flags
        seen["first"] = data[:4]
        return True

    monkeypatch.setattr(ns, "_winmm_play", fake_winmm_play)
    ns._MEMORY_BUFFERS.clear()
    ns.ReminderSoundPlayer().play_memory(str(wav))
    assert seen["first"] == b"RIFF"
    assert seen["flags"] & _FakeWinSound.SND_MEMORY
    assert seen["flags"] & _FakeWinSound.SND_ASYNC
    assert ns._MEMORY_BUFFERS == [wav.read_bytes()]


def test_a_refused_memory_buffer_raises(monkeypatch, tmp_path):
    """So the ping's own guard turns it into a debug line."""
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: False)
    with pytest.raises(OSError):
        ns.ReminderSoundPlayer().play_memory(str(wav))


def test_the_mci_route_reads_the_wav_through_the_shared_seam(
        monkeypatch, tmp_path):
    """R12-6: the MCI route handed winmm a path and let the device open the
    file, so it bypassed the one read every other route goes through and a wav
    the cache refuses could still reach the device. It now reads first."""
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    read = []
    monkeypatch.setattr(ns, "_read_wav", lambda path: read.append(path) or b"x")
    _FakeWinReg.scheme_opened = True
    _FakeWinReg.assignment = str(wav)
    player = _RecordingPlayer()
    worker = ns.play_reminder_sound(player=player, method="mci",
                                    exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert read == [str(wav)]
    assert player.calls == [("mci", str(wav))]


def test_the_mci_route_plays_nothing_when_the_wav_cannot_be_read(
        monkeypatch, tmp_path):
    """A wav the shared read refuses is not handed to the device: the failure
    is the ping's own debug line, not an MCI code nobody can read."""
    wav = tmp_path / "broken.wav"
    wav.write_bytes(b"")
    tried = threading.Event()

    def refuse(path):
        tried.set()
        raise OSError("unreadable wav")

    monkeypatch.setattr(ns, "_read_wav", refuse)
    _FakeWinReg.scheme_opened = True
    _FakeWinReg.assignment = str(wav)
    player = _RecordingPlayer()
    worker = ns.play_reminder_sound(player=player, method="mci",
                                    exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert tried.is_set()
    assert player.calls == []


# --- the persistent waveOut route -----------------------------------------------------


def _pcm_wav(channels=2, rate=48000, bits=16, frames=2, *,
             tag=1, extra_chunks=b"", data=None):
    """A RIFF/WAVE buffer with one PCM fmt chunk and one data chunk."""
    align = channels * (bits // 8)
    samples = (data if data is not None
               else bytes(range(1, align * frames + 1)))
    fmt = struct.pack("<HHIIHH", tag, channels, rate,
                      rate * align, align, bits)
    body = (b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
            + extra_chunks
            + b"data" + struct.pack("<I", len(samples)) + samples)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def _pcm_parsed(channels=2, rate=48000, bits=16):
    align = channels * (bits // 8)
    fmt = ns._PcmFormat(channels, rate, rate * align, align, bits)
    return ns._PcmWav(fmt, b"\x00" * align)


def test_parse_pcm_wav_reads_the_format_and_data_chunk():
    wav = _pcm_wav(channels=1, rate=22050, bits=16, data=b"\x01\x02\x03\x04",
                   extra_chunks=b"JUNK" + struct.pack("<I", 3) + b"abc\x00")
    parsed = ns._parse_pcm_wav(wav)
    assert parsed is not None
    assert parsed.format == ns._PcmFormat(1, 22050, 44100, 2, 16)
    assert parsed.samples == b"\x01\x02\x03\x04"


@pytest.mark.parametrize("payload", [
    b"",
    b"RIFF\x00\x00\x00\x00WAVE",
    _pcm_wav(tag=3),                    # not PCM
    _pcm_wav(bits=20),                  # unsupported sample width
    _pcm_wav(channels=2, bits=16, data=b"abc"),  # not whole frames
    _pcm_wav()[:-1],                    # truncated data chunk
    b"not a wav at all",
])
def test_parse_pcm_wav_rejects_what_the_fast_path_cannot_represent(payload):
    assert ns._parse_pcm_wav(payload) is None


def test_the_persistent_waveout_warms_once_and_reuses_the_handle():
    """The device opens once at prewarm; two pings write through the same
    already-open handle without another waveOutOpen."""
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    parsed = _pcm_parsed()
    worker = device.warm(parsed.format)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert backend.opened == [parsed.format]
    assert device.play(parsed) is True
    assert device.play(parsed) is True
    assert backend.opened == [parsed.format]
    assert backend.writes == [(backend.handle, parsed.samples),
                              (backend.handle, parsed.samples)]
    device.close()
    assert backend.closed == [backend.handle]


def test_warming_the_persistent_device_runs_off_the_caller_thread():
    """waveOutOpen can take hundreds of milliseconds; warm() returns at once
    and a ping arriving while it is still opening uses the fallback instead of
    waiting or starting a second open."""
    gate = threading.Event()
    backend = _FakeWaveBackend()
    backend.open_gate = gate
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    parsed = _pcm_parsed()
    began = time.perf_counter()
    worker = device.warm(parsed.format)
    assert time.perf_counter() - began < 0.25
    assert worker is not None and worker.is_alive()
    assert backend.opened_event.wait(2)
    assert device.play(parsed) is False
    assert len(backend.opened) == 1
    gate.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert device.play(parsed) is True
    assert len(backend.opened) == 1
    device.close()


def test_a_failed_persistent_write_disables_the_handle_and_reopens():
    """A device error falls back for that ping, closes the broken handle and
    warms a fresh one for the next ping."""
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    parsed = _pcm_parsed()
    worker = device.warm(parsed.format)
    worker.join(timeout=5)
    backend.write_error = OSError("device lost")
    backend.opened_event.clear()
    assert device.play(parsed) is False
    assert backend.closed == [backend.handle]
    assert backend.opened_event.wait(5), "the retry open never started"
    backend.write_error = None
    assert _wait_until(lambda: device.play(parsed))
    assert len(backend.opened) == 2
    device.close()


def test_a_still_playing_buffer_is_reset_before_the_next_ping_writes():
    """Two pings close together: the previous buffer is unprepared, reset
    when still playing, unprepared again, and then the new write lands."""
    backend = _FakeWaveBackend()
    backend.auto_complete = False
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    parsed = _pcm_parsed()
    worker = device.warm(parsed.format)
    worker.join(timeout=5)
    assert device.play(parsed) is True
    first = backend.leases[-1]
    assert device.play(parsed) is True
    assert backend.resets == [backend.handle]
    assert backend.unprepared == [(backend.handle, first),
                                  (backend.handle, first)]
    assert len(backend.writes) == 2
    device.close()
    assert backend.resets == [backend.handle, backend.handle]
    assert backend.closed == [backend.handle]


def test_a_different_wav_format_uses_the_fallback_without_reopening():
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    first = _pcm_parsed(channels=2, rate=48000, bits=16)
    other = _pcm_parsed(channels=1, rate=22050, bits=16)
    worker = device.warm(first.format)
    worker.join(timeout=5)
    assert device.play(other) is False
    assert backend.opened == [first.format]
    assert backend.writes == []
    device.close()


def test_a_backend_construction_failure_is_debug_only(captured):
    def explode():
        raise OSError("winmm missing")

    device = ns._PersistentWaveOut(backend_factory=explode)
    parsed = _pcm_parsed()
    assert device.warm(parsed.format) is None
    assert device.play(parsed) is False
    assert any("Persistent waveOut open failed: winmm missing"
               in record.getMessage() for record in captured.records)
    assert captured.warnings == []


def test_prewarm_opens_the_persistent_device_for_a_pcm_wav(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    payload = _pcm_wav(channels=2, rate=48000, bits=16)
    wav.write_bytes(payload)
    _assigned(str(wav))
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    ns.prewarm_reminder_sound(exists=lambda path: True)
    assert _wait_until(lambda: device._handle == backend.handle)
    assert len(backend.opened) == 1
    assert backend.opened[0] == ns._parse_pcm_wav(payload).format
    assert ns._MEMORY_CACHE[1] == payload
    device.close()


def test_prewarm_does_not_open_the_device_for_a_non_pcm_wav(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    _assigned(str(wav))
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    ns.prewarm_reminder_sound(exists=lambda path: True)
    assert ns._MEMORY_CACHE is not None
    assert backend.opened == []
    assert device._opening_key is None and device._open_token is None


def test_prewarm_warms_the_persistent_device_only_for_the_memory_route(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    ns.prewarm_reminder_sound(method="file", exists=lambda path: True)
    assert ns._MEMORY_CACHE is not None
    assert backend.opened == []


def test_a_warmed_memory_ping_writes_through_the_persistent_device(
        monkeypatch, tmp_path):
    """The warm synchronous path hands the samples straight to the already
    open waveOut handle - never to PlaySound's SND_MEMORY fallback."""
    wav = tmp_path / "ping.wav"
    payload = _pcm_wav(channels=2, rate=48000, bits=16)
    wav.write_bytes(payload)
    _assigned(str(wav))
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    fallback = []
    monkeypatch.setattr(ns, "_winmm_play",
                        lambda data, flags: fallback.append(data) or True)
    ns.prewarm_reminder_sound(exists=lambda path: True)
    assert _wait_until(lambda: device._handle == backend.handle)
    assert ns.play_reminder_sound(exists=lambda path: True) is None
    assert fallback == []
    assert backend.writes == [
        (backend.handle, ns._parse_pcm_wav(payload).samples)]
    assert ns._MEMORY_BUFFERS == []
    device.close()


def test_the_memory_player_falls_back_when_the_device_is_not_ready(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    fallback = []
    monkeypatch.setattr(ns, "_winmm_play",
                        lambda data, flags: fallback.append(data) or True)
    player = ns.ReminderSoundPlayer()
    player.play_memory(str(wav))
    assert fallback == [wav.read_bytes()]
    assert ns._MEMORY_BUFFERS == [wav.read_bytes()]
    assert _wait_until(lambda: device._handle == backend.handle)
    device.close()


def test_an_unsupported_wav_skips_the_persistent_device(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav(tag=3))
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    fallback = []
    monkeypatch.setattr(ns, "_winmm_play",
                        lambda data, flags: fallback.append(data) or True)
    ns.ReminderSoundPlayer().play_memory(str(wav))
    assert backend.opened == []
    assert fallback == [wav.read_bytes()]
    device.close()


def test_a_persistent_write_failure_falls_back_to_play_sound(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    parsed = ns._parse_pcm_wav(wav.read_bytes())
    worker = device.warm(parsed.format)
    worker.join(timeout=5)
    backend.write_error = OSError("device lost")
    fallback = []
    monkeypatch.setattr(ns, "_winmm_play",
                        lambda data, flags: fallback.append(data) or True)
    ns.ReminderSoundPlayer().play_memory(str(wav))
    assert fallback == [wav.read_bytes()]
    assert backend.closed == [backend.handle]
    device.close()
