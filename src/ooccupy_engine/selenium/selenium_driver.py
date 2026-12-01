#!/usr/bin/env python3

from __future__ import annotations
"""
Hardened headless Chromium scraper 
for JavaScript-rendered career pages."""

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

import re
import shutil
import asyncio
from datetime     import UTC, datetime
from pathlib      import Path
from typing       import Any
from urllib.parse import urljoin, urlsplit

from selenium                            import webdriver
from selenium.webdriver.common.by        import By
from selenium.webdriver.chrome.options   import Options
from selenium.webdriver.chrome.service   import Service
from selenium.webdriver.support.ui       import WebDriverWait
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.common.exceptions          import WebDriverException
from selenium.webdriver.support          import expected_conditions as expected

from .base     import BaseScraper, RecentKey
from ..configs import logger, SourceConfig
from ..core    import RawJob
from ..utils   import (clean_html, 
                       normalize_company, 
                       normalize_title)

_SAFE_NAME = re.compile(r"[^a-zA-Z0-9_-]+")


class ChromeDriverContext:
    """Own a Chrome WebDriver and guarantee that it is quit on every exit path."""

    def __init__(self, *, page_load_timeout: float = 35.0) -> None:
        self.page_load_timeout = page_load_timeout
        self.driver: WebDriver | None = None

    def __enter__(self) -> WebDriver:
        options = Options()
        for argument in (
            "--headless=new",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--window-size=1920,1080",
            "--disable-blink-features=AutomationControlled",
        ):
            options.add_argument(argument)
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)

        driver_path = shutil.which("chromedriver")
        service = Service(executable_path=driver_path) if driver_path else Service()
        self.driver = webdriver.Chrome(service=service, options=options)
        try:
            self.driver.set_page_load_timeout(self.page_load_timeout)
        except Exception:
            self.driver.quit()
            self.driver = None
            raise
        return self.driver

    def __exit__(self, *_: Any) -> None:
        if self.driver is not None:
            try:
                self.driver.quit()
            finally:
                self.driver = None


class SeleniumScraper(BaseScraper):
    """Scrape a career-page listing using caller-supplied, explicit CSS selectors."""

    def __init__(self, artifacts_dir: Path) -> None:
        self.artifacts_dir = artifacts_dir

    async def scrape(
        self,
        source: SourceConfig,
        recent_keys: set[RecentKey] | None = None,
    ) -> list[RawJob]:
        if source.rate_limit_sec:
            await asyncio.sleep(source.rate_limit_sec)
        return await asyncio.to_thread(self._scrape_sync, source, recent_keys or set())

    def _scrape_sync(self, source: SourceConfig, recent_keys: set[RecentKey]) -> list[RawJob]:
        if not source.item_selector or not source.title_selector:
            raise ValueError(
                f"Selenium source {source.name!r} requires item_selector and title_selector"
            )
        if source.detail_page and not source.desc_selector:
            raise ValueError(
                f"Selenium detail-page source {source.name!r} requires desc_selector"
            )

        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        with ChromeDriverContext() as driver:
            try:
                driver.get(source.url)
                WebDriverWait(driver, source.wait_timeout_sec).until(
                    expected.presence_of_all_elements_located(
                        (By.CSS_SELECTOR, source.item_selector)
                    )
                )
                cards = driver.find_elements(By.CSS_SELECTOR, source.item_selector)
                listing_rows: list[tuple[str, str | None, str, str | None, str | None]] = list()
                for card in cards:
                    title_element = card.find_element(By.CSS_SELECTOR, source.title_selector)
                    title = title_element.text.strip()
                    if not title:
                        continue

                    company = self._optional_text(card, source.company_selector)
                    if company and (normalize_company(company), normalize_title(title)) in recent_keys:
                        continue

                    link_element = self._optional_element(card, source.link_selector)
                    link = link_element.get_attribute("href") if link_element else None
                    if not link and link_element:
                        link = link_element.get_attribute("data-href")
                    if not link:
                        anchor = self._optional_element(card, "a[href]")
                        link = anchor.get_attribute("href") if anchor else None
                    if not link:
                        continue

                    job_url = urljoin(source.url, link)
                    listing_description = (
                        None if source.detail_page else self._optional_text(card, source.desc_selector)
                    )
                    location = self._optional_text(card, "[data-location], .location, .job-location")
                    listing_rows.append((title, company, job_url, listing_description, location))

                jobs: list[RawJob] = list()
                for title, company, job_url, description, location in listing_rows:
                    if source.detail_page:
                        driver.get(job_url)
                        WebDriverWait(driver, source.wait_timeout_sec).until(
                            expected.presence_of_element_located(
                                (By.CSS_SELECTOR, source.desc_selector or "body")
                            )
                        )
                        description = self._optional_text(driver, source.desc_selector)

                    jobs.append(
                        RawJob(
                            title=title,
                            company=company,
                            url=job_url,
                            description=clean_html(description or title),
                            source=source.name,
                            published_at=None,
                            location=location,
                            raw_meta={
                                "scraper": "selenium",
                                "detail_page": source.detail_page,
                                "source_host": urlsplit(source.url).hostname,
                            },
                        )
                    )
                logger.info(
                    "Selenium source fetched",
                    extra={"source": source.name, "count": len(jobs)},
                )
                return jobs
            except Exception:
                self._write_debug_artifacts(source, driver)
                raise

    @staticmethod
    def _optional_element(container: Any, selector: str | None) -> Any | None:
        if not selector:
            return None
        try:
            return container.find_element(By.CSS_SELECTOR, selector)
        except Exception:
            return None

    @classmethod
    def _optional_text(cls, container: Any, selector: str | None) -> str | None:
        element = cls._optional_element(container, selector)
        value = element.text.strip() if element is not None else ""
        return value or None

    def _write_debug_artifacts(self, source: SourceConfig, driver: WebDriver) -> None:
        """Save screenshot and HTML when browser setup or page scraping fails."""
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
        safe_name = _SAFE_NAME.sub("_", source.name).strip("_") or "source"
        screenshot_path = self.artifacts_dir / f"{safe_name}_{timestamp}.png"
        html_path = self.artifacts_dir / f"{safe_name}_{timestamp}.html"
        try:
            driver.save_screenshot(str(screenshot_path))
            html_path.write_text(driver.page_source, encoding="utf-8")
            logger.error(
                "Saved Selenium failure artifacts",
                extra={"source": source.name, "screenshot": str(screenshot_path), "html": str(html_path)},
            )
        except (OSError, WebDriverException):
            logger.exception("Could not save Selenium debug artifacts", extra={"source": source.name})
