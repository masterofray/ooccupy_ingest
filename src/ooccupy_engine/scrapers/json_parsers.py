#!/usr/bin/env python3

from __future__ import annotations
"""JSON payload parsers for supported job-board / ATS adapters."""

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
from typing          import Any
from collections.abc import Mapping

from ..core          import RawJob
from .metadata       import _record
from ..configs       import logger, SourceConfig
from .parse_helpers  import (_string, 
                             _iso_date,
                             _lookup, 
                             _rows, 
                             _display, 
                             _salary_text)


_GEO_COUNTRY_ALIASES: dict[str, str] = {
    "indonesia": "ID", "indonesian": "ID",
    "singapore": "SG", "malaysia": "MY", "philippines": "PH",
    "thailand": "TH", "vietnam": "VN", "viet nam": "VN",
    "india": "IN", "pakistan": "PK", "bangladesh": "BD",
    "sri lanka": "LK", "nepal": "NP", "japan": "JP", "south korea": "KR",
    "korea": "KR", "china": "CN", "taiwan": "TW", "hong kong": "HK",
    "australia": "AU", "new zealand": "NZ",
    "united states": "US", "usa": "US", "u.s.": "US", "canada": "CA",
    "united kingdom": "GB", "uk": "GB", "ireland": "IE",
    "germany": "DE", "france": "FR", "spain": "ES", "italy": "IT",
    "netherlands": "NL", "belgium": "BE", "sweden": "SE", "norway": "NO",
    "denmark": "DK", "finland": "FI", "switzerland": "CH", "poland": "PL",
    "portugal": "PT", "austria": "AT", "romania": "RO", "czech republic": "CZ",
    "brazil": "BR", "mexico": "MX", "argentina": "AR", "colombia": "CO",
    "south africa": "ZA", "nigeria": "NG", "kenya": "KE", "egypt": "EG",
    "united arab emirates": "AE", "uae": "AE", "israel": "IL", "turkey": "TR",
}


def _infer_geo_eligibility(value: str) -> tuple[list[str], list[str], bool]:
    """Infer explicit country/region restrictions from a provider location string.

    Unknown location text is not promoted to worldwide eligibility. It remains
    unclassified for human review by the normal matching/eligibility pipeline.
    """
    folded = " ".join(value.casefold().replace("/", " ").split())
    country_codes: set[str] = set()
    for label, code in _GEO_COUNTRY_ALIASES.items():
        if re.search(rf"(?<![a-z]){re.escape(label)}(?![a-z])", folded):
            country_codes.add(code)

    region_codes: set[str] = set()
    region_patterns = {
        "APAC": ("apac", "asia-pacific", "asia pacific", "asia"),
        "EUROPE": ("europe", "european union", "emea"),
        "AMERICAS": ("americas", "north america", "south america", "latin america"),
        "AFRICA": ("africa",),
        "MIDDLE_EAST": ("middle east",),
    }
    for code, labels in region_patterns.items():
        if any(label in folded for label in labels):
            region_codes.add(code)

    worldwide = any(term in folded for term in (
        "worldwide", "anywhere", "global", "work from anywhere", "open to all countries",
    ))
    return sorted(country_codes), sorted(region_codes), worldwide


