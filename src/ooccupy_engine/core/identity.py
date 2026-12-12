#!/usr/bin/env python3

from __future__ import annotations
"""Conservative cross-source role identity signals.

WHAT THIS FILE DOES (big picture):
  1. Normalizes location text so "Remote" and "Worldwide" and "Anywhere"
     all map to the same canonical token, so they compare as equal.
  2. Builds a deterministic role fingerprint (SHA-256) that uniquely identifies
     a (company, title, location, employment_type) tuple.
  3. Finds cross-source duplicate candidates: two listings from DIFFERENT
     sources that are near-identical in company, title, and location.
  4. Collapses a job list down to one representative per role fingerprint
     for human-facing digests (email, UI).

SAFETY RULE:
  This module PROPOSES duplicates. It never silently merges or deletes.
  The database remains the authority for the seven-day company/title
  suppression rule. Candidates are stored for human review.

WHY CONSERVATIVE:
  Two different openings at the same employer can share a title.
  The thresholds here are strict on purpose: only near-identical rows
  are flagged, and even then only for review.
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
__modified__   = "2026-12-12"


import re
import hashlib
from datetime    import datetime, timezone
from typing      import Iterable, Any
from dataclasses import dataclass
from difflib     import SequenceMatcher
from .models     import JobRecord
from ..configs   import logger

# ==============================================================================
# Configuration Constants
#
# These are tuning knobs. Change with care, because the algorithm downstream
# (blocking, length-bound pruning, weighted confidence) assumes they are
# consistent with each other.
# ==============================================================================

# Tokens that all mean "the role is not tied to a specific place".
# They get collapsed to CANONICAL_REMOTE_TOKEN during normalization so
# "Remote / Worldwide" and "Anywhere" and "Distributed" all compare equal.
CANONICAL_REMOTE_TOKEN: str            = "remote"
REMOTE_LOCATION_TOKENS: frozenset[str] = frozenset({
    "remote",
    "worldwide",
    "anywhere",
    "distributed",
})

# Regex used to tokenize a location string. Anything that is not a lowercase
# letter or digit becomes a separator. "Jakarta, Indonesia (Remote)" becomes
# ["jakarta", "indonesia", "remote"].
ALPHANUMERIC_PATTERN:   re.Pattern     = re.compile(r"[a-z0-9]+")

# Similarity thresholds for cross-source duplicate detection.
# Range is 0.0 to 1.0 where 1.0 means identical.
# Company is the strictest because company names come from a small vocabulary.
COMPANY_SIMILARITY_THRESHOLD:       float = 0.97
# Titles vary more, so we allow a little more drift.
DEFAULT_TITLE_SIMILARITY_THRESHOLD: float = 0.92
# Locations come from many formats, so the same threshold as titles.
LOCATION_SIMILARITY_THRESHOLD:      float = 0.92

# Weighted confidence score formula. MUST sum to 1.0.
# The final confidence is round(100 * (w_company * s_company
#                                     + w_title * s_title
#                                     + w_location * s_location)).
CONFIDENCE_WEIGHT_COMPANY:  float = 0.40
CONFIDENCE_WEIGHT_TITLE:    float = 0.40
CONFIDENCE_WEIGHT_LOCATION: float = 0.20

# Blocking settings. "Blocking" means bucketing so we do not compare every
# pair of jobs (O(N^2)). Instead we compare only jobs that share a bucket key.
#
# BLOCKING_KEY_LENGTH: how many characters of the company name form the key.
#   3 is a safe minimum to keep buckets small but not empty.
BLOCKING_KEY_LENGTH:      int = 3

# Fallback bucket for company names shorter than BLOCKING_KEY_LENGTH.
# All ultra-short companies share this single bucket.
SHORT_COMPANY_BUCKET_KEY: str = "__short__"


# ==============================================================================
# Data Structures & Internal Helpers
# ==============================================================================

@dataclass(slots=True, frozen=True)
class DuplicateCandidate:
    """HELP: One proposed duplicate pair waiting for human review.

    FIELDS:
      left_job_id   ID of the first job in the pair.
      right_job_id  ID of the second job in the pair.
      confidence    Weighted 0..100 confidence that they are the same role.
      reasons       Human-readable list of similarity signals.

    WHAT TO DO WITH IT:
      - Insert into the job_identity_candidates table with status='review'.
      - A human reviews and sets status to 'confirmed' or 'dismissed'.
      - Never auto-merge just because a candidate exists.
    """
    left_job_id:  str
    right_job_id: str
    confidence:   int
    reasons:      tuple[str, ...]


@dataclass(slots=True, frozen=True)
class _NormalizedJobView:
    """HELP: A cached, pre-normalized view of one job, built once per batch.

    WHY THIS EXISTS:
      - The comparison loop touches each job many times (length checks,
        ratio checks, bucket lookups).
      - Pulling attributes off the raw JobRecord repeatedly is slow and
        can fail if a field is None or has an odd type.
      - This view captures the safe, already-normalized fields once.

    FIELDS:
      job           The original JobRecord, kept so the caller still has it.
      job_id        Job ID as a string.
      source        Source name, used to reject same-source pairs.
      company_norm  Trimmed company_norm.
      title_norm    Trimmed title_norm.
      location_norm Location after normalize_identity_location().
    """
    job:           JobRecord
    job_id:        str
    source:        str
    company_norm:  str
    title_norm:    str
    location_norm: str


def _min_length_ratio_for_threshold(threshold: float) -> float:
    """HELP: Precompute the minimum length ratio two strings must have to reach a similarity threshold.

    THE MATH (why this works, no black magic):
      SequenceMatcher.ratio() is defined as:
          ratio = 2 * M / (len(A) + len(B))
      where M is the number of matching characters. The maximum ratio is
      achieved when both strings fully match each other:
          M_max     = min(len(A), len(B)) = min_len
          denom_max = min_len + max_len
          ratio_max = 2 * min_len / (min_len + max_len)
      We want to know: for what min_len/max_len can ratio_max reach threshold?
          2 * min_len / (min_len + max_len) >= threshold
          2 * min_len >= threshold * (min_len + max_len)
          min_len * (2 - threshold) >= threshold * max_len
          min_len / max_len >= threshold / (2 - threshold)
      So if min_len/max_len is below threshold/(2-threshold), no amount of
      clever matching can reach the threshold. We can skip the expensive
      SequenceMatcher call entirely and just compare lengths.

    WHY THIS MATTERS:
      - The naive approach calls SequenceMatcher on every pair, which is O(N^2)
        and expensive (SequenceMatcher is roughly O(len_a * len_b)).
      - This check is O(1) and rejects most pairs before they cost anything.

    ARGUMENTS:
      threshold  Target similarity, 0.0..1.0.

    RETURNS:
      A ratio r in [0.0, 1.0]. If min_len/max_len < r, skip the pair.

    EXAMPLE:
      threshold=0.92 -> r = 0.92 / (2 - 0.92) = 0.92 / 1.08 = 0.8518...
      So two strings whose lengths differ by more than ~15 percent cannot
      possibly score 0.92. Skip them.
    """
    clamped = max(0.0, min(1.0, threshold))
    if clamped <= 0.0:
        # Threshold 0 means every pair is allowed. Return 0 to allow all ratios.
        return 0.0
    return clamped / (2.0 - clamped)


def _passes_length_bound(len_a: int, len_b: int, min_length_ratio: float) -> bool:
    """HELP: Fast O(1) check that two string lengths can reach the target similarity.

    RULES:
      - Both lengths zero: pass (both are empty, they are equal).
      - Exactly one length zero: fail (an empty string cannot be similar).
      - Otherwise: pass if min_len / max_len >= min_length_ratio.

    HOW TO USE IT:
      Call this BEFORE SequenceMatcher. If it returns False, you know the pair
      cannot possibly reach threshold, so you can skip the expensive call.
    """
    if len_a == 0 and len_b == 0:
        return True
    if len_a == 0 or len_b == 0:
        return False
    shorter = len_a if len_a < len_b else len_b
    longer  = len_b if len_a < len_b else len_a
    return (shorter / longer) >= min_length_ratio


def _company_blocking_keys(company_norm: str) -> tuple[str, ...]:
    """HELP: Produce bucket keys so similar company names land in the same bucket.

    WHY BOTH PREFIX AND SUFFIX:
      A single prefix key would miss pairs where the typo is at the very start.
          "acme corp" -> pre:acm
          "xcme corp" -> pre:xcm   (different bucket, missed)
      Adding a suffix key catches the pair via the suffix:
          "acme corp" -> suf:orp
          "xcme corp" -> suf:orp   (same bucket, caught)

    BUCKET KEY SHAPE:
      "pre:abc"  first BLOCKING_KEY_LENGTH characters of the cleaned company
      "suf:xyz"  last BLOCKING_KEY_LENGTH characters of the cleaned company

    EDGE CASES:
      - Company shorter than BLOCKING_KEY_LENGTH goes into SHORT_COMPANY_BUCKET_KEY.
        That is a single shared bucket. Rare, so the cost is acceptable.
      - If prefix equals suffix, only one key is returned (avoids a duplicate bucket).
    """
    if BLOCKING_KEY_LENGTH <= 0:
            return (SHORT_COMPANY_BUCKET_KEY,)

        cleaned = company_norm.strip()
        if len(cleaned) < BLOCKING_KEY_LENGTH:
            return (SHORT_COMPANY_BUCKET_KEY,)

        prefix_slice = cleaned[:BLOCKING_KEY_LENGTH]
        suffix_slice = cleaned[-BLOCKING_KEY_LENGTH:]

        prefix_key = f"pre:{prefix_slice}"
        if prefix_slice == suffix_slice:
            return (prefix_key,)

        return (prefix_key, f"suf:{suffix_slice}")


def _safe_text(value: Any) -> str:
    """HELP: Convert any value to a trimmed string without raising.

    USE CASE:
      Scrapers return None or non-string values. Normalize before comparisons
      so you never crash on a bad record. None becomes "", non-strings are
      stringified and trimmed.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _safe_float(value: Any, default: float = 0.0) -> float:
    """HELP: Convert any value to a float, falling back to default on failure.

    USE CASE:
      Used by _build_digest_rank to safely extract quality_score and
      match_score for sorting. A broken numeric field should not crash
      the digest build.
    """
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_timestamp(value: Any) -> float:
    """HELP: Normalize any published_at shape into a comparable float timestamp.

    WHY NOT JUST CONVERT TO DATETIME:
      - Values arrive as None, int (epoch seconds), float, aware datetime,
        naive datetime, ISO string with Z, or ISO string with offset.
      - We want a single sortable number, and float works for all cases.

    COMPARISON SEMANTICS:
      - None or unparseable becomes float("-inf"), so it sorts last
        when ascending. That is intentional: unknown dates are worst.
      - Naive datetimes are treated as UTC.
      - "Z" suffix is rewritten to "+00:00" so fromisoformat can parse it.
    """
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
    """HELP: Build the ranking tuple used to pick one winner per role fingerprint.

    TUPLE ORDER (highest priority first):
      1. quality_score        Higher is better (more complete listing).
      2. match_score          Higher is better (better fit for the candidate).
      3. has_apply            Has a direct apply URL (1) vs not (0).
      4. published timestamp  Newer is better (larger float).

    HOW COMPARISON WORKS:
      Python tuples compare element by element, so the caller can just do
      "if new_rank > old_rank: replace". No custom comparator needed.

    FAILOVER:
      If any field accessor raises, return the lowest possible rank so this
      job never wins over a healthy one. Log a warning so you can investigate.
    """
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
# Core Public Functions
# ==============================================================================

