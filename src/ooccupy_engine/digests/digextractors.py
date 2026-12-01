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
__modified__   = "2026-12-01"

import re
import json
import hashlib
from collections.abc import Mapping
from datetime        import UTC, datetime
from re              import Pattern
from typing          import Any
from ..configs       import logger
from .digconstants import (EMPLOYMENT_TYPE_TERMS,
                           HYBRID_TERMS_RE,
                           MAX_META_STRING_VALUE,
                           MAX_RAW_META_CHARS,
                           ONSITE_TERMS_RE,
                           PRIORITY_META_KEYS,
                           REMOTE_SOURCE_SCOPES,
                           REMOTE_TERMS_RE,
                           SENIORITY_OPENING_PATTERNS,
                           SENIORITY_TITLE_PATTERNS,
                           VISA_NEGATIVE_RE,
                           VISA_POSITIVE_RE)

# ===================================================
# Money & Timestamp Parsing Helpers
# ===================================================
def parse_money_value(value: str, suffix: str | None) -> int:
    """Convert a numeric salary token and optional k/m suffix into an integer amount."""
    number = float(value.replace(",", ""))
    match (suffix or "").strip().casefold():
        case "k":
            multiplier = 1_000
        case "m":
            multiplier = 1_000_000
        case _:
            multiplier = 1
    return int(round(number * multiplier))


def parse_published_iso(value: str | None) -> str:
    """Normalize an ISO timestamp string into UTC, falling back to current ingestion time."""
    if value and isinstance(value, str):
        cleaned = value.strip()
        if cleaned:
            try:
                parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                return parsed.astimezone(UTC).isoformat()
            except ValueError:
                logger.debug("Unparseable publication timestamp %r; defaulting to current UTC.", cleaned)
    return datetime.now(UTC).isoformat()


# ==============================================================================
# Tag Compilation & Extraction (O(K) Precompiled Patterns)
# ==============================================================================
def compile_tag_patterns(keywords: Mapping[str, list[str]]) -> dict[str, Pattern[str]]:
    """Compile one combined boundary-aware regex per tag ahead of the ingestion loop."""
    compiled: dict[str, Pattern[str]] = dict()
    if not keywords:
        return compiled

    for tag, terms in keywords.items():
        cleaned_terms = [
            re.escape(term.casefold().strip())
            for term in terms
            if isinstance(term, str) and term.strip()
        ]
        if not cleaned_terms:
            continue

        joined  = "|".join(cleaned_terms)
        pattern = rf"(?<![a-z0-9])(?:{joined})(?![a-z0-9])"
        try:
            compiled[tag] = re.compile(pattern, re.I)
        except re.error as exc:
            logger.warning("Failed to compile tag regex for %r (%s); skipping tag.", tag, exc)

    logger.debug("Compiled %d tag regex patterns.", len(compiled))
    return compiled


def extract_tags(text: str, compiled_patterns: Mapping[str, Pattern[str]]) -> list[str]:
    """Match precompiled tag patterns against combined job text."""
    if not text or not compiled_patterns:
        return list()

    matched: list[str] = list()
    for tag, pattern in compiled_patterns.items():
        try:
            if pattern.search(text):
                matched.append(tag)
        except Exception as exc:
            logger.debug("Tag regex search failed for %r (%s).", tag, exc)
            continue

    return sorted(matched)


# ==============================================================================
# Safe Metadata Truncation & Serialization
# ==============================================================================
def _truncate_nested_value(value: Any) -> Any:
    """Bound oversized string or collection values while keeping valid JSON structure."""
    if isinstance(value, str):
        return f"{value[:MAX_META_STRING_VALUE]}...[truncated]" if len(value) > MAX_META_STRING_VALUE else value
    if isinstance(value, dict):
        return {str(k): _truncate_nested_value(v) for k, v in list(value.items())[:25]}
    if isinstance(value, (list, tuple)):
        return [_truncate_nested_value(v) for v in value[:25]]
    return value


