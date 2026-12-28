from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ooccupy_engine.configs import SourceConfig, load_registry, validate_jooble_url
from ooccupy_engine.scrapers import RssJsonScraper
from ooccupy_engine.source_admin import _validate_sources
from ooccupy_engine.utils import AsyncHttpClient


def _json_source(
    name: str,
    *,
    url: str = "https://primary.example.test/api/jobs",
    adapter: str = "generic",
    response_path: str = "jobs",
    fallback_endpoints: tuple[dict, ...] = (),
) -> SourceConfig:
    return SourceConfig(
        name=name,
        type="json",
        url=url,
        enabled=True,
        adapter=adapter,
        response_path=response_path,
        method="GET",
        pagination={"mode": "none"},
        policy_status="verified",
        rate_limit_sec=0,
        fallback_endpoints=fallback_endpoints,
    )


def _rss_bytes(title: str = "Backend Engineer at Acme") -> bytes:
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b"<rss version=\"2.0\"><channel><title>Fallback Jobs</title>"
        b"<item><title>" + title.encode("utf-8") + b"</title>"
        b"<link>https://fallback.example.test/jobs/1</link>"
        b"<description>Remote Python role</description>"
        b"<pubDate>Fri, 21 Nov 2026 12:00:00 GMT</pubDate>"
        b"</item></channel></rss>"
    )


def test_validate_jooble_url_accepts_matching_country_hosts() -> None:
    assert validate_jooble_url("https://id.jooble.org/api/real-key-123", ["ID"]) is None
    assert validate_jooble_url("https://uk.jooble.org/api/real-key-123", ["GB"]) is None
    assert validate_jooble_url("https://jooble.org/api/real-key-123", ["US"]) is None


@pytest.mark.parametrize(
    ("bad_url", "expected_fragment"),
    [
        ("https://uk.jooble.org/api/secret-key-xyz", "got host: uk.jooble.org"),
        ("https://jooble.org/api/secret-key-xyz", "Expected one of: id.jooble.org"),
        ("http://id.jooble.org/api/secret-key-xyz", "HTTPS"),
        ("https://user:pass@id.jooble.org/api/secret-key-xyz", "user-info"),
        ("https://id.jooble.org/api/not-configured", "complete /api/<key>"),
        ("https://id.jooble.org/api/secret-key-xyz?debug=1", "query string"),
        ("secret-key-xyz", "complete HTTPS regional endpoint"),
    ],
)
def test_validate_jooble_url_rejects_invalid_and_mismatched_without_leaking_key(
    bad_url: str,
    expected_fragment: str,
) -> None:
    error = validate_jooble_url(bad_url, ["ID"])
    assert error is not None
    assert expected_fragment in error
    assert "secret-key-xyz" not in error


def test_rejected_jooble_env_resets_source_url_to_safe_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "super-secret-uk-key"
    monkeypatch.setenv("JOOBLE_API_URL", f"https://uk.jooble.org/api/{secret}")
    sources, _ = load_registry(Path("config/sources.yaml"))
    jooble = next(src for src in sources if src.name == "jooble")
    assert jooble.enabled is False
    assert jooble.request_ready is False
    assert jooble.configuration_error is not None
    assert "got host: uk.jooble.org" in jooble.configuration_error
    assert "id.jooble.org" in jooble.configuration_error
    assert secret not in jooble.configuration_error
    assert secret not in jooble.url
    assert jooble.url == "https://id.jooble.org/api/not-configured"

    issues = _validate_sources([jooble])
    assert len(issues) == 1
    assert issues[0].startswith("jooble: ")
    assert secret not in issues[0]


def test_jooble_fallback_endpoints_are_rejected(tmp_path: Path) -> None:
    registry = tmp_path / "sources.yaml"
    registry.write_text(
        """
version: 2
sources:
  - name: jooble
    type: json
    adapter: jooble
    url: https://id.jooble.org/api/not-configured
    fallback_endpoints:
      - url: https://id.jooble.org/jobs
        type: rss
    enabled: true
    policy_status: owner_approved
    country_codes: [ID]
""",
        encoding="utf-8",
    )
    sources, _ = load_registry(registry)
    jooble = sources[0]
    assert jooble.enabled is False
    assert jooble.request_ready is False
    assert jooble.configuration_error is not None
    assert "does not support fallback endpoints" in jooble.configuration_error


