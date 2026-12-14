#!/usr/bin/env python3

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
__modified__   = "2026-12-14"

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from ooccupy_engine.configs import SourceConfig
from ooccupy_engine.pipeline import select_pollable_sources
from ooccupy_engine.scrapers import RssJsonScraper
from ooccupy_engine.utils import AsyncHttpClient


def _source(name: str, *, poll: int = 3600, quota: int | None = 10) -> SourceConfig:
    return SourceConfig(
        name=name,
        type="json",
        url=f"https://api.example.test/{name}",
        enabled=True,
        adapter="generic",
        response_path="jobs",
        pagination={"mode": "none"},
        poll_interval_sec=poll,
        max_requests_per_day=quota,
        policy_status="verified",
    )


def test_source_scheduler_honors_circuit_poll_interval_and_daily_quota() -> None:
    now = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    sources = [_source("ready"), _source("circuit"), _source("recent"), _source("quota")]
    health: dict[str, dict[str, Any]] = {
        "circuit": {"circuit_open_until": (now + timedelta(minutes=5)).isoformat()},
        "recent": {"last_attempt_at": (now - timedelta(minutes=10)).isoformat()},
        "quota": {"requests_day": now.date().isoformat(), "requests_today": 10},
    }

    active, skipped = select_pollable_sources(sources, health, now=now)

    assert [source.name for source in active] == ["ready"]
    assert skipped == {
        "circuit": ["circuit"],
        "poll_interval": ["recent"],
        "daily_quota": ["quota"],
    }


def test_source_scheduler_reserves_capacity_for_all_configured_pages() -> None:
    now = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    paginated = SourceConfig(
        name="five-page-feed", type="json", url="https://api.example.test/jobs",
        enabled=True, adapter="generic", policy_status="verified",
        pagination={"mode": "cursor", "max_pages": 5}, max_requests_per_day=5,
    )
    almost_exhausted = {
        "five-page-feed": {"requests_day": now.date().isoformat(), "requests_today": 1},
    }
    active, skipped = select_pollable_sources([paginated], almost_exhausted, now=now)
    assert active == []
    assert skipped["daily_quota"] == ["five-page-feed"]

    available = {
        "five-page-feed": {"requests_day": now.date().isoformat(), "requests_today": 0},
    }
    active, skipped = select_pollable_sources([paginated], available, now=now)
    assert [item.name for item in active] == ["five-page-feed"]
    assert skipped["daily_quota"] == []


