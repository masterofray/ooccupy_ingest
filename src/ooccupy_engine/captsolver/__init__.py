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

"""Three-tier CAPTCHA solving package for OOccupy.

Tier 1 — ``stealthhttp`` (native HTTP, no browser, no paid API)
Tier 2 — ``universal-captcha-solver`` (Playwright one-call)
Tier 3 — ``playwright-stealth`` (hardening + retry)

Everything is imported through this package so ``jobapply`` only needs::

    from ..captsolver import (
        CaptchaOrchestrator,
        attempt_captcha_cascade,
        prepare_page_with_stealth,
    )
"""

from .captcha_config import CaptchaConfig, CaptchaMode
from .captcha_orchestrator import CaptchaOrchestrator, CaptchaOutcome
from .stealth_hardener import StealthHardener
from .stealth_http_solver import NativeSolveResult, StealthHttpSolver
from .universal_solver import BrowserSolveResult, UniversalCaptchaSolver
from .browser_fill_captcha_patch import (
    CaptchaPatchReport,
    attempt_captcha_cascade,
    prepare_page_with_stealth,
)

__all__ = [
    "BrowserSolveResult",
    "CaptchaConfig",
    "CaptchaMode",
    "CaptchaOrchestrator",
    "CaptchaOutcome",
    "CaptchaPatchReport",
    "NativeSolveResult",
    "StealthHardener",
    "StealthHttpSolver",
    "UniversalCaptchaSolver",
    "attempt_captcha_cascade",
    "prepare_page_with_stealth",
]