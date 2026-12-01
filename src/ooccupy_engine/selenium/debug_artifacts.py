#!/usr/bin/env python3

from __future__ import annotations
"""Write screenshot and HTML artifacts when scraping fails."""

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
from datetime    import UTC, datetime
from pathlib     import Path
from ..configs   import logger
from .exceptions import ArtifactWriteError
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.common.exceptions          import WebDriverException

_SAFE_NAME = re.compile(r"[^a-zA-Z0-9_-]+")


def _safe_source_name(name: str) -> str:
    return _SAFE_NAME.sub("_", name).strip("_") or "source"


def write_debug_artifacts(
    source_name: str,
    driver: WebDriver,
    artifacts_dir: Path,
) -> tuple[Path | None, Path | None]:
    """Save screenshot and HTML. Returns paths or (None, None) on failure."""
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    safe = _safe_source_name(source_name)
    screenshot_path = artifacts_dir / f"{safe}_{timestamp}.png"
    html_path = artifacts_dir / f"{safe}_{timestamp}.html"

    saved_screenshot: Path | None = None
    saved_html: Path | None = None

    try:
        driver.save_screenshot(str(screenshot_path))
        saved_screenshot = screenshot_path
    except (OSError, WebDriverException):
        logger.exception("Screenshot failed", extra={"source": source_name})

    try:
        html_path.write_text(driver.page_source, encoding="utf-8")
        saved_html = html_path
    except (OSError, WebDriverException):
        logger.exception("HTML dump failed", extra={"source": source_name})

    if saved_screenshot is None and saved_html is None:
        raise ArtifactWriteError("Could not write any debug artifact")

    logger.error(
        "Saved Selenium failure artifacts",
        extra={
            "source": source_name,
            "screenshot": str(saved_screenshot) if saved_screenshot else None,
            "html": str(saved_html) if saved_html else None,
        },
    )
    return saved_screenshot, saved_html

if __name__ == "__main__":
    pass