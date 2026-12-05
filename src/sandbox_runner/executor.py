"""Run one untrusted snippet in a single-use Docker container.

Knows nothing about HTTP: the API layer calls ``Executor.execute`` (one-way imports,
Ch 4 "Structure Is Key").
"""

import codecs
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import docker
import requests.exceptions
from docker import DockerClient, errors
from docker.models.containers import Container
from docker.types import LogConfig

from sandbox_runner import telemetry
from sandbox_runner.config import DEFAULT_LIMITS, SandboxLimits, Settings
from sandbox_runner.models import ExecuteRequest, ExecuteResult, Language, TerminationReason

logger = logging.getLogger(__name__)

APP_LABEL = "sandbox-runner"
_STREAM_JOIN_TIMEOUT_S = 2.0

OutputCallback = Callable[[str, str], None]
"""Receives (stream, text) as output arrives: stream is "stdout" or "stderr"."""
_LABEL_FILTER = {"label": f"app={APP_LABEL}"}


class SandboxUnavailableError(RuntimeError):
    """Docker or the sandbox image is not usable; no run can succeed."""


@dataclass
class _Outcome:
    """Mutable scratchpad filled in step by step, turned into one ExecuteResult at the end."""

    reason: TerminationReason = TerminationReason.ERROR
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    duration_ms: int = 0
    memory_peak_bytes: int | None = None


