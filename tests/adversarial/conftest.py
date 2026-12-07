"""Fixtures for the adversarial suite: real Docker, real kernel isolation.

Every test in this folder is auto-marked ``docker`` and is skipped (not failed)
when no Docker daemon is reachable. Run only these with ``pytest -m docker``.
"""

from collections.abc import Iterator
from pathlib import Path

import docker
import pytest
from docker import errors

from sandbox_runner.config import SandboxLimits, Settings
from sandbox_runner.executor import Executor
from sandbox_runner.models import ExecuteRequest, ExecuteResult, Language

REPO_ROOT = Path(__file__).resolve().parents[2]
LABEL_FILTER = {"label": "app=sandbox-runner"}

# Short deadline keeps timeout tests fast; everything else uses the real defaults.
FAST_TIMEOUT = SandboxLimits(timeout_s=1.5)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = Path(__file__).parent
    for item in items:
        if here in Path(str(item.fspath)).parents:
            item.add_marker(pytest.mark.docker)


@pytest.fixture(scope="session")
def docker_client() -> Iterator[docker.DockerClient]:
    try:
        client = docker.from_env()
        client.ping()
    except errors.DockerException as exc:
        pytest.skip(f"Docker daemon not reachable: {exc}")
    yield client
    client.close()


@pytest.fixture(scope="session")
def settings(docker_client: docker.DockerClient) -> Settings:
    """Build the sandbox image once per session (cached layers make re-runs fast)."""
    settings = Settings.from_env()
    docker_client.images.build(
        path=str(REPO_ROOT / "sandbox-image"), tag=settings.sandbox_image, rm=True
    )
    return settings


@pytest.fixture(scope="session")
def gvisor(settings: Settings) -> bool:
    """Whether sandboxes run under gVisor (``SANDBOX_RUNTIME=runsc``, ADR 0014).

    gVisor denies the same things, sometimes with another errno, and hides some
    kernel files; tests that depend on those details branch on this.
    """
    return settings.sandbox_runtime == "runsc"


@pytest.fixture(scope="session")
def executor(docker_client: docker.DockerClient, settings: Settings) -> Executor:
    return Executor(docker_client, settings)


@pytest.fixture(autouse=True)
def no_leaked_containers(request: pytest.FixtureRequest) -> Iterator[None]:
    """After each test, assert that no sandbox container is left behind."""
    yield
    if "docker_client" not in request.fixturenames:
        return
    client: docker.DockerClient = request.getfixturevalue("docker_client")
    leaked = client.containers.list(all=True, filters=LABEL_FILTER)
    for container in leaked:  # clean up so one failure doesn't cascade
        container.remove(force=True)
    assert not leaked, f"leaked containers: {[c.name for c in leaked]}"


CGROUP_HIDDEN = "gVisor hides host cgroup files (ADR 0014); limits are enforced on the host"


def skip_under_gvisor(gvisor: bool, reason: str = CGROUP_HIDDEN) -> None:
    if gvisor:
        pytest.skip(reason)


def run_python(executor: Executor, code: str, **kwargs: object) -> ExecuteResult:
    return executor.execute(ExecuteRequest(language=Language.PYTHON, code=code), **kwargs)  # type: ignore[arg-type]


def run_bash(executor: Executor, code: str, **kwargs: object) -> ExecuteResult:
    return executor.execute(ExecuteRequest(language=Language.BASH, code=code), **kwargs)  # type: ignore[arg-type]
