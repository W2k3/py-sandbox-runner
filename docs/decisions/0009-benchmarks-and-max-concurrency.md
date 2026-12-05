# 9. Benchmarks, SLOs and max_concurrency

Status: accepted (2026-12-05)

## Environment
Apple M2 (8 cores, 16 GB), macOS 27.2.1; Docker 29.5.2 in a Colima VM with
**2 vCPU, 1.9 GiB**, kernel 6.8, cgroup v2. Sandbox limits at defaults. k6 2.1.0.
Raw k6 summaries: `loadtest/results/` (not committed).

## Results
| Scenario | Concurrency | Req/s (all) | 429 | Successful runs/s | p50 | p95 | p99 |
|---|---|---|---|---|---|---|---|
| Cold start, 1 VU × 60 | 4 | 11.4 | 0% | 11.4 | 85 ms | 118 ms | 126 ms |
| Ramp 1→50 VUs, 2 min | 2 | 54.4 | 66.1% | 18.4 | 575 ms | 611 ms | 623 ms |
| Ramp 1→50 VUs, 2 min | **4** | 52.1 | 58.5% | **21.6** | 639 ms | 700 ms | 733 ms |
| Ramp 1→50 VUs, 2 min | 8 | 46.7 | 51.6% | 22.6 | 785 ms | 898 ms | 937 ms |
| Hostile mix, 20 VUs, 1 min | 4 | 29.8 | 91.7% | 2.5 | 598 ms | 659 ms | 678 ms |

Latency columns are for successful (`200`) normal requests, end to end. For trivial
code the sandbox itself runs ~18 ms; the rest of the cold ~85 ms is container
create/start/remove. Under load, most latency is the up-to-0.5 s wait for a slot.
No request failed, all checks passed, and **0 containers were left** after every run.

## Decisions
- **`MAX_CONCURRENCY=4`** (default). c8 adds only 5% throughput for +28% p95 latency
  and doubles in-sandbox run time (CPU contention). Rule of thumb:
  `max_concurrency ≈ host vCPUs ÷ CPU per sandbox` (2 ÷ 0.5 = 4).
- **SLOs (this laptop)**: cold p95 < 300 ms; p95 < 1 s under load for admitted requests;
  < 1% failed requests (429 excluded, it is designed back-pressure).

## Finding: capacity exhaustion by hostile code
In the hostile mix, infinite loops hold a slot for the full 5 s deadline, so 20%
hostile traffic pushed the 429 rate to 92%. Isolation held (admitted normal requests
kept p95 659 ms, same as without attacks), but **availability for other users drops**.
Mitigations for v2: per-client rate limits / fair queueing, a shorter default deadline,
or a separate slot pool per client.

## Not in CI
k6 needs a stable machine to be meaningful; shared CI runners are noisy. Run it
manually before releases (`loadtest/run_bench.sh <scenario> <concurrency>`); a nightly
scheduled job on a dedicated runner is possible later.
