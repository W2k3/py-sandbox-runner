"""Threat: hanging processes and zombie containers. Control: deadline + remove(force=True).

The autouse ``no_leaked_containers`` fixture does the main assertion after each test:
no container labelled app=sandbox-runner may remain.
"""

import pytest

from sandbox_runner.executor import Executor
from sandbox_runner.models import TerminationReason

from .conftest import FAST_TIMEOUT, run_bash, run_python


def test_hello_world_completes(executor: Executor) -> None:
    result = run_python(executor, 'print("hi")')
    assert result.termination_reason is TerminationReason.COMPLETED
    assert result.exit_code == 0
    assert result.stdout == "hi\n"
    assert result.stderr == ""


def test_bash_hello_world_completes(executor: Executor) -> None:
    result = run_bash(executor, "echo hi; echo oops >&2; exit 3")
    assert result.termination_reason is TerminationReason.COMPLETED
    assert (result.exit_code, result.stdout, result.stderr) == (3, "hi\n", "oops\n")


def test_container_removed_after_success(executor: Executor) -> None:
    run_python(executor, "pass")


def test_infinite_loop_terminated_with_timeout_reason(executor: Executor) -> None:
    result = run_python(executor, "while True: pass", limits=FAST_TIMEOUT)
    assert result.termination_reason is TerminationReason.TIMEOUT
    assert result.exit_code is None


def test_container_removed_after_timeout(executor: Executor) -> None:
    result = run_bash(executor, "sleep 9999", limits=FAST_TIMEOUT)
    assert result.termination_reason is TerminationReason.TIMEOUT


def test_output_printed_before_timeout_is_kept(executor: Executor) -> None:
    result = run_python(executor, "print('started')\nwhile True: pass", limits=FAST_TIMEOUT)
    assert result.stdout == "started\n"


def test_container_removed_after_an_executor_exception(
    executor: Executor, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("simulated executor bug")

    monkeypatch.setattr(executor, "_collect_output", broken)
    with pytest.raises(RuntimeError, match="simulated"):
        run_python(executor, "print('hi')")
