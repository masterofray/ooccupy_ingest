#!/usr/bin/env python3

from __future__ import annotations
"""Shared validation and safe-coercion helpers.

WHAT THIS FILE DOES (big picture):
  Every model (RawJob, JobRecord) calls these helpers instead of doing
  validation inline. Centralizing them means:

  - The rules stay consistent across every scraper and every model.
  - Error messages name the field that failed, so debugging is quick.
  - Failover policies are explicit: some helpers raise on bad input,
    others drop to None or to a default. Each function says which.

WHICH HELPER TO USE:

  | Need                                     | Use                    |
  |------------------------------------------|------------------------|
  | Required text must be non-empty          | validate_non_empty     |
  | Required URL must be absolute http(s)    | validate_http_url      |
  | Optional text that may be missing        | clean_optional_text    |
  | Optional URL that may be missing/broken  | clean_optional_http_url|
  | Score in 0..100, clamp if out of range   | coerce_score           |
  | Integer that must be >= 0 (bools banned) | coerce_non_negative_int|
  | Integer that may be missing or numeric   | coerce_optional_int    |
  | List of strings, drop blanks             | copy_string_list       |
  | Dict of arbitrary metadata, defensively  | copy_meta_dict         |
  | Recursively make an object JSON-safe     | make_json_safe         |
  | Collapse runs of whitespace              | collapse_whitespace    |

FAIL POLICY SUMMARY:
  - validate_* functions RAISE on bad input. Use them for fields that
    must be correct or the record is unusable.
  - clean_* and coerce_* functions DEGRADE gracefully (None, default,
    clamped value). Use them for fields where "best effort" is fine.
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
__modified__   = "2026-11-29"


import math
from datetime     import datetime
from typing       import Any
from urllib.parse import urlsplit

# Failover import block. Package mode uses relative imports; standalone
# mode (running this file directly) uses flat imports.
try:
    from ..configs import logger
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
        WHITESPACE_PATTERN)


# ==============================================================================
# Core Validation Helpers
# ==============================================================================
def validate_non_empty(value: Any, field_name: str) -> str:
    """Ensure a required field is a non-empty string after trimming.

    RAISES (this is a strict validator, not a safe-coercion helper):
      - ValueError if value is not a str.
      - ValueError if value is a str that becomes empty after strip().

    WHY BOTH CHECKS:
      - The type check catches None, ints, lists, and other accidental
        non-string values early with a clear message.
      - The strip check catches whitespace-only strings like "   ", which
        are technically strings but semantically empty.

    RETURNS:
      The trimmed string. Callers can store the return value directly.

    USE CASE:
      Any required field: id, source, title, title_norm, company_norm,
      location, published_at, description (in JobRecord).
    """
    if not isinstance(value, str):
        logger.error("Validation failed for '%s': expected str, got %s", field_name, type(value).__name__)
        raise ValueError(f"{field_name} must be a non-empty string")

    cleaned = value.strip()
    if not cleaned:
        logger.error("Validation failed for '%s': value is blank after stripping", field_name)
        raise ValueError(f"{field_name} must be a non-empty string")

    return cleaned


def validate_http_url(value: Any, field_name: str = "url") -> str:
    """Ensure a required URL is absolute and uses http or https.

    VALIDATION STEPS:
      1. Reuse validate_non_empty so non-strings and blanks fail here
         with the same error style.
      2. Parse with urlsplit. Any parse failure becomes a clear ValueError.
      3. Scheme must be in ALLOWED_HTTP_SCHEMES (http or https).
      4. netloc must be non-empty. urlsplit is lenient, so "http://"
         without a host parses successfully but is useless.

    WHY netloc CHECK MATTERS:
      "http://" parses without error but has no host. Without this check
      it would pass through and fail later, far from the scrape, making
      debugging much harder.

    RETURNS:
      The trimmed URL on success.

    RAISES:
      ValueError with the field name on any failure.

    USE CASE:
      Required URLs: RawJob.url, JobRecord.url.
    """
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
    """Normalize an optional text field to a trimmed string or None.

    DECISION TABLE:
      None                 -> None
      ""  or "   "         -> None
      "  hello  "          -> "hello"
      int or float         -> str(value).strip()  (best effort)
      other non-string     -> None  (with a warning)

    WHY COERCE NON-STRINGS:
      Scrapers sometimes return numbers where strings are expected
      (for example, a source that encodes published_at as an epoch).
      Coercing to string preserves the value so downstream parsing can
      still handle it.

    WHY FALL BACK TO None ON FAILURE:
      This is optional text. A garbage value is worse than no value.
      None is a clear signal that the source did not provide usable data.

    USE CASE:
      Optional text fields: company, description, published_at,
      location, salary_text.
    """
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned if cleaned else None

    # Failover: coerce unexpected scalar types (int, float) to string.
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
    """Validate an optional URL. Blank becomes None. Malformed is a policy choice.

    THE TWO POLICIES (this is the important part):

      fail_open=False  (default, strict):
        - Blank or None returns None.
        - Malformed URL raises ValueError.
        - Use when a broken URL means the record is unusable.
        - This is what JobRecord.apply_url uses.

      fail_open=True   (lenient):
        - Blank or None returns None.
        - Malformed URL returns None with a warning.
        - Use when the field is optional and the record should survive.
        - This is what RawJob.apply_url uses.

    WHY BOTH EXIST:
      The same URL field has different meaning at different pipeline stages.
      RawJob wants to keep going through messy data. JobRecord wants to
      only ship data the database can trust. Policy is chosen per caller.

    USE CASE:
      RawJob.apply_url         -> fail_open=True
      JobRecord.apply_url      -> fail_open=False
    """
    cleaned = clean_optional_text(value, field_name)
    if cleaned is None:
        return None

    try:
        return validate_http_url(cleaned, field_name)
    except ValueError:
        if fail_open:
            logger.warning("Dropping malformed optional '%s' (%r) via fail-open policy.", field_name, cleaned)
            return None
        raise

def to_int(value: int | float | str) -> int:
    if isinstance(value, bool):
        raise TypeError("Boolean is not a valid numeric value")
    if isinstance(value, int):
        return value
    if isinstance(value, (float, str)):
        num = float(value)
        if not math.isfinite(num):
            raise ValueError(f"Non-finite number cannot be converted to int: {value!r}")
        return int(num)
    raise TypeError(f"Unsupported type for int conversion: {type(value).__name__}")


def coerce_score(value: Any, field_name: str, default: int = MIN_SCORE) -> int:
    """Convert any score-like value into an integer clamped to [MIN_SCORE, MAX_SCORE].

    WHY CLAMP INSTEAD OF REJECT:
      Scores are heuristic. A bug that returns 135 should be visibly clamped
      to 100, not crash ingestion. The clamp is logged at DEBUG so it is
      invisible in normal runs but available when investigating.

    CONVERSION RULES:
      None or bool              -> default (usually MIN_SCORE, that is 0)
      str that parses as float  -> int(float(value))
      int or float              -> int(value)
      Anything else             -> default (with a warning)

    WHY bool IS TREATED AS MISSING:
      In Python, True is 1 and False is 0. Those are almost certainly a bug,
      not a real score. Treating them as the default is safer than storing 1
      or 0 as if they meant something.

    WHY str IS PARSED AS float FIRST:
      Sources sometimes send "92.7" (a float string). int("92.7") raises.
      int(float("92.7")) becomes 92, which is what we want.

    USE CASE:
      match_score and quality_score in JobRecord.
    """
    if value is None or isinstance(value, bool):
        logger.debug("Score '%s' missing or boolean (%r); using default=%d.", field_name, value, default)
        return default

    try:
        numeric = to_int(value) if isinstance(value, str) else int(value)
    except (TypeError, ValueError) as exc:
        logger.warning("Invalid score for '%s' (%r): %s; falling back to %d.", field_name, value, exc, default)
        return default

    clamped = max(MIN_SCORE, min(MAX_SCORE, numeric))
    if clamped != numeric:
        logger.debug("Clamped '%s' from %d to %d.", field_name, numeric, clamped)
    return clamped


def coerce_non_negative_int(value: Any, field_name: str) -> int | None:
    """Return a non-negative int, or None for None. Rejects bools and negatives.

    WHY THIS IS STRICT (not fail-open like coerce_optional_int):
      This helper protects fields where a silent fallback hides a real bug.
      For example, salary_min_annualized should never be a float, a negative
      number, or True. If the caller made a mistake, it is better to raise
      than to silently store None and lose the salary.

    WHY bool IS REJECTED EXPLICITLY:
      In Python, isinstance(True, int) is True. Without this check, True
      would be silently accepted as the integer 1. That is never what the
      caller meant.

    RETURNS:
      None for None input. The integer otherwise. Always >= 0.

    RAISES:
      ValueError if value is a bool, a negative int, or not an int.

    USE CASE:
      salary_min_annualized and salary_max_annualized in JobRecord.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        logger.error("Invalid non-negative integer for '%s': %r", field_name, value)
        raise ValueError(f"{field_name} must be a non-negative integer or None")
    return value


