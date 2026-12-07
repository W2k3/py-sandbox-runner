# 14. Optional gVisor runtime (v2)

Status: accepted (2026-12-05)

## Context
With Docker's default runtime (runc) the sandboxed code talks to the host kernel
directly. Seccomp shrinks that surface (ADR 0004), but a bug in any syscall still
allowed is a container escape. gVisor's `runsc` puts a user-space kernel (the
Sentry) between the code and the host; only a small, filtered set of host syscalls
is used by gVisor itself. Firecracker microVMs give a stronger boundary still, but
need KVM and a different orchestration model than the Docker SDK, so they stay
future work.

## Decision
- `SANDBOX_RUNTIME` (default unset = runc) is passed to Docker as `runtime=` for
  every sandbox. All other controls (no network, read-only root, cgroup limits,
  dropped capabilities, seccomp profile, non-root user) apply unchanged: gVisor is
  an extra layer, not a replacement.
- **Fail fast**: `/readyz` and start-up check `docker info` → `Runtimes`. If the
  configured runtime is not installed the service refuses to start rather than
  silently falling back to runc.
- runsc is installed with `--oci-seccomp`, so our seccomp profile is also enforced
  inside gVisor (it is ignored otherwise).
- CI job `adversarial-gvisor` runs the whole hostile suite with
  `SANDBOX_RUNTIME=runsc`. It is **non-blocking** while differences are catalogued
  (expected candidates: cgroup `memory.peak` visibility, errno for denied calls,
  start-up latency). Each confirmed difference gets a test adjustment or a note
  here; then the job becomes blocking.
- gVisor is pinned to a dated release (`20261130.0`) and its tarball's SHA-512 is
  committed in the workflow, so a tampered download fails (a checksum fetched from
  the same server would only catch corruption). Upgrades are a reviewed diff.
  Releases now ship as `gvisor.tar.bz2` (runsc + `gvisor-bin/` helpers); the old
  `release/latest/<arch>/runsc` URL returns 404.

## Consequences
- Higher start-up and syscall cost; re-run the k6 `cold` scenario before enabling
  it in production and re-derive `MAX_CONCURRENCY` (ADR 0009).
- Requires Linux hosts where the operator can install runsc; not available in
  Colima/Docker Desktop without changing the VM's daemon config.

## Findings from the first gVisor CI run (2026-12-06)
48 of 58 adversarial tests passed unchanged, including every seccomp and network
test. The 10 differences, none an isolation failure:

| Behaviour | runc | gVisor | Test now |
|---|---|---|---|
| `memory.max`, `pids.max` inside the sandbox | visible | empty (host cgroup hidden) | skipped under gVisor; OOM behaviour test still passes |
| `/sys/class/net` | `['lo']` | not populated | uses `socket.if_nameindex()` for both runtimes |
| write outside `/tmp` | EROFS (30) | EACCES (13) | either accepted under gVisor |
| `/tmp` options | `noexec,nosuid,nodev` | `nodev` not listed (no host devices) | `noexec,nosuid` required under gVisor |
| fork bomb / 100 forks | fork fails with EAGAIN, parent continues | run ends with no output, exit 2 | containment asserted (ends by deadline, cleaned up, host healthy) |

The fork-bomb difference is not yet explained. Hypothesis: Docker's `pids_limit`
also counts gVisor's own host threads, so the limit starves gVisor itself rather
than refusing one fork inside the sandbox. A CI step publishes fork counts under
`--pids-limit` 64 / 256 / 1024 as public notices; the outcome decides whether
gVisor deployments need a different `pids_limit`. The job stays non-blocking until
then.
