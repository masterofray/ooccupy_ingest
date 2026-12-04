#!/usr/bin/env python3

from __future__ import annotations
"""Conservative cross-source role identity signals.
This module proposes duplicate candidates; it never silently merges listings.
The DB remains the authority for the seven-day company/title suppression rule.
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
__modified__   = "2026-11-28"


import re
import hashlib
import logging
from datetime    import datetime, timezone
from typing      import Iterable, Any
from dataclasses import dataclass
from difflib     import SequenceMatcher
from .models     import JobRecord

logger = logging.getLogger(__name__)


# ==============================================================================
# Configuration Constants
# ==============================================================================
REMOTE_LOCATION_TOKENS: frozenset[str] = frozenset({
    "remote",
    "worldwide",
    "anywhere",
    "distributed",
})
CANONICAL_REMOTE_TOKEN: str            = "remote"
ALPHANUMERIC_PATTERN:   re.Pattern     = re.compile(r"[a-z0-9]+")

# Similarity thresholds for cross-source duplicate detection
COMPANY_SIMILARITY_THRESHOLD:       float = 0.97
DEFAULT_TITLE_SIMILARITY_THRESHOLD: float = 0.92
LOCATION_SIMILARITY_THRESHOLD:      float = 0.92

# Weighted confidence score formula (must sum to 1.0)
CONFIDENCE_WEIGHT_COMPANY:  float = 0.40
CONFIDENCE_WEIGHT_TITLE:    float = 0.40
CONFIDENCE_WEIGHT_LOCATION: float = 0.20

# Blocking settings to avoid O(N^2) pairwise scans
BLOCKING_KEY_LENGTH:      int = 3
SHORT_COMPANY_BUCKET_KEY: str = "__short__"


# ==============================================================================
# Data Structures & Internal Helpers
# ==============================================================================
@dataclass(slots=True, frozen=True)
class DuplicateCandidate:
    left_job_id:  str
    right_job_id: str
    confidence:   int
    reasons:      tuple[str, ...]


@dataclass(slots=True, frozen=True)
class _NormalizedJobView:
    """Pre-normalized fields cached once per record to avoid repeated work."""
    job:          JobRecord
    job_id:       str
    source:       str
    company_norm: str
    title_norm:   str
    location_norm: str


def _min_length_ratio_for_threshold(threshold: float) -> float:
    """Compute the tightest mathematical length ratio allowed by SequenceMatcher.

    SequenceMatcher.ratio() = 2*M / (len(A) + len(B)) <= 2*min_len / (min_len + max_len).
    If min_len / max_len is below threshold / (2 - threshold), the similarity score
    can never reach the threshold, letting us skip expensive comparisons in O(1).
    """
    clamped = max(0.0, min(1.0, threshold))
    if clamped <= 0.0:
        return 0.0
    return clamped / (2.0 - clamped)


def _passes_length_bound(len_a: int, len_b: int, min_length_ratio: float) -> bool:
    """Return True if two string lengths can mathematically reach the target similarity."""
    if len_a == 0 and len_b == 0:
        return True
    if len_a == 0 or len_b == 0:
        return False
    shorter = len_a if len_a < len_b else len_b
    longer  = len_b if len_a < len_b else len_a
    return (shorter / longer) >= min_length_ratio


def _company_blocking_keys(company_norm: str) -> tuple[str, ...]:
    """Generate prefix and suffix bucket keys so near-identical companies land together.

    Using both prefix and suffix ensures a typo at the very start of a company name
    does not prevent two matching records from sharing at least one candidate bucket.
    """
    cleaned = company_norm.strip()
    if len(cleaned) < BLOCKING_KEY_LENGTH:
        return (SHORT_COMPANY_BUCKET_KEY,)
    prefix = f"pre:{cleaned[:BLOCKING_KEY_LENGTH]}"
    suffix = f"suf:{cleaned[-BLOCKING_KEY_LENGTH:]}"
    return (prefix,) if prefix == suffix else (prefix, suffix)


def _safe_text(value: Any) -> str:
    """Safely convert nullable or non-string fields to stripped text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _safe_float(value: Any, default: float = 0.0) -> float:
    """Safely convert numeric scores to float, falling back to default on bad data."""
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_timestamp(value: Any) -> float:
    """Normalize published_at values into a comparable UTC float timestamp."""
    if value is None:
        return float("-inf")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return float("-inf")
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            dt     = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return float("-inf")
    return float("-inf")


