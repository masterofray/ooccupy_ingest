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

from pathlib import Path

import pytest

from ooccupy_engine.configs import SourceConfig, load_registry
from ooccupy_engine.scrapers import parse_json_jobs
from ooccupy_engine.source_admin import _validate_sources


def _source(adapter: str, *, company_name: str | None = None) -> SourceConfig:
    return SourceConfig(
        name=f"test-{adapter}", type="json", url="https://api.example.test/jobs",
        adapter=adapter, company_name=company_name,
    )


@pytest.mark.skipif(not Path("config/sources.yaml").exists(), reason="config/sources.yaml not present")
def test_registry_loads_migrated_sources_and_disables_keyed_source_without_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUTHENTICJOBS_API_KEY", raising=False)
    sources, tags = load_registry(Path("config/sources.yaml"))

    assert len(sources) >= 43
    assert len({source.name for source in sources}) == len(sources)
    enabled_names = {source.name for source in sources if source.enabled and source.request_ready}
    assert {
        "remoteok", "remotive", "himalayas", "weworkremotely-all", "jobicy-api", "remoteyeah-all",
        "arbeitnow", "devremotely-worldwide-technical", "hn-who-is-hiring",
    }.issubset(enabled_names)
    assert any(source.type == "rss" for source in sources)
    assert any(source.type == "json" for source in sources)
    authentic = next(source for source in sources if source.adapter == "authenticjobs")
    assert authentic.enabled is False
    assert "python" in tags


def test_remoteok_parser_filters_metadata_and_maps_salary() -> None:
    source = _source("remoteok")
    records = parse_json_jobs([
        {"legal": "Terms", "position": "Not a job"},
        {
            "position": "Senior Data Engineer", "company": "Acme", "url": "https://remoteok.com/remote-jobs/1",
            "description": "Python, SQL, remote", "epoch": 1_795_000_000, "location": "Worldwide",
            "salary_min": 120_000, "salary_max": 150_000,
        },
    ], source)

    assert len(records) == 1
    assert records[0].title == "Senior Data Engineer"
    assert records[0].company == "Acme"
    assert records[0].location == "Worldwide"
    assert records[0].published_at is not None


def test_greenhouse_and_lever_adapters_normalize_board_payloads() -> None:
    greenhouse = parse_json_jobs({"jobs": [{
        "title": "Machine Learning Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
        "content": "Python and model serving", "location": {"name": "Remote"},
        "departments": [{"name": "AI Platform"}],
    }]}, _source("greenhouse", company_name="Acme"))
    lever = parse_json_jobs([{
        "text": "Senior Analytics Engineer", "hostedUrl": "https://jobs.lever.co/acme/abc",
        "descriptionPlain": "SQL and dbt", "categories": {"location": "Remote", "team": "Data", "commitment": "Full-time"},
    }], _source("lever", company_name="Acme"))

    assert greenhouse[0].company == "Acme"
    assert greenhouse[0].raw_meta["departments"] == "AI Platform"
    assert lever[0].title == "Senior Analytics Engineer"
    assert lever[0].raw_meta["team"] == "Data"


@pytest.mark.skipif(not Path("config/sources.yaml").exists(), reason="config/sources.yaml not present")
def test_source_policy_polling_quota_and_url_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JOOBLE_API_URL", raising=False)
    sources, _ = load_registry(Path("config/sources.yaml"))
    by_name = {source.name: source for source in sources}

    assert by_name["remoteok"].request_ready is True
    assert by_name["remotive"].max_requests_per_day == 4
    assert by_name["himalayas"].poll_interval_sec == 21_600
    assert by_name["remoteco"].policy_status == "blocked"
    assert by_name["remoteco"].request_ready is False
    assert by_name["jobspipe"].request_ready is False
    assert by_name["jooble"].request_ready is False
    assert by_name["jooble"].url.startswith("https://id.jooble.org/api/")

    monkeypatch.setenv("JOOBLE_API_URL", "https://id.jooble.org/api/private-test-key")
    reloaded, _ = load_registry(Path("config/sources.yaml"))
    jooble = next(source for source in reloaded if source.name == "jooble")
    assert jooble.url == "https://id.jooble.org/api/private-test-key"
    assert jooble.request_ready is True
    assert jooble.policy_status == "owner_approved"


