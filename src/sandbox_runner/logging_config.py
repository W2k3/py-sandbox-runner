"""Application logging: JSON lines to stdout (Twelve-Factor, Ch 4 "Logging").

Only the application entry point (``api.app_from_env``) calls ``configure_logging``.
Library modules just do ``logging.getLogger(__name__)``; the package's
``NullHandler`` keeps them silent when imported by someone else's application.

Structured data goes in ``extra={"fields": {...}}`` and is merged into the JSON.
"""

import json
import logging
import logging.config
import sys
from datetime import UTC, datetime
from typing import IO, Any


class JsonFormatter(logging.Formatter):
    """Format each record as one JSON object on one line."""

    def format(self, record: logging.LogRecord) -> str:
        """Return ``record`` as a JSON string with its structured fields merged in."""
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            entry.update(fields)
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        # json.dumps escapes newlines, so every record stays a single line.
        return json.dumps(entry, default=str, ensure_ascii=False)


def configure_logging(level: str = "INFO", stream: IO[str] | None = None) -> None:
    """Send all logs (ours and uvicorn's) to ``stream`` (default stdout) as JSON."""
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {"json": {"()": JsonFormatter}},
            "handlers": {
                "stdout": {
                    "class": "logging.StreamHandler",
                    "formatter": "json",
                    "stream": stream or sys.stdout,
                }
            },
            "root": {"level": level, "handlers": ["stdout"]},
            "loggers": {
                # uvicorn installs its own handlers; route them through ours instead.
                name: {"handlers": [], "propagate": True, "level": level}
                for name in ("uvicorn", "uvicorn.error", "uvicorn.access")
            },
        }
    )
