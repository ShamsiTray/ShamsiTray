"""
Notification Sound
------------------

The reminder card's ping. Windows already has the place where users tune
notification sounds per event (Control Panel > Sound > Sounds) and a reminder
IS one of its notifications, so the card plays the sound the user assigned to
the reminder event instead of bundling a wav of its own.

The event is ``Notification.Reminder`` (Windows' own assignment here is
``Windows Notify Calendar.wav``) and the sound is that assignment's wav file,
played through ``PLAYBACK_METHOD`` - ``memory`` by default, the samples handed
straight to winmm: by ear that sounds clearly closer to the file than the alias
does, and handing the same audio to Windows as an alias (``SND_ALIAS``) is
audibly thinner on some machines. A memory play that cannot read the wav, or that winmm refuses, falls
back to the file route for the same wav, then to the event alias, then to the
generic event. The other methods (``alias``, ``file``, ``mci``) are one constant
away; ``qt`` is deliberately not here, since the app never links QtMultimedia.

An event the user assigned no sound to stays silent, whatever the method - that
assignment is their mute. A system without the event at all (or with an
unreadable scheme) falls back to the stock wav, then to the alias, then to the
generic ``Notification.Default`` event. The registry reads sit behind a probe
seam and the playback behind a player seam, both of which tests fake, and any
failure is a debug line: the card is the reminder, the ping is garnish. A ping
that tried to play and played nothing - the shape a trimmed Windows image
leaves behind, with the Media folder or the whole sound scheme gone - spends one
WARNING a session naming the plan and the last refusal, so that silence is
answerable from the log.
"""
import logging
import os
import struct
import sys
import threading
import time
from dataclasses import dataclass

from utils.logger import setup_logging

# winsound and winreg exist only on Windows; guard the imports the way the
# play is guarded, so importing this module never depends on the host platform.
if sys.platform == 'win32':
    import winsound
    import winreg

logger = setup_logging(__name__)

# The scheme event the reminder sound is assigned to, and the generic event the
# ping falls back to when the reminder one cannot be played at all.
REMINDER_ALIAS = "Notification.Reminder"
FALLBACK_ALIAS = "Notification.Default"
# The wav Windows ships for the reminder event; used when the scheme names no
# readable file (a fresh profile, a foreign locale, a locked registry).
STOCK_WAV_NAME = "Windows Notify Calendar.wav"
CURRENT_SUBKEY = ".Current"
# winsound resolves an SND_ALIAS against the .Default app's scheme table, so
# the probe reads the user's assignment from the very scheme the play sounds:
# a muted event must not be played over by way of another alias.
SCHEME_PATH = rf"AppEvents\Schemes\Apps\.Default\{REMINDER_ALIAS}"
# The two shapes a muted scheme reads as: the Sounds panel writes (None)
# literally, and an empty REG_SZ is the other way an assignment vanishes.
MUTED_ASSIGNMENTS = ("", "(none)")

# How the wav reaches the audio device. `memory` hands winsound the samples
# (SND_MEMORY), `file` the path (SND_FILENAME), `mci` the waveaudio MCI device
# on a short-lived thread, and `alias` lets Windows resolve the scheme itself
# (SND_ALIAS). Chosen by ear and kept as one constant because which route
# sounds best follows the machine's audio stack, not the app.
PLAYBACK_METHOD = "memory"
PLAYBACK_METHODS = ("alias", "file", "memory", "mci")

# winmm reads an SND_MEMORY buffer after the call returns, so the bytes must
# outlive it. One ping at a time is the norm; a few are kept in case two
# reminders fire together.
_MEMORY_BUFFERS = []
_MEMORY_BUFFERS_KEPT = 4
# The samples the memory route last handed over, keyed by (path, mtime): that
# route's one disk touch. One entry, so the cache cannot grow, and a replaced
# wav carries a new mtime and is read again.
_MEMORY_CACHE = None
# A ping that tried to play and played nothing is worth one log line per
# session: the card is the reminder and the ping is garnish, so a failure never
# reaches a dialog - but on a stripped Windows image (the Media folder wiped,
# the sound scheme gone) silence is otherwise undiagnosable from the shipped
# INFO log, where every route's own failure is a DEBUG line. Once per session
# keeps a daily reminder's card from filling the log.
_PLAY_FAILURE_LOGGED = False
_PLAY_FAILURE_LOCK = threading.Lock()


