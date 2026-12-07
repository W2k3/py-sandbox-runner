"""Telemetry against a real container: memory peak, duration, output caps."""

from sandbox_runner.executor import Executor
from sandbox_runner.models import TerminationReason

from .conftest import FAST_TIMEOUT, run_bash, run_python, skip_under_gvisor

MIB = 1024 * 1024


def test_memory_peak_reflects_allocation(executor: Executor, gvisor: bool) -> None:
    skip_under_gvisor(gvisor)  # memory.peak unreadable: peak is None under gVisor
    result = run_python(executor, "data = b'x' * (50 * 1024 * 1024)")
    assert result.memory_peak_bytes is not None
    assert 50 * MIB <= result.memory_peak_bytes <= 128 * MIB


def test_memory_peak_reported_for_trivial_run(executor: Executor, gvisor: bool) -> None:
    skip_under_gvisor(gvisor)
    peak = run_python(executor, "pass").memory_peak_bytes
    assert peak is not None and 0 < peak < 50 * MIB


def test_memory_peak_near_limit_after_oom(executor: Executor, gvisor: bool) -> None:
    result = run_python(executor, "data = b'x' * (400 * 1024 * 1024)")
    assert result.termination_reason is TerminationReason.OOM_KILLED  # both runtimes
    skip_under_gvisor(gvisor)
    assert result.memory_peak_bytes is not None and result.memory_peak_bytes > 100 * MIB


def test_memory_peak_unknown_after_timeout(executor: Executor) -> None:
    assert run_bash(executor, "sleep 30", limits=FAST_TIMEOUT).memory_peak_bytes is None


def test_peak_marker_is_hidden_from_stderr(executor: Executor) -> None:
    result = run_bash(executor, "echo err >&2")
    assert result.stderr == "err\n"


def test_exit_code_survives_the_probe_wrapper(executor: Executor) -> None:
    assert run_python(executor, "raise SystemExit(42)").exit_code == 42


def test_duration_reflects_runtime(executor: Executor) -> None:
    result = run_python(executor, "import time; time.sleep(0.5)")
    assert 500 <= result.duration_ms < 3000


def test_large_output_is_truncated(executor: Executor) -> None:
    result = run_python(executor, "print('x' * 200_000)")
    assert result.stdout_truncated is True
    assert result.stdout == "x" * 64 * 1024


def test_output_at_exact_cap_is_not_truncated(executor: Executor) -> None:
    result = run_python(executor, "import sys; sys.stdout.write('y' * 65536)")
    assert (len(result.stdout), result.stdout_truncated) == (65536, False)


def test_large_stderr_is_truncated_independently(executor: Executor) -> None:
    # 20 writes of 10 KB, not one of 200 KB: gVisor short-writes a single pipe write
    # to 64 KiB and Python drops the rest (ADR 0014), which would test gVisor, not us.
    code = "import sys\nfor _ in range(20):\n    sys.stderr.write('e' * 10_000)\nprint('ok')"
    result = run_python(executor, code)
    assert (result.stderr_truncated, result.stdout_truncated) == (True, False)
    assert result.stdout == "ok\n"


def test_output_flood_is_contained(executor: Executor) -> None:
    result = run_python(executor, "while True: print('x' * 1000)", limits=FAST_TIMEOUT)
    assert result.termination_reason is TerminationReason.TIMEOUT
    assert result.stdout_truncated is True
    assert len(result.stdout) == 64 * 1024
