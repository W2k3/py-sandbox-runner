"""Configuration: per-run sandbox limits and process-wide settings.

Both are frozen dataclasses so nothing can loosen a limit after start-up
(Ch 4 "Mutable and Immutable Types").
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from sandbox_runner.access import ApiKeys

# Shipped inside the package so a wheel install works without the source tree.
_DEFAULT_SECCOMP = Path(__file__).resolve().parent / "seccomp.json"


@dataclass(frozen=True)
class SandboxLimits:
    """Resource and safety limits applied to every sandbox container."""

    cpu_nano: int = 500_000_000  # 0.5 vCPU (Docker nano_cpus: 1e9 == 1 CPU)
    memory: str = "128m"  # also used for memswap_limit, which disables swap
    pids: int = 64  # max processes/threads: contains fork bombs
    timeout_s: float = 5.0  # wall-clock deadline
    tmpfs_size: str = "16m"  # in-memory, noexec scratch space at /tmp
    max_code_bytes: int = 64 * 1024  # code is passed as argv (Linux MAX_ARG_STRLEN ~128 KB)
    max_output_bytes: int = 64 * 1024  # per stream (stdout and stderr separately)
    log_max_size: str = "4m"  # Docker's own log file cap per container (disk protection)

    def __post_init__(self) -> None:
        """Reject limits that would disable a control or break the kernel arg limit."""
        for name in ("cpu_nano", "pids", "max_code_bytes", "max_output_bytes"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if self.max_code_bytes > 128 * 1024:
            raise ValueError("max_code_bytes cannot exceed Linux MAX_ARG_STRLEN (128 KiB)")


DEFAULT_LIMITS = SandboxLimits()


MAX_POOL_SIZE = 16  # per language: a typo must not start hundreds of idle containers


@dataclass(frozen=True)
class Settings:
    """Process-wide settings, read from environment variables (Twelve-Factor)."""

    sandbox_image: str = "sandbox-runner/python:0.1.0"
    # OCI runtime for sandboxes; None = Docker's default (runc). "runsc" = gVisor,
    # a user-space kernel between the code and the host kernel (ADR 0014).
    sandbox_runtime: str | None = None
    seccomp_profile: Path = _DEFAULT_SECCOMP
    max_concurrency: int = 4  # simultaneous containers; tune from k6 results (Phase 9)
    queue_timeout_s: float = 0.5  # wait this long for a free slot, then HTTP 429
    max_request_bytes: int = 128 * 1024  # HTTP body cap, checked before JSON parsing
    log_level: str = "INFO"
    log_raw_code: bool = False  # debug only: audit log stores a hash by default
    # v2 access control (ADR 0011). No keys = auth off (local dev), clients by IP.
    api_keys: ApiKeys = field(default_factory=ApiKeys)
    per_client_concurrency: int = 2  # runs in flight per client: no one fills every slot
    rate_limit_per_minute: int = 60  # per client, token bucket
    rate_limit_burst: int = 10
    # v2 warm pool (ADR 0015): pre-started single-use containers per language. 0 = off.
    pool_size: int = 0

    def __post_init__(self) -> None:
        """Reject settings that could never work."""
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if self.queue_timeout_s < 0:
            raise ValueError("queue_timeout_s must be >= 0")
        if min(self.per_client_concurrency, self.rate_limit_per_minute, self.rate_limit_burst) < 1:
            raise ValueError("per-client limits must be >= 1")
        if not 0 <= self.pool_size <= MAX_POOL_SIZE:
            raise ValueError(f"pool_size must be between 0 and {MAX_POOL_SIZE}")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        """Build settings from ``env`` (defaults to ``os.environ``).

        Unset variables keep their defaults; malformed values raise ``ValueError``
        naming the variable, so a bad deployment fails fast at start-up.
        """
        env = os.environ if env is None else env
        defaults = cls()

        def _get(name: str, default: str) -> str:
            return env.get(name, default)

        try:
            return cls(
                sandbox_image=_get("SANDBOX_IMAGE", defaults.sandbox_image),
                sandbox_runtime=_get("SANDBOX_RUNTIME", "") or None,
                seccomp_profile=Path(_get("SECCOMP_PROFILE", str(defaults.seccomp_profile))),
                max_concurrency=int(_get("MAX_CONCURRENCY", str(defaults.max_concurrency))),
                queue_timeout_s=float(_get("QUEUE_TIMEOUT_S", str(defaults.queue_timeout_s))),
                max_request_bytes=int(_get("MAX_REQUEST_BYTES", str(defaults.max_request_bytes))),
                log_level=_get("LOG_LEVEL", defaults.log_level).upper(),
                log_raw_code=_get("LOG_RAW_CODE", "false").lower() in {"1", "true", "yes"},
                api_keys=ApiKeys.parse(_get("API_KEYS", "")),
                per_client_concurrency=int(
                    _get("PER_CLIENT_CONCURRENCY", str(defaults.per_client_concurrency))
                ),
                rate_limit_per_minute=int(
                    _get("RATE_LIMIT_PER_MINUTE", str(defaults.rate_limit_per_minute))
                ),
                rate_limit_burst=int(_get("RATE_LIMIT_BURST", str(defaults.rate_limit_burst))),
                pool_size=int(_get("POOL_SIZE", str(defaults.pool_size))),
            )
        except ValueError as exc:
            raise ValueError(f"invalid environment configuration: {exc}") from exc
