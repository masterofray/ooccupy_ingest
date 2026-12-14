#!/usr/bin/env python3

"""Normalize scraped jobs, extract searchable fields, and deduplicate each run.

This module converts raw scraper output into :class:`JobRecord` instances by
cleaning HTML, canonicalizing URLs, deriving salary/remote/seniority metadata,
and applying recent-history, applied-history, age-window, and per-run
deduplication. Every extractor has local failover so one bad record never
aborts the batch.
"""
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.3.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-12"

from typing          import Any
from datetime        import UTC, datetime, timedelta
from dataclasses     import dataclass
from collections.abc import Iterable, Mapping

from ..configs       import logger
from .digconstants   import (CURRENCY_CODES,
                             DEFAULT_MAX_AGE_DAYS,
                             HARD_MAX_AGE_DAYS,
                             MAX_COMPANY_LENGTH,
                             MAX_DESCRIPTION_LENGTH,
                             MAX_LOCATION_LENGTH,
                             MAX_SOURCE_LENGTH,
                             MAX_TITLE_LENGTH,
                             MONEY_RE)
from .digextractors  import (classify_remote_type,
                             compile_tag_patterns,
                             compute_content_hash,
                             detect_visa_sponsorship,
                             extract_employment_type,
                             extract_seniority,
                             extract_tags,
                             json_safe_meta,
                             parse_money_value,
                             parse_published_iso,
                             resolve_job_location)
from ..core          import JobRecord, RawJob, role_fingerprint
from ..search        import annualize_compensation, infer_salary_period
from ..scrapers      import RecentKey
from ..utils         import (canonicalize_url,
                             clean_html,
                             normalize_company,
                             normalize_title,
                             stable_job_id)


@dataclass(slots=True, frozen=True)
class _FallbackAnnualizedSalary:
    """Fallback compensation container if salary annualizer fails or is unavailable.

    Mirrors the public interface of the real ``annualize_compensation`` return
    value (``.minimum``, ``.maximum``, ``.currency``) so downstream code that
    reads those attributes does not need to branch on which object it received.
    Constructing this fallback signals "we still want the raw salary kept, but
    we could not normalize it" — callers should treat ``minimum``/``maximum``
    being ``None`` as "unknown annual equivalent".
    """
    minimum:  int | None
    maximum:  int | None
    currency: str | None


def _safe_extract(fn: Any, default: Any, *args: Any, **kwargs: Any) -> Any:
    """Call ``fn(*args, **kwargs)`` and return ``default`` if it raises.

    Rationale
    ---------
    :func:`digest_jobs` builds a :class:`JobRecord` by combining many independent
    extractors (date parser, keyword scorers, regex matchers...). If any single
    extractor raises — e.g. a malformed ``published_at`` string or a regex that
    hits an obscure Unicode edge case — we must **not** throw the entire job
    away. Derived-field failure should only zero out that one derived field.

    This helper centralizes that policy. The outer ``try/except`` in
    ``digest_jobs`` remains the last-resort guard for anything else.
    """
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        name = getattr(fn, "__name__", repr(fn))
        logger.warning("Optional extractor %r failed; using default %r: %s", name, default, exc)
        return default


# ==============================================================================
# Core Public Functions (Signatures Preserved)
# ==============================================================================
def extract_salary(text: str
    ) -> tuple[int | None, int | None, str | None, str | None]:
    """Extract a currency and minimum/maximum salary when a clear currency marker exists.

    Regex pipeline (:data:`MONEY_RE` is expected to expose the named groups
    ``currency``, ``first``, ``suffix``, ``second``, ``suffix2``):

        * ``currency``  — symbol or code (``$``, ``USD``, ``€``, …) → normalized
                          via :data:`CURRENCY_CODES`.
        * ``first``     — leading numeric literal (e.g. ``"140"`` in ``$140k``).
        * ``suffix``    — magnitude suffix attached to ``first`` (``k``/``m``/…).
        * ``second``    — optional trailing numeric literal (e.g. ``"165"`` in
                          ``$140k - $165k``). If missing, ``maximum = minimum``.
        * ``suffix2``   — magnitude suffix for ``second``; falls back to the
                          leading ``suffix`` so ``$140k - 165`` still works.

    The trailing ``match.group(0)`` is returned (whitespace-trimmed) as the
    human-readable ``salary_raw`` for display.

    Returns
    -------
    tuple[int | None, int | None, str | None, str | None]
        ``(min, max, currency, raw_text)``. On any failure — no match, non-string
        input, or an extractor raising — returns ``(None, None, None, None)``.
    """
    if not text or not isinstance(text, str):
        return None, None, None, None

    try:
        match = MONEY_RE.search(text)
        if not match:
            return None, None, None, None

        currency_raw = match.group("currency").upper()
        currency     = CURRENCY_CODES.get(currency_raw, currency_raw)
        suffix       = match.group("suffix")
        minimum      = parse_money_value(match.group("first"), suffix)
        second       = match.group("second")
        maximum      = parse_money_value(second, match.group("suffix2") or suffix) if second else minimum

        # Defensive normalization: sources occasionally list the range in
        # reverse (e.g. "$200k - $100k") due to scraping glitches or typos.
        # Swapping keeps min <= max invariants downstream (annualization,
        # range filters, and display all assume ordered bounds).
        if maximum < minimum:
            minimum, maximum = maximum, minimum

        return minimum, maximum, currency, match.group(0).strip()
    except Exception as exc:
        logger.warning("Salary extraction failed (%s); returning empty salary tuple.", exc)
        return None, None, None, None


