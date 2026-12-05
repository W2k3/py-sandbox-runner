# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

### Fixed
- Output printed before a timeout was lost: `python -I` ignores
  `PYTHONUNBUFFERED`, so the command now passes `-u`.
