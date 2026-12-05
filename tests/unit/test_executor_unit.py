"""Executor logic with Docker mocked: fast, no daemon needed."""

import json
import logging
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import requests.exceptions
from docker import errors

from sandbox_runner import telemetry
from sandbox_runner.config import SandboxLimits, Settings
from sandbox_runner.executor import Executor, SandboxUnavailableError, _build_command
from sandbox_runner.models import ExecuteRequest, Language, TerminationReason

PY_REQUEST = ExecuteRequest(language=Language.PYTHON, code="print('hi')")


def set_output(
    container: mock.MagicMock, stdout: bytes = b"", stderr: bytes = b"", peak: int | None = 1024
) -> None:
    """Make the mock's logs() behave like Docker's: streams in chunks, or tail lines."""
    marker = f"\n{telemetry.PEAK_MARKER}{'' if peak is None else peak}\n".encode()
    streams = {True: stdout, False: stderr + marker}

    def logs(*, stdout: bool, stderr: bool, stream: bool = False, tail: int | None = None) -> Any:
        data = streams[stdout]
        if tail is not None:
            return data.splitlines(keepends=True)[-tail]
        if stream:
            return iter([data[i : i + 1000] for i in range(0, len(data), 1000)])
        return data

    container.logs.side_effect = logs


@pytest.fixture
def container() -> mock.MagicMock:
    c = mock.MagicMock(name="container", short_id="abc123")
    c.wait.return_value = {"StatusCode": 0}
    c.attrs = {"State": {"OOMKilled": False}}
    set_output(c, stdout=b"hi\n")
    return c


@pytest.fixture
def client(container: mock.MagicMock) -> mock.MagicMock:
    c = mock.MagicMock(name="docker_client")
    c.containers.run.return_value = container
    return c


@pytest.fixture
def executor(client: mock.MagicMock) -> Executor:
    return Executor(client, Settings())


def run_kwargs(client: mock.MagicMock) -> dict[str, Any]:
    return dict(client.containers.run.call_args.kwargs)


# ------------------------------------------------------------- command building


def test_python_command_uses_isolated_unbuffered_mode() -> None:
    assert _build_command(Language.PYTHON, "x=1") == ["python", "-I", "-u", "-c", "x=1"]


def test_bash_command_skips_profile_and_rc_files() -> None:
    assert _build_command(Language.BASH, "ls") == ["bash", "--noprofile", "--norc", "-c", "ls"]


# ------------------------------------------------------------- container launch


def test_container_launched_with_every_hardening_option(
    executor: Executor, client: mock.MagicMock
) -> None:
    """Guards against anyone deleting a security control: each one is asserted."""
    executor.execute(PY_REQUEST)
    kwargs = run_kwargs(client)
    assert kwargs["network_mode"] == "none"
    assert kwargs["read_only"] is True
    assert kwargs["tmpfs"] == {"/tmp": "rw,size=16m,noexec,nosuid,nodev"}
    assert kwargs["mem_limit"] == "128m"
    assert kwargs["memswap_limit"] == "128m"
    assert kwargs["nano_cpus"] == 500_000_000
    assert kwargs["pids_limit"] == 64
    assert kwargs["cap_drop"] == ["ALL"]
    assert kwargs["user"] == "65534:65534"
    assert kwargs["detach"] is True
    no_new_privs, seccomp = kwargs["security_opt"]
    assert no_new_privs == "no-new-privileges"
    assert seccomp.startswith("seccomp={")  # JSON contents, not a file path


def test_seccomp_profile_denies_the_extra_syscalls(
    executor: Executor, client: mock.MagicMock
) -> None:
    executor.execute(PY_REQUEST)
    seccomp_opt = run_kwargs(client)["security_opt"][1]
    profile = json.loads(seccomp_opt.removeprefix("seccomp="))
    allowed = {
        n for r in profile["syscalls"] if r["action"] == "SCMP_ACT_ALLOW" for n in r["names"]
    }
    for syscall in ("ptrace", "mount", "unshare", "setns", "keyctl", "bpf", "personality"):
        assert syscall not in allowed


def test_custom_limits_reach_the_container(executor: Executor, client: mock.MagicMock) -> None:
    executor.execute(PY_REQUEST, limits=SandboxLimits(memory="64m", pids=8, tmpfs_size="1m"))
    kwargs = run_kwargs(client)
    assert (kwargs["mem_limit"], kwargs["memswap_limit"], kwargs["pids_limit"]) == ("64m", "64m", 8)
    assert kwargs["tmpfs"] == {"/tmp": "rw,size=1m,noexec,nosuid,nodev"}


