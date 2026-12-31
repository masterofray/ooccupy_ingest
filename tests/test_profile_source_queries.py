from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from ooccupy_engine.configs import Settings, SourceConfig, load_registry
from ooccupy_engine.search import CandidateProfile, candidate_search_terms
from ooccupy_engine.scrapers import RssJsonScraper, parse_json_jobs


class _MockHttp:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    def request_count(self, _tag: str) -> int:
        return len(self.calls)

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"method": method, "url": url, **kwargs})
        request = httpx.Request(method, url)
        return httpx.Response(200, json=self.payload, request=request)


def test_candidate_profile_search_terms_are_used_for_discovery() -> None:
    profile_data = yaml.safe_load(Path("config/candidate_profile.yaml").read_text(encoding="utf-8"))
    profile = CandidateProfile.from_mapping(profile_data)

    terms = candidate_search_terms(profile, limit=4)

    assert profile.target_titles
    assert "data scientist" in profile.search_terms
    assert len(terms) == 4
    assert any("data scientist" in term.casefold() for term in terms)
    assert any("machine learning" in term.casefold() for term in terms)
    assert any("ai engineer" in term.casefold() or "llm" in term.casefold() for term in terms)
    assert any("data engineer" in term.casefold() for term in terms)


def test_registry_sources_become_ready_when_their_credentials_are_present(monkeypatch) -> None:
    monkeypatch.setenv("ADZUNA_APP_ID", "test-app-id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "test-app-key")
    monkeypatch.setenv("FINDWORK_API_KEY", "test-findwork-key")
    monkeypatch.setenv("REED_API_KEY", "test-reed-key")
    monkeypatch.delenv("ARBEITNOW_API", raising=False)
    monkeypatch.delenv("FINDWORK_LINK", raising=False)

    sources, _ = load_registry(Path("config/sources.yaml"))
    by_name = {source.name: source for source in sources}

    assert by_name["arbeitnow"].request_ready is True
    assert by_name["arbeitnow"].url == "https://www.arbeitnow.com/api/job-board-api"
    assert by_name["findwork"].request_ready is True
    assert by_name["findwork"].url == "https://findwork.dev/api/jobs/"
    assert by_name["reed"].request_ready is True
    assert by_name["adzuna"].request_ready is True


def test_optional_endpoint_variables_override_but_are_not_required(monkeypatch) -> None:
    monkeypatch.setenv("FINDWORK_API_KEY", "test-findwork-key")
    monkeypatch.setenv("FINDWORK_LINK", "https://findwork.dev/api/jobs/?source=test")
    monkeypatch.setenv("ARBEITNOW_API", "https://www.arbeitnow.com/api/job-board-api")

    sources, _ = load_registry(Path("config/sources.yaml"))
    by_name = {source.name: source for source in sources}

    assert by_name["findwork"].request_ready is True
    assert by_name["findwork"].url.endswith("?source=test")
    assert by_name["arbeitnow"].request_ready is True


def test_findwork_scraper_uses_profile_role_terms_in_search_parameter(monkeypatch) -> None:
    monkeypatch.setenv("FINDWORK_API_KEY", "test-findwork-token")
    source = SourceConfig(
        name="findwork",
        type="json",
        url="https://findwork.dev/api/jobs/",
        adapter="findwork",
        enabled=True,
        policy_status="owner_approved",
        profile_query={"target": "params", "param": "search", "max_queries": 4},
        auth={"kind": "header", "env": "FINDWORK_API_KEY", "header": "Authorization", "prefix": "Token "},
    )
    http = _MockHttp({"results": [{
        "role": "Data Scientist",
        "company_name": "Example",
        "url": "https://findwork.dev/jobs/1",
        "text": "Python, SQL and machine learning",
    }]})

    jobs = asyncio.run(RssJsonScraper(http).scrape(
        source,
        search_terms=("data scientist", "machine learning engineer"),
    ))

    assert len(jobs) == 2
    assert [call["params"]["search"] for call in http.calls] == [
        "data scientist", "machine learning engineer",
    ]
    assert http.calls[0]["headers"]["Authorization"] == "Token test-findwork-token"


def test_reed_adapter_accepts_top_level_list_response() -> None:
    source = SourceConfig(
        name="reed", type="json", url="https://www.reed.co.uk/api/1.0/search", adapter="reed"
    )
    jobs = parse_json_jobs([{
        "jobTitle": "Senior Data Engineer",
        "employerName": "Example Ltd",
        "jobUrl": "https://www.reed.co.uk/jobs/123",
        "jobDescription": "Python, SQL, Spark",
        "locationName": "London",
        "date": "2026-12-20T00:00:00Z",
    }], source)

    assert len(jobs) == 1
    assert jobs[0].title == "Senior Data Engineer"
    assert jobs[0].company == "Example Ltd"
    assert jobs[0].url == "https://www.reed.co.uk/jobs/123"


def test_settings_load_packaged_configuration_ini_when_repo_root_file_is_absent(monkeypatch) -> None:
    monkeypatch.delenv("OCCUPY_CONFIG_FILE", raising=False)
    settings = Settings.from_env(root_dir=Path.cwd())

    assert settings.config_file.name == "configuration.ini"
    assert settings.config_file.parent.name == "configs"
    assert "owner_approved" in settings.source_defaults.allowed_policy_states


def test_careerjet_secret_ip_and_referer_are_loaded_but_policy_gate_stays_closed(monkeypatch) -> None:
    monkeypatch.setenv("CAREERJET_API_KEY", "test-careerjet-key")
    monkeypatch.setenv("CAREERJET_USER_IP", "203.0.113.20")
    monkeypatch.setenv("CAREERJET_REFERER", "https://example.test/jobs")

    sources, _ = load_registry(Path("config/sources.yaml"))
    careerjet = next(source for source in sources if source.name == "careerjet")

    assert careerjet.missing_environment == ()
    assert careerjet.params["user_ip"] == "203.0.113.20"
    assert careerjet.headers["Referer"] == "https://example.test/jobs"
    assert careerjet.enabled is False
    assert careerjet.request_ready is False
    assert careerjet.policy_status == "review_required"


def test_workflow_maps_careerjet_ip_secret_and_scheduler_targets_vllm_notebook() -> None:
    workflow = Path(".github/workflows/ingest.yml").read_text(encoding="utf-8")
    runner = Path("notebooks/scheduling/run_colab.py").read_text(encoding="utf-8")
    shell = Path("notebooks/scheduling/run_colab.sh").read_text(encoding="utf-8")
    powershell = Path("notebooks/scheduling/setup_scheduler.ps1").read_text(encoding="utf-8")

    assert workflow.count("secrets.CAREERJET_USER_IP || vars.CAREERJET_USER_IP") == 2
    assert "CANDIDATE_PROFILE_FILE: config/candidate_profile.yaml" in workflow
    assert '"ooccupy_agentic_vllm.ipynb"' in runner
    assert ':-ooccupy_agentic_vllm.ipynb' in shell
    assert "COLAB_NOTEBOOK_FILE='ooccupy_agentic_vllm.ipynb'" in powershell

    notebook = json.loads(Path("notebooks/ooccupy_agentic_vllm.ipynb").read_text(encoding="utf-8"))
    code_cells = [
        "".join(cell.get("source", []))
        for cell in notebook["cells"]
        if cell.get("cell_type") == "code"
    ]
    assert any("TUNNEL_ORDER = 'ngrok,zrok,cloudflare'" in cell for cell in code_cells)
    assert any("DEFAULT_TUNNEL_ORDER   = ['ngrok', 'zrok', 'cloudflare']" in cell for cell in code_cells)
    assert any("priority_order   = ('ngrok', 'zrok', 'cloudflare')" in cell for cell in code_cells)


class _SequenceMockHttp(_MockHttp):
    def __init__(self, payloads: list[Any]) -> None:
        self.payloads = payloads
        self.calls: list[dict[str, Any]] = []

    def request_count(self, _tag: str) -> int:
        return len(self.calls)

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"method": method, "url": url, **kwargs})
        payload = self.payloads[min(len(self.calls) - 1, len(self.payloads) - 1)]
        request = httpx.Request(method, url)
        return httpx.Response(200, json=payload, request=request)


