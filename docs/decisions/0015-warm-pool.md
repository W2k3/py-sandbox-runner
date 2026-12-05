# 15. Warm pool of single-use containers (v2)

Status: accepted (2026-12-06)

## Context
A cold run (`print(1)`, Colima, p50 of 30) spends its time in Docker:

| create | start | wait (python runs) | logs | remove | total |
|---|---|---|---|---|---|
| 14.2 ms | 40.4 ms | 18.8 ms | 3.0 ms | 6.4 ms | 82.6 ms |

Create + start is two thirds of the latency, but the code was baked into the
container's command, so nothing could be prepared before the request arrived.

## Decision
- **Warm, still single-use.** `POOL_SIZE` (default 0 = off, max 16) containers per
  language are created and started ahead of time, running a launcher that blocks
  on stdin: `code=$(cat) && exec "$@" "$code"`. The interpreter argv
  (`python -I -u -c`) arrives as positional parameters and the code as one argv
  string, never spliced into shell text. A request takes one container, writes the
  code to its stdin, closes it, and from there the normal path runs (deadline,
  OOM check, capped output, **removal**). A container never runs a second request.
- **Same controls by construction**: cold and warm containers are built by one
  function (`_container_kwargs`); a unit test asserts only command, `stdin_open`,
  labels and `detach` differ.
- **`create()` + `start()`, not `run(detach=True)`**: docker-py sets `StdinOnce` only
  without `detach`; without it the daemon never closes the container's stdin and
  the launcher waits forever (found by the real-Docker tests, not the mocks).
- **Deadline counts from code delivery**, not from container start.
- **Only default limits use the pool** (warm containers were created with them);
  per-request limits take the cold path.
- **Never fails a request**: if delivery fails the container is removed and the run
  goes cold. Refill errors are logged and retried every 5 s.
- **Shutdown**: `close_pool` stops the refill thread and removes idle containers; a
  container finished while closing is removed, not pooled; `remove_leftovers`
  catches anything after a crash (warm containers carry `app=sandbox-runner`).
- Side benefit: the code is no longer visible in `docker inspect` (Config.Cmd).

## Results (Colima, `execute()` end to end, p50 / p95 of 30)
- `POOL_SIZE=0`: 83.4 / 116.3 ms. `POOL_SIZE=2`: 44.8 / 63.9 ms (−46% p50).

## Consequences
- Idle containers hold a few MB each (`sh` + `cat`) and count against nothing
  else; `POOL_SIZE × 2` languages of them exist at all times.
- Under sustained load the pool drains and refills compete with cold runs for the
  daemon, so the gain is for bursty or moderate traffic. Re-run k6 before raising
  `MAX_CONCURRENCY` (ADR 0009).
- After a sandbox image rebuild, idle containers still use the old image until
  taken; restart the service to flush them.
- `memory_peak_bytes` includes the launcher's few hundred KiB.
