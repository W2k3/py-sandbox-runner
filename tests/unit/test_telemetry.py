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
        (f"\n{telemetry.PEAK_MARKER}1234\n", ("", 1234, None)),  # v1 format still parses
        (f"oops\n\n{telemetry.PEAK_MARKER}99:0\n", ("oops\n", 99, 0)),
        (f"no newline\n{telemetry.PEAK_MARKER}7:0\n", ("no newline", 7, 0)),
        (f"Killed\n{telemetry.PEAK_MARKER}134217728:1\n", ("Killed", 134217728, 1)),
        (f"\n{telemetry.PEAK_MARKER}:\n", ("", None, None)),  # cgroup files unreadable
        (f"\n{telemetry.PEAK_MARKER}55:\n", ("", 55, None)),
        (f"\n{telemetry.PEAK_MARKER}\n", ("", None, None)),
        ("killed before marker", ("killed before marker", None, None)),
    ],
)
def test_split_peak_marker(stderr: str, expected: tuple[str, int | None, int | None]) -> None:
    assert telemetry.split_peak_marker(stderr) == expected


def test_marker_earlier_in_stderr_is_left_alone() -> None:
    forged = f"\n{telemetry.PEAK_MARKER}1\nreal error\n"
    assert telemetry.split_peak_marker(forged) == (forged, None, None)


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


# ------------------------------------------------------------- v2: streaming marker filter

M = telemetry.PEAK_MARKER


def stream(chunks: list[str]) -> tuple[str, int | None, list[str]]:
    f = telemetry.MarkerFilter()
    emitted = [f.feed(c) for c in chunks]
    tail, peak, _oom_kills = f.finish()
    emitted.append(tail)
    return "".join(emitted), peak, emitted


def test_marker_split_across_chunks_is_never_emitted() -> None:
    text, peak, _ = stream(["err line\n", "\n__SAND", "BOX_MEMORY_", "PEAK__=12", "34\n"])
    assert (text, peak) == ("err line\n", 1234)


def test_ordinary_output_is_released_promptly() -> None:
    _, _, emitted = stream(["first\n", "second\n"])
    # Released at once; only the trailing "\n" waits (the marker starts with one).
    assert emitted[0] == "first"


def test_held_text_is_released_when_it_turns_out_not_to_be_the_marker() -> None:
    text, peak, emitted = stream(["a\n__SANDBOX", " is just text\n", f"\n{M}7\n"])
    assert "is just text" in emitted[1]  # released as soon as it cannot be the marker
    assert (text, peak) == ("a\n__SANDBOX is just text\n", 7)


def test_forged_marker_followed_by_more_output_is_shown() -> None:
    text, peak, _ = stream([f"\n{M}1\nreal\n", f"\n{M}5\n"])
    assert (text, peak) == (f"\n{M}1\nreal\n", 5)


def test_no_marker_when_killed() -> None:
    assert stream(["partial out"])[:2] == ("partial out", None)


@pytest.mark.parametrize("cut", range(1, 30))
def test_any_chunking_gives_the_same_result(cut: int) -> None:
    whole = f"x\ny\n{M}999:1\n"
    chunks = [whole[i : i + cut] for i in range(0, len(whole), cut)]
    assert stream(chunks)[:2] == ("x\ny", 999)


def test_probe_reports_kernel_oom_kill_counter() -> None:
    """Docker's OOMKilled flag can arrive late; the cgroup's own counter cannot."""
    script = telemetry.with_memory_probe(["true"])[2]
    assert "/sys/fs/cgroup/memory.events" in script
    assert "oom_kill" in script
