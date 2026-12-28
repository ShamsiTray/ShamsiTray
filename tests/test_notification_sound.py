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


class _FakeSoundWatch:
    """Fake OS change watcher: tests signal ``changed`` to stand for a
    registry-assignment or wav-file edit."""
    instances = []

    def __init__(self, wav_path):
        self.wav_path = wav_path
        self.thread = threading.get_ident()
        self.changed = threading.Event()
        self.closed = threading.Event()
        self.released = False
        _FakeSoundWatch.instances.append(self)

    def wait(self):
        while not self.closed.is_set():
            if self.changed.wait(0.02):
                return True
        return False

    def close(self):
        self.closed.set()

    def release(self):
        self.released = True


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
        self.reset_error = None
        self.unprepare_error = None
        self.unprepare_blocked = False
        self.close_error = None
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
        if self.unprepare_error is not None:
            raise self.unprepare_error
        if self.unprepare_blocked:
            return False
        with self.lock:
            return lease not in self.playing

    def reset(self, handle):
        with self.lock:
            self.resets.append(handle)
        if self.reset_error is not None:
            raise self.reset_error
        with self.lock:
            self.playing.clear()

    def close(self, handle):
        with self.lock:
            self.closed.append(handle)
        if self.close_error is not None:
            raise self.close_error


@pytest.fixture(autouse=True)
def fake_sound_stack(monkeypatch):
    _FakeWinReg.scheme_opened = False
    _FakeWinReg.scheme_denial = None
    _FakeWinReg.assignment = None
    _FakeWinReg.assignment_denial = None
    _FakeWinReg.queries = ()
    _FakeWinSound.calls = ()
    _FakeSoundWatch.instances = []
    old_thread = ns._stop_prepared_watch()
    if old_thread is not None and old_thread is not threading.current_thread():
        old_thread.join(timeout=2)
    ns._MEMORY_CACHE = None
    ns._MEMORY_BUFFERS.clear()
    ns._PLAY_FAILURE_LOGGED = False
    ns._PREPARED = None
    ns._PREWARM_TOKEN = None
    device = ns._PersistentWaveOut(backend_factory=_FakeWaveBackend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    monkeypatch.setattr(ns, "_CREATE_SOUND_WATCH", _FakeSoundWatch)
    monkeypatch.setattr(ns, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ns, "winreg", _FakeWinReg, raising=False)
    monkeypatch.setattr(ns, "winsound", _FakeWinSound, raising=False)
    monkeypatch.delenv("SystemRoot", raising=False)
    yield
    thread = ns._stop_prepared_watch()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=2)
    with ns._PREWARM_LOCK:
        ns._PREWARM_TOKEN = None
        ns._PREPARED = None
        ns._MEMORY_CACHE = None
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
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert reads == [str(wav)]
    assert ns._MEMORY_CACHE is not None
    assert ns._MEMORY_CACHE[0][0] == str(wav)


def test_a_warmed_memory_ping_plays_on_the_caller_thread(monkeypatch, tmp_path):
    """Prewarmed, the default memory ping skips the worker: no thread sits
    between the caller and winmm, and the cached samples are not read again."""
    wav = tmp_path / "ping.wav"
    payload = _pcm_wav()
    wav.write_bytes(payload)
    _assigned(str(wav))
    reads = []
    monkeypatch.setattr(ns, "_read_wav",
                        lambda path: reads.append(path) or payload)
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is not None
    caller = threading.get_ident()
    seen = []

    class ThreadPlayer(ns.ReminderSoundPlayer):
        def play_memory(self, path):
            seen.append(("memory", threading.get_ident()))
            super().play_memory(path)

        def play_prepared_memory(self, data, parsed):
            seen.append(("prepared", threading.get_ident()))
            super().play_prepared_memory(data, parsed)

    player = ThreadPlayer()
    assert ns.play_reminder_sound(player=player) is None
    assert seen == [("prepared", caller)]
    assert reads == [str(wav)]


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


