"""The release scripts' console progress and streamed subprocess.

The bar is the release steps' only feedback during a two-minute freeze, so
its two contracts are pinned here: phases start in the order they were
declared (a mis-ordered build script must fail loudly, not render another
step's name), and a redirected stream gets plain lines instead of
carriage-return animation (CI logs are not a terminal).
"""
import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "build"))
import build_progress as bp  # noqa: E402


class FakeTerminal(io.StringIO):
    """A stream the bar treats as a console."""

    def isatty(self) -> bool:
        return True


def test_a_redirected_stream_gets_one_plain_line_per_phase():
    stream = io.StringIO()
    bar = bp.Progress((("gate", 1), ("build", 3)), stream=stream)

    bar.start("gate")
    bar.fraction(1, 2)
    bar.complete()
    bar.start("build")
    bar.complete()
    bar.close()

    assert stream.getvalue().splitlines() == ["[1/2] gate", "[2/2] build"]


def test_an_interactive_bar_reports_the_weighted_fraction_in_place():
    stream = FakeTerminal()
    bar = bp.Progress((("gate", 1), ("build", 3)), stream=stream)

    bar.start("gate")
    bar.fraction(1, 2)
    assert " 12%" in stream.getvalue()

    bar.complete()
    bar.start("build")
    bar.fraction(1, 2)
    assert " 62%" in stream.getvalue()

    bar.complete()
    assert "100%" in stream.getvalue()


def test_an_optional_phase_may_be_skipped_by_name():
    """The packager skips the updater build when --updater-exe is passed."""
    stream = io.StringIO()
    bar = bp.Progress((("a", 1), ("b", 1), ("c", 1)), stream=stream)

    bar.start("a")
    bar.complete()
    bar.start("c")
    bar.complete()

    assert stream.getvalue().splitlines() == ["[1/3] a", "[3/3] c"]


def test_an_undeclared_or_out_of_order_phase_is_refused():
    bar = bp.Progress((("a", 1), ("b", 1)), stream=io.StringIO())
    bar.start("b")

    with pytest.raises(ValueError, match="out of order"):
        bar.start("a")
    with pytest.raises(ValueError, match="undeclared"):
        bp.Progress((("a", 1),), stream=io.StringIO()).start("nope")


def test_a_log_line_lands_above_the_bar_and_keeps_it():
    stream = FakeTerminal()
    bar = bp.Progress((("a", 1),), stream=stream)
    bar.start("a")
    bar.fraction(1, 2)

    bar.log("freeze          : D:/out/ShamsiTray")

    assert "freeze          : D:/out/ShamsiTray\n" in stream.getvalue()
    # The redraw follows the sentence, so the bar is not left truncated.
    assert stream.getvalue().rsplit("\r", 1)[-1].startswith("[")


def test_a_pulse_keeps_the_bar_alive_without_inventing_a_percentage():
    stream = FakeTerminal()
    bar = bp.Progress((("a", 1),), stream=stream)
    bar.start("a")
    bar.fraction(1, 2)

    bar.pulse("INFO: Building PYZ")

    painted = stream.getvalue()
    assert "INFO: Building PYZ" in painted
    assert any(spinner in painted for spinner in bp.SPINNER)
    assert " 50%" in painted


def test_run_streaming_returns_the_tail_of_a_successful_tool():
    result = bp.run_streaming(
        [sys.executable, "-c", "print('analyzing'); print('building')"])

    assert result.returncode == 0
    assert not result.timed_out
    assert result.tail.splitlines() == ["analyzing", "building"]


def test_run_streaming_reports_a_failing_tool_without_raising():
    result = bp.run_streaming(
        [sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"])

    assert result.returncode == 3
    assert "boom" in result.tail


def test_run_streaming_kills_a_hung_tool_at_its_timeout():
    result = bp.run_streaming(
        [sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)

    assert result.timed_out
    assert result.returncode != 0


def test_run_streaming_pulses_the_bar_once_per_output_line():
    stream = FakeTerminal()
    bar = bp.Progress((("a", 1),), stream=stream)
    bar.start("a")

    bp.run_streaming(
        [sys.executable, "-c", "print('one'); print('two')"], progress=bar)

    painted = stream.getvalue()
    assert "one" in painted or "two" in painted
