# 3. Executor shape, public API and request schema

Status: accepted (2026-12-05)

## Decisions
1. **Executor is a small class**, `Executor(client, settings, limits)`. It holds the
   Docker client, settings and the loaded seccomp profile, so tests inject a mock
   client instead of patching module globals (Ch 4: avoid global state).
2. **Public API**: `Executor`, `ExecuteRequest`, `ExecuteResult` (plus the
   `Language` / `TerminationReason` enums). They are imported from their
   submodules; `__init__.py` stays thin (version + `NullHandler`) so that
   `import sandbox_runner` does not import the Docker SDK.
3. **Code delivery**: as a command-line argument (`python -I -c CODE`,
   `bash -c CODE`), capped at 64 KiB of UTF-8 and rejecting NUL bytes.
   Alternatives (stdin, `put_archive`) add moving parts for no v1 benefit.
4. **No `stdin` in v1.** Unknown fields are rejected (`extra="forbid"`), so a
   client sending `stdin` gets a 422 rather than silently ignored input.

## TerminationReason rules (precedence top to bottom)
| Reason | Rule |
|---|---|
| `timeout` | `container.wait()` did not return before `timeout_s`; container killed |
| `oom_killed` | `State.OOMKilled` is true after the run |
| `error` | Docker/infrastructure failure; user code may not have run |
| `completed` | process exited by itself (any exit code, including non-zero) |
