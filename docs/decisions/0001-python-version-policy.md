# 1. Python version policy

Status: accepted (2026-12-05)

## Decision
Support **Python 3.12+ only**. The interpreter is pinned in `.python-version`
and declared as `requires-python = ">=3.12"` in `pyproject.toml`.

## Why
- Book Ch 1 recommends Python 3 for new projects; there is no legacy code to support.
- 3.12 gives modern typing (`X | None`, `type` aliases) and good performance.
- One version keeps CI simple. If more versions are added later, use `nox`/`tox` (Ch 8).
- The sandbox image (`python:3.12-slim`) uses the same version, so code behaves the same in dev and in the sandbox.
