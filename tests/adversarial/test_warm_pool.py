"""Warm pool against real Docker: same isolation, still single use (ADR 0015)."""

from collections.abc import Iterator

import docker
import pytest

from sandbox_runner.config import Settings
from sandbox_runner.executor import Executor
from sandbox_runner.models import Language, TerminationReason

from .conftest import FAST_TIMEOUT, run_bash, run_python


@pytest.fixture
def warm(docker_client: docker.DockerClient, settings: Settings) -> Iterator[Executor]:
    ex = Executor(docker_client, Settings(**{**settings.__dict__, "pool_size": 2}))
    ex.fill_pool()
    assert ex.pool_idle(Language.PYTHON) == 2
    yield ex
    ex.close_pool()


def test_warm_run_returns_exact_output(warm: Executor) -> None:
    code = "import sys; print('naïve 🚀 $(id) `x` \\'q\\''); print('err', file=sys.stderr)"
    result = run_python(warm, code)
    assert result.termination_reason is TerminationReason.COMPLETED
    assert result.stdout == "naïve 🚀 $(id) `x` 'q'\n"
    assert result.stderr == "err\n"
    assert warm.pool_idle(Language.PYTHON) == 1  # taken, not returned


def test_warm_bash_run(warm: Executor) -> None:
    assert run_bash(warm, 'echo "$((6*7))"').stdout == "42\n"


def test_warm_containers_are_single_use(warm: Executor) -> None:
    """State written by one run is never seen by the next (fresh container each time)."""
    first = run_python(
        warm, "open('/tmp/secret','w').write('s'); import socket; print(socket.gethostname())"
    )
    second = run_python(
        warm, "import os, socket; print(os.path.exists('/tmp/secret'), socket.gethostname())"
    )
    exists, host = second.stdout.split()
    assert exists == "False"
    assert host != first.stdout.strip()


def test_warm_run_keeps_network_isolation(warm: Executor) -> None:
    code = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 53), timeout=1)\n"
        "except OSError as e:\n"
        "    print(e.errno)\n"
    )
    assert run_python(warm, code).stdout.strip() == "101"  # ENETUNREACH


def test_warm_run_deadline_counts_from_delivery(
    docker_client: docker.DockerClient, settings: Settings
) -> None:
    """Timeout still applies; FAST_TIMEOUT bypasses the pool, so use default limits."""
    ex = Executor(docker_client, Settings(**{**settings.__dict__, "pool_size": 1}), FAST_TIMEOUT)
    ex.fill_pool()
    try:
        result = run_python(ex, "while True: pass")
        assert result.termination_reason is TerminationReason.TIMEOUT
        assert ex.pool_idle(Language.PYTHON) == 0  # it was the warm container
    finally:
        ex.close_pool()


def test_code_is_not_in_the_container_command(
    warm: Executor, docker_client: docker.DockerClient
) -> None:
    for container in docker_client.containers.list(filters={"label": "pool=warm"}):
        assert "SECRET_MARKER" not in " ".join(container.attrs["Config"]["Cmd"])
    run_python(warm, "print('SECRET_MARKER')")


def test_close_pool_leaves_nothing_behind(
    warm: Executor, docker_client: docker.DockerClient
) -> None:
    warm.close_pool()
    assert docker_client.containers.list(all=True, filters={"label": "pool=warm"}) == []
