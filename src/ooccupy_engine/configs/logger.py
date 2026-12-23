#!/usr/bin/env python3

from __future__ import annotations
"""JSON-structured logger used across the engine."""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.2"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-18"

import json
import logging
import os
import re
import sys
from datetime import UTC, datetime
from typing import Any


_URL_CREDENTIALS = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^/@\s]+@")
_BEARER_TOKEN = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]+")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)([\"']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|passwd|secret|authorization|database_url|dsn)[\"']?\s*[:=]\s*[\"']?)([^\"'\s,;&}]+)"
)
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:api[_-]?key|access[_-]?token|token|password|secret|key)=)[^&#\s]+"
)


def sanitize_log_text(value: object, *, max_len: int = 2000) -> str:
    """Redact credential-shaped values and configured secrets from log text."""
    text = str(value or "")
    text = _URL_CREDENTIALS.sub(r"\1[REDACTED]@", text)
    text = _BEARER_TOKEN.sub(r"\1[REDACTED]", text)
    text = _SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", text)
    text = _QUERY_SECRET.sub(r"\1[REDACTED]", text)

    # Environment-provided credentials can use provider-specific names that
    # cannot be covered by a finite list of API-key prefixes.
    for name, secret in os.environ.items():
        upper = name.upper()
        if any(marker in upper for marker in ("API_KEY", "TOKEN", "PASSWORD", "SECRET")):
            if secret and len(secret) >= 8:
                text = text.replace(secret, "[REDACTED]")
    return text[:max_len]


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_log_text(value)
    if isinstance(value, dict):
        return {str(key): _sanitize_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item) for item in value]
    return value


class JsonFormatter(logging.Formatter):
    """Format log records as one-line JSON."""

    extra_fields: tuple[str, ...] = (
        "source", "count", "raw_count", "received", "run_trigger",
        "duration_ms", "output", "skipped_duplicates", "deleted_expired",
        "error", "attempt", "host", "path", "delay_sec", "source_type",
        "adapter", "source_group", "missing_environment", "sources",
        "suppressed", "enabled", "request_ready", "policy_status",
        "category", "remote_scope", "poll_interval_sec",
        "max_requests_per_day", "attribution_required", "http_status",
        "latency_ms", "content_type", "jobs_detected", "message_detail",
        "job_id", "provider", "model", "stage", "score", "decision",
    )

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level"    : record.levelname,
            "logger"   : record.name,
            "message"  : sanitize_log_text(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = sanitize_log_text(self.formatException(record.exc_info))
        for key in self.extra_fields:
            if hasattr(record, key):
                payload[key] = _sanitize_value(getattr(record, key))
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO", stream: str = "stderr") -> logging.Logger:
    """Attach the JSON formatter to the package logger and set the level.

    Parameters
    ----------
    level:
        Logging level name (DEBUG, INFO, WARNING, ERROR, CRITICAL).
    stream:
        Target output stream: ``"stderr"`` (default, keeps stdout clean
        for JSON CLI output) or ``"stdout"``.
    """
    target_stream = sys.stdout if str(stream).strip().lower() == "stdout" else sys.stderr
    root = logging.getLogger("ooccupy_engine")
    resolved_level = getattr(logging, str(level).upper(), logging.INFO)
    root.setLevel(resolved_level)
    root.propagate = False

    if not root.handlers:
        handler = logging.StreamHandler(target_stream)
        handler.setFormatter(JsonFormatter())
        handler.setLevel(resolved_level)
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            handler.setFormatter(JsonFormatter())
            handler.setLevel(resolved_level)
            if isinstance(handler, logging.StreamHandler):
                handler.setStream(target_stream)
    return root


if __name__ == "__main__":
    pass