def _read_wav(path: str) -> bytes:
    """The wav's bytes; a seam so the cache is testable without a sound card."""
    with open(path, "rb") as handle:
        return handle.read()


def _wav_bytes(path: str) -> bytes:
    """The wav's samples, read once per (path, modification time)."""
    global _MEMORY_CACHE
    key = (path, os.path.getmtime(path))
    if _MEMORY_CACHE is not None and _MEMORY_CACHE[0] == key:
        return _MEMORY_CACHE[1]
    data = _read_wav(path)
    _MEMORY_CACHE = (key, data)
    return data


def _cached_wav_data(path: str) -> bytes | None:
    """The samples when the cache holds ``path`` at its current mtime.

    Used by the synchronous fast path: a cache hit means no disk read and no
    worker thread between the caller and winmm."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return None
    if _MEMORY_CACHE is not None and _MEMORY_CACHE[0] == key:
        return _MEMORY_CACHE[1]
    return None


def _winmm_play(data: bytes, flags: int) -> bool:
    """Hand a wav's samples to winmm (``SND_MEMORY``); True when accepted.

    A seam of its own so the memory route is testable without a sound card."""
    import ctypes

    play = ctypes.windll.winmm.PlaySoundA
    play.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint]
    play.restype = ctypes.c_bool
    return bool(play(data, None, flags))


@dataclass(frozen=True)
class _PcmFormat:
    """The WAVEFORMATEX fields of a PCM wav."""
    channels: int
    sample_rate: int
    avg_bytes_per_sec: int
    block_align: int
    bits_per_sample: int

    def key(self) -> tuple[int, int, int, int, int]:
        return (self.channels, self.sample_rate, self.avg_bytes_per_sec,
                self.block_align, self.bits_per_sample)


@dataclass(frozen=True)
class _PcmWav:
    """A parsed PCM wav: its device format and sample bytes."""
    format: _PcmFormat
    samples: bytes


def _parse_pcm_wav(data: bytes) -> _PcmWav | None:
    """Parse a PCM RIFF/WAVE buffer, or None when the fast path cannot use it.

    The persistent waveOut route needs the format and the sample bytes without
    a device opening per ping. Anything else - compressed wavs, truncated
    chunks, unusual layouts - returns None so the ping keeps its existing
    PlaySound fallback instead of guessing at a format."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    fmt = None
    samples = None
    offset = 12
    while offset + 8 <= len(data):
        chunk_id = data[offset:offset + 4]
        size = struct.unpack_from("<I", data, offset + 4)[0]
        start = offset + 8
        end = start + size
        if end > len(data):
            return None
        if chunk_id == b"fmt " and fmt is None:
            if size < 16:
                return None
            tag, channels, rate, avg, align, bits = struct.unpack_from(
                "<HHIIHH", data, start)
            if (tag != 1 or channels < 1 or rate < 1
                    or bits not in (8, 16, 24, 32)):
                return None
            expected_align = channels * (bits // 8)
            if align != expected_align or avg != rate * expected_align:
                return None
            fmt = _PcmFormat(channels, rate, avg, align, bits)
        elif chunk_id == b"data" and samples is None:
            samples = data[start:end]
        offset = end + (size & 1)
        if fmt is not None and samples is not None:
            break
    if fmt is None or not samples or len(samples) % fmt.block_align:
        return None
    return _PcmWav(fmt, samples)


class _CtypesWaveOut:
    """The winmm waveOut calls behind the persistent device.

    Kept as one backend so the device lifecycle can be tested with a fake
    without opening a real audio endpoint."""

    _WAVE_MAPPER = 0xFFFFFFFF

    def __init__(self):
        import ctypes

        from ctypes import wintypes

        self._ctypes = ctypes
        winmm = ctypes.WinDLL("winmm")

        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [
                ("wFormatTag", wintypes.WORD),
                ("nChannels", wintypes.WORD),
                ("nSamplesPerSec", wintypes.DWORD),
                ("nAvgBytesPerSec", wintypes.DWORD),
                ("nBlockAlign", wintypes.WORD),
                ("wBitsPerSample", wintypes.WORD),
                ("cbSize", wintypes.WORD),
            ]

        class WAVEHDR(ctypes.Structure):
            _fields_ = [
                ("lpData", ctypes.c_void_p),
                ("dwBufferLength", wintypes.DWORD),
                ("dwBytesRecorded", wintypes.DWORD),
                ("dwUser", ctypes.c_size_t),
                ("dwFlags", wintypes.DWORD),
                ("dwLoops", wintypes.DWORD),
                ("lpNext", ctypes.c_void_p),
                ("reserved", ctypes.c_size_t),
            ]

        self._WAVEFORMATEX = WAVEFORMATEX
        self._WAVEHDR = WAVEHDR

        open_fn = winmm.waveOutOpen
        open_fn.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.UINT,
                            ctypes.POINTER(WAVEFORMATEX), ctypes.c_size_t,
                            ctypes.c_size_t, wintypes.UINT]
        open_fn.restype = wintypes.UINT
        self._waveOutOpen = open_fn

        prepare_fn = winmm.waveOutPrepareHeader
        prepare_fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR),
                               wintypes.UINT]
        prepare_fn.restype = wintypes.UINT
        self._waveOutPrepareHeader = prepare_fn

        write_fn = winmm.waveOutWrite
        write_fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR),
                             wintypes.UINT]
        write_fn.restype = wintypes.UINT
        self._waveOutWrite = write_fn

        unprepare_fn = winmm.waveOutUnprepareHeader
        unprepare_fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR),
                                 wintypes.UINT]
        unprepare_fn.restype = wintypes.UINT
        self._waveOutUnprepareHeader = unprepare_fn

        reset_fn = winmm.waveOutReset
        reset_fn.argtypes = [ctypes.c_void_p]
        reset_fn.restype = wintypes.UINT
        self._waveOutReset = reset_fn

        close_fn = winmm.waveOutClose
        close_fn.argtypes = [ctypes.c_void_p]
        close_fn.restype = wintypes.UINT
        self._waveOutClose = close_fn

    def open(self, fmt: _PcmFormat) -> int:
        ctypes = self._ctypes
        wfx = self._WAVEFORMATEX()
        wfx.wFormatTag = 1
        wfx.nChannels = fmt.channels
        wfx.nSamplesPerSec = fmt.sample_rate
        wfx.nAvgBytesPerSec = fmt.avg_bytes_per_sec
        wfx.nBlockAlign = fmt.block_align
        wfx.wBitsPerSample = fmt.bits_per_sample
        wfx.cbSize = 0
        handle = ctypes.c_void_p()
        code = self._waveOutOpen(ctypes.byref(handle), self._WAVE_MAPPER,
                                 ctypes.byref(wfx), 0, 0, 0)
        if code != 0 or not handle.value:
            raise OSError(f"waveOutOpen failed with code {code}")
        return handle.value

    def write(self, handle: int, samples: bytes) -> tuple:
        ctypes = self._ctypes
        buf = ctypes.create_string_buffer(samples, len(samples))
        header = self._WAVEHDR()
        header.lpData = ctypes.cast(buf, ctypes.c_void_p)
        header.dwBufferLength = len(samples)
        raw_handle = ctypes.c_void_p(handle)
        code = self._waveOutPrepareHeader(
            raw_handle, ctypes.byref(header), ctypes.sizeof(self._WAVEHDR))
        if code != 0:
            raise OSError(f"waveOutPrepareHeader failed with code {code}")
        code = self._waveOutWrite(
            raw_handle, ctypes.byref(header), ctypes.sizeof(self._WAVEHDR))
        if code != 0:
            self._waveOutUnprepareHeader(
                raw_handle, ctypes.byref(header),
                ctypes.sizeof(self._WAVEHDR))
            raise OSError(f"waveOutWrite failed with code {code}")
        return buf, header

    def unprepare(self, handle: int, lease: tuple) -> bool:
        ctypes = self._ctypes
        _buf, header = lease
        code = self._waveOutUnprepareHeader(
            ctypes.c_void_p(handle), ctypes.byref(header),
            ctypes.sizeof(self._WAVEHDR))
        if code == 0:
            return True
        if code == 33:  # WAVERR_STILLPLAYING
            return False
        raise OSError(f"waveOutUnprepareHeader failed with code {code}")

    def reset(self, handle: int) -> None:
        code = self._waveOutReset(self._ctypes.c_void_p(handle))
        if code != 0:
            raise OSError(f"waveOutReset failed with code {code}")

    def close(self, handle: int) -> None:
        raw_handle = self._ctypes.c_void_p(handle)
        code = self._waveOutClose(raw_handle)
        if code != 0:
            raise OSError(f"waveOutClose failed with code {code}")


