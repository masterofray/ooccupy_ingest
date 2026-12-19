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

"""Orchestrator for the three-tier CAPTCHA solving cascade.

Tier 1 (stealthhttp native) -> Tier 2 (universal-captcha-solver in Playwright)
-> Tier 3 (playwright-stealth hardening + retry / manual fallback).
"""

from dataclasses import dataclass, field
from typing import Any

from ..configs import logger
from .captcha_config import CaptchaConfig
from .stealth_hardener import StealthHardener
from .stealth_http_solver import NativeSolveResult, StealthHttpSolver
from .universal_solver import BrowserSolveResult, UniversalCaptchaSolver


@dataclass(slots=True)
class CaptchaOutcome:
    solved: bool = False
    tier_used: str = ""              # "native" | "browser" | "stealth_retry" | ""
    token: str = ""
    vendor: str = ""
    solver: str = ""
    error: str = ""
    native_result: NativeSolveResult | None = None
    browser_result: BrowserSolveResult | None = None
    tiers_attempted: list[str] = field(default_factory=list)


class CaptchaOrchestrator:
    """Run Tier 1 -> Tier 2 -> Tier 3 in order, stopping at first success."""

    def __init__(self, config: CaptchaConfig | None = None) -> None:
        self._config = config or CaptchaConfig.from_defaults()
        self._native = StealthHttpSolver(self._config)
        self._browser = UniversalCaptchaSolver(self._config)
        self._hardener = StealthHardener(self._config)

    @property
    def config(self) -> CaptchaConfig:
        return self._config

    def native_available(self) -> bool:
        return self._native.is_available()

    def browser_available(self) -> bool:
        return self._browser.is_available()

    def stealth_available(self) -> bool:
        return self._hardener.is_available()

    async def harden_page(self, page: Any) -> bool:
        """Apply Tier 3 stealth hardening to a Playwright page (public)."""
        if not self._config.stealth_enabled:
            return False
        if not self._hardener.is_available():
            return False
        return await self._hardener.harden(page)

    async def solve(
        self,
        *,
        page: Any | None = None,
        http_response: dict[str, Any] | None = None,
    ) -> CaptchaOutcome:
        """Attempt solving across all enabled tiers.

        ``http_response`` is optional: if provided (with keys ``status_code``,
        ``headers``, ``body``, ``url``, ``proxy``, ``user_agent``), Tier 1 can
        run without a browser. ``page`` is required for Tier 2/Tier 3.
        """
        outcome = CaptchaOutcome()

        # Tier 1 — native HTTP
        if self._config.native_enabled() and http_response is not None:
            outcome.tiers_attempted.append("native")
            native = self._native.solve_from_response(**http_response)
            outcome.native_result = native
            if native.solved:
                outcome.solved = True
                outcome.tier_used = "native"
                outcome.token = native.token
                outcome.vendor = native.vendor
                outcome.solver = native.solver
                return outcome
            outcome.error = native.error or outcome.error

        # Tier 2 — browser one-call solver
        if page is not None and self._config.browser_enabled():
            outcome.tiers_attempted.append("browser")
            browser = await self._browser.solve_page(page)
            outcome.browser_result = browser
            if browser.solved:
                outcome.solved = True
                outcome.tier_used = "browser"
                outcome.token = browser.token
                outcome.vendor = browser.captcha_type
                outcome.solver = "universal-captcha-solver"
                return outcome
            outcome.error = browser.error or outcome.error

        # Tier 3 — stealth hardening + one retry of the browser solver
        if (
            page is not None
            and self._config.stealth_enabled
            and self._hardener.is_available()
            and self._browser.is_available()
        ):
            outcome.tiers_attempted.append("stealth_retry")
            hardened = await self._hardener.harden(page)
            if hardened:
                browser_retry = await self._browser.solve_page(page)
                outcome.browser_result = browser_retry
                if browser_retry.solved:
                    outcome.solved = True
                    outcome.tier_used = "stealth_retry"
                    outcome.token = browser_retry.token
                    outcome.vendor = browser_retry.captcha_type
                    outcome.solver = "universal-captcha-solver+stealth"
                    return outcome
                outcome.error = browser_retry.error or outcome.error

        logger.info(
            "CAPTCHA cascade finished without success (tiers=%s, error=%r).",
            outcome.tiers_attempted, outcome.error,
        )
        return outcome