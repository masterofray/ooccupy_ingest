from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from ooccupy_engine.configs import SourceConfig
from ooccupy_engine.pipeline import assess_source_health, select_pollable_sources
from ooccupy_engine.scrapers import RssJsonScraper
from ooccupy_engine.utils import AsyncHttpClient, redact_secrets


def _source(
    name: str,
    *,
    adapter: str = "generic",
    url: str | None = None,
    response_path: str = "jobs",
    method: str = "GET",
    body: dict | None = None,
    quota: int | None = 100,
    pagination: dict | None = None,
) -> SourceConfig:
    return SourceConfig(
        name=name,
        type="json",
        url=url or f"https://api.example.test/{name}",
        enabled=True,
        adapter=adapter,
        response_path=response_path,
        method=method,
        body=body or {},
        pagination=pagination or {"mode": "none"},
        max_requests_per_day=quota,
        policy_status="verified",
        rate_limit_sec=0,
    )


@pytest.mark.asyncio
async def test_jooble_403_is_permanent_and_independent_source_continues(caplog) -> None:
    credential = "jooble-test-secret-DO-NOT-LOG"
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "id.jooble.org":
            return httpx.Response(403, text="Forbidden", request=request)
        return httpx.Response(200, json={"jobs": [{
            "title": "Data Engineer",
            "company": "Healthy Feed Inc",
            "url": "https://jobs.example.test/data-engineer",
            "description": "Python and SQL",
        }]}, request=request)

    jooble = _source(
        "jooble",
        adapter="jooble",
        url=f"https://id.jooble.org/api/{credential}",
        method="POST",
        body={"keywords": "remote data engineer", "location": "Indonesia"},
    )
    independent = _source("independent-feed")

    async with AsyncHttpClient(transport=httpx.MockTransport(handler), retries=3) as http:
        scraper = RssJsonScraper(http)
        jobs, errors = await scraper.scrape_many([jooble, independent])
        assert http.request_count("jooble") == 1  # no retry for permanent 403
        assert http.request_count("independent-feed") == 1

    assert [job.title for job in jobs] == ["Data Engineer"]
    assert len(errors) == 1
    assert errors[0]["source"] == "jooble"
    assert "HTTP 403" in errors[0]["error"]
    assert "id.jooble.org" in errors[0]["error"]
    jooble_metric = next(item for item in scraper.last_metrics if item["source"] == "jooble")
    assert jooble_metric["status"] == "failure"
    assert jooble_metric["failure_class"] == "permanent_http"
    assert jooble_metric["http_status"] == 403
    assert jooble_metric["circuit_cooldown_sec"] == 21_600
    assert credential not in caplog.text
    assert credential not in str(errors)
    assert credential not in str(scraper.last_metrics)
    assert requests[0].method == "POST"


@pytest.mark.asyncio
async def test_200_with_unexpected_json_shape_is_not_reported_as_empty() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "maintenance", "message": "schema changed"}, request=request)

    source = _source("shape-feed", response_path="jobs")
    async with AsyncHttpClient(transport=httpx.MockTransport(handler), retries=0) as http:
        scraper = RssJsonScraper(http)
        jobs, errors = await scraper.scrape_many([source])

    assert jobs == []
    assert errors
    metric = scraper.last_metrics[0]
    assert metric["status"] == "failure"
    assert metric["failure_class"] == "response_shape"
    assert metric["http_status"] == 200
    assert metric["circuit_cooldown_sec"] == 21_600
    assert "missing expected item container" in metric["error"]


@pytest.mark.asyncio
async def test_http_retry_respects_retry_after_and_source_minimum_interval() -> None:
    call_count = 0
    sleeps: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return httpx.Response(429, headers={"Retry-After": "5"}, request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async with AsyncHttpClient(
        transport=httpx.MockTransport(handler), retries=2, sleep=fake_sleep
    ) as http:
        response = await http.request(
            "GET",
            "https://api.example.test/jobs",
            request_tag="rate-limited",
            retry_min_interval_sec=3,
        )

    assert response.status_code == 200
    assert call_count == 2
    assert sleeps == [5.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 422])
@pytest.mark.asyncio
async def test_permanent_http_statuses_are_never_retried(status: int) -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, request=request)

    async with AsyncHttpClient(transport=httpx.MockTransport(handler), retries=3) as http:
        with pytest.raises(httpx.HTTPStatusError):
            await http.request("GET", "https://api.example.test/jobs", request_tag=f"status-{status}")

    assert calls == 1


