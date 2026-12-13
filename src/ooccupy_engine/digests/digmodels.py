#!/usr/bin/env python3

"""Small dataclasses and pure helpers that the digest pipeline passes around.

Kept in a standalone module so both :mod:`digest` (orchestration) and
:mod:`renderers` (output) can import the shared shapes without creating a
circular dependency.
"""
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.2"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-12"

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
    """One job paired with its optional match assessment and bucket label.

    Attributes
    ----------
    job:
        A :class:`JobRecord`. Typed as ``Any`` to avoid importing the core
        package here (keeps import graph acyclic).
    match:
        The :class:`MatchResult` produced by the scorer, or ``None`` when no
        profile was loaded *or* scoring failed for this record.
    bucket:
        One of ``BUCKET_STRONG`` / ``BUCKET_POSSIBLE`` / ``BUCKET_LOW`` /
        ``BUCKET_UNSCORED``. Computed once by :func:`classify_match_bucket`
        so downstream code never needs to re-derive it.
    """
    job:    Any
    match:  Any | None
    bucket: str


@dataclass(slots=True, frozen=True)
class DigestResult:
    """Frozen summary of an entire digest run, ready for rendering.

    Attributes
    ----------
    generated_at:
        ISO-8601 UTC timestamp of when :func:`digest.build_digest` finished.
    jobs:
        Tuple (not list) so the result is immutable and shareable across
        threads without defensive copying.
    strong_matches / possible_matches / low_matches:
        Pre-tallied bucket counts. **Unscored is not stored** — it is
        implicitly ``len(jobs) - (strong + possible + low)``. This avoids a
        redundant field that could drift from ``jobs``.
    profile_available:
        Whether a candidate profile was supplied. The renderers use this to
        decide whether to emit score-bearing sections at all.
    """
    generated_at:      str
    jobs:              tuple[DigestedJob, ...]
    strong_matches:    int
    possible_matches:  int
    low_matches:       int
    profile_available: bool

    @property
    def summary(self) -> str:
        """One-line human-readable description used by every renderer.

        Branches deliberately: when no profile was loaded, printing
        "0 strong matches" would be misleading — the correct framing is
        "collected but unscored". When a profile *was* loaded, the bucket
        thresholds are embedded in the summary so the reader knows what
        "strong" and "possible" mean without consulting docs.
        """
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
    """Map a MatchResult into a presentation bucket with safe score extraction.

    Bucket boundaries (from :mod:`digconstants`)
    --------------------------------------------
    * ``score >= STRONG_MATCH_THRESHOLD``   → ``BUCKET_STRONG``
    * ``score >= POSSIBLE_MATCH_THRESHOLD`` → ``BUCKET_POSSIBLE``
    * otherwise                             → ``BUCKET_LOW``

    Special cases
    -------------
    * ``match is None`` → ``BUCKET_UNSCORED`` (no profile was loaded, or the
      scorer failed for this record).
    * **``match.score is None``** → coerced to ``0`` → ``BUCKET_LOW``. This is
      a deliberate design choice: the scorer *did* run, it just returned no
      numeric score — treating that as LOW keeps the job visible in the
      reviewed list rather than pretending it was never scored.
    * **Unparseable score** (string like ``"great"``) → ``BUCKET_LOW`` with
      a warning. Never raises.

    A ``dict`` match object with a ``"score"`` key will **not** be recognized
    by ``getattr`` — this function assumes an attribute-style
    :class:`MatchResult`. If you ever pass dicts here, ``getattr`` falls back
    to ``0`` → ``BUCKET_LOW`` rather than crashing.
    """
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
    """Safely extract human-readable source name and optional attribution URL.

    Expected metadata shape (from well-behaved scrapers)::

        raw_meta = {
            "ooccupy_source": {
                "attribution": {
                    "name": "Greenhouse",
                    "url":  "https://boards.greenhouse.io/acme",
                }
            }
        }

    Degradation ladder
    ------------------
    1. If ``raw_meta`` is not a dict → ``(job.source, None)``.
    2. If ``ooccupy_source`` is missing/not a dict → ``(job.source, None)``.
    3. If ``attribution`` is missing/not a dict → ``(job.source, None)``.
    4. If ``name`` is missing/empty → ``(job.source, <url-or-None>)``.
    5. If ``url`` is not a non-empty string → ``(name, None)``.

    Any unexpected exception inside the walk is logged at DEBUG and
    downgrades to the fallback ``job.source`` name — the renderer should
    never fail just because attribution metadata is malformed.
    """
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