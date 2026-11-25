import json
import logging
from datetime import UTC, datetime
from typing import Any

_APPLICATION_LOGGER_NAME = "autonomous_job_hunter"
_JSON_HANDLER_MARKER = "_autonomous_job_hunter_json_handler"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        log_entry: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            log_entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_entry, ensure_ascii=False)


def configure_logging(level: str) -> logging.Logger:
    application_logger = logging.getLogger(_APPLICATION_LOGGER_NAME)
    application_logger.setLevel(level.upper())
    application_logger.propagate = False

    handler = next(
        (
            existing_handler
            for existing_handler in application_logger.handlers
            if getattr(existing_handler, _JSON_HANDLER_MARKER, False)
        ),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler()
        setattr(handler, _JSON_HANDLER_MARKER, True)
        application_logger.addHandler(handler)

    handler.setFormatter(JsonFormatter())
    return application_logger