def test_himalayas_uses_guid_for_identity_and_required_application_link_for_apply() -> None:
    source = _source("himalayas")
    records = parse_json_jobs({"jobs": [{
        "title": "Senior Data Scientist",
        "companyName": "Acme",
        "companySlug": "acme",
        "guid": "/companies/acme/jobs/senior-data-scientist",
        "applicationLink": "https://himalayas.app/jobs/apply/abc123",
        "description": "Python, SQL, machine learning",
        "pubDate": 1_795_000_000,
        "minSalary": 120_000,
        "maxSalary": 160_000,
        "currency": "USD",
        "salaryPeriod": "annual",
        "locationRestrictions": [{"alpha2": "ID", "name": "Indonesia", "slug": "indonesia"}],
        "timezoneRestrictions": ["UTC+7", "UTC+8"],
    }]}, source)

    assert len(records) == 1
    job = records[0]
    assert job.url == "https://himalayas.app/companies/acme/jobs/senior-data-scientist"
    assert job.apply_url == "https://himalayas.app/jobs/apply/abc123"
    assert job.raw_meta["candidate_country_codes"] == ["ID"]
    assert job.raw_meta["timezone_restrictions"] == ["UTC+7", "UTC+8"]
    assert job.raw_meta["salary_period"] == "annual"


@pytest.mark.skipif(not Path("config/sources.yaml").exists(), reason="config/sources.yaml not present")
def test_source_registry_declares_all_user_source_families() -> None:
    sources, _ = load_registry(Path("config/sources.yaml"))
    names = {source.name for source in sources}
    expected = {
        "remoteok", "remotive", "himalayas", "weworkremotely-all", "jobicy-api",
        "devremotely-worldwide-technical", "jobicy-rss", "arbeitnow", "workingnomads", "nodesk", "remoteco",
        "remotejobslibrary", "remoteyeah", "remoteonly", "seoulstart", "hn-who-is-hiring",
        "aidevjobs", "adzuna", "jooble", "careerjet", "findwork", "themuse", "reed",
        "jobspipe", "eures", "jobtech-sweden", "mycareersfuture", "nyc-opendata",
        "greenhouse-company-template", "lever-company-template", "ashby-company-template",
        "smartrecruiters-company-template", "workable-company-template",
        "recruitee-company-template", "teamtailor-company-template", "workday-company-template",
    }
    assert expected.issubset(names)


def test_multi_environment_credentials_gate_source(monkeypatch: pytest.MonkeyPatch) -> None:
    from tempfile import TemporaryDirectory
    import os

    source_yaml = """
version: 2
sources:
  - name: credentialed
    type: json
    url: https://api.example.test/jobs
    enabled: true
    policy_status: verified
    requires_env_all: [API_TOKEN, CLIENT_IP]
"""
    with TemporaryDirectory() as directory:
        path = Path(directory) / "sources.yaml"
        path.write_text(source_yaml, encoding="utf-8")
        monkeypatch.setenv("API_TOKEN", "token")
        monkeypatch.delenv("CLIENT_IP", raising=False)
        sources, _ = load_registry(path)
        assert sources[0].enabled is False
        assert sources[0].request_ready is False
        monkeypatch.setenv("CLIENT_IP", "203.0.113.1")
        sources, _ = load_registry(path)
        assert sources[0].enabled is True
        assert sources[0].request_ready is True


