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

    model_config = ConfigDict(extra="forbid", frozen=True)

    language: Language
    code: str = Field(min_length=1, description="Source code, at most 64 KiB of UTF-8.")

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

    model_config = ConfigDict(frozen=True)

    run_id: str
    stdout: str
    stderr: str
    exit_code: int | None = Field(description="None if the process never exited normally.")
    duration_ms: int
    memory_peak_bytes: int | None = Field(description="None if it could not be measured.")
    termination_reason: TerminationReason
    stdout_truncated: bool = False
    stderr_truncated: bool = False
