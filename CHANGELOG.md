# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed
- Light and dark mode on both pages. The system setting is followed until the
  sun/moon button in the nav picks one, which is remembered. Code windows and
  the terminal stay dark in both modes.
- Light mode is firmer: white page and cards, bands in the logo's mist
  (`#e4f0f1`), stronger borders and darker text; the FAQ cards get a closed
  frame with a brand-coloured top edge instead of fading out.
- Status codes and run results are plain text everywhere: no coloured chips
  behind `200`, `401`, `503` and so on (the step 7 status table, the response
  windows, running text) and no per-reason colours on `completed`, `timeout`, `oom_killed` or
  `error` in the guide and the playground record.
- Light mode is firmer: white page and cards, bands in the logo's mist
  (`#e4f0f1`), stronger borders and darker text; the FAQ cards get a closed
  frame with a brand-coloured top edge instead of fading out.
- Status codes and run results are plain text everywhere: no coloured chips
  behind `200`, `401`, `503` and so on (the step 7 status table, the response
  windows, running text) and no per-reason colours on `completed`, `timeout`, `oom_killed` or
  `error` in the guide and the playground record.
- `/docs` "Handle errors and limits": the status table is now three cards, one
  per case ("It ran", "Fix the request", "Wait, then retry"). Each status code
  sits on a coloured chip with what it means and what to do. Lavender with white
  rows in light mode, deep indigo in dark mode.
- `/docs` is now a step-by-step guide (start the server, check readiness,
  authenticate, first run, reading the result, streaming, errors and retries,
  the interactive console) with curl, Python and JavaScript tabs, copy buttons,
  limits and a sticky table of contents, followed by the themed Swagger UI. The
  page is a static file (`static/docs.html`); every code example was run
  against a live server.
- Playground: no placeholder dashes. Result tiles start at `0`, "Stopped by"
  reads "No limit reached" for a normal run, a killed run shows its exit code as
  "None (killed)" and unmeasured memory as "Not measured". The hero pill is gone.
- Branding: the Botanu Inc. emblem replaces the shield logo in the nav, footer
  and favicon. The playground nav no longer has a
  separate "Docs" button (API Reference is already in the menu).
- `/docs` look: split hero with a request/response window, feature cards,
  "Endpoints at a glance", a timeline joining the steps, macOS-style code
  windows with syntax highlighting, and a closing call to action.
- New visual language for both pages, built around how a visitor decides to
  trust the runner: the promise and a three-step "how a run works", attack cards
  (the chosen one turns solid teal), a console with a teal brief, the editor and
  a black verdict panel that says in plain words what happened and which limit
  stepped in ("Attack contained", "Attack stopped"), the session record, the
  eight layers, and the questions developers ask before integrating. Display
  serif (DM Serif Display) with a geometric sans (DM Sans), one teal accent on
  navy, square buttons, angled section bands, a light footer; no gradients,
  glows or emoji icons. Inter and Poppins were removed.