def _build_digest_rank(job: JobRecord) -> tuple[float, float, int, float]:
    """Build a crash-proof ranking tuple for choosing the best digest representative."""
    try:
        quality   = _safe_float(getattr(job, "quality_score", 0.0))
        match     = _safe_float(getattr(job, "match_score", 0.0))
        has_apply = int(bool(_safe_text(getattr(job, "apply_url", ""))))
        published = _safe_timestamp(getattr(job, "published_at", None))
        return (quality, match, has_apply, published)
    except Exception as exc:
        logger.warning("Failed to build digest rank for job %r: %s", getattr(job, "id", None), exc)
        return (0.0, 0.0, 0, float("-inf"))


# ==============================================================================
# Core Public Functions (Signatures Preserved)
# ==============================================================================
def normalize_identity_location(value: str) -> str:
    """Normalize broad remote labels while preserving meaningful country/city terms."""
    try:
        raw_text = _safe_text(value)
        if not raw_text:
            return ""
        tokens:     list[str] = ALPHANUMERIC_PATTERN.findall(raw_text.casefold())
        normalized: list[str] = list()
        seen_remote: bool     = False

        for token in tokens:
            mapped = CANONICAL_REMOTE_TOKEN if token in REMOTE_LOCATION_TOKENS else token
            if mapped == CANONICAL_REMOTE_TOKEN:
                if seen_remote:
                    continue
                seen_remote = True
            normalized.append(mapped)

        return " ".join(normalized)
    except Exception as exc:
        # Failover: fall back to basic whitespace-collapsed lowercase string
        logger.warning("Location normalization failed for %r (%s); using basic fallback.", value, exc)
        return " ".join(_safe_text(value).casefold().split())


def role_fingerprint(job: JobRecord) -> str:
    """Build a deterministic identity key that includes location and employment type."""
    try:
        company_norm    = _safe_text(getattr(job, "company_norm", ""))
        title_norm      = _safe_text(getattr(job, "title_norm", ""))
        location_norm   = normalize_identity_location(_safe_text(getattr(job, "location", "")))
        employment_type = _safe_text(getattr(job, "employment_type", "")).casefold().replace("-", "_")

        material = "\n".join((
            company_norm,
            title_norm,
            location_norm,
            employment_type,
        ))
        return hashlib.sha256(material.encode("utf-8")).hexdigest()
    except Exception as exc:
        # Failover: hash the job ID or string representation so fingerprint never crashes ingestion
        fallback_seed = _safe_text(getattr(job, "id", "")) or repr(job)
        logger.warning("Fingerprint generation failed for job %r (%s); using ID hash fallback.", fallback_seed, exc)
        return hashlib.sha256(fallback_seed.encode("utf-8", errors="replace")).hexdigest()


def _ratio(left: str, right: str) -> float:
    """Compute string similarity ratio in [0.0, 1.0] with safe failover."""
    try:
        left_str  = _safe_text(left)
        right_str = _safe_text(right)
        if left_str == right_str:
            return 1.0
        if not left_str or not right_str:
            return 0.0
        return SequenceMatcher(None, left_str, right_str, autojunk=False).ratio()
    except Exception as exc:
        # Failover: degrade safely to exact string equality if SequenceMatcher fails
        logger.warning("SequenceMatcher failed (%s); falling back to exact equality.", exc)
        return 1.0 if _safe_text(left) == _safe_text(right) else 0.0


def _prepare_normalized_views(jobs: Iterable[JobRecord]) -> list[_NormalizedJobView]:
    """Extract and normalize valid job records once before comparison."""
    views: list[_NormalizedJobView] = list()
    for raw_job in jobs:
        if raw_job is None:
            continue
        try:
            job_id        = _safe_text(getattr(raw_job, "id", ""))
            source        = _safe_text(getattr(raw_job, "source", ""))
            company_norm  = _safe_text(getattr(raw_job, "company_norm", ""))
            title_norm    = _safe_text(getattr(raw_job, "title_norm", ""))
            location_norm = normalize_identity_location(_safe_text(getattr(raw_job, "location", "")))

            if not job_id or not company_norm or not title_norm:
                continue

            views.append(_NormalizedJobView(
                job           = raw_job,
                job_id        = job_id,
                source        = source,
                company_norm  = company_norm,
                title_norm    = title_norm,
                location_norm = location_norm,
            ))
        except Exception as exc:
            logger.warning("Skipping malformed JobRecord during normalization: %s", exc)
            continue
    return views


