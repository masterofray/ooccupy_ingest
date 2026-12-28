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
import re
from dataclasses import replace
from urllib.parse import urlsplit
from xml.etree import ElementTree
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
from ..utils.constants import is_retryable_status
from ..utils.http_retry import parse_retry_after


class ResponseShapeError(RuntimeError):
    """A provider returned HTTP success but not the documented feed shape."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AccessDeniedResponseError(RuntimeError):
    """A provider returned an access-denial HTML/body rather than a feed."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


_ADAPTER_ITEM_PATHS: dict[str, str | None] = {
    "remotive": "jobs", "himalayas": "jobs", "jobicy": "jobs",
    "arbeitnow": "data", "4dayweek": "data", "greenhouse": "jobs",
    "lever": None, "ashby": "jobs", "smartrecruiters": "content",
    "workable": None, "recruitee": "offers", "teamtailor": "data",
    "workday": "jobPostings", "adzuna": "results", "jooble": "jobs",
    "careerjet": "jobs", "findwork": "results", "themuse": "results",
    "reed": None, "jobspipe": "data", "jobtech": "hits.hits",
    "mycareersfuture": "results", "eures": "results", "authenticjobs": "listings",
    "remoteok": None, "workingnomads": None, "nyc_opendata": None,
}
_ACCESS_DENIAL_BODY = re.compile(
    r"(?i)(access denied|request blocked|invalid api key|missing api key|"
    r"authentication required|forbidden|cloudflare ray id|captcha required)"
)


def _validate_json_shape(payload: Any, source: SourceConfig) -> int:
    """Validate the expected collection container and return its row count.

    A legitimate empty feed is an empty list at the expected path. Missing
    containers, HTML/error objects, and non-object rows are schema failures.
    """
    path = source.response_path or _ADAPTER_ITEM_PATHS.get(source.adapter or "generic")
    rows: Any = _lookup(payload, path) if path else payload
    if rows is None:
        raise ResponseShapeError(
            f"{source.name} response is missing expected item container {path!r}"
        )
    if isinstance(rows, Mapping):
        # Some APIs return one record rather than a list. Accept only objects
        # that look like a job record, not arbitrary error/status envelopes.
        if not any(key in rows for key in ("title", "position", "name", "job_title")):
            raise ResponseShapeError(f"{source.name} response item container is not a job list")
        return 1
    if not isinstance(rows, list):
        raise ResponseShapeError(f"{source.name} response item container is not an array")
    if any(not isinstance(row, Mapping) for row in rows):
        raise ResponseShapeError(f"{source.name} response contains non-object job rows")
    return len(rows)


def _validate_rss_shape(
    content: bytes,
    source: SourceConfig,
    parsed_count: int,
    status_code: int,
    content_type: str | None = None,
) -> None:
    """Separate a valid empty feed from malformed XML or parser drift."""
    if not content.strip():
        if status_code == 204:
            return
        raise ResponseShapeError(f"{source.name} returned an empty response body", status_code)
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        # feedparser is deliberately tolerant of common publisher feed defects
        # (for example, a stray unescaped ampersand). parse_rss has already run
        # before this validator. If it recovered actual job entries, retain
        # those records and surface a warning rather than discarding the feed.
        # An empty parse still fails closed; malformed HTML/access pages cannot
        # become successful empty feeds through this path.
        if parsed_count > 0:
            logger.warning(
                "RSS parser recovered job entries from non-well-formed XML",
                extra={"source": source.name, "parsed_jobs": parsed_count, "http_status": status_code},
            )
            return
        line, column = getattr(exc, "position", (None, None))
        content_type_label = (content_type or "unknown")[:120]
        raise ResponseShapeError(
            f"{source.name} returned malformed RSS/Atom XML and no entries were recovered "
            f"(content_type={content_type_label}, bytes={len(content)}, line={line}, column={column})",
            status_code,
        ) from exc
    root_name = root.tag.rsplit("}", 1)[-1].casefold()
    if root_name not in {"rss", "feed", "rdf", "r:rdf"}:
        raise ResponseShapeError(f"{source.name} returned XML that is not an RSS/Atom feed", status_code)
    advertised_items = sum(
        1 for node in root.iter()
        if node.tag.rsplit("}", 1)[-1].casefold() in {"item", "entry"}
    )
    if advertised_items and parsed_count == 0:
        raise ResponseShapeError(
            f"{source.name} feed contains {advertised_items} entries but the parser extracted zero jobs; check feed schema/adapter",
            status_code,
        )


