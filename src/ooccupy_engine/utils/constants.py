#!/usr/bin/env python3

from __future__ import annotations
"""Shared reusable constants for the utils package."""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-01"


import re
USER_AGENT    = ("Mozilla/5.0 (compatible; OOccupyDataEngine/2.2; "
                 "+https://github.com/masterofray/ooccupy_ingest)")
ACCEPT_HEADER = ("application/json, application/rss+xml, application/atom+xml, "
                 "text/xml, text/html;q=0.9, */*;q=0.8")

DEFAULT_TIMEOUT_SEC         = 20.0
DEFAULT_CONNECT_TIMEOUT_SEC = 10.0
DEFAULT_CONCURRENCY         = 5
HARD_MAX_CONCURRENCY        = 5
DEFAULT_RETRIES             = 3
HARD_MAX_RETRIES            = 3
MAX_RETRY_AFTER_SEC         = 120.0
MAX_BACKOFF_BASE_SEC        = 16
RETRY_JITTER_RATIO          = 0.35
HTTP_NOT_MODIFIED           = 304
HTTP_TOO_MANY_REQUESTS      = 429

# ── Text / URL ───
TRACKING_QUERY_KEYS         = frozenset({"ref", "source", "gh_jid", "fbclid"})
UTM_PREFIX                  = "utm_"
HIDDEN_HTML_TAGS            = frozenset({"script", "style", "noscript", "template"})
DEFAULT_REDACT_LIMIT        = 500
DEFAULT_SLUG_LIMIT          = 80
DEFAULT_TRUNCATE_LIMIT      = 200
LEGAL_SUFFIX_PATTERN        = re.compile(
    r"(?:\s*,?\s+)(?:incorporated|inc|limited|ltd|llc|l\.l\.c|corp|corporation|"
    r"plc|gmbh|sarl|pte|pty|llp|lp)\.?\s*$",
    re.IGNORECASE)
PUNCTUATION_PATTERN         = re.compile(r"[^a-z0-9+#]+")
WHITESPACE_PATTERN          = re.compile(r"\s+")
SECRET_QUERY_VALUE_PATTERN  = re.compile(
    r"(?i)([?&](?:api[_-]?key|apikey|access[_-]?token|auth[_-]?token|token|"
    r"secret|client_secret|key)=)[^&#\s]+")

def is_retryable_status(status: int | None) -> bool:
    """Return True only for bounded transient HTTP responses.

    Permanent/configuration responses (400/401/403/404/501/505/511) are
    deliberately excluded. 408 and 425 are safe to retry for idempotent GETs
    and the configured search POST operations; 429 and transient 5xx are
    bounded by the caller's retry count and Retry-After cap.
    """
    if status is None:
        return False
    if status in {408, 425, HTTP_TOO_MANY_REQUESTS}:
        return True
    if 500 <= status <= 599 and status not in {501, 505, 511}:
        return True
    return False

if __name__ == '__main__':
    pass
