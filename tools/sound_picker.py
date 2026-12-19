r"""Play candidate Windows notification sounds so a human can pick one.

Standalone on purpose: this script is never imported by the app and depends on
nothing in ``src/``. It lists the notification aliases Windows resolves through
the active sound scheme, plus the stock "notify" wavs in ``C:\Windows\Media``,
and plays whichever number you type - by ear, one at a time - so the choice is
made by listening rather than by filename.

Usage:
    python tools/sound_picker.py                       # interactive, async, alias
    python tools/sound_picker.py --list                # the numbered list, no prompt
    python tools/sound_picker.py --play 3              # play entry 3 (blocks until done)
    python tools/sound_picker.py --play 3 --method mci # same wav, another play path

Why ``--method``: the same wav does not sound the same through every Windows
playback path. ``alias`` hands the scheme entry to ``winmm`` (the app used to do
this), ``file`` and ``memory`` hand it samples (``SND_FILENAME`` / ``SND_MEMORY``),
``mci`` drives the waveaudio MCI device, and ``qt`` uses QtMultimedia's
``QSoundEffect``. Auditioning one wav through all five is how the app's playback
method was chosen by ear.

An alias entry plays through ``SND_ALIAS`` exactly as the app did (so a muted or
reassigned event sounds the way it will in the app); a wav entry plays the file
itself. Enter an empty line (or EOF / Ctrl-C) to quit.
"""
import argparse
import pathlib
import sys
import time

# The aliases worth auditioning for a desktop reminder ping.
ALIASES = (
    "Notification.Default",
    "Notification.IM",
    "Notification.Reminder",
    "Notification.Mail",
    "Notification.SMS",
    "Notification.Looping.Alarm",
    "SystemNotification",
    "SystemAsterisk",
    "SystemExclamation",
)

MEDIA_DIR = pathlib.Path(r"C:\Windows\Media")
WAV_PREFIXES = ("windows notify", "notification")
SCHEME_KEY = r"AppEvents\Schemes\Apps\.Default"

# The playback paths ``--method`` offers. Only ``mci`` needs the sound length;
# the rest either block (``--play``) or let winmm own the buffer (the loop).
METHODS = ("alias", "file", "memory", "mci", "qt")

# SND_MEMORY hands winmm a pointer into the bytes object, and winmm returns
# before the sound ends in async mode: the buffer must outlive the call, so
# the last one stays referenced here instead of being collected mid-playback.
_ASYNC_MEMORY_BUFFER = []

# The qt method needs a live QApplication for as long as the picker runs.
_APPLICATIONS = []


def _assigned_wav(alias: str) -> str:
    """The wav path the active scheme assigns to ``alias`` ('' when unset)."""
    try:
        import winreg
    except ImportError:  # not Windows: the alias entries cannot resolve
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            SCHEME_KEY + "\\" + alias + "\\.Current") as key:
            value = winreg.QueryValueEx(key, "")[0]
    except OSError:
        return ""
    if not isinstance(value, str):
        return ""
    # Scheme values may carry %SystemRoot% rather than a literal path.
    return winreg.ExpandEnvironmentStrings(value) if value else ""


def _wav_files() -> list[pathlib.Path]:
    if not MEDIA_DIR.is_dir():
        return []
    return sorted(
        path for path in MEDIA_DIR.iterdir()
        if path.suffix.lower() == ".wav"
        and path.name.lower().startswith(WAV_PREFIXES)
    )


def candidates() -> list[tuple[str, str, str]]:
    """``(kind, name, detail)`` for every entry the picker offers, in order."""
    entries = []
    for alias in ALIASES:
        wav = _assigned_wav(alias)
        detail = pathlib.Path(wav).name if wav else "(unassigned)"
        entries.append(("alias", alias, detail))
    for path in _wav_files():
        entries.append(("wav", path.stem, str(path)))
    return entries


def _entry_wav(entry) -> str:
    """The wav file this entry plays, '' when there is none to play."""
    kind, _name, detail = entry
    return _assigned_wav(entry[1]) if kind == "alias" else detail


def _wav_format(path) -> str:
    """Sample rate, channels, bit depth and duration of a wav, or why not."""
    import wave

    try:
        with wave.open(str(path)) as handle:
            rate = handle.getframerate()
            frames = handle.getnframes()
            channels = handle.getnchannels()
            bits = handle.getsampwidth() * 8
    except (OSError, EOFError, wave.Error) as exc:
        return "unreadable wav (%s)" % exc
    duration = frames / rate if rate else 0.0
    return "%d Hz, %d ch, %d-bit, %.2f s" % (rate, channels, bits, duration)


def _async_flags(base: int, wait: bool) -> int:
    import winsound

    return base | winsound.SND_NODEFAULT | (0 if wait else winsound.SND_ASYNC)


def _play_alias(alias: str, wait: bool) -> None:
    import winsound

    winsound.PlaySound(alias, _async_flags(winsound.SND_ALIAS, wait))


def _play_file(path: str, wait: bool) -> None:
    import winsound

    winsound.PlaySound(str(path), _async_flags(winsound.SND_FILENAME, wait))