def filter_recent_jobs(
    jobs:        Iterable[RawJob],
    recent_keys: set[RecentKey],
) -> tuple[list[RawJob], int]:
    """Drop raw records whose normalized company/title pair exists in the last-seven-day keyset.

    ``RecentKey`` is a ``(normalized_company, normalized_title)`` tuple produced
    by the scraper orchestration layer. Presence in ``recent_keys`` means "we saw
    this same logical posting in the previous seven days", so it is a duplicate
    for the purpose of this run.

    Failover policy
    ---------------
    * ``jobs is None`` → ``([], 0)``.
    * Materialization raises (e.g. a generator blows up mid-iteration) →
      ``([], 0)`` — we cannot safely partial-process the input.
    * Per-job recent-key lookup raises → the job is **retained** (fail-open)
      rather than dropped, because the failure is local and the job itself is
      otherwise valid.

    Returns
    -------
    tuple[list[RawJob], int]
        ``(kept_jobs, skipped_count)``.
    """
    if jobs is None:
        return list(), 0

    try:
        materialized = [job for job in jobs if job is not None]
    except Exception as exc:
        logger.error("Failed to materialize jobs in filter_recent_jobs: %s", exc)
        return list(), 0

    if not recent_keys:
        return materialized, 0

    filtered: list[RawJob] = list()
    skipped:  int          = 0

    for job in materialized:
        try:
            company = getattr(job, "company", None)
            title   = getattr(job, "title", "")
            # Missing company → cannot build a reliable recent-key; retain the
            # job so downstream dedup (via URL) still gets a shot at it.
            if company and callable(normalize_company) and callable(normalize_title):
                pair = (normalize_company(company), normalize_title(title))
                if pair in recent_keys:
                    skipped += 1
                    continue
            filtered.append(job)
        except Exception as exc:
            # Failover: retain record if recent-key lookup fails rather than
            # silently dropping what might be a valid job.
            logger.warning(
                "Recent-job filter check failed for title=%r (%s); keeping job.",
                getattr(job, "title", None),
                exc,
            )
            filtered.append(job)

    logger.debug("Filtered recent jobs: kept=%d skipped=%d", len(filtered), skipped)
    return filtered, skipped


