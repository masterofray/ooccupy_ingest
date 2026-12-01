"""Company/title normalization, whitespace, redaction, and safe text helpers."""

from __future__ import annotations

try:
    from ..config import logger
except (ImportError, ValueError):
    import logging
    logger = logging.getLogger(__name__)

try:
    from .constants import (
        DEFAULT_REDACT_LIMIT,
        DEFAULT_SLUG_LIMIT,
        DEFAULT_TRUNCATE_LIMIT,
        LEGAL_SUFFIX_PATTERN,
        PUNCTUATION_PATTERN,
        SECRET_QUERY_VALUE_PATTERN,
        WHITESPACE_PATTERN,
    )
except ImportError:
    from constants import (  # type: ignore
        DEFAULT_REDACT_LIMIT,
        DEFAULT_SLUG_LIMIT,
        DEFAULT_TRUNCATE_LIMIT,
        LEGAL_SUFFIX_PATTERN,
        PUNCTUATION_PATTERN,
        SECRET_QUERY_VALUE_PATTERN,
        WHITESPACE_PATTERN,
    )


# ── public helpers ──────────────────────────────────────────────────────────
def normalize_company(company: str) -> str:
    """Case-fold a company name and strip legal suffixes only at the end."""
    try:
        value = (company or "").casefold().strip()
        while True:
            stripped = LEGAL_SUFFIX_PATTERN.sub("", value).strip()
            if stripped == value:
                break
            value = stripped
        value = PUNCTUATION_PATTERN.sub(" ", value)
        return WHITESPACE_PATTERN.sub(" ", value).strip()
    except Exception:
        logger.exception("normalize_company failed for %r", company)
        return ""


def normalize_title(title: str) -> str:
    """Stable title key, retaining technical symbols such as C++ / C#."""
    try:
        value = (title or "").casefold().strip()
        value = PUNCTUATION_PATTERN.sub(" ", value)
        return WHITESPACE_PATTERN.sub(" ", value).strip()
    except Exception:
        logger.exception("normalize_title failed for %r", title)
        return ""


def redact_secrets(value: str, *, limit: int = DEFAULT_REDACT_LIMIT) -> str:
    """Redact common API-token query params before logs/artifacts."""
    try:
        redacted = SECRET_QUERY_VALUE_PATTERN.sub(r"\1[REDACTED]", value or "")
        return redacted[:limit]
    except Exception:
        logger.exception("redact_secrets failed")
        return "[REDACTION FAILED]"


# ── advanced helpers ────────────────────────────────────────────────────────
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
    text: str,
    max_length: int = DEFAULT_TRUNCATE_LIMIT,
    *,
    ellipsis: str = "…",
) -> str:
    """Truncate a string safely, appending an ellipsis when shortened."""
    if not text or len(text) <= max_length:
        return text or ""
    if max_length <= len(ellipsis):
        return ellipsis[:max_length]
    return text[: max_length - len(ellipsis)].rstrip() + ellipsis


def dedupe_preserving_order(items: list[str]) -> list[str]:
    """Deduplicate while keeping first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


# ── self-test ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    assert normalize_company("Acme Corp., Inc.") == "acme"
    assert normalize_company("Foo Limited") == "foo"
    assert normalize_title("C++ Engineer (Remote)") == "c++ engineer remote"
    assert redact_secrets("https://x.com/p?api_key=SEKRET&q=1") == \
           "https://x.com/p?api_key=[REDACTED]&q=1"
    assert slugify("Hello World!") == "hello-world"
    assert truncate_text("abcdef", 4) == "abc…"
    assert dedupe_preserving_order(["a", "b", "a", "c"]) == ["a", "b", "c"]
    print("text_normalize: all self-tests passed")