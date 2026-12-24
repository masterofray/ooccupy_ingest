from __future__ import annotations

import pytest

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


def test_playwright_403_stops_as_human_review_without_retry(tmp_path) -> None:
    import asyncio
    from types import SimpleNamespace
    from ooccupy_engine.scrapers.playwright_browser import BrowserNeedsHumanError, PlaywrightScraper

    calls = 0

    class BodyLocator:
        async def inner_text(self, timeout=None):
            return "Ordinary page body"

    class Page:
        def locator(self, _selector):
            return BodyLocator()

        async def goto(self, _url, **_kwargs):
            nonlocal calls
            calls += 1
            return SimpleNamespace(status=403, headers={})

    scraper = PlaywrightScraper(tmp_path, retries=3)
    with pytest.raises(BrowserNeedsHumanError):
        asyncio.run(scraper._goto_with_retry(Page(), "https://careers.example.test/jobs", 10_000))
    assert calls == 1


def test_playwright_429_retry_after_is_respected_and_long_delay_is_deferred(tmp_path, monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace
    from ooccupy_engine.scrapers.playwright_browser import BrowserHttpError, PlaywrightScraper

    calls = 0
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    class BodyLocator:
        async def inner_text(self, timeout=None):
            return "Ordinary page body"

    class RetryPage:
        def locator(self, _selector):
            return BodyLocator()

        async def goto(self, _url, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return SimpleNamespace(status=429, headers={"Retry-After": "4"})
            return SimpleNamespace(status=200, headers={})

    scraper = PlaywrightScraper(tmp_path, retries=2)
    response = asyncio.run(scraper._goto_with_retry(RetryPage(), "https://careers.example.test/jobs", 10_000))
    assert response.status == 200
    assert calls == 2
    assert sleeps == [4.0]

    calls = 0
    sleeps.clear()

    class LongRetryPage:
        def locator(self, _selector):
            return BodyLocator()

        async def goto(self, _url, **_kwargs):
            nonlocal calls
            calls += 1
            return SimpleNamespace(status=429, headers={"Retry-After": "3600"})

    with pytest.raises(BrowserHttpError) as caught:
        asyncio.run(scraper._goto_with_retry(LongRetryPage(), "https://careers.example.test/jobs", 10_000))
    assert caught.value.retry_after_sec == 3600
    assert calls == 1
    assert sleeps == []


def test_selenium_access_wall_is_permanent_but_timeout_is_retryable() -> None:
    pytest.importorskip("selenium")
    from selenium.common.exceptions import TimeoutException
    from ooccupy_engine.selenium.exceptions import AccessWallError
    from ooccupy_engine.selenium.retry_utils import _is_transient_selenium_exception

    assert _is_transient_selenium_exception(TimeoutException("navigation timeout"))
    assert not _is_transient_selenium_exception(AccessWallError("HTTP 403; human review required"))