def _evaluate_pair(
    left:             _NormalizedJobView,
    right:            _NormalizedJobView,
    title_threshold:  float,
    min_company_len:  float,
    min_title_len:    float,
    min_location_len: float,
) -> DuplicateCandidate | None:
    """Compare two normalized records using fast length-bound pruning before fuzzy scoring."""
    if left.source == right.source or left.job_id == right.job_id:
        return None

    # Step 1: O(1) mathematical length-ratio filters before running SequenceMatcher
    if not _passes_length_bound(len(left.company_norm), len(right.company_norm), min_company_len):
        return None
    if not _passes_length_bound(len(left.title_norm), len(right.title_norm), min_title_len):
        return None
    if not _passes_length_bound(len(left.location_norm), len(right.location_norm), min_location_len):
        return None

    # Step 2: Check company similarity first (strictest threshold = fastest rejection)
    company_score = 1.0 if left.company_norm == right.company_norm else _ratio(left.company_norm, right.company_norm)
    if company_score < COMPANY_SIMILARITY_THRESHOLD:
        return None

    # Step 3: Check role title similarity
    title_score = 1.0 if left.title_norm == right.title_norm else _ratio(left.title_norm, right.title_norm)
    if title_score < title_threshold:
        return None

    # Step 4: Check normalized location similarity
    location_score = 1.0 if left.location_norm == right.location_norm else _ratio(left.location_norm, right.location_norm)
    if location_score < LOCATION_SIMILARITY_THRESHOLD:
        return None

    confidence = round(100 * (
        company_score  * CONFIDENCE_WEIGHT_COMPANY
        + title_score    * CONFIDENCE_WEIGHT_TITLE
        + location_score * CONFIDENCE_WEIGHT_LOCATION
    ))
    reasons = (
        f"company_similarity={company_score:.2f}",
        f"title_similarity={title_score:.2f}",
        f"location_similarity={location_score:.2f}",
    )
    return DuplicateCandidate(left.job_id, right.job_id, confidence, reasons)


def find_cross_source_candidates(
    jobs: Iterable[JobRecord], *, threshold: float = DEFAULT_TITLE_SIMILARITY_THRESHOLD,
) -> list[DuplicateCandidate]:
    """Return review candidates only for near-identical employer, role and location.

    Uses company prefix/suffix blocking and mathematical length-bound pruning so
    runtime scales near-linearly instead of O(N^2) across large job batches.
    """
    if jobs is None:
        return list()

    try:
        views = _prepare_normalized_views(jobs)
    except Exception as exc:
        logger.error("Failed to materialize jobs for cross-source scan: %s", exc)
        return list()

    if len(views) < 2:
        return list()

    min_company_len  = _min_length_ratio_for_threshold(COMPANY_SIMILARITY_THRESHOLD)
    min_title_len    = _min_length_ratio_for_threshold(threshold)
    min_location_len = _min_length_ratio_for_threshold(LOCATION_SIMILARITY_THRESHOLD)

    output:     list[DuplicateCandidate]    = list()
    seen_pairs: set[tuple[str, str]]        = set()

    try:
        # Build company buckets so each job is compared only against plausible company matches
        buckets: dict[str, list[int]] = {}
        for idx, view in enumerate(views):
            for key in _company_blocking_keys(view.company_norm):
                buckets.setdefault(key, list()).append(idx)

        for bucket_indices in buckets.values():
            bucket_size = len(bucket_indices)
            if bucket_size < 2:
                continue

            for pos_a in range(bucket_size):
                idx_a = bucket_indices[pos_a]
                left  = views[idx_a]

                for pos_b in range(pos_a + 1, bucket_size):
                    idx_b = bucket_indices[pos_b]
                    right = views[idx_b]

                    pair_key = (idx_a, idx_b) if idx_a < idx_b else (idx_b, idx_a)
                    if pair_key in seen_pairs:
                        continue
                    seen_pairs.add(pair_key)

                    try:
                        candidate = _evaluate_pair(
                            left             = left,
                            right            = right,
                            title_threshold  = threshold,
                            min_company_len  = min_company_len,
                            min_title_len    = min_title_len,
                            min_location_len = min_location_len,
                        )
                        if candidate is not None:
                            output.append(candidate)
                    except Exception as pair_exc:
                        logger.warning(
                            "Pair comparison failed for (%s, %s): %s",
                            left.job_id,
                            right.job_id,
                            pair_exc,
                        )
                        continue

    except Exception as exc:
        # Failover: if bucket indexing fails, fall back to a length-pruned linear scan
        logger.error("Blocking index failed (%s); falling back to length-pruned scan.", exc)
        output.clear()
        total = len(views)
        for idx_a in range(total):
            for idx_b in range(idx_a + 1, total):
                try:
                    candidate = _evaluate_pair(
                        left             = views[idx_a],
                        right            = views[idx_b],
                        title_threshold  = threshold,
                        min_company_len  = min_company_len,
                        min_title_len    = min_title_len,
                        min_location_len = min_location_len,
                    )
                    if candidate is not None:
                        output.append(candidate)
                except Exception:
                    continue

    return output