def normalize_identity_location(value: str) -> str:
    """HELP: Canonicalize a location string so remote variants compare equal.

    WHAT IT DOES:
      1. Lowercases and tokenizes into alphanumeric words.
      2. Every token in REMOTE_LOCATION_TOKENS maps to "remote".
      3. "remote" appears at most once (duplicates are dropped).
      4. Other tokens (city, country) are preserved in original order.

    EXAMPLES:
      "Remote / Worldwide - Anywhere (US)" -> "remote us"
      "Jakarta, Indonesia"                 -> "jakarta indonesia"
      "Distributed"                        -> "remote"
      None                                 -> ""

    WHY THIS ORDER:
      "Jakarta (Remote)" -> "jakarta remote" which matches
      "Remote - Jakarta" -> "remote jakarta"
      Not identical but both contain "jakarta" and "remote", and the
      similarity check downstream tolerates word-order differences.

    FAILOVER:
      If anything raises, fall back to plain lowercased, whitespace-collapsed
      text. It is worse but it never crashes the batch.
    """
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
                # Only include "remote" once, even if the input repeats it.
                if seen_remote:
                    continue
                seen_remote = True
            normalized.append(mapped)

        return " ".join(normalized)
    except Exception as exc:
        logger.warning("Location normalization failed for %r (%s); using basic fallback.", value, exc)
        return " ".join(_safe_text(value).casefold().split())


