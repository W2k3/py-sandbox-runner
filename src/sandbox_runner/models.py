"""Request/result data models shared by the executor and the API."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from sandbox_runner.config import DEFAULT_LIMITS


class Language(StrEnum):
    """Languages the sandbox can run."""

    PYTHON = "python"
    BASH = "bash"


class TerminationReason(StrEnum):
    """Why a run ended. Exactly one applies; precedence is top to bottom.

    - ``timeout``: the wall-clock deadline passed and the container was killed.
    - ``oom_killed``: the kernel OOM killer ended the process (memory limit hit).
    - ``error``: infrastructure failure (Docker error, image missing); the user
      code may not have run at all.
    - ``completed``: the process exited on its own, with any exit code.
    """

    COMPLETED = "completed"
    TIMEOUT = "timeout"
    OOM_KILLED = "oom_killed"
    ERROR = "error"


class ExecuteRequest(BaseModel):
    """A request to run one snippet of code."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra={
            "examples": [
                {"language": "python", "code": "print(sum(range(10)))"},
                {"language": "bash", "code": "echo hello from $(uname -s)"},
            ]
        },
    )

    language: Language = Field(description="Interpreter: `python` (3.12, isolated mode) or `bash`.")
    code: str = Field(
        min_length=1,
        description="Source code, 1 byte to 64 KiB of UTF-8, no NUL bytes. "
        "Passed as one argv string, never through a shell on the host.",
    )

    @field_validator("code")
    @classmethod
    def _check_code(cls, code: str) -> str:
        if "\x00" in code:
            # argv strings are NUL-terminated: the code would be silently cut short.
            raise ValueError("code must not contain NUL bytes")
        size = len(code.encode("utf-8"))
        if size > DEFAULT_LIMITS.max_code_bytes:
            raise ValueError(
                f"code is {size} bytes; the limit is {DEFAULT_LIMITS.max_code_bytes} bytes"
            )
        return code


class ExecuteResult(BaseModel):
    """Structured telemetry for one sandbox run."""

    model_config = ConfigDict(
        frozen=True,
        json_schema_extra={
            "examples": [
                {
                    "run_id": "4f2c9b1e0a7d4c3b9e8f6a5d2c1b0a99",
                    "stdout": "45\n",
                    "stderr": "",
                    "exit_code": 0,
                    "duration_ms": 41,
                    "memory_peak_bytes": 4718592,
                    "termination_reason": "completed",
                    "stdout_truncated": False,
                    "stderr_truncated": False,
                }
            ]
        },
    )

    run_id: str = Field(description="Unique id of this run; also in the audit log.")
    stdout: str = Field(description="Standard output, capped at 64 KiB (head kept).")
    stderr: str = Field(description="Standard error, capped at 64 KiB (head kept).")
    exit_code: int | None = Field(
        description="Process exit status; `null` if the process never exited on its own "
        "(killed at the deadline)."
    )
    duration_ms: int = Field(description="Wall time from code start to exit or kill.")
    memory_peak_bytes: int | None = Field(
        description="Peak memory of the container's cgroup; `null` if it could not be "
        "measured (killed at the deadline, or under gVisor)."
    )
    termination_reason: TerminationReason = Field(
        description="`completed`, `timeout`, `oom_killed` or `error` (infrastructure)."
    )
    stdout_truncated: bool = Field(default=False, description="Whether stdout hit the cap.")
    stderr_truncated: bool = Field(default=False, description="Whether stderr hit the cap.")