def _failure_details(
    source: SourceConfig,
    exc: Exception,
    *,
    permanent_cooldown_sec: int,
    transient_cooldown_sec: int,
    schema_cooldown_sec: int,
) -> tuple[str, str, int | None, int]:
    """Return (failure class, safe diagnostic, HTTP status, circuit cooldown)."""
    status = (
        exc.response.status_code if isinstance(exc, httpx.HTTPStatusError)
        else getattr(exc, "status_code", None)
    )
    if isinstance(exc, ResponseShapeError):
        return (
            "response_shape",
            f"Provider returned an unexpected response schema: {exc}. Check the source adapter/response_path; no empty-feed result was recorded.",
            status,
            schema_cooldown_sec,
        )
    if isinstance(exc, AccessDeniedResponseError):
        return (
            "access_denied",
            f"Provider returned an access-denial response: {redact_secrets(str(exc))}. No browser fallback or access-control bypass was attempted.",
            status,
            permanent_cooldown_sec,
        )
    if status in {400, 401, 403, 404, 410, 422}:
        if source.adapter == "jooble" and status == 403:
            diagnostic = (
                "Jooble rejected the API request (HTTP 403). Jooble documents 403 as an invalid or missing API key. "
                "Verify JOOBLE_API_URL contains an active key issued for the exact regional host used in the URL "
                "(Indonesia: id.jooble.org). The key value was not inspected or logged. No retry was attempted."
            )
        else:
            diagnostic = (
                f"Provider rejected the request permanently (HTTP {status}); check endpoint, credentials, "
                "account access, and provider policy. The request was not retried."
            )
        return "permanent_http", diagnostic, status, permanent_cooldown_sec
    if status is not None:
        retry_after = None
        if isinstance(exc, httpx.HTTPStatusError):
            retry_after = parse_retry_after(exc.response.headers.get("Retry-After"))
        if retry_after is not None:
            cooldown = min(604_800, max(transient_cooldown_sec, int(retry_after)))
        else:
            cooldown = transient_cooldown_sec if status in {408, 425, 429} or 500 <= status <= 599 else permanent_cooldown_sec
        return (
            "transient_http" if status in {408, 425, 429} or 500 <= status <= 599 else "http_error",
            f"Provider request failed with HTTP {status} after bounded retry policy.",
            status,
            cooldown,
        )
    if isinstance(exc, httpx.TransportError):
        return "transient_network", f"Transient network failure after bounded retries ({type(exc).__name__}).", None, transient_cooldown_sec
    # Do not serialize exception messages from arbitrary transports: some
    # providers put credentials in request paths or response bodies.
    return "source_error", f"Source failed ({type(exc).__name__}); see provider configuration and sanitized diagnostics.", None, schema_cooldown_sec


def _has_recent_key(job: RawJob, recent_keys: set[RecentKey]) -> bool:
    """Return True when (company, title) is already in the recent-keys set."""
    try:
        return bool(job.company) and (
               normalize_company(job.company or ""),
               normalize_title(job.title)) in recent_keys
    except Exception as exc:
        logger.debug("_has_recent_key failed: %s", exc)
        return False


def _safe_endpoint_label(url: str) -> str:
    """Return a credential-safe endpoint label containing only scheme and host."""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "unknown").casefold()
        scheme = (parsed.scheme or "https").casefold()
        return f"{scheme}://{host}/[path-redacted]"
    except Exception:
        return "[invalid-endpoint]"


