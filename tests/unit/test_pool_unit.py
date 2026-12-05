"""Warm pool logic with Docker mocked (ADR 0015)."""

import socket
import subprocess
import time
from typing import Any
from unittest import mock

import pytest
from docker import errors

from sandbox_runner import executor as executor_module
from sandbox_runner.config import SandboxLimits, Settings
from sandbox_runner.executor import Executor
from sandbox_runner.models import ExecuteRequest, Language, TerminationReason

PY_REQUEST = ExecuteRequest(language=Language.PYTHON, code="print('hi')")


def new_container(name: str) -> mock.MagicMock:
    c = mock.MagicMock(name=name, short_id=name)
    c.wait.return_value = {"StatusCode": 0}
    c.attrs = {"State": {"OOMKilled": False}}
    c.logs.side_effect = lambda **kw: iter([]) if kw.get("stream") else b""
    return c


@pytest.fixture
def client() -> mock.MagicMock:
    c = mock.MagicMock(name="docker_client")
    c.created = []  # (container, command) in creation order

    def run(**kwargs: Any) -> mock.MagicMock:
        container = new_container(f"c{len(c.created)}")
        c.created.append((container, kwargs["command"]))
        return container

    c.containers.run.side_effect = run
    c.containers.create.side_effect = run  # warm path: create, then start
    return c


def pooled(client: mock.MagicMock, size: int = 2) -> Executor:
    return Executor(client, Settings(pool_size=size))


def warm_calls(client: mock.MagicMock) -> list[dict[str, Any]]:
    return [call.kwargs for call in client.containers.create.call_args_list]


# ------------------------------------------------------------- launcher


@pytest.mark.parametrize(
    "code",
    [
        "print('hi')",
        'x = "$(rm -rf /)" ; `id` ; $HOME \\ \'"',
        "line1\n\tline2\n\nline4",
        "naïve — 日本 🚀",
        "-c",
        "",
    ],
)
def test_launcher_passes_code_byte_exact_as_one_argv(code: str) -> None:
    """Run the real launcher with local sh; printf stands in for the interpreter."""
    out = subprocess.run(  # noqa: S603 (fixed argv, test only)
        ["/bin/sh", "-c", executor_module.LAUNCHER_SCRIPT, "launch", "printf", "%s"],
        input=code.encode(),
        capture_output=True,
        check=True,
    ).stdout
    assert out == code.encode()


# ------------------------------------------------------------- disabled


def test_pool_disabled_by_default(client: mock.MagicMock) -> None:
    ex = Executor(client, Settings())
    ex.start_pool()
    ex.execute(PY_REQUEST)
    (call,) = client.containers.run.call_args_list
    assert call.kwargs["command"][-1] == "print('hi')"  # cold path: code in argv
    assert ex.pool_idle(Language.PYTHON) == 0
    ex.close_pool()


# ------------------------------------------------------------- filling


def test_fill_creates_warm_containers_for_each_language(client: mock.MagicMock) -> None:
    ex = pooled(client, size=2)
    ex.fill_pool()
    assert ex.pool_idle(Language.PYTHON) == 2
    assert ex.pool_idle(Language.BASH) == 2
    assert len(warm_calls(client)) == 4


def test_warm_containers_have_every_cold_control(client: mock.MagicMock) -> None:
    """Same isolation as a cold run: only command, stdin and labels may differ."""
    ex = pooled(client, size=1)
    ex.execute(PY_REQUEST)
    cold = client.containers.run.call_args.kwargs
    ex.fill_pool()
    warm = warm_calls(client)[0]
    differing = {k for k in cold.keys() | warm.keys() if cold.get(k) != warm.get(k)}
    assert differing <= {"command", "stdin_open", "labels", "detach"}
    assert warm["stdin_open"] is True
    assert "detach" not in warm  # create() without detach sets StdinOnce (EOF on close)


def test_warm_command_holds_no_code_only_the_interpreter(client: mock.MagicMock) -> None:
    ex = pooled(client, size=1)
    ex.fill_pool()
    commands = {tuple(kw["command"][-4:]) for kw in warm_calls(client)}
    assert ("python", "-I", "-u", "-c") in commands
    assert ("bash", "--noprofile", "--norc", "-c") in commands


