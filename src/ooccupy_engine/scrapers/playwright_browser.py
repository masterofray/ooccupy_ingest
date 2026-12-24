#!/usr/bin/env python3
"""Policy-respecting Playwright ingestion for explicitly configured public job pages.

The browser collector is intentionally separate from API/RSS adapters. It does not
solve CAPTCHAs, hide automation, rotate identities, bypass access controls, or follow
links to arbitrary hosts. A challenge/login/access-denied page is reported as
NEEDS_HUMAN and the source is not retried through evasion techniques.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from ..configs import SourceConfig, logger
from ..core import RawJob
from ..utils import redact_secrets
from .metadata import _record
from .rss_json import _has_recent_key
from ..utils.http_retry import parse_retry_after


class PlaywrightUnavailableError(RuntimeError):
    """Raised when the optional Playwright package or browser is unavailable."""


class BrowserNeedsHumanError(RuntimeError):
    """Raised when a page requires human review or blocks automated access."""


class BrowserHttpError(RuntimeError):
    """A browser navigation failed with a non-human HTTP status after bounded retries."""

    def __init__(self, status_code: int, message: str, retry_after_sec: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_sec = retry_after_sec


_BLOCK_PATTERNS = (
    re.compile(r"verify (?:that )?you are human", re.I),
    re.compile(r"unusual traffic", re.I),
    re.compile(r"access denied", re.I),
    re.compile(r"automated quer(?:y|ies)", re.I),
    re.compile(r"temporarily blocked", re.I),
    re.compile(r"checking your browser", re.I),
    re.compile(r"enable javascript and cookies to continue", re.I),
    re.compile(r"security verification", re.I),
    re.compile(r"please complete the captcha", re.I),
    re.compile(r"sign in to continue", re.I),
)


def _host_allowed(url: str, allowed_hosts: list[str]) -> bool:
    host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    if not host:
        return False
    for allowed in allowed_hosts:
        candidate = str(allowed).casefold().strip().rstrip(".")
        if candidate and (host == candidate or host.endswith(f".{candidate}")):
            return True
    return False


def _is_human_wall(text: str, *, status_code: int | None = None, captcha_selector_found: bool = False) -> str | None:
    if status_code in {401, 403, 407}:
        return f"site returned HTTP {status_code}; human review required for access restriction"
    if captcha_selector_found:
        return "CAPTCHA or human-verification widget detected"
    normalized = text[:30_000]
    for pattern in _BLOCK_PATTERNS:
        if pattern.search(normalized):
            return f"human verification or access wall detected ({pattern.pattern})"
    return None


def _iter_job_postings(value: Any) -> list[dict[str, Any]]:
    """Extract schema.org JobPosting objects from JSON-LD payloads."""
    found: list[dict[str, Any]] = []
    if isinstance(value, list):
        for item in value:
            found.extend(_iter_job_postings(item))
    elif isinstance(value, dict):
        raw_type = value.get("@type")
        types = raw_type if isinstance(raw_type, list) else [raw_type]
        if any(str(item).casefold().rstrip("/").endswith("jobposting") for item in types if item):
            found.append(value)
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in value:
                found.extend(_iter_job_postings(value[key]))
            # ItemListElement sometimes wraps the posting in an item property.
        if isinstance(value.get("item"), dict):
            found.extend(_iter_job_postings(value["item"]))
    return found


def _jsonld_jobs_from_texts(texts: list[str]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for raw_text in texts:
        try:
            payload = json.loads(raw_text)
        except (json.JSONDecodeError, TypeError):
            continue
        records.extend(_iter_job_postings(payload))
    # JSON-LD graphs can repeat a posting at multiple levels.
    unique: dict[str, dict[str, Any]] = {}
    for row in records:
        key = str(row.get("url") or row.get("identifier") or row.get("title") or id(row))
        unique.setdefault(key, row)
    return list(unique.values())


def _jsonld_location(row: dict[str, Any]) -> str | None:
    locations = row.get("jobLocation")
    if not isinstance(locations, list):
        locations = [locations]
    rendered: list[str] = []
    for location in locations:
        if not isinstance(location, dict):
            continue
        address = location.get("address")
        if isinstance(address, dict):
            parts = [address.get(key) for key in ("addressLocality", "addressRegion", "addressCountry")]
            text = ", ".join(str(part).strip() for part in parts if part)
            if text:
                rendered.append(text)
    requirements = row.get("applicantLocationRequirements")
    if isinstance(requirements, list):
        rendered.extend(
            str(item.get("name")) for item in requirements
            if isinstance(item, dict) and item.get("name")
        )
    elif isinstance(requirements, dict) and requirements.get("name"):
        rendered.append(str(requirements["name"]))
    return "; ".join(dict.fromkeys(rendered)) or None


def _raw_from_jsonld(row: dict[str, Any], page_url: str) -> dict[str, Any]:
    organization = row.get("hiringOrganization")
    company = organization.get("name") if isinstance(organization, dict) else organization
    url = row.get("url") or page_url
    remote_type = str(row.get("jobLocationType") or "").upper()
    requirements = row.get("applicantLocationRequirements")
    restriction_names: list[str] = []
    if isinstance(requirements, list):
        restriction_names = [str(item.get("name")) for item in requirements if isinstance(item, dict) and item.get("name")]
    elif isinstance(requirements, dict) and requirements.get("name"):
        restriction_names = [str(requirements["name"])]
    return {
        "title": row.get("title"),
        "company": company,
        "url": urljoin(page_url, str(url)),
        "description": row.get("description") or row.get("responsibilities"),
        "datePosted": row.get("datePosted"),
        "location": _jsonld_location(row),
        "jobLocationType": remote_type,
        "applicantLocationRequirements": requirements,
        "candidate_locations": restriction_names,
    }


class PlaywrightScraper:
    """Fetch explicitly allowed public listing pages using standard Playwright."""

    def __init__(
        self,
        artifacts_dir: Path,
        *,
        retries: int = 2,
        transient_cooldown_sec: int = 1_800,
        permanent_cooldown_sec: int = 21_600,
    ) -> None:
        self.artifacts_dir = artifacts_dir
        self.last_metrics: list[dict[str, Any]] = []
        self.retries = max(0, min(3, int(retries)))
        self.transient_cooldown_sec = max(0, int(transient_cooldown_sec))
        self.permanent_cooldown_sec = max(60, int(permanent_cooldown_sec))

    async def scrape_many(
        self,
        sources: list[SourceConfig],
        recent_keys: set[tuple[str, str]] | None = None,
    ) -> tuple[list[RawJob], list[dict[str, str]], list[dict[str, Any]]]:
        enabled = [source for source in sources if source.request_ready and source.type == "playwright"]
        if not enabled:
            return [], [], []
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # pragma: no cover - covered with import mocking
            message = "Playwright is not installed; install with `uv sync --extra browser`"
            return [], [{"source": source.name, "error": message} for source in enabled], [
                {"source": source.name, "status": "failure", "item_count": 0, "error": message}
                for source in enabled
            ]

        jobs: list[RawJob] = []
        errors: list[dict[str, str]] = []
        metrics: list[dict[str, Any]] = []
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)

        async with async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch(headless=True)
            except Exception as exc:
                message = f"Playwright Chromium could not start: {type(exc).__name__}"
                return [], [{"source": source.name, "error": message} for source in enabled], [
                    {"source": source.name, "status": "failure", "item_count": 0, "error": message}
                    for source in enabled
                ]
            try:
                for source in enabled:
                    started = time.perf_counter()
                    source_jobs: list[RawJob] = []
                    try:
                        rows, http_status, page_url = await self._read_source(browser, source)
                        for row in rows:
                            raw_url = str(row.get("url") or "").strip()
                            if not raw_url.startswith(("http://", "https://")):
                                continue
                            job = _record(
                                raw=row,
                                source=source,
                                title=row.get("title"),
                                company=row.get("company"),
                                url=raw_url,
                                apply_url=row.get("apply_url") or raw_url,
                                description=row.get("description"),
                                published_at=row.get("published_at"),
                                location=row.get("location"),
                                extra_meta=row.get("extra_meta"),
                            )
                            if job is not None:
                                source_jobs.append(job)
                        if recent_keys:
                            source_jobs = [job for job in source_jobs if not _has_recent_key(job, recent_keys)]
                        jobs.extend(source_jobs)
                        metrics.append({
                            "source": source.name,
                            "status": "success" if source_jobs else "empty",
                            "item_count": len(source_jobs),
                            "http_status": http_status,
                            "latency_ms": int((time.perf_counter() - started) * 1000),
                        })
                    except BrowserNeedsHumanError as exc:
                        reason = str(exc)
                        errors.append({"source": source.name, "error": reason})
                        metrics.append({
                            "source": source.name,
                            "status": "needs_human",
                            "item_count": 0,
                            "error": reason,
                            "failure_class": "access_denied",
                            "circuit_cooldown_sec": self.permanent_cooldown_sec,
                            "latency_ms": int((time.perf_counter() - started) * 1000),
                        })
                    except BrowserHttpError as exc:
                        reason = str(exc)
                        errors.append({"source": source.name, "error": reason})
                        metrics.append({
                            "source": source.name,
                            "status": "failure",
                            "item_count": 0,
                            "http_status": exc.status_code,
                            "failure_class": "transient_http" if exc.status_code in {408, 425, 429} or exc.status_code >= 500 else "permanent_http",
                            "circuit_cooldown_sec": min(
                                604_800,
                                max(self.transient_cooldown_sec, exc.retry_after_sec or 0)
                                if exc.status_code in {408, 425, 429} or exc.status_code >= 500
                                else self.permanent_cooldown_sec,
                            ),
                            "error": reason,
                            "latency_ms": int((time.perf_counter() - started) * 1000),
                        })
                    except Exception as exc:
                        # Browser exceptions can embed full request URLs, cookies, or
                        # redirect locations. Keep diagnostics useful without retaining
                        # those provider-controlled strings.
                        reason = (
                            f"Playwright source failed ({type(exc).__name__}); "
                            "inspect the source host, allowed-host configuration, and screenshot artifact."
                        )
                        errors.append({"source": source.name, "error": reason})
                        metrics.append({
                            "source": source.name,
                            "status": "failure",
                            "item_count": 0,
                            "error": reason,
                            "failure_class": "browser_error",
                            "circuit_cooldown_sec": self.transient_cooldown_sec,
                            "latency_ms": int((time.perf_counter() - started) * 1000),
                        })
                        logger.warning("Playwright source failed: %s (%s)", source.name, type(exc).__name__)
            finally:
                await browser.close()

        self.last_metrics = metrics
        return jobs, errors, metrics

    async def _read_source(self, browser: Any, source: SourceConfig) -> tuple[list[dict[str, Any]], int | None, str]:
        """Read a bounded number of same-host listing pages without bypassing controls."""
        config = source.browser_config if isinstance(source.browser_config, dict) else {}
        allowed_hosts = config.get("allowed_hosts")
        if not isinstance(allowed_hosts, list) or not allowed_hosts:
            raise ValueError("browser_config.allowed_hosts must explicitly list permitted hostnames")
        if not _host_allowed(source.url, allowed_hosts):
            raise ValueError("source URL host is not in browser_config.allowed_hosts")

        context = await browser.new_context(
            locale=str(config.get("locale", "en-US")),
            accept_downloads=False,
        )
        page = await context.new_page()
        timeout_ms = max(5_000, min(60_000, int(config.get("navigation_timeout_ms", 25_000))))
        max_pages = max(1, min(5, int(config.get("max_pages", 1))))
        max_scrolls = max(0, min(8, int(config.get("max_scrolls", 2))))
        pause_ms = max(0, min(3_000, int(config.get("scroll_pause_ms", 700))))
        rows: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        last_status: int | None = None
        final_url = source.url
        current_url = source.url
        try:
            for page_number in range(max_pages):
                response = await self._goto_with_retry(page, current_url, timeout_ms)
                status = response.status if response is not None else None
                last_status = status
                if not _host_allowed(page.url, allowed_hosts):
                    raise BrowserNeedsHumanError("navigation redirected outside the configured host allowlist")

                body_text = ""
                try:
                    body_text = (await page.locator("body").inner_text(timeout=5_000))[:30_000]
                except Exception:
                    pass
                captcha_selector = str(config.get("captcha_selector", "iframe[src*='captcha'], [data-sitekey], .g-recaptcha, #captcha"))
                captcha_found = False
                try:
                    captcha_found = await page.locator(captcha_selector).count() > 0
                except Exception:
                    pass
                blocker = _is_human_wall(body_text, status_code=status, captcha_selector_found=captcha_found)
                if blocker:
                    screenshot_name = re.sub(r"[^a-zA-Z0-9_.-]+", "-", source.name)[:80]
                    screenshot = self.artifacts_dir / f"playwright-needs-human-{screenshot_name}.png"
                    try:
                        await page.screenshot(path=str(screenshot), full_page=True, timeout=10_000)
                    except Exception:
                        screenshot = None
                    suffix = f"; screenshot={screenshot}" if screenshot else ""
                    raise BrowserNeedsHumanError(f"{blocker}{suffix}")
                if status is not None and status >= 400:
                    raise RuntimeError(f"listing page returned HTTP {status}")

                for _ in range(max_scrolls):
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    if pause_ms:
                        await page.wait_for_timeout(pause_ms)
                    new_text = ""
                    try:
                        new_text = (await page.locator("body").inner_text(timeout=3_000))[:30_000]
                    except Exception:
                        pass
                    blocker = _is_human_wall(new_text)
                    if blocker:
                        raise BrowserNeedsHumanError(blocker)

                page_rows = await self._extract_rows(page, source, config)
                for row in page_rows:
                    row_url = str(row.get("url") or "").strip()
                    if row_url and row_url not in seen_urls:
                        seen_urls.add(row_url)
                        rows.append(row)

                final_url = page.url
                next_selector = str(config.get("next_page_selector") or "").strip()
                if not next_selector or page_number + 1 >= max_pages:
                    break
                next_link = page.locator(next_selector).first
                try:
                    if await next_link.count() == 0:
                        break
                    href = await next_link.get_attribute("href")
                except Exception:
                    href = None
                if not href:
                    # We only follow explicit same-host href links. Buttons/forms are not
                    # clicked because they can cause unbounded or opaque navigation.
                    break
                next_url = urljoin(page.url, href)
                if urlsplit(next_url).scheme not in {"http", "https"} or not _host_allowed(next_url, allowed_hosts):
                    raise BrowserNeedsHumanError("next-page link leaves the configured host allowlist")
                if next_url == current_url:
                    break
                current_url = next_url
                if pause_ms:
                    await page.wait_for_timeout(max(500, pause_ms))

            max_items = max(1, min(250, int(config.get("max_items", 100))))
            return rows[:max_items], last_status, final_url
        finally:
            await context.close()

    async def _goto_with_retry(self, page: Any, url: str, timeout_ms: int) -> Any:
        """Retry only bounded navigation timeouts and transient HTTP statuses.

        Access walls (401/403, CAPTCHA, login, bot checks) are surfaced immediately.
        No alternate browser identity, proxy rotation, or bypass is attempted.
        """
        transient_statuses = {408, 425, 429}
        for attempt in range(self.retries + 1):
            try:
                response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception as exc:
                message = str(exc).casefold()
                transient_navigation = (
                    type(exc).__name__ == "TimeoutError"
                    or any(token in message for token in (
                        "net::err_timed_out", "net::err_connection_reset",
                        "net::err_connection_refused", "net::err_network_changed",
                        "net::err_name_not_resolved", "net::err_connection_closed",
                        "net::err_address_unreachable", "navigation timeout",
                        "timeout exceeded",
                    ))
                )
                if not transient_navigation or attempt >= self.retries:
                    raise
                delay = min(30.0, (2 ** attempt) + random.uniform(0.0, 0.5))
                await asyncio.sleep(delay)
                continue

            status = response.status if response is not None else None
            if status is None:
                return response
            # Inspect the visible page before retrying a rate-limit response;
            # a CAPTCHA/access wall must stop rather than be retried.
            try:
                body_text = (await page.locator("body").inner_text(timeout=2_000))[:30_000]
                wall_reason = _is_human_wall(body_text, status_code=status)
                if wall_reason:
                    raise BrowserNeedsHumanError(wall_reason)
            except BrowserNeedsHumanError:
                raise
            except Exception:
                pass

            retryable = status in transient_statuses or (500 <= status <= 599 and status not in {501, 505, 511})
            if retryable:
                if attempt >= self.retries:
                    raise BrowserHttpError(status, f"listing page returned transient HTTP {status} after bounded retries")
                retry_after = parse_retry_after(response.headers.get("Retry-After"))
                if retry_after is not None and retry_after > 120.0:
                    raise BrowserHttpError(
                        status,
                        f"listing page returned HTTP {status}; provider Retry-After exceeds bounded in-run wait",
                        retry_after_sec=min(604_800, int(retry_after)),
                    )
                delay = retry_after if retry_after is not None else min(30.0, (2 ** attempt) + random.uniform(0.0, 0.5))
                await asyncio.sleep(delay)
                continue
            if status >= 400 and status not in {401, 403, 407}:
                raise BrowserHttpError(status, f"listing page returned permanent HTTP {status}")
            return response
        raise RuntimeError("browser navigation retry loop ended unexpectedly")

    async def _extract_rows(self, page: Any, source: SourceConfig, config: dict[str, Any]) -> list[dict[str, Any]]:
        scripts = await page.locator("script[type='application/ld+json']").all_text_contents()
        jsonld_rows = _jsonld_jobs_from_texts(scripts)
        rows: list[dict[str, Any]] = []
        for posting in jsonld_rows:
            row = _raw_from_jsonld(posting, page.url)
            job_location_type = str(row.get("jobLocationType") or "").upper()
            row["extra_meta"] = {
                "provider_remote_flag": job_location_type == "TELECOMMUTE",
                "worldwide_eligibility": not bool(row.get("candidate_locations")),
                "candidate_locations": row.get("candidate_locations", []),
                "structured_data_type": "schema.org/JobPosting",
            }
            rows.append(row)

        card_selector = str(config.get("card_selector") or "").strip()
        if card_selector:
            cards = page.locator(card_selector)
            count = min(await cards.count(), max(1, min(250, int(config.get("max_items", 100)))))
            for index in range(count):
                card = cards.nth(index)
                row: dict[str, Any] = {}
                selectors = {
                    "title": config.get("title_selector") or source.title_selector,
                    "company": config.get("company_selector") or source.company_selector,
                    "link": config.get("link_selector") or source.link_selector,
                    "description": config.get("description_selector") or source.desc_selector,
                    "location": config.get("location_selector"),
                    "published_at": config.get("published_selector"),
                }
                for name, selector in selectors.items():
                    if not selector:
                        continue
                    locator = card.locator(str(selector)).first
                    try:
                        if name == "link":
                            value = await locator.get_attribute("href")
                            row["url"] = urljoin(page.url, value) if value else None
                        elif name == "published_at":
                            value = await locator.get_attribute("datetime")
                            if not value:
                                value = await locator.inner_text(timeout=2_000)
                            row[name] = value
                        else:
                            row[name] = await locator.inner_text(timeout=2_000)
                    except Exception:
                        row[name] = None
                if row.get("title") and row.get("url"):
                    row["apply_url"] = row["url"]
                    row["extra_meta"] = {"browser_extracted": True}
                    rows.append(row)
        return rows


__all__ = [
    "BrowserNeedsHumanError",
    "PlaywrightScraper",
    "PlaywrightUnavailableError",
    "_host_allowed",
    "_is_human_wall",
    "_iter_job_postings",
    "_jsonld_jobs_from_texts",
]
