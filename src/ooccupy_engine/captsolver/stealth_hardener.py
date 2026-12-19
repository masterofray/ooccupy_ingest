#!/usr/bin/env python3
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.1.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-19"
__modified__   = "2026-12-19"

"""Tier 3: stealth hardening for Playwright pages via playwright-stealth (v1 and v2)."""

from typing import Any
from weakref import WeakSet

from ..configs import logger
from .captcha_config import CaptchaConfig
from .captcha_errors import redact_text_secrets


class StealthHardener:
    def __init__(self, config: CaptchaConfig) -> None:
        self._config = config
        self._available: bool | None = None
        self._stealth_async: Any = None
        self._hardened_pages: WeakSet[Any] = WeakSet()

    def _ensure_loaded(self) -> bool:
        if self._available is not None:
            return self._available
        if not self._config.stealth_enabled:
            self._available = False
            return False
        try:
            import playwright_stealth  # type: ignore[import-untyped]
        except ImportError as exc:
            logger.warning(
                "playwright-stealth not installed (%s). Tier 3 hardening disabled.", exc
            )
            self._available = False
            return False

        # Support both playwright-stealth v2 (Stealth().apply_stealth_async)
        # and legacy v1 (stealth_async).
        stealth_cls = getattr(playwright_stealth, "Stealth", None)
        if stealth_cls is not None:
            instance = stealth_cls()
            apply_fn = getattr(instance, "apply_stealth_async", None)
            if callable(apply_fn):
                self._stealth_async = apply_fn
                self._available = True
                logger.info("Tier 3 stealth hardening ready (playwright-stealth v2).")
                return True

        legacy_fn = getattr(playwright_stealth, "stealth_async", None)
        if callable(legacy_fn):
            self._stealth_async = legacy_fn
            self._available = True
            logger.info("Tier 3 stealth hardening ready (playwright-stealth v1).")
            return True

        logger.warning("playwright-stealth loaded but no async API found.")
        self._available = False
        return False

    def is_available(self) -> bool:
        return self._ensure_loaded()

    def is_page_hardened(self, page: Any) -> bool:
        try:
            return page in self._hardened_pages
        except TypeError:
            return False

    async def harden(self, page: Any, *, force: bool = False) -> bool:
        """Apply stealth evasions to a Playwright page (idempotent unless ``force=True``)."""
        if not self._ensure_loaded():
            return False
        if not force and self.is_page_hardened(page):
            logger.debug("Tier 3 stealth hardening already applied to page; skipping.")
            return True
        try:
            await self._stealth_async(page)
            try:
                self._hardened_pages.add(page)
            except TypeError:
                pass
            logger.debug("Tier 3 stealth hardening applied to page.")
            return True
        except Exception as exc:
            logger.warning("Tier 3 stealth hardening failed: %s", redact_text_secrets(str(exc)))
            return False