@pytest.mark.asyncio
async def test_scrape_many_uses_persisted_conditional_request_state() -> None:
    observed_headers: list[tuple[str | None, str | None]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        observed_headers.append((request.headers.get("If-None-Match"), request.headers.get("If-Modified-Since")))
        return httpx.Response(304, headers={"ETag": '"etag-v2"'})

    source = SourceConfig(
        name="conditional-test", type="json", url="https://api.example.test/jobs",
        enabled=True, adapter="generic", policy_status="verified",
    )
    state = {
        "conditional-test": {
            "last_etag": '"etag-v1"',
            "last_modified": "Sat, 21 Nov 2026 12:00:00 GMT",
        }
    }
    async with AsyncHttpClient(transport=httpx.MockTransport(handler), retries=0) as http:
        scraper = RssJsonScraper(http)
        jobs, errors = await scraper.scrape_many([source], source_states=state)

    assert jobs == []
    assert errors == []
    assert observed_headers == [('"etag-v1"', "Sat, 21 Nov 2026 12:00:00 GMT")]
    assert scraper.last_metrics[0]["http_status"] == 304


def test_source_scheduler_does_not_apply_yesterday_quota_or_future_poll_window() -> None:
    now = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    source = _source("daily")
    health = {
        "daily": {
            "requests_day": "2026-11-21",
            "requests_today": 100,
            "last_attempt_at": (now - timedelta(hours=2)).isoformat(),
        }
    }

    active, skipped = select_pollable_sources([source], health, now=now)

    assert [item.name for item in active] == ["daily"]
    assert all(not names for names in skipped.values())


@pytest.mark.asyncio
async def test_cursor_pagination_and_source_request_telemetry() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.params.get("cursor") == "cursor-2":
            return httpx.Response(200, json={"jobs": [{
                "title": "Analytics Engineer", "company": "Acme", "url": "https://jobs.test/2",
                "description": "SQL and dbt",
            }]})
        return httpx.Response(200, json={
            "jobs": [{
                "title": "Data Scientist", "company": "Acme", "url": "https://jobs.test/1",
                "description": "Python and statistics",
            }],
            "nextCursor": "cursor-2",
        })

    source = SourceConfig(
        name="cursor-test",
        type="json",
        url="https://api.example.test/jobs",
        enabled=True,
        adapter="generic",
        response_path="jobs",
        params={"limit": 1},
        pagination={
            "mode": "cursor", "cursor_param": "cursor", "next_cursor_path": "nextCursor",
            "max_pages": 3, "resume_cursor": False,
        },
        policy_status="verified",
    )
    async with AsyncHttpClient(transport=httpx.MockTransport(handler), retries=0) as http:
        scraper = RssJsonScraper(http)
        jobs = await scraper.scrape(source)
        assert http.request_count("cursor-test") == 2

    assert [job.title for job in jobs] == ["Data Scientist", "Analytics Engineer"]
    assert requests[0].url.params.get("cursor") is None
    assert requests[1].url.params.get("cursor") == "cursor-2"
    assert scraper.last_metrics[0]["pages_fetched"] == 2
    assert scraper.last_metrics[0]["request_count"] == 2


@pytest.mark.asyncio
async def test_cursor_pagination_can_resume_from_persisted_source_state() -> None:
    seen_params: list[str | None] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_params.append(request.url.params.get("cursor"))
        return httpx.Response(200, json={"jobs": [], "nextCursor": None})

    source = SourceConfig(
        name="resume-test", type="json", url="https://api.example.test/jobs", enabled=True,
        adapter="generic", response_path="jobs", policy_status="verified",
        pagination={
            "mode": "cursor", "cursor_param": "cursor", "next_cursor_path": "nextCursor",
            "max_pages": 2, "resume_cursor": True,
        },
    )
    async with AsyncHttpClient(transport=httpx.MockTransport(handler), retries=0) as http:
        scraper = RssJsonScraper(http)
        await scraper.scrape(source, source_state={"last_next_cursor": "resume-from-here"})

    assert seen_params == ["resume-from-here"]


def test_api_or_rss_source_group_suppresses_selenium_fallback_even_when_not_enabled() -> None:
    from ooccupy_engine.pipeline import filter_selenium_fallbacks

    official_feed = SourceConfig(
        name="portal-api", type="json", url="https://api.example.test/jobs",
        enabled=False, adapter="generic", source_group="same-portal",
        policy_status="review_required",
    )
    selenium_fallback = SourceConfig(
        name="portal-browser", type="selenium", url="https://careers.example.test/jobs",
        enabled=True, source_group="same-portal", policy_status="verified",
        item_selector="article", title_selector="h2", company_name="Example",
        link_selector="a", desc_selector=".description",
    )
    independent_selenium = SourceConfig(
        name="independent-browser", type="selenium", url="https://other.example.test/jobs",
        enabled=True, source_group="other-portal", policy_status="verified",
        item_selector="article", title_selector="h2", company_name="Other",
        link_selector="a", desc_selector=".description",
    )

    allowed, suppressed = filter_selenium_fallbacks(
        [selenium_fallback, independent_selenium],
        [official_feed, selenium_fallback, independent_selenium],
    )

    assert [source.name for source in allowed] == ["independent-browser"]
    assert suppressed == ["portal-browser"]


def test_selenium_without_source_group_remains_available() -> None:
    from ooccupy_engine.pipeline import filter_selenium_fallbacks

    browser_source = SourceConfig(
        name="browser-only", type="selenium", url="https://example.test/jobs",
        enabled=True, policy_status="verified", item_selector="article",
        title_selector="h2", company_name="Example", link_selector="a",
    )
    allowed, suppressed = filter_selenium_fallbacks([browser_source], [browser_source])
    assert allowed == [browser_source]
    assert suppressed == []


def test_source_without_daily_quota_does_not_crash_when_health_has_request_count() -> None:
    now = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    unmetered = SourceConfig(
        name="unmetered-source", type="json", url="https://api.example.test/jobs",
        enabled=True, adapter="generic", policy_status="verified", max_requests_per_day=None,
    )
    active, skipped = select_pollable_sources(
        [unmetered],
        {"unmetered-source": {"requests_day": now.date().isoformat(), "requests_today": 9}},
        now=now,
    )
    assert active == [unmetered]
    assert skipped["daily_quota"] == []
