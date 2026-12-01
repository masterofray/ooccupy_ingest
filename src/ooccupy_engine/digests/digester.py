#!/usr/bin/env python3

"""Normalize scraped jobs, extract searchable fields, and deduplicate each run."""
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

from typing          import Any
from dataclasses     import dataclass
from collections.abc import Iterable, Mapping

from ..configs       import logger
from .digconstants   import (CURRENCY_CODES,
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
from .core           import JobRecord, RawJob, role_fingerprint
from .search         import annualize_compensation, infer_salary_period
from .scrapers       import RecentKey
from .utils          import (canonicalize_url,
                             clean_html,
                             normalize_company,
                             normalize_title,
                             stable_job_id)


@dataclass(slots=True, frozen=True)
class _FallbackAnnualizedSalary:
    """Fallback compensation container if salary annualizer fails or is unavailable."""
    minimum:  int | None
    maximum:  int | None
    currency: str | None


# ==============================================================================
# Core Public Functions (Signatures Preserved)
# ==============================================================================
def extract_salary(text: str
    ) -> tuple[int | None, int | None, str | None, str | None]:
    """Extract a currency and minimum/maximum salary when a clear currency marker exists."""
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
    """Drop raw records whose normalized company/title pair exists in the last-seven-day keyset."""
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
            if company and callable(normalize_company) and callable(normalize_title):
                pair = (normalize_company(company), normalize_title(title))
                if pair in recent_keys:
                    skipped += 1
                    continue
            filtered.append(job)
        except Exception as exc:
            # Failover: retain record if recent-key lookup fails rather than dropping valid jobs
            logger.warning("Recent-job filter check failed for title=%r (%s); keeping job.", getattr(job, "title", None), exc)
            filtered.append(job)

    logger.debug("Filtered recent jobs: kept=%d skipped=%d", len(filtered), skipped)
    return filtered, skipped


def digest_jobs(
    raw_jobs:     Iterable[RawJob],
    tag_keywords: Mapping[str, list[str]],
) -> list[JobRecord]:
    """Normalize source records and deduplicate by both canonical URL and company/title."""
    if raw_jobs is None:
        logger.warning("digest_jobs received None; returning empty list.")
        return list()

    digested:  list[JobRecord]            = list()
    seen_ids:  set[str]                   = set()
    seen_keys: set[tuple[str, str, str]]  = set()
    invalid:   int                        = 0

    compiled_tags = compile_tag_patterns(tag_keywords)

    for raw in raw_jobs:
        if raw is None:
            invalid += 1
            continue

        try:
            raw_company = getattr(raw, "company", None)
            company     = raw_company.strip() if isinstance(raw_company, str) else ""
            if not company:
                invalid += 1
                logger.debug("Skipping record without employer", extra={"source": getattr(raw, "source", None), "title": getattr(raw, "title", None)})
                continue

            raw_title    = str(getattr(raw, "title", "") or "").strip()
            raw_source   = str(getattr(raw, "source", "unknown") or "unknown").strip()
            title_norm   = normalize_title(raw_title) if callable(normalize_title) else raw_title.casefold()
            company_norm = normalize_company(company) if callable(normalize_company) else company.casefold()

            if not title_norm or not company_norm:
                invalid += 1
                continue

            try:
                raw_url       = str(getattr(raw, "url", ""))
                canonical_url = canonicalize_url(raw_url) if callable(canonicalize_url) else raw_url
            except ValueError:
                invalid += 1
                logger.warning("Skipping record with invalid URL", extra={"source": raw_source})
                continue

            job_id = stable_job_id(canonical_url) if callable(stable_job_id) else canonical_url
            key    = (company_norm, title_norm, raw_source.casefold())
            if job_id in seen_ids or key in seen_keys:
                continue

            cleaned_desc  = clean_html(getattr(raw, "description", None)) if callable(clean_html) else getattr(raw, "description", None)
            description   = (cleaned_desc or raw_title)[:MAX_DESCRIPTION_LENGTH]
            salary_text   = getattr(raw, "salary_text", None) or ""
            raw_location  = getattr(raw, "location", None) or ""
            combined_text = " ".join([raw_title, description, salary_text, raw_location])

            salary_min, salary_max, salary_currency, salary_raw = extract_salary(combined_text)
            remote_type = classify_remote_type(raw, combined_text)
            is_remote   = remote_type in {"fully_remote", "hybrid"}
            location    = resolve_job_location(raw_location, is_remote)

            raw_meta_obj = getattr(raw, "raw_meta", None)
            raw_metadata = dict(raw_meta_obj) if isinstance(raw_meta_obj, Mapping) else dict()
            raw_metadata["remote_type"] = remote_type

            # Failover around salary period inference and annualization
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
                logger.warning("Salary annualization failed for url=%r (%s); keeping raw salary only.", canonical_url, sal_exc)
                salary_period = None
                annualized    = _FallbackAnnualizedSalary(minimum=None, maximum=None, currency=salary_currency)

            raw_metadata["salary_period"]              = salary_period
            raw_metadata["salary_min_annualized"]      = annualized.minimum
            raw_metadata["salary_max_annualized"]      = annualized.maximum
            raw_metadata["salary_currency_normalized"] = annualized.currency

            tags         = extract_tags(combined_text, compiled_tags)
            content_hash = compute_content_hash(company_norm, title_norm, description)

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
                published_at          = parse_published_iso(getattr(raw, "published_at", None)),
                visa_sponsorship      = detect_visa_sponsorship(combined_text),
                employment_type       = extract_employment_type(combined_text),
                seniority             = extract_seniority(raw_title, description),
                content_hash          = content_hash,
                salary_period         = salary_period,
                salary_min_annualized = annualized.minimum,
                salary_max_annualized = annualized.maximum,
                remote_type           = remote_type,
            )

            # Compute deterministic role fingerprint with safe fallback to content_hash
            try:
                fp = role_fingerprint(job) if callable(role_fingerprint) else content_hash
            except Exception as fp_exc:
                logger.warning("role_fingerprint failed for job id=%r (%s); using content_hash fallback.", job_id, fp_exc)
                fp = content_hash

            job.role_fingerprint            = fp
            job.raw_meta["role_fingerprint"] = fp

            digested.append(job)
            seen_ids.add(job_id)
            seen_keys.add(key)

        except Exception as rec_exc:
            # Failover: isolate malformed record errors so the rest of the batch completes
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
    """Exclude permanent applied history by canonical URL or normalized title/description hash."""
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
            logger.warning("Applied-job history check failed for job id=%r (%s); retaining job.", getattr(job, "id", None), exc)
            kept.append(job)

    logger.debug("Filtered applied jobs: kept=%d skipped=%d", len(kept), skipped)
    return kept, skipped

__all__ = ["extract_salary",
           "filter_recent_jobs",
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
            published_at = "2026-11-30T06:00:00Z",
            location     = "United States",
            salary_text  = "USD 150,000 - 180,000",
            raw_meta     = {
                "remote_type":    "remote_first",
                "ooccupy_source": {"attribution": {"name": "Greenhouse"}},
                "huge_blob":      "x" * 20_000,  # Triggers structural metadata truncation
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

    logger.info("All digester extraction, match/case classification, failover, and deduplication tests passed!")