def test_repository_sources_yaml_configures_verified_fallbacks_only() -> None:
    sources, _ = load_registry(Path("config/sources.yaml"))
    by_name = {src.name: src for src in sources}
    assert by_name["jooble"].fallback_endpoints == ()
    assert [fb["url"] for fb in by_name["jobicy-api"].fallback_endpoints] == [
        "https://jobicy.com/jobs/feed"
    ]
    assert [fb["url"] for fb in by_name["himalayas"].fallback_endpoints] == [
        "https://himalayas.app/jobs/rss"
    ]


@pytest.mark.asyncio
async def test_fallback_endpoint_used_on_transient_503() -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "primary.example.test":
            return httpx.Response(503, request=request)
        return httpx.Response(200, content=_rss_bytes("Data Scientist at Acme"), request=request)

    source = _json_source(
        "jobicy-test",
        fallback_endpoints=(
            {
                "url": "https://fallback.example.test/jobs/feed",
                "type": "rss",
                "method": "GET",
                "pagination": {"mode": "none"},
            },
        ),
    )

    async def no_sleep(_: float) -> None:
        return None

    async with AsyncHttpClient(
        transport=httpx.MockTransport(handler), retries=1, sleep=no_sleep
    ) as http:
        scraper = RssJsonScraper(http)
        jobs, errors = await scraper.scrape_many([source])

    assert errors == []
    assert [job.title for job in jobs] == ["Data Scientist at Acme"]
    metric = scraper.last_metrics[0]
    assert metric["status"] == "success"
    assert metric["fallback_used"] is True
    assert metric["endpoint_used"] == "https://fallback.example.test/[path-redacted]"
    assert len(metric["attempted_endpoints"]) == 2
    assert metric["attempted_endpoints"][0]["failure_class"] == "transient_http"
    assert metric["attempted_endpoints"][1]["status"] == "success"


@pytest.mark.asyncio
async def test_fallback_endpoint_used_on_transport_error() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "primary.example.test":
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, content=_rss_bytes("ML Engineer at Acme"), request=request)

    source = _json_source(
        "himalayas-test",
        fallback_endpoints=(
            {
                "url": "https://fallback.example.test/jobs/rss",
                "type": "rss",
                "method": "GET",
                "pagination": {"mode": "none"},
            },
        ),
    )

    async def no_sleep(_: float) -> None:
        return None

    async with AsyncHttpClient(
        transport=httpx.MockTransport(handler), retries=0, sleep=no_sleep
    ) as http:
        scraper = RssJsonScraper(http)
        jobs, errors = await scraper.scrape_many([source])

    assert errors == []
    assert [job.title for job in jobs] == ["ML Engineer at Acme"]
    assert scraper.last_metrics[0]["fallback_used"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 404])
async def test_no_fallback_on_permanent_http_errors(status: int) -> None:
    called_hosts: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        called_hosts.append(request.url.host)
        return httpx.Response(status, request=request)

    source = _json_source(
        "perm-fail",
        fallback_endpoints=(
            {
                "url": "https://fallback.example.test/jobs/feed",
                "type": "rss",
                "method": "GET",
            },
        ),
    )

    async with AsyncHttpClient(transport=httpx.MockTransport(handler), retries=2) as http:
        scraper = RssJsonScraper(http)
        jobs, errors = await scraper.scrape_many([source])

    assert jobs == []
    assert len(errors) == 1
    assert called_hosts == ["primary.example.test"]
    metric = scraper.last_metrics[0]
    assert metric["fallback_used"] is False
    assert metric["failure_class"] == "permanent_http"
    assert len(metric["attempted_endpoints"]) == 1


