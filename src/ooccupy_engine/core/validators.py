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
__modified__   = "2026-11-29"


import logging
from datetime     import datetime
from typing       import Any
from urllib.parse import urlsplit

# Failover import so the module runs both as a package and standalone
try:
    from .constants import (
        ALLOWED_HTTP_SCHEMES,
        MAX_SCORE,
        MIN_SCORE,
        WHITESPACE_PATTERN,
    )
except ImportError:  # pragma: no cover
    from constants import (  # type: ignore[no-redef]
        ALLOWED_HTTP_SCHEMES,
        MAX_SCORE,
        MIN_SCORE,
        WHITESPACE_PATTERN,
    )

logger = logging.getLogger(__name__)


# ==============================================================================
# Core Validation Helpers
# ==============================================================================
def validate_non_empty(value: Any, field_name: str) -> str:
    """Ensure a required field is a non-empty string after trimming whitespace."""
    if not isinstance(value, str):
        logger.error("Validation failed for '%s': expected str, got %s", field_name, type(value).__name__)
        raise ValueError(f"{field_name} must be a non-empty string")

    cleaned = value.strip()
    if not cleaned:
        logger.error("Validation failed for '%s': value is blank after stripping", field_name)
        raise ValueError(f"{field_name} must be a non-empty string")

    return cleaned


def validate_http_url(value: Any, field_name: str = "url") -> str:
    """Validate that a string is an absolute HTTP or HTTPS URL with a network host."""
    cleaned = validate_non_empty(value, field_name)
    try:
        parsed = urlsplit(cleaned)
    except Exception as exc:
        logger.error("URL parsing crashed for '%s' (%r): %s", field_name, cleaned, exc)
        raise ValueError(f"{field_name} must be a valid HTTP or HTTPS URL") from exc

    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_HTTP_SCHEMES or not parsed.netloc:
        logger.error("Invalid URL scheme/host for '%s': %r", field_name, cleaned)
        raise ValueError(f"{field_name} must be an absolute HTTP or HTTPS URL")

    return cleaned


# ==============================================================================
# Safe Coercion & Failover Helpers
# ==============================================================================
def clean_optional_text(value: Any, field_name: str = "field") -> str | None:
    """Normalize optional text to stripped string or None without crashing on bad types."""
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned if cleaned else None

    # Failover: coerce unexpected scalar types (e.g., int/float) to string safely
    try:
        coerced = str(value).strip()
        logger.debug("Coerced non-string optional field '%s' (%s) to text.", field_name, type(value).__name__)
        return coerced if coerced else None
    except Exception as exc:
        logger.warning("Failed to coerce optional field '%s' (%s); defaulting to None.", field_name, exc)
        return None


def clean_optional_http_url(
    value:      Any,
    field_name: str  = "apply_url",
    *,
    fail_open:  bool = False,
) -> str | None:
    """Validate an optional HTTP/HTTPS URL, treating blank strings as None."""
    cleaned = clean_optional_text(value, field_name)
    if cleaned is None:
        return None

    try:
        return validate_http_url(cleaned, field_name)
    except ValueError:
        if fail_open:
            # Failover for messy raw scrapers: drop malformed optional apply_url instead of crashing
            logger.warning("Dropping malformed optional '%s' (%r) via fail-open policy.", field_name, cleaned)
            return None
        raise


def coerce_score(value: Any, field_name: str, default: int = MIN_SCORE) -> int:
    """Clamp numeric scores into [MIN_SCORE, MAX_SCORE] with safe failover."""
    if value is None or isinstance(value, bool):
        logger.debug("Score '%s' missing or boolean (%r); using default=%d.", field_name, value, default)
        return default

    try:
        numeric = int(float(value)) if isinstance(value, str) else int(value)
    except (TypeError, ValueError) as exc:
        logger.warning("Invalid score for '%s' (%r): %s; falling back to %d.", field_name, value, exc, default)
        return default

    clamped = max(MIN_SCORE, min(MAX_SCORE, numeric))
    if clamped != numeric:
        logger.debug("Clamped '%s' from %d to %d.", field_name, numeric, clamped)
    return clamped


def coerce_non_negative_int(value: Any, field_name: str) -> int | None:
    """Validate a non-negative integer while rejecting booleans (bool subclasses int in Python)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        logger.error("Invalid non-negative integer for '%s': %r", field_name, value)
        raise ValueError(f"{field_name} must be a non-negative integer or None")
    return value


def coerce_optional_int(value: Any, field_name: str) -> int | None:
    """Safely coerce nullable salary bounds to int without failing on numeric strings."""
    if value is None:
        return None
    if isinstance(value, bool):
        logger.warning("Boolean passed to '%s'; ignoring and returning None.", field_name)
        return None
    if isinstance(value, int):
        return value
    try:
        return int(float(value))
    except (TypeError, ValueError) as exc:
        logger.warning("Failed to coerce '%s' (%r) to int (%s); returning None.", field_name, value, exc)
        return None


def copy_string_list(items: Any, field_name: str) -> list[str]:
    """Create a defensive list of clean non-empty strings with failover on bad iterables."""
    if items is None:
        return list()
    if isinstance(items, (str, bytes)):
        single = clean_optional_text(items, field_name)
        return [single] if single else list()

    result: list[str] = list()
    try:
        for item in items:
            cleaned = clean_optional_text(item, field_name)
            if cleaned is not None:
                result.append(cleaned)
    except TypeError as exc:
        logger.warning("Non-iterable passed to '%s' (%s); defaulting to empty list.", field_name, exc)
        return list()
    return result


def make_json_safe(value: Any) -> Any:
    """Recursively convert Python objects into JSON-serializable primitives for DB payloads."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): make_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [make_json_safe(v) for v in value]
    return str(value)


def copy_meta_dict(raw_meta: Any, field_name: str = "raw_meta") -> dict[str, Any]:
    """Defensively copy metadata dictionaries with failover for malformed inputs."""
    if raw_meta is None:
        return dict()
    if isinstance(raw_meta, dict):
        return dict(raw_meta)
    try:
        return dict(raw_meta)
    except Exception as exc:
        logger.warning("Malformed '%s' (%s); wrapping under '_raw_value'.", field_name, exc)
        return {"_raw_value": str(raw_meta)}


def collapse_whitespace(text: str) -> str:
    """Collapse consecutive whitespace characters into single spaces."""
    return WHITESPACE_PATTERN.sub(" ", text).strip()