def coerce_optional_int(value: Any, field_name: str) -> int | None:
    """Leniently convert an optional value into int or None.

    DIFFERENCE FROM coerce_non_negative_int:
      This helper is FAIL-OPEN. Anything that cannot be turned into an int
      returns None with a warning instead of raising. Use it for optional
      numeric fields where losing the value is acceptable.

    CONVERSION RULES:
      None             -> None
      bool             -> None (with warning)
      int              -> unchanged
      "123" or 123.0   -> int(float(value))  (handles numeric strings)
      Anything else    -> None (with warning)

    USE CASE:
      salary_min and salary_max in JobRecord. Sources sometimes send these
      as strings ("140000") or floats (140000.0). This helper absorbs that
      without crashing the record.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        logger.warning("Boolean passed to '%s'; ignoring and returning None.", field_name)
        return None
    if isinstance(value, int):
        return value
    try:
        return to_int(value)
    except (TypeError, ValueError) as exc:
        logger.warning("Failed to coerce '%s' (%r) to int (%s); returning None.", field_name, value, exc)
        return None


def copy_string_list(items: Any, field_name: str) -> list[str]:
    """Produce a fresh list of trimmed, non-empty strings.

    THREE INPUT SHAPES (each handled differently):

      None                 -> empty list
      a single string      -> [the string] if non-empty, else empty list
      any iterable         -> one clean entry per element
      a non-iterable       -> empty list (with a warning)

    WHY A SINGLE STRING IS SPECIAL-CASED:
      Without this, list("python") would produce ["p", "y", "t", ...].
      Almost certainly not what the caller wanted. A bare string is
      promoted to a one-element list instead.

    WHY DEFENSIVE COPY:
      The caller's original list must not be aliased into the record.
      Mutating the record's tags from outside would then mutate the
      caller's list, which can cause hard-to-find bugs.

    USE CASE:
      tags and quality_flags fields in JobRecord.
    """
    if items is None:
        return list()
    # A string is iterable at the character level, so handle it before the loop.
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
    """Recursively convert a value into something json.dumps can serialize.

    DECISION TABLE:
      None, str, int, float, bool  -> returned unchanged
      datetime                     -> isoformat() string
      dict                         -> recursively safe, keys stringified
      list, tuple, set, frozenset  -> recursed, becomes list
      Anything else                -> str(value)

    WHY THIS IS NEEDED:
      raw_meta is a catch-all dict that scrapers fill with arbitrary
      Python objects: datetimes, UUIDs, custom types, nested dicts.
      json.dumps raises TypeError on any of those. This helper walks the
      structure and coerces each value into a JSON primitive.

    WHY SETS BECOME LISTS:
      JSON has no set type. Lists are the closest thing and are ordered.
      Set iteration order is not stable across runs, but for metadata this
      is acceptable.

    WHY UNKNOWN TYPES BECOME str(value):
      Preserving the value in some form is better than crashing. The str
      is not always meaningful, but it is always serializable and it
      appears in raw_meta so a human can inspect it.

    USE CASE:
      Called by JobRecord.to_payload() before building the dict that
      gets sent to the ingestion API.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        # Keys must be strings in JSON. Coerce non-string keys defensively.
        return {str(k): make_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [make_json_safe(v) for v in value]
    # Last resort. Preserves the value in a lossy but serializable form.
    return str(value)


def copy_meta_dict(raw_meta: Any, field_name: str = "raw_meta") -> dict[str, Any]:
    """Return a defensive dict copy of raw_meta, never None.

    WHY THIS EXISTS:
      raw_meta flows all the way from scraper to database. If a scraper
      passes a non-dict (a string, a list, None), downstream code that
      does meta["some_key"] = ... would crash. This helper normalizes
      every input into a working dict.

    DECISION TABLE:
      None            -> {}
      dict            -> shallow copy of the dict
      anything else   -> try dict(value). On success, use it. On failure,
                         wrap the string form under key "_raw_value".

    WHY SHALLOW COPY:
      Deep copy would break for values that contain non-copyable objects
      (sockets, file handles) that sometimes get stuffed into raw_meta by
      careless scrapers. A shallow copy prevents mutation through the
      reference without risking deepcopy failures.

    WHY "_raw_value" WRAPPER:
      Dropping malformed metadata silently is bad for debugging. Wrapping
      it under a clearly named key preserves the original value so a human
      can inspect what went wrong later.

    USE CASE:
      RawJob.raw_meta and JobRecord.raw_meta.
    """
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
    """Collapse runs of whitespace into single spaces and trim ends.

    EXAMPLE:
      "  Senior    Data   Scientist  "  ->  "Senior Data Scientist"

    WHY THIS IS USEFUL:
      Scraped HTML often contains newlines, tabs, and non-breaking spaces
      that produce visually identical strings with different byte content.
      Collapsing whitespace makes those strings compare equal, which helps
      deduplication and fingerprinting.

    DEPENDS ON:
      WHITESPACE_PATTERN from constants.py. It must match any run of
      whitespace characters, including newlines and tabs, so a single
      regex call handles all cases.

    USE CASE:
      Pre-processing description or title text before normalization.
    """
    return WHITESPACE_PATTERN.sub(" ", text).strip()