def test_jobicy_and_remotive_adapters_keep_application_links_and_attribution() -> None:
    jobicy_source = SourceConfig(
        name="jobicy-api", type="json", url="https://jobicy.com/api/jobs",
        adapter="jobicy", attribution_name="Jobicy", attribution_url="https://jobicy.com",
    )
    remotive_source = SourceConfig(
        name="remotive", type="json", url="https://remotive.com/api/remote-jobs",
        adapter="remotive", attribution_name="Remotive", attribution_url="https://remotive.com",
    )
    jobicy = parse_json_jobs({"jobs": [{
        "id": 8123,
        "jobTitle": "Senior Data Engineer",
        "companyName": "Northstar",
        "url": "https://jobicy.com/jobs/8123",
        "applyUrl": "https://careers.northstar.example/apply/8123",
        "jobDescription": "Python, SQL, dbt and cloud data platforms",
        "jobGeo": "Worldwide",
        "salaryMin": 140000,
        "salaryMax": 180000,
        "salaryCurrency": "USD",
        "salaryPeriod": "yearly",
        "jobType": ["full-time"],
    }]}, jobicy_source)
    remotive = parse_json_jobs({"jobs": [{
        "id": 123,
        "title": "Machine Learning Engineer",
        "company_name": "Acme AI",
        "url": "https://remotive.com/remote-jobs/123",
        "description": "Build ML systems with Python and PyTorch",
        "publication_date": "2026-11-20T10:00:00Z",
        "candidate_required_location": "Worldwide",
        "salary": "$140,000 - $170,000",
    }]}, remotive_source)

    assert len(jobicy) == 1
    assert jobicy[0].apply_url == "https://careers.northstar.example/apply/8123"
    assert jobicy[0].raw_meta["salary_period"] == "yearly"
    assert jobicy[0].raw_meta["ooccupy_source"]["attribution"]["name"] == "Jobicy"
    assert len(remotive) == 1
    assert remotive[0].apply_url == remotive[0].url
    assert remotive[0].raw_meta["ooccupy_source"]["attribution"]["name"] == "Remotive"


def test_rss_parser_preserves_provider_source_attribution(monkeypatch: pytest.MonkeyPatch) -> None:

    import ooccupy_engine.scrapers.rss_parsers as rss_parsers
    from ooccupy_engine.scrapers import parse_rss
    # Exercise the standard-library fallback when feedparser is not installed.
    monkeypatch.setattr(rss_parsers, "feedparser", None)

    source = SourceConfig(
        name="test-rss", type="rss", url="https://feed.example.test/jobs.rss",
        attribution_name="Example Feed", attribution_url="https://feed.example.test",
        attribution_required=True, policy_status="verified",
    )
    feed = b'''<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Example Jobs</title>
      <item><title>Analytics Engineer at Acme</title>
        <link>https://feed.example.test/jobs/1</link>
        <description><![CDATA[<p>SQL and dbt</p>]]></description>
        <pubDate>Fri, 21 Nov 2026 12:00:00 GMT</pubDate>
      </item></channel></rss>'''

    jobs = parse_rss(feed, source)
    assert len(jobs) == 1
    assert jobs[0].description == "SQL and dbt"
    assert jobs[0].raw_meta["ooccupy_source"]["attribution"]["name"] == "Example Feed"


def test_jobicy_parser_normalizes_indonesia_apac_and_country_restrictions() -> None:
    source = _source("jobicy")
    rows = parse_json_jobs({"jobs": [
        {
            "jobTitle": "Senior Data Scientist", "companyName": "Acme",
            "url": "https://jobicy.com/jobs/1", "jobGeo": "Asia-Pacific",
            "jobDescription": "Python and machine learning",
        },
        {
            "jobTitle": "ML Engineer", "companyName": "Example",
            "url": "https://jobicy.com/jobs/2", "jobGeo": "United States only",
            "jobDescription": "Remote role",
        },
        {
            "jobTitle": "AI Engineer", "companyName": "Global Co",
            "url": "https://jobicy.com/jobs/3", "jobGeo": "Worldwide",
            "jobDescription": "Remote worldwide",
        },
    ]}, source)

    assert rows[0].raw_meta["candidate_region_codes"] == ["APAC"]
    assert rows[1].raw_meta["candidate_country_codes"] == ["US"]
    assert rows[1].raw_meta["worldwide_eligibility"] is False
    assert rows[2].raw_meta["worldwide_eligibility"] is True