def _is_transient_failover_error(exc: Exception) -> bool:
    """Return True only when trying a verified fallback endpoint is appropriate.

    Permanent errors (400/401/403/404/410/422, access denial, schema drift,
    and configuration errors) never trigger endpoint fallback.
    """
    if isinstance(exc, (ResponseShapeError, AccessDeniedResponseError, ValueError)):
        return False
    if isinstance(exc, httpx.HTTPStatusError):
        return is_retryable_status(exc.response.status_code)
    if isinstance(exc, httpx.TransportError):
        return True
    return False


def _build_candidate_sources(source: SourceConfig) -> list[SourceConfig]:
    """Build ordered [primary, *valid_fallbacks] candidates for a source.

    Jooble is strictly pinned to its configured country host and never gets
    fallback endpoints.
    """
    candidates = [source]
    if (source.adapter or "").strip().casefold() == "jooble":
        return candidates
    seen = {source.url.strip()}
    for entry in getattr(source, "fallback_endpoints", ()) or ():
        if not isinstance(entry, Mapping):
            continue
        cand_url = str(entry.get("url", "")).strip()
        if not cand_url or cand_url in seen:
            continue
        if not cand_url.startswith(("http://", "https://")):
            logger.warning(
                "Skipping invalid fallback endpoint URL (must be HTTP/HTTPS)",
                extra={"source": source.name},
            )
            continue
        parsed = urlsplit(cand_url)
        if not parsed.hostname or parsed.username or parsed.password:
            logger.warning(
                "Skipping invalid fallback endpoint URL (missing host or contains user-info)",
                extra={"source": source.name},
            )
            continue
        cand_type = str(entry.get("type", source.type)).strip().casefold()
        if cand_type not in {"rss", "json"}:
            logger.warning(
                "Skipping fallback endpoint with unsupported type",
                extra={"source": source.name, "endpoint": _safe_endpoint_label(cand_url)},
            )
            continue
        cand_method = str(entry.get("method", "GET" if cand_type == "rss" else source.method)).strip().upper()
        if cand_method not in {"GET", "POST"}:
            logger.warning(
                "Skipping fallback endpoint with unsupported method",
                extra={"source": source.name, "endpoint": _safe_endpoint_label(cand_url)},
            )
            continue
        seen.add(cand_url)
        candidates.append(
            replace(
                source,
                url=cand_url,
                type=cand_type,  # type: ignore[arg-type]
                method=cand_method,  # type: ignore[arg-type]
                adapter=str(entry["adapter"]) if entry.get("adapter") else (None if cand_type == "rss" else source.adapter),
                response_path=str(entry["response_path"]) if "response_path" in entry else (None if cand_type == "rss" else source.response_path),
                pagination=dict(entry["pagination"]) if isinstance(entry.get("pagination"), Mapping) else ({"mode": "none"} if cand_type == "rss" else source.pagination),
                params=dict(entry["params"]) if isinstance(entry.get("params"), Mapping) else ({} if cand_type == "rss" else source.params),
                body=dict(entry["body"]) if isinstance(entry.get("body"), Mapping) else ({} if cand_type == "rss" else source.body),
                headers=dict(entry["headers"]) if isinstance(entry.get("headers"), Mapping) else source.headers,
                profile_query={} if cand_type == "rss" else source.profile_query,
            )
        )
    return candidates


