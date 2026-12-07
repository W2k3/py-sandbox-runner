# 5. Telemetry: memory peak, duration, output truncation

Status: accepted (2026-12-05)

## Memory peak: cgroup v2 `memory.peak`, read inside the container
Measured on Docker 29 / cgroup v2:
- Stats API: no `max_usage` on cgroup v2, only a point-in-time `usage`
  (reported 4 MiB during a 50 MiB allocation) and **nothing** after exit.
- `memory.peak`: exact high-water mark (54.5 MiB for a 50 MiB allocation, the rest
  being the interpreter).

So the command runs inside a tiny `sh` wrapper (`telemetry.with_memory_probe`):
it runs the user argv (`"$@"`), then reads `memory.peak` and prints a marker as the
last stderr line, using builtins only (works even when a fork bomb has used every pid).
The executor strips that line.

- `memory_peak_bytes` is `null` after a timeout (the wrapper is killed with the run).
- The value comes from inside the sandbox, so code could fake its *own* number; it
  cannot affect other runs or any control. It is telemetry, not enforcement.
- It includes the interpreter's own memory (Python's baseline is about 8–10 MiB).

## Duration
`duration_ms` = wall time from container start (after `containers.run` returns) to
exit or kill, via `time.perf_counter()`. Container creation is excluded; k6 measures
end-to-end latency (Phase 9).

## Output: head-only cap with flags, no text injected
- Each stream capped at `max_output_bytes` (64 KiB). The **head** is kept;
  `stdout_truncated` / `stderr_truncated` tell the client. No marker text is added
  to the output, so machine-readable output (JSON) is never corrupted.
- Logs are **streamed** and reading stops at the cap, so the executor's memory is
  bounded no matter how much the code prints.
- Docker's own log file is capped per container (`json-file`, `max-size=4m`,
  `max-file=2`, so at most 8 MiB) so a flood cannot fill the host disk. Trade-off:
  if a run prints more than 4 MiB, the daemon rotates and the returned head starts
  at a rotation point. v2 fix: with `max-file=1` a kill just after a rotation left
  a nearly empty file, so a flood could return less than the cap with
  `stdout_truncated=false` (a flaky `test_output_flood_is_contained`). Keeping one
  rotated file guarantees at least 4 MiB is readable.
- A multi-byte UTF-8 character cut by the cap is dropped; invalid bytes become U+FFFD.
- v2: the probe also reports the cgroup's `oom_kill` counter (`memory.events`) on the
  same line, `__SANDBOX_MEMORY_PEAK__=<peak>:<oom_kills>`. A run is `oom_killed` if
  that counter is non-zero **or** Docker's `State.OOMKilled` is set: Docker's flag
  comes from an event that can be processed after the exit, and CI once reported a
  kernel OOM kill (exit 137, peak = limit) as `completed`.