def test_himalayas_uses_indonesia_country_query_and_profile_search(monkeypatch: pytest.MonkeyPatch) -> None:
    sources, _ = load_registry(Path("config/sources.yaml"))
    source = next(item for item in sources if item.name == "himalayas")
    http = _MockHttp({"jobs": [{
        "title": "Senior Data Scientist", "companyName": "Example", "guid": "/jobs/123",
        "applicationLink": "https://himalayas.app/jobs/apply/123",
        "description": "Python SQL machine learning", "locationRestrictions": [{"alpha2": "ID", "name": "Indonesia"}],
    }]})

    jobs = asyncio.run(RssJsonScraper(http).scrape(source, search_terms=("senior data scientist",)))

    assert jobs
    assert len(http.calls) == 2  # bounded two-page search; the fixture returns one row per page
    assert all(call["params"]["country"] == "ID" for call in http.calls)
    assert all(call["params"]["q"] == "senior data scientist" for call in http.calls)
    assert [call["params"]["page"] for call in http.calls] == [1, 2]


def test_jobicy_uses_worldwide_geo_profile_tags_and_cursor_pagination() -> None:
    sources, _ = load_registry(Path("config/sources.yaml"))
    source = next(item for item in sources if item.name == "jobicy-api")
    row = {
        "id": 123, "jobTitle": "Senior AI Engineer", "companyName": "Example AI",
        "url": "https://jobicy.com/jobs/123", "jobDescription": "Python, LLM, ML",
        "pubDate": "2026-12-20", "jobGeo": "Anywhere",
    }
    http = _SequenceMockHttp([
        {"jobs": [row], "nextCursor": "next-page-token"},
        {"jobs": [dict(row, id=124, url="https://jobicy.com/jobs/124")], "nextCursor": None},
    ])

    jobs = asyncio.run(RssJsonScraper(http).scrape(
        source, search_terms=("machine learning engineer", "ai engineer"),
    ))

    assert len(jobs) == 2
    first_params = http.calls[0]["params"]
    second_params = http.calls[1]["params"]
    assert first_params["geo"] == "apac,anywhere"
    assert first_params["tag"] == "machine learning engineer,ai engineer"
    assert "cursor" not in first_params
    assert second_params["cursor"] == "next-page-token"


