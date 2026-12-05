"""Executor logic with Docker mocked: fast, no daemon needed."""

import logging
from unittest import mock

import pytest
import requests.exceptions
from docker import errors

from sandbox_runner.config import SandboxLimits, Settings
from sandbox_runner.executor import Executor, _build_command
from sandbox_runner.models import ExecuteRequest, Language, TerminationReason

PY_REQUEST = ExecuteRequest(language=Language.PYTHON, code="print('hi')")


@pytest.fixture
def container() -> mock.MagicMock:
    c = mock.MagicMock(name="container", short_id="abc123")
    c.wait.return_value = {"StatusCode": 0}
    c.logs.side_effect = lambda stdout, stderr: b"hi\n" if stdout else b""
    return c


@pytest.fixture
def client(container: mock.MagicMock) -> mock.MagicMock:
    c = mock.MagicMock(name="docker_client")
    c.containers.run.return_value = container
    return c


@pytest.fixture
def executor(client: mock.MagicMock) -> Executor:
    return Executor(client, Settings())


def run_kwargs(client: mock.MagicMock) -> dict[str, object]:
    return dict(client.containers.run.call_args.kwargs)


# ------------------------------------------------------------- command building


def test_python_command_uses_isolated_unbuffered_mode() -> None:
    assert _build_command(Language.PYTHON, "x=1") == ["python", "-I", "-u", "-c", "x=1"]


def test_bash_command_skips_profile_and_rc_files() -> None:
    assert _build_command(Language.BASH, "ls") == ["bash", "--noprofile", "--norc", "-c", "ls"]


# ------------------------------------------------------------- container launch


def test_container_has_no_network(executor: Executor, client: mock.MagicMock) -> None:
    executor.execute(PY_REQUEST)
    assert run_kwargs(client)["network_mode"] == "none"


def test_container_is_labelled_for_cleanup(executor: Executor, client: mock.MagicMock) -> None:
    result = executor.execute(PY_REQUEST)
    assert run_kwargs(client)["labels"] == {"app": "sandbox-runner", "run_id": result.run_id}


def test_configured_image_is_used(client: mock.MagicMock) -> None:
    Executor(client, Settings(sandbox_image="custom:9")).execute(PY_REQUEST)
    assert run_kwargs(client)["image"] == "custom:9"


# ------------------------------------------------------------- result mapping


def test_normal_exit_maps_to_completed(executor: Executor) -> None:
    result = executor.execute(PY_REQUEST)
    assert result.termination_reason is TerminationReason.COMPLETED
    assert (result.exit_code, result.stdout, result.stderr) == (0, "hi\n", "")


def test_nonzero_exit_is_still_completed(executor: Executor, container: mock.MagicMock) -> None:
    container.wait.return_value = {"StatusCode": 1}
    result = executor.execute(PY_REQUEST)
    assert result.termination_reason is TerminationReason.COMPLETED
    assert result.exit_code == 1


@pytest.mark.parametrize(
    "exc", [requests.exceptions.ReadTimeout(), requests.exceptions.ConnectionError()]
)
def test_wait_timeout_maps_to_timeout_and_kills(
    executor: Executor, container: mock.MagicMock, exc: Exception
) -> None:
    container.wait.side_effect = exc
    result = executor.execute(PY_REQUEST)
    assert result.termination_reason is TerminationReason.TIMEOUT
    assert result.exit_code is None
    container.kill.assert_called_once()
    container.remove.assert_called_once_with(force=True)


def test_wait_uses_the_limits_deadline(executor: Executor, container: mock.MagicMock) -> None:
    executor.execute(PY_REQUEST, limits=SandboxLimits(timeout_s=2.5))
    container.wait.assert_called_once_with(timeout=2.5)


def test_kill_of_already_exited_container_is_ignored(
    executor: Executor, container: mock.MagicMock
) -> None:
    container.wait.side_effect = requests.exceptions.ReadTimeout()
    container.kill.side_effect = errors.APIError("409 not running")
    assert executor.execute(PY_REQUEST).termination_reason is TerminationReason.TIMEOUT


def test_invalid_utf8_output_is_replaced_not_crashing(
    executor: Executor, container: mock.MagicMock
) -> None:
    container.logs.side_effect = lambda stdout, stderr: b"\xff\xfe" if stdout else b""
    assert executor.execute(PY_REQUEST).stdout == "��"


# ------------------------------------------------------------- errors and teardown


def test_container_removed_after_success(executor: Executor, container: mock.MagicMock) -> None:
    executor.execute(PY_REQUEST)
    container.remove.assert_called_once_with(force=True)


def test_docker_api_error_maps_to_error_and_is_logged(
    executor: Executor, client: mock.MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    client.containers.run.side_effect = errors.APIError("daemon exploded")
    with caplog.at_level(logging.ERROR, logger="sandbox_runner.executor"):
        result = executor.execute(PY_REQUEST)
    assert result.termination_reason is TerminationReason.ERROR
    assert "APIError" in result.stderr
    assert "docker failure" in caplog.text


def test_missing_image_maps_to_error(executor: Executor, client: mock.MagicMock) -> None:
    client.containers.run.side_effect = errors.ImageNotFound("no such image")
    assert executor.execute(PY_REQUEST).termination_reason is TerminationReason.ERROR


def test_docker_error_during_run_still_removes_container(
    executor: Executor, container: mock.MagicMock
) -> None:
    container.logs.side_effect = errors.APIError("logs failed")
    assert executor.execute(PY_REQUEST).termination_reason is TerminationReason.ERROR
    container.remove.assert_called_once_with(force=True)


def test_unexpected_bug_propagates_after_removal(
    executor: Executor, container: mock.MagicMock
) -> None:
    container.logs.side_effect = RuntimeError("bug")
    with pytest.raises(RuntimeError):
        executor.execute(PY_REQUEST)
    container.remove.assert_called_once_with(force=True)


def test_already_removed_container_is_not_an_error(
    executor: Executor, container: mock.MagicMock
) -> None:
    container.remove.side_effect = errors.NotFound("gone")
    assert executor.execute(PY_REQUEST).termination_reason is TerminationReason.COMPLETED