def _parse_hn_jobs(data: Any, source: SourceConfig) -> list[RawJob]:
    """Parse hiring comments in the common `Company | Role | Location` convention."""
    try:
        hits                 = _rows(data, "hits")
        parsed: list[RawJob] = list()
        for hit in hits:
            try:
                if hit.get("_tags") and "comment" not in hit.get("_tags", list()):
                    continue
                comment = clean_html_safe = _string(hit.get("comment_text")) or ""
                from ..utils import clean_html as _clean  # local import keeps this parser self-contained
                comment    = _clean(comment) or ""
                first_line = next((line.strip() for line in comment.splitlines() if line.strip()), "")
                parts      = [part.strip(" -*\t") for part in re.split(r"\s+[|•]\s+", first_line) if part.strip()]
                # Require at least company + role. Avoid fabricating a company from a free-form comment.
                if len(parts) < 2:
                    continue
                company, title = parts[0][:300], parts[1][:500]
                item_id        = _string(hit.get("objectID"))
                if not item_id:
                    continue
                parsed_job = _record(
                    raw          = hit,
                    source       = source,
                    title        = title,
                    company      = company,
                    url          = f"https://news.ycombinator.com/item?id={item_id}",
                    apply_url    = None,
                    description  = comment,
                    published_at = hit.get("created_at_i"),
                    location     = parts[2] if len(parts) > 2 else None,
                    extra_meta   = {"hn_author"        : hit.get("author"), 
                                    "hn_parent_id"     : hit.get("parent_id"), 
                                    "parse_convention" : "company|role|location"})
                if parsed_job:
                    parsed.append(parsed_job)
            except Exception as exc:
                logger.debug("_parse_hn_jobs skipped one hit: %s", exc)
                continue
        return parsed
    except Exception as exc:
        logger.debug("_parse_hn_jobs failed for %s: %s", getattr(source, "name", "?"), exc)
        return list()


def _parse_with_field_map(data: Any, source: SourceConfig) -> list[RawJob]:
    """Parse payload rows using a user-supplied `source.field_map`."""
    try:
        items                = _rows(data, source.response_path)
        mapping              = source.field_map
        parsed: list[RawJob] = list()
        for row in items:
            try:
                company_value = _lookup(row, mapping.get("company"))
                if company_value is None and source.company_name:
                    company_value = source.company_name
                job = _record(
                    raw          = row,
                    source       = source,
                    title        = _lookup(row, mapping.get("title", "title")),
                    company      = company_value,
                    url          = _lookup(row, mapping.get("url", "url")),
                    apply_url    = _lookup(row, mapping.get("apply_url")) if mapping.get("apply_url") else None,
                    description  = _lookup(row, mapping.get("description", "description")),
                    published_at = _lookup(row, mapping.get("published_at", "published_at")),
                    location     = _lookup(row, mapping.get("location")) if mapping.get("location") else None,
                    salary_text  = _lookup(row, mapping.get("salary")) if mapping.get("salary") else _salary_text(row),
                    extra_meta   = {"provider_id": _lookup(row, mapping["id"])} if mapping.get("id") else None)
                if job:
                    parsed.append(job)
            except Exception as exc:
                logger.debug("_parse_with_field_map skipped one row: %s", exc)
                continue
        return parsed
    except Exception as exc:
        logger.debug("_parse_with_field_map failed for %s: %s", getattr(source, "name", "?"), exc)
        return list()


