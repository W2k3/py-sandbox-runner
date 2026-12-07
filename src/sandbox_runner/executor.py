"""Run one untrusted snippet in a single-use Docker container.

Knows nothing about HTTP: the API layer calls ``Executor.execute`` (one-way imports,
Ch 4 "Structure Is Key").
"""

import codecs
import json
import logging
import socket
import threading
import time
import uuid
from collections import deque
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
_POOL_RETRY_S = 5.0

LAUNCHER_SCRIPT = 'code=$(cat) && exec "$@" "$code"'
"""Warm containers run this: read the code from stdin, then exec the interpreter.

The interpreter argv arrives as positional parameters and the code as one argv
string, never spliced into the script text (same rule as the memory probe).
"""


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
    oom_kills: int | None = None  # the cgroup's own counter, from the probe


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
        # warm pool (ADR 0015): idle, already-started, single-use containers
        self._pool: dict[Language, deque[Container]] = {lang: deque() for lang in Language}
        self._pool_lock = threading.Lock()
        self._pool_wake = threading.Event()
        self._pool_stop = threading.Event()
        self._pool_thread: threading.Thread | None = None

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
            with _removed_after_use(self._container_for(request, limits, run_id)) as container:
                readers = _start_streaming(container, limits, on_output) if on_output else []
                self._wait(container, limits, outcome)
                for reader in readers:  # logs end when the container stops
                    reader.join(_STREAM_JOIN_TIMEOUT_S)
                self._collect_output(container, limits, outcome)
                self._check_oom(container, outcome)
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

    # -------------------------------------------------------------- warm pool

    def start_pool(self) -> None:
        """Start the background refill thread (no-op when ``pool_size`` is 0)."""
        if self._settings.pool_size == 0 or self._pool_thread is not None:
            return
        self._pool_stop.clear()
        self._pool_thread = threading.Thread(
            target=self._refill_loop, daemon=True, name="sandbox-pool"
        )
        self._pool_thread.start()

    def close_pool(self) -> None:
        """Stop refilling and remove every idle warm container."""
        self._pool_stop.set()
        self._pool_wake.set()
        if self._pool_thread is not None:
            self._pool_thread.join(timeout=30)
            self._pool_thread = None
        with self._pool_lock:
            idle = [c for queue in self._pool.values() for c in queue]
            for queue in self._pool.values():
                queue.clear()
        for container in idle:
            _remove_quietly(container)

    def pool_idle(self, language: Language) -> int:
        """How many warm containers are waiting for ``language`` code."""
        with self._pool_lock:
            return len(self._pool[language])

    def fill_pool(self) -> None:
        """One refill pass: start warm containers until each language has ``pool_size``."""
        for language in Language:
            while self.pool_idle(language) < self._settings.pool_size:
                if self._pool_stop.is_set():
                    return
                try:
                    container = self._start_warm(language)
                except errors.DockerException:
                    logger.exception("warm pool refill failed; retrying in %.0f s", _POOL_RETRY_S)
                    return
                with self._pool_lock:
                    if not self._pool_stop.is_set():
                        self._pool[language].append(container)
                        continue
                _remove_quietly(container)  # closed while we were creating it
                return

    def _start_warm(self, language: Language) -> Container:
        container = self._client.containers.create(**self._warm_kwargs(language))
        try:
            container.start()
        except errors.DockerException:
            _remove_quietly(container)
            raise
        return container

    def _refill_loop(self) -> None:
        while not self._pool_stop.is_set():
            self._pool_wake.clear()
            self.fill_pool()
            self._pool_wake.wait(_POOL_RETRY_S)  # woken early by every take

    def _take_warm(self, language: Language) -> Container | None:
        with self._pool_lock:
            queue = self._pool[language]
            container = queue.popleft() if queue else None
        if container is not None:
            self._pool_wake.set()
        return container

    def _container_for(
        self, request: ExecuteRequest, limits: SandboxLimits, run_id: str
    ) -> Container:
        """Return a warm container with the code delivered, or else a fresh cold one."""
        if limits == self._limits:  # warm containers were created with the defaults
            warm = self._take_warm(request.language)
            if warm is not None:
                try:
                    _deliver_code(warm, request.code)
                    logger.debug("run %s uses warm container %s", run_id, warm.short_id)
                    return warm
                except (errors.DockerException, OSError):
                    logger.warning("warm container %s unusable; running cold", warm.short_id)
                    _remove_quietly(warm)
        container = self._client.containers.run(**self._run_kwargs(request, limits, run_id))
        logger.debug("container started: %s", container.short_id)
        return container

    # ------------------------------------------------------------------ steps

    def _run_kwargs(
        self, request: ExecuteRequest, limits: SandboxLimits, run_id: str
    ) -> dict[str, Any]:
        """Cold run: the code is the last argv element of the command."""
        command = telemetry.with_memory_probe(_build_command(request.language, request.code))
        return self._container_kwargs(command, limits, {"app": APP_LABEL, "run_id": run_id})

    def _warm_kwargs(self, language: Language) -> dict[str, Any]:
        """Warm pool: same controls, but the code will arrive on stdin (ADR 0015)."""
        interpreter = _build_command(language, "")[:-1]  # e.g. python -I -u -c
        command = telemetry.with_memory_probe(["sh", "-c", LAUNCHER_SCRIPT, "launch", *interpreter])
        kwargs = self._container_kwargs(command, self._limits, {"app": APP_LABEL, "pool": "warm"})
        kwargs["stdin_open"] = True
        # No "detach": docker-py then sets StdinOnce, so the daemon closes the
        # container's stdin when our attach disconnects (the launcher's EOF).
        del kwargs["detach"]
        return kwargs

    def _container_kwargs(
        self, command: list[str], limits: SandboxLimits, labels: dict[str, str]
    ) -> dict[str, Any]:
        """Every isolation control, in one explicit place (see the threat model)."""
        kwargs: dict[str, Any] = {
            "image": self._settings.sandbox_image,
            "command": command,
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
            "labels": labels,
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
        """Mark the run ``oom_killed`` if the kernel killed it (timeout takes precedence).

        Either source is enough: Docker's flag, or the cgroup's ``oom_kill`` counter
        reported by the probe (Docker's flag can lag behind the exit).
        """
        if outcome.reason is TerminationReason.TIMEOUT:
            return
        if outcome.oom_kills:
            outcome.reason = TerminationReason.OOM_KILLED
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
        stderr, outcome.memory_peak_bytes, outcome.oom_kills = telemetry.split_peak_marker(
            telemetry.decode_output(err, truncated=err_over)
        )
        if err_over:  # the marker is past what we read: fetch just the last line
            last = container.logs(stdout=False, stderr=True, tail=1)
            _, outcome.memory_peak_bytes, outcome.oom_kills = telemetry.split_peak_marker(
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
def _removed_after_use(container: Container) -> Iterator[Container]:
    """Guarantee single use: remove the container however the run ends (Ch 4)."""
    try:
        yield container
    finally:
        _remove_quietly(container)


def _remove_quietly(container: Container) -> None:
    try:
        container.remove(force=True)
        logger.debug("container removed: %s", container.short_id)
    except errors.NotFound:
        pass


def _deliver_code(container: Container, code: str) -> None:
    """Write ``code`` to a warm container's stdin and close it (EOF starts the run)."""
    attached = container.attach_socket(params={"stdin": 1, "stream": 1})
    raw = getattr(attached, "_sock", attached)  # docker-py wraps the unix socket
    try:
        raw.sendall(code.encode("utf-8"))
        raw.shutdown(socket.SHUT_WR)
    finally:
        # Closing only docker-py's wrapper leaves the connection open, so the daemon
        # never closes the container's stdin and the launcher's `cat` waits forever.
        raw.close()
        attached.close()


def _kill_quietly(container: Container) -> None:
    """Kill a container that may already have exited on its own."""
    try:
        container.kill()
    except errors.APIError as exc:  # includes NotFound and 409 "not running"
        logger.debug("kill skipped for %s: %s", container.short_id, exc)