def _play_memory(path: str, wait: bool) -> None:
    """Hand the samples themselves to winmm (``SND_MEMORY``).

    Through ``ctypes`` rather than ``winsound``: winsound refuses
    ``SND_MEMORY | SND_ASYNC`` outright ("Cannot play asynchronously from
    memory"), and auditioning this path means hearing the samples played by
    the device instead of the scheme's alias. Async playback returns at once
    while winmm still reads the buffer, so the bytes outlive the call here.
    """
    import ctypes
    import winsound

    data = pathlib.Path(path).read_bytes()
    flags = (winsound.SND_MEMORY | winsound.SND_NODEFAULT
             | (0 if wait else winsound.SND_ASYNC))
    if not wait:
        _ASYNC_MEMORY_BUFFER[:] = [data]
    play = ctypes.windll.winmm.PlaySoundA
    play.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint]
    play.restype = ctypes.c_bool
    if not play(data, None, flags):
        raise OSError("winmm refused the wav buffer (SND_MEMORY)")


def _play_mci(path: str, wait: bool) -> None:
    """Drive the waveaudio MCI device directly.

    ``play ... wait`` is the only form whose progress winmm reports, and the
    device must be closed to free it - so this method always blocks for the
    sound's length, async request or not.
    """
    import ctypes

    winmm = ctypes.WinDLL("winmm")
    alias = "soundpicker%d" % (int(time.time() * 1000) % 1000000)

    def send(command: str) -> None:
        code = winmm.mciSendStringW(command, None, 0, None)
        if code:
            raise OSError("MCI %r failed with code %d" % (command, code))

    try:
        send('open "%s" type waveaudio alias %s' % (path, alias))
        send("play %s wait" % alias)
    finally:
        try:
            winmm.mciSendStringW("close %s" % alias, None, 0, None)
        except OSError:
            pass


def _play_qt(path: str, wait: bool) -> bool:
    """Play through QSoundEffect; False when QtMultimedia is not installed."""
    try:
        from PySide6.QtCore import QEventLoop, QTimer, QUrl
        from PySide6.QtMultimedia import QSoundEffect
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        print("  QtMultimedia is not available here (%s) - install "
              "PySide6-Addons to audition the qt method." % exc)
        return False

    application = QApplication.instance()
    if application is None:
        # A QApplication outlives the call: dropping the only reference would
        # tear Qt down while the effect is still alive.
        application = QApplication([])
        _APPLICATIONS.append(application)
    effect = QSoundEffect()
    effect.setSource(QUrl.fromLocalFile(str(path)))
    started = {"value": False}
    loop = QEventLoop()

    def on_playing() -> None:
        if effect.isPlaying():
            started["value"] = True
        elif started["value"]:
            loop.quit()

    effect.playingChanged.connect(on_playing)
    # A guard, so a missing audio device cannot hang the picker forever.
    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(loop.quit)
    guard.start(30000)
    effect.setLoops(1)
    effect.play()
    loop.exec()
    guard.stop()
    effect.stop()
    return started["value"]


def _play(entry, method: str = "alias", wait: bool = False) -> None:
    """Play one entry through ``method``; ``wait`` blocks for the sound."""
    kind, name, detail = entry
    if method == "alias":
        _play_alias(name if kind == "alias" else pathlib.Path(detail).stem, wait)
        return
    wav = _entry_wav(entry)
    if not wav:
        print("  '%s' has no wav assigned - only --method alias can play it."
              % name)
        return
    if method == "file":
        _play_file(wav, wait)
    elif method == "memory":
        _play_memory(wav, wait)
    elif method == "mci":
        _play_mci(wav, wait)
    elif method == "qt":
        _play_qt(wav, wait)


def print_list(entries) -> None:
    """One line per entry: number, name, the wav it plays, that wav's format."""
    for index, entry in enumerate(entries, start=1):
        wav = _entry_wav(entry)
        if not wav:
            print("%3d. %-34s (no wav assigned)" % (index, entry[1]))
            continue
        print("%3d. %-34s %s  %s"
              % (index, entry[1], wav, _wav_format(wav)))


def main(argv=None) -> int:
    if sys.platform != "win32":
        print("This picker plays Windows sounds; run it on Windows.")
        return 2

    parser = argparse.ArgumentParser(
        description="Audition Windows notification sounds by ear.",
        epilog="methods: alias = SND_ALIAS (scheme entry), file = SND_FILENAME, "
               "memory = SND_MEMORY, mci = the waveaudio MCI device (always "
               "blocks), qt = QtMultimedia QSoundEffect.")
    parser.add_argument("--list", action="store_true",
                        help="print the numbered list and exit")
    parser.add_argument("--play", type=int, metavar="N",
                        help="play entry N once and exit (blocks until done)")
    parser.add_argument("--method", choices=METHODS, default="alias",
                        help="how to hand the same wav to Windows (default alias)")
    args = parser.parse_args(argv)

    entries = candidates()
    print_list(entries)

    if args.list:
        return 0
    if args.play is not None:
        if not 1 <= args.play <= len(entries):
            print("No such entry:", args.play)
            return 2
        entry = entries[args.play - 1]
        wav = _entry_wav(entry)
        print("playing %d (%s) via %s: %s"
              % (args.play, entry[1], args.method, wav or "(no wav)"))
        _play(entry, method=args.method, wait=True)
        return 0

    print("\nType a number and press Enter to play it; empty line quits.")
    print("Method: %s (change with --method)." % args.method)
    while True:
        try:
            answer = input("sound> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not answer:
            return 0
        if not answer.isdigit() or not 1 <= int(answer) <= len(entries):
            print("  pick 1..%d" % len(entries))
            continue
        entry = entries[int(answer) - 1]
        print("  playing %d: %s (%s)" % (int(answer), entry[1], args.method))
        _play(entry, method=args.method)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
