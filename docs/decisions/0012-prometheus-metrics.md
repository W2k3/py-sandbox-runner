# 12. Prometheus metrics (v2)

Status: accepted (2026-12-05)

`GET /metrics` (Prometheus text format), built with `prometheus-client` on a
**per-app registry** (no global state; tests do not leak into each other).

| Metric | Type | Labels |
|---|---|---|
| `sandbox_runs_total` | counter | `language`, `termination_reason` |
| `sandbox_run_duration_seconds` | histogram (10 ms … 10 s) | `language` |
| `sandbox_memory_peak_bytes` | histogram (4 … 160 MiB) | – |
| `sandbox_rejections_total` | counter | `reason` (client concurrency, client rate, capacity) |
| `sandbox_auth_failures_total` | counter | – |
| `sandbox_slots_in_use` / `sandbox_slots_capacity` | gauge | – |

- **No client identity in labels**: unbounded label values (client ids, IPs) create
  unbounded time series and would expose who uses the service. Per-client detail is
  in the audit log (ADR 0008).
- `/metrics` contains no secrets and is unauthenticated like `/healthz`; restrict it
  at the reverse proxy in production.
- Useful alerts: `rate(sandbox_runs_total{termination_reason="error"}[5m]) > 0`
  (infrastructure failing); `sandbox_slots_in_use == sandbox_slots_capacity` for
  minutes (saturated); a jump in `sandbox_auth_failures_total` (key guessing).