def filter_jobs_by_age(
    jobs:         Iterable[JobRecord],
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    now:          datetime | None = None,
) -> tuple[list[JobRecord], int]:
    """Drop :class:`JobRecord` items whose ``published_at`` is older than ``max_age_days``.

    Arguments
    ---------
    jobs:
        Iterable of already-normalized :class:`JobRecord` instances (so
        ``published_at`` is a full ISO-8601 string in UTC, produced by
        :func:`digextractors.parse_published_iso` during :func:`digest_jobs`).
    max_age_days:
        Inclusion window. Must satisfy ``0 <= max_age_days <= HARD_MAX_AGE_DAYS``
        (50). ``ValueError`` is raised outside that range — silently clamping
        would hide bugs in callers that request a wider-than-allowed window.
    now:
        Reference "current time" for cutoff computation. Defaults to
        ``datetime.now(UTC)``. Exposed mainly so tests can pin the cutoff
        deterministically; production callers should leave it unset.

    Cutoff semantics
    ----------------
    A job is **kept** iff ``published_at >= now - timedelta(days=max_age_days)``.
    The boundary is inclusive (a 30-day-old job at *exactly* 30×24h survives
    when ``max_age_days=30``), so the policy reads naturally as "give me
    everything from the last N full days".

    Failover behavior
    -----------------
    Matches the module's fail-open philosophy for consistency with
    :func:`filter_recent_jobs` and :func:`filter_applied_jobs`:

    * Missing / empty ``published_at`` → **keep** the job (unknown age ≠ old).
    * Unparseable ``published_at`` → **keep** the job, log at ``WARNING``.
    * Any other per-job exception → **keep** the job, log at ``WARNING``.

    The cost of a false-positive (an unexpectedly old job appears in the
    digest) is far lower than the cost of a false-negative (a fresh job the
    user wanted silently disappears).

    Returns
    -------
    tuple[list[JobRecord], int]
        ``(kept_jobs, skipped_count)``.
    """
    if jobs is None:
        return list(), 0

    if max_age_days < 0:
        raise ValueError(f"max_age_days must be >= 0, got {max_age_days}.")
    if max_age_days > HARD_MAX_AGE_DAYS:
        raise ValueError(
            f"max_age_days={max_age_days} exceeds the hard ceiling "
            f"of {HARD_MAX_AGE_DAYS} days."
        )

    reference = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    cutoff    = reference - timedelta(days=max_age_days)

    kept:    list[JobRecord] = list()
    skipped: int             = 0

    for job in jobs:
        if job is None:
            continue
        try:
            published_raw = getattr(job, "published_at", None)
            if not published_raw:
                # No timestamp at all → cannot judge age → keep.
                kept.append(job)
                continue

            published = datetime.fromisoformat(str(published_raw).replace("Z", "+00:00"))
            if published.tzinfo is None:
                # Assume naive timestamps are UTC to match parse_published_iso.
                published = published.replace(tzinfo=UTC)

            if published < cutoff:
                skipped += 1
                continue
            kept.append(job)
        except Exception as exc:
            logger.warning(
                "Age check failed for job id=%r (%s); retaining job.",
                getattr(job, "id", None),
                exc,
            )
            kept.append(job)

    logger.debug(
        "Filtered jobs by age: kept=%d skipped=%d (max_age_days=%d).",
        len(kept),
        skipped,
        max_age_days,
    )
    return kept, skipped


