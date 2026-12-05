py-sandbox-runner is an Isolated Execution Runtime for Untrusted AI Generated Code

Autonomous AI agents frequently generate and run arbitrary Python or Bash code to analyze data, verify math and automate workflows. Executing untrusted LLM output directly on an application host exposes the server to data exfiltration, fork bombs, privilege escalation and lateral network attacks.

py-sandbox-runner is a lightweight high concurrency execution engine built with Python (FastAPI) and the Docker SDK that runs untrusted code inside hardened, single use Linux containers enforcing strict kernel level isolation and returning structured execution telemetry in milliseconds.

Core Security & Isolation Controls
Zero Network Access (network_mode="none"): Eliminates outbound HTTP/DNS exfiltration and internal LAN scanning from inside the sandbox.

Kernel Resource Enforcement (cgroups): Caps CPU quota (0.5 vCPU), memory ceiling (128 MB and swap disabled) and process count (pids_limit=64) to neutralize fork bombs and memory exhaustion attacks.

Immutable Filesystem (read_only=True): Mounts the container root filesystem as read only, permitting temporary writes strictly inside a volatile 16 MB in memory tmpfs /tmp volume.

Privilege & Syscall Hardening: Drops all Linux capabilities (cap_drop=["ALL"]), blocks privilege escalation (no-new-privileges), runs as unprivileged nobody (UID 65534) and applies a custom seccomp profile.

Deterministic Wall Clock Teardown: Enforces a strict 5-second execution deadline; any hung process is killed and force-removed (container.remove(force=True)) with zero lingering artifacts.

Architecture & Deliverables
Execution API (POST /v1/execute): Async FastAPI service accepting Python or Bash payloads and returning stdout, stderr, exit code, execution duration, memory peak and termination reason (completed, timeout and oom_killed).

Interactive Web Playground: Browser based sandbox UI allowing users to run test scripts including simulated fork bombs, infinite loops and outbound network probes and inspect real time enforcement logs.

Verification & Load Benchmarks: Automated pytest adversarial security suite paired with k6 concurrency load tests measuring container cold start latency and throughput.

TODO
- [x] M0 Repo setup (venv, pre-commit, .gitignore, CHANGELOG)
- [ ] M1 Skeleton: layout, pyproject.toml, config.py, models.py + unit tests
- [ ] M2 Minimal executor: network off, timeout, guaranteed teardown
- [ ] M3 Full hardening: memory, pids, CPU, read-only FS, tmpfs, caps, UID, no-new-privileges, seccomp
- [ ] M4 Telemetry: memory peak, duration, OOM detection, output truncation
- [ ] M5 API: /v1/execute, health endpoints, concurrency cap (429)
- [ ] M6 CI on GitHub Actions
- [ ] M7 Web playground
- [ ] M8 JSON diagnostic + audit logging
- [ ] M9 k6 benchmarks with measured numbers
- [ ] M10 Release v0.1.0
