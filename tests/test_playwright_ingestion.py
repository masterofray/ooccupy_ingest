from __future__ import annotations

from ooccupy_engine.scrapers.playwright_browser import (
    _host_allowed,
    _is_human_wall,
    _iter_job_postings,
    _jsonld_jobs_from_texts,
)


def test_playwright_backend_recognizes_schema_org_url_type() -> None:
    payload = {
        "@context": "https://schema.org",
        "@type": "https://schema.org/JobPosting",
        "title": "Senior Data Scientist",
        "url": "https://careers.example.test/jobs/123",
    }
    assert _iter_job_postings(payload) == [payload]
    assert _jsonld_jobs_from_texts(['{"@type":"https://schema.org/JobPosting","title":"Engineer"}'])


def test_playwright_host_allowlist_matches_subdomains_but_not_lookalikes() -> None:
    allowed = ["careers.example.test"]
    assert _host_allowed("https://careers.example.test/jobs", allowed)
    assert _host_allowed("https://www.careers.example.test/jobs", allowed)
    assert not _host_allowed("https://careers.example.test.attacker.invalid/jobs", allowed)


def test_playwright_reports_captcha_and_login_walls_for_human_review() -> None:
    assert _is_human_wall("Please complete the CAPTCHA") is not None
    assert _is_human_wall("Sign in to continue") is not None
    assert _is_human_wall("ordinary job listing", status_code=403) is not None
    assert _is_human_wall("ordinary job listing") is None



def test_playwright_listing_pagination_stays_within_explicit_host_allowlist(tmp_path) -> None:
    import asyncio
    import json
    from types import SimpleNamespace
    from ooccupy_engine.configs import SourceConfig
    from ooccupy_engine.scrapers.playwright_browser import PlaywrightScraper

    payloads = {
        "https://careers.example.test/jobs": [{
            "@type": "https://schema.org/JobPosting", "title": "Data Scientist",
            "url": "https://careers.example.test/jobs/1", "hiringOrganization": {"name": "Acme"},
        }],
        "https://careers.example.test/jobs?page=2": [{
            "@type": "https://schema.org/JobPosting", "title": "ML Engineer",
            "url": "https://careers.example.test/jobs/2", "hiringOrganization": {"name": "Acme"},
        }],
    }

    class Locator:
        def __init__(self, page, selector: str):
            self.page = page
            self.selector = selector
            self.first = self

        async def inner_text(self, timeout=None):
            return "Public careers listing"

        async def count(self):
            if self.selector == "a.next":
                return 1 if self.page.url.endswith("/jobs") else 0
            return 0

        async def get_attribute(self, name):
            if self.selector == "a.next" and name == "href":
                return "?page=2"
            return None

        async def all_text_contents(self):
            return [json.dumps(row) for row in payloads[self.page.url]] if self.selector == "script[type='application/ld+json']" else []

    class Page:
        def __init__(self):
            self.url = ""

        async def goto(self, url, **kwargs):
            self.url = url
            return SimpleNamespace(status=200)

        def locator(self, selector):
            return Locator(self, selector)

        async def evaluate(self, *_args):
            return None

        async def wait_for_timeout(self, *_args):
            return None

        async def screenshot(self, **_kwargs):
            return None

    class Context:
        async def new_page(self):
            return Page()

        async def close(self):
            return None

    class Browser:
        async def new_context(self, **_kwargs):
            return Context()

    source = SourceConfig(
        name="fixture-careers", type="playwright", url="https://careers.example.test/jobs",
        enabled=True, policy_status="owner_approved",
        browser_config={
            "allowed_hosts": ["careers.example.test"],
            "max_pages": 2,
            "max_scrolls": 0,
            "next_page_selector": "a.next",
        },
    )
    rows, status, final_url = asyncio.run(PlaywrightScraper(tmp_path)._read_source(Browser(), source))

    assert [row["title"] for row in rows] == ["Data Scientist", "ML Engineer"]
    assert status == 200
    assert final_url == "https://careers.example.test/jobs?page=2"


def test_registry_supports_explicit_playwright_sources_and_host_config(tmp_path) -> None:
    from pathlib import Path
    from ooccupy_engine.configs import load_registry

    registry = tmp_path / "sources.yaml"
    registry.write_text("""
version: 2
sources:
  - name: test-career-page
    type: playwright
    url: https://careers.example.test/jobs
    enabled: true
    policy_status: owner_approved
    browser_config:
      allowed_hosts: [careers.example.test]
      max_pages: 2
      next_page_selector: a.next
""", encoding="utf-8")
    sources, _ = load_registry(registry)
    source = sources[0]
    assert source.type == "playwright"
    assert source.request_ready is True
    assert source.browser_config["allowed_hosts"] == ["careers.example.test"]
