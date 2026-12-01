#!/usr/bin/env python3

from __future__ import annotations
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
    """Emit one JSON object per log record for machine-readable CI logs."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level"    : record.levelname,
            "logger"   : record.name,
            "message"  : record.getMessage()}
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        extra_fields = ("source",
                        "count",
                        "raw_count",
                        "received",
                        "run_trigger",
                        "duration_ms",
                        "output",
                        "skipped_duplicates",
                        "deleted_expired",
                        "error",
                        "attempt",
                        "host",
                        "path",
                        "delay_sec",
                        "source_type",
                        "adapter",
                        "source_group",
                        "missing_environment",
                        "sources",
                        "suppressed",
                        "enabled",
                        "request_ready",
                        "policy_status",
                        "category",
                        "remote_scope",
                        "poll_interval_sec",
                        "max_requests_per_day",
                        "attribution_required",
                        "http_status",
                        "latency_ms",
                        "content_type",
                        "jobs_detected",
                        "message_detail")
        for key in extra_fields:
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        return json.dumps(payload, ensure_ascii=False, default=str)

def configure_logging(level: str = "INFO") -> None:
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