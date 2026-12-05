# 6. API: status codes, concurrency, body limits, authentication

Status: accepted (2026-12-05)

## Status code policy
| Situation | HTTP | Body |
|---|---|---|
| Run finished: `completed`, `timeout`, `oom_killed` | 200 | `ExecuteResult` |
| Invalid input (language, empty/oversized code, NUL, unknown field, bad UTF-8) | 422 | error list **without** the submitted input |
| Body over `MAX_REQUEST_BYTES` (default 128 KiB) | 413 | |
| No free slot within `QUEUE_TIMEOUT_S` | 429 + `Retry-After: 1` | |
| `termination_reason = error` (Docker down, image missing) | 503 | `ExecuteResult` |
| Unexpected bug | 500 | |

A contained attack is a success of the sandbox, so it is 200. Only infrastructure
failures are 5xx.

## Concurrency
`asyncio.Semaphore(MAX_CONCURRENCY)` (default 4 until Phase 9 benchmarks set it).
A request waits at most `QUEUE_TIMEOUT_S` (0.5 s) for a slot, then gets 429: callers
get fast back-pressure instead of an unbounded queue. Docker SDK calls run in a
worker thread (`anyio.to_thread.run_sync`) so the event loop never blocks.

## Body limit
FastAPI's built-in `max_body_size` (FastAPI >= 0.165) rejects oversized bodies
while they stream in, with or without `Content-Length`, before JSON parsing.

## Lifecycle
Start-up: Docker ping + image check (fail fast, exit non-zero, message says how to
fix), then remove leftover `app=sandbox-runner` containers (crash recovery).
Shutdown: remove them again. Assumes **one API instance per Docker daemon**.

## App factory
`create_app(settings, executor)`; run with
`uvicorn --factory sandbox_runner.api:app_from_env`. No module-level app.

## Authentication (not in v1)
The service is for local use and binds to 127.0.0.1 by default. Before exposing it
on a network, add an API-key header (`X-API-Key`, compared with
`hmac.compare_digest`) and per-client rate limiting (v2).
