"""Shared reusable constants for the utils package."""

from __future__ import annotations

import re

# ── HTTP ────────────────────────────────────────────────────────────────────
USER_AGENT = (
    "Mozilla/5.0 (compatible; OOccupyDataEngine/2.2; "
    "+https://github.com/ooccupy-data-engine)"
)
ACCEPT_HEADER = (
    "application/json, application/rss+xml, application/atom+xml, "
    "text/xml, text/html;q=0.9, */*;q=0.8"
)

DEFAULT_TIMEOUT_SEC = 20.0
DEFAULT_CONNECT_TIMEOUT_SEC = 10.0
DEFAULT_CONCURRENCY = 5
HARD_MAX_CONCURRENCY = 5
DEFAULT_RETRIES = 3
HARD_MAX_RETRIES = 3

MAX_RETRY_AFTER_SEC = 120.0
MAX_BACKOFF_BASE_SEC = 16
RETRY_JITTER_RATIO = 0.35

HTTP_NOT_MODIFIED = 304
HTTP_TOO_MANY_REQUESTS = 429

# ── Text / URL ──────────────────────────────────────────────────────────────
TRACKING_QUERY_KEYS = frozenset({"ref", "source", "gh_jid", "fbclid"})
UTM_PREFIX = "utm_"

HIDDEN_HTML_TAGS = frozenset({"script", "style", "noscript", "template"})
DEFAULT_REDACT_LIMIT = 500
DEFAULT_SLUG_LIMIT = 80
DEFAULT_TRUNCATE_LIMIT = 200

LEGAL_SUFFIX_PATTERN = re.compile(
    r"(?:\s*,?\s+)(?:incorporated|inc|limited|ltd|llc|l\.l\.c|corp|corporation|"
    r"plc|gmbh|sarl|pte|pty|llp|lp)\.?\s*$",
    re.IGNORECASE,
)
PUNCTUATION_PATTERN = re.compile(r"[^a-z0-9+#]+")
WHITESPACE_PATTERN = re.compile(r"\s+")
SECRET_QUERY_VALUE_PATTERN = re.compile(
    r"(?i)([?&](?:api[_-]?key|apikey|access[_-]?token|auth[_-]?token|token|"
    r"secret|client_secret|key)=)[^&#\s]+"
)


def is_retryable_status(status: int | None) -> bool:
    """True for 429 or any 5xx, matching the original retry semantics."""
    return status is not None and (status == HTTP_TOO_MANY_REQUESTS or status >= 500)