def collapse_for_digest(jobs: Iterable[JobRecord]) -> list[JobRecord]:
    """Choose one best representative per strict role fingerprint for human-facing digests.

    The original list must still be sent to ingestion so source observations and
    review candidates are retained. This is presentation-level collapsing only.
    """
    if jobs is None:
        return list()

    try:
        materialized = [job for job in jobs if job is not None]
    except Exception as exc:
        logger.error("Failed to materialize jobs for digest collapsing: %s", exc)
        return list()

    if not materialized:
        return list()

    try:
        selected:       dict[str, JobRecord]                          = {}
        selected_ranks: dict[str, tuple[float, float, int, float]]    = {}

        for job in materialized:
            try:
                existing_fp = _safe_text(getattr(job, "role_fingerprint", ""))
                key         = existing_fp or role_fingerprint(job)
                rank        = _build_digest_rank(job)

                if key not in selected or rank > selected_ranks[key]:
                    selected[key]       = job
                    selected_ranks[key] = rank
            except Exception as record_exc:
                # Failover: keep the problematic record under its object ID rather than dropping it
                fallback_key = f"err:{id(job)}"
                logger.warning("Digest grouping failed for a record (%s); preserving item.", record_exc)
                selected[fallback_key]       = job
                selected_ranks[fallback_key] = (0.0, 0.0, 0, float("-inf"))

        # Preserve original input order while emitting strictly one winner per fingerprint
        winning_object_ids = {id(job) for job in selected.values()}
        return [job for job in materialized if id(job) in winning_object_ids]

    except Exception as exc:
        # Failover: fail open by deduplicating on raw job.id so digest delivery still succeeds
        logger.error("Digest collapsing encountered a fatal error (%s); returning ID-unique fallback.", exc)
        seen_ids: set[str]        = set()
        fallback: list[JobRecord] = list()
        for job in materialized:
            jid = _safe_text(getattr(job, "id", "")) or str(id(job))
            if jid not in seen_ids:
                seen_ids.add(jid)
                fallback.append(job)
        return fallback

# ==============================================================================
# Standalone Test Suite
# ==============================================================================
if __name__ == '__main__':
    import time

    logging.basicConfig(level=logging.ERROR)

    # Provide a local mock model when running this script standalone outside the package
    if JobRecord is Any:
        @dataclass(slots=True, frozen=True)
        class _MockJobRecord:
            id:               str
            source:           str
            company_norm:     str
            title_norm:       str
            location:         str
            employment_type:  str | None = None
            role_fingerprint: str | None = None
            quality_score:    float      = 0.0
            match_score:      float      = 0.0
            apply_url:        str | None = None
            published_at:     Any        = None

        TestJobRecord = _MockJobRecord
    else:
        TestJobRecord = JobRecord

    # 1. Test location normalization and remote token deduplication
    assert normalize_identity_location("Remote / Worldwide - Anywhere (US)") == "remote us"
    assert normalize_identity_location("Jakarta, Indonesia")                 == "jakarta indonesia"
    assert normalize_identity_location(None)                                 == ""  # type: ignore[arg-type]

    # 2. Test deterministic role fingerprinting & failover on invalid objects
    job_fp_1 = TestJobRecord(
        id              = "fp-1",
        source          = "linkedin",
        company_norm    = "acme corp",
        title_norm      = "senior data scientist",
        location        = "Remote / Worldwide",
        employment_type = "Full-Time",
    )
    job_fp_2 = TestJobRecord(
        id              = "fp-2",
        source          = "greenhouse",
        company_norm    = "acme corp",
        title_norm      = "senior data scientist",
        location        = "Distributed",
        employment_type = "full_time",
    )
    assert role_fingerprint(job_fp_1) == role_fingerprint(job_fp_2)
    assert len(role_fingerprint(object())) == 64  # Failover produces valid SHA-256 hex

    # 3. Test cross-source fuzzy matching, same-source filtering, and suffix blocking
    jobs_batch = [
        TestJobRecord(
            id           = "job-1",
            source       = "linkedin",
            company_norm = "pt tokopedia teknologi digital indonesia",
            title_norm   = "lead data scientist",
            location     = "Jakarta Indonesia",
        ),
        TestJobRecord(
            id           = "job-2",
            source       = "greenhouse",
            company_norm = "pt tokopedia teknologi digital indonesia",
            title_norm   = "lead data scientists",
            location     = "Jakarta, Indonesia",
        ),
        # Same source as job-1 -> must NOT be paired with job-1, but SHOULD pair with job-2
        TestJobRecord(
            id           = "job-3",
            source       = "linkedin",
            company_norm = "pt tokopedia teknologi digital indonesia",
            title_norm   = "lead data scientist",
            location     = "Jakarta Indonesia",
        ),
        # Leading character typo -> caught by suffix blocking ("sia")
        TestJobRecord(
            id           = "job-4",
            source       = "lever",
            company_norm = "xt tokopedia teknologi digital indonesia",
            title_norm   = "lead data scientist",
            location     = "Jakarta Indonesia",
        ),
        # Distinct company -> rejected immediately by blocking & length pruning
        TestJobRecord(
            id           = "job-5",
            source       = "workday",
            company_norm = "gojek",
            title_norm   = "lead data scientist",
            location     = "Jakarta Indonesia",
        ),
    ]

    candidates = find_cross_source_candidates(jobs_batch)
    paired_ids = {(c.left_job_id, c.right_job_id) for c in candidates}

    assert ("job-1", "job-2") in paired_ids
    assert ("job-2", "job-3") in paired_ids
    assert ("job-1", "job-4") in paired_ids
    assert ("job-1", "job-3") not in paired_ids  # Same source excluded
    assert all("job-5" not in pair for pair in paired_ids)

    # 4. Test digest collapsing with mixed timezone datetimes, missing fingerprints & failover
    shared_fp = role_fingerprint(job_fp_1)
    digest_inputs = [
        TestJobRecord(
            id               = "d-low",
            source           = "jobstreet",
            company_norm     = "acme corp",
            title_norm       = "senior data scientist",
            location         = "Remote",
            employment_type  = "full_time",
            role_fingerprint = None,  # Forces fallback call to role_fingerprint()
            quality_score    = 85.0,
            match_score      = 90.0,
            apply_url        = "https://example.com/apply/1",
            published_at     = datetime(2026, 11, 20, 10, 0),  # Naive datetime
        ),
        TestJobRecord(
            id               = "d-high",
            source           = "greenhouse",
            company_norm     = "acme corp",
            title_norm       = "senior data scientist",
            location         = "Worldwide",
            employment_type  = "Full-Time",
            role_fingerprint = shared_fp,
            quality_score    = 85.0,
            match_score      = 90.0,
            apply_url        = "https://example.com/apply/2",
            published_at     = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc),  # Aware datetime
        ),
        TestJobRecord(
            id               = "d-unique",
            source           = "lever",
            company_norm     = "beta labs",
            title_norm       = "ml engineer",
            location         = "Remote",
            employment_type  = "full_time",
            quality_score    = 75.0,
            match_score      = 80.0,
            apply_url        = None,
            published_at     = "2026-11-28T08:30:00Z",  # ISO string timestamp
        ),
        None,  # Malformed null entry to verify failover resilience
    ]

    collapsed = collapse_for_digest(digest_inputs)  # type: ignore[arg-type]
    collapsed_ids = [j.id for j in collapsed]
    assert collapsed_ids == ["d-high", "d-unique"]

    # 5. Quick benchmark check on 2,000 records across 200 companies
    synthetic_jobs = [
        TestJobRecord(
            id           = f"bench-{i}",
            source       = "source_a" if i % 2 == 0 else "source_b",
            company_norm = f"company_{i % 200}",
            title_norm   = f"data scientist role {i % 25}",
            location     = "Remote Indonesia",
        )
        for i in range(2000)
    ]
    t0 = time.perf_counter()
    bench_results = find_cross_source_candidates(synthetic_jobs)
    elapsed_ms = (time.perf_counter() - t0) * 1000

    logger.info(f"All assertions passed! Found {len(bench_results)} duplicates in 2,000 jobs ({elapsed_ms:.2f} ms).")