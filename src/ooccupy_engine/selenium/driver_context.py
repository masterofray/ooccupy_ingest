#!/usr/bin/env python3

from __future__ import annotations
"""Own a WebDriver with automatic fallback across Chrome, Firefox, and Edge."""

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

import shutil
from typing       import Any
from ..configs    import logger
from .retry_utils import sync_retry
from .exceptions  import DriverSetupError

from selenium import webdriver
from selenium.webdriver.chrome.options   import Options as ChromeOptions
from selenium.webdriver.chrome.service   import Service as ChromeService
from selenium.webdriver.edge.options     import Options as EdgeOptions
from selenium.webdriver.edge.service     import Service as EdgeService
from selenium.webdriver.firefox.options  import Options as FirefoxOptions
from selenium.webdriver.firefox.service  import Service as FirefoxService
from selenium.webdriver.remote.webdriver import WebDriver


class ChromeDriverContext:
    """Own a WebDriver and guarantee cleanup, with browser-level failover.

    Failover order: Chrome -> Firefox -> Edge.
    If all browsers fail, ``DriverSetupError`` is raised.
    """

    FALLBACK_ORDER = ("chrome", "firefox", "edge")

    def __init__(self, *, page_load_timeout: float = 35.0) -> None:
        self.page_load_timeout = page_load_timeout
        self.driver: WebDriver | None = None
        self._active_browser: str | None = None

    def __enter__(self) -> WebDriver:
        errors: list[tuple[str, Exception]] = []
        for browser in self.FALLBACK_ORDER:
            try:
                self.driver = self._build_driver(browser)
                self._active_browser = browser
                logger.info("WebDriver started", extra={"browser": browser})
                return self.driver
            except Exception as exc:
                errors.append((browser, exc))
                logger.warning(
                    "Browser startup failed, trying next",
                    extra={"browser": browser, "error": str(exc)},
                )
        raise DriverSetupError(
            f"All browsers failed: {[(b, str(e)) for b, e in errors]}"
        ) from errors[-1][1]

    def __exit__(self, *_: Any) -> None:
        if self.driver is not None:
            try:
                self.driver.quit()
                logger.info("WebDriver quit", extra={"browser": self._active_browser})
            except Exception:
                logger.exception("Error while quitting WebDriver")
            finally:
                self.driver = None
                self._active_browser = None

    @sync_retry
    def _build_driver(self, browser: str) -> WebDriver:
        """Build a driver for the given browser with retry on transient errors."""
        if browser == "chrome":
            return self._chrome()
        if browser == "firefox":
            return self._firefox()
        if browser == "edge":
            return self._edge()
        raise ValueError(f"Unsupported browser: {browser}")

    def _chrome(self) -> WebDriver:
        options = ChromeOptions()
        for arg in (
            "--headless=new",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--window-size=1920,1080",
            "--disable-blink-features=AutomationControlled",
        ):
            options.add_argument(arg)
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        path = shutil.which("chromedriver")
        service = ChromeService(executable_path=path) if path else ChromeService()
        driver = webdriver.Chrome(service=service, options=options)
        driver.set_page_load_timeout(self.page_load_timeout)
        return driver

    def _firefox(self) -> WebDriver:
        options = FirefoxOptions()
        options.add_argument("-headless")
        options.set_preference("dom.webdriver.enabled", False)
        options.set_preference("useAutomationExtension", False)
        path = shutil.which("geckodriver")
        service = FirefoxService(executable_path=path) if path else FirefoxService()
        driver = webdriver.Firefox(service=service, options=options)
        driver.set_page_load_timeout(self.page_load_timeout)
        return driver

    def _edge(self) -> WebDriver:
        options = EdgeOptions()
        options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        path = shutil.which("msedgedriver")
        service = EdgeService(executable_path=path) if path else EdgeService()
        driver = webdriver.Edge(service=service, options=options)
        driver.set_page_load_timeout(self.page_load_timeout)
        return driver

if __name__ == "__main__":
    pass