def parse_json_jobs(data: Any, source: SourceConfig) -> list[RawJob]:
    """Map known job-board/ATS payloads into the shared RawJob contract."""
    logger.debug("parse_json_jobs start source=%s adapter=%s", source.name, source.adapter)
    try:
        if source.field_map:
            return _parse_with_field_map(data, source)

        adapter              = source.adapter or "generic"
        item_path_by_adapter = {
            "remoteok"        : None,
            "remotive"        : "jobs",
            "himalayas"       : "jobs",
            "jobicy"          : "jobs",
            "arbeitnow"       : "data",
            "workingnomads"   : None,
            "4dayweek"        : "data",
            "greenhouse"      : "jobs",
            "lever"           : None,
            "ashby"           : "jobs",
            "smartrecruiters" : "content",
            "workable"        : None,
            "recruitee"       : "offers",
            "teamtailor"      : "data",
            "workday"         : "jobPostings",
            "nyc_opendata"    : None,
            "adzuna"          : "results",
            "jooble"          : "jobs",
            "careerjet"       : "jobs",
            "findwork"        : "results",
            "themuse"         : "results",
            "reed"            : None,
            "jobspipe"        : "data",
            "jobtech"         : "hits.hits",
            "mycareersfuture" : "results",
            "eures"           : "results",
            "authenticjobs"   : "listings",
            "generic"         : source.response_path,
        }
        items = _rows(data, item_path_by_adapter.get(adapter, source.response_path))
        if adapter == "remoteok":
            items = [row for row in items if not row.get("legal")]
        if adapter == "algolia_hn":
            return _parse_hn_jobs(data, source)

        parsed: list[RawJob] = list()
        for row in items:
            # Each row is parsed in isolation; one bad row must not kill the whole page.
            try:
                company: Any           = None
                title: Any             = None
                url: Any               = None
                apply_url: Any         = None
                description: Any       = None
                published_at: Any      = None
                location: Any          = None
                salary: Any            = _salary_text(row)
                extra: dict[str, Any]  = dict()

                match adapter:
                    case "remoteok":
                        title, company, url, apply_url = row.get("position") or row.get("title"), row.get("company"), row.get("url"), row.get("apply_url")
                        description, published_at, location = row.get("description"), row.get("epoch") or row.get("date"), row.get("location")
                    case "remotive":
                        title, company, url = row.get("title"), row.get("company_name"), row.get("url")
                        description, published_at = row.get("description"), row.get("publication_date")
                        location, apply_url, salary = row.get("candidate_required_location"), row.get("url"), row.get("salary")
                    case "himalayas":
                        title, company = row.get("title"), row.get("companyName")
                        guid           = _string(row.get("guid"))
                        if guid and not guid.startswith(("http://", "https://")):
                            guid = urljoin_safe("https://himalayas.app/", guid)
                        url = guid or row.get("applicationLink")
                        # Himalayas requires the Apply action to use its applicationLink exactly.
                        apply_url             = row.get("applicationLink")
                        description, published_at = row.get("description") or row.get("excerpt"), row.get("pubDate")
                        location              = row.get("locationRestrictions") or row.get("location")
                        salary                = _salary_text(row)
                        restrictions          = row.get("locationRestrictions")
                        timezone_restrictions = row.get("timezoneRestrictions")
                        extra                 = {
                            "provider_guid"           : row.get("guid"),
                            "company_slug"            : row.get("companySlug"),
                            "expiry_date"             : _iso_date(row.get("expiryDate")),
                            "salary_period"           : row.get("salaryPeriod"),
                            "salary_currency"         : row.get("currency"),
                            "salary_min"              : row.get("minSalary"),
                            "salary_max"              : row.get("maxSalary"),
                            "seniority"               : row.get("seniority"),
                            "employment_type"         : row.get("employmentType"),
                            "candidate_locations"     : restrictions or list(),
                            "candidate_country_codes" : [
                                item.get("alpha2") for item in restrictions
                                if isinstance(item, Mapping) and isinstance(item.get("alpha2"), str)
                            ] if isinstance(restrictions, list) else list(),
                            "timezone_restrictions"   : timezone_restrictions or list(),
                            "timezone_open"           : not bool(timezone_restrictions),
                            "worldwide_eligibility"   : not bool(restrictions),
                            "categories"              : row.get("categories"),
                            "parent_categories"       : row.get("parentCategories"),
                        }
                    case "jobicy":
                        title, company, url, apply_url = row.get("jobTitle"), row.get("companyName"), row.get("url"), row.get("applyUrl") or row.get("url")
                        description, published_at, location = row.get("jobDescription") or row.get("jobExcerpt"), row.get("pubDate"), row.get("jobGeo")
                        salary = _salary_text(row)
                        job_geo = str(row.get("jobGeo") or "").strip()
                        geo_country_codes, geo_region_codes, worldwide_eligibility = _infer_geo_eligibility(job_geo)
                        extra  = {
                            "provider_id"            : row.get("id"),
                            "job_industry"           : row.get("jobIndustry"),
                            "job_level"              : row.get("jobLevel"),
                            "job_type"               : row.get("jobType"),
                            "salary_period"          : row.get("salaryPeriod"),
                            "jobicy_geo"             : job_geo,
                            "candidate_country_codes": geo_country_codes,
                            "candidate_region_codes" : geo_region_codes,
                            "worldwide_eligibility"  : worldwide_eligibility,
                        }
                    case "arbeitnow":
                        title, company, url = row.get("title"), row.get("company_name"), row.get("url")
                        description, published_at, location = row.get("description"), row.get("created_at"), row.get("location")
                        extra = {"tags": row.get("tags"), "remote": row.get("remote"), "slug": row.get("slug")}
                    case "workingnomads":
                        title, company, url = row.get("title"), row.get("company_name") or row.get("company"), row.get("url")
                        description, published_at, location = row.get("description"), row.get("pub_date"), row.get("location")
                    case "4dayweek":
                        slug = _string(row.get("slug"))
                        title, company = row.get("title") or row.get("job_title"), row.get("company") or row.get("company_name")
                        url, apply_url = row.get("url") or (f"https://4dayweek.io/job/{slug}" if slug else None), row.get("apply_url")
                        description, published_at, location = row.get("description") or row.get("summary"), row.get("posted_at") or row.get("created_at"), row.get("location")
                    case "greenhouse":
                        title, company, url = row.get("title"), source.company_name, row.get("absolute_url")
                        description, published_at = row.get("content"), row.get("updated_at") or row.get("first_published")
                        location   = row.get("location")
                        department = _display(row.get("departments"))
                        extra      = {"department": department, "departments": department, "office": _display(row.get("offices")), "provider_id": row.get("id")}
                    case "lever":
                        categories = row.get("categories") if isinstance(row.get("categories"), Mapping) else dict()
                        title, company, url, apply_url = row.get("text") or row.get("title"), source.company_name, row.get("hostedUrl"), row.get("applyUrl")
                        description, published_at, location = row.get("descriptionPlain") or row.get("description"), row.get("createdAt"), categories.get("location")
                        extra = {"team": categories.get("team"), "commitment": categories.get("commitment"), "workplace_type": row.get("workplaceType")}
                    case "ashby":
                        title, company, url, apply_url = row.get("title"), source.company_name, row.get("jobUrl"), row.get("applyUrl")
                        description, published_at, location = row.get("descriptionHtml") or row.get("description"), row.get("publishedAt"), row.get("location")
                        extra = {"is_remote": row.get("isRemote"), "employment_type": row.get("employmentType"), "department": row.get("departmentName"), "team": row.get("teamName")}
                    case "smartrecruiters":
                        title, company = row.get("name"), source.company_name
                        url, apply_url = row.get("jobAdUrl"), row.get("applyUrl")
                        description, published_at, location = row.get("jobAd"), row.get("releasedDate") or row.get("createdOn"), row.get("location")
                        extra = {"provider_id": row.get("id"), "ref_number": row.get("refNumber"), "department": row.get("department")}
                    case "workable":
                        title, company, url, apply_url = row.get("title"), source.company_name or row.get("company"), row.get("url") or row.get("shortlink"), row.get("application_url")
                        description, published_at, location = row.get("description") or row.get("description_text"), row.get("created_at"), row.get("location")
                    case "recruitee":
                        title, company, url, apply_url = row.get("title"), source.company_name or row.get("company_name"), row.get("careers_url") or row.get("url"), row.get("careers_url")
                        description, published_at, location = row.get("description") or row.get("description_html"), row.get("created_at"), row.get("location") or row.get("city")
                        extra = {"department": row.get("department"), "remote": row.get("remote")}
                    case "teamtailor":
                        attrs = row.get("attributes") if isinstance(row.get("attributes"), Mapping) else row
                        title, company, url = attrs.get("title"), source.company_name, attrs.get("url") or attrs.get("apply-url")
                        apply_url = attrs.get("apply-url") or attrs.get("url")
                        description, published_at, location = attrs.get("body") or attrs.get("description"), attrs.get("created-at"), attrs.get("locations")
                        extra = {"employment_type": attrs.get("employment-type"), "remote": attrs.get("remote")}
                    case "workday":
                        title, company = row.get("title"), source.company_name
                        external_path  = _string(row.get("externalPath"))
                        url            = urljoin_safe(source.url, external_path) if external_path else row.get("url")
                        apply_url      = row.get("applyUrl") or url
                        description, published_at, location = row.get("jobDescription") or row.get("description"), row.get("postedOn"), row.get("locationsText")
                        extra = {"provider_id": row.get("bulletFields"), "remote_type": row.get("remoteType"), "job_req_id": row.get("jobReqId")}
                    case "nyc_opendata":
                        job_id = _string(row.get("job_id"))
                        title, company = row.get("business_title") or row.get("civil_service_title"), row.get("agency")
                        url = row.get("external_job_url") or (f"https://cityjobs.nyc.gov/job/{job_id}" if job_id else None)
                        apply_url = url
                        description, published_at, location = row.get("job_description"), row.get("posting_date"), row.get("work_location") or row.get("work_location_1")
                        salary = " - ".join(str(v) for v in (row.get("salary_range_from"), row.get("salary_range_to")) if v is not None)
                        extra  = {"job_id": job_id, "posting_type": row.get("posting_type"), "career_level": row.get("career_level"), "job_category": row.get("job_category")}
                    case "adzuna":
                        company = row.get("company")
                        title, url, apply_url = row.get("title"), row.get("redirect_url"), row.get("redirect_url")
                        description, published_at, location = row.get("description"), row.get("created"), row.get("location")
                        salary = _salary_text(row)
                        extra  = {"category": row.get("category"), "contract_type": row.get("contract_type"), "contract_time": row.get("contract_time")}
                    case "jooble":
                        title, company, url, apply_url = row.get("title"), row.get("company"), row.get("link"), row.get("link")
                        description, published_at, location = row.get("snippet"), row.get("updated"), row.get("location")
                        salary = row.get("salary")
                    case "careerjet":
                        title, company, url, apply_url = row.get("title"), row.get("company"), row.get("url"), row.get("url")
                        description, published_at, location = row.get("description"), row.get("date"), row.get("locations")
                    case "findwork":
                        title, company, url, apply_url = row.get("role") or row.get("title"), row.get("company_name") or row.get("company"), row.get("url"), row.get("url")
                        description, published_at, location = row.get("text") or row.get("description"), row.get("date_posted") or row.get("pub_date"), row.get("location")
                    case "themuse":
                        company = row.get("company")
                        title, url = row.get("name"), _lookup(row, "refs.landing_page")
                        apply_url = url
                        description, published_at, location = row.get("contents"), row.get("publication_date"), row.get("locations")
                    case "reed":
                        title, company, url, apply_url = row.get("jobTitle"), row.get("employerName"), row.get("jobUrl"), row.get("jobUrl")
                        description, published_at, location = row.get("jobDescription"), row.get("date"), row.get("locationName")
                        salary = _salary_text(row)
                    case "jobspipe":
                        title, company, url, apply_url = row.get("job_title"), row.get("company"), row.get("job_url"), row.get("apply_url") or row.get("job_url")
                        description, published_at, location = row.get("description"), row.get("posted_at"), row.get("location")
                        salary = _salary_text(row)
                        extra  = {"job_country_code": row.get("job_country_code"), "remote": row.get("remote"), "seniority": row.get("seniority")}
                    case "jobtech":
                        raw_source = row.get("_source") if isinstance(row.get("_source"), Mapping) else row
                        title, company = raw_source.get("headline") or raw_source.get("title"), raw_source.get("employer", dict()).get("name") if isinstance(raw_source.get("employer"), Mapping) else raw_source.get("employer")
                        url, apply_url = raw_source.get("webpage_url") or raw_source.get("url"), raw_source.get("application_url")
                        description, published_at, location = raw_source.get("description"), raw_source.get("publication_date"), raw_source.get("workplace_address")
                        extra = {"occupation": raw_source.get("occupation"), "employment_type": raw_source.get("employment_type")}
                    case "mycareersfuture" | "eures":
                        title, company = row.get("title") or row.get("jobTitle"), row.get("companyName") or row.get("employer")
                        url, apply_url = row.get("url") or row.get("jobUrl"), row.get("applyUrl") or row.get("url")
                        description, published_at, location = row.get("description") or row.get("jobDescription"), row.get("postedDate") or row.get("createdAt"), row.get("location")
                    case "authenticjobs":
                        title, company, url = row.get("title"), _display(row.get("company")), row.get("url") or row.get("link")
                        description, published_at, location = row.get("description") or row.get("summary"), row.get("posted_at") or row.get("date"), row.get("location")
                        apply_url = row.get("apply_url")
                    case _:
                        title, company = row.get("title") or row.get("jobTitle"), row.get("company") or row.get("company_name")
                        url, apply_url = row.get("url") or row.get("link"), row.get("apply_url") or row.get("applyUrl")
                        description, published_at, location = row.get("description") or row.get("summary"), row.get("published_at") or row.get("created_at"), row.get("location")

                job = _record(
                    raw          = row,
                    source       = source,
                    title        = title,
                    company      = company,
                    url          = url,
                    apply_url    = apply_url,
                    description  = description,
                    published_at = published_at,
                    location     = location,
                    salary_text  = salary,
                    extra_meta   = extra)
                if job:
                    parsed.append(job)
            except Exception as exc:
                logger.debug("parse_json_jobs skipped one row for %s: %s", source.name, exc)
                continue

        logger.debug("parse_json_jobs done source=%s items=%d", source.name, len(parsed))
        return parsed
    except Exception as exc:
        logger.debug("parse_json_jobs failed for %s: %s", getattr(source, "name", "?"), exc)
        return list()