@pytest.mark.asyncio
async def test_healthy_source_continues_when_another_source_fails_all_endpoints() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "healthy.example.test":
            return httpx.Response(
                200,
                json={"jobs": [{"title": "Platform Engineer", "company": "Good Co", "url": "https://healthy.example.test/1"}]},
                request=request,
            )
        return httpx.Response(503, request=request)

    failing = _json_source(
        "down-source",
        url="https://down.example.test/api/jobs",
        fallback_endpoints=(
            {"url": "https://down-backup.example.test/feed.rss", "type": "rss", "method": "GET"},
        ),
    )
    healthy = _json_source("healthy-source", url="https://healthy.example.test/api/jobs")

    async def no_sleep(_: float) -> None:
        return None

    async with AsyncHttpClient(
        transport=httpx.MockTransport(handler), retries=0, sleep=no_sleep
    ) as http:
        scraper = RssJsonScraper(http)
        jobs, errors = await scraper.scrape_many([failing, healthy])

    assert [job.title for job in jobs] == ["Platform Engineer"]
    assert len(errors) == 1
    assert errors[0]["source"] == "down-source"
    down_metric = next(m for m in scraper.last_metrics if m["source"] == "down-source")
    assert down_metric["fallback_used"] is True
    assert len(down_metric["attempted_endpoints"]) == 2


def test_diagnose_jooble_url_generic_and_missing_details() -> None:
    from ooccupy_engine.configs import diagnose_jooble_url

    err_ok, det_ok = diagnose_jooble_url("https://id.jooble.org/api/real-key-999", ["ID"])
    assert err_ok is None
    assert det_ok["env_var_set"] is True
    assert det_ok["expected_hosts"] == ["id.jooble.org"]
    assert det_ok["received_host"] == "id.jooble.org"
    assert det_ok["issue"] is None
    assert det_ok["failure_scope"] is None
    assert "real-key-999" not in str(det_ok)

    secret = "generic-secret-abc"
    err_gen, det_gen = diagnose_jooble_url(f"https://jooble.org/api/{secret}", ["ID"])
    assert err_gen is not None
    assert "got host: jooble.org" in err_gen
    assert "id.jooble.org" in err_gen
    assert "https://id.jooble.org/api/<your-key>" in err_gen
    assert det_gen["issue"] == "wrong_country_host"
    assert det_gen["received_host"] == "jooble.org"
    assert det_gen["expected_hosts"] == ["id.jooble.org"]
    assert det_gen["country_codes"] == ["ID"]
    assert det_gen["failure_scope"] == "configuration"
    assert secret not in err_gen
    assert secret not in str(det_gen)

    err_missing, det_missing = diagnose_jooble_url("", ["ID"])
    assert err_missing is not None
    assert det_missing["env_var_set"] is False
    assert det_missing["issue"] == "missing_env"
    assert det_missing["failure_scope"] == "configuration"


def test_missing_jooble_env_sets_safe_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JOOBLE_API_URL", raising=False)
    sources, _ = load_registry(Path("config/sources.yaml"))
    jooble = next(src for src in sources if src.name == "jooble")
    assert jooble.request_ready is False
    assert "JOOBLE_API_URL" in jooble.missing_environment
    assert jooble.configuration_details["env_var_set"] is False
    assert jooble.configuration_details["expected_hosts"] == ["id.jooble.org"]
    assert jooble.configuration_details["issue"] == "missing_env"
    assert jooble.configuration_details["failure_scope"] == "configuration"


def test_workflow_and_catalog_jooble_config_consistency() -> None:
    sources, _ = load_registry(Path("config/sources.yaml"))
    jooble = next(src for src in sources if src.name == "jooble")
    assert jooble.country_codes == ["ID"]
    assert jooble.url_env == "JOOBLE_API_URL"
    assert jooble.requires_env == "JOOBLE_API_URL"

    workflow_text = Path(".github/workflows/ingest.yml").read_text(encoding="utf-8")
    assert workflow_text.count("JOOBLE_API_URL        : ${{ secrets.JOOBLE_API_URL }}") == 2
    assert "https://id.jooble.org/api/<your-key>" in workflow_text
    assert "configuration_details.expected_hosts" in workflow_text


def test_zero_ready_sources_with_config_failure_is_not_success() -> None:
    from ooccupy_engine.pipeline import assess_source_health

    assessment = assess_source_health(
        ready_count=0,
        attempted_rows=[{"status": "invalid_configuration"}],
        raw_job_count=0,
    )
    assert assessment["health_verdict"] == "DEGRADED_NO_READY_SOURCES"
    assert assessment["sources_configuration_failed"] == 1
    assert assessment["source_coverage_threshold_met"] is False