@pytest.mark.parametrize("status", [408, 425, 500, 502, 503, 504])
@pytest.mark.asyncio
async def test_transient_http_statuses_receive_bounded_retry(status: int) -> None:
    calls = 0
    sleeps: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(status, request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async with AsyncHttpClient(
        transport=httpx.MockTransport(handler), retries=1, sleep=fake_sleep
    ) as http:
        response = await http.get("https://api.example.test/jobs")

    assert response.status_code == 200
    assert calls == 2
    assert len(sleeps) == 1


def test_jooble_key_embedded_in_url_path_is_redacted() -> None:
    secret_url = "https://id.jooble.org/api/super-secret-key"
    assert redact_secrets(secret_url) == "https://id.jooble.org/api/[REDACTED]"


def test_source_circuit_cooldown_and_recovery() -> None:
    now = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    source = _source("jooble")
    during_cooldown, skipped = select_pollable_sources(
        [source],
        {"jooble": {"circuit_open_until": (now + timedelta(hours=6)).isoformat()}},
        now=now,
    )
    assert during_cooldown == []
    assert skipped["circuit"] == ["jooble"]

    after_cooldown, skipped = select_pollable_sources(
        [source],
        {"jooble": {"circuit_open_until": (now - timedelta(seconds=1)).isoformat()}},
        now=now,
    )
    assert after_cooldown == [source]
    assert skipped["circuit"] == []


def test_quota_scheduler_reserves_attempts_for_bounded_retries() -> None:
    now = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    source = _source(
        "metered",
        quota=7,
        pagination={"mode": "page", "max_pages": 2},
    )
    active, skipped = select_pollable_sources(
        [source], {}, now=now, search_query_count=1, max_retries=3,
    )
    # Two pages * (1 initial attempt + 3 retries) = eight reserved calls.
    assert active == []
    assert skipped["daily_quota"] == ["metered"]


def test_source_health_coverage_keeps_partial_failure_visible_but_can_pass() -> None:
    rows = [
        {"status": "success"},
        {"status": "empty_results"},
        {"status": "failed"},
        {"status": "success"},
    ]
    assessment = assess_source_health(
        ready_count=4, attempted_rows=rows, raw_job_count=12, minimum_coverage=0.75,
    )
    assert assessment["health_verdict"] == "DEGRADED_PARTIAL_SOURCE_FAILURE"
    assert assessment["source_success_coverage"] == 0.75
    assert assessment["source_coverage_threshold_met"] is True

    insufficient = assess_source_health(
        ready_count=4, attempted_rows=rows, raw_job_count=12, minimum_coverage=0.80,
    )
    assert insufficient["health_verdict"] == "DEGRADED_PARTIAL_SOURCE_FAILURE"
    assert insufficient["source_coverage_threshold_met"] is False


def test_all_source_failure_and_no_polled_states_remain_fatal() -> None:
    all_failed = assess_source_health(
        ready_count=2,
        attempted_rows=[{"status": "failed"}, {"status": "failed"}],
        raw_job_count=0,
    )
    assert all_failed["health_verdict"] == "DEGRADED_ALL_SOURCES_FAILED"

    none_polled = assess_source_health(
        ready_count=2, attempted_rows=[], raw_job_count=0,
    )
    assert none_polled["health_verdict"] == "NO_SOURCES_POLLED"


@pytest.mark.asyncio
async def test_retry_after_longer_than_in_run_bound_defers_retry() -> None:
    calls = 0
    sleeps: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "3600"}, request=request)

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async with AsyncHttpClient(transport=httpx.MockTransport(handler), retries=3, sleep=fake_sleep) as http:
        with pytest.raises(httpx.HTTPStatusError):
            await http.request("GET", "https://api.example.test/jobs", request_tag="long-retry-after")

    assert calls == 1
    assert sleeps == []


@pytest.mark.asyncio
async def test_html_access_denial_is_not_misclassified_as_empty_or_retried() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><body><h1>Access denied</h1>Request blocked</body></html>",
            request=request,
        )

    source = _source("html-blocked")
    async with AsyncHttpClient(transport=httpx.MockTransport(handler), retries=2) as http:
        scraper = RssJsonScraper(http)
        jobs, errors = await scraper.scrape_many([source])

    assert jobs == []
    assert calls == 1
    assert errors and "access-denial" in errors[0]["error"]
    assert scraper.last_metrics[0]["failure_class"] == "access_denied"


@pytest.mark.asyncio
async def test_transient_network_error_retries_with_backoff() -> None:
    calls = 0
    sleeps: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("connection reset", request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async with AsyncHttpClient(
        transport=httpx.MockTransport(handler), retries=2, sleep=fake_sleep
    ) as http:
        response = await http.request("GET", "https://api.example.test/jobs")

    assert response.status_code == 200
    assert calls == 2
    assert len(sleeps) == 1
    assert 1.0 <= sleeps[0] <= 1.5


def test_invalid_jooble_configuration_reduces_coverage_but_is_not_counted_as_polled() -> None:
    result = assess_source_health(
        ready_count=4,
        attempted_rows=[
            {"status": "success"},
            {"status": "success"},
            {"status": "success"},
            {"status": "invalid_configuration"},
        ],
        raw_job_count=3,
        minimum_coverage=0.5,
    )
    assert result["health_verdict"] == "DEGRADED_PARTIAL_SOURCE_FAILURE"
    assert result["sources_attempted"] == 3
    assert result["sources_evaluated"] == 4
    assert result["sources_configuration_failed"] == 1
    assert result["source_success_coverage"] == 0.75
    assert result["source_coverage_threshold_met"] is True