def role_fingerprint(job: JobRecord) -> str:
    """HELP: Build a deterministic SHA-256 identity key for one job.

    COMPONENTS (in this exact order, joined by newline):
      company_norm
      title_norm
      location_norm (after normalize_identity_location)
      employment_type (casefold, dashes replaced by underscores)

    WHY THESE FOUR:
      - Two listings that share all four components are almost certainly
        the same opening, even from different sources.
      - Two openings at the same employer, even with the same title, usually
        differ in location or employment_type, so they get different keys.

    STABILITY:
      Same inputs always produce the same hash. That means the fingerprint
      can be stored in the database and reused across runs.

    FAILOVER:
      If any field accessor raises, hash the job.id (or repr of the object)
      so ingestion never crashes. The fallback is not dedupe-worthy but it
      is safe.

    USE CASE:
      - Populate role_fingerprint on every ingested job.
      - Later use it for digest collapsing and duplicate review.
    """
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
        fallback_seed = _safe_text(getattr(job, "id", "")) or repr(job)
        logger.warning("Fingerprint generation failed for job %r (%s); using ID hash fallback.", fallback_seed, exc)
        return hashlib.sha256(fallback_seed.encode("utf-8", errors="replace")).hexdigest()


def _ratio(left: str, right: str) -> float:
    """HELP: Compute a similarity ratio between two strings, 0.0 to 1.0.

    FAST PATHS:
      - Identical strings return 1.0 without calling SequenceMatcher.
      - Any empty string returns 0.0 without calling SequenceMatcher.

    WHY autojunk=False:
      SequenceMatcher has a default "autojunk" heuristic that treats any
      element appearing in more than 1 percent of a long sequence as
      unimportant. For short strings like titles and company names, this
      hurts matching ("engineer" appearing twice would be ignored).
      Turning it off makes similarity behave predictably.

    FAILOVER:
      If SequenceMatcher raises, fall back to exact equality. Slightly less
      precise, but never crashes the batch.
    """
    try:
        left_str  = _safe_text(left)
        right_str = _safe_text(right)
        if left_str == right_str:
            return 1.0
        if not left_str or not right_str:
            return 0.0
        return SequenceMatcher(None, left_str, right_str, autojunk=False).ratio()
    except Exception as exc:
        logger.warning("SequenceMatcher failed (%s); falling back to exact equality.", exc)
        return 1.0 if _safe_text(left) == _safe_text(right) else 0.0


