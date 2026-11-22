"""Normalize scraped jobs, extract searchable fields, and deduplicate each run."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from ooccupy_engine.models import JobRecord, RawJob
from ooccupy_engine.identity import role_fingerprint
from ooccupy_engine.salary import annualize_compensation, infer_salary_period
from ooccupy_engine.scrapers.base import RecentKey
from ooccupy_engine.utils.text import (
    canonicalize_url,
    clean_html,
    normalize_company,
    normalize_title,
    stable_job_id,
)

LOGGER = logging.getLogger(__name__)
_REMOTE_TERMS = re.compile(
    r"\b(remote|work from home|distributed|anywhere|fully remote|remote-first)\b", re.I
)
_HYBRID_TERMS = re.compile(r"\bhybrid\b", re.I)
_ONSITE_TERMS = re.compile(r"\b(on[- ]?site|in[- ]office|office[- ]based)\b", re.I)
_REMOTE_SOURCE_SCOPES = {
    "remote_first", "remote_only", "geo_filtered_remote", "worldwide_and_country_restricted", "asia_remote",
}
_MONEY_RE = re.compile(
    r"(?P<currency>USD|EUR|GBP|INR|IDR|CAD|AUD|SGD|PHP|JPY|CHF|\$|€|£|₹|Rp)\s*"
    r"(?P<first>\d[\d,]*(?:\.\d+)?)\s*(?P<suffix>[kKmM])?"
    r"(?:\s*(?:-|–|to)\s*(?:USD|EUR|GBP|INR|IDR|CAD|AUD|SGD|PHP|JPY|CHF|\$|€|£|₹|Rp)?\s*"
    r"(?P<second>\d[\d,]*(?:\.\d+)?)\s*(?P<suffix2>[kKmM])?)?",
    re.I,
)
_CURRENCY_CODES = {
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "₹": "INR",
    "RP": "IDR",
}


def _parse_money_value(value: str, suffix: str | None) -> int:
    number = float(value.replace(",", ""))
    multiplier = {"k": 1_000, "m": 1_000_000}.get((suffix or "").casefold(), 1)
    return int(round(number * multiplier))


def extract_salary(text: str) -> tuple[int | None, int | None, str | None, str | None]:
    """Extract a currency and minimum/maximum salary when a clear currency marker exists."""
    match = _MONEY_RE.search(text)
    if not match:
        return None, None, None, None
    currency_raw = match.group("currency").upper()
    currency = _CURRENCY_CODES.get(currency_raw, currency_raw)
    suffix = match.group("suffix")
    minimum = _parse_money_value(match.group("first"), suffix)
    second = match.group("second")
    maximum = _parse_money_value(second, match.group("suffix2") or suffix) if second else minimum
    if maximum < minimum:
        minimum, maximum = maximum, minimum
    return minimum, maximum, currency, match.group(0).strip()


def _published_iso(value: str | None) -> str:
    if value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC).isoformat()
        except ValueError:
            LOGGER.debug("Unparseable publication timestamp; using ingestion time", extra={"value": value})
    return datetime.now(UTC).isoformat()


def _extract_tags(text: str, keywords: Mapping[str, list[str]]) -> list[str]:
    folded = text.casefold()
    matched: list[str] = []
    for tag, terms in keywords.items():
        for term in terms:
            keyword = term.casefold().strip()
            if not keyword:
                continue
            pattern = rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])"
            if re.search(pattern, folded):
                matched.append(tag)
                break
    return sorted(matched)


def _json_safe_meta(raw_meta: Mapping[str, Any]) -> dict[str, Any]:
    """Bound source metadata and normalize uncommon Python objects to JSON-compatible values."""
    import json

    serialized = json.dumps(dict(raw_meta), ensure_ascii=False, default=str)
    if len(serialized) > 12_000:
        serialized = serialized[:11_900] + '"[truncated]"}'
    try:
        value = json.loads(serialized)
    except json.JSONDecodeError:
        return {"metadata_truncated": True}
    return value if isinstance(value, dict) else {"value": value}


def filter_recent_jobs(
    jobs: Iterable[RawJob],
    recent_keys: set[RecentKey],
) -> tuple[list[RawJob], int]:
    """Drop raw records whose normalized company/title pair exists in the last-seven-day keyset."""
    if not recent_keys:
        materialized = list(jobs)
        return materialized, 0
    filtered: list[RawJob] = []
    skipped = 0
    for job in jobs:
        if job.company and (
            normalize_company(job.company),
            normalize_title(job.title),
        ) in recent_keys:
            skipped += 1
            continue
        filtered.append(job)
    return filtered, skipped


def _extract_seniority(title: str, text: str) -> str | None:
    """Infer seniority from the title first; use only a narrow opening description fallback."""
    levels = ("principal", "staff", "director", "manager", "lead", "senior", "mid", "junior", "entry")
    title_folded = title.casefold()
    for term in levels:
        if re.search(rf"\b{term}\b", title_folded):
            return term
    opening = text[:1_500].casefold()
    for term in levels:
        if re.search(rf"\b(?:this is a|we are hiring a|seeking a) {term}\b", opening):
            return term
    return None


def _extract_employment_type(text: str) -> str | None:
    folded = text.casefold()
    for term in ("full-time", "full time", "part-time", "part time", "contract", "temporary", "internship", "freelance"):
        if term in folded:
            return "full_time" if term in {"full-time", "full time"} else "part_time" if term in {"part-time", "part time"} else term
    return None



def _classify_remote_type(raw: RawJob, text: str) -> str:
    metadata = raw.raw_meta if isinstance(raw.raw_meta, dict) else {}
    declared = metadata.get("remote_type")
    if isinstance(declared, str) and declared.strip():
        normalized = declared.casefold().replace("-", "_").replace(" ", "_")
        if normalized in {"fully_remote", "remote", "remote_first"}:
            return "fully_remote"
        if normalized == "hybrid":
            return "hybrid"
        if normalized in {"onsite", "on_site", "office"}:
            return "onsite"
    provider_flag = metadata.get("provider_remote_flag")
    if provider_flag is True:
        return "fully_remote"
    if provider_flag is False:
        return "onsite"
    if _HYBRID_TERMS.search(text):
        return "hybrid"
    if _ONSITE_TERMS.search(text):
        return "onsite"
    source_metadata = metadata.get("ooccupy_source", {})
    source_scope = source_metadata.get("remote_scope") if isinstance(source_metadata, dict) else None
    if source_scope in _REMOTE_SOURCE_SCOPES or _REMOTE_TERMS.search(text):
        return "fully_remote"
    return "unknown"

def _content_hash(company_norm: str, title_norm: str, description: str) -> str:
    """Fingerprint a role within its employer to avoid cross-company false positives."""
    normalized = " ".join(f"{company_norm}\n{title_norm}\n{description}".casefold().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _visa_sponsorship_signal(text: str) -> bool:
    """Return True only for a positive sponsorship signal, not a negated mention."""
    positive = re.search(
        r"\b(visa sponsorship available|sponsor(?:s|ing)? (?:a )?work visa|will sponsor|"
        r"sponsorship provided|visa support available|relocation and visa support)\b", text, re.I,
    )
    negative = re.search(
        r"\b(no|not|without|unable to provide|cannot provide|do not offer)\s+(?:visa )?sponsorship\b", text, re.I,
    )
    return bool(positive and not negative)


def digest_jobs(
    raw_jobs: Iterable[RawJob],
    tag_keywords: Mapping[str, list[str]],
) -> list[JobRecord]:
    """Normalize source records and deduplicate by both canonical URL and company/title."""
    digested: list[JobRecord] = []
    seen_ids: set[str] = set()
    seen_keys: set[tuple[str, str, str]] = set()
    invalid = 0

    for raw in raw_jobs:
        company = raw.company.strip() if raw.company else ""
        if not company:
            invalid += 1
            LOGGER.debug("Skipping record without employer", extra={"source": raw.source, "title": raw.title})
            continue
        title_norm = normalize_title(raw.title)
        company_norm = normalize_company(company)
        if not title_norm or not company_norm:
            invalid += 1
            continue

        try:
            canonical_url = canonicalize_url(raw.url)
        except ValueError:
            invalid += 1
            LOGGER.warning("Skipping record with invalid URL", extra={"source": raw.source})
            continue
        job_id = stable_job_id(canonical_url)
        key = (company_norm, title_norm, raw.source.casefold())
        if job_id in seen_ids or key in seen_keys:
            continue

        description = clean_html(raw.description) or raw.title
        description = description[:40_000]
        combined_text = " ".join(
            [raw.title, description, raw.salary_text or "", raw.location or ""]
        )
        salary_min, salary_max, salary_currency, salary_raw = extract_salary(combined_text)
        remote_type = _classify_remote_type(raw, combined_text)
        is_remote = remote_type in {"fully_remote", "hybrid"}
        raw_metadata = dict(raw.raw_meta)
        raw_metadata["remote_type"] = remote_type
        location = (raw.location or "").strip()
        if is_remote:
            location = "Remote" if not location or "remote" not in location.casefold() else location
        else:
            location = location or "Unspecified"

        salary_period = infer_salary_period(combined_text, raw.raw_meta.get("salary_period"))
        annualized = annualize_compensation(salary_min, salary_max, salary_currency, salary_period)
        raw_metadata["salary_period"] = salary_period
        raw_metadata["salary_min_annualized"] = annualized.minimum
        raw_metadata["salary_max_annualized"] = annualized.maximum
        raw_metadata["salary_currency_normalized"] = annualized.currency
        tags = _extract_tags(combined_text, tag_keywords)
        job = JobRecord(
            id=job_id,
            title=raw.title[:500],
            company=company[:300],
            title_norm=title_norm[:500],
            company_norm=company_norm[:300],
            url=canonical_url,
            apply_url=raw.apply_url,
            location=location[:500],
            is_remote=is_remote,
            salary_min=salary_min,
            salary_max=salary_max,
            salary_currency=salary_currency,
            salary_raw=salary_raw,
            tags=tags,
            description=description,
            match_score=0,
            source=raw.source[:100],
            raw_meta=_json_safe_meta(raw_metadata),
            published_at=_published_iso(raw.published_at),
            visa_sponsorship=_visa_sponsorship_signal(combined_text),
            employment_type=_extract_employment_type(combined_text),
            seniority=_extract_seniority(raw.title, description),
            content_hash=_content_hash(company_norm, title_norm, description),
            salary_period=salary_period,
            salary_min_annualized=annualized.minimum,
            salary_max_annualized=annualized.maximum,
            remote_type=remote_type,
        )
        job.role_fingerprint = role_fingerprint(job)
        job.raw_meta["role_fingerprint"] = job.role_fingerprint
        digested.append(job)
        seen_ids.add(job_id)
        seen_keys.add(key)

    LOGGER.info(
        "Digestion complete",
        extra={"count": len(digested), "invalid_count": invalid},
    )
    return digested


def filter_applied_jobs(
    jobs: Iterable[JobRecord],
    applied_urls: set[str],
    applied_content_hashes: set[str],
) -> tuple[list[JobRecord], int]:
    """Exclude permanent applied history by canonical URL or normalized title/description hash."""
    kept: list[JobRecord] = []
    skipped = 0
    for job in jobs:
        if job.url in applied_urls or (job.content_hash and job.content_hash in applied_content_hashes):
            skipped += 1
            continue
        kept.append(job)
    return kept, skipped