def test_jooble_uses_regional_secret_url_post_body_and_daily_safe_pagination(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOOBLE_API_URL", "https://id.jooble.org/api/test-key-do-not-log")
    sources, _ = load_registry(Path("config/sources.yaml"))
    source = next(item for item in sources if item.name == "jooble")
    rows = [{
        "id": index, "title": "Senior Data Scientist", "company": "Example",
        "link": f"https://id.jooble.org/jdp/{index}", "snippet": "Remote Python and SQL",
        "location": "Indonesia", "updated": "2026-12-21T00:00:00Z",
    } for index in range(50)]
    http = _MockHttp({"totalCount": 100, "jobs": rows})

    jobs = asyncio.run(RssJsonScraper(http).scrape(source, search_terms=("data scientist",)))

    assert len(jobs) == 100
    assert len(http.calls) == 2
    assert http.calls[0]["method"] == "POST"
    assert http.calls[0]["url"] == "https://id.jooble.org/api/test-key-do-not-log"
    assert [call["json_body"]["page"] for call in http.calls] == [1, 2]
    assert all(call["json_body"]["location"] == "Indonesia" for call in http.calls)
    assert all(call["json_body"]["keywords"] == "remote data scientist" for call in http.calls)
    assert all("page" not in call["params"] for call in http.calls)
