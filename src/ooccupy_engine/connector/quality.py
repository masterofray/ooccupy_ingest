#!/usr/bin/env python3
"""Explainable job-record quality assessment and source-level quality telemetry.

WHAT THIS FILE DOES (big picture):
  - Scores each job listing from 0 to 100 based on how complete and clean it is.
  - Records a list of flags per job (for example "missing_title").
  - Tells you which flags are CRITICAL (the job should be rejected or fixed).
  - Groups per-source stats (average score, valid/rejected counts, issue counts,
    and a schema signature for drift detection).

DESIGN RULE:
  "Missing optional data" is not the same as "invalid data".
  A short description lowers the score but stays a valid record.
  An empty title makes the record invalid and critical.

HOW TO USE:
  from ..core import JobRecord
  from ..pipeline.quality import apply_quality_assessments

  report = apply_quality_assessments(jobs)
  # report["by_source"]["remotive"]["quality_avg_score"] is your source health.
"""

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
__modified__   = "2026-11-27"


import json
import hashlib
from typing      import Any, Iterable
from dataclasses import dataclass, field
from collections import Counter, defaultdict

try:
    from ..configs import logger
    from ..core    import JobRecord
except ImportError:
    # Fallback local definition so this file works standalone for tests
    # when the parent package is not importable. Keep in sync with ..core.JobRecord.
    @dataclass
    class JobRecord:  # type: ignore[no-redef]
        source          : str                  = "unknown"
        title           : str                  = ""
        company         : str                  = ""
        company_norm    : str                  = ""
        url             : str                  = ""
        description     : str                  = ""
        published_at    : str | None           = None
        location        : str | None           = None
        apply_url       : str | None           = None
        tags            : list[str]            = field(default_factory=list)
        salary_min      : float | int | None   = None
        salary_max      : float | int | None   = None
        salary_currency : str | None           = None
        salary_raw      : str | None           = None
        quality_score   : int                  = 0
        quality_flags   : list[str]            = field(default_factory=list)
        raw_meta        : dict[str, Any] | Any = field(default_factory=dict)


# --------------------------------------------------------------------------
# Score weights. Sum is intentionally above 100 so we can cap at SCORE_MAX_CAP.
# Some checks can never all fire at once, so a "full" record still hits 100.
#
# Title, company, url, description, published_at, location form the base.
# Apply URL, tags, and salary are additive extras.
# --------------------------------------------------------------------------
SCORE_MAX_CAP            : int = 100
WEIGHT_TITLE             : int = 18
WEIGHT_COMPANY           : int = 18
WEIGHT_URL               : int = 18
WEIGHT_DESC_FULL         : int = 18   # description >= DESC_LEN_FULL chars
WEIGHT_DESC_MEDIUM       : int = 13   # description >= DESC_LEN_MEDIUM chars
WEIGHT_DESC_SHORT        : int = 8    # description >= DESC_LEN_SHORT chars
WEIGHT_PUBLISHED_AT      : int = 8
WEIGHT_LOCATION          : int = 7
WEIGHT_APPLY_URL_FULL    : int = 7    # apply_url is a valid HTTP(S) URL
WEIGHT_APPLY_URL_PARTIAL : int = 3    # apply_url exists but is relative or malformed
WEIGHT_TAGS              : int = 4
WEIGHT_SALARY            : int = 5
DESC_LEN_FULL            : int = 500
DESC_LEN_MEDIUM          : int = 160
DESC_LEN_SHORT           : int = 40

# Values that should NOT be treated as a real company name.
INVALID_COMPANY_TOKENS : frozenset[str] = frozenset({"unknown", "n a", "n/a", "none", "null", "-"})
# Values that should NOT be treated as a real location.
INVALID_LOCATION_TOKENS: frozenset[str] = frozenset({"unspecified", "unknown", "n/a", "none", "null"})
# Flags that make a record unusable. Any one of these marks the record critical.
CRITICAL_FLAGS         : frozenset[str] = frozenset({
    "missing_title",
    "invalid_job_url",
    "assessment_fallback_error",
})