def urljoin_safe(base: str | None, url: str | None) -> str | None:
    """`urljoin` that tolerates None inputs."""
    try:
        from urllib.parse import urljoin
        if not url:
            return None
        return urljoin(base or "", url)
    except Exception as exc:
        logger.debug("urljoin_safe failed base=%r url=%r: %s", base, url, exc)
        return url


# ---------------------------------------------------------------------------
# Local test drive. Run as:  python -m scrapers.json_parsers
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    from types import SimpleNamespace

    def _make_source(**overrides: Any) -> SimpleNamespace:
        defaults: dict[str, Any] = {
            "name"                   : "local_test",
            "url"                    : "https://example.test",
            "company_name"           : "Example Corp",
            "source_group"           : "local",
            "category"               : "jobs",
            "remote_scope"           : "global",
            "adapter"                : "generic",
            "response_path"          : None,
            "field_map"              : None,
            "attribution_name"       : None,
            "attribution_url"        : None,
            "attribution_required"   : False,
            "policy_url"             : None,
            "policy_status"          : None,
            "usage_scope"            : None,
            "redistribution_allowed" : None,
        }
        defaults.update(overrides)
        return SimpleNamespace(**defaults)

    # --- 1. Algolia HN hiring comment test ---
    hn_source  = _make_source(name="hn_hiring", adapter="algolia_hn", company_name=None)
    hn_payload = {
        "hits" : [
            {
                "objectID"     : "90001",
                "author"       : "founder_dev",
                "parent_id"    : 89999,
                "created_at_i" : 1735689600,
                "_tags"        : ["comment"],
                "comment_text" : "<p>Acme AI | Backend Engineer | Remote (US)</p><p>Python &amp; async APIs.</p>",
            },
            {
                "objectID"     : "90002",
                "_tags"        : ["comment"],
                "comment_text" : "<p>Just a random comment without pipe separator</p>",
            },
        ]
    }
    hn_jobs = parse_json_jobs(hn_payload, hn_source)
    assert len(hn_jobs) == 1
    assert hn_jobs[0].company == "Acme AI"
    assert hn_jobs[0].title   == "Backend Engineer"

    # --- 2. Custom field_map test ---
    map_source  = _make_source(
        name          = "custom_mapped",
        response_path = "data.items",
        field_map     = {
            "id"           : "job_code",
            "title"        : "role_name",
            "company"      : "org",
            "url"          : "link",
            "description"  : "desc",
            "published_at" : "posted",
            "location"     : "city",
        })
    map_payload = {
        "data" : {
            "items" : [
                {
                    "job_code"  : "J-101",
                    "role_name" : "Data Platform Engineer",
                    "org"       : "Nusantara Tech",
                    "link"      : "https://example.test/jobs/101",
                    "desc"      : "Build ETL pipelines.",
                    "posted"    : "2026-12-01",
                    "city"      : "Jakarta",
                }
            ]
        }
    }
    map_jobs = parse_json_jobs(map_payload, map_source)
    assert len(map_jobs) == 1
    assert map_jobs[0].title   == "Data Platform Engineer"
    assert map_jobs[0].company == "Nusantara Tech"

    # --- 3. Adapter match/case test (greenhouse & himalayas) ---
    gh_source  = _make_source(name="gh_test", adapter="greenhouse", company_name="GreenCo")
    gh_payload = {
        "jobs" : [
            {
                "id"           : 55,
                "title"        : "Site Reliability Engineer",
                "absolute_url" : "https://boards.greenhouse.io/greenco/jobs/55",
                "content"      : "Keep clusters healthy.",
                "updated_at"   : "2026-11-20T10:00:00Z",
                "location"     : {"name": "Remote"},
                "departments"  : [{"name": "Infrastructure"}],
                "offices"      : [{"name": "Singapore"}],
            }
        ]
    }
    gh_jobs = parse_json_jobs(gh_payload, gh_source)
    assert len(gh_jobs) == 1
    assert gh_jobs[0].title   == "Site Reliability Engineer"
    assert gh_jobs[0].company == "GreenCo"

    him_source  = _make_source(name="him_test", adapter="himalayas", company_name=None)
    him_payload = {
        "jobs" : [
            {
                "guid"            : "jobs/senior-rust-dev",
                "title"           : "Senior Rust Engineer",
                "companyName"     : "Himalaya Labs",
                "applicationLink" : "https://himalayas.app/jobs/senior-rust-dev/apply",
                "description"     : "Systems programming.",
                "pubDate"         : 1735689600,
                "minSalary"       : 120000,
                "maxSalary"       : 160000,
                "currency"        : "USD",
            }
        ]
    }
    him_jobs = parse_json_jobs(him_payload, him_source)
    assert len(him_jobs) == 1
    assert him_jobs[0].url       == "https://himalayas.app/jobs/senior-rust-dev"
    assert him_jobs[0].apply_url == "https://himalayas.app/jobs/senior-rust-dev/apply"

    # --- 4. RemoteOK legal row filter & fallback case (_) ---
    rok_source  = _make_source(name="rok_test", adapter="remoteok")
    rok_payload = [
        {"legal": "RemoteOK legal notice"},
        {
            "position"    : "Fullstack Engineer",
            "company"     : "RemoteOK Co",
            "url"         : "https://remoteok.com/remote-jobs/1",
            "apply_url"   : "https://remoteok.com/remote-jobs/1/apply",
            "description" : "TypeScript & Python.",
            "epoch"       : 1735689600,
            "location"    : "Worldwide",
        },
    ]
    rok_jobs = parse_json_jobs(rok_payload, rok_source)
    assert len(rok_jobs) == 1
    assert rok_jobs[0].title == "Fullstack Engineer"

    logger.info("\n[OK] All json_parsers local test drive checks passed.")