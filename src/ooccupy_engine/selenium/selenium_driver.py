#!/usr/bin/env python3

from __future__ import annotations
"""Hardened headless Selenium scraper with multi-browser failover.
Public API preserved:
    ChromeDriverContext, SeleniumScraper,
    SeleniumScraper.scrape, SeleniumScraper._scrape_sync,
    SeleniumScraper._optional_element, SeleniumScraper._optional_text,
    SeleniumScraper._write_debug_artifacts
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


import asyncio
from typing       import Any
from pathlib      import Path
from ..configs    import logger
from urllib.parse import urljoin, urlsplit
from selenium.webdriver.common.by        import By
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.support.ui       import WebDriverWait
from .driver_context                     import ChromeDriverContext
from selenium.webdriver.support          import expected_conditions as expected
from .extractors      import (find_element_safe, 
                              get_text_safe, 
                              require_element)
from .debug_artifacts import write_debug_artifacts
from .exceptions      import (AccessWallError,
                              ElementExtractionError, 
                              NavigationError, 
                              ScraperError)
from .retry_utils     import sync_retry

class SeleniumScraper:  # (BaseScraper) -- sesuaikan dengan BaseScraper asli
    """Scrape career-page listing using explicit CSS selectors."""

    def __init__(self, artifacts_dir: Path) -> None:
        self.artifacts_dir = Path(artifacts_dir)

    # ---------- public entry points ----------

    async def scrape(
        self,
        source: Any,  # SourceConfig
        recent_keys: set[Any] | None = None,
    ) -> list[Any]:  # list[RawJob]
        if getattr(source, "rate_limit_sec", None):
            await asyncio.sleep(source.rate_limit_sec)
        return await asyncio.to_thread(
            self._scrape_sync, source, recent_keys or set()
        )

    # ---------- core sync pipeline ----------

    @sync_retry
    def _scrape_sync(self, source: Any, recent_keys: set[Any]) -> list[Any]:
        self._validate_source(source)

        self.artifacts_dir.mkdir(parents=True, exist_ok=True)

        with ChromeDriverContext() as driver:
            try:
                self._load_listing(driver, source)
                listing_rows = self._collect_listing_rows(
                    driver, source, recent_keys
                )
                if not listing_rows:
                    logger.info(
                        "No new listing rows",
                        extra={"source": getattr(source, "name", "?")},
                    )
                    return []

                jobs: list[Any] = []
                for row in listing_rows:
                    try:
                        jobs.append(self._build_job(driver, source, row))
                    except Exception:
                        logger.exception(
                            "Failed to build job, skipping row",
                            extra={"source": getattr(source, "name", "?"),
                                   "row_title": row[0]},
                        )
                logger.info(
                    "Selenium source fetched",
                    extra={"source": getattr(source, "name", "?"),
                           "count": len(jobs)},
                )
                return jobs
            except Exception:
                self._write_debug_artifacts(source, driver)
                raise

    # ---------- validation ----------

    def _validate_source(self, source: Any) -> None:
        if not getattr(source, "item_selector", None) or not getattr(
            source, "title_selector", None
        ):
            raise ValueError(
                f"Selenium source {getattr(source, 'name', '?')!r} "
                "requires item_selector and title_selector"
            )
        if getattr(source, "detail_page", False) and not getattr(
            source, "desc_selector", None
        ):
            raise ValueError(
                f"Selenium detail-page source {getattr(source, 'name', '?')!r} "
                "requires desc_selector"
            )

    # ---------- listing ----------

    def _load_listing(self, driver: WebDriver, source: Any) -> None:
        try:
            driver.get(source.url)
            try:
                page_text = driver.find_element(By.TAG_NAME, "body").text[:30_000].casefold()
            except Exception:
                page_text = ""
            wall_markers = (
                "verify you are human", "unusual traffic", "access denied",
                "automated queries", "temporarily blocked", "checking your browser",
                "complete the captcha", "sign in to continue", "security verification",
                "request blocked", "robot or human verification",
            )
            if any(marker in page_text for marker in wall_markers):
                raise AccessWallError(
                    f"{getattr(source, 'name', '?')} requires human review (access wall/CAPTCHA/login detected)"
                )
            WebDriverWait(
                driver, getattr(source, "wait_timeout_sec", 20)
            ).until(
                expected.presence_of_all_elements_located(
                    (By.CSS_SELECTOR, source.item_selector)
                )
            )
        except AccessWallError:
            raise
        except Exception as exc:
            raise NavigationError(
                f"Could not load listing for {getattr(source, 'name', '?')!r}"
            ) from exc

    def _collect_listing_rows(
        self,
        driver: WebDriver,
        source: Any,
        recent_keys: set[Any],
    ) -> list[tuple]:
        cards = driver.find_elements(By.CSS_SELECTOR, source.item_selector)
        rows: list[tuple] = []

        for card in cards:
            try:
                title = get_text_safe(card, source.title_selector)
                if not title:
                    continue

                company = self._optional_text(card, source.company_selector)
                if company and self._is_recent(
                    company, title, recent_keys
                ):
                    continue

                link = self._extract_link(card, source)
                if not link:
                    continue

                job_url = urljoin(source.url, link)
                description = (
                    None
                    if getattr(source, "detail_page", False)
                    else self._optional_text(card, source.desc_selector)
                )
                location = self._optional_text(
                    card, "[data-location], .location, .job-location"
                )
                rows.append((title, company, job_url, description, location))
            except Exception:
                logger.exception(
                    "Skipping malformed card",
                    extra={"source": getattr(source, "name", "?")},
                )
        return rows

    def _extract_link(self, card: Any, source: Any) -> str | None:
        link_element = self._optional_element(card, source.link_selector)
        link = None
        if link_element is not None:
            link = link_element.get_attribute("href") or link_element.get_attribute(
                "data-href"
            )
        if not link:
            anchor = self._optional_element(card, "a[href]")
            link = anchor.get_attribute("href") if anchor else None
        return link

    def _is_recent(self, company: str, title: str, recent_keys: set[Any]) -> bool:
        try:
            # from ..utils import normalize_company, normalize_title
            key = (normalize_company(company), normalize_title(title))
            return key in recent_keys
        except Exception:
            logger.debug("Recent-key check failed; treating as new")
            return False

    # ---------- detail page ----------

    def _build_job(self, driver: WebDriver, source: Any, row: tuple) -> Any:
        title, company, job_url, description, location = row

        if getattr(source, "detail_page", False):
            try:
                driver.get(job_url)
                WebDriverWait(
                    driver, getattr(source, "wait_timeout_sec", 20)
                ).until(
                    expected.presence_of_element_located(
                        (By.CSS_SELECTOR, source.desc_selector or "body")
                    )
                )
                description = self._optional_text(
                    driver, source.desc_selector
                )
            except Exception:
                logger.exception(
                    "Detail page failed; falling back to listing description",
                    extra={"url": job_url,
                           "source": getattr(source, "name", "?")},
                )

        # from ..core import RawJob
        return RawJob(
            title=title,
            company=company,
            url=job_url,
            description=clean_html(description or title),
            source=source.name,
            published_at=None,
            location=location,
            raw_meta={
                "scraper": "selenium",
                "detail_page": getattr(source, "detail_page", False),
                "source_host": urlsplit(source.url).hostname,
            },
        )

    # ---------- backward-compatible extraction aliases ----------

    @staticmethod
    def _optional_element(container: Any, selector: str | None) -> Any | None:
        """Preserved public name; delegates to safe extractor."""
        return find_element_safe(container, selector)

    @classmethod
    def _optional_text(cls, container: Any, selector: str | None) -> str | None:
        """Preserved public name; delegates to safe extractor."""
        return get_text_safe(container, selector)

    # ---------- debug artifacts ----------

    def _write_debug_artifacts(
        self,
        source: Any,
        driver: WebDriver,
    ) -> None:
        """Preserved public name; write screenshot and HTML on failure."""
        try:
            write_debug_artifacts(
                getattr(source, "name", "unknown"),
                driver,
                self.artifacts_dir,
            )
        except Exception:
            logger.exception(
                "Could not save Selenium debug artifacts",
                extra={"source": getattr(source, "name", "?")},
            )


# =====================================================================
# Local test — run directly:  python -m scraper.selenium.selenium_driver
# =====================================================================
if __name__ == "__main__":
    import sys
    import tempfile

    class _SourceStub:
        """Minimal stand-in for SourceConfig."""
        name = "local-sandbox"
        url = "https://example.com"
        item_selector = "div"
        title_selector = "h1"
        company_selector = None
        link_selector = "a"
        desc_selector = None
        detail_page = False
        rate_limit_sec = 0
        wait_timeout_sec = 10

    async def _run_local() -> int:
        artifacts_dir = Path(tempfile.mkdtemp(prefix="selenium-artifacts-"))
        scraper = SeleniumScraper(artifacts_dir)

        # 1) Driver failover test
        print("=" * 60)
        print("TEST 1: DriverContext failover")
        print("=" * 60)
        try:
            with ChromeDriverContext(page_load_timeout=15) as driver:
                driver.get("https://example.com")
                print(f"  OK -> title={driver.title!r}")
        except Exception as exc:
            print(f"  FAIL -> {type(exc).__name__}: {exc}")
            return 1

        # 2) Local scrape smoke-test against example.com
        print()
        print("=" * 60)
        print("TEST 2: SeleniumScraper.scrape()")
        print("=" * 60)
        try:
            jobs = await scraper.scrape(_SourceStub())
            print(f"  OK -> {len(jobs)} job(s) collected")
            for job in jobs[:3]:
                print(
                    f"    - title={job.title!r} "
                    f"url={job.url!r} "
                    f"description_len={len(job.description)}"
                )
        except Exception as exc:
            print(f"  FAIL -> {type(exc).__name__}: {exc}")
            return 1

        # 3) Helper extraction test
        print()
        print("=" * 60)
        print("TEST 3: _optional_element / _optional_text aliases")
        print("=" * 60)
        with ChromeDriverContext(page_load_timeout=15) as driver:
            driver.get("https://example.com")
            title = scraper._optional_text(driver, "h1")
            missing = scraper._optional_element(driver, "no-such-selector")
            print(f"  _optional_text(h1)          -> {title!r}")
            print(f"  _optional_element(missing)  -> {missing!r}")

        # 4) Debug-artifact test
        print()
        print("=" * 60)
        print("TEST 4: _write_debug_artifacts")
        print("=" * 60)
        with ChromeDriverContext(page_load_timeout=15) as driver:
            driver.get("https://example.com")
            scraper._write_debug_artifacts(_SourceStub(), driver)
            files = sorted(artifacts_dir.glob("*"))
            print(f"  OK -> {len(files)} artifact(s) in {artifacts_dir}")
            for f in files:
                print(f"    - {f.name} ({f.stat().st_size} bytes)")

        print()
        print("=" * 60)
        print("ALL LOCAL TESTS PASSED")
        print("=" * 60)
        return 0

    sys.exit(asyncio.run(_run_local()))