class _PersistentWaveOut:
    """One waveOut output handle kept open for low-latency reminder pings.

    Opening a waveOut device on Windows can take hundreds of milliseconds; a
    handle opened during app startup accepts ``waveOutWrite`` in about a
    millisecond. Opening happens on a daemon thread so startup never waits,
    and every failure falls back to the existing PlaySound routes instead of
    delaying or silencing the card. Playback and cleanup are serialized by
    one lock because several pings can arrive close together."""

    def __init__(self, backend_factory=None):
        self._lock = threading.Lock()
        self._backend_factory = backend_factory or _CtypesWaveOut
        self._backend = None
        self._handle = None
        self._format_key = None
        self._leases = []
        self._opening_key = None
        self._open_token = None

    def _get_backend(self):
        with self._lock:
            if self._backend is None:
                self._backend = self._backend_factory()
            return self._backend

    def warm(self, fmt: _PcmFormat):
        """Open the device for ``fmt`` in the background; returns that worker."""
        key = fmt.key()
        with self._lock:
            if self._handle is not None:
                return None
            if self._opening_key is not None or self._open_token is not None:
                return None
            token = object()
            self._opening_key = key
            self._open_token = token
        try:
            backend = self._get_backend()
        except Exception as exc:
            self._finish_open_failure(token, exc)
            return None

        def run() -> None:
            started = time.perf_counter()
            try:
                handle = backend.open(fmt)
            except Exception as exc:
                self._finish_open_failure(token, exc)
                return
            discard = False
            with self._lock:
                if self._open_token is not token or self._opening_key != key:
                    discard = True
                else:
                    self._handle = handle
                    self._format_key = key
                    self._leases = []
                    self._opening_key = None
                    self._open_token = None
                    elapsed = (time.perf_counter() - started) * 1000.0
                    logger.info("Persistent waveOut device opened in %.1f ms",
                                elapsed)
            if discard:
                try:
                    backend.close(handle)
                except Exception as exc:
                    logger.debug("Discarded waveOut handle: %s", exc)

        worker = threading.Thread(target=run, name="reminder-waveout-open",
                                  daemon=True)
        worker.start()
        return worker

    def _finish_open_failure(self, token, exc: Exception) -> None:
        with self._lock:
            if self._open_token is token:
                self._open_token = None
                self._opening_key = None
        logger.debug("Persistent waveOut open failed: %s", exc)

    def _disable_locked(self) -> None:
        handle = self._handle
        backend = self._backend
        leases = self._leases
        self._handle = None
        self._format_key = None
        self._leases = []
        if handle is None or backend is None:
            return
        try:
            backend.reset(handle)
        except Exception as exc:
            logger.debug("waveOut reset during cleanup failed: %s", exc)
        for lease in leases:
            try:
                backend.unprepare(handle, lease)
            except Exception as exc:
                logger.debug("waveOut unprepare during cleanup failed: %s", exc)
        try:
            backend.close(handle)
        except Exception as exc:
            logger.debug("waveOut close failed: %s", exc)

    def _retire_leases_locked(self, backend, handle: int) -> None:
        if not self._leases:
            return
        still_playing = []
        for lease in self._leases:
            if not backend.unprepare(handle, lease):
                still_playing.append(lease)
        if still_playing:
            backend.reset(handle)
            for lease in still_playing:
                if not backend.unprepare(handle, lease):
                    raise OSError("waveOut buffer still queued after reset")
        self._leases = []

    def play(self, parsed: _PcmWav) -> bool:
        """Write ``parsed`` to the persistent device when it is ready.

        False means the persistent route could not take this ping (not yet
        open, another wav format, or a device failure); the caller then uses
        the existing PlaySound fallback chain."""
        key = parsed.format.key()
        retry_open = False
        with self._lock:
            if self._handle is None or self._format_key != key:
                retry_open = (self._handle is None
                              and self._opening_key is None
                              and self._open_token is None)
            else:
                handle = self._handle
                backend = self._backend
                try:
                    self._retire_leases_locked(backend, handle)
                    lease = backend.write(handle, parsed.samples)
                except Exception as exc:
                    logger.debug("Persistent waveOut playback fell back: %s", exc)
                    self._disable_locked()
                    retry_open = True
                else:
                    self._leases.append(lease)
                    return True
        if retry_open:
            self.warm(parsed.format)
        return False

    def close(self) -> None:
        with self._lock:
            self._open_token = None
            self._opening_key = None
            self._disable_locked()


