"""Pure telemetry helpers: no Docker needed."""

import time

import pytest

from sandbox_runner import telemetry


def test_probe_wraps_command_and_passes_code_as_separate_argv() -> None:
    wrapped = telemetry.with_memory_probe(["python", "-c", "print(1)"])
    assert wrapped[:2] == ["sh", "-c"]
    assert wrapped[-3:] == ["python", "-c", "print(1)"]  # code is never spliced into the script


def test_probe_script_uses_only_builtins_after_user_code() -> None:
    # After a fork bomb the pids limit is exhausted: no `cat`, no `$( )` subshells.
    script = telemetry.with_memory_probe(["true"])[2]
    after_user_code = script.split('"$@"', 1)[1]
    assert "cat" not in after_user_code and "$(" not in after_user_code


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (f"\n{telemetry.PEAK_MARKER}1234\n", ("", 1234)),
        (f"oops\n\n{telemetry.PEAK_MARKER}99\n", ("oops\n", 99)),
        (f"no newline\n{telemetry.PEAK_MARKER}7\n", ("no newline", 7)),
        (f"\n{telemetry.PEAK_MARKER}\n", ("", None)),  # memory.peak unreadable
        ("killed before marker", ("killed before marker", None)),
    ],
)
def test_split_peak_marker(stderr: str, expected: tuple[str, int | None]) -> None:
    assert telemetry.split_peak_marker(stderr) == expected


def test_marker_earlier_in_stderr_is_left_alone() -> None:
    forged = f"\n{telemetry.PEAK_MARKER}1\nreal error\n"
    assert telemetry.split_peak_marker(forged) == (forged, None)


def test_read_capped_under_limit_is_not_truncated() -> None:
    assert telemetry.read_capped([b"ab", b"cd"], limit=10) == (b"abcd", False)


def test_read_capped_exactly_at_limit_is_not_truncated() -> None:
    assert telemetry.read_capped([b"abcd"], limit=4) == (b"abcd", False)


def test_read_capped_over_limit_is_truncated_to_head() -> None:
    assert telemetry.read_capped([b"abc", b"def"], limit=4) == (b"abcd", True)


def test_read_capped_stops_consuming_the_stream_early() -> None:
    consumed = []

    def endless() -> object:
        while True:
            consumed.append(1)
            yield b"x" * 1000

    data, truncated = telemetry.read_capped(endless(), limit=2500)  # type: ignore[arg-type]
    assert (len(data), truncated) == (2500, True)
    assert len(consumed) <= 4


def test_decode_drops_a_multibyte_char_cut_by_truncation() -> None:
    cut = "ok😀".encode()[:-1]  # last emoji split mid-sequence
    assert telemetry.decode_output(cut, truncated=True) == "ok"


def test_decode_replaces_genuinely_invalid_bytes() -> None:
    assert telemetry.decode_output(b"\xff", truncated=False) == "�"


def test_elapsed_ms_measures_wall_time() -> None:
    start = time.perf_counter()
    time.sleep(0.05)
    assert 45 <= telemetry.elapsed_ms(start) < 500