def digest_jobs(
    raw_jobs:     Iterable[RawJob],
    tag_keywords: Mapping[str, list[str]],
) -> list[JobRecord]:
    """Normalize source records and deduplicate by both canonical URL and (company, title, source).

    Pipeline per raw record
    -----------------------
    1. **Validate & normalize.** Strip company/title, canonicalize URL, compute
       a stable ``job_id`` from the canonical URL.
    2. **Deduplicate.** Skip if the canonical ``job_id`` was already seen **or**
       if the ``(company_norm, title_norm, source)`` triple was already seen.
    3. **Extract searchable text.** Clean HTML, truncate, combine title + desc +
       salary text + location into one ``combined_text`` used by all keyword
       extractors below.
    4. **Derive structured fields** (each with per-field failover):
       salary, remote type, location string, tags, visa sponsorship, employment
       type, seniority, and content hash.
    5. **Annualize salary** via ``infer_salary_period`` + ``annualize_compensation``
       (with a safe fallback container if either raises).
    6. **Construct** the :class:`JobRecord` and attach a deterministic
       ``role_fingerprint`` used by applied-history deduplication.
    7. **Register** the record in the ``seen_ids`` / ``seen_keys`` sets so later
       records in this same batch are deduped against it.

    Age filtering is *not* applied here — ``digest_jobs`` is a pure normalizer.
    Age-window exclusion happens in :func:`filter_jobs_by_age`, called from
    :func:`digest.build_digest` stage 0.

    Failover philosophy
    -------------------
    * Malformed *records* (missing company, bad URL, constructor failure) are
      isolated and skipped; they never abort the batch.
    * Individual *derived-field* failures are absorbed by :func:`_safe_extract`
      and by the dedicated annualization / fingerprint try-blocks, so one bad
      field cannot cost us an otherwise-good job.
    * The final ``except Exception`` block is the last-resort net — it should
      only fire for genuinely unexpected bugs.
    """
    if raw_jobs is None:
        logger.warning("digest_jobs received None; returning empty list.")
        return list()

    digested:  list[JobRecord]            = list()
    seen_ids:  set[str]                   = set()      # canonical-URL-derived job IDs
    seen_keys: set[tuple[str, str, str]]  = set()      # (company_norm, title_norm, source)
    invalid:   int                        = 0

    # Compiled once outside the loop — regex compilation is the expensive part.
    compiled_tags = compile_tag_patterns(tag_keywords)

    for raw in raw_jobs:
        if raw is None:
            invalid += 1
            continue

        try:
            # --- Stage 1a: validate company ----------------------------------
            raw_company = getattr(raw, "company", None)
            company     = raw_company.strip() if isinstance(raw_company, str) else ""
            if not company:
                invalid += 1
                logger.debug(
                    "Skipping record without employer",
                    extra={"source": getattr(raw, "source", None),
                           "title":  getattr(raw, "title", None)},
                )
                continue

            # --- Stage 1b: normalize title/company/source ---------------------
            raw_title    = str(getattr(raw, "title", "") or "").strip()
            raw_source   = str(getattr(raw, "source", "unknown") or "unknown").strip()
            title_norm   = normalize_title(raw_title) if callable(normalize_title) else raw_title.casefold()
            company_norm = normalize_company(company) if callable(normalize_company) else company.casefold()

            if not title_norm or not company_norm:
                invalid += 1
                continue

            # --- Stage 1c: canonicalize URL ----------------------------------
            try:
                raw_url       = str(getattr(raw, "url", ""))
                canonical_url = canonicalize_url(raw_url) if callable(canonicalize_url) else raw_url
            except ValueError:
                invalid += 1
                logger.warning("Skipping record with invalid URL", extra={"source": raw_source})
                continue

            # --- Stage 2: dedup check ----------------------------------------
            job_id = stable_job_id(canonical_url) if callable(stable_job_id) else canonical_url
            key    = (company_norm, title_norm, raw_source.casefold())
            if job_id in seen_ids or key in seen_keys:
                continue

            # --- Stage 3: build the combined searchable text -----------------
            cleaned_desc  = clean_html(getattr(raw, "description", None)) if callable(clean_html) else getattr(raw, "description", None)
            description   = (cleaned_desc or raw_title)[:MAX_DESCRIPTION_LENGTH]
            salary_text   = getattr(raw, "salary_text", None) or ""
            raw_location  = getattr(raw, "location", None) or ""
            combined_text = " ".join([raw_title, description, salary_text, raw_location])

            # --- Stage 4a: salary + remote type + location -------------------
            salary_min, salary_max, salary_currency, salary_raw = extract_salary(combined_text)
            remote_type = classify_remote_type(raw, combined_text)
            is_remote   = remote_type in {"fully_remote", "hybrid"}
            location    = resolve_job_location(raw_location, is_remote)

            # --- Stage 4b: seed raw_meta with remote type (copy, not alias) ---
            raw_meta_obj = getattr(raw, "raw_meta", None)
            raw_metadata = dict(raw_meta_obj) if isinstance(raw_meta_obj, Mapping) else dict()
            raw_metadata["remote_type"] = remote_type

            # --- Stage 5: annualize salary (isolated failover) ---------------
            try:
                salary_period = (
                    infer_salary_period(combined_text, raw_metadata.get("salary_period"))
                    if callable(infer_salary_period)
                    else raw_metadata.get("salary_period")
                )
                annualized = (
                    annualize_compensation(salary_min, salary_max, salary_currency, salary_period)
                    if callable(annualize_compensation)
                    else _FallbackAnnualizedSalary(minimum=None, maximum=None, currency=salary_currency)
                )
            except Exception as sal_exc:
                logger.warning(
                    "Salary annualization failed for url=%r (%s); keeping raw salary only.",
                    canonical_url,
                    sal_exc,
                )
                salary_period = None
                annualized    = _FallbackAnnualizedSalary(minimum=None, maximum=None, currency=salary_currency)

            raw_metadata["salary_period"]              = salary_period
            raw_metadata["salary_min_annualized"]      = annualized.minimum
            raw_metadata["salary_max_annualized"]      = annualized.maximum
            raw_metadata["salary_currency_normalized"] = annualized.currency

            # --- Stage 4c: tags + content hash -------------------------------
            tags         = extract_tags(combined_text, compiled_tags)
            content_hash = compute_content_hash(company_norm, title_norm, description)

            # --- Stage 4d: defensively extract remaining derived fields ------
            published_at_iso  = _safe_extract(parse_published_iso, None, getattr(raw, "published_at", None))
            visa_sponsorship  = _safe_extract(detect_visa_sponsorship, False, combined_text)
            employment_type   = _safe_extract(extract_employment_type, None, combined_text)
            seniority         = _safe_extract(extract_seniority, None, raw_title, description)

            # --- Stage 6: construct the JobRecord ----------------------------
            job = JobRecord(
                id                    = job_id,
                title                 = raw_title[:MAX_TITLE_LENGTH],
                company               = company[:MAX_COMPANY_LENGTH],
                title_norm            = title_norm[:MAX_TITLE_LENGTH],
                company_norm          = company_norm[:MAX_COMPANY_LENGTH],
                url                   = canonical_url,
                apply_url             = getattr(raw, "apply_url", None),
                location              = location[:MAX_LOCATION_LENGTH],
                is_remote             = is_remote,
                salary_min            = salary_min,
                salary_max            = salary_max,
                salary_currency       = salary_currency,
                salary_raw            = salary_raw,
                tags                  = tags,
                description           = description,
                match_score           = 0,
                source                = raw_source[:MAX_SOURCE_LENGTH],
                raw_meta              = json_safe_meta(raw_metadata),
                published_at          = published_at_iso,
                visa_sponsorship      = visa_sponsorship,
                employment_type       = employment_type,
                seniority             = seniority,
                content_hash          = content_hash,
                salary_period         = salary_period,
                salary_min_annualized = annualized.minimum,
                salary_max_annualized = annualized.maximum,
                remote_type           = remote_type,
            )

            # --- Stage 6b: attach deterministic role fingerprint -------------
            # Two separate try-blocks: the *computation* can fail (bad input),
            # and the *attachment* can fail independently (e.g. if JobRecord
            # were ever made frozen, or if raw_meta became read-only).
            try:
                fp = role_fingerprint(job) if callable(role_fingerprint) else content_hash
            except Exception as fp_exc:
                logger.warning(
                    "role_fingerprint computation failed for job id=%r (%s); using content_hash fallback.",
                    job_id,
                    fp_exc,
                )
                fp = content_hash

            try:
                job.role_fingerprint             = fp
                job.raw_meta["role_fingerprint"] = fp
            except Exception as fp_set_exc:
                logger.warning(
                    "Could not attach role_fingerprint to job id=%r (%s); keeping job anyway.",
                    job_id,
                    fp_set_exc,
                )

            # --- Stage 7: register + emit ------------------------------------
            digested.append(job)
            seen_ids.add(job_id)
            seen_keys.add(key)

        except Exception as rec_exc:
            invalid += 1
            logger.error(
                "Failed to digest raw record from source=%r title=%r: %s",
                getattr(raw, "source", None),
                getattr(raw, "title", None),
                rec_exc,
            )
            continue

    logger.info(
        "Digestion complete",
        extra={"count": len(digested), "invalid_count": invalid},
    )
    return digested


