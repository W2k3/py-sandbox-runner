"""v2 streaming against real containers: live delivery, no marker leak, same as result."""

import time

from sandbox_runner.executor import Executor
from sandbox_runner.models import ExecuteRequest, Language, TerminationReason

from .conftest import FAST_TIMEOUT


def stream(executor: Executor, language: Language, code: str, **kwargs: object):  # type: ignore[no-untyped-def]
    events: list[tuple[float, str, str]] = []
    start = time.monotonic()
    result = executor.execute(
        ExecuteRequest(language=language, code=code),
        on_output=lambda s, t: events.append((time.monotonic() - start, s, t)),
        **kwargs,  # type: ignore[arg-type]
    )
    return events, result, time.monotonic() - start


def text(events: list[tuple[float, str, str]], name: str) -> str:
    return "".join(t for _, s, t in events if s == name)


def test_output_arrives_while_the_code_is_still_running(executor: Executor) -> None:
    code = "import time\nprint('first')\ntime.sleep(1.5)\nprint('second')"
    events, result, total = stream(executor, Language.PYTHON, code)
    first_seen = next(t for t, s, x in events if "first" in x)
    assert first_seen < total - 1.0, (first_seen, total)  # well before the run ended
    assert text(events, "stdout") == "first\nsecond\n" == result.stdout


def test_streamed_stderr_matches_result_and_hides_marker(executor: Executor, gvisor: bool) -> None:
    events, result, _ = stream(executor, Language.BASH, "echo warn >&2; echo out")
    assert text(events, "stderr") == "warn\n" == result.stderr
    assert "__SANDBOX" not in text(events, "stderr")
    assert result.memory_peak_bytes is not None or gvisor  # no memory.peak under gVisor


def test_streaming_a_timeout_still_delivers_output(executor: Executor) -> None:
    code = "print('tick', flush=True)\nwhile True: pass"
    events, result, _ = stream(executor, Language.PYTHON, code, limits=FAST_TIMEOUT)
    assert result.termination_reason is TerminationReason.TIMEOUT
    assert text(events, "stdout") == "tick\n"


def test_streaming_flood_is_capped(executor: Executor) -> None:
    events, result, _ = stream(
        executor, Language.PYTHON, "while True: print('x' * 1000)", limits=FAST_TIMEOUT
    )
    assert len(text(events, "stdout").encode()) == 64 * 1024
    assert result.stdout_truncated
