# 8. Logging: JSON to stdout, diagnostic vs audit

Status: accepted (2026-12-05)

- Library modules: `logging.getLogger(__name__)`, never `print`; the package adds a
  `NullHandler`. Only `api.app_from_env` calls `configure_logging()`.
- Output: one JSON object per line on **stdout** (Twelve-Factor); uvicorn's loggers are
  routed through the same formatter. Level from `LOG_LEVEL` (default INFO).

## Schema
Every record: `time` (UTC, ms, `Z`), `level`, `logger`, `message`, plus `exception`
when present and any structured `fields`.

**Audit** (`logger = sandbox_runner.audit`, one per executed run, INFO):
`event="run"`, `run_id`, `language`, `code_sha256`, `code_bytes`,
`termination_reason`, `exit_code`, `duration_ms`, `memory_peak_bytes`, `client_ip`.

**Diagnostic**: start-up checks and readiness (`sandbox_runner.api`), capacity
rejections (`event="rejected"`, WARNING), deadline kills (INFO), container
start/remove (DEBUG), Docker failures with traceback (ERROR, `run_id`).

## Raw code is not logged
Only its SHA-256 and size: code can contain secrets or personal data and can be
64 KiB. `LOG_RAW_CODE=true` adds a `code` field for local debugging only.

## Future (v2)
Prometheus `/metrics`: runs by `termination_reason`, latency histogram, slots in use.