def test_fill_failure_is_logged_not_raised(
    client: mock.MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    client.containers.create.side_effect = errors.APIError("daemon busy")
    ex = pooled(client, size=1)
    ex.fill_pool()
    assert ex.pool_idle(Language.PYTHON) == 0
    assert "warm pool refill failed" in caplog.text


# ------------------------------------------------------------- using


def test_execute_takes_a_warm_container_and_sends_code_on_stdin(
    client: mock.MagicMock,
) -> None:
    ex = pooled(client, size=1)
    ex.fill_pool()
    result = ex.execute(PY_REQUEST)

    assert result.termination_reason is TerminationReason.COMPLETED
    client.containers.run.assert_not_called()  # no cold start
    assert ex.pool_idle(Language.PYTHON) == 0
    (warm,) = [c for c in _containers(client) if c.attach_socket.called]
    raw = warm.attach_socket.return_value._sock
    raw.sendall.assert_called_once_with(b"print('hi')")
    raw.shutdown.assert_called_once_with(socket.SHUT_WR)
    raw.close.assert_called_once()
    warm.remove.assert_called_once_with(force=True)  # single use


def test_custom_limits_bypass_the_pool(client: mock.MagicMock) -> None:
    ex = pooled(client, size=1)
    ex.fill_pool()
    ex.execute(PY_REQUEST, limits=SandboxLimits(timeout_s=1.0))
    assert ex.pool_idle(Language.PYTHON) == 1
    assert client.containers.run.call_args.kwargs["command"][-1] == "print('hi')"


def test_failed_delivery_discards_container_and_runs_cold(client: mock.MagicMock) -> None:
    ex = pooled(client, size=1)
    ex.fill_pool()
    (broken,) = [c for c, cmd in client.created if "python" in cmd]
    broken.attach_socket.side_effect = errors.APIError("gone")

    result = ex.execute(PY_REQUEST)

    assert result.termination_reason is TerminationReason.COMPLETED
    broken.remove.assert_called_once_with(force=True)
    assert client.containers.run.call_args.kwargs["command"][-1] == "print('hi')"


def test_close_pool_removes_idle_containers(client: mock.MagicMock) -> None:
    ex = pooled(client, size=2)
    ex.fill_pool()
    ex.close_pool()
    assert ex.pool_idle(Language.PYTHON) == 0
    for c in _containers(client):
        c.remove.assert_called_once_with(force=True)


def test_background_refill_tops_the_pool_up(client: mock.MagicMock) -> None:
    ex = pooled(client, size=1)
    ex.start_pool()
    try:
        _until(lambda: ex.pool_idle(Language.PYTHON) == 1)
        ex.execute(PY_REQUEST)
        _until(lambda: ex.pool_idle(Language.PYTHON) == 1)  # refilled after the take
    finally:
        ex.close_pool()
    assert ex.pool_idle(Language.PYTHON) == 0


# ------------------------------------------------------------- helpers


def _containers(client: mock.MagicMock) -> list[mock.MagicMock]:
    return [container for container, _ in client.created]


def _until(condition: Any, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.01)


def test_container_created_during_close_is_removed_not_pooled(client: mock.MagicMock) -> None:
    """Shutdown race: close_pool lands while a warm container is being created."""
    ex = pooled(client, size=1)
    original = client.containers.create.side_effect

    def run_then_close(**kwargs: Any) -> mock.MagicMock:
        container: mock.MagicMock = original(**kwargs)
        ex._pool_stop.set()  # what close_pool does first
        return container

    client.containers.create.side_effect = run_then_close
    ex.fill_pool()
    (only,) = _containers(client)
    only.remove.assert_called_once_with(force=True)
    assert ex.pool_idle(Language.PYTHON) == 0


def test_fill_after_close_creates_nothing(client: mock.MagicMock) -> None:
    ex = pooled(client, size=1)
    ex.close_pool()
    ex.fill_pool()
    client.containers.create.assert_not_called()


def test_warm_container_that_fails_to_start_is_removed(client: mock.MagicMock) -> None:
    ex = pooled(client, size=1)
    original = client.containers.create.side_effect

    def create_broken(**kwargs: Any) -> mock.MagicMock:
        container: mock.MagicMock = original(**kwargs)
        container.start.side_effect = errors.APIError("no start")
        return container

    client.containers.create.side_effect = create_broken
    ex.fill_pool()
    (only,) = _containers(client)
    only.remove.assert_called_once_with(force=True)
    assert ex.pool_idle(Language.PYTHON) == 0
