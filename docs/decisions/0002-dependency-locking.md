# 2. Dependency pinning and locking

Status: accepted (2026-12-05)

## Decision
- `pyproject.toml` declares **compatible ranges** (e.g. `fastapi>=0.115,<1`).
- `uv lock` produces `uv.lock` with **exact** versions and hashes; it is committed.
- CI installs with `uv sync --frozen` so every run uses the identical dependency set.
- Python itself is installed with `uv python install` (replaces pyenv; reads the same `.python-version`).

## Why
- Ranges let the library be installed alongside other packages; the lock file makes CI and dev reproducible.
- `uv` is one fast tool for Python install, venv, and locking, instead of pyenv + pip-tools.
- Never install into the system Python (Ch 3 "Isolation Tools").
