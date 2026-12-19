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

"""Orchestrator for the three-tier CAPTCHA solving cascade with smart routing."""

import time
from dataclasses import dataclass, field
from typing import Any

from ..configs import logger
from .captcha_cache import TokenCache
from .captcha_config import CaptchaConfig
from .captcha_detector import CaptchaType
from .captcha_errors import CaptchaErrorCode, redact_text_secrets
from .captcha_summary import CaptchaAttemptRecord, CaptchaRunSummary
from .stealth_hardener import StealthHardener
from .stealth_http_solver import NativeSolveResult, StealthHttpSolver
from .universal_solver import BrowserSolveResult, UniversalCaptchaSolver

# Types well-suited for Tier 1 native HTTP solving when an HTTP response is available.
_NATIVE_PREFERRED_TYPES = {
    CaptchaType.RECAPTCHA_V3.value,
    CaptchaType.TURNSTILE.value,
    CaptchaType.HCAPTCHA.value,
}


@dataclass(slots=True)
class CaptchaOutcome:
    solved: bool = False
    tier_used: str = ""              # "cache" | "native" | "browser" | "stealth_retry" | ""
    token: str = ""
    vendor: str = ""
    solver: str = ""
    error: str = ""
    error_code: CaptchaErrorCode = CaptchaErrorCode.NONE
    captcha_type: str = ""
    cached: bool = False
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
        self._cache = TokenCache(
            path=self._config.cache_path,
            ttl_sec=self._config.cache_ttl_sec,
            persist=self._config.cache_enabled and bool(self._config.cache_path),
        )
        self._summary = CaptchaRunSummary()

    @property
    def config(self) -> CaptchaConfig:
        return self._config

    @property
    def summary(self) -> CaptchaRunSummary:
        return self._summary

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

    def _plan_tiers(
        self,
        *,
        has_page: bool,
        has_http_response: bool,
        captcha_type: str,
    ) -> list[str]:
        tiers: list[str] = []
        ctype = (captcha_type or "").casefold()

        can_native = self._config.native_enabled() and has_http_response
        can_browser = has_page and self._config.browser_enabled()
        can_stealth_retry = (
            has_page
            and self._config.stealth_enabled
            and self._hardener.is_available()
            and self._browser.is_available()
        )

        if self._config.smart_routing and ctype and ctype not in _NATIVE_PREFERRED_TYPES:
            # For visual/interactive challenges where browser tooling is stronger, run browser first.
            if can_browser:
                tiers.append("browser")
            if can_native:
                tiers.append("native")
        else:
            if can_native:
                tiers.append("native")
            if can_browser:
                tiers.append("browser")

        if can_stealth_retry and "stealth_retry" not in tiers:
            tiers.append("stealth_retry")
        return tiers

    def _record_summary(self, outcome: CaptchaOutcome, url: str, started_at: float) -> None:
        duration_ms = int((time.monotonic() - started_at) * 1000)
        self._summary.add(
            CaptchaAttemptRecord(
                url=url,
                detected=True,
                captcha_type=outcome.captcha_type or outcome.vendor or "unknown",
                solved=outcome.solved,
                tier_used=outcome.tier_used,
                solver=outcome.solver,
                vendor=outcome.vendor,
                cached=outcome.cached,
                error_code=outcome.error_code.value,
                duration_ms=duration_ms,
                tiers_attempted=list(outcome.tiers_attempted),
            )
        )

    def write_summary(
        self,
        *,
        json_path: str = "",
        step_summary_path: str = "",
    ) -> dict[str, bool]:
        return self._summary.write_outputs(
            json_path=json_path or self._config.summary_json_path,
            step_summary_path=step_summary_path or self._config.step_summary_path,
        )

    async def solve(
        self,
        *,
        page: Any | None = None,
        http_response: dict[str, Any] | None = None,
        detected_type: str = "",
        target_url: str = "",
    ) -> CaptchaOutcome:
        """Attempt solving across all enabled tiers.

        ``http_response`` is optional: if provided (with keys ``status_code``,
        ``headers``, ``body``, ``url``, ``proxy``, ``user_agent``), Tier 1 can
        run without a browser. ``page`` is required for Tier 2/Tier 3.
        """
        started = time.monotonic()
        url = target_url or str((http_response or {}).get("url") or getattr(page, "url", "") or "")
        outcome = CaptchaOutcome(captcha_type=detected_type)

        if not self._config.enabled or self._config.mode == "disabled":
            outcome.error = "captcha solver disabled"
            outcome.error_code = CaptchaErrorCode.DISABLED
            self._record_summary(outcome, url, started)
            return outcome

        # Check short-lived token cache first
        if self._config.cache_enabled and url:
            cached = self._cache.get(url, detected_type)
            if cached is not None:
                outcome.solved = True
                outcome.cached = True
                outcome.tier_used = "cache"
                outcome.token = cached.token
                outcome.vendor = cached.vendor
                outcome.solver = cached.solver or "token-cache"
                outcome.error_code = CaptchaErrorCode.NONE
                self._record_summary(outcome, url, started)
                return outcome

        plan = self._plan_tiers(
            has_page=page is not None,
            has_http_response=http_response is not None,
            captcha_type=detected_type,
        )

        for tier in plan:
            if tier == "native" and http_response is not None:
                outcome.tiers_attempted.append("native")
                native = self._native.solve_from_response(**http_response)
                outcome.native_result = native
                if native.solved:
                    outcome.solved = True
                    outcome.tier_used = "native"
                    outcome.token = native.token
                    outcome.vendor = native.vendor
                    outcome.solver = native.solver
                    outcome.error_code = CaptchaErrorCode.NONE
                    if self._config.cache_enabled and url and outcome.token:
                        self._cache.put(
                            url,
                            outcome.token,
                            captcha_type=detected_type or outcome.vendor,
                            vendor=outcome.vendor,
                            solver=outcome.solver,
                        )
                    self._record_summary(outcome, url, started)
                    return outcome
                outcome.error = redact_text_secrets(native.error) or outcome.error
                if native.error_code != CaptchaErrorCode.NONE:
                    outcome.error_code = native.error_code

            elif tier == "browser" and page is not None:
                outcome.tiers_attempted.append("browser")
                browser = await self._browser.solve_page(page)
                outcome.browser_result = browser
                if browser.solved:
                    outcome.solved = True
                    outcome.tier_used = "browser"
                    outcome.token = browser.token
                    outcome.vendor = browser.captcha_type
                    outcome.solver = "universal-captcha-solver"
                    outcome.error_code = CaptchaErrorCode.NONE
                    if self._config.cache_enabled and url and outcome.token:
                        self._cache.put(
                            url,
                            outcome.token,
                            captcha_type=detected_type or outcome.vendor,
                            vendor=outcome.vendor,
                            solver=outcome.solver,
                        )
                    self._record_summary(outcome, url, started)
                    return outcome
                outcome.error = redact_text_secrets(browser.error) or outcome.error
                if browser.error_code != CaptchaErrorCode.NONE:
                    outcome.error_code = browser.error_code

            elif tier == "stealth_retry" and page is not None:
                outcome.tiers_attempted.append("stealth_retry")
                hardened = await self._hardener.harden(page, force=True)
                if hardened:
                    browser_retry = await self._browser.solve_page(page)
                    outcome.browser_result = browser_retry
                    if browser_retry.solved:
                        outcome.solved = True
                        outcome.tier_used = "stealth_retry"
                        outcome.token = browser_retry.token
                        outcome.vendor = browser_retry.captcha_type
                        outcome.solver = "universal-captcha-solver+stealth"
                        outcome.error_code = CaptchaErrorCode.NONE
                        if self._config.cache_enabled and url and outcome.token:
                            self._cache.put(
                                url,
                                outcome.token,
                                captcha_type=detected_type or outcome.vendor,
                                vendor=outcome.vendor,
                                solver=outcome.solver,
                            )
                        self._record_summary(outcome, url, started)
                        return outcome
                    outcome.error = redact_text_secrets(browser_retry.error) or outcome.error
                    if browser_retry.error_code != CaptchaErrorCode.NONE:
                        outcome.error_code = browser_retry.error_code
                else:
                    outcome.error_code = CaptchaErrorCode.HARDEN_FAILED

        if outcome.error_code == CaptchaErrorCode.NONE and not outcome.solved:
            outcome.error_code = (
                CaptchaErrorCode.UNAVAILABLE
                if not outcome.tiers_attempted
                else CaptchaErrorCode.SOLVE_FAILED
            )

        logger.info(
            "CAPTCHA cascade finished without success (tiers=%s, code=%s, error=%r).",
            outcome.tiers_attempted,
            outcome.error_code.value,
            outcome.error,
        )
        self._record_summary(outcome, url, started)
        return outcome