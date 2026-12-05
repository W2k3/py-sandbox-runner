import pytest
from pydantic import ValidationError

from sandbox_runner.config import DEFAULT_LIMITS
from sandbox_runner.models import ExecuteRequest, ExecuteResult, Language, TerminationReason


def test_valid_python_request_is_accepted() -> None:
    req = ExecuteRequest.model_validate({"language": "python", "code": "print(1)"})
    assert req.language is Language.PYTHON


def test_valid_bash_request_is_accepted() -> None:
    req = ExecuteRequest.model_validate({"language": "bash", "code": "echo hi"})
    assert req.language is Language.BASH


def test_unknown_language_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ExecuteRequest.model_validate({"language": "ruby", "code": "puts 1"})


def test_empty_code_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ExecuteRequest(language=Language.PYTHON, code="")


def test_code_exactly_at_byte_limit_is_accepted() -> None:
    ExecuteRequest(language=Language.PYTHON, code="x" * DEFAULT_LIMITS.max_code_bytes)


def test_code_one_byte_over_limit_is_rejected() -> None:
    with pytest.raises(ValidationError, match="limit"):
        ExecuteRequest(language=Language.PYTHON, code="x" * (DEFAULT_LIMITS.max_code_bytes + 1))


def test_code_limit_counts_utf8_bytes_not_characters() -> None:
    four_byte_char = "\U0001f600"  # one character, four UTF-8 bytes
    chars = DEFAULT_LIMITS.max_code_bytes // 4 + 1
    with pytest.raises(ValidationError, match="limit"):
        ExecuteRequest(language=Language.PYTHON, code=four_byte_char * chars)


def test_code_with_nul_byte_is_rejected() -> None:
    with pytest.raises(ValidationError, match="NUL"):
        ExecuteRequest(language=Language.PYTHON, code="print(1)\x00rm -rf /")


def test_unknown_request_field_such_as_stdin_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ExecuteRequest.model_validate({"language": "python", "code": "x", "stdin": "data"})


def test_termination_reason_values_are_stable_api_strings() -> None:
    assert [r.value for r in TerminationReason] == ["completed", "timeout", "oom_killed", "error"]


def test_result_serialises_to_documented_json_shape() -> None:
    result = ExecuteResult(
        run_id="abc",
        stdout="45\n",
        stderr="",
        exit_code=0,
        duration_ms=412,
        memory_peak_bytes=9_437_184,
        termination_reason=TerminationReason.COMPLETED,
    )
    assert result.model_dump(mode="json") == {
        "run_id": "abc",
        "stdout": "45\n",
        "stderr": "",
        "exit_code": 0,
        "duration_ms": 412,
        "memory_peak_bytes": 9_437_184,
        "termination_reason": "completed",
        "stdout_truncated": False,
        "stderr_truncated": False,
    }
