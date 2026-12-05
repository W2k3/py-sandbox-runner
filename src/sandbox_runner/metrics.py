"""Prometheus metrics (ADR 0012).

Each app builds its own ``CollectorRegistry`` (no global state). Labels are low
cardinality only: language, termination reason, rejection reason. Client identity
is never a label; per-client detail lives in the audit log.
"""

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

from sandbox_runner.models import ExecuteResult, Language

_DURATION_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_MEMORY_BUCKETS = tuple(float(mib * 1024 * 1024) for mib in (4, 8, 16, 32, 64, 96, 128, 160))

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class Metrics:
    """All service metrics, registered on one private registry."""

    def __init__(self, max_concurrency: int) -> None:
        """Create the collectors; the slot capacity gauge is fixed at start-up."""
        self.registry = CollectorRegistry()
        self.runs = Counter(
            "sandbox_runs",
            "Sandbox runs by language and termination reason.",
            ["language", "termination_reason"],
            registry=self.registry,
        )
        self.run_duration = Histogram(
            "sandbox_run_duration_seconds",
            "Time from container start to exit or kill.",
            ["language"],
            buckets=_DURATION_BUCKETS,
            registry=self.registry,
        )
        self.memory_peak = Histogram(
            "sandbox_memory_peak_bytes",
            "cgroup memory.peak per run (runs that report it).",
            buckets=_MEMORY_BUCKETS,
            registry=self.registry,
        )
        self.rejections = Counter(
            "sandbox_rejections",
            "Requests refused with 429, by reason.",
            ["reason"],
            registry=self.registry,
        )
        self.auth_failures = Counter(
            "sandbox_auth_failures",
            "Requests refused with 401.",
            registry=self.registry,
        )
        self.slots_in_use = Gauge(
            "sandbox_slots_in_use", "Sandbox slots currently running.", registry=self.registry
        )
        Gauge("sandbox_slots_capacity", "Configured MAX_CONCURRENCY.", registry=self.registry).set(
            max_concurrency
        )

    def observe_run(self, language: Language, result: ExecuteResult) -> None:
        """Record one finished run."""
        self.runs.labels(language.value, result.termination_reason.value).inc()
        self.run_duration.labels(language.value).observe(result.duration_ms / 1000)
        if result.memory_peak_bytes is not None:
            self.memory_peak.observe(result.memory_peak_bytes)

    def render(self) -> bytes:
        """Prometheus text exposition of every metric."""
        return generate_latest(self.registry)
