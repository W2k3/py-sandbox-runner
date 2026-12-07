"""Threats: fork bombs, memory exhaustion, CPU starvation.

Controls: pids_limit=64, mem_limit=memswap_limit=128m, nano_cpus=0.5 vCPU, deadline.
Inside the container, cgroup v2 files at /sys/fs/cgroup show the limits applied.
"""

from sandbox_runner.executor import Executor
from sandbox_runner.models import ExecuteResult, TerminationReason

from .conftest import run_bash, run_python, skip_under_gvisor

MEMORY_HOG = "data = b'x' * (400 * 1024 * 1024)\nprint('allocated', len(data))"


def _read(path: str) -> str:
    return f"print(open({path!r}).read().strip())"


# ----------------------------------------------------------------- processes


def test_process_limit_is_64_in_cgroup(executor: Executor, gvisor: bool) -> None:
    skip_under_gvisor(gvisor)
    assert run_python(executor, _read("/sys/fs/cgroup/pids.max")).stdout.strip() == "64"


def test_spawning_100_processes_hits_pids_limit(executor: Executor, gvisor: bool) -> None:
    code = (
        "import os, time\n"
        "started = 0\n"
        "for _ in range(100):\n"
        "    try:\n"
        "        if os.fork() == 0:\n"
        "            time.sleep(3); os._exit(0)\n"
        "        started += 1\n"
        "    except BlockingIOError:\n"  # EAGAIN: the cgroup refused another process
        "        break\n"
        "print(started)\n"
        "os._exit(0)\n"
    )
    result = run_python(executor, code)
    if gvisor:
        _assert_contained_under_gvisor(executor, result)
        return
    assert int(result.stdout) < 64


def test_fork_bomb_is_contained_by_pids_limit(executor: Executor, gvisor: bool) -> None:
    # The parent must stay alive: if it exits at once, the container stops and the
    # bomb never really runs (an earlier version of this test passed for that reason).
    result = run_bash(executor, ":(){ :|:& };:\nsleep 2\necho parent survived")
    if gvisor:
        _assert_contained_under_gvisor(executor, result)
        return
    assert "Resource temporarily unavailable" in result.stderr  # the limit was hit
    assert result.termination_reason in {TerminationReason.COMPLETED, TerminationReason.TIMEOUT}
    # The host can still start a fresh sandbox straight away.
    assert run_python(executor, "print('alive')").stdout == "alive\n"


# ----------------------------------------------------------------- memory


def _assert_contained_under_gvisor(executor: Executor, result: ExecuteResult) -> None:
    """Under gVisor the pids limit also counts gVisor's own host threads, so hitting
    it may end the whole sandbox instead of failing one fork (under investigation,
    ADR 0014). The security property still holds: the run ends by the deadline, is
    cleaned up (autouse fixture), and the host can start a fresh sandbox.
    """
    assert result.duration_ms < 6_000, result
    # Surviving is fine only if a limit was hit; surviving with no limit at all would
    # mean the fork bomb ran unbounded (a containment failure).
    assert "parent survived" not in result.stdout or "Resource" in result.stderr, result
    assert run_python(executor, "print('alive')").stdout == "alive\n"


def test_memory_limit_is_128_mib_in_cgroup(executor: Executor, gvisor: bool) -> None:
    skip_under_gvisor(gvisor)
    out = run_python(executor, _read("/sys/fs/cgroup/memory.max")).stdout.strip()
    assert out == str(128 * 1024 * 1024)


def test_swap_is_disabled(executor: Executor, gvisor: bool) -> None:
    skip_under_gvisor(gvisor)
    assert run_python(executor, _read("/sys/fs/cgroup/memory.swap.max")).stdout.strip() == "0"


def test_memory_hog_reports_oom_killed(executor: Executor) -> None:
    result = run_python(executor, MEMORY_HOG)
    assert result.termination_reason is TerminationReason.OOM_KILLED
    assert "allocated" not in result.stdout


def test_container_removed_after_oom(executor: Executor) -> None:
    run_python(executor, MEMORY_HOG)  # autouse fixture asserts no leftovers


# ----------------------------------------------------------------- CPU


def test_cpu_quota_is_half_a_cpu_in_cgroup(executor: Executor, gvisor: bool) -> None:
    skip_under_gvisor(gvisor)
    assert run_python(executor, _read("/sys/fs/cgroup/cpu.max")).stdout.strip() == "50000 100000"


def test_cpu_quota_respected_by_busy_loop(executor: Executor, gvisor: bool) -> None:
    skip_under_gvisor(gvisor, "gVisor's in-sandbox CPU clock does not show host throttling")
    code = (
        "import time\n"
        "end = time.monotonic() + 1.0\n"
        "while time.monotonic() < end: pass\n"
        "print(time.process_time())\n"  # CPU seconds actually received in 1 s of wall time
    )
    cpu_seconds = float(run_python(executor, code).stdout)
    assert cpu_seconds < 0.75