class Executor:
    """Runs ``ExecuteRequest`` objects in hardened, ephemeral containers.

    The Docker client is injected so unit tests can pass a mock (ADR 0003).
    """

    def __init__(
        self,
        client: DockerClient,
        settings: Settings,
        limits: SandboxLimits = DEFAULT_LIMITS,
    ) -> None:
        """Load the seccomp profile now, so a bad deployment fails at start-up."""
        self._client = client
        self._settings = settings
        self._limits = limits
        self._seccomp = _load_seccomp(settings.seccomp_profile)

    def execute(
        self,
        request: ExecuteRequest,
        *,
        limits: SandboxLimits | None = None,
        on_output: OutputCallback | None = None,
    ) -> ExecuteResult:
        """Run ``request`` and return its telemetry. Never leaves a container behind.

        With ``on_output``, output is also delivered live (capped, memory-peak marker
        removed) from reader threads while the code runs.

        Infrastructure failures are reported as ``TerminationReason.ERROR``;
        unexpected exceptions (bugs) propagate after the container is removed.
        """
        limits = limits or self._limits
        run_id = uuid.uuid4().hex
        outcome = _Outcome()
        try:
            with _ephemeral_container(
                self._client, **self._run_kwargs(request, limits, run_id)
            ) as container:
                readers = _start_streaming(container, limits, on_output) if on_output else []
                self._wait(container, limits, outcome)
                for reader in readers:  # logs end when the container stops
                    reader.join(_STREAM_JOIN_TIMEOUT_S)
                self._check_oom(container, outcome)
                self._collect_output(container, limits, outcome)
        except errors.DockerException as exc:
            logger.exception(
                "docker failure for run %s", run_id, extra={"fields": {"run_id": run_id}}
            )
            outcome.reason = TerminationReason.ERROR
            outcome.stderr = f"sandbox infrastructure error: {type(exc).__name__}"

        return ExecuteResult(
            run_id=run_id,
            stdout=outcome.stdout,
            stderr=outcome.stderr,
            exit_code=outcome.exit_code,
            duration_ms=outcome.duration_ms,
            memory_peak_bytes=outcome.memory_peak_bytes,
            termination_reason=outcome.reason,
            stdout_truncated=outcome.stdout_truncated,
            stderr_truncated=outcome.stderr_truncated,
        )

    @classmethod
    def from_env(cls, settings: Settings) -> "Executor":
        """Executor with a Docker client configured from the environment (DOCKER_HOST...)."""
        return cls(docker.from_env(), settings)

    def check_ready(self) -> None:
        """Raise ``SandboxUnavailableError`` unless runs can start right now."""
        try:
            self._client.ping()
        except errors.DockerException as exc:
            raise SandboxUnavailableError(f"Docker daemon not reachable: {exc}") from exc
        runtime = self._settings.sandbox_runtime
        if runtime is not None:
            installed = self._client.info().get("Runtimes", {})
            if runtime not in installed:
                raise SandboxUnavailableError(
                    f"container runtime {runtime!r} is not installed in Docker "
                    f"(available: {sorted(installed)}); see ADR 0014"
                )
        image = self._settings.sandbox_image
        try:
            self._client.images.get(image)
        except errors.ImageNotFound as exc:
            raise SandboxUnavailableError(
                f"sandbox image {image!r} not found; build it with: "
                f"docker build -t {image} sandbox-image/"
            ) from exc
        except errors.DockerException as exc:
            raise SandboxUnavailableError(f"cannot inspect image {image!r}: {exc}") from exc

    def remove_leftovers(self) -> int:
        """Force-remove any container this service created; return how many."""
        removed = 0
        for container in self._client.containers.list(all=True, filters=_LABEL_FILTER):
            try:
                container.remove(force=True)
                removed += 1
            except errors.NotFound:
                pass
        if removed:
            logger.warning("removed %d leftover sandbox container(s)", removed)
        return removed

    # ------------------------------------------------------------------ steps

    def _run_kwargs(
        self, request: ExecuteRequest, limits: SandboxLimits, run_id: str
    ) -> dict[str, Any]:
        """Every isolation control, in one explicit place (see the threat model)."""
        kwargs: dict[str, Any] = {
            "image": self._settings.sandbox_image,
            "command": telemetry.with_memory_probe(_build_command(request.language, request.code)),
            # network: no interfaces except loopback -> no exfiltration, no LAN scans
            "network_mode": "none",
            # filesystem: immutable root; small in-memory /tmp that cannot run binaries
            "read_only": True,
            "tmpfs": {"/tmp": f"rw,size={limits.tmpfs_size},noexec,nosuid,nodev"},  # noqa: S108 (container path)
            # cgroup limits: memory (swap off because memswap == mem), CPU, processes
            "mem_limit": limits.memory,
            "memswap_limit": limits.memory,
            "nano_cpus": limits.cpu_nano,
            "pids_limit": limits.pids,
            # privileges: no capabilities, unprivileged user, no setuid escalation,
            # and a syscall filter (contents passed inline, not a path)
            "cap_drop": ["ALL"],
            "user": "65534:65534",
            "security_opt": ["no-new-privileges", f"seccomp={self._seccomp}"],
            # output flooding: bound what the Docker daemon stores on disk per run
            "log_config": LogConfig(
                type="json-file", config={"max-size": limits.log_max_size, "max-file": "2"}
            ),
            "labels": {"app": APP_LABEL, "run_id": run_id},
            "detach": True,
        }
        if self._settings.sandbox_runtime is not None:
            kwargs["runtime"] = self._settings.sandbox_runtime  # e.g. gVisor's runsc
        return kwargs

    def _wait(self, container: Container, limits: SandboxLimits, outcome: _Outcome) -> None:
        """Wait up to the deadline; on expiry kill the container and record a timeout."""
        started = time.perf_counter()
        try:
            status = container.wait(timeout=limits.timeout_s)
            outcome.exit_code = int(status["StatusCode"])
            outcome.reason = TerminationReason.COMPLETED
        except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError):
            outcome.reason = TerminationReason.TIMEOUT
            logger.info("deadline reached, killing container %s", container.short_id)
            _kill_quietly(container)
        outcome.duration_ms = telemetry.elapsed_ms(started)

    def _check_oom(self, container: Container, outcome: _Outcome) -> None:
        """Mark the run ``oom_killed`` if the kernel killed it (timeout takes precedence)."""
        if outcome.reason is TerminationReason.TIMEOUT:
            return
        container.reload()
        if container.attrs["State"].get("OOMKilled"):
            outcome.reason = TerminationReason.OOM_KILLED

    def _collect_output(
        self, container: Container, limits: SandboxLimits, outcome: _Outcome
    ) -> None:
        """Stream stdout/stderr up to the cap and extract the memory-peak marker."""
        cap = limits.max_output_bytes
        out, outcome.stdout_truncated = telemetry.read_capped(
            container.logs(stdout=True, stderr=False, stream=True), cap
        )
        outcome.stdout = telemetry.decode_output(out, truncated=outcome.stdout_truncated)

        err, err_over = telemetry.read_capped(
            container.logs(stdout=False, stderr=True, stream=True),
            cap + telemetry.MARKER_RESERVE,
        )
        stderr, outcome.memory_peak_bytes = telemetry.split_peak_marker(
            telemetry.decode_output(err, truncated=err_over)
        )
        if err_over:  # the marker is past what we read: fetch just the last line
            last = container.logs(stdout=False, stderr=True, tail=1)
            _, outcome.memory_peak_bytes = telemetry.split_peak_marker(
                "\n" + telemetry.decode_output(last, truncated=False)
            )
        outcome.stderr, outcome.stderr_truncated = telemetry.cap_text(stderr, cap)
        outcome.stderr_truncated = outcome.stderr_truncated or err_over


