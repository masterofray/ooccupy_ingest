#!/usr/bin/env python3
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.0.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-19"
__modified__   = "2026-12-19"


"""Tier 3: stealth hardening for Playwright pages via playwright-stealth.

Applied before navigation and/or before a retry so that Tier 2 has a better
chance against sites with lightweight bot detection.
"""

from typing import Any

from ..configs import logger
from .captcha_config import CaptchaConfig


class StealthHardener:
    def __init__(self, config: CaptchaConfig) -> None:
        self._config = config
        self._available: bool | None = None
        self._stealth_async: Any = None

    def _ensure_loaded(self) -> bool:
        if self._available is not None:
            return self._available
        if not self._config.stealth_enabled:
            self._available = False
            return False
        try:
            from playwright_stealth import stealth_async  # type: ignore[import-untyped]
        except ImportError as exc:
            logger.warning(
                "playwright-stealth not installed (%s). Tier 3 hardening disabled.", exc
            )
            self._available = False
            return False
        self._stealth_async = stealth_async
        self._available = True
        logger.info("Tier 3 stealth hardening ready (playwright-stealth).")
        return True

    def is_available(self) -> bool:
        return self._ensure_loaded()

    async def harden(self, page: Any) -> bool:
        """Apply stealth evasions to an existing page."""
        if not self._ensure_loaded():
            return False
        try:
            await self._stealth_async(page)
            logger.debug("Tier 3 stealth hardening applied to page.")
            return True
        except Exception as exc:
            logger.warning("Tier 3 stealth hardening failed: %s", exc)
            return False