_WAVEOUT_DEVICE = _PersistentWaveOut()


def _waveout_play(data: bytes) -> bool:
    """Try the persistent waveOut route for one wav; False asks for fallback."""
    parsed = _parse_pcm_wav(data)
    if parsed is None:
        return False
    try:
        if _WAVEOUT_DEVICE.play(parsed):
            logger.debug(
                "Reminder sound played through the persistent waveOut device")
            return True
    except Exception as exc:
        logger.debug("Persistent waveOut route failed: %s", exc)
    return False


class ReminderSoundProbe:
    """The registry reads behind the alias choice, as one seam.

    ``scheme_exists()`` answers whether Windows installed the reminder event
    at all - False only for a missing key, any other failure raises so the rule
    can tell a missing scheme from an unreadable registry;
    ``current_assignment()`` answers what the user assigned to it (None when
    unset). Tests fake this class instead of pointing at the host's sound
    scheme."""

    def scheme_exists(self) -> bool:
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, SCHEME_PATH))
        except FileNotFoundError:
            return False
        return True

    def current_assignment(self):
        """.Current's default value - the wav path the event plays - or None
        when the assignment is unset or unreadable (an unreadable assignment
        mutes for the same reason a missing one does)."""
        try:
            value = winreg.QueryValue(winreg.HKEY_CURRENT_USER,
                                      SCHEME_PATH + "\\" + CURRENT_SUBKEY)
        except OSError:
            return None
        return value if isinstance(value, str) else None


