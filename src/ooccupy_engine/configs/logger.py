#!/usr/bin/env python3

from __future__ import annotations
"""JSON-structured logger used across the engine.

WHY JSON LOGS:
  - Machine-readable, greppable, and safe to ship to log aggregators.
  - Every log line is one JSON object, so parsers do not need regex.

HOW TO USE:
  from ..configs.logger import logger, configure_logging
  configure_logging(level="INFO")
  logger.info("did something", extra={"source": "remotive", "count": 10})

IMPORTANT:
  Only whitelisted extra fields (see JsonFormatter.extra_fields) are added
  to the payload. If you pass an unknown extra key, it is ignored.
  That is intentional: it prevents accidental leaks of secrets or huge blobs.
"""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"


import json
import logging
from   datetime import UTC, datetime
from   typing   import Any


class JsonFormatter(logging.Formatter):
    """Format log records as one-line JSON.

    OUTPUT SHAPE (always):
      {
        "timestamp": "...",   ISO-8601 UTC,
        "level"    : "INFO",
        "logger"   : "ooccupy...",
        "message"  : "human readable text",
        ... optional whitelisted extra fields ...
      }

    IF AN EXCEPTION WAS LOGGED:
      - A "exception" field is added containing the formatted traceback.

    WHEN TO SUBCLASS:
      - Rarely. Prefer passing new fields via extra={...} and adding the key
        to extra_fields below so it gets picked up.
    """

    # Whitelisted keys allowed on every log record.
    # Anything not in this list is dropped so logs stay predictable and small.
    extra_fields: tuple[str, ...] = (
        "source", "count", "raw_count", "received", "run_trigger",
        "duration_ms", "output", "skipped_duplicates", "deleted_expired",
        "error", "attempt", "host", "path", "delay_sec", "source_type",
        "adapter", "source_group", "missing_environment", "sources",
        "suppressed", "enabled", "request_ready", "policy_status",
        "category", "remote_scope", "poll_interval_sec",
        "max_requests_per_day", "attribution_required", "http_status",
        "latency_ms", "content_type", "jobs_detected", "message_detail",
    )

    def format(self, record: logging.LogRecord) -> str:
        """Turn one Python log record into a JSON line.

        STEPS:
          1. Build the core payload (timestamp, level, logger, message).
          2. If an exception is attached, include the formatted traceback.
          3. For each whitelisted extra field that exists on the record,
             copy it onto the payload.
          4. json.dumps with default=str so datetimes and UUIDs survive.

        USE CASE:
          - You never call this yourself. logging calls it for you.
        """
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level"    : record.levelname,
            "logger"   : record.name,
            "message"  : record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        for key in self.extra_fields:
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Attach the JSON formatter to the root engine logger and set the level.

    BEHAVIOR:
      - If the logger has no handlers, a single StreamHandler is added.
      - If it already has handlers, their formatter is replaced with JSON,
        so callers do not need to reconfigure stdlib logging.

    USE CASE:
      - Call this once at process start, right after reading settings.
      - level is a normal logging name ("DEBUG", "INFO", "WARNING", ...).

    RETURNS:
      - The root logger of this package (also exported as logger elsewhere).
    """
    root = logging.getLogger(__name__)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            handler.setFormatter(JsonFormatter())
    return root


if __name__ == "__main__":
    pass