def filter_applied_jobs(
    jobs:                   Iterable[JobRecord],
    applied_urls:           set[str],
    applied_content_hashes: set[str],
) -> tuple[list[JobRecord], int]:
    """Exclude permanent applied history by canonical URL or normalized title/description hash.

    Two independent dedup signals are checked (OR-combined):

    * **Canonical URL.** ``applied_urls`` holds canonical URLs of jobs the user
      has already applied to. URL is the strongest signal but is fragile if the
      posting is re-listed at a different path.
    * **Content hash.** ``applied_content_hashes`` holds
      ``compute_content_hash(company_norm, title_norm, description)`` digests.
      This catches re-listings at new URLs, but only when the description text
      is byte-for-byte stable. Empty hashes are never matched (falsy check).

    Failover: if the check itself raises for one job, that job is **retained**
    (fail-open) — we prefer showing a false positive over silently hiding a
    job the user might still want.

    Returns
    -------
    tuple[list[JobRecord], int]
        ``(kept_jobs, skipped_count)``.
    """
    if jobs is None:
        return list(), 0

    kept:    list[JobRecord] = list()
    skipped: int             = 0

    for job in jobs:
        if job is None:
            continue
        try:
            job_url  = getattr(job, "url", "")
            job_hash = getattr(job, "content_hash", "")
            if (applied_urls and job_url in applied_urls) or (
                applied_content_hashes and job_hash and job_hash in applied_content_hashes
            ):
                skipped += 1
                continue
            kept.append(job)
        except Exception as exc:
            logger.warning(
                "Applied-job history check failed for job id=%r (%s); retaining job.",
                getattr(job, "id", None),
                exc,
            )
            kept.append(job)

    logger.debug("Filtered applied jobs: kept=%d skipped=%d", len(kept), skipped)
    return kept, skipped