class ReminderSoundPlayer:
    """The one place a reminder sound reaches the audio device.

    One method per playback route (``PLAYBACK_METHODS``), each raising on
    failure so the caller can walk the fallback chain. Tests replace
    ``default_player`` wholesale."""

    def play_alias(self, alias: str) -> None:
        winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC
                           | winsound.SND_NODEFAULT)

    def play_wav(self, path: str) -> None:
        winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC
                           | winsound.SND_NODEFAULT)

    def play_memory(self, path: str) -> None:
        """Play the samples through the persistent waveOut handle first.

        That handle is already open, so writing the samples starts playback
        within a frame. If it is not ready yet, cannot represent this wav, or
        fails, the samples go through winmm's ``SND_MEMORY`` PlaySound route.
        Through ctypes, not winsound: winsound refuses ``SND_MEMORY |
        SND_ASYNC`` outright ("Cannot play asynchronously from memory"), and
        async playback is the whole point - the card never waits on audio."""
        data = _wav_bytes(path)
        if _waveout_play(data):
            return
        _MEMORY_BUFFERS.append(data)
        del _MEMORY_BUFFERS[:-_MEMORY_BUFFERS_KEPT]
        flags = winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT
        if not _winmm_play(data, flags):
            raise OSError("winmm refused the wav buffer")

    def play_mci(self, path: str) -> None:
        """Drive the waveaudio MCI device (blocking; always played off-thread).

        ``play ... wait`` is the only form whose completion winmm reports, and
        the device has to be closed to free it - which is why the caller runs
        this on a worker thread instead of the UI thread."""
        import ctypes

        winmm = ctypes.WinDLL("winmm")
        alias = "shamsitray%d" % (time.monotonic_ns() % 1000000000)

        def send(command: str) -> None:
            code = winmm.mciSendStringW(command, None, 0, None)
            if code:
                raise OSError("MCI %r failed with code %d" % (command, code))

        try:
            send('open "%s" type waveaudio alias %s' % (path, alias))
            send("play %s wait" % alias)
        finally:
            winmm.mciSendStringW("close %s" % alias, None, 0, None)


