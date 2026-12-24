#!/usr/bin/env python3

from __future__ import annotations
"""Company/title normalization, whitespace, redaction, and safe text helpers."""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-03"

import re

from ..configs  import logger
from .constants import (DEFAULT_REDACT_LIMIT,
                        DEFAULT_SLUG_LIMIT,
                        DEFAULT_TRUNCATE_LIMIT,
                        LEGAL_SUFFIX_PATTERN,
                        PUNCTUATION_PATTERN,
                        SECRET_QUERY_VALUE_PATTERN,
                        WHITESPACE_PATTERN)

def normalize_company(company: str) -> str:
    """Case-fold a company name and strip legal suffixes only at the end."""
    try:
        value     = (company or "").casefold().strip()
        while True:
            stripped = LEGAL_SUFFIX_PATTERN.sub("", value).strip()
            if stripped == value:
                break
            value = stripped
        value     = PUNCTUATION_PATTERN.sub(" ", value)
        return WHITESPACE_PATTERN.sub(" ", value).strip()
    except Exception:
        logger.exception("normalize_company failed for %r", company)
        return str()


def normalize_title(title: str) -> str:
    """Stable title key, retaining technical symbols such as C++ / C#."""
    try:
        value = (title or "").casefold().strip()
        value = PUNCTUATION_PATTERN.sub(" ", value)
        return WHITESPACE_PATTERN.sub(" ", value).strip()
    except Exception:
        logger.exception("normalize_title failed for %r", title)
        return ""


_JOOBLE_PATH_KEY_PATTERN = re.compile(
    r"(?i)(https?://(?:[a-z]{2,3}\.)?jooble\.org/api/)[^/?#\s]+"
)
_BEARER_PATTERN = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/-]{8,}={0,2}")
_BASIC_PATTERN = re.compile(r"(?i)\b(Basic\s+)[A-Za-z0-9+/]{8,}={0,2}")
_AUTH_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|client_secret|token|secret|password|authorization)"
    r"(\s*[:=]\s*)(?:Bearer\s+)?(['\"]?)([^\s,;&?#\"']{8,})"
)
_URL_USERINFO_PATTERN = re.compile(r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@")
_PROVIDER_TOKEN_PATTERN = re.compile(
    r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{12,})\b"
)


def redact_secrets(value: str, *, limit: int = DEFAULT_REDACT_LIMIT) -> str:
    """Redact credential query values, auth headers, URL user-info and common API tokens."""
    try:
        redacted = SECRET_QUERY_VALUE_PATTERN.sub(r"\1[REDACTED]", value or "")
        redacted = _JOOBLE_PATH_KEY_PATTERN.sub(r"\1[REDACTED]", redacted)
        redacted = _BEARER_PATTERN.sub(r"\1[REDACTED]", redacted)
        redacted = _BASIC_PATTERN.sub(r"\1[REDACTED]", redacted)
        redacted = _AUTH_ASSIGNMENT_PATTERN.sub(r"\1\2[REDACTED]", redacted)
        redacted = _URL_USERINFO_PATTERN.sub(r"\1[REDACTED]@", redacted)
        redacted = _PROVIDER_TOKEN_PATTERN.sub("[REDACTED]", redacted)
        return redacted[:limit]
    except Exception:
        logger.exception("redact_secrets failed")
        return "[REDACTION FAILED]"

def normalize_whitespace(value: str) -> str:
    """Collapse internal whitespace and trim."""
    return WHITESPACE_PATTERN.sub(" ", value or "").strip()

def slugify(value: str, *, max_length: int = DEFAULT_SLUG_LIMIT) -> str:
    """Produce a URL-safe slug (lowercase, ASCII-ish, dash-separated)."""
    try:
        dashed = PUNCTUATION_PATTERN.sub("-", (value or "").casefold()).strip("-")
        return WHITESPACE_PATTERN.sub("-", dashed)[:max_length].strip("-")
    except Exception:
        logger.exception("slugify failed")
        return ""

def truncate_text(
    text       : str,
    max_length : int = DEFAULT_TRUNCATE_LIMIT,
    *,
    ellipsis   : str = "…",
) -> str:
    """Truncate a string safely, appending an ellipsis when shortened."""
    if not text or len(text) <= max_length:
        return text or ""
    if max_length <= len(ellipsis):
        return ellipsis[:max_length]
    return text[: max_length - len(ellipsis)].rstrip() + ellipsis

def dedupe_preserving_order(items: list[str]) -> list[str]:
    """Deduplicate while keeping first-seen order."""
    seen : set[str]  = set()
    out  : list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


if __name__ == "__main__":
    assert normalize_company("Acme Corp., Inc.")         == "acme"
    assert normalize_company("Foo Limited")              == "foo"
    assert normalize_title("C++ Engineer (Remote)")      == "c++ engineer remote"
    assert slugify("Hello World!")                       == "hello-world"
    assert truncate_text("abcdef", 4)                    == "abc…"
    assert dedupe_preserving_order(["a", "b", "a", "c"]) == ["a", "b", "c"]
    assert redact_secrets("https://x.com/p?api_key=SEKRET&q=1") == "https://x.com/p?api_key=[REDACTED]&q=1"
    logger.info("text_normalize: all self-tests passed")