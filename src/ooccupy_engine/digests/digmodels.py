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

from typing        import Any
from dataclasses   import dataclass
from ..configs     import logger
from .digconstants import (BUCKET_LOW,
                           BUCKET_POSSIBLE,
                           BUCKET_STRONG,
                           BUCKET_UNSCORED,
                           POSSIBLE_MATCH_THRESHOLD,
                           STRONG_MATCH_THRESHOLD)

# ==============================================
# Data Structures
# ==============================================
@dataclass(slots=True, frozen=True)
class DigestedJob:
    job:    Any
    match:  Any | None
    bucket: str


@dataclass(slots=True, frozen=True)
class DigestResult:
    generated_at:      str
    jobs:              tuple[DigestedJob, ...]
    strong_matches:    int
    possible_matches:  int
    low_matches:       int
    profile_available: bool

    @property
    def summary(self) -> str:
        total = len(self.jobs)
        if not self.profile_available:
            return f"{total} jobs collected (unscored; no candidate profile loaded)."
        return (
            f"{total} jobs reviewed: {self.strong_matches} strong matches "
            f"({STRONG_MATCH_THRESHOLD}+), {self.possible_matches} possible matches "
            f"({POSSIBLE_MATCH_THRESHOLD}-{STRONG_MATCH_THRESHOLD - 1}), "
            f"and {self.low_matches} lower-fit roles."
        )


# ==============================================
# Domain & Attribution Helpers
# ==============================================
def classify_match_bucket(match: Any | None) -> str:
    """Map a MatchResult into a presentation bucket with safe score extraction."""
    if match is None:
        return BUCKET_UNSCORED
    try:
        raw_score = getattr(match, "score", 0)
        score     = int(raw_score) if raw_score is not None else 0
    except (TypeError, ValueError) as exc:
        logger.warning("Invalid match score %r (%s); classifying as low.", getattr(match, "score", None), exc)
        return BUCKET_LOW

    if score >= STRONG_MATCH_THRESHOLD:
        return BUCKET_STRONG
    if score >= POSSIBLE_MATCH_THRESHOLD:
        return BUCKET_POSSIBLE
    return BUCKET_LOW


def resolve_source_attribution(job: Any) -> tuple[str, str | None]:
    """Safely extract human-readable source name and optional attribution URL."""
    fallback_source = str(getattr(job, "source", "unknown") or "unknown")
    try:
        raw_meta = getattr(job, "raw_meta", None)
        if not isinstance(raw_meta, dict):
            return fallback_source, None

        source_meta = raw_meta.get("ooccupy_source")
        if not isinstance(source_meta, dict):
            return fallback_source, None

        attribution = source_meta.get("attribution")
        if not isinstance(attribution, dict):
            return fallback_source, None

        raw_name    = attribution.get("name")
        source_name = str(raw_name).strip() if raw_name else fallback_source
        raw_url     = attribution.get("url")
        source_url  = str(raw_url).strip() if isinstance(raw_url, str) and raw_url.strip() else None
        return source_name or fallback_source, source_url
    except Exception as exc:
        logger.debug("Source attribution extraction failed (%s); using fallback source.", exc)
        return fallback_source, None

if __name__ == '__main__':
    pass