# The one probe and the one player every ping reads through; tests swap them.
default_probe = ReminderSoundProbe()
default_player = ReminderSoundPlayer()


def _stock_wav_path() -> str:
    """``%SystemRoot%\\media\\Windows Notify Calendar.wav`` as a real path."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, "media", STOCK_WAV_NAME)


def _assignment_is_muted(probe: ReminderSoundProbe) -> bool:
    """True when the user assigned the reminder event no sound at all.

    A scheme that is missing outright is not a mute (there is nothing to honour
    and the stock sound takes over); a scheme that refuses to answer is one,
    because the assignment is unknowable and playing over it would be wrong."""
    try:
        if not probe.scheme_exists():
            return False
    except OSError:
        return True
    assignment = probe.current_assignment()
    return assignment is None or assignment.strip().lower() in MUTED_ASSIGNMENTS


def reminder_alias(probe: ReminderSoundProbe) -> str | None:
    """The SND_ALIAS name for the reminder ping, or None for silence.

    The user's own assignment wins: a scheme whose .Current names nothing
    ((None) or empty) is a muted reminder and stays silent even though the
    fallback exists - falling back there would un-mute what the user muted. A
    system without the scheme at all falls back to the generic notification
    alias instead. A registry that refuses to answer about the scheme (a read
    failing with anything but missing) mutes too: the assignment is unknowable,
    and playing over it would be wrong."""
    try:
        exists = probe.scheme_exists()
    except OSError:
        return None
    if not exists:
        return FALLBACK_ALIAS
    assignment = probe.current_assignment()
    if assignment is None or assignment.strip().lower() in MUTED_ASSIGNMENTS:
        return None
    return REMINDER_ALIAS


def reminder_wav(probe: ReminderSoundProbe) -> str | None:
    """The wav the reminder event is assigned to, ``%vars%`` expanded.

    None when the assignment is missing, muted or unreadable - the caller tells
    a mute from an unknown scheme with ``_assignment_is_muted``."""
    try:
        if not probe.scheme_exists():
            return None
    except OSError:
        return None
    assignment = probe.current_assignment()
    if assignment is None or assignment.strip().lower() in MUTED_ASSIGNMENTS:
        return None
    # Scheme values may carry %SystemRoot% rather than a literal path.
    return os.path.expandvars(assignment).strip() or None


def reminder_plan(probe: ReminderSoundProbe = None, method: str = None,
                  exists=None) -> tuple[str, str, str]:
    """``(kind, target, method)`` for one ping: what to hand the player.

    ``kind`` is ``file`` (``target`` is a wav path), ``alias`` (``target`` is an
    event name) or ``silent``. The chain, in order: the user's own assignment,
    the stock wav when that assignment is missing or its file is gone, then the
    alias for the reminder event, then the generic event (the last step lives
    in ``_play_alias``, where a refused alias is visible).

    ``exists`` and ``method`` are injectable so tests can pin each step without
    a sound card or a real Media folder."""
    probe = probe or default_probe
    method = method or PLAYBACK_METHOD
    exists = exists or os.path.isfile
    if _assignment_is_muted(probe):
        return "silent", "", ""
    if method == "alias":
        alias = reminder_alias(probe)
        return ("alias", alias, "alias") if alias else ("silent", "", "")
    wav = reminder_wav(probe)
    if not wav or not exists(wav):
        wav = _stock_wav_path()
    if exists(wav):
        return "file", wav, method
    alias = reminder_alias(probe)
    return ("alias", alias, "alias") if alias else ("silent", "", "")


def _play_alias(player: ReminderSoundPlayer, alias: str) -> None:
    """Play an event through winsound, stepping to the generic event if refused.

    An event name Windows does not know (a stripped scheme) makes SND_ALIAS
    fail rather than sound; the generic notification event is the last resort
    the brief allows, and only when it is not already the one being played."""
    try:
        player.play_alias(alias)
    except (RuntimeError, OSError):
        if alias == FALLBACK_ALIAS:
            raise
        player.play_alias(FALLBACK_ALIAS)


def _play_alias_step(player: ReminderSoundPlayer,
                     probe: ReminderSoundProbe) -> bool:
    """The alias step of the wav fallbacks: the reminder event, then the
    generic one (``_play_alias`` steps there itself).

    Answers whether it asked for a play at all: nothing when the assignment
    reads muted now, which the plan already refused, so it only covers a scheme
    that changed mid-ping."""
    alias = reminder_alias(probe)
    if alias is None:
        return False
    _play_alias(player, alias)
    return True


def _play_memory(player: ReminderSoundPlayer, path: str,
                 probe: ReminderSoundProbe) -> bool:
    """The memory route with its own fallbacks.

    The default route, because by ear the samples sound clearly closer to the
    file than the alias does - but the read can fail (a locked or vanished
    wav) and winmm can refuse the buffer, so the same wav goes over by the
    file route next, then the event alias, then the generic alias: a refused
    ping degrades, it does not go silent. Answers whether anything was played."""
    try:
        player.play_memory(path)
        return True
    except (RuntimeError, OSError) as exc:
        logger.debug(f"Reminder sound (memory) fell back: {exc}")
        last_error = exc
    try:
        player.play_wav(path)
        return True
    except (RuntimeError, OSError) as exc:
        logger.debug(f"Reminder sound (file) fell back: {exc}")
        last_error = exc
    if _play_alias_step(player, probe):
        return True
    raise last_error


def _warn_unplayed_ping(kind: str, target: str, route: str, error) -> None:
    """The one WARNING a session spends on a ping that played nothing.

    ``error`` is the last refusal the chain saw; a mid-ping mute that follows
    refused routes reports the last refused route's error. The line names the
    plan and that last refusal, so a user reporting a silent reminder on a
    trimmed Windows image has the reason in the log instead of a card that
    merely made no noise."""
    global _PLAY_FAILURE_LOGGED
    with _PLAY_FAILURE_LOCK:
        if _PLAY_FAILURE_LOGGED:
            return
        _PLAY_FAILURE_LOGGED = True
    where = f"{kind} route"
    if target:
        where += f", {target}"
    detail = f"; last error: {error}" if error is not None else ""
    logger.warning(
        f"Reminder sound could not be played ({where}{detail}). "
        f"The card still shows; the ping stays silent. Reported once per session.")


def prewarm_reminder_sound(probe: ReminderSoundProbe = None,
                           method: str = None, exists=None) -> None:
    """Warm the ping's plan, samples and persistent waveOut handle.

    The plan resolves the event's registry assignment and wav path, and the
    file route reads those samples into the memory cache once. The default
    memory route also opens its waveOut handle here on a daemon thread, so by
    the time the first reminder needs it writing samples costs milliseconds
    instead of the device-open cost. A failure is debug-only: the ping still
    owns its normal worker and PlaySound fallbacks."""
    if not sys.platform == 'win32':
        return
    probe = probe or default_probe
    try:
        kind, target, route = reminder_plan(probe, method, exists)
        if kind == "file":
            data = _wav_bytes(target)
            if route == "memory":
                parsed = _parse_pcm_wav(data)
                if parsed is not None:
                    _WAVEOUT_DEVICE.warm(parsed.format)
    except Exception as exc:
        logger.debug(f"Reminder sound prewarm skipped: {exc}")


def _play_plan(kind: str, target: str, route: str,
               probe: ReminderSoundProbe, player: ReminderSoundPlayer,
               started: float | None = None) -> None:
    """Carry out one resolved plan, honoring the fallbacks of its route.

    Any failure is swallowed at the debug level and a ping that attempted
    playback without managing any spends the session's one WARNING."""
    if kind == "silent":
        return
    if started is not None:
        logger.debug("Reminder sound dispatch: kind=%s route=%s at +%.1f ms",
                     kind, route, (time.perf_counter() - started) * 1000.0)
    played = False
    failure = None
    try:
        if kind == "alias":
            _play_alias(player, target)
            played = True
        elif route == "mci":
            # MCI hands winmm a path and lets the device open the file, so
            # it would bypass the one read every other route goes through.
            _wav_bytes(target)
            player.play_mci(target)
            played = True
        elif route == "memory":
            played = _play_memory(player, target, probe)
        else:
            player.play_wav(target)
            played = True
    except Exception as e:
        logger.debug(f"Reminder sound skipped: {e}")
        failure = e
    if not played:
        _warn_unplayed_ping(kind, target, route, failure)


