#!/usr/bin/env python3
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.0.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-19"
__modified__   = "2026-12-19"

"""Optional headless browser backend launcher (playwright | patchright | camoufox)."""

from dataclasses import dataclass
from typing import Any

from ..configs import logger
from .captcha_config import CaptchaConfig
from .captcha_errors import redact_url_secret


@dataclass(slots=True)
class LaunchedBrowser:
    backend: str
    driver_cm: Any
    browser: Any
    context: Any
    page: Any

    async def close(self) -> None:
        try:
            await self.browser.close()
        except Exception:
            pass
        try:
            await self.driver_cm.__aexit__(None, None, None)
        except Exception:
            pass


def _build_proxy_arg(proxy_url: str) -> dict[str, str] | None:
    raw = (proxy_url or "").strip()
    if not raw:
        return None
    return {"server": raw}


async def launch_browser(
    config: CaptchaConfig,
    *,
    headless: bool = True,
    action_timeout_ms: int = 15000,
) -> LaunchedBrowser:
    """Launch the configured browser backend with lazy imports and safe fallback."""
    requested = (config.browser_backend or "playwright").strip().casefold()
    proxy_arg = _build_proxy_arg(config.proxy_url)
    if proxy_arg is not None:
        logger.info("Using proxy for browser backend: %s", redact_url_secret(config.proxy_url))

    launch_kwargs: dict[str, Any] = {"headless": headless}
    if proxy_arg is not None:
        launch_kwargs["proxy"] = proxy_arg

    # Optional Patchright backend (Chromium without Runtime.enable leak)
    if requested == "patchright":
        try:
            from patchright.async_api import async_playwright as pr_async_playwright  # type: ignore[import-untyped]

            cm = pr_async_playwright()
            pw = await cm.__aenter__()
            browser = await pw.chromium.launch(**launch_kwargs)
            context = await browser.new_context()
            context.set_default_timeout(action_timeout_ms)
            page = await context.new_page()
            logger.info("Browser backend launched: patchright (headless=%s).", headless)
            return LaunchedBrowser("patchright", cm, browser, context, page)
        except Exception as exc:
            logger.warning("patchright backend unavailable (%s); falling back to playwright.", exc)

    # Optional Camoufox backend (Firefox-based anti-detect browser)
    if requested == "camoufox":
        try:
            from camoufox.async_api import AsyncCamoufox  # type: ignore[import-untyped]

            cf_kwargs: dict[str, Any] = {"headless": headless}
            if proxy_arg is not None:
                cf_kwargs["proxy"] = proxy_arg
            cm = AsyncCamoufox(**cf_kwargs)
            browser = await cm.__aenter__()
            context = await browser.new_context()
            context.set_default_timeout(action_timeout_ms)
            page = await context.new_page()
            logger.info("Browser backend launched: camoufox (headless=%s).", headless)
            return LaunchedBrowser("camoufox", cm, browser, context, page)
        except Exception as exc:
            logger.warning("camoufox backend unavailable (%s); falling back to playwright.", exc)

    # Default Playwright Chromium backend
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run: "
            "`uv pip install playwright && playwright install chromium`"
        ) from exc

    cm = async_playwright()
    pw = await cm.__aenter__()
    browser = await pw.chromium.launch(**launch_kwargs)
    context = await browser.new_context()
    context.set_default_timeout(action_timeout_ms)
    page = await context.new_page()
    logger.info("Browser backend launched: playwright (headless=%s).", headless)
    return LaunchedBrowser("playwright", cm, browser, context, page)