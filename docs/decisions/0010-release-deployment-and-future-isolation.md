# 10. Versioning, release, deployment and isolation upgrade path

Status: accepted (2026-12-05)

## Versioning and release
- **SemVer**. `0.x` while the HTTP API may still change; breaking API changes bump
  the minor version until 1.0. The sandbox image tag follows the package version.
- Single source of truth: `__version__` in `src/sandbox_runner/__init__.py`
  (read by hatch). CHANGELOG follows Keep a Changelog; releases are git tags `vX.Y.Z`.
- Release steps: CI green on the branch → merge to `main` → bump version and
  CHANGELOG → `uv build` → smoke-test the wheel in a clean venv → tag and push.
- PyPI: publish to **TestPyPI first** (Ch 6), then PyPI, with
  `uv publish --publish-url https://test.pypi.org/legacy/`. Needs a token; not
  automated in v0.1.0.

## Deployment
Docker-socket access is root-equivalent on the host (README "Deployment"). The
optional API image runs as UID 10001 with only the socket's group, a read-only
root, no capabilities and no-new-privileges, published on 127.0.0.1.

## Isolation upgrade path (future)
1. **gVisor** (`--runtime=runsc`): user-space kernel; same Docker API, so the
   executor only needs a `runtime` setting. Lowest-effort big win.
2. **Kata Containers**: lightweight VM per container, also via an OCI runtime.
3. **Firecracker microVMs**: strongest isolation, needs its own orchestration.
Each must pass the existing adversarial suite unchanged before adoption.