def play_reminder_sound(probe: ReminderSoundProbe = None,
                        player: ReminderSoundPlayer = None,
                        method: str = None, exists=None):
    """One ping, honoring the user's assignment and the chosen playback route.

    The default memory route plays directly on the caller's thread once its
    samples are cached (``prewarm_reminder_sound``): with no worker thread
    between the caller and winmm the sound starts in the same frame as the
    card. Every other case - a cold cache, another route, or a plan that is
    not a cached memory file - runs on one short-lived daemon worker, so a
    slow registry read or wav read can never stall the GUI thread. The
    winsound routes are SND_ASYNC and the MCI route blocks only its own
    worker. A muted event plays nothing at all. Any failure is a debug line,
    and a ping that attempted playback without managing any is one WARNING a
    session: the card is the reminder, the ping is garnish.
    Returns the worker thread (None when played synchronously or off
    Windows)."""
    if not sys.platform == 'win32':
        return None
    started = time.perf_counter()
    probe = probe or default_probe
    player = player or default_player
    if (method or PLAYBACK_METHOD) == "memory" and _MEMORY_CACHE is not None:
        try:
            kind, target, route = reminder_plan(probe, method, exists)
        except Exception as e:
            logger.debug(f"Reminder sound skipped: {e}")
            _warn_unplayed_ping("unknown", "", "", e)
            return None
        if kind == "silent":
            return None
        if (kind == "file" and route == "memory"
                and _cached_wav_data(target) is not None):
            _play_plan(kind, target, route, probe, player, started)
            return None

    def run() -> None:
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("Reminder sound worker entered at +%.1f ms",
                         (time.perf_counter() - started) * 1000.0)
        try:
            kind, target, route = reminder_plan(probe, method, exists)
        except Exception as e:
            logger.debug(f"Reminder sound skipped: {e}")
            _warn_unplayed_ping("unknown", "", "", e)
            return
        _play_plan(kind, target, route, probe, player, started)

    worker = threading.Thread(target=run, name="reminder-sound", daemon=True)
    worker.start()
    return worker