def test_a_muted_ping_is_not_prepared_and_plays_nothing(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned("(None)")
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is None
    player = _RecordingPlayer()
    _ping(player=player, exists=lambda path: True)
    assert player.calls == []


def test_a_warmed_ping_with_a_failing_plan_logs_and_warns_on_the_worker(
        monkeypatch, tmp_path, captured):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is not None

    def explode(path):
        raise RuntimeError("probe exploded")

    player = _RecordingPlayer()
    failed = ns.play_reminder_sound(player=player, exists=explode)
    assert failed is not None
    failed.join(timeout=5)
    assert player.calls == []
    assert len(captured.warnings) == 1
    assert "probe exploded" in captured.warnings[0]


def test_a_prewarm_failure_is_debug_only(captured, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(ns, "reminder_plan", explode)
    worker = ns.prewarm_reminder_sound()
    assert worker is not None
    worker.join(timeout=5)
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
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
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
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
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
    worker = ns.prewarm_reminder_sound(method="file",
                                       exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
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
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert _wait_until(lambda: device._handle == backend.handle)
    assert ns.play_reminder_sound() is None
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

# --- regression pins: cleanup retention, thread guards and prepared playback -------------


def _warmed_device():
    """A persistent device opened through the fake backend with one warm lease."""
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    parsed = _pcm_parsed()
    worker = device.warm(parsed.format)
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert device._handle == backend.handle
    return backend, device, parsed


def test_cleanup_retains_a_handle_whose_reset_failed():
    backend, device, parsed = _warmed_device()
    assert device.play(parsed) is True
    lease = backend.leases[-1]
    backend.reset_error = OSError("reset refused")
    device.close()
    assert device._handle == backend.handle
    assert device._format_key is None
    assert device._leases == [lease]
    assert backend.closed == []
    writes = len(backend.writes)
    assert device.play(parsed) is False
    assert len(backend.writes) == writes
    assert len(backend.opened) == 1
    backend.reset_error = None
    device.close()
    assert device._handle is None
    assert device._format_key is None
    assert device._leases == []
    assert backend.closed == [backend.handle]


def test_cleanup_retains_a_lease_that_cannot_be_unprepared():
    backend, device, parsed = _warmed_device()
    assert device.play(parsed) is True
    lease = backend.leases[-1]
    backend.unprepare_error = OSError("unprepare failed")
    device.close()
    assert device._handle == backend.handle
    assert device._format_key is None
    assert device._leases == [lease]
    assert backend.closed == []
    backend.unprepare_error = None
    backend.unprepare_blocked = True
    device.close()
    assert device._handle == backend.handle
    assert device._leases == [lease]
    assert backend.closed == []
    backend.unprepare_blocked = False
    device.close()
    assert device._handle is None
    assert device._format_key is None
    assert device._leases == []
    assert backend.closed == [backend.handle]


def test_cleanup_retains_a_handle_whose_close_failed():
    backend, device, parsed = _warmed_device()
    backend.close_error = OSError("close failed")
    device.close()
    assert device._handle == backend.handle
    assert device._format_key is None
    assert device._leases == []
    assert backend.closed == [backend.handle]
    backend.close_error = None
    device.close()
    assert device._handle is None
    assert device._format_key is None
    assert backend.closed == [backend.handle, backend.handle]


def test_a_still_queued_lease_after_reset_refuses_the_write_and_keeps_the_handle():
    backend, device, parsed = _warmed_device()
    assert device.play(parsed) is True
    lease = backend.leases[-1]
    backend.unprepare_blocked = True
    writes = len(backend.writes)
    assert device.play(parsed) is False
    assert len(backend.writes) == writes
    assert device._handle == backend.handle
    assert device._format_key is None
    assert device._leases == [lease]
    assert backend.resets and all(r == backend.handle for r in backend.resets)
    backend.unprepare_blocked = False
    device.close()
    assert device._handle is None
    assert device._leases == []
    assert backend.closed == [backend.handle]


def test_a_failed_reset_while_retiring_keeps_the_lease_and_handle():
    backend, device, parsed = _warmed_device()
    assert device.play(parsed) is True
    lease = backend.leases[-1]
    backend.unprepare_blocked = True
    backend.reset_error = OSError("reset refused")
    assert device.play(parsed) is False
    assert device._handle == backend.handle
    assert device._format_key is None
    assert device._leases == [lease]
    backend.unprepare_blocked = False
    backend.reset_error = None
    device.close()
    assert device._handle is None
    assert backend.closed == [backend.handle]


def test_the_whole_prewarm_runs_on_the_worker_thread(monkeypatch, tmp_path):
    """Plan, wav read/cache, parse, local probe and device warm all run on the
    prewarm worker, never on the caller/GUI thread."""
    wav = tmp_path / "ping.wav"
    payload = _pcm_wav()
    wav.write_bytes(payload)
    _assigned(str(wav))
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    monkeypatch.setattr(ns, "_WAVEOUT_DEVICE", device)
    caller = threading.get_ident()
    seen = []
    real_plan = ns.reminder_plan
    real_entry = ns._load_wav_entry
    real_parse = ns._parse_pcm_wav
    real_local = ns._is_local_path
    real_warm = device.warm

    def spy_plan(probe, method, exists):
        seen.append(("plan", threading.get_ident()))
        return real_plan(probe, method, exists)

    def spy_entry(path):
        seen.append(("wav", threading.get_ident()))
        return real_entry(path)

    def spy_parse(data):
        seen.append(("parse", threading.get_ident()))
        return real_parse(data)

    def spy_local(path):
        seen.append(("local", threading.get_ident()))
        return real_local(path)

    def spy_warm(fmt):
        seen.append(("warm", threading.get_ident()))
        return real_warm(fmt)

    monkeypatch.setattr(ns, "reminder_plan", spy_plan)
    monkeypatch.setattr(ns, "_load_wav_entry", spy_entry)
    monkeypatch.setattr(ns, "_parse_pcm_wav", spy_parse)
    monkeypatch.setattr(ns, "_is_local_path", spy_local)
    monkeypatch.setattr(device, "warm", spy_warm)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert {what for what, _ in seen} == {"plan", "wav", "parse", "local",
                                          "warm"}
    assert all(ident != caller for _, ident in seen)
    assert all(ident == worker.ident for _, ident in seen)
    assert ns._PREPARED is not None
    assert _wait_until(lambda: device._handle == backend.handle)
    device.close()


def test_a_remote_wav_is_never_prepared_for_inline_playback(monkeypatch):
    remote = r"\\server\share\ping.wav"
    _assigned(remote)
    metadata = []

    def stub_getmtime(path):
        metadata.append(path)
        return 1234.0

    monkeypatch.setattr(ns.os.path, "getmtime", stub_getmtime)
    monkeypatch.setattr(ns, "_read_wav", lambda path: _pcm_wav())
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    # Keep the real local-drive probe under test: it must refuse the UNC name.
    assert ns._is_local_path(remote) is False
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert ns._PREPARED is None
    assert _FakeSoundWatch.instances == []
    assert metadata == [remote]
    player = _RecordingPlayer()
    ping_worker = ns.play_reminder_sound(player=player,
                                         exists=lambda path: True)
    assert ping_worker is not None
    ping_worker.join(timeout=5)
    assert not ping_worker.is_alive()
    assert player.calls == [("memory", remote)]


@pytest.mark.parametrize("path", ["", "ping.wav", r"\\server\share\ping.wav",
                                  "//server/share/ping.wav"])
def test_local_path_probe_refuses_unc_relative_and_empty_paths(path):
    assert ns._is_local_path(path) is False


def test_a_non_pcm_wav_is_never_prepared_for_inline_playback(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    binary = b"RIFF....WAVEfmt "
    wav.write_bytes(binary)
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_read_wav", lambda path: binary)
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert ns._PREPARED is None
    player = _RecordingPlayer()
    _ping(player=player)
    assert player.calls == [("memory", str(wav))]


def test_a_cache_miss_after_prewarm_still_uses_the_worker(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is not None
    ns._MEMORY_CACHE = None
    player = _RecordingPlayer()
    ping_worker = ns.play_reminder_sound(player=player)
    assert ping_worker is not None
    ping_worker.join(timeout=5)
    assert not ping_worker.is_alive()
    assert player.calls == [("memory", str(wav))]


def test_a_changed_method_after_prewarm_uses_the_worker(monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is not None
    player = _RecordingPlayer()
    ping_worker = ns.play_reminder_sound(player=player, method="alias")
    assert ping_worker is not None
    ping_worker.join(timeout=5)
    assert not ping_worker.is_alive()
    assert player.calls == [("alias", ns.REMINDER_ALIAS)]


def test_an_explicit_probe_bypasses_the_prepared_route(monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is not None
    player = _RecordingPlayer()
    ping_worker = ns.play_reminder_sound(
        probe=ns.ReminderSoundProbe(), player=player)
    assert ping_worker is not None
    ping_worker.join(timeout=5)
    assert not ping_worker.is_alive()
    assert player.calls == [("memory", str(wav))]


def test_a_prepared_ping_does_no_filesystem_or_registry_work_on_the_caller_thread(
        monkeypatch, tmp_path):
    """The inline fast path touches only already-warmed memory; plan, wav read,
    modtime, local probe and device checks all happened on the prewarm worker."""
    wav = tmp_path / "ping.wav"
    payload = _pcm_wav()
    wav.write_bytes(payload)
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is not None
    assert _wait_until(lambda: ns._WAVEOUT_DEVICE._handle is not None)
    _FakeWinReg.queries = ()

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "caller-thread prework ran during prepared playback")

    monkeypatch.setattr(ns, "reminder_plan", forbidden)
    monkeypatch.setattr(ns, "_wav_entry", forbidden)
    monkeypatch.setattr(ns, "_wav_bytes", forbidden)
    monkeypatch.setattr(ns, "_read_wav", forbidden)
    monkeypatch.setattr(ns, "_is_local_path", forbidden)
    monkeypatch.setattr(ns.os.path, "isfile", forbidden)
    monkeypatch.setattr(ns.os.path, "getmtime", forbidden)
    monkeypatch.setattr(ns.os.path, "exists", forbidden)
    played = []

    def fake_waveout(parsed):
        played.append(parsed)
        return True

    monkeypatch.setattr(ns, "_waveout_play_parsed", fake_waveout)
    caller = threading.get_ident()
    seen = []

    class Player(ns.ReminderSoundPlayer):
        def play_prepared_memory(self, data, parsed):
            seen.append((threading.get_ident(), data, parsed))
            super().play_prepared_memory(data, parsed)

        def play_memory(self, path):
            raise AssertionError("the caller fell back to the worker route")

    assert ns.play_reminder_sound(player=Player()) is None
    assert len(seen) == 1
    assert seen[0][0] == caller
    assert seen[0][1] == payload
    assert played and played[0].samples == ns._parse_pcm_wav(payload).samples
    assert _FakeWinReg.queries == ()


def test_a_stale_prewarm_worker_cannot_publish_over_a_newer_one(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    entered = threading.Event()
    release = threading.Event()
    calls = []
    real_plan = ns.reminder_plan

    def controlled_plan(probe, method, exists):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            release.wait(5)
        return real_plan(probe, method, exists)

    monkeypatch.setattr(ns, "reminder_plan", controlled_plan)
    first = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert first is not None
    assert entered.wait(5)
    second = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert second is not None
    second.join(timeout=5)
    assert not second.is_alive()
    assert ns._PREPARED is not None
    published = ns._PREPARED
    release.set()
    first.join(timeout=5)
    assert not first.is_alive()
    assert ns._PREPARED is published


def test_a_superseded_prewarm_cannot_replace_the_published_cache(
        monkeypatch, tmp_path):
    """A stale worker finishing its wav read after a newer prewarm published
    must leave both the cache entry and the prepared fast path alone."""
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    entered = threading.Event()
    release = threading.Event()
    real_load = ns._load_wav_entry
    stale_payload = _pcm_wav(data=b"\x11" * 8)
    calls = []

    def controlled_load(path):
        calls.append(path)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
            return (path, 1234.0), stale_payload
        return real_load(path)

    monkeypatch.setattr(ns, "_load_wav_entry", controlled_load)
    first = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert first is not None
    assert entered.wait(5)
    second = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert second is not None
    second.join(timeout=5)
    assert not second.is_alive()
    published = ns._PREPARED
    assert published is not None
    newer_cache = ns._MEMORY_CACHE
    assert newer_cache is not None
    assert newer_cache[1] is published.data
    release.set()
    first.join(timeout=5)
    assert not first.is_alive()
    assert ns._MEMORY_CACHE is newer_cache
    assert ns._PREPARED is published
    assert _FakeSoundWatch.instances[0].released is True
    assert _FakeSoundWatch.instances[-1].released is False
    seen = []

    class PreparedPlayer(_RecordingPlayer):
        def play_prepared_memory(self, data, parsed):
            seen.append((threading.get_ident(), data, parsed))

    caller = threading.get_ident()
    assert ns.play_reminder_sound(player=PreparedPlayer()) is None
    assert seen == [(caller, published.data, published.wav)]


def test_a_watch_assignment_change_invalidates_and_reprewarms(
        monkeypatch, tmp_path):
    first_wav = tmp_path / "first.wav"
    second_wav = tmp_path / "second.wav"
    first_payload = _pcm_wav(data=b"\x01" * 8)
    second_payload = _pcm_wav(data=b"\x02" * 8)
    first_wav.write_bytes(first_payload)
    second_wav.write_bytes(second_payload)
    _assigned(str(first_wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    caller = threading.get_ident()
    entered = threading.Event()
    release = threading.Event()
    real_load = ns._load_wav_entry
    loads = []

    def controlled_load(path):
        loads.append(threading.get_ident())
        if len(loads) == 2:
            entered.set()
            assert release.wait(5)
        return real_load(path)

    monkeypatch.setattr(ns, "_load_wav_entry", controlled_load)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is not None
    assert ns._PREPARED.target == str(first_wav)
    first_watch = _FakeSoundWatch.instances[-1]
    _assigned(str(second_wav))
    first_watch.changed.set()
    assert entered.wait(5)
    assert ns._PREPARED is None
    assert ns._MEMORY_CACHE is None
    player = _RecordingPlayer()
    ping = ns.play_reminder_sound(player=player, exists=lambda path: True)
    assert ping is not None
    ping.join(timeout=5)
    assert not ping.is_alive()
    assert player.calls == [("memory", str(second_wav))]
    release.set()
    assert _wait_until(
        lambda: ns._PREPARED is not None
        and ns._PREPARED.target == str(second_wav))
    assert _wait_until(lambda: first_watch.released)
    second_watch = _FakeSoundWatch.instances[-1]
    assert second_watch is not first_watch
    assert second_watch.thread != caller
    assert all(ident != caller for ident in loads)
    prepared = []
    caller = threading.get_ident()

    class PreparedPlayer(_RecordingPlayer):
        def play_prepared_memory(self, data, parsed):
            prepared.append((threading.get_ident(), data))

    assert ns.play_reminder_sound(player=PreparedPlayer()) is None
    assert prepared == [(caller, second_payload)]


def test_a_watch_mute_toggle_invalidates_prepared_playback(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    caller = threading.get_ident()
    real_plan = ns.reminder_plan
    plan_threads = []

    def spy_plan(*args, **kwargs):
        plan_threads.append(threading.get_ident())
        return real_plan(*args, **kwargs)

    monkeypatch.setattr(ns, "reminder_plan", spy_plan)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is not None
    watch = _FakeSoundWatch.instances[-1]
    _assigned("(None)")
    watch.changed.set()
    assert _wait_until(lambda: watch.released)
    assert _wait_until(lambda: ns._PREPARED is None)
    assert ns._MEMORY_CACHE is None
    player = _RecordingPlayer()
    ping = ns.play_reminder_sound(player=player, exists=lambda path: True)
    assert ping is not None
    ping.join(timeout=5)
    assert not ping.is_alive()
    assert player.calls == []
    assert _FakeSoundWatch.instances == [watch]
    assert plan_threads and all(ident != caller for ident in plan_threads)


def test_a_watch_wav_edit_invalidates_prepared_samples(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    first_payload = _pcm_wav(data=b"\x01" * 8)
    second_payload = _pcm_wav(data=b"\x02" * 8)
    wav.write_bytes(first_payload)
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    caller = threading.get_ident()
    reads = []
    real_read = ns._read_wav

    def spy_read(path):
        reads.append(threading.get_ident())
        return real_read(path)

    monkeypatch.setattr(ns, "_read_wav", spy_read)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert ns._PREPARED is not None
    assert ns._PREPARED.data == first_payload
    watch = _FakeSoundWatch.instances[-1]
    wav.write_bytes(second_payload)
    stat = wav.stat()
    os.utime(wav, (stat.st_atime, stat.st_mtime + 5))
    watch.changed.set()
    assert _wait_until(
        lambda: ns._PREPARED is not None
        and ns._PREPARED.data == second_payload)
    assert _wait_until(lambda: watch.released)
    assert ns._MEMORY_CACHE[1] == second_payload
    assert len(reads) == 2
    assert all(ident != caller for ident in reads)
    replacement = _FakeSoundWatch.instances[-1]
    assert replacement is not watch
    assert replacement.thread != caller
    prepared = []

    class PreparedPlayer(_RecordingPlayer):
        def play_prepared_memory(self, data, parsed):
            prepared.append((threading.get_ident(), data))

    assert ns.play_reminder_sound(player=PreparedPlayer()) is None
    assert prepared == [(caller, second_payload)]


def test_the_prepared_watch_is_created_and_waited_on_by_the_same_live_thread(
        monkeypatch, tmp_path):
    """Windows signals change notifications when their creating thread exits.

    The watcher handles must be built on the long-lived watcher thread itself,
    not on the prewarm worker that returns right after publishing."""
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    entered = threading.Event()
    seen = {}
    real_wait = _FakeSoundWatch.wait

    class _ThreadCheckWatch(_FakeSoundWatch):
        def __init__(self, wav_path):
            super().__init__(wav_path)
            self.created_ident = threading.get_ident()

        def wait(self):
            seen["created"] = self.created_ident
            seen["waited"] = threading.get_ident()
            seen["thread"] = threading.current_thread()
            entered.set()
            return real_wait(self)

    monkeypatch.setattr(ns, "_CREATE_SOUND_WATCH", _ThreadCheckWatch)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert entered.wait(5), "the watcher never started waiting"
    watch = _FakeSoundWatch.instances[-1]
    assert seen["created"] == seen["waited"]
    assert seen["created"] != worker.ident
    assert seen["thread"].is_alive()
    published = ns._PREPARED
    time.sleep(0.1)
    assert _FakeSoundWatch.instances == [watch]
    assert ns._PREPARED is published


def test_the_watch_stop_signal_holds_the_lock_against_handle_release():
    """A concurrent release must not close and reuse the stop handle while
    close() is signaling it."""
    watch = object.__new__(ns._WindowsSoundWatch)
    watch._lock = threading.Lock()
    watch._closed = False
    watch._released = False
    watch._stop_event = 111
    watch._reg_key = None
    watch._reg_event = None
    watch._file_handle = None
    watch._handles = [111]
    signals = []

    class _Kernel:
        def SetEvent(self, handle):
            lock_held = not watch._lock.acquire(blocking=False)
            if not lock_held:
                watch._lock.release()
            signals.append((handle, lock_held))
            return True

        def CloseHandle(self, handle):
            return True

    watch._kernel = _Kernel()
    watch._advapi = SimpleNamespace(RegCloseKey=lambda key: 0)
    watch.close()
    assert signals == [(111, True)]
    watch.release()


def test_a_prewarm_read_failure_releases_its_watch(
        monkeypatch, captured, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))

    def broken_load(path):
        raise OSError("file vanished")

    monkeypatch.setattr(ns, "_load_wav_entry", broken_load)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert ns._PREPARED is None
    assert len(_FakeSoundWatch.instances) == 1
    assert _FakeSoundWatch.instances[0].closed.is_set()
    assert _FakeSoundWatch.instances[0].released is True
    assert captured.warnings == []


def test_a_failed_watch_disables_prepared_playback(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))

    class BrokenWatch(_FakeSoundWatch):
        def wait(self):
            raise OSError("watch failed")

    monkeypatch.setattr(ns, "_CREATE_SOUND_WATCH", BrokenWatch)
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    worker = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert worker is not None
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert _wait_until(lambda: ns._PREPARED is None)
    assert ns._MEMORY_CACHE is None
    assert len(BrokenWatch.instances) == 1
    assert _wait_until(lambda: BrokenWatch.instances[0].released)
    player = _RecordingPlayer()
    ping = ns.play_reminder_sound(player=player, exists=lambda path: True)
    assert ping is not None
    ping.join(timeout=5)
    assert not ping.is_alive()
    assert player.calls == [("memory", str(wav))]


def test_starting_a_prewarm_clears_the_previous_prepared_plan(
        monkeypatch, tmp_path):
    wav = tmp_path / "ping.wav"
    wav.write_bytes(_pcm_wav())
    _assigned(str(wav))
    monkeypatch.setattr(ns, "_winmm_play", lambda data, flags: True)
    first = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert first is not None
    first.join(timeout=5)
    assert ns._PREPARED is not None
    entered = threading.Event()
    release = threading.Event()
    real_plan = ns.reminder_plan

    def controlled_plan(probe, method, exists):
        entered.set()
        release.wait(5)
        return real_plan(probe, method, exists)

    monkeypatch.setattr(ns, "reminder_plan", controlled_plan)
    second = ns.prewarm_reminder_sound(exists=lambda path: True)
    assert second is not None
    assert entered.wait(5)
    assert ns._PREPARED is None
    release.set()
    second.join(timeout=5)
    assert not second.is_alive()
    assert ns._PREPARED is not None


def test_a_prewarm_thread_that_cannot_start_leaves_nothing_prepared(
        monkeypatch, captured):
    _assigned(r"C:\ping.wav")

    class _Unstartable:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("thread start refused")

    monkeypatch.setattr(ns.threading, "Thread", _Unstartable)
    assert ns.prewarm_reminder_sound(exists=lambda path: True) is None
    assert ns._PREPARED is None
    assert ns._PREWARM_TOKEN is None
    assert ns._MEMORY_CACHE is None
    assert captured.warnings == []
    assert any(
        "Reminder sound prewarm thread did not start: thread start refused"
        in record.getMessage() for record in captured.records)


def test_a_play_worker_that_cannot_start_is_debug_only(monkeypatch, captured):
    class _Unstartable:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("thread start refused")

    monkeypatch.setattr(ns.threading, "Thread", _Unstartable)
    player = _RecordingPlayer()
    assert ns.play_reminder_sound(player=player,
                                  exists=lambda path: True) is None
    assert player.calls == []
    assert captured.warnings == []
    assert any(
        "Reminder sound worker did not start: thread start refused"
        in record.getMessage() for record in captured.records)


def test_a_waveout_open_thread_that_cannot_start_clears_the_open_token(
        monkeypatch, captured):
    class _Unstartable:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("thread start refused")

    monkeypatch.setattr(ns.threading, "Thread", _Unstartable)
    backend = _FakeWaveBackend()
    device = ns._PersistentWaveOut(backend_factory=lambda: backend)
    assert device.warm(_pcm_parsed().format) is None
    assert device._handle is None
    assert device._format_key is None
    assert device._opening_key is None
    assert device._open_token is None
    assert backend.opened == []
    assert captured.warnings == []
    assert any(
        "Persistent waveOut open thread did not start: thread start refused"
        in record.getMessage() for record in captured.records)


def test_prepared_memory_falls_back_to_play_sound_without_a_file_read(
        monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("a file read ran during prepared playback")

    calls = []
    monkeypatch.setattr(ns, "_waveout_play_parsed", lambda parsed: False)
    monkeypatch.setattr(ns, "_winmm_play",
                        lambda data, flags: calls.append(data) or True)
    monkeypatch.setattr(ns, "_read_wav", forbidden)
    monkeypatch.setattr(ns, "_wav_bytes", forbidden)
    data = _pcm_wav()
    parsed = ns._parse_pcm_wav(data)
    ns.ReminderSoundPlayer().play_prepared_memory(data, parsed)
    assert calls == [data]
    assert ns._MEMORY_BUFFERS == [data]