# ---------------------------------------------------------------------- helpers


def _start_streaming(
    container: Container, limits: SandboxLimits, on_output: OutputCallback
) -> list[threading.Thread]:
    """Follow stdout and stderr in daemon threads, calling ``on_output`` per chunk.

    Follows the *logs* rather than attaching: logs include everything printed so far
    and still work if the container has already exited (fast runs).
    """
    readers = [
        threading.Thread(
            target=_pump,
            args=(container, name, limits, on_output),
            daemon=True,
            name=f"sandbox-{name}-{container.short_id}",
        )
        for name in ("stdout", "stderr")
    ]
    for reader in readers:
        reader.start()
    return readers


def _pump(
    container: Container, name: str, limits: SandboxLimits, on_output: OutputCallback
) -> None:
    """Copy one stream to ``on_output``: UTF-8 safe, capped, marker stripped."""
    is_stdout = name == "stdout"
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    marker = None if is_stdout else telemetry.MarkerFilter()
    budget = limits.max_output_bytes

    def emit(text: str) -> None:
        nonlocal budget
        data = text.encode("utf-8")[:budget]
        if data:
            budget -= len(data)
            on_output(name, data.decode("utf-8", errors="ignore"))

    try:
        stream = container.logs(stdout=is_stdout, stderr=not is_stdout, stream=True, follow=True)
        for chunk in stream:
            text = decoder.decode(chunk)
            emit(marker.feed(text) if marker else text)
            if budget <= 0 and is_stdout:
                break
        tail = decoder.decode(b"", final=True)
        emit(marker.feed(tail) + marker.finish()[0] if marker else tail)
    except Exception:
        logger.debug("output streaming stopped for %s", container.short_id, exc_info=True)


def _build_command(language: Language, code: str) -> list[str]:
    """Code goes in as one argv string, never through a shell on the host."""
    if language is Language.PYTHON:
        # -I: isolated (ignores PYTHON* env vars and user site-packages). Because -I
        # also ignores PYTHONUNBUFFERED, pass -u so output printed before a timeout
        # kill is not lost in Python's buffer.
        return ["python", "-I", "-u", "-c", code]
    return ["bash", "--noprofile", "--norc", "-c", code]


def _load_seccomp(path: Path) -> str:
    """Read and validate the seccomp profile once, at start-up (fail fast)."""
    try:
        profile = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot load seccomp profile {path}: {exc}") from exc
    if profile.get("defaultAction") != "SCMP_ACT_ERRNO":
        raise ValueError(f"seccomp profile {path} must be an allowlist (defaultAction ERRNO)")
    return json.dumps(profile, separators=(",", ":"))


@contextmanager
def _ephemeral_container(client: DockerClient, **kwargs: Any) -> Iterator[Container]:
    """Start a container and guarantee its removal (Ch 4 "Exception-safe contexts")."""
    container = client.containers.run(**kwargs)
    logger.debug("container started: %s", container.short_id)
    try:
        yield container
    finally:
        try:
            container.remove(force=True)
            logger.debug("container removed: %s", container.short_id)
        except errors.NotFound:
            pass


def _kill_quietly(container: Container) -> None:
    """Kill a container that may already have exited on its own."""
    try:
        container.kill()
    except errors.APIError as exc:  # includes NotFound and 409 "not running"
        logger.debug("kill skipped for %s: %s", container.short_id, exc)
