#!/usr/bin/env python3

from __future__ import annotations
"""Source metadata and RawJob record builder shared by all parsers."""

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
from collections.abc import Mapping
from urllib.parse    import urljoin
from ..core          import RawJob
from ..utils         import clean_html
from ..configs       import logger, SourceConfig
from .parse_helpers  import _string, _iso_date, _display


def _source_metadata(source: SourceConfig) -> dict[str, Any]:
    """Build structured metadata describing where a job came from."""
    try:
        return {
            "source_id"       : source.name,
            "source_group"    : source.source_group,
            "source_category" : source.category,
            "remote_scope"    : source.remote_scope,
            "attribution"     : {
                "name"     : source.attribution_name or source.name,
                "url"      : source.attribution_url,
                "required" : source.attribution_required,
            },
            "usage_policy"    : {
                "policy_url"             : source.policy_url,
                "policy_status"          : source.policy_status,
                "usage_scope"            : source.usage_scope,
                "redistribution_allowed" : source.redistribution_allowed,
            },
        }
    except Exception as exc:
        logger.debug("_source_metadata failed for %s: %s", getattr(source, "name", "?"), exc)
        return {"source_id": getattr(source, "name", None), "error": "metadata_unavailable"}


def _source_attribution_meta(source: SourceConfig) -> dict[str, Any]:
    """Backward-compatible alias used by the RSS parser."""
    try:
        return _source_metadata(source)
    except Exception as exc:
        logger.debug("_source_attribution_meta failed: %s", exc)
        return {}


def _record(
    *,
    raw          : Mapping[str, Any],
    source       : SourceConfig,
    title        : Any,
    company      : Any,
    url          : Any,
    description  : Any,
    published_at : Any,
    location     : Any = None,
    salary_text  : Any = None,
    apply_url    : Any = None,
    extra_meta   : Mapping[str, Any] | None = None,
) -> RawJob | None:
    """Build a RawJob from a raw payload row; returns None if required fields are missing."""
    try:
        title_text = _string(title)
        url_text   = _string(url)
        if not title_text or not url_text:
            return None

        company_text       = _display(company) or source.company_name
        description_text   = clean_html(_string(description)) or None
        resolved_url       = urljoin(source.url, url_text)
        resolved_apply_url = urljoin(source.url, _string(apply_url)) if _string(apply_url) else None
        meta               = {
            str(key): value for key, value in raw.items()
            if key not in {"description", "jobDescription", "content", "html", "body", "descriptionHtml"}
        }
        meta["ooccupy_source"]      = _source_metadata(source)
        meta["source_payload_keys"] = sorted(str(key) for key in raw.keys())
        if resolved_apply_url:
            meta["apply_url"] = resolved_apply_url
        if extra_meta:
            meta.update(dict(extra_meta))

        # Preserve geographic eligibility and time-zone constraints as structured facts.
        candidate_locations = raw.get("locationRestrictions") or raw.get("candidate_locations") or raw.get("candidateCountries")
        timezones           = raw.get("timezoneRestrictions") or raw.get("timezone_restrictions") or raw.get("timezones")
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
            title        = title_text,
            company      = company_text,
            url          = resolved_url,
            apply_url    = resolved_apply_url,
            description  = description_text,
            source       = source.name,
            published_at = _iso_date(published_at),
            location     = _display(location),
            salary_text  = _string(salary_text),
            raw_meta     = meta)
    except Exception as exc:
        logger.debug("_record failed for source=%s: %s", getattr(source, "name", "?"), exc)
        return None


# ---------------------------------------------------------
# Local test drive. Run as:  python -m scrapers.metadata
# ---------------------------------------------------------
if __name__ == "__main__":
    from types import SimpleNamespace

    sample_source = SimpleNamespace(
        name                   = "sample_board",
        url                    = "https://jobs.example.test",
        company_name           = "Sample Co",
        source_group           = "boards",
        category               = "engineering",
        remote_scope           = "global",
        attribution_name       = "Sample Board",
        attribution_url        = "https://jobs.example.test/about",
        attribution_required   = True,
        policy_url             = "https://jobs.example.test/terms",
        policy_status          = "approved",
        usage_scope            = "public_api",
        redistribution_allowed = True)

    # --- 1. Metadata & alias check ---
    meta_info = _source_metadata(sample_source)
    assert meta_info["source_id"] == "sample_board"
    assert meta_info["attribution"]["name"] == "Sample Board"
    assert meta_info["usage_policy"]["redistribution_allowed"]  is True
    assert _source_attribution_meta(sample_source) == meta_info

    # --- 2. Record creation & relative URL resolution ---
    raw_row = {
        "id"                   : "job-42",
        "title"                : "Platform Engineer",
        "description"          : "<p>Build <b>resilient</b> systems.</p>",
        "locationRestrictions" : ["ID", "SG"],
        "timezoneRestrictions" : ["UTC+7", "UTC+8"],
        "employmentType"       : "full-time",
        "seniority"            : "senior",
        "isRemote"             : True,
    }
    job = _record(
        raw          = raw_row,
        source       = sample_source,
        title        = "Platform Engineer",
        company      = None,
        url          = "/roles/42",
        description  = raw_row["description"],
        published_at = 1735689600,
        location     = {"name": "Remote"},
        salary_text  = "USD 90k - 120k",
        apply_url    = "/roles/42/apply",
        extra_meta   = {"ats": "custom"})
    assert job is not None
    assert job.title           == "Platform Engineer"
    assert job.company         == "Sample Co"
    assert job.url             == "https://jobs.example.test/roles/42"
    assert job.apply_url       == "https://jobs.example.test/roles/42/apply"
    assert job.source          == "sample_board"
    assert job.raw_meta["ats"] == "custom"
    assert job.raw_meta["candidate_locations"] == ["ID", "SG"]
    assert "description" not in job.raw_meta

    # --- 3. Missing required title/url returns None ---
    assert _record(
        raw          = {"id": "empty"},
        source       = sample_source,
        title        = "",
        company      = "Sample Co",
        url          = "/roles/empty",
        description  = None,
        published_at = None,
    ) is None
    logger.info("\n[OK] All metadata local test drive checks passed.")