@dataclass(slots=True, frozen=True)
class QualityAssessment:
    """Immutable result of one job quality evaluation.

    FIELDS:
      score     Integer from 0 to 100.
      flags     Tuple of issue names (for example "missing_title").
      critical  True if at least one CRITICAL_FLAGS entry is present.

    HOW TO USE:
      result = assess_job_quality(job)
      if result.critical:
          reject(job)
      else:
          save(job)
    """
    score    : int
    flags    : tuple[str, ...]
    critical : bool

    def to_payload(self) -> dict[str, Any]:
        """Convert to a JSON-compatible dict for storage in raw_meta."""
        return {
            "score"   : self.score,
            "flags"   : list(self.flags),
            "critical": self.critical,
        }


def _safe_text(value: Any) -> str:
    """Trim any value into a string without raising.

    USE CASE:
      - Scrapers occasionally return None or non-string values.
      - Use this to normalize before scoring so you never crash on a None.
    """
    if value is None:
        return ""
    try:
        return str(value).strip()
    except Exception:
        return ""


def _safe_float(value: Any) -> float | None:
    """Parse a numeric value into a non-negative float, or None.

    RULES:
      - None and booleans become None.
      - Negative values become None.
      - Non-numeric strings become None.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed: float = float(value)
        return parsed if parsed >= 0 else None
    except (TypeError, ValueError):
        return None


def _is_valid_http_url(url: str) -> bool:
    """True if url looks like a usable http or https URL.

    CHECKS:
      - Starts with https:// and has at least one character after.
      - Or starts with http:// and has at least one character after.
      - This does NOT do full RFC validation. It is intentionally cheap.
    """
    lowered: str = url.casefold()
    if lowered.startswith("https://"):
        return len(url) > 8
    if lowered.startswith("http://"):
        return len(url) > 7
    return False


def _normalize_raw_meta(job: JobRecord) -> dict[str, Any]:
    """Guarantee job.raw_meta is a dict, even if a scraper put junk there.

    WHY THIS EXISTS:
      - Downstream code stores quality results inside raw_meta["quality"].
      - If raw_meta is a string or None, that write would crash.
      - This function repairs it once and caches the repair on the record.

    RECOVERY BEHAVIOR:
      - If raw_meta was a non-dict, its string form (capped at 500 chars)
        is stored under key "_recovered_raw_meta". Nothing is lost silently.
    """
    existing: Any = getattr(job, "raw_meta", None)
    if isinstance(existing, dict):
        return existing

    recovered: dict[str, Any] = {}
    if existing is not None:
        recovered["_recovered_raw_meta"] = str(existing)[:500]

    try:
        job.raw_meta = recovered
    except Exception:
        # Frozen or weird record. Caller still gets a working dict.
        pass
    return recovered


def assess_job_quality(job: JobRecord) -> QualityAssessment:
    """Score one job from 0 to 100 and produce flags.

    SCORING ORDER:
      1. Title, company, URL (identity layer, worth most).
      2. Description length tiers (full, medium, short, missing).
      3. Published timestamp and location.
      4. Apply URL (full HTTP credit, or partial for relative links).
      5. Tags.
      6. Salary bounds and currency consistency.

    WHY ADDITIVE:
      - Weighted so important identity fields dominate the score.
      - Missing optional fields lower score but do not fail the record.

    FAILOVER BEHAVIOR:
      - If any field accessor raises, the whole call returns
        QualityAssessment(0, ("assessment_fallback_error",), True) so a
        single broken record does not crash the batch.

    CRITICAL RESULT:
      - Only flags in CRITICAL_FLAGS set critical=True.
      - Use this to reject truly unusable records, not just low-scoring ones.
    """
    try:
        score : int       = 0
        flags : list[str] = []

        title        : str = _safe_text(getattr(job, "title", ""))
        company      : str = _safe_text(getattr(job, "company", ""))
        company_norm : str = _safe_text(getattr(job, "company_norm", "")).casefold()
        job_url      : str = _safe_text(getattr(job, "url", ""))

        if title:
            score += WEIGHT_TITLE
        else:
            flags.append("missing_title")

        if company and company_norm not in INVALID_COMPANY_TOKENS:
            score += WEIGHT_COMPANY
        else:
            flags.append("missing_or_unknown_company")

        if _is_valid_http_url(job_url):
            score += WEIGHT_URL
        else:
            flags.append("invalid_job_url")

        description        : str = _safe_text(getattr(job, "description", ""))
        description_length : int = len(description)

        if description_length >= DESC_LEN_FULL:
            score += WEIGHT_DESC_FULL
        elif description_length >= DESC_LEN_MEDIUM:
            score += WEIGHT_DESC_MEDIUM
        elif description_length >= DESC_LEN_SHORT:
            score += WEIGHT_DESC_SHORT
            flags.append("short_description")
        else:
            flags.append("missing_or_short_description")

        published_at : str = _safe_text(getattr(job, "published_at", ""))
        location     : str = _safe_text(getattr(job, "location", ""))

        if published_at:
            score += WEIGHT_PUBLISHED_AT
        else:
            flags.append("missing_published_at")

        if location and location.casefold() not in INVALID_LOCATION_TOKENS:
            score += WEIGHT_LOCATION
        else:
            flags.append("missing_location")

        apply_url : str = _safe_text(getattr(job, "apply_url", ""))
        if _is_valid_http_url(apply_url):
            score += WEIGHT_APPLY_URL_FULL
        elif apply_url:
            score += WEIGHT_APPLY_URL_PARTIAL
            flags.append("unverified_apply_url")
        else:
            flags.append("missing_direct_apply_url")

        raw_tags : Any  = getattr(job, "tags", None)
        has_tags : bool = False
        if isinstance(raw_tags, str):
            has_tags = bool(raw_tags.strip())
        elif isinstance(raw_tags, Iterable):
            has_tags = any(bool(_safe_text(tag)) for tag in raw_tags)

        if has_tags:
            score += WEIGHT_TAGS
        else:
            flags.append("no_extracted_tags")

        salary_min      : float | None = _safe_float(getattr(job, "salary_min", None))
        salary_max      : float | None = _safe_float(getattr(job, "salary_max", None))
        salary_currency : str          = _safe_text(getattr(job, "salary_currency", ""))
        salary_raw      : str          = _safe_text(getattr(job, "salary_raw", ""))

        if salary_min is not None or salary_max is not None:
            score += WEIGHT_SALARY
            if not salary_currency:
                flags.append("salary_currency_unknown")
            if salary_min is not None and salary_max is not None and salary_min > salary_max:
                flags.append("inverted_salary_range")
        elif salary_raw:
            flags.append("salary_parse_incomplete")

        final_score : int  = max(0, min(SCORE_MAX_CAP, score))
        critical    : bool = any(flag in CRITICAL_FLAGS for flag in flags)
        return QualityAssessment(final_score, tuple(flags), critical)

    except Exception:
        # Isolate unexpected record corruption so the batch keeps going.
        return QualityAssessment(0, ("assessment_fallback_error",), True)


def _compute_schema_signature(source_jobs: list[JobRecord]) -> str:
    """Compute a deterministic fingerprint of a source's payload keys.

    WHAT IT DOES:
      - Collects every source_payload_keys entry across the given jobs.
      - Sorts the unique set, then hashes it with SHA-256.
      - Any change to the raw payload structure yields a different signature.

    USE CASE:
      - Store the hash per source per run in source_quality_runs.
      - If the latest hash differs from the previous one, mark drift as "changed".

    FALLBACK:
      - If serialization fails for any reason, returns the hash of the
        baseline ["normalized-record"] so the caller always gets 64 hex chars.
    """
    try:
        key_set : set[str] = set()
        for job in source_jobs:
            meta     : Any = getattr(job, "raw_meta", None)
            raw_keys : Any = meta.get("source_payload_keys", []) if isinstance(meta, dict) else []
            if isinstance(raw_keys, Iterable) and not isinstance(raw_keys, (str, bytes)):
                for key in raw_keys:
                    if isinstance(key, str) and key.strip():
                        key_set.add(key.strip())

        source_keys     : list[str] = sorted(key_set)
        schema_material : str       = json.dumps(source_keys or ["normalized-record"], separators=(",", ":"))
        return hashlib.sha256(schema_material.encode("utf-8")).hexdigest()
    except Exception:
        return hashlib.sha256(b'["normalized-record"]').hexdigest()


def apply_quality_assessments(jobs: Iterable[JobRecord]) -> dict[str, Any]:
    """Score a batch of jobs and return per-source diagnostics.

    WHAT IT DOES:
      1. Materializes the iterable once.
      2. For each job, computes a QualityAssessment.
      3. Writes job.quality_score, job.quality_flags, and raw_meta["quality"]
         back onto the record, so downstream code can read them.
      4. Aggregates counters per source: assessed, valid, rejected,
         average score, issue counts, and schema signature.

    RETURN SHAPE:
      {
        "total"    : <int total jobs>,
        "by_source": {
          "<source name>": {
            "quality_assessed_count": <int>,
            "quality_valid_count"   : <int>,  # critical=False
            "quality_rejected_count": <int>,  # critical=True
            "quality_avg_score"     : <float>,
            "quality_issue_counts"  : { "<flag>": <count>, ... },
            "schema_signature"      : "<64 hex chars>"
          },
          ...
        }
      }

    USE CASE:
      - Call once after scraping, before ingest.
      - Log report["by_source"] into ingestion metrics to track data quality
        over time and detect parser drift.
    """
    try:
        materialized: list[JobRecord] = list(jobs) if jobs is not None else []
    except Exception:
        logger.error("Oh Bad, materialized is empty!")
        return {"total": 0, "by_source": {}}

    logger.info("Good, The materialized is not Empty!")
    groups       : dict[str, list[QualityAssessment]] = defaultdict(list)
    jobs_by_src  : dict[str, list[JobRecord]]         = defaultdict(list)
    issue_counts : dict[str, Counter[str]]            = defaultdict(Counter)

    for job in materialized:
        source_name: str               = _safe_text(getattr(job, "source", "")) or "unknown_source"
        assessment : QualityAssessment = assess_job_quality(job)

        # Mutate the record safely. If raw_meta is broken, we repair it first.
        try:
            job.quality_score = assessment.score
            job.quality_flags = list(assessment.flags)
            meta              = _normalize_raw_meta(job)
            meta["quality"]   = assessment.to_payload()
        except Exception:
            pass

        groups[source_name].append(assessment)
        jobs_by_src[source_name].append(job)
        issue_counts[source_name].update(assessment.flags)

    by_source: dict[str, dict[str, Any]] = {}
    for source, assessments in groups.items():
        scores         : list[int] = [item.score for item in assessments]
        assessed_count : int       = len(assessments)
        valid_count    : int       = sum(not item.critical for item in assessments)
        rejected_count : int       = sum(item.critical for item in assessments)
        avg_score      : float     = round(sum(scores) / assessed_count, 2) if assessed_count else 0.0

        by_source[source] = {
            "quality_assessed_count": assessed_count,
            "quality_valid_count"   : valid_count,
            "quality_rejected_count": rejected_count,
            "quality_avg_score"     : avg_score,
            "quality_issue_counts"  : dict(issue_counts[source]),
            "schema_signature"      : _compute_schema_signature(jobs_by_src[source]),
        }

    return {
        "total"    : sum(len(items) for items in groups.values()),
        "by_source": by_source,
    }


def _run_self_tests() -> None:
    """Run offline self-tests for scoring, edge cases, and failover paths.

    RUN WITH: python quality.py

    COVERAGE:
      1. A complete record should hit exactly 100 with zero flags.
      2. A partial record should score lower but stay non-critical.
      3. A broken record with corrupted raw_meta should be critical and
         should recover raw_meta into a dict.
      4. A record whose getter raises should be isolated as
         assessment_fallback_error without crashing the batch.
      5. Empty input returns {"total": 0, "by_source": {}}.
    """
    long_desc : str = "A" * 520

    complete_job: JobRecord = JobRecord(
        source          = "remotive",
        title           = "Senior Data Scientist",
        company         = "Acme AI",
        company_norm    = "acme ai",
        url             = "https://example.com/jobs/101",
        description     = long_desc,
        published_at    = "2026-11-28T08:00:00Z",
        location        = "Remote - Worldwide",
        apply_url       = "https://example.com/jobs/101/apply",
        tags            = ["python", "mlops"],
        salary_min      = 120000,
        salary_max      = 150000,
        salary_currency = "USD",
        raw_meta        = {"source_payload_keys": ["id", "title", "company", "salary"]},
    )

    partial_job: JobRecord = JobRecord(
        source          = "remotive",
        title           = "ML Engineer",
        company         = "Beta Labs",
        company_norm    = "beta labs",
        url             = "https://example.com/jobs/102",
        description     = "B" * 200,
        published_at    = None,
        location        = "Unknown",
        apply_url       = "/apply/102",
        tags            = [],
        salary_raw      = "Competitive",
        raw_meta        = {"source_payload_keys": ["id", "title", "company"]},
    )

    broken_job: JobRecord = JobRecord(
        source          = "scraped_board",
        title           = "   ",
        company         = "N/A",
        company_norm    = "n/a",
        url             = "not-a-valid-url",
        description     = "Too short",
        salary_min      = 90000,
        salary_max      = 50000,
        salary_currency = "",
        raw_meta        = "corrupted-non-dict-meta",
    )

    class _BrokenRecord:
        source: str = "corrupt_feed"

        @property
        def title(self) -> str:
            raise RuntimeError("Simulated getter crash")

    report: dict[str, Any] = apply_quality_assessments([
        complete_job,
        partial_job,
        broken_job,
        _BrokenRecord(),  # type: ignore[list-item]
    ])

    assert complete_job.quality_score == 100
    assert complete_job.quality_flags == []
    assert complete_job.raw_meta["quality"]["critical"] is False

    assert partial_job.quality_score == 70
    assert "missing_published_at" in partial_job.quality_flags
    assert "missing_location" in partial_job.quality_flags
    assert "unverified_apply_url" in partial_job.quality_flags
    assert "salary_parse_incomplete" in partial_job.quality_flags
    assert partial_job.raw_meta["quality"]["critical"] is False

    assert broken_job.quality_score == 5
    assert "missing_title" in broken_job.quality_flags
    assert "invalid_job_url" in broken_job.quality_flags
    assert "inverted_salary_range" in broken_job.quality_flags
    assert isinstance(broken_job.raw_meta, dict)
    assert broken_job.raw_meta["_recovered_raw_meta"] == "corrupted-non-dict-meta"
    assert broken_job.raw_meta["quality"]["critical"] is True

    assert report["total"] == 4
    assert report["by_source"]["remotive"]["quality_assessed_count"] == 2
    assert report["by_source"]["remotive"]["quality_valid_count"] == 2
    assert report["by_source"]["remotive"]["quality_rejected_count"] == 0
    assert report["by_source"]["remotive"]["quality_avg_score"] == 85.0
    assert len(report["by_source"]["remotive"]["schema_signature"]) == 64

    assert report["by_source"]["scraped_board"]["quality_rejected_count"] == 1
    assert report["by_source"]["corrupt_feed"]["quality_rejected_count"] == 1
    assert report["by_source"]["corrupt_feed"]["quality_issue_counts"] == {"assessment_fallback_error": 1}

    empty_report: dict[str, Any] = apply_quality_assessments([])
    assert empty_report == {"total": 0, "by_source": {}}

    logger.info("[PASS] All quality assessment and failover self-tests succeeded.")


if __name__ == "__main__":
    # Direct run executes the self-tests. Use for a fast local sanity check.
    _run_self_tests()