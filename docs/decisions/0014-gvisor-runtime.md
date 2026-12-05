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
