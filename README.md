# py-sandbox-runner

**An isolated execution runtime for untrusted, AI-generated Python and Bash code.**

Autonomous AI agents often generate and run code to analyse data, check maths and
automate workflows. Running untrusted LLM output directly on an application host
exposes the server to data exfiltration, fork bombs, privilege escalation and
lateral network attacks.

py-sandbox-runner is a small FastAPI service built on the Docker SDK. It runs each
snippet in a **hardened, single-use Linux container**, returns structured telemetry,
and destroys the container afterwards. Every isolation control is proven by an
automated adversarial test.

- Measured on a laptop: **85 ms median / 118 ms p95** end to end for a trivial run
  (create, run, collect, destroy). See [Benchmarks](#benchmarks).
- Built following *The Hitchhiker's Guide to Python* (Reitz & Schlusser).

## Contents
[Quickstart](#quickstart) · [API](#api) · [Isolation controls](#isolation-controls) ·
[Architecture](#architecture) · [Threat model](#threat-model) ·
[Benchmarks](#benchmarks) · [Limitations](#limitations-and-residual-risk) ·
[Deployment](#deployment) · [Development](#development) · [TODO](#todo) · [License](#license)

## Quickstart

Requirements: Python 3.12, Docker (Docker Desktop or Colima on macOS; Docker Engine
with cgroup v2 on Linux).

```bash
# 1. Build the sandbox image
docker build -t sandbox-runner/python:0.1.0 sandbox-image/

# 2. Install (uv recommended; plain pip works too)
uv sync                     # or: python -m venv .venv && .venv/bin/pip install -e .

# 3. Run the API on http://127.0.0.1:8000
uv run uvicorn --factory sandbox_runner.api:app_from_env
```

Open **http://127.0.0.1:8000/** for the playground: pick an attack preset (fork bomb,
infinite loop, memory hog, network probe, disk write, privilege check, output flood),
run it, and see which control stopped it. API docs are at `/docs`.

## API

```http
POST /v1/execute
Content-Type: application/json

{"language": "python", "code": "print(sum(range(10)))"}
```

```json
{
  "run_id": "5954371e9a1344ac86315a398e7a15bd",
  "stdout": "45\n",
  "stderr": "",
  "exit_code": 0,
  "duration_ms": 23,
  "memory_peak_bytes": 4575232,
  "termination_reason": "completed",
  "stdout_truncated": false,
  "stderr_truncated": false
}
```

| Field | Meaning |
|---|---|
| `language` | `python` or `bash` |
| `code` | 1 byte to 64 KiB of UTF-8, no NUL bytes |
| `termination_reason` | `completed` (exited by itself, any exit code), `timeout` (killed at the 5 s deadline), `oom_killed` (hit the memory limit), `error` (infrastructure failure) |
| `exit_code` | process exit code; `null` after a timeout |
| `duration_ms` | wall time from container start to exit |
| `memory_peak_bytes` | cgroup v2 `memory.peak`; `null` after a timeout |
| `*_truncated` | output over 64 KiB per stream was cut (head kept) |

| Status | When |
|---|---|
| 200 | the code ran, including `timeout` and `oom_killed`: the sandbox did its job |
| 401 | `API_KEYS` is set and the `Authorization: Bearer <key>` header is missing or wrong |
| 413 | body larger than `MAX_REQUEST_BYTES` |
| 422 | invalid input (the error never echoes your input back) |
| 429 | over your per-client share or rate limit, or all slots busy; retry after `Retry-After` |
| 503 | `termination_reason = error`: Docker or the image is unavailable |

**Live output:** `POST /v1/execute/stream` takes the same body and returns Server-Sent
Events: `stdout` / `stderr` events (`{"text": ...}`) as output arrives, then one `result`
event ([ADR 0013](docs/decisions/0013-streaming-output.md)).

Other endpoints: `GET /healthz` (liveness), `GET /readyz` (Docker reachable and image
present), `GET /metrics` (Prometheus; [ADR 0012](docs/decisions/0012-prometheus-metrics.md)), `GET /` (playground), `GET /docs` (step-by-step guide with curl/Python/JavaScript examples, then the themed API reference with try-it-out and an Authorize button), `GET /openapi.json`.

Configuration (environment variables): `SANDBOX_IMAGE`, `SANDBOX_RUNTIME` (unset = runc;
`runsc` = gVisor, ADR 0014), `POOL_SIZE` (0 = off; warm single-use containers per
language, ADR 0015), `SECCOMP_PROFILE`,
`MAX_CONCURRENCY` (default 4), `QUEUE_TIMEOUT_S` (0.5), `MAX_REQUEST_BYTES` (128 KiB),
`LOG_LEVEL` (INFO), `LOG_RAW_CODE` (false), `API_KEYS` (`client_id:key,...`; unset =
auth off), `PER_CLIENT_CONCURRENCY` (2), `RATE_LIMIT_PER_MINUTE` (60), `RATE_LIMIT_BURST` (10).

```bash
curl -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
     -d '{"language":"bash","code":"echo hi"}' http://127.0.0.1:8000/v1/execute
```

## Isolation controls

| Control | Setting | Stops | Proven by |
|---|---|---|---|
| No network | `network_mode="none"` (only `lo`) | data exfiltration, DNS, LAN scanning | `test_network_isolation.py` |
| Process limit | `pids_limit=64` | fork bombs | `test_fork_bomb_is_contained_by_pids_limit` |
| Memory limit | `mem_limit=128m`, `memswap_limit=128m` (swap off) | memory exhaustion | `test_memory_hog_reports_oom_killed` |
| CPU quota | `nano_cpus` = 0.5 vCPU | CPU starvation of the host | `test_cpu_quota_respected_by_busy_loop` |
| Deadline | 5 s wall clock, then kill + `remove(force=True)` | hangs, infinite loops | `test_infinite_loop_terminated_with_timeout_reason` |
| Read-only root FS | `read_only=True` | persistence, tampering | `test_write_outside_tmp_raises_read_only_error` |
| Scratch space | 16 MiB `tmpfs` at `/tmp`, `noexec,nosuid,nodev` | disk filling, running dropped binaries | `test_tmp_write_over_16mb_fails`, `test_executing_file_from_tmp_is_denied` |
| Unprivileged user | UID/GID 65534 (`nobody`), setuid bits stripped from image | privilege escalation | `test_runs_as_nobody`, `test_no_setuid_binaries_exist` |
| No capabilities | `cap_drop=["ALL"]` | kernel-level privileged operations | `test_no_capabilities_present` |
| No new privileges | `no-new-privileges` | setuid/file-capability escalation | `test_no_new_privileges_flag_is_set` |
| Syscall filter | seccomp: Docker default + 14 denials (`ptrace`, `mount`, `unshare`, `setns`, `bpf`, `keyctl`, `userfaultfd`, `personality`, …) | kernel attack surface | `test_seccomp.py` |
| Output cap | 64 KiB per stream, streamed; Docker log file capped at 4 MiB | output flooding | `test_output_flood_is_contained` |
| Teardown | context manager always force-removes; leftovers removed at start-up and shutdown | zombie containers | `test_teardown.py` + a leak check after **every** test |
| API back-pressure | concurrency semaphore → 429; body size cap → 413 | API overload | `test_returns_429_when_capacity_exhausted` |
| Authentication | API keys (SHA-256 digests, constant-time compare) → 401 | anonymous use | `test_missing_key_is_401` |
| Fair share | per-client concurrency share + token-bucket rate limit → 429 | one client starving others | `test_attacker_at_its_share_does_not_block_another_client`, k6 `fair` |

> **On macOS** the Linux controls (seccomp, cgroups, pids) run inside Docker's Linux
> VM (Docker Desktop or Colima). CI on a real Linux kernel (GitHub Actions
> `ubuntu-latest`) is the authoritative check for the adversarial suite.

## Architecture

```mermaid
flowchart LR
    C[Client / agent / browser] -->|POST /v1/execute| A[FastAPI app]
    A --> S{Semaphore<br/>MAX_CONCURRENCY}
    S -->|no slot in 0.5 s| R[429 Too Many Requests]
    S -->|slot| T[Worker thread]
    T --> E[Executor]
    E -->|Docker SDK| D[Docker daemon]
    D --> X[Ephemeral container<br/>no network · read-only · nobody<br/>cgroup limits · seccomp]
    X -->|stdout, stderr, exit, memory.peak| E
    E -->|ExecuteResult| A
    E -.->|remove force=True| D
```

Imports go one way: `api → executor → telemetry / config / models`. The executor
knows nothing about HTTP; the API never imports the Docker SDK.

| Module | Role |
|---|---|
| `config.py` | `SandboxLimits` (frozen) and env-driven `Settings` |
| `models.py` | `ExecuteRequest`, `ExecuteResult`, `Language`, `TerminationReason` |
| `executor.py` | container launch with every control, deadline, guaranteed teardown |
| `telemetry.py` | memory-peak probe, output capping, UTF-8-safe decoding, timing |
| `api.py` | FastAPI app factory, concurrency cap, health checks, audit log |
| `logging_config.py` | JSON logs to stdout |
| `api_docs.py` | OpenAPI description, documented errors and the `/docs` security policy (page: `static/docs.html`) |
| `static/` | the playground and API-reference theme (plain HTML/CSS/JS, strict CSP; DM Serif Display and DM Sans fonts self-hosted under SIL OFL) |

Design decisions are recorded in [`docs/decisions/`](docs/decisions/).

## Threat model

| Threat | Example | Control |
|---|---|---|
| Data exfiltration | `urlopen("http://evil")`, DNS lookup | no network |
| LAN scanning | `socket.connect(("10.0.0.1", 22))` | no network |
| Fork bomb | `:(){ :\|:& };:` | pids limit |
| Memory exhaustion | `b"x" * 10**9` | memory limit, swap off |
| CPU starvation | `while True: pass` | CPU quota + deadline |
| Disk filling / persistence | writes to `/`, `/etc` | read-only root, 16 MiB tmpfs |
| Running dropped binaries | write ELF to `/tmp`, execute | `noexec` tmpfs |
| Privilege escalation | setuid, `sudo`, capabilities | nobody, no caps, no-new-privileges |
| Dangerous syscalls | `ptrace`, `mount`, `unshare`, `keyctl` | seccomp |
| Hanging process | `sleep 9999` | deadline + force remove |
| Output flooding | `while True: print("x"*1000)` | output cap, log size cap |
| API overload | 1,000 concurrent requests | semaphore → 429, body cap → 413 |
| XSS via output in the playground | `print("<img onerror=…>")` | output rendered as text only, strict CSP |

## Benchmarks

Measured with k6 on an Apple M2 laptop; Docker 29.5 in a Colima VM with **2 vCPU and
1.9 GiB**; default limits. Full method and numbers: [ADR 0009](docs/decisions/0009-benchmarks-and-max-concurrency.md).

| Scenario | Successful runs/s | p50 | p95 | p99 |
|---|---|---|---|---|
| Cold start (1 user, sequential `print("hi")`) | 11.4 | 85 ms | 118 ms | 126 ms |
| Ramp to 50 users, `MAX_CONCURRENCY=4` | 21.6 | 639 ms | 700 ms | 733 ms |
| Hostile mix (20% infinite loops, 10% fork bombs), 20 users | 2.5 | 598 ms | 659 ms | 678 ms |

- The sandboxed code itself takes ~18 ms for `print("hi")`; the rest is container
  create/start/remove. Under load most latency is waiting for a slot.
- `MAX_CONCURRENCY=4` was chosen from the data: 8 slots gave only 5% more throughput
  for 28% higher p95 on this 2-vCPU VM (4 × 0.5 vCPU = 2 vCPU).
- No request failed and no container was left behind in any run.

Run them yourself: `loadtest/run_bench.sh cold 4` (scenarios: `cold`, `ramp`, `hostile`).

## Limitations and residual risk

- **Shared kernel.** Containers share the host kernel; a kernel exploit could escape.
  Seccomp, no capabilities and an unprivileged user shrink that surface but do not
  remove it. v2 adds optional **gVisor** (`SANDBOX_RUNTIME=runsc`), a user-space kernel
  in between ([ADR 0014](docs/decisions/0014-gvisor-runtime.md)); **Kata Containers** or
  **Firecracker** microVMs remain future work.
- **Capacity exhaustion** (fixed in v2 for a single client). One attacker key with
  15 parallel users used to lock out 66% of honest requests; with per-client fair
  share it is 0% ([ADR 0011](docs/decisions/0011-authentication-and-fair-share.md)).
  Many attacker keys still add up: control who gets keys.
- **Authentication is off unless `API_KEYS` is set** (a warning is logged). Always
  set keys before exposing the service beyond `127.0.0.1`.
- **Memory peak is self-reported** by a wrapper inside the sandbox; code can fake its
  *own* number (it cannot affect other runs). It is telemetry, not enforcement.
- **Large output.** Beyond Docker's 4 MiB per-run log cap the daemon rotates, so the
  returned 64 KiB head may come from the later part of the output.
- One API instance per Docker daemon (start-up cleanup removes all sandbox containers).
- Standard library only inside the sandbox; no package installs (network is off).

## Deployment

The service needs access to the Docker daemon. **Access to the Docker socket is
root-equivalent on the host**: anyone who controls the API process can start a
privileged container. Run it only where you would trust it with that, publish it on
`127.0.0.1`, and never expose it to the internet without authentication.

An optional container image for the API is provided (non-root user 10001, read-only
root, no capabilities, given only the socket's group):

```bash
docker build -t sandbox-runner/python:0.1.0 sandbox-image/
DOCKER_GID=$(stat -c %g /var/run/docker.sock) docker compose up --build   # on Linux
```

On Colima the socket's group inside the VM is 991 (the compose default).

## Development

```bash
uv sync                          # dev dependencies included
uv run pre-commit install        # ruff, mypy --strict, unit tests on every commit
uv run pytest tests/unit         # fast, Docker mocked (< 1 s)
uv run pytest -m docker          # adversarial suite against real Docker
```

- `tests/unit`: Docker mocked with `unittest.mock`; 100% coverage of `executor.py`.
- `tests/adversarial`: real containers; each test attacks one control. A fixture
  fails any test that leaves a container behind. Skipped cleanly if Docker is down.
- CI (GitHub Actions): lint, unit (coverage gate 90%), adversarial on Ubuntu,
  pip-audit and trivy. Actions are pinned to commit SHAs.
- The seccomp profile is generated: `python sandbox-image/build_seccomp.py`.

## TODO
- [x] M0 Repo setup (venv, pre-commit, .gitignore, CHANGELOG)
- [x] M1 Skeleton: layout, pyproject.toml, config.py, models.py + unit tests
- [x] M2 Minimal executor: network off, timeout, guaranteed teardown
- [x] M3 Full hardening: memory, pids, CPU, read-only FS, tmpfs, caps, UID, no-new-privileges, seccomp
- [x] M4 Telemetry: memory peak, duration, OOM detection, output truncation
- [x] M5 API: /v1/execute, health endpoints, concurrency cap (429)
- [x] M6 CI on GitHub Actions
- [x] M7 Web playground
- [x] M8 JSON diagnostic + audit logging
- [x] M9 k6 benchmarks with measured numbers
- [x] M10 Release v0.1.0
- [x] v2: API-key authentication and per-client rate limiting / fair share
- [x] v2: Prometheus `/metrics`
- [x] v2: streaming output (SSE)
- [x] v2: optional gVisor runtime (`SANDBOX_RUNTIME=runsc`)
- [x] v2: warm pool of single-use containers (`POOL_SIZE`)
- [x] Release v0.2.0
- [ ] Firecracker / Kata microVM isolation

## License

MIT. See [LICENSE](LICENSE).
