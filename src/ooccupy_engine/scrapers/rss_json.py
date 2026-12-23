#!/usr/bin/env python3

from __future__ import annotations
"""
Main RSS/JSON scraper:
orchestrates fetching, parsing,
pagination and metrics. The heavy
lifting lives in private 
submodules (parse_helpers, metadata,
json_parsers, rss_parsers, auth).
All public names remain importable from
this module for backward compatibility:
from scrapers.rss_json import  (
parse_json_jobs, parse_rss, RssJsonScraper)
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
__modified__   = "2026-12-01"

import os
import time
import httpx
import asyncio
from typing          import Any
from collections.abc import Iterable, Mapping
from ..core          import RawJob
from .base           import BaseScraper, RecentKey
from ..configs       import logger, SourceConfig
from ..utils         import (AsyncHttpClient,
                             normalize_company,
                             normalize_title,
                             redact_secrets)

from .parse_helpers import (_string, 
                            _iso_date,
                            _lookup,
                            _rows,
                            _display,
                            _salary_text)  # noqa: F401
from .metadata      import (_source_metadata, 
                            _source_attribution_meta, 
                            _record)  # noqa: F401
from .json_parsers  import (parse_json_jobs, 
                            _parse_hn_jobs, 
                            _parse_with_field_map)  # noqa: F401
from .rss_parsers   import (parse_rss, 
                            _rss_published, 
                            _extract_company_from_title)  # noqa: F401
from .auth          import _auth_for_source  # noqa: F401


def _has_recent_key(job: RawJob, recent_keys: set[RecentKey]) -> bool:
    """Return True when (company, title) is already in the recent-keys set."""
    try:
        return bool(job.company) and (
               normalize_company(job.company or ""),
               normalize_title(job.title)) in recent_keys
    except Exception as exc:
        logger.debug("_has_recent_key failed: %s", exc)
        return False


class RssJsonScraper(BaseScraper):
    """Official API/RSS collection with validators, source-specific polling and pagination."""

    def __init__(self, http: AsyncHttpClient) -> None:
        self.http        = http
        self.last_metrics: list[dict[str, Any]] = list()

    async def scrape(
        self,
        source: SourceConfig,
        recent_keys: set[RecentKey] | None = None,
        source_state: Mapping[str, Any] | None = None,
        search_terms: Iterable[str] = (),
    ) -> list[RawJob]:
        if source.type not in {"rss", "json"}:
            raise ValueError(f"{source.name} is not an RSS/JSON source")
        if not source.request_ready:
            raise RuntimeError(f"Source {source.name} is disabled by config, credentials, or policy gate")

        logger.debug("scrape start source=%s type=%s", source.name, source.type)
        started = time.perf_counter()
        request_count_start = self.http.request_count(source.name)
        state = source_state or dict()
        headers, auth, base_params = _auth_for_source(source)

        if state.get("last_etag"):
            headers["If-None-Match"] = str(state["last_etag"])
        if state.get("last_modified"):
            headers["If-Modified-Since"] = str(state["last_modified"])

        pagination = source.pagination or dict()
        mode = str(pagination.get("mode", "none"))
        max_pages = max(1, min(20, int(pagination.get("max_pages", 1))))
        page_param = str(pagination.get("page_param", "page"))
        cursor_param = str(pagination.get("cursor_param", "cursor"))
        next_cursor_path = str(pagination.get("next_cursor_path", "nextCursor"))
        page_size_param = pagination.get("page_size_param")

        params = dict(base_params)
        if page_size_param and pagination.get("page_size") is not None:
            params[str(page_size_param)] = pagination["page_size"]

        profile_query = source.profile_query if isinstance(source.profile_query, Mapping) else dict()
        query_target = str(profile_query.get("target", "params"))
        query_param = str(profile_query.get("param", ""))
        max_queries = max(1, min(10, int(profile_query.get("max_queries", 1))))
        clean_search_terms = [
            " ".join(str(term).split())
            for term in search_terms
            if isinstance(term, str) and " ".join(str(term).split())
        ][:max_queries]
        if profile_query and query_param and query_target in {"params", "body"} and clean_search_terms:
            if bool(profile_query.get("combine_terms", False)):
                delimiter = str(profile_query.get("delimiter", ","))
                combined = delimiter.join(clean_search_terms)
                query_values: list[str | None] = [combined]
            else:
                query_values = clean_search_terms
        else:
            query_values = [None]

        jobs: list[RawJob] = []
        etag = str(state.get("last_etag")) if state.get("last_etag") else None
        last_modified = str(state.get("last_modified")) if state.get("last_modified") else None
        http_status: int | None = None
        pages_fetched = 0

        for query_index, query_value in enumerate(query_values):
            request_params_base = dict(params)
            request_body_base = dict(source.body)
            if query_value is not None:
                prefix = str(profile_query.get("prefix", ""))
                suffix = str(profile_query.get("suffix", ""))
                shaped_query = f"{prefix}{query_value}{suffix}"
                if query_target == "params":
                    request_params_base[query_param] = shaped_query
                else:
                    request_body_base[query_param] = shaped_query

            cursor: str | None = None
            if mode == "cursor" and bool(pagination.get("resume_cursor", False)) and len(query_values) == 1:
                cursor = _string(state.get("last_next_cursor"))

            for page_number in range(max_pages):
                request_params = dict(request_params_base)
                request_body = dict(request_body_base)
                pagination_target = str(pagination.get("target", "body" if source.method == "POST" else "params"))
                page_values: dict[str, Any] = {}
                if mode == "page":
                    page_values[page_param] = int(pagination.get("start_page", 1)) + page_number
                elif mode == "offset":
                    page_values[str(pagination.get("offset_param", "offset"))] = (
                        int(pagination.get("start_offset", 0))
                        + page_number * int(pagination.get("page_size", 50))
                    )
                elif mode == "cursor" and cursor:
                    page_values[cursor_param] = cursor
                if pagination_target == "body":
                    request_body.update(page_values)
                else:
                    request_params.update(page_values)

                if source.rate_limit_sec and pages_fetched:
                    await asyncio.sleep(source.rate_limit_sec)

                request_headers = dict(headers)
                # ETags apply to the exact query. Do not reuse one cached validator
                # across multiple profile terms or subsequent pages.
                if query_index > 0 or page_number > 0:
                    request_headers.pop("If-None-Match", None)
                    request_headers.pop("If-Modified-Since", None)

                response = await self.http.request(
                    source.method,
                    source.url,
                    params=request_params,
                    json_body=request_body if source.method == "POST" else None,
                    headers=request_headers,
                    auth=auth,
                    allow_not_modified=True,
                    request_tag=source.name,
                )
                pages_fetched += 1
                http_status = response.status_code

                if response.status_code == 304:
                    logger.debug("scrape 304 not-modified source=%s", source.name)
                    break
                if query_index == 0 and page_number == 0:
                    etag = response.headers.get("ETag") or etag
                    last_modified = response.headers.get("Last-Modified") or last_modified

                try:
                    if source.type == "rss":
                        page_jobs = parse_rss(response.content, source)
                        response_payload: Any = None
                    else:
                        response_payload = response.json()
                        page_jobs = parse_json_jobs(response_payload, source)
                    jobs.extend(page_jobs)
                except Exception as exc:
                    logger.debug("scrape page %d parse failed source=%s: %s", page_number, source.name, exc)
                    page_jobs = []
                    response_payload = None

                try:
                    if mode == "cursor":
                        next_value = _lookup(response_payload, next_cursor_path)
                        cursor = _string(next_value)
                        if not cursor:
                            break
                    elif mode in {"page", "offset"}:
                        if not page_jobs:
                            break
                        if bool(pagination.get("stop_on_short_page", True)) and len(page_jobs) < int(pagination.get("page_size", len(page_jobs) or 1)):
                            break
                    else:
                        break
                except Exception as exc:
                    logger.debug("scrape pagination failed source=%s: %s", source.name, exc)
                    break

        if recent_keys:
            try:
                jobs = [job for job in jobs if not _has_recent_key(job, recent_keys)]
            except Exception as exc:
                logger.debug("scrape recent_keys filter failed source=%s: %s", source.name, exc)

        try:
            metric = {
                "source": source.name,
                "status": "success" if jobs else "empty",
                "item_count": len(jobs),
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "http_status": http_status,
                "etag": etag,
                "last_modified": last_modified,
                "pages_fetched": pages_fetched,
                "query_count": len(query_values),
                "query_terms": clean_search_terms if len(query_values) > 1 else (clean_search_terms if query_values[0] else []),
                "request_count": self.http.request_count(source.name) - request_count_start,
            }
            self.last_metrics.append(metric)
        except Exception as exc:
            logger.debug("scrape metric recording failed source=%s: %s", source.name, exc)

        logger.info(
            "Official source fetched",
            extra={"source": source.name, "count": len(jobs), "pages": pages_fetched, "status": http_status},
        )
        return jobs

    async def scrape_many(
        self,
        sources: Iterable[SourceConfig],
        recent_keys: set[RecentKey] | None = None,
        source_states: Mapping[str, Mapping[str, Any]] | None = None,
        search_terms: Iterable[str] = (),
    ) -> tuple[list[RawJob], list[dict[str, str]]]:
        logger.debug("scrape_many start")
        try:
            enabled = [
                source for source in sources
                if source.enabled and source.request_ready and source.type in {"rss", "json"}
            ]
        except Exception as exc:
            logger.debug("scrape_many source enumeration failed: %s", exc)
            return list(), list()

        self.last_metrics = list()
        states = source_states or dict()
        search_terms = tuple(search_terms)
        results = await asyncio.gather(
                              *(self.scrape(source, recent_keys, states.get(source.name), search_terms) for source in enabled),
                              return_exceptions = True)
        jobs: list[RawJob]          = list()
        errors: list[dict[str, str]] = list()

        for source, result in zip(enabled, results, strict=True):
            if isinstance(result, BaseException):
                error_text = str(result)
                # A few APIs (notably Jooble) place credentials in the endpoint path.
                # Remove the active endpoint and all configured secrets before logging.
                try:
                    secrets = [source.url]
                    for env_name in (source.url_env, source.requires_env, source.auth.get("env"), *source.requires_env_all):
                        if isinstance(env_name, str):
                            secret = os.getenv(env_name)
                            if secret:
                                secrets.append(secret)
                    for secret in secrets:
                        if secret:
                            error_text = error_text.replace(secret, "[REDACTED_SOURCE_SECRET]")
                    error = redact_secrets(error_text)
                except Exception as exc:
                    logger.debug("scrape_many redaction failed source=%s: %s", source.name, exc)
                    error = "[REDACTED_SOURCE_SECRET]"

                logger.error("Source failed; other feeds continue", extra = {"source": source.name, "error": error})
                errors.append({"source": source.name, "error": error})
                try:
                    self.last_metrics.append({
                        "source"       : source.name,
                        "status"       : "failure",
                        "item_count"   : 0,
                        "error"        : error,
                        "request_count": self.http.request_count(source.name),
                        "pages_fetched": 0,
                    })
                except Exception as exc:
                    logger.debug("scrape_many failure-metric recording failed source=%s: %s", source.name, exc)
            else:
                jobs.extend(result)

        logger.debug("scrape_many done jobs=%d errors=%d", len(jobs), len(errors))
        return jobs, errors


# ---------------------------------------------------------------------------
# Internal smoke tests. Run as:  python -m scrapers.rss_json
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    from types import SimpleNamespace

    # --- Helpers smoke tests ---
    assert _string("  hello  ")            == "hello"
    assert _string(42)                     == "42"
    assert _string(None)                   is None
    assert _string(True)                   is None  # bools are excluded on purpose
    assert _iso_date(1700000000)           is not None
    assert _lookup({"a": {"b": 1}}, "a.b") == 1
    assert _lookup({"a": [1, 2]}, "a.1")   == 2
    assert _lookup({"a": 1}, "x.y")        is None
    assert _rows([{"a": 1}, {"b": 2}])     == [{"a": 1}, {"b": 2}]
    assert _rows({"title": "x"})           == [{"title": "x"}]
    assert _display({"name": "X"})         == "X"
    assert _salary_text({"minSalary": 1, "maxSalary": 2, "currency": "USD"}) == "USD 1 - 2"

    # --- Source metadata test ---
    fake_source = SimpleNamespace(
        name                   = "test_source",
        source_group           = "test_group",
        category               = "jobs",
        remote_scope           = "global",
        attribution_name       = "Test Inc",
        attribution_url        = "https://test.example",
        attribution_required   = True,
        policy_url             = "https://test.example/policy",
        policy_status          = "ok",
        usage_scope            = "public",
        redistribution_allowed = False,
    )
    meta = _source_metadata(fake_source)
    assert meta["source_id"]                              == "test_source"
    assert meta["attribution"]["name"]                    == "Test Inc"
    assert meta["usage_policy"]["redistribution_allowed"] is False

    # --- RSS parser test with a tiny feed ---
    tiny_rss = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Test Feed</title>
<item>
  <title>Senior Dev at Acme</title>
  <link>https://acme.example/jobs/1</link>
  <description>Build things.</description>
  <pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate>
</item>
</channel></rss>"""

    rss_source = SimpleNamespace(
        name                   = "test_rss",
        url                    = "https://acme.example",
        company_name           = "Acme",
        source_group           = "test",
        category               = "jobs",
        remote_scope           = "global",
        attribution_name       = None,
        attribution_url        = None,
        attribution_required   = False,
        policy_url             = None,
        policy_status          = None,
        usage_scope            = None,
        redistribution_allowed = None,
    )
    jobs = parse_rss(tiny_rss, rss_source)
    assert len(jobs) == 1, f"expected 1 job, got {len(jobs)}"
    assert jobs[0].title        == "Senior Dev at Acme"
    assert jobs[0].company      == "Acme"
    assert jobs[0].published_at is not None

    # --- _has_recent_key sanity check (empty set -> False) ---
    assert _has_recent_key(jobs[0], set()) is False

    logger.info("\n[OK] All rss_json internal tests passed.")