class RssJsonScraper(BaseScraper):
    """Official API/RSS collection with validators, source-specific polling and pagination."""

    def __init__(
        self,
        http: AsyncHttpClient,
        *,
        permanent_cooldown_sec: int = 21_600,
        transient_cooldown_sec: int = 1_800,
        schema_cooldown_sec: int = 21_600,
    ) -> None:
        self.http        = http
        self.last_metrics: list[dict[str, Any]] = list()
        self._last_attempts: dict[str, list[dict[str, Any]]] = dict()
        self.permanent_cooldown_sec = max(60, int(permanent_cooldown_sec))
        self.transient_cooldown_sec = max(0, int(transient_cooldown_sec))
        self.schema_cooldown_sec = max(60, int(schema_cooldown_sec))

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

        candidates = _build_candidate_sources(source)
        attempted_endpoints: list[dict[str, Any]] = []
        self._last_attempts[source.name] = attempted_endpoints
        last_exc: Exception | None = None

        for idx, candidate in enumerate(candidates):
            label = _safe_endpoint_label(candidate.url)
            try:
                jobs = await self._scrape_endpoint(
                    candidate,
                    recent_keys=recent_keys,
                    source_state=source_state if idx == 0 else None,
                    search_terms=search_terms,
                )
                attempted_endpoints.append({
                    "endpoint": label,
                    "status": "success" if jobs else "empty",
                    "item_count": len(jobs),
                })
                if self.last_metrics and self.last_metrics[-1].get("source") == source.name:
                    self.last_metrics[-1]["endpoint_used"] = label
                    self.last_metrics[-1]["fallback_used"] = idx > 0
                    self.last_metrics[-1]["attempted_endpoints"] = list(attempted_endpoints)
                return jobs
            except Exception as exc:
                last_exc = exc
                failure_class, safe_diagnostic, http_status, _ = _failure_details(
                    candidate,
                    exc,
                    permanent_cooldown_sec=self.permanent_cooldown_sec,
                    transient_cooldown_sec=self.transient_cooldown_sec,
                    schema_cooldown_sec=self.schema_cooldown_sec,
                )
                attempted_endpoints.append({
                    "endpoint": label,
                    "status": "failure",
                    "failure_class": failure_class,
                    "http_status": http_status,
                    "error": safe_diagnostic,
                })
                has_next = idx + 1 < len(candidates)
                if has_next and _is_transient_failover_error(exc):
                    next_label = _safe_endpoint_label(candidates[idx + 1].url)
                    logger.warning(
                        "Primary endpoint failed transiently; trying verified fallback endpoint",
                        extra={
                            "source": source.name,
                            "endpoint": label,
                            "next_endpoint": next_label,
                            "failure_class": failure_class,
                            "http_status": http_status,
                        },
                    )
                    continue
                raise

        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"No valid endpoint candidate available for source {source.name}")

    async def _scrape_endpoint(
        self,
        source: SourceConfig,
        recent_keys: set[RecentKey] | None = None,
        source_state: Mapping[str, Any] | None = None,
        search_terms: Iterable[str] = (),
    ) -> list[RawJob]:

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
        not_modified = False
        response_item_count = 0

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
                    retry_min_interval_sec=source.rate_limit_sec,
                )
                pages_fetched += 1
                http_status = response.status_code

                if response.status_code == 304:
                    logger.debug("scrape 304 not-modified source=%s", source.name)
                    not_modified = True
                    break
                if query_index == 0 and page_number == 0:
                    etag = response.headers.get("ETag") or etag
                    last_modified = response.headers.get("Last-Modified") or last_modified

                try:
                    if source.type == "rss":
                        if response.status_code == 204:
                            page_jobs = []
                            response_payload = None
                            jobs.extend(page_jobs)
                            break
                        prefix = response.content.lstrip()
                        if prefix.startswith(b"\xef\xbb\xbf"):
                            prefix = prefix[3:].lstrip()
                        stripped = prefix[:500].lower()
                        if stripped and not stripped.startswith((b"<?xml", b"<rss", b"<feed", b"<rdf:rdf")):
                            sample = stripped.decode("utf-8", errors="ignore")
                            if _ACCESS_DENIAL_BODY.search(sample):
                                raise AccessDeniedResponseError("provider returned an access-denial page instead of RSS", response.status_code)
                            raise ResponseShapeError(
                                f"{source.name} returned non-RSS content instead of XML feed "
                                f"(content_type={response.headers.get('Content-Type', 'unknown')[:120]}, "
                                f"bytes={len(response.content)})",
                                response.status_code,
                            )
                        page_jobs = parse_rss(response.content, source)
                        _validate_rss_shape(
                            response.content, source, len(page_jobs), response.status_code,
                            response.headers.get("Content-Type"),
                        )
                        response_payload: Any = None
                    else:
                        if response.status_code == 204:
                            response_item_count = 0
                            page_jobs = []
                            response_payload = None
                            jobs.extend(page_jobs)
                            break
                        content_type = response.headers.get("Content-Type", "").casefold()
                        body_prefix = response.content.lstrip()[:5_000].decode("utf-8", errors="ignore")
                        looks_like_html = (
                            "text/html" in content_type
                            or body_prefix[:200].casefold().startswith(("<!doctype html", "<html"))
                        )
                        if looks_like_html:
                            if _ACCESS_DENIAL_BODY.search(body_prefix):
                                raise AccessDeniedResponseError(
                                    "provider returned an access-denial page instead of JSON",
                                    response.status_code,
                                )
                            raise ResponseShapeError(
                                f"{source.name} returned HTML instead of its documented JSON payload",
                                response.status_code,
                            )
                        try:
                            response_payload = response.json()
                        except (ValueError, UnicodeDecodeError) as exc:
                            raise ResponseShapeError(f"{source.name} returned invalid JSON", response.status_code) from exc
                        try:
                            response_item_count = _validate_json_shape(response_payload, source)
                        except ResponseShapeError as exc:
                            raise ResponseShapeError(str(exc), response.status_code) from exc
                        page_jobs = parse_json_jobs(response_payload, source)
                        if response_item_count and not page_jobs:
                            raise ResponseShapeError(
                                f"{source.name} returned {response_item_count} item(s), but the adapter parsed zero jobs",
                                response.status_code,
                            )
                    jobs.extend(page_jobs)
                except Exception:
                    raise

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
                "status": "success" if jobs else ("success" if not_modified else "empty"),
                "item_count": len(jobs),
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "http_status": http_status,
                "response_item_count": response_item_count,
                "not_modified": not_modified,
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
        self._last_attempts = dict()
        states = source_states or dict()
        search_terms = tuple(search_terms)
        results = await asyncio.gather(
                              *(self.scrape(source, recent_keys, states.get(source.name), search_terms) for source in enabled),
                              return_exceptions = True)
        jobs: list[RawJob]          = list()
        errors: list[dict[str, str]] = list()

        for source, result in zip(enabled, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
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

                failure_class, safe_diagnostic, http_status, cooldown = _failure_details(
                    source,
                    result,
                    permanent_cooldown_sec=self.permanent_cooldown_sec,
                    transient_cooldown_sec=self.transient_cooldown_sec,
                    schema_cooldown_sec=self.schema_cooldown_sec,
                )
                # Prefer the classified diagnostic; only retain the exception
                # excerpt for unexpected errors after redaction.
                if failure_class == "source_error":
                    safe_diagnostic = error
                logger.error(
                    "Source failed; other feeds continue",
                    extra={"source": source.name, "failure_class": failure_class, "http_status": http_status, "error": safe_diagnostic},
                )
                errors.append({"source": source.name, "error": safe_diagnostic})
                try:
                    self.last_metrics.append({
                        "source"       : source.name,
                        "status"       : "failure",
                        "item_count"   : 0,
                        "error"        : safe_diagnostic,
                        "failure_class": failure_class,
                        "http_status"  : http_status,
                        "circuit_cooldown_sec": cooldown,
                        "latency_ms"   : None,
                        "request_count": self.http.request_count(source.name),
                        "pages_fetched": 0,
                        "endpoint_used": None,
                        "fallback_used": len(self._last_attempts.get(source.name, [])) > 1,
                        "attempted_endpoints": list(self._last_attempts.get(source.name, [])),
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