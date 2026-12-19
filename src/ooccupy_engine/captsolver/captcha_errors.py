#!/usr/bin/env python3
from __future__ import annotations

"""Structured error codes and secret-redaction helpers for captsolver."""

import re
from enum import StrEnum
from urllib.parse import urlsplit, urlunsplit

_URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+@)")


class CaptchaErrorCode(StrEnum):
    NONE = "none"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    NO_CHALLENGE = "no_challenge"
    UNSUPPORTED_TYPE = "unsupported_type"
    TIMEOUT = "timeout"
    SOLVE_FAILED = "solve_failed"
    HARDEN_FAILED = "harden_failed"
    NETWORK_ERROR = "network_error"
    INTERNAL_ERROR = "internal_error"


def redact_url_secret(value: str | None) -> str:
    """Redact username:password credentials from a proxy or endpoint URL."""
    raw = (value or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if parts.username or parts.password:
            host = parts.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port = f":{parts.port}" if parts.port else ""
            netloc = f"***:***@{host}{port}"
            return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except ValueError:
        pass
    return _URL_CREDS_RE.sub(r"\1***:***@", raw)


def redact_text_secrets(text: str | None) -> str:
    """Strip embedded URL credentials from arbitrary error/log strings."""
    raw = str(text or "")
    if not raw:
        return ""
    return _URL_CREDS_RE.sub(r"\1***:***@", raw)
