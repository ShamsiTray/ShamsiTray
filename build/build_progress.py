"""The release scripts' console feedback: one bar, one streamed build tool.

Both release steps (build/package_portable.py, build/build_installer.py)
run long, quiet work - a PyInstaller freeze, an ISCC compile, a ten
thousand file copy - that used to print nothing until it finished, which
reads as a hang. This module owns the two halves of the answer:

- ``Progress``: a weighted, phase-based bar on stderr. Weights let a fast
  gate and a slow compile share one 0-100 scale, so the number moves at a
  believable pace instead of parking at 40% for two minutes. A phase may
  report a real fraction (a file or entry count) or just ``pulse`` while a
  subprocess prints - the spinner says "alive" without inventing a
  percentage it does not have. A non-interactive stream (CI, a redirected
  log) gets one plain line per phase instead of carriage-return animation,
  and ``log`` writes a sentence above an in-place bar without breaking it.
- ``run_streaming``: run a build tool with its output folded into a bounded
  tail, feeding the bar one pulse per line. The tail is what a failure
  report quotes; the whole output would bury it.

The module is stdlib-only and Qt-free: a release step must never need the
app's runtime, and the packager is imported by tests that must not start a
QApplication.
"""
import shutil
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence, TextIO, Tuple

BAR_WIDTH = 28
SPINNER = "|/-\\"
TAIL_LINES = 40
DETAIL_MAX_CHARS = 52


def _terminal_columns() -> int:
    """One usable terminal width; 80 when the stream is not a real console."""
    try:
        return shutil.get_terminal_size((100, 24)).columns
    except OSError:
        return 100


class Progress:
    """A weighted phase bar on one stream (stderr by default).

    Phases are declared up front as ``(name, weight)`` pairs and started BY
    NAME, so an optional phase (a skipped updater build) can be left out
    without shifting the rest. Starting a name before its declared
    predecessor, or a name that was never declared, raises: a release script
    must not silently render somebody else's phase.
    """

    def __init__(self, phases: Sequence[Tuple[str, float]],
                 stream: Optional[TextIO] = None) -> None:
        if not phases:
            raise ValueError("Progress needs at least one phase")
        self._names = [name for name, _weight in phases]
        if len(set(self._names)) != len(self._names):
            raise ValueError("progress phase names must be unique")
        self._weights = [float(weight) for _name, weight in phases]
        self._total_weight = sum(self._weights) or 1.0
        self._stream: TextIO = stream if stream is not None else sys.stderr
        self._interactive = bool(
            getattr(self._stream, "isatty", lambda: False)())
        self._lock = threading.Lock()
        self._current = -1
        self._sub = 0.0
        self._pulses = 0
        self._detail = ""
        self._line_len = 0
        self._dirty = False

    @property
    def interactive(self) -> bool:
        return self._interactive

    def start(self, name: str) -> None:
        """Enter a declared phase; phases start in declaration order."""
        with self._lock:
            if name not in self._names:
                raise ValueError(f"undeclared progress phase {name!r}")
            index = self._names.index(name)
            if index <= self._current:
                raise ValueError(
                    f"progress phase {name!r} started out of order")
            self._current = index
            self._sub = 0.0
            self._pulses = 0
            self._detail = ""
            if not self._interactive:
                self._stream.write(
                    f"[{index + 1}/{len(self._names)}] {name}\n")
                self._stream.flush()

    def fraction(self, done: float, total: float,
                 detail: Optional[str] = None) -> None:
        """Report real progress inside the current phase."""
        with self._lock:
            if self._current < 0:
                return
            self._sub = (1.0 if total <= 0
                         else min(1.0, max(0.0, float(done) / float(total))))
            if detail is not None:
                self._detail = detail[:DETAIL_MAX_CHARS]
            self._draw()

    def pulse(self, detail: Optional[str] = None) -> None:
        """Keep the bar alive while a subprocess reports no percentage."""
        with self._lock:
            if self._current < 0 or not self._interactive:
                return
            self._pulses += 1
            if detail:
                self._detail = detail[:DETAIL_MAX_CHARS]
            self._draw()

    def complete(self, detail: Optional[str] = None) -> None:
        """Close the current phase: its declared weight is behind us."""
        with self._lock:
            if self._current < 0:
                return
            self._sub = 1.0
            if detail is not None:
                self._detail = detail[:DETAIL_MAX_CHARS]
            if self._interactive:
                self._draw()
                self._stream.write("\n")
                self._stream.flush()
                self._line_len = 0
                self._dirty = False

    def log(self, message: str) -> None:
        """Write a sentence above the bar; an in-place bar is redrawn."""
        with self._lock:
            if self._dirty:
                self._stream.write("\r" + " " * self._line_len + "\r")
            self._stream.write(message + "\n")
            if self._dirty:
                self._draw()
            self._stream.flush()

    def close(self) -> None:
        """Leave the stream clean: a half-drawn bar gets its newline."""
        with self._lock:
            if self._dirty:
                self._stream.write("\n")
                self._stream.flush()
                self._line_len = 0
                self._dirty = False

    def _percent(self) -> int:
        done_weight = sum(self._weights[:self._current])
        current_weight = self._weights[self._current] * self._sub
        return int(round(100.0 * (done_weight + current_weight)
                         / self._total_weight))

    def _draw(self) -> None:
        if self._current < 0 or not self._interactive:
            return
        percent = self._percent()
        filled = int(round(BAR_WIDTH * percent / 100.0))
        line = (f"[{'#' * filled}{'-' * (BAR_WIDTH - filled)}] "
                f"{percent:3d}%  {self._names[self._current]}")
        if self._pulses:
            line += f"  {SPINNER[self._pulses % len(SPINNER)]}"
        if self._detail:
            line += f" {self._detail}"
        line = line[:_terminal_columns() - 1]
        padding = " " * max(0, self._line_len - len(line))
        self._stream.write("\r" + line + padding)
        self._stream.flush()
        self._line_len = len(line)
        self._dirty = True


@dataclass
class CommandResult:
    """What a streamed build tool left behind: its exit code and its tail."""

    returncode: int
    tail: str = ""
    timed_out: bool = False


def run_streaming(cmd: Sequence[str], *, cwd: Optional[Path] = None,
                  timeout: float = 900,
                  progress: Optional[Progress] = None) -> CommandResult:
    """Run a build tool, folding its output into a bounded tail.

    Output is merged (stdout + stderr) because both PyInstaller and ISCC
    report errors on either stream. Reading happens on a daemon thread so the
    timeout in this frame still means something: a hung tool is killed, and
    the caller gets ``timed_out`` instead of a traceback from inside a pipe.
    """
    process = subprocess.Popen(
        [str(part) for part in cmd],
        cwd=None if cwd is None else str(cwd),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", bufsize=1)
    tail: deque = deque(maxlen=TAIL_LINES)

    def pump() -> None:
        if process.stdout is None:      # pragma: no cover - PIPE is set above
            return
        for line in process.stdout:
            text = line.strip()
            if not text:
                continue
            tail.append(text)
            if progress is not None:
                progress.pulse(text)

    reader = threading.Thread(target=pump, name="build-output", daemon=True)
    reader.start()
    timed_out = False
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        process.kill()
        process.wait()
    reader.join(timeout=5)
    if process.stdout is not None:
        process.stdout.close()
    returncode = process.returncode
    return CommandResult(
        returncode=-1 if returncode is None else returncode,
        tail="\n".join(tail), timed_out=timed_out)