def test_missing_seccomp_profile_fails_at_startup(client: mock.MagicMock, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cannot load seccomp profile"):
        Executor(client, Settings(seccomp_profile=tmp_path / "missing.json"))


def test_permissive_seccomp_profile_is_rejected(client: mock.MagicMock, tmp_path: Path) -> None:
    profile = tmp_path / "allow_all.json"
    profile.write_text('{"defaultAction": "SCMP_ACT_ALLOW", "syscalls": []}')
    with pytest.raises(ValueError, match="allowlist"):
        Executor(client, Settings(seccomp_profile=profile))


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


def test_oom_killed_container_maps_to_oom_killed(
    executor: Executor, container: mock.MagicMock
) -> None:
    container.wait.return_value = {"StatusCode": 137}
    container.attrs = {"State": {"OOMKilled": True}}
    result = executor.execute(PY_REQUEST)
    assert result.termination_reason is TerminationReason.OOM_KILLED
    assert result.exit_code == 137


def test_timeout_takes_precedence_over_oom(executor: Executor, container: mock.MagicMock) -> None:
    container.wait.side_effect = requests.exceptions.ReadTimeout()
    container.attrs = {"State": {"OOMKilled": True}}
    assert executor.execute(PY_REQUEST).termination_reason is TerminationReason.TIMEOUT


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
    set_output(container, stdout=b"\xff\xfe")
    assert executor.execute(PY_REQUEST).stdout == "��"


# ------------------------------------------------------------- telemetry


def test_command_is_wrapped_with_memory_probe(executor: Executor, client: mock.MagicMock) -> None:
    executor.execute(PY_REQUEST)
    command = run_kwargs(client)["command"]
    assert command[:2] == ["sh", "-c"]
    assert command[-5:] == ["python", "-I", "-u", "-c", "print('hi')"]


def test_docker_log_file_size_is_capped(executor: Executor, client: mock.MagicMock) -> None:
    executor.execute(PY_REQUEST)
    log_config = run_kwargs(client)["log_config"]
    assert log_config["Type"] == "json-file"
    assert log_config["Config"] == {"max-size": "4m", "max-file": "1"}


def test_memory_peak_is_parsed_and_marker_hidden(
    executor: Executor, container: mock.MagicMock
) -> None:
    set_output(container, stderr=b"warn\n", peak=5_000_000)
    result = executor.execute(PY_REQUEST)
    assert (result.memory_peak_bytes, result.stderr) == (5_000_000, "warn\n")


def test_missing_peak_is_none(executor: Executor, container: mock.MagicMock) -> None:
    set_output(container, peak=None)
    assert executor.execute(PY_REQUEST).memory_peak_bytes is None


def test_stdout_over_cap_is_truncated(executor: Executor, container: mock.MagicMock) -> None:
    set_output(container, stdout=b"a" * 5000)
    result = executor.execute(PY_REQUEST, limits=SandboxLimits(max_output_bytes=100))
    assert (result.stdout, result.stdout_truncated) == ("a" * 100, True)


def test_stderr_over_cap_is_truncated_and_peak_read_from_tail(
    executor: Executor, container: mock.MagicMock
) -> None:
    set_output(container, stderr=b"e" * 5000, peak=777)
    result = executor.execute(PY_REQUEST, limits=SandboxLimits(max_output_bytes=100))
    assert (result.stderr, result.stderr_truncated) == ("e" * 100, True)
    assert result.memory_peak_bytes == 777


def test_stderr_just_over_cap_within_marker_reserve_is_truncated(
    executor: Executor, container: mock.MagicMock
) -> None:
    set_output(container, stderr=b"e" * 110, peak=1)
    result = executor.execute(PY_REQUEST, limits=SandboxLimits(max_output_bytes=100))
    assert (len(result.stderr), result.stderr_truncated, result.memory_peak_bytes) == (100, True, 1)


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


# ------------------------------------------------------------- readiness and cleanup


def test_ready_when_daemon_answers_and_image_exists(
    executor: Executor, client: mock.MagicMock
) -> None:
    executor.check_ready()
    client.ping.assert_called_once()
    client.images.get.assert_called_once_with("sandbox-runner/python:0.1.0")


def test_not_ready_when_daemon_unreachable(executor: Executor, client: mock.MagicMock) -> None:
    client.ping.side_effect = errors.DockerException("connection refused")
    with pytest.raises(SandboxUnavailableError, match="daemon"):
        executor.check_ready()


def test_not_ready_when_image_missing(executor: Executor, client: mock.MagicMock) -> None:
    client.images.get.side_effect = errors.ImageNotFound("nope")
    with pytest.raises(SandboxUnavailableError, match="docker build"):
        executor.check_ready()


def test_remove_leftovers_removes_only_labelled_containers(
    executor: Executor, client: mock.MagicMock
) -> None:
    stale = [mock.MagicMock(), mock.MagicMock()]
    client.containers.list.return_value = stale
    assert executor.remove_leftovers() == 2
    client.containers.list.assert_called_once_with(
        all=True, filters={"label": "app=sandbox-runner"}
    )
    for c in stale:
        c.remove.assert_called_once_with(force=True)


def test_remove_leftovers_tolerates_already_gone(
    executor: Executor, client: mock.MagicMock
) -> None:
    gone = mock.MagicMock()
    gone.remove.side_effect = errors.NotFound("gone")
    client.containers.list.return_value = [gone]
    assert executor.remove_leftovers() == 0


def test_not_ready_when_image_inspection_fails(executor: Executor, client: mock.MagicMock) -> None:
    client.images.get.side_effect = errors.APIError("daemon busy")
    with pytest.raises(SandboxUnavailableError, match="cannot inspect image"):
        executor.check_ready()


def test_from_env_builds_client_from_environment() -> None:
    with mock.patch("sandbox_runner.executor.docker.from_env") as from_env:
        executor = Executor.from_env(Settings())
    from_env.assert_called_once_with()
    assert executor._client is from_env.return_value
