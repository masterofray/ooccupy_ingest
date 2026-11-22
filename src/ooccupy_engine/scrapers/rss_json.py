"""Official RSS/API connectors with provider adapters and bounded pagination.

This module deliberately prefers publisher-provided feeds and documented public
endpoints. Browser scraping remains a separate, explicitly configured fallback.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin

import httpx

try:
    import feedparser
except ImportError:  # pragma: no cover - exercised only in intentionally minimal installs
    feedparser = None  # type: ignore[assignment]

from ooccupy_engine.config import SourceConfig
from ooccupy_engine.models import RawJob
from ooccupy_engine.scrapers.base import BaseScraper, RecentKey
from ooccupy_engine.utils.http import AsyncHttpClient
from ooccupy_engine.utils.text import clean_html, normalize_company, normalize_title, redact_secrets

LOGGER = logging.getLogger(__name__)


def _string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _iso_date(value: Any) -> str | None:
    if isinstance(value, (int, float)):
        try:
            timestamp = value / 1000 if value >= 1_000_000_000_000 else value
            return datetime.fromtimestamp(timestamp, tz=UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value.strip())
        except (TypeError, ValueError, OverflowError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _lookup(value: Any, path: str | None) -> Any:
    """Read a dot-delimited path from mappings without throwing on missing fields."""
    if not path:
        return value
    current = value
    for segment in path.split("."):
        if isinstance(current, Mapping):
            current = current.get(segment)
        elif isinstance(current, list) and segment.isdigit():
            index = int(segment)
            current = current[index] if 0 <= index < len(current) else None
        else:
            return None
    return current


def _rows(data: Any, key: str | None = None) -> list[Mapping[str, Any]]:
    value = _lookup(data, key) if key else data
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Mapping)]
    if isinstance(value, Mapping):
        # Some APIs return a single posting object. Never interpret arbitrary dicts as a job.
        if any(k in value for k in ("title", "jobTitle", "position", "job_title", "name")):
            return [value]
    return []


def _display(value: Any) -> str | None:
    if isinstance(value, Mapping):
        for key in ("name", "display_name", "displayName", "label", "value"):
            found = _string(value.get(key))
            if found:
                return found
        return None
    if isinstance(value, list):
        items = [item for item in (_display(item) for item in value) if item]
        return ", ".join(items) if items else None
    return _string(value)


def _salary_text(raw: Mapping[str, Any]) -> str | None:
    direct = _string(raw.get("salary") or raw.get("salaryDescription") or raw.get("salary_description"))
    if direct:
        return direct
    minimum = raw.get("minSalary", raw.get("salary_min", raw.get("salaryMin", raw.get("annualSalaryMin"))))
    maximum = raw.get("maxSalary", raw.get("salary_max", raw.get("salaryMax", raw.get("annualSalaryMax"))))
    currency = _string(raw.get("currency") or raw.get("salaryCurrency") or raw.get("salary_currency"))
    period = _string(raw.get("salaryPeriod") or raw.get("salary_period"))
    if minimum is None and maximum is None:
        return None
    values = " - ".join(str(item) for item in (minimum, maximum) if item is not None)
    return " ".join(item for item in (currency, values, period) if item)


def _source_metadata(source: SourceConfig) -> dict[str, Any]:
    return {
        "source_id": source.name,
        "source_group": source.source_group,
        "source_category": source.category,
        "remote_scope": source.remote_scope,
        "attribution": {
            "name": source.attribution_name or source.name,
            "url": source.attribution_url,
            "required": source.attribution_required,
        },
        "usage_policy": {
            "policy_url": source.policy_url,
            "policy_status": source.policy_status,
            "usage_scope": source.usage_scope,
            "redistribution_allowed": source.redistribution_allowed,
        },
    }


def _record(
    *,
    raw: Mapping[str, Any],
    source: SourceConfig,
    title: Any,
    company: Any,
    url: Any,
    description: Any,
    published_at: Any,
    location: Any = None,
    salary_text: Any = None,
    apply_url: Any = None,
    extra_meta: Mapping[str, Any] | None = None,
) -> RawJob | None:
    title_text = _string(title)
    url_text = _string(url)
    if not title_text or not url_text:
        return None

    company_text = _display(company) or source.company_name
    description_text = clean_html(_string(description)) or None
    resolved_url = urljoin(source.url, url_text)
    resolved_apply_url = urljoin(source.url, _string(apply_url)) if _string(apply_url) else None
    meta = {
        str(key): value for key, value in raw.items()
        if key not in {"description", "jobDescription", "content", "html", "body", "descriptionHtml"}
    }
    meta["ooccupy_source"] = _source_metadata(source)
    meta["source_payload_keys"] = sorted(str(key) for key in raw.keys())
    if resolved_apply_url:
        meta["apply_url"] = resolved_apply_url
    if extra_meta:
        meta.update(dict(extra_meta))

    # Preserve geographic eligibility and time-zone constraints as structured facts.
    candidate_locations = raw.get("locationRestrictions") or raw.get("candidate_locations") or raw.get("candidateCountries")
    timezones = raw.get("timezoneRestrictions") or raw.get("timezone_restrictions") or raw.get("timezones")
    if candidate_locations is not None:
        meta["candidate_locations"] = candidate_locations
    if timezones is not None:
        meta["timezone_restrictions"] = timezones
    if raw.get("employmentType") or raw.get("employment_type"):
        meta["employment_type"] = raw.get("employmentType") or raw.get("employment_type")
    if raw.get("seniority") or raw.get("jobLevel"):
        meta["seniority"] = raw.get("seniority") or raw.get("jobLevel")
    if raw.get("isRemote") is not None or raw.get("remote") is not None:
        meta["provider_remote_flag"] = raw.get("isRemote", raw.get("remote"))

    return RawJob(
        title=title_text,
        company=company_text,
        url=resolved_url,
        apply_url=resolved_apply_url,
        description=description_text,
        source=source.name,
        published_at=_iso_date(published_at),
        location=_display(location),
        salary_text=_string(salary_text),
        raw_meta=meta,
    )


def _parse_hn_jobs(data: Any, source: SourceConfig) -> list[RawJob]:
    """Parse hiring comments in the common `Company | Role | Location` convention."""
    hits = _rows(data, "hits")
    parsed: list[RawJob] = []
    for hit in hits:
        if hit.get("_tags") and "comment" not in hit.get("_tags", []):
            continue
        comment = clean_html(_string(hit.get("comment_text")) or "")
        first_line = next((line.strip() for line in comment.splitlines() if line.strip()), "")
        parts = [part.strip(" -*\t") for part in re.split(r"\s+[|•]\s+", first_line) if part.strip()]
        # Require at least company + role. Avoid fabricating a company from a free-form comment.
        if len(parts) < 2:
            continue
        company, title = parts[0][:300], parts[1][:500]
        item_id = _string(hit.get("objectID"))
        if not item_id:
            continue
        parsed_job = _record(
            raw=hit,
            source=source,
            title=title,
            company=company,
            url=f"https://news.ycombinator.com/item?id={item_id}",
            apply_url=None,
            description=comment,
            published_at=hit.get("created_at_i"),
            location=parts[2] if len(parts) > 2 else None,
            extra_meta={"hn_author": hit.get("author"), "hn_parent_id": hit.get("parent_id"), "parse_convention": "company|role|location"},
        )
        if parsed_job:
            parsed.append(parsed_job)
    return parsed


def _parse_with_field_map(data: Any, source: SourceConfig) -> list[RawJob]:
    items = _rows(data, source.response_path)
    mapping = source.field_map
    parsed: list[RawJob] = []
    for row in items:
        company_value = _lookup(row, mapping.get("company"))
        if company_value is None and source.company_name:
            company_value = source.company_name
        job = _record(
            raw=row,
            source=source,
            title=_lookup(row, mapping.get("title", "title")),
            company=company_value,
            url=_lookup(row, mapping.get("url", "url")),
            apply_url=_lookup(row, mapping.get("apply_url")) if mapping.get("apply_url") else None,
            description=_lookup(row, mapping.get("description", "description")),
            published_at=_lookup(row, mapping.get("published_at", "published_at")),
            location=_lookup(row, mapping.get("location")) if mapping.get("location") else None,
            salary_text=_lookup(row, mapping.get("salary")) if mapping.get("salary") else _salary_text(row),
            extra_meta={"provider_id": _lookup(row, mapping["id"])} if mapping.get("id") else None,
        )
        if job:
            parsed.append(job)
    return parsed


def parse_json_jobs(data: Any, source: SourceConfig) -> list[RawJob]:
    """Map known job-board/ATS payloads into the shared RawJob contract."""
    if source.field_map:
        return _parse_with_field_map(data, source)

    adapter = source.adapter or "generic"
    item_path_by_adapter = {
        "remoteok": None, "remotive": "jobs", "himalayas": "jobs", "jobicy": "jobs",
        "arbeitnow": "data", "workingnomads": None, "4dayweek": "data", "greenhouse": "jobs",
        "lever": None, "ashby": "jobs", "smartrecruiters": "content", "workable": None,
        "recruitee": "offers", "teamtailor": "data", "workday": "jobPostings",
        "nyc_opendata": None, "adzuna": "results", "jooble": "jobs", "careerjet": "jobs",
        "findwork": "results", "themuse": "results", "reed": "results", "jobspipe": "data",
        "jobtech": "hits.hits", "mycareersfuture": "results", "eures": "results",
        "authenticjobs": "listings", "generic": source.response_path,
    }
    items = _rows(data, item_path_by_adapter.get(adapter, source.response_path))
    if adapter == "remoteok":
        items = [row for row in items if not row.get("legal")]
    if adapter == "algolia_hn":
        return _parse_hn_jobs(data, source)

    parsed: list[RawJob] = []
    for row in items:
        company: Any = None
        title: Any = None
        url: Any = None
        apply_url: Any = None
        description: Any = None
        published_at: Any = None
        location: Any = None
        salary: Any = _salary_text(row)
        extra: dict[str, Any] = {}

        if adapter == "remoteok":
            title, company, url, apply_url = row.get("position") or row.get("title"), row.get("company"), row.get("url"), row.get("apply_url")
            description, published_at, location = row.get("description"), row.get("epoch") or row.get("date"), row.get("location")
        elif adapter == "remotive":
            title, company, url = row.get("title"), row.get("company_name"), row.get("url")
            description, published_at = row.get("description"), row.get("publication_date")
            location, apply_url, salary = row.get("candidate_required_location"), row.get("url"), row.get("salary")
        elif adapter == "himalayas":
            title, company = row.get("title"), row.get("companyName")
            guid = _string(row.get("guid"))
            if guid and not guid.startswith(("http://", "https://")):
                guid = urljoin("https://himalayas.app/", guid)
            url = guid or row.get("applicationLink")
            # Himalayas requires the Apply action to use its applicationLink exactly.
            apply_url = row.get("applicationLink")
            description, published_at = row.get("description") or row.get("excerpt"), row.get("pubDate")
            location = row.get("locationRestrictions") or row.get("location")
            salary = _salary_text(row)
            restrictions = row.get("locationRestrictions")
            timezone_restrictions = row.get("timezoneRestrictions")
            extra = {
                "provider_guid": row.get("guid"),
                "company_slug": row.get("companySlug"),
                "expiry_date": _iso_date(row.get("expiryDate")),
                "salary_period": row.get("salaryPeriod"),
                "salary_currency": row.get("currency"),
                "salary_min": row.get("minSalary"),
                "salary_max": row.get("maxSalary"),
                "seniority": row.get("seniority"),
                "employment_type": row.get("employmentType"),
                "candidate_locations": restrictions or [],
                "candidate_country_codes": [
                    item.get("alpha2") for item in restrictions
                    if isinstance(item, Mapping) and isinstance(item.get("alpha2"), str)
                ] if isinstance(restrictions, list) else [],
                "timezone_restrictions": timezone_restrictions or [],
                "timezone_open": not bool(timezone_restrictions),
                "worldwide_eligibility": not bool(restrictions),
                "categories": row.get("categories"),
                "parent_categories": row.get("parentCategories"),
            }
        elif adapter == "jobicy":
            title, company, url, apply_url = row.get("jobTitle"), row.get("companyName"), row.get("url"), row.get("applyUrl") or row.get("url")
            description, published_at, location = row.get("jobDescription") or row.get("jobExcerpt"), row.get("pubDate"), row.get("jobGeo")
            salary = _salary_text(row)
            extra = {"provider_id": row.get("id"), "job_industry": row.get("jobIndustry"), "job_level": row.get("jobLevel"),
                     "job_type": row.get("jobType"), "salary_period": row.get("salaryPeriod")}
        elif adapter == "arbeitnow":
            title, company, url = row.get("title"), row.get("company_name"), row.get("url")
            description, published_at, location = row.get("description"), row.get("created_at"), row.get("location")
            extra = {"tags": row.get("tags"), "remote": row.get("remote"), "slug": row.get("slug")}
        elif adapter == "workingnomads":
            title, company, url = row.get("title"), row.get("company_name") or row.get("company"), row.get("url")
            description, published_at, location = row.get("description"), row.get("pub_date"), row.get("location")
        elif adapter == "4dayweek":
            slug = _string(row.get("slug"))
            title, company = row.get("title") or row.get("job_title"), row.get("company") or row.get("company_name")
            url, apply_url = row.get("url") or (f"https://4dayweek.io/job/{slug}" if slug else None), row.get("apply_url")
            description, published_at, location = row.get("description") or row.get("summary"), row.get("posted_at") or row.get("created_at"), row.get("location")
        elif adapter == "greenhouse":
            title, company, url = row.get("title"), source.company_name, row.get("absolute_url")
            description, published_at = row.get("content"), row.get("updated_at") or row.get("first_published")
            location = row.get("location")
            department = _display(row.get("departments"))
            extra = {"department": department, "departments": department, "office": _display(row.get("offices")), "provider_id": row.get("id")}
        elif adapter == "lever":
            categories = row.get("categories") if isinstance(row.get("categories"), Mapping) else {}
            title, company, url, apply_url = row.get("text") or row.get("title"), source.company_name, row.get("hostedUrl"), row.get("applyUrl")
            description, published_at, location = row.get("descriptionPlain") or row.get("description"), row.get("createdAt"), categories.get("location")
            extra = {"team": categories.get("team"), "commitment": categories.get("commitment"), "workplace_type": row.get("workplaceType")}
        elif adapter == "ashby":
            title, company, url, apply_url = row.get("title"), source.company_name, row.get("jobUrl"), row.get("applyUrl")
            description, published_at, location = row.get("descriptionHtml") or row.get("description"), row.get("publishedAt"), row.get("location")
            extra = {"is_remote": row.get("isRemote"), "employment_type": row.get("employmentType"), "department": row.get("departmentName"), "team": row.get("teamName")}
        elif adapter == "smartrecruiters":
            title, company = row.get("name"), source.company_name
            url, apply_url = row.get("jobAdUrl"), row.get("applyUrl")
            description, published_at, location = row.get("jobAd"), row.get("releasedDate") or row.get("createdOn"), row.get("location")
            extra = {"provider_id": row.get("id"), "ref_number": row.get("refNumber"), "department": row.get("department")}
        elif adapter == "workable":
            title, company, url, apply_url = row.get("title"), source.company_name or row.get("company"), row.get("url") or row.get("shortlink"), row.get("application_url")
            description, published_at, location = row.get("description") or row.get("description_text"), row.get("created_at"), row.get("location")
        elif adapter == "recruitee":
            title, company, url, apply_url = row.get("title"), source.company_name or row.get("company_name"), row.get("careers_url") or row.get("url"), row.get("careers_url")
            description, published_at, location = row.get("description") or row.get("description_html"), row.get("created_at"), row.get("location") or row.get("city")
            extra = {"department": row.get("department"), "remote": row.get("remote")}
        elif adapter == "teamtailor":
            attrs = row.get("attributes") if isinstance(row.get("attributes"), Mapping) else row
            title, company, url = attrs.get("title"), source.company_name, attrs.get("url") or attrs.get("apply-url")
            apply_url = attrs.get("apply-url") or attrs.get("url")
            description, published_at, location = attrs.get("body") or attrs.get("description"), attrs.get("created-at"), attrs.get("locations")
            extra = {"employment_type": attrs.get("employment-type"), "remote": attrs.get("remote")}
        elif adapter == "workday":
            title, company = row.get("title"), source.company_name
            external_path = _string(row.get("externalPath"))
            url = urljoin(source.url, external_path) if external_path else row.get("url")
            apply_url = row.get("applyUrl") or url
            description, published_at, location = row.get("jobDescription") or row.get("description"), row.get("postedOn"), row.get("locationsText")
            extra = {"provider_id": row.get("bulletFields"), "remote_type": row.get("remoteType"), "job_req_id": row.get("jobReqId")}
        elif adapter == "nyc_opendata":
            job_id = _string(row.get("job_id"))
            title, company = row.get("business_title") or row.get("civil_service_title"), row.get("agency")
            url = row.get("external_job_url") or (f"https://cityjobs.nyc.gov/job/{job_id}" if job_id else None)
            apply_url = url
            description, published_at, location = row.get("job_description"), row.get("posting_date"), row.get("work_location") or row.get("work_location_1")
            salary = " - ".join(str(v) for v in (row.get("salary_range_from"), row.get("salary_range_to")) if v is not None)
            extra = {"job_id": job_id, "posting_type": row.get("posting_type"), "career_level": row.get("career_level"), "job_category": row.get("job_category")}
        elif adapter == "adzuna":
            company = row.get("company")
            title, url, apply_url = row.get("title"), row.get("redirect_url"), row.get("redirect_url")
            description, published_at, location = row.get("description"), row.get("created"), row.get("location")
            salary = _salary_text(row)
            extra = {"category": row.get("category"), "contract_type": row.get("contract_type"), "contract_time": row.get("contract_time")}
        elif adapter == "jooble":
            title, company, url, apply_url = row.get("title"), row.get("company"), row.get("link"), row.get("link")
            description, published_at, location = row.get("snippet"), row.get("updated"), row.get("location")
            salary = row.get("salary")
        elif adapter == "careerjet":
            title, company, url, apply_url = row.get("title"), row.get("company"), row.get("url"), row.get("url")
            description, published_at, location = row.get("description"), row.get("date"), row.get("locations")
        elif adapter == "findwork":
            title, company, url, apply_url = row.get("role") or row.get("title"), row.get("company_name") or row.get("company"), row.get("url"), row.get("url")
            description, published_at, location = row.get("text") or row.get("description"), row.get("date_posted"), row.get("location")
        elif adapter == "themuse":
            company = row.get("company")
            title, url = row.get("name"), _lookup(row, "refs.landing_page")
            apply_url = url
            description, published_at, location = row.get("contents"), row.get("publication_date"), row.get("locations")
        elif adapter == "reed":
            title, company, url, apply_url = row.get("jobTitle"), row.get("employerName"), row.get("jobUrl"), row.get("jobUrl")
            description, published_at, location = row.get("jobDescription"), row.get("date"), row.get("locationName")
            salary = _salary_text(row)
        elif adapter == "jobspipe":
            title, company, url, apply_url = row.get("job_title"), row.get("company"), row.get("job_url"), row.get("apply_url") or row.get("job_url")
            description, published_at, location = row.get("description"), row.get("posted_at"), row.get("location")
            salary = _salary_text(row)
            extra = {"job_country_code": row.get("job_country_code"), "remote": row.get("remote"), "seniority": row.get("seniority")}
        elif adapter == "jobtech":
            raw_source = row.get("_source") if isinstance(row.get("_source"), Mapping) else row
            title, company = raw_source.get("headline") or raw_source.get("title"), raw_source.get("employer", {}).get("name") if isinstance(raw_source.get("employer"), Mapping) else raw_source.get("employer")
            url, apply_url = raw_source.get("webpage_url") or raw_source.get("url"), raw_source.get("application_url")
            description, published_at, location = raw_source.get("description"), raw_source.get("publication_date"), raw_source.get("workplace_address")
            extra = {"occupation": raw_source.get("occupation"), "employment_type": raw_source.get("employment_type")}
        elif adapter in {"mycareersfuture", "eures"}:
            title, company = row.get("title") or row.get("jobTitle"), row.get("companyName") or row.get("employer")
            url, apply_url = row.get("url") or row.get("jobUrl"), row.get("applyUrl") or row.get("url")
            description, published_at, location = row.get("description") or row.get("jobDescription"), row.get("postedDate") or row.get("createdAt"), row.get("location")
        elif adapter == "authenticjobs":
            title, company, url = row.get("title"), _display(row.get("company")), row.get("url") or row.get("link")
            description, published_at, location = row.get("description") or row.get("summary"), row.get("posted_at") or row.get("date"), row.get("location")
            apply_url = row.get("apply_url")
        else:
            title, company = row.get("title") or row.get("jobTitle"), row.get("company") or row.get("company_name")
            url, apply_url = row.get("url") or row.get("link"), row.get("apply_url") or row.get("applyUrl")
            description, published_at, location = row.get("description") or row.get("summary"), row.get("published_at") or row.get("created_at"), row.get("location")

        job = _record(
            raw=row, source=source, title=title, company=company, url=url, apply_url=apply_url,
            description=description, published_at=published_at, location=location,
            salary_text=salary, extra_meta=extra,
        )
        if job:
            parsed.append(job)
    return parsed


def _rss_published(entry: Mapping[str, Any]) -> str | None:
    for key in ("published", "updated", "created"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            try:
                parsed = parsedate_to_datetime(value)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                return parsed.astimezone(UTC).isoformat()
            except (TypeError, ValueError, OverflowError):
                return _iso_date(value)
    return None


def _extract_company_from_title(title: str) -> str | None:
    if ":" in title:
        prefix = title.split(":", 1)[0].strip()
        if 2 <= len(prefix) <= 80:
            return prefix
    lowered = title.casefold()
    if " at " in lowered:
        candidate = title[lowered.rfind(" at ") + 4 :].strip()
        if 2 <= len(candidate) <= 80:
            return candidate
    return None


def _source_attribution_meta(source: SourceConfig) -> dict[str, Any]:
    return _source_metadata(source)


def parse_rss(content: bytes, source: SourceConfig) -> list[RawJob]:
    """Parse RSS 2.0, Atom 1.0, RSS 1.0 and supported feedparser extensions."""
    if feedparser is None:
        raise RuntimeError("RSS scraping requires the feedparser dependency")
    feed = feedparser.parse(content)
    jobs: list[RawJob] = []
    for entry in feed.entries:
        title = _string(entry.get("title"))
        url = _string(entry.get("link"))
        if not title or not url:
            continue
        author = _string(entry.get("author")) or _string(entry.get("dc_creator"))
        content_list = entry.get("content", [])
        content_value = content_list[0].get("value") if isinstance(content_list, list) and content_list and isinstance(content_list[0], Mapping) else None
        description = entry.get("summary") or content_value or entry.get("description")
        categories = [
            str(item.get("term")) for item in entry.get("tags", [])
            if isinstance(item, Mapping) and item.get("term")
        ]
        resolved = urljoin(source.url, url)
        jobs.append(RawJob(
            title=title,
            company=author or _extract_company_from_title(title) or source.company_name,
            url=resolved,
            apply_url=_string(entry.get("apply_url")) or _string(entry.get("application_link")),
            description=clean_html(description if isinstance(description, str) else None),
            source=source.name,
            published_at=_rss_published(entry),
            location=_string(entry.get("location")),
            raw_meta={"categories": categories, "author": author, "source_payload_keys": sorted(str(key) for key in entry.keys()), "ooccupy_source": _source_attribution_meta(source)},
        ))
    if getattr(feed, "bozo", False):
        LOGGER.warning("Feed parser reported malformed XML", extra={"source": source.name})
    return jobs


def _has_recent_key(job: RawJob, recent_keys: set[RecentKey]) -> bool:
    return bool(job.company) and (normalize_company(job.company or ""), normalize_title(job.title)) in recent_keys


def _auth_for_source(source: SourceConfig) -> tuple[dict[str, str], httpx.Auth | tuple[str, str] | None, dict[str, Any]]:
    headers = dict(source.headers)
    params = dict(source.params)
    auth_kind = source.auth.get("kind")
    secret_env = source.auth.get("env")
    secret = os.getenv(str(secret_env)) if secret_env else None
    auth: httpx.Auth | tuple[str, str] | None = None
    if auth_kind == "bearer" and secret:
        headers["Authorization"] = f"Bearer {secret}"
    elif auth_kind == "header" and secret:
        prefix = str(source.auth.get("prefix", ""))
        headers[str(source.auth.get("header", "X-API-Key"))] = f"{prefix}{secret}"
    elif auth_kind == "basic_key" and secret:
        auth = (secret, "")
    elif auth_kind == "query" and secret:
        params[str(source.auth.get("query_param", "api_key"))] = secret
    return headers, auth, params


class RssJsonScraper(BaseScraper):
    """Official API/RSS collection with validators, source-specific polling and pagination."""

    def __init__(self, http: AsyncHttpClient) -> None:
        self.http = http
        self.last_metrics: list[dict[str, Any]] = []

    async def scrape(
        self,
        source: SourceConfig,
        recent_keys: set[RecentKey] | None = None,
        source_state: Mapping[str, Any] | None = None,
    ) -> list[RawJob]:
        if source.type not in {"rss", "json"}:
            raise ValueError(f"{source.name} is not an RSS/JSON source")
        if not source.request_ready:
            raise RuntimeError(f"Source {source.name} is disabled by config, credentials, or policy gate")

        started = time.perf_counter()
        request_count_start = self.http.request_count(source.name)
        state = source_state or {}
        headers, auth, base_params = _auth_for_source(source)
        if state.get("last_etag"):
            headers["If-None-Match"] = str(state["last_etag"])
        if state.get("last_modified"):
            headers["If-Modified-Since"] = str(state["last_modified"])
        pagination = source.pagination
        mode = str(pagination.get("mode", "none"))
        max_pages = max(1, min(20, int(pagination.get("max_pages", 1))))
        page_param = str(pagination.get("page_param", "page"))
        cursor_param = str(pagination.get("cursor_param", "cursor"))
        next_cursor_path = str(pagination.get("next_cursor_path", "nextCursor"))
        page_size_param = pagination.get("page_size_param")
        params = dict(base_params)
        if page_size_param and pagination.get("page_size") is not None:
            params[str(page_size_param)] = pagination["page_size"]
        cursor: str | None = None
        if mode == "cursor" and bool(pagination.get("resume_cursor", False)):
            cursor = _string(state.get("last_next_cursor"))
        jobs: list[RawJob] = []
        etag = str(state.get("last_etag")) if state.get("last_etag") else None
        last_modified = str(state.get("last_modified")) if state.get("last_modified") else None
        http_status: int | None = None
        pages_fetched = 0
        request_count = 0
        for page_number in range(max_pages):
            request_params = dict(params)
            if mode == "page":
                request_params[page_param] = int(pagination.get("start_page", 1)) + page_number
            elif mode == "offset":
                request_params[str(pagination.get("offset_param", "offset"))] = int(pagination.get("start_offset", 0)) + page_number * int(pagination.get("page_size", 50))
            elif mode == "cursor" and cursor:
                request_params[cursor_param] = cursor

            if source.rate_limit_sec and pages_fetched:
                await asyncio.sleep(source.rate_limit_sec)
            request_headers = dict(headers)
            if pages_fetched > 0:
                request_headers.pop("If-None-Match", None)
                request_headers.pop("If-Modified-Since", None)
            response = await self.http.request(
                source.method, source.url, params=request_params,
                json_body=source.body if source.method == "POST" else None,
                headers=request_headers, auth=auth, allow_not_modified=True,
                request_tag=source.name,
            )
            request_count += 1
            pages_fetched += 1
            http_status = response.status_code
            if response.status_code == 304:
                break
            if page_number == 0:
                etag = response.headers.get("ETag") or etag
                last_modified = response.headers.get("Last-Modified") or last_modified

            if source.type == "rss":
                page_jobs = parse_rss(response.content, source)
                response_payload: Any = None
            else:
                response_payload = response.json()
                page_jobs = parse_json_jobs(response_payload, source)
            jobs.extend(page_jobs)

            if mode == "cursor":
                next_value = _lookup(response_payload, next_cursor_path)
                cursor = _string(next_value)
                if not cursor:
                    break
            elif mode in {"page", "offset"}:
                if not page_jobs or len(page_jobs) < int(pagination.get("page_size", len(page_jobs) or 1)):
                    break
            else:
                break

        if recent_keys:
            jobs = [job for job in jobs if not _has_recent_key(job, recent_keys)]
        metric = {
            "source": source.name,
            "status": "success",
            "item_count": len(jobs),
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "http_status": http_status,
            "etag": etag,
            "last_modified": last_modified,
            "next_cursor": cursor,
            "pages_fetched": pages_fetched,
            "request_count": self.http.request_count(source.name) - request_count_start,
        }
        self.last_metrics.append(metric)
        LOGGER.info("Official source fetched", extra={"source": source.name, "count": len(jobs), "pages": pages_fetched, "status": http_status})
        return jobs

    async def scrape_many(
        self,
        sources: Iterable[SourceConfig],
        recent_keys: set[RecentKey] | None = None,
        source_states: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> tuple[list[RawJob], list[dict[str, str]]]:
        enabled = [source for source in sources if source.enabled and source.request_ready and source.type in {"rss", "json"}]
        self.last_metrics = []
        states = source_states or {}
        results = await asyncio.gather(
            *(self.scrape(source, recent_keys, states.get(source.name)) for source in enabled),
            return_exceptions=True,
        )
        jobs: list[RawJob] = []
        errors: list[dict[str, str]] = []
        for source, result in zip(enabled, results, strict=True):
            if isinstance(result, BaseException):
                error_text = str(result)
                # A few APIs (notably Jooble) place credentials in the endpoint path.
                # Remove the active endpoint and all configured secrets before logging.
                secrets = [source.url]
                for env_name in (source.url_env, source.requires_env, source.auth.get("env"), *source.requires_env_all):
                    if isinstance(env_name, str):
                        secret = os.getenv(env_name)
                        if secret:
                            secrets.append(secret)
                for secret in secrets:
                    error_text = error_text.replace(secret, "[REDACTED_SOURCE_SECRET]")
                error = redact_secrets(error_text)
                LOGGER.error("Source failed; other feeds continue", extra={"source": source.name, "error": error})
                errors.append({"source": source.name, "error": error})
                self.last_metrics.append({
                    "source": source.name, "status": "failure", "item_count": 0,
                    "error": error, "request_count": self.http.request_count(source.name), "pages_fetched": 0,
                })
            else:
                jobs.extend(result)
        return jobs, errors