__all__ = ["extract_salary",
           "filter_recent_jobs",
           "filter_jobs_by_age",
           "digest_jobs",
           "filter_applied_jobs"]


# ==============================================================================
# Standalone Test Suite
# ==============================================================================
if __name__ == "__main__":
    import hashlib
    import re
    from dataclasses import field

    # Provide lightweight standalone stubs when run outside the full package
    if RawJob is Any:
        @dataclass(slots=True)
        class _StubRawJob:
            title:        str
            company:      str | None
            url:          str
            apply_url:    str | None            = None
            description:  str | None            = None
            source:       str                   = "greenhouse"
            published_at: str | None            = None
            location:     str | None            = None
            salary_text:  str | None            = None
            raw_meta:     dict[str, Any]        = field(default_factory=dict)

        @dataclass(slots=True)
        class _StubJobRecord:
            id:                    str
            title:                 str
            company:               str
            title_norm:            str
            company_norm:          str
            url:                   str
            apply_url:             str | None
            location:              str
            is_remote:             bool
            salary_min:            int | None
            salary_max:            int | None
            salary_currency:       str | None
            salary_raw:            str | None
            tags:                  list[str]
            description:           str
            match_score:           int
            source:                str
            raw_meta:              dict[str, Any]
            published_at:          str
            visa_sponsorship:      bool
            employment_type:       str | None
            seniority:             str | None
            content_hash:          str
            salary_period:         str | None
            salary_min_annualized: int | None
            salary_max_annualized: int | None
            remote_type:           str
            role_fingerprint:      str = ""

        @dataclass(slots=True, frozen=True)
        class _StubAnnualized:
            minimum:  int | None
            maximum:  int | None
            currency: str | None

        RawJob    = _StubRawJob     # type: ignore[misc, assignment]
        JobRecord = _StubJobRecord  # type: ignore[misc, assignment]

        normalize_company      = lambda s: " ".join(s.casefold().split())  # type: ignore[assignment]
        normalize_title        = lambda s: " ".join(s.casefold().split())  # type: ignore[assignment]
        canonicalize_url       = lambda u: u.strip()  # type: ignore[assignment]
        clean_html             = lambda h: re.sub(r"<[^>]+>", " ", h or "").strip()  # type: ignore[assignment]
        stable_job_id          = lambda u: hashlib.sha256(u.encode()).hexdigest()[:16]  # type: ignore[assignment]
        infer_salary_period    = lambda text, hint: hint or "annual"  # type: ignore[assignment]
        annualize_compensation = lambda lo, hi, cur, per: _StubAnnualized(lo, hi, cur)  # type: ignore[assignment]
        role_fingerprint       = lambda job: hashlib.sha256(f"{job.company_norm}|{job.title_norm}|{job.location}".encode()).hexdigest()  # type: ignore[assignment]

    # Relative-date helper so tests do not rot as the wall clock advances.
    _NOW = datetime.now(UTC)
    def _iso_days_ago(days: int) -> str:
        return (_NOW - timedelta(days=days)).isoformat()

    # 1. Test salary extraction
    assert extract_salary("Compensation: $140k - $165k/year") == (140_000, 165_000, "USD", "$140k - $165k")
    assert extract_salary("No salary listed")                 == (None, None, None, None)

    # 2. Test recent-job filtering
    r1 = RawJob(title="Senior Data Scientist", company="Acme AI", url="https://example.com/1")
    r2 = RawJob(title="Lead ML Engineer", company="Beta Labs", url="https://example.com/2")
    kept_recent, skipped_recent = filter_recent_jobs([r1, r2], {("acme ai", "senior data scientist")})
    assert len(kept_recent) == 1 and skipped_recent == 1

    # 3. Test full digestion, match/case classifications, oversized metadata preservation & deduplication
    raw_batch = [
        RawJob(
            title        = "Senior Data Scientist",
            company      = "Acme AI",
            url          = "https://example.com/jobs/10",
            description  = "<p>Full-time role building Python and PyTorch pipelines. Visa sponsorship available.</p>",
            source       = "greenhouse",
            published_at = _iso_days_ago(2),         # fresh
            location     = "United States",
            salary_text  = "USD 150,000 - 180,000",
            raw_meta     = {
                "remote_type":    "remote_first",
                "ooccupy_source": {"attribution": {"name": "Greenhouse"}},
                "huge_blob":      "x" * 20_000,      # Triggers structural metadata truncation
            },
        ),
        # Duplicate URL -> deduplicated
        RawJob(
            title   = "Senior Data Scientist",
            company = "Acme AI",
            url     = "https://example.com/jobs/10",
            source  = "greenhouse",
        ),
        # Missing company -> skipped gracefully
        RawJob(
            title   = "Orphan Role",
            company = None,
            url     = "https://example.com/jobs/11",
            source  = "lever",
        ),
    ]

    digested = digest_jobs(raw_batch, {"python": ["python"], "deep-learning": ["pytorch", "tensorflow"]})
    assert len(digested) == 1

    job = digested[0]
    assert job.remote_type      == "fully_remote"
    assert job.is_remote        is True
    assert job.location         == "Remote (United States)"
    assert job.seniority        == "senior"
    assert job.employment_type  == "full_time"
    assert job.visa_sponsorship is True
    assert job.tags             == ["deep-learning", "python"]
    assert "ooccupy_source"     in job.raw_meta  # Preserved despite 20KB huge_blob

    # 4. Test applied-job history filtering
    kept_applied, skipped_applied = filter_applied_jobs(digested, set(), {job.content_hash})
    assert len(kept_applied) == 0 and skipped_applied == 1

    # 5. Test age-window filtering
    fresh_job   = digested[0]                                       # ~2 days old
    stale_job   = _StubJobRecord.__new__(_StubJobRecord) if False else None  # placeholder
    # Fabricate records at specific ages using the stub class directly.
    def _make_job(days_old: int, jid: str) -> "_StubJobRecord":
        return _StubJobRecord(
            id                    = jid,
            title                 = f"Role {jid}",
            company               = "Acme",
            title_norm            = f"role {jid}",
            company_norm          = "acme",
            url                   = f"https://example.com/{jid}",
            apply_url             = None,
            location              = "Remote",
            is_remote             = True,
            salary_min            = None,
            salary_max            = None,
            salary_currency       = None,
            salary_raw            = None,
            tags                  = [],
            description           = "",
            match_score           = 0,
            source                = "test",
            raw_meta              = {},
            published_at          = _iso_days_ago(days_old),
            visa_sponsorship      = False,
            employment_type       = None,
            seniority             = None,
            content_hash          = "",
            salary_period         = None,
            salary_min_annualized = None,
            salary_max_annualized = None,
            remote_type           = "fully_remote",
        )

    mixed = [_make_job(1, "fresh"), _make_job(29, "edge"), _make_job(45, "old"), _make_job(100, "ancient")]
    kept_age, skipped_age = filter_jobs_by_age(mixed, max_age_days=30, now=_NOW)
    assert {j.id for j in kept_age} == {"fresh", "edge"}
    assert skipped_age             == 2

    kept_age_50, skipped_age_50 = filter_jobs_by_age(mixed, max_age_days=50, now=_NOW)
    assert {j.id for j in kept_age_50} == {"fresh", "edge", "old"}
    assert skipped_age_50            == 1

    # Boundary: max_age_days=0 keeps only today's jobs (none in this set).
    kept_zero, skipped_zero = filter_jobs_by_age([_make_job(0, "today")], max_age_days=0, now=_NOW)
    assert len(kept_zero) == 1 and skipped_zero == 0

    # Ceiling enforcement
    for bad in (-1, 51, 999):
        try:
            filter_jobs_by_age([], max_age_days=bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"filter_jobs_by_age(max_age_days={bad}) should have raised")
    # 50 is allowed
    filter_jobs_by_age([], max_age_days=50)

    # Fail-open: missing published_at keeps the job
    no_date = _make_job(0, "nodate")
    no_date.published_at = ""
    kept_nodate, skipped_nodate = filter_jobs_by_age([no_date], now=_NOW)
    assert len(kept_nodate) == 1 and skipped_nodate == 0

    logger.info("All digester extraction, match/case classification, age filter, failover, and deduplication tests passed!")