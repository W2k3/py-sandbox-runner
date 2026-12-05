import io
import json
import logging
from collections.abc import Iterator

import pytest

from sandbox_runner.logging_config import JsonFormatter, configure_logging


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def format_record(**extra: object) -> dict[str, object]:
    record = logging.LogRecord(
        "sandbox_runner.x", logging.INFO, __file__, 1, "hello %s", ("w",), None
    )
    for key, value in extra.items():
        setattr(record, key, value)
    parsed: dict[str, object] = json.loads(JsonFormatter().format(record))
    return parsed


def test_record_is_one_json_object_with_standard_fields() -> None:
    entry = format_record()
    assert entry["level"] == "INFO"
    assert entry["logger"] == "sandbox_runner.x"
    assert entry["message"] == "hello w"
    assert isinstance(entry["time"], str) and entry["time"].endswith("Z")


def test_structured_fields_are_merged_into_the_object() -> None:
    entry = format_record(fields={"run_id": "abc", "duration_ms": 12})
    assert (entry["run_id"], entry["duration_ms"]) == ("abc", 12)


def test_exception_is_included_as_text() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    entry = json.loads(JsonFormatter().format(record))
    assert "ValueError: boom" in entry["exception"]


def test_output_is_a_single_line_even_with_newlines() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "a\nb", (), None)
    assert "\n" not in JsonFormatter().format(record)


def test_configure_logging_writes_json_to_the_given_stream_at_level() -> None:
    stream = io.StringIO()
    configure_logging("WARNING", stream=stream)
    logging.getLogger("sandbox_runner.test").info("hidden")
    logging.getLogger("sandbox_runner.test").warning("shown")
    lines = stream.getvalue().splitlines()
    assert [json.loads(line)["message"] for line in lines] == ["shown"]


def test_uvicorn_logs_also_become_json() -> None:
    stream = io.StringIO()
    configure_logging("INFO", stream=stream)
    logging.getLogger("uvicorn.error").info("server started")
    assert json.loads(stream.getvalue())["logger"] == "uvicorn.error"
