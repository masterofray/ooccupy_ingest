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

"""Tier 2: Playwright-based one-call CAPTCHA solving via universal-captcha-solver."""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from ..configs import logger
from .captcha_config import CaptchaConfig
from .captcha_errors import CaptchaErrorCode, redact_text_secrets


@dataclass(slots=True)
class BrowserSolveResult:
    solved: bool = False
    token: str = ""
    captcha_type: str = ""
    attempts: list[str] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)
    error: str = ""
    error_code: CaptchaErrorCode = CaptchaErrorCode.NONE
    attempted: bool = False


class UniversalCaptchaSolver:
    """Async wrapper around ``playwright_captcha.solve_captcha``."""

    def __init__(self, config: CaptchaConfig) -> None:
        self._config = config
        self._available: bool | None = None
        self._solve_captcha: Any = None

    def _ensure_loaded(self) -> bool:
        if self._available is not None:
            return self._available
        if not self._config.browser_enabled():
            self._available = False
            return False
        try:
            from playwright_captcha import solve_captcha  # type: ignore[import-untyped]
        except ImportError as exc:
            logger.warning(
                "universal-captcha-solver not installed (%s). Tier 2 disabled.", exc
            )
            self._available = False
            return False
        self._solve_captcha = solve_captcha
        self._available = True
        logger.info("Tier 2 browser CAPTCHA solver ready (universal-captcha-solver).")
        return True

    def is_available(self) -> bool:
        return self._ensure_loaded()

    async def solve_page(self, page: Any) -> BrowserSolveResult:
        """Run ``solve_captcha(page)`` with a hard timeout."""
        if not self._ensure_loaded():
            return BrowserSolveResult(
                error="universal-captcha-solver unavailable",
                error_code=CaptchaErrorCode.UNAVAILABLE,
            )

        timeout = max(5.0, float(self._config.browser_solver_timeout_sec))
        try:
            result = await asyncio.wait_for(self._solve_captcha(page), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("Tier 2 browser solver timed out after %.0fs.", timeout)
            return BrowserSolveResult(
                error=f"timeout after {timeout:.0f}s",
                error_code=CaptchaErrorCode.TIMEOUT,
                attempted=True,
            )
        except Exception as exc:
            msg = redact_text_secrets(str(exc))
            logger.warning("Tier 2 browser solver raised: %s", msg)
            return BrowserSolveResult(
                error=f"solve_captcha: {msg}",
                error_code=CaptchaErrorCode.INTERNAL_ERROR,
                attempted=True,
            )

        solved = bool(getattr(result, "ok", False))
        token = str(getattr(result, "token", "") or "")
        captcha_type = str(getattr(result, "captcha_type", "") or "")
        attempts = list(getattr(result, "attempts", []) or [])
        alternatives = list(getattr(result, "alternatives", []) or [])
        error = redact_text_secrets(str(getattr(result, "error", "") or ""))

        if solved:
            logger.info(
                "Tier 2 solved captcha_type=%s (attempts=%s).",
                captcha_type,
                attempts,
            )
        else:
            logger.info(
                "Tier 2 failed captcha_type=%s: %s (remaining alternatives=%s).",
                captcha_type,
                error,
                alternatives,
            )

        return BrowserSolveResult(
            solved=solved,
            token=token,
            captcha_type=captcha_type,
            attempts=attempts,
            alternatives=alternatives,
            error=error,
            error_code=CaptchaErrorCode.NONE if solved else CaptchaErrorCode.SOLVE_FAILED,
            attempted=True,
        )