def test_jooble_malformed_or_wrong_region_url_is_quarantined_without_leaking_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    monkeypatch.setenv("JOOBLE_API_URL", "jooble-secret-that-is-not-a-url")
    sources, _ = load_registry(Path("config/sources.yaml"))
    jooble = next(source for source in sources if source.name == "jooble")
    assert jooble.enabled is False
    assert jooble.request_ready is False
    assert jooble.configuration_error
    assert "complete HTTPS regional endpoint" in jooble.configuration_error
    assert "jooble-secret-that-is-not-a-url" not in jooble.configuration_error

    monkeypatch.setenv("JOOBLE_API_URL", "https://uk.jooble.org/api/test-secret-token")
    sources, _ = load_registry(Path("config/sources.yaml"))
    jooble = next(source for source in sources if source.name == "jooble")
    assert jooble.request_ready is False
    assert "does not match" in (jooble.configuration_error or "")
    assert "test-secret-token" not in (jooble.configuration_error or "")


def test_optional_url_env_uses_static_url_and_does_not_fail_registry_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A URL env var is an override, not a required credential."""
    registry = tmp_path / "sources.yaml"
    registry.write_text(
        """
version: 2
sources:
  - name: arbeitnow
    type: json
    adapter: arbeitnow
    url: https://www.arbeitnow.com/api/job-board-api
    url_env: ARBEITNOW_API
    enabled: true
    policy_status: verified
    attribution_required: true
    attribution_name: Arbeitnow
    attribution_url: https://www.arbeitnow.com
""",
        encoding="utf-8",
    )

    monkeypatch.delenv("ARBEITNOW_API", raising=False)
    sources, _ = load_registry(registry)
    arbeitnow = sources[0]

    assert arbeitnow.enabled is True
    assert arbeitnow.request_ready is True
    assert arbeitnow.url == "https://www.arbeitnow.com/api/job-board-api"
    assert _validate_sources(sources) == []

    # When the optional GitHub Variable is present, it still overrides the fallback.
    monkeypatch.setenv("ARBEITNOW_API", "https://mirror.example.test/arbeitnow")
    overridden, _ = load_registry(registry)
    assert overridden[0].url == "https://mirror.example.test/arbeitnow"
    assert _validate_sources(overridden) == []



def test_rss_shape_accepts_tolerantly_recovered_entries_but_rejects_unrecovered_xml() -> None:
    from types import SimpleNamespace
    import pytest
    from ooccupy_engine.scrapers.rss_json import ResponseShapeError, _validate_rss_shape

    source = SimpleNamespace(name="remoteyeah-all")
    malformed = b"<rss><channel><item><title>Engineer</title><link>https://example.com/job</link></item><broken></channel>"

    # A tolerant parser has already recovered a real item; don't discard it
    # merely because ElementTree is stricter than feedparser.
    _validate_rss_shape(malformed, source, parsed_count=1, status_code=200)

    with pytest.raises(ResponseShapeError, match="no entries were recovered"):
        _validate_rss_shape(malformed, source, parsed_count=0, status_code=200, content_type="application/rss+xml")

    with pytest.raises(ResponseShapeError, match=r"content_type=application/rss\+xml"):
        _validate_rss_shape(b"<rss><broken>", source, parsed_count=0, status_code=200, content_type="application/rss+xml")


def test_rss_shape_accepts_utf8_bom_prefixed_feed() -> None:
    from types import SimpleNamespace
    from ooccupy_engine.scrapers.rss_json import _validate_rss_shape

    source = SimpleNamespace(name="bom-feed")
    payload = b"\xef\xbb\xbf<?xml version='1.0'?><rss><channel><item><title>Engineer</title></item></channel></rss>"
    _validate_rss_shape(payload, source, parsed_count=1, status_code=200)