- Colours now come from the Botanu logo: solid blocks (buttons, the chosen
  attack, the brief, the closing call to action, the footer) are the logo's
  mist (#e4f0f1) with its slate teal (#375d69) as ink; text and lines use the
  same teal lifted for dark backgrounds (#8cc4d2); dark surfaces are tinted to
  match. Code windows keep their terminal look (red/yellow/green buttons).

## [0.2.0] - 2026-12-07

Second release (v2): access control, observability, live output, stronger
isolation and lower latency. Defaults are unchanged (no auth unless `API_KEYS`,
pool off, runc), so v0.1.0 clients keep working; only `/redoc` was removed.

### Added
- API-key authentication (`API_KEYS`, `Authorization: Bearer`), 401 before
  validation; keys stored as SHA-256 digests, constant-time comparison.
- Per-client fair share (`PER_CLIENT_CONCURRENCY`, default 2) and token-bucket
  rate limit (`RATE_LIMIT_PER_MINUTE` 60, `RATE_LIMIT_BURST` 10), 429 + Retry-After.
  Honest clients refused under attack: 66% → 0% (ADR 0011).
- `client_id` in audit and rejection logs; API key field in the playground.
- k6 `fair` scenario (one attacker key vs five honest keys).
- Prometheus `GET /metrics`: runs by reason, run duration and memory histograms,
  rejections, auth failures, slot gauges; per-app registry, no client labels (ADR 0012).
- Live output: `POST /v1/execute/stream` (Server-Sent Events) and a Stream toggle
  in the playground; memory-peak marker filtered at any chunk boundary (ADR 0013).
- Optional gVisor isolation: `SANDBOX_RUNTIME=runsc`; readiness fails if the runtime
  is not installed; CI job runs the adversarial suite under gVisor and is
  blocking. Known differences (hidden cgroup files, no memory peak, fork bombs end
  the whole sandbox, single writes over 64 KiB are cut) are in ADR 0014.
- Warm pool (`POOL_SIZE`, default off): pre-started single-use containers receive
  the code on stdin; `execute()` p50 83 → 45 ms; code no longer in `docker inspect`
  (ADR 0015).
- CI publishes failing adversarial tests as annotations (readable without login).
- Redesigned playground: dark theme with Inter and Poppins (self-hosted, SIL OFL),
  attack preset grid, editor window, live sandbox-status pill, isolation-controls
  section; same strict CSP and text-only output rendering.
- New API reference at `/docs`: header and quick start, plus a themed Swagger UI
  pinned to 5.36.0 with Subresource Integrity and its own CSP. The OpenAPI schema
  now documents bearer auth (Authorize button), every error code with examples,
  the `Retry-After` header, and example requests and results. ReDoc is disabled.

### Removed
- ReDoc at `/redoc`; the themed `/docs` reference replaces it.

### Fixed
- An OOM kill could be reported as `completed` when Docker's `OOMKilled` event
  arrived late; the cgroup's own `oom_kill` counter is now read too (ADR 0005).
- An output flood killed right after Docker rotated its log could return less than
  the 64 KiB cap with `stdout_truncated=false`; the log now keeps one rotated file
  (`max-file=2`, ADR 0005).

## [0.1.0] - 2026-12-05

First release.

### Added
- Repository setup: Python 3.12 pin (`.python-version`), `.gitignore`,
  pre-commit hooks (ruff, mypy, unit tests), this changelog.
- Project skeleton: `pyproject.toml` (src layout, uv lock), `SandboxLimits` and
  env-driven `Settings`, request/result models with validation, unit tests.
- Minimal executor: single-use container with `network_mode="none"`, wall-clock
  deadline (kill + `timeout`), guaranteed `remove(force=True)` teardown.
- Sandbox image (`python:3.12-slim` pinned by digest, setuid bits stripped,
  apt/dpkg/su removed, runs as UID 65534).
- Adversarial tests (real Docker) for network isolation and teardown, with an
  autouse leaked-container check; mocked executor unit tests.
- Full hardening: read-only root FS, 16 MiB noexec/nosuid/nodev tmpfs at /tmp,
  128 MiB memory with swap disabled, 0.5 vCPU, 64 pids, `cap_drop=ALL`, UID
  65534, `no-new-privileges`, custom seccomp profile (Docker default + 14
  denials, generated by `sandbox-image/build_seccomp.py`). Each control has an
  adversarial test; a unit test asserts every option is passed to Docker.
- OOM detection (`termination_reason = "oom_killed"`).
- Telemetry: exact memory peak from cgroup v2 `memory.peak`, run duration,
  streamed head-only output cap (64 KiB per stream) with truncation flags,
  Docker log file capped at 4 MiB per container (ADR 0005).
- HTTP API (`uvicorn --factory sandbox_runner.api:app_from_env`): `POST /v1/execute`,
  `/healthz`, `/readyz`, `/docs`; concurrency cap with 429 + Retry-After; 413 body
  limit; 503 for infrastructure errors; start-up fail-fast and leftover cleanup
  (ADR 0006).
- GitHub Actions CI: lint (ruff, mypy strict), unit tests with 90% coverage gate,
  adversarial suite on a real Linux kernel, pip-audit + trivy security scan.
- Web playground at `/`: eight attack presets, result panel with termination
  badge, session enforcement log; output rendered as text only, strict CSP.
- JSON logging to stdout: one audit record per run (code SHA-256, never raw code
  unless `LOG_RAW_CODE=true`) and diagnostic logs (ADR 0008).
- k6 load tests (cold start, ramp, hostile mix) and `loadtest/run_bench.sh`;
  measured results and the `MAX_CONCURRENCY=4` choice in ADR 0009.

### Security
- Sandbox image applies Debian security updates at build time (fixes 7 HIGH CVEs
  in OpenSSL and zstd reported by trivy).

- Docstrings on all public API, enforced by ruff (`D`, PEP 257).
- Optional API container (`Dockerfile`, `docker-compose.yml`): non-root, read-only,
  no capabilities, published on 127.0.0.1, with the Docker-socket warning.
- Complete README: quickstart, API, isolation controls, architecture, threat model,
  measured benchmarks, limitations.

### Fixed
- The seccomp profile now ships inside the package, so a wheel install works
  without the source tree.
- Fork-bomb test passed without exercising the pids limit (parent exited at once);
  it now keeps the parent alive and asserts the limit was hit.
- 422 responses no longer echo submitted input (crashed on lone surrogates and
  reflected untrusted code).
- Output printed before a timeout was lost: `python -I` ignores
  `PYTHONUNBUFFERED`, so the command now passes `-u`.

[Unreleased]: https://github.com/W2k3/py-sandbox-runner/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/W2k3/py-sandbox-runner/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/W2k3/py-sandbox-runner/releases/tag/v0.1.0
