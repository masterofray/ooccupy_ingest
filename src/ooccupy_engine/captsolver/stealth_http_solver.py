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


"""Tier 1: native-first CAPTCHA solving via stealthhttp (no browser, no paid API).

Supports reCAPTCHA v3 (pure HTTP), reCAPTCHA v2 (audio + Vosk),
hCaptcha (HSL PoW + audio/CLIP), and Turnstile (local SHA-256/HMAC PoW).
"""

from dataclasses import dataclass
from typing import Any

from ..configs import logger
from .captcha_config import CaptchaConfig
from .captcha_errors import CaptchaErrorCode


@dataclass(slots=True)
class NativeSolveResult:
    solved: bool
    token: str = ""
    solver: str = ""
    vendor: str = ""
    error: str = ""
    error_code: CaptchaErrorCode = CaptchaErrorCode.NONE
    attempted: bool = False


class StealthHttpSolver:
    """Wrapper around stealthhttp's identification + SolverPool."""

    def __init__(self, config: CaptchaConfig) -> None:
        self._config = config
        self._pool: Any = None
        self._identify: Any = None
        self._available: bool | None = None

    def _ensure_loaded(self) -> bool:
        if self._available is not None:
            return self._available
        if not self._config.native_enabled():
            self._available = False
            return False
        try:
            from stealthhttp import identify  # type: ignore[import-untyped]
            from stealthhttp.solving import (  # type: ignore[import-untyped]
                NativeHCaptchaSolver,
                NativeRecaptchaV2Solver,
                NativeRecaptchaV3Solver,
                NativeTurnstileSolver,
                SlideSolver,
                SolverPool,
            )
            from stealthhttp.solving.audio import vosk_engine  # type: ignore[import-untyped]
        except ImportError as exc:
            logger.warning(
                "stealthhttp not installed (%s). Tier 1 native solver disabled.", exc
            )
            self._available = False
            return False

        engine = None
        if self._config.vosk_model_path:
            try:
                engine = vosk_engine(self._config.vosk_model_path)
            except Exception as exc:
                logger.warning(
                    "Could not load Vosk model %r: %s. Audio solvers disabled.",
                    self._config.vosk_model_path, exc,
                )

        solvers: list[Any] = [
            NativeRecaptchaV3Solver(),
            NativeTurnstileSolver(),
            NativeHCaptchaSolver(audio_engine=engine),
            SlideSolver(),
        ]
        if engine is not None:
            solvers.append(NativeRecaptchaV2Solver(engine=engine))

        self._pool = SolverPool(solvers)
        self._identify = identify
        self._available = True
        logger.info(
            "Tier 1 native CAPTCHA solver ready (stealthhttp, %d solver(s)).",
            len(solvers),
        )
        return True

    def is_available(self) -> bool:
        return self._ensure_loaded()

    def solve_from_response(
        self,
        *,
        status_code: int,
        headers: dict[str, str],
        body: bytes,
        url: str,
        proxy: str | None = None,
        user_agent: str | None = None,
    ) -> NativeSolveResult:
        """Identify and solve a challenge from a raw HTTP response."""
        if not self._ensure_loaded():
            return NativeSolveResult(solved=False, error="stealthhttp unavailable", error_code=CaptchaErrorCode.UNAVAILABLE)

        try:
            challenge = self._identify(status_code, headers, body, url)
        except Exception as exc:
            logger.debug("stealthhttp identify failed for %s: %s", url, exc)
            return NativeSolveResult(solved=False, error=f"identify: {exc}", error_code=CaptchaErrorCode.INTERNAL_ERROR)

        if challenge is None:
            return NativeSolveResult(solved=False, error="no challenge detected", error_code=CaptchaErrorCode.NO_CHALLENGE)

        vendor = str(getattr(challenge, "vendor", "") or "")
        logger.info(
            "Tier 1 detected vendor=%s at %s (solvability=%s).",
            vendor, url, getattr(challenge, "solvability", "unknown"),
        )

        try:
            result = self._pool.solve_challenge(
                challenge, proxy=proxy, user_agent=user_agent
            )
        except Exception as exc:
            logger.warning("Tier 1 solver raised for %s: %s", url, exc)
            return NativeSolveResult(
                solved=False, vendor=vendor, error=f"solve: {exc}", error_code=CaptchaErrorCode.INTERNAL_ERROR, attempted=True
            )

        token = str(getattr(result, "token", "") or getattr(result, "value", "") or "")
        raw_success = getattr(result, "success", None)
        solved = bool(raw_success) if raw_success is not None else bool(token)
        solver_name = str(getattr(result, "solver", "") or type(result).__name__)
        error = str(getattr(result, "error", "") or "")

        if solved:
            logger.info(
                "Tier 1 solved vendor=%s at %s via %s.", vendor, url, solver_name
            )
        else:
            logger.info(
                "Tier 1 could not solve vendor=%s at %s: %s", vendor, url, error
            )

        return NativeSolveResult(
            solved=solved,
            token=token if solved else "",
            solver=solver_name,
            vendor=vendor,
            error=error,
            error_code=CaptchaErrorCode.NONE if solved else CaptchaErrorCode.SOLVE_FAILED,
            attempted=True,
        )