def json_safe_meta(raw_meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize metadata to JSON-safe types and bound payload size without corrupting JSON."""
    if not raw_meta:
        return dict()

    try:
        base_dict  = dict(raw_meta)
        serialized = json.dumps(base_dict, ensure_ascii=False, default=str)
        if len(serialized) <= MAX_RAW_META_CHARS:
            loaded = json.loads(serialized)
            return loaded if isinstance(loaded, dict) else {"value": loaded}

        # Structural truncation: preserve priority keys first so attribution & scores survive
        bounded: dict[str, Any] = dict()
        for priority_key in PRIORITY_META_KEYS:
            if priority_key in base_dict:
                bounded[priority_key] = _truncate_nested_value(base_dict[priority_key])

        for key, val in base_dict.items():
            if key in bounded:
                continue
            bounded[str(key)] = _truncate_nested_value(val)
            candidate_json    = json.dumps(bounded, ensure_ascii=False, default=str)
            if len(candidate_json) > MAX_RAW_META_CHARS:
                bounded.pop(str(key), None)
                bounded["_metadata_truncated"] = True
                break

        final_json = json.dumps(bounded, ensure_ascii=False, default=str)
        loaded     = json.loads(final_json)
        return loaded if isinstance(loaded, dict) else {"_metadata_truncated": True}
    except Exception as exc:
        logger.warning("Metadata JSON normalization failed (%s); returning minimal fallback.", exc)
        return {"_metadata_error": True}


# ==============================================================================
# Domain Attribute Classifiers (match / case)
# ==============================================================================
def extract_seniority(title: str, text: str) -> str | None:
    """Infer seniority from the title first, then from a narrow opening description window."""
    for level, pattern in SENIORITY_TITLE_PATTERNS:
        if pattern.search(title):
            return level

    opening = text[:1_500]
    for level, pattern in SENIORITY_OPENING_PATTERNS:
        if pattern.search(opening):
            return level

    return None


def extract_employment_type(text: str) -> str | None:
    """Extract and canonicalize employment arrangement from job text."""
    folded = text.casefold()
    for term in EMPLOYMENT_TYPE_TERMS:
        if term in folded:
            match term:
                case "full-time" | "full time":
                    return "full_time"
                case "part-time" | "part time":
                    return "part_time"
                case "contract" | "temporary" | "internship" | "freelance":
                    return term
                case _:
                    return None
    return None


def classify_remote_type(raw: Any, text: str) -> str:
    """Classify work arrangement using structured metadata first, then text heuristics."""
    raw_meta = getattr(raw, "raw_meta", None)
    metadata = raw_meta if isinstance(raw_meta, dict) else dict()

    declared = metadata.get("remote_type")
    if isinstance(declared, str) and declared.strip():
        normalized = declared.strip().casefold().replace("-", "_").replace(" ", "_")
        match normalized:
            case "fully_remote" | "remote" | "remote_first":
                return "fully_remote"
            case "hybrid":
                return "hybrid"
            case "onsite" | "on_site" | "office":
                return "onsite"
            case _:
                pass

    match metadata.get("provider_remote_flag"):
        case True:
            return "fully_remote"
        case False:
            return "onsite"
        case _:
            pass

    if HYBRID_TERMS_RE.search(text):
        return "hybrid"
    if ONSITE_TERMS_RE.search(text):
        return "onsite"

    source_metadata = metadata.get("ooccupy_source")
    source_scope    = source_metadata.get("remote_scope") if isinstance(source_metadata, dict) else None
    if source_scope in REMOTE_SOURCE_SCOPES or REMOTE_TERMS_RE.search(text):
        return "fully_remote"

    return "unknown"


def resolve_job_location(raw_location: str | None, is_remote: bool) -> str:
    """Normalize display location while preserving country/city qualifiers for remote roles."""
    cleaned = (raw_location or "").strip()
    match (is_remote, bool(cleaned), "remote" in cleaned.casefold()):
        case (True, False, _):
            return "Remote"
        case (True, True, True):
            return cleaned
        case (True, True, False):
            return f"Remote ({cleaned})"
        case (False, True, _):
            return cleaned
        case _:
            return "Unspecified"


def compute_content_hash(company_norm: str, title_norm: str, description: str) -> str:
    """Fingerprint a role within its employer to avoid cross-company false positives."""
    normalized = " ".join(f"{company_norm}\n{title_norm}\n{description}".casefold().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def detect_visa_sponsorship(text: str) -> bool:
    """Return True only when a positive sponsorship signal exists without explicit negation."""
    positive = VISA_POSITIVE_RE.search(text)
    negative = VISA_NEGATIVE_RE.search(text)
    return bool(positive and not negative)

if __name__ == '__main__':
    pass