def _prepare_normalized_views(jobs: Iterable[JobRecord]) -> list[_NormalizedJobView]:
    """HELP: Turn raw JobRecord objects into cached, normalized views.

    WHY A SEPARATE PASS:
      _evaluate_pair touches each job many times. Doing normalization inline
      means hundreds of attribute reads and possibly broken values on
      every call. One pass up front makes the pair loop faster and safer.

    FILTERS:
      - Skips None entries.
      - Skips jobs missing id, company_norm, or title_norm, because those
        can never form a meaningful identity signal.
      - Skips jobs whose attribute access raises, logging a warning so you
        know a record was bad.

    RETURNS:
      A list of _NormalizedJobView. Order matches the input order of jobs
      that survived filtering.
    """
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

            # Missing identity components means we cannot compare this job at all.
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
    """HELP: Decide whether two normalized jobs are a duplicate candidate.

    EVALUATION ORDER (cheapest checks first, so expensive ones rarely run):
      1. Same source OR same job_id      -> reject immediately.
      2. Length bound on company         -> reject if mathematically impossible.
      3. Length bound on title           -> reject if mathematically impossible.
      4. Length bound on location        -> reject if mathematically impossible.
      5. Company similarity below 0.97   -> reject.
      6. Title similarity below threshold -> reject.
      7. Location similarity below 0.92  -> reject.
      8. All passed: emit DuplicateCandidate with weighted confidence.

    WHY THIS ORDER:
      Length checks are O(1). SequenceMatcher is O(len_a * len_b). Company
      has the strictest threshold, so it rejects the most pairs for the
      least work.

    WHY SAME-SOURCE IS REJECTED:
      The dedupe goal is CROSS-source only. Two listings from the same
      source with the same content are handled by the ingestion idempotency
      layer, not by this review queue.

    RETURNS:
      A DuplicateCandidate, or None if the pair failed any check.
    """
    if left.source == right.source or left.job_id == right.job_id:
        return None

    # Step 1: O(1) mathematical length-ratio filters before running SequenceMatcher.
    if not _passes_length_bound(len(left.company_norm), len(right.company_norm), min_company_len):
        return None
    if not _passes_length_bound(len(left.title_norm), len(right.title_norm), min_title_len):
        return None
    if not _passes_length_bound(len(left.location_norm), len(right.location_norm), min_location_len):
        return None

    # Step 2: Check company similarity first (strictest threshold = fastest rejection).
    # Short-circuit: if the strings are literally equal, skip SequenceMatcher.
    company_score = 1.0 if left.company_norm == right.company_norm else _ratio(left.company_norm, right.company_norm)
    if company_score < COMPANY_SIMILARITY_THRESHOLD:
        return None

    # Step 3: Check role title similarity.
    title_score = 1.0 if left.title_norm == right.title_norm else _ratio(left.title_norm, right.title_norm)
    if title_score < title_threshold:
        return None

    # Step 4: Check normalized location similarity.
    location_score = 1.0 if left.location_norm == right.location_norm else _ratio(left.location_norm, right.location_norm)
    if location_score < LOCATION_SIMILARITY_THRESHOLD:
        return None

    # Step 5: Weighted confidence. Weights sum to 1.0, so the result is 0..100.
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
    """HELP: Return candidate duplicate pairs across different sources.

    ALGORITHM OVERVIEW:
      1. Normalize all jobs once (see _prepare_normalized_views).
      2. Precompute minimum length ratios for each similarity threshold
         so that _evaluate_pair can cheaply reject impossible pairs.
      3. Group jobs into buckets by company prefix and suffix. Only jobs
         sharing at least one bucket are compared, so this is NOT O(N^2).
      4. For each bucket, compare every pair once. A seen_pairs set
         prevents re-checking pairs that share two buckets (prefix match
         AND suffix match).
      5. For each surviving pair, run _evaluate_pair and collect candidates.

    WHY BUCKETING MATTERS:
      Without bucketing, this is pairwise over every job, which explodes
      at 10,000 jobs (about 50 million comparisons). With bucketing,
      only pairs with a similar company name are ever compared, which
      scales near-linearly for realistic data.

    FAILOVER:
      If bucketing itself fails (for example, an unexpected key error),
      fall back to a plain linear scan with the same length-bound pruning.
      Slower, but correct and still bounded.

    RETURNS:
      A list of DuplicateCandidate, each with a confidence score and reasons.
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

    # Precompute the minimum length ratio allowed by each threshold once.
    # These are passed into every _evaluate_pair call.
    min_company_len  = _min_length_ratio_for_threshold(COMPANY_SIMILARITY_THRESHOLD)
    min_title_len    = _min_length_ratio_for_threshold(threshold)
    min_location_len = _min_length_ratio_for_threshold(LOCATION_SIMILARITY_THRESHOLD)

    output:     list[DuplicateCandidate]    = list()
    seen_pairs: set[tuple[str, str]]        = set()

    try:
        # Build company buckets. Each job lands in 1 or 2 buckets.
        # Index of the job (not the id) is used because it is cheap and unique.
        buckets: dict[str, list[int]] = {}
        for idx, view in enumerate(views):
            for key in _company_blocking_keys(view.company_norm):
                buckets.setdefault(key, list()).append(idx)

        for bucket_indices in buckets.values():
            bucket_size = len(bucket_indices)
            if bucket_size < 2:
                # No pairs possible in this bucket.
                continue

            for pos_a in range(bucket_size):
                idx_a = bucket_indices[pos_a]
                left  = views[idx_a]

                for pos_b in range(pos_a + 1, bucket_size):
                    idx_b = bucket_indices[pos_b]
                    right = views[idx_b]

                    # De-dupe: if these two indices already got compared in
                    # another bucket, skip. Always store in ascending order.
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
                        # One broken pair should not abort the whole scan.
                        logger.warning(
                            "Pair comparison failed for (%s, %s): %s",
                            left.job_id,
                            right.job_id,
                            pair_exc,
                        )
                        continue

    except Exception as exc:
        # Failover: linear scan with the same length-bound pruning.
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
    """HELP: Pick one best representative per role fingerprint for a digest.

    PROBLEM THIS SOLVES:
      A digest email should not show the same role five times because five
      sources mentioned it. But ingestion still needs every source record.

    WHAT THIS DOES:
      1. Groups jobs by role_fingerprint (stored field, or computed if missing).
      2. Within each group, keeps the job with the highest digest rank
         (quality_score, match_score, has_apply_url, published date).
      3. Returns survivors in ORIGINAL INPUT ORDER, so downstream code does
         not need to re-sort.

    CRITICAL WARNING:
      Do not use this output for ingestion. Send the full original list to
      the ingestion client. This function is presentation-only. It exists
      so the digest does not look spammy.

    FAILOVER:
      - Per-record failures keep the record under an "err:<id>" key so it is
        not silently dropped.
      - Whole-function failure falls back to plain job.id deduplication,
        which is not ideal but guarantees the digest still ships.

    RETURNS:
      A new list of JobRecord. May be shorter than the input. May be empty
      if the input is empty.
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
        # Map from fingerprint to the best job seen so far for that fingerprint.
        selected:       dict[str, JobRecord]                          = {}
        # Map from fingerprint to that job's rank tuple (for comparison).
        selected_ranks: dict[str, tuple[float, float, int, float]]    = {}

        for job in materialized:
            try:
                # Prefer the precomputed field. Fall back to computing it now.
                existing_fp = _safe_text(getattr(job, "role_fingerprint", ""))
                key         = existing_fp or role_fingerprint(job)
                rank        = _build_digest_rank(job)

                # First time we see this key, or a better rank arrived.
                if key not in selected or rank > selected_ranks[key]:
                    selected[key]       = job
                    selected_ranks[key] = rank
            except Exception as record_exc:
                # Failure during grouping. Preserve the record under a unique key
                # so it survives to the digest. Do not drop it.
                fallback_key = f"err:{id(job)}"
                logger.warning("Digest grouping failed for a record (%s); preserving item.", record_exc)
                selected[fallback_key]       = job
                selected_ranks[fallback_key] = (0.0, 0.0, 0, float("-inf"))

        # Build a set of winners by object identity. This is safer than job.id
        # because a valid JobRecord could theoretically share an id with a
        # broken record.
        winning_object_ids = {id(job) for job in selected.values()}
        return [job for job in materialized if id(job) in winning_object_ids]

    except Exception as exc:
        # Total failure. Fall back to dedupe on job.id so the digest still ships.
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
#
# Run: python identity.py
# What it proves:
#   1. Location normalization collapses remote variants.
#   2. Fingerprint is deterministic across case/hyphen differences.
#   3. Cross-source pairing works, same-source is excluded, and suffix
#      blocking catches a typo at the start of a company name.
#   4. Digest collapsing picks the better-ranked job per fingerprint.
#   5. Performance is acceptable on 2,000 synthetic jobs.
# ==============================================================================
if __name__ == '__main__':
    import time

    # Standalone mock when running outside the package.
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

    # 1. Location normalization.
    assert normalize_identity_location("Remote / Worldwide - Anywhere (US)") == "remote us"
    assert normalize_identity_location("Jakarta, Indonesia")                 == "jakarta indonesia"
    assert normalize_identity_location(None)                                 == ""  # type: ignore[arg-type]

    # 2. Fingerprint determinism and failover.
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
    assert len(role_fingerprint(object())) == 64  # Failover produces valid SHA-256 hex.

    # 3. Cross-source pairing, same-source filtering, suffix blocking.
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
        TestJobRecord(
            id           = "job-3",
            source       = "linkedin",
            company_norm = "pt tokopedia teknologi digital indonesia",
            title_norm   = "lead data scientist",
            location     = "Jakarta Indonesia",
        ),
        TestJobRecord(
            id           = "job-4",
            source       = "lever",
            company_norm = "xt tokopedia teknologi digital indonesia",
            title_norm   = "lead data scientist",
            location     = "Jakarta Indonesia",
        ),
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
    assert ("job-1", "job-3") not in paired_ids  # Same source excluded.
    assert all("job-5" not in pair for pair in paired_ids)

    # 4. Digest collapsing with mixed timestamps and a None entry.
    shared_fp = role_fingerprint(job_fp_1)
    digest_inputs = [
        TestJobRecord(
            id               = "d-low",
            source           = "jobstreet",
            company_norm     = "acme corp",
            title_norm       = "senior data scientist",
            location         = "Remote",
            employment_type  = "full_time",
            role_fingerprint = None,
            quality_score    = 85.0,
            match_score      = 90.0,
            apply_url        = "https://example.com/apply/1",
            published_at     = datetime(2026, 11, 20, 10, 0),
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
            published_at     = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc),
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
            published_at     = "2026-11-28T08:30:00Z",
        ),
        None,
    ]

    collapsed = collapse_for_digest(digest_inputs)  # type: ignore[arg-type]
    collapsed_ids = [j.id for j in collapsed]
    assert collapsed_ids == ["d-high", "d-unique"]

    # 5. Quick benchmark.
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