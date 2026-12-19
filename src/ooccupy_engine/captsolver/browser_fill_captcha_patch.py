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

"""Integration helpers for wiring the CAPTCHA cascade into browser_fill.

Call ``prepare_page_with_stealth`` before navigation and
``attempt_captcha_cascade`` after the page has loaded and blockers were
detected. Both return plain data so ``FillReport`` stays serialisable.
"""

from dataclasses import dataclass, field
from typing import Any

from ..configs import logger
from .captcha_orchestrator import CaptchaOrchestrator


@dataclass(slots=True)
class CaptchaPatchReport:
    detected: bool = False
    solved: bool = False
    tier_used: str = ""
    token: str = ""
    vendor: str = ""
    solver: str = ""
    error: str = ""
    tiers_attempted: list[str] = field(default_factory=list)


async def prepare_page_with_stealth(
    page: Any,
    orchestrator: CaptchaOrchestrator,
) -> bool:
    """Apply Tier 3 stealth hardening *before* navigation (best-effort)."""
    if not orchestrator.config.enabled:
        return False
    return await orchestrator.harden_page(page)


async def attempt_captcha_cascade(
    page: Any,
    orchestrator: CaptchaOrchestrator,
    *,
    captcha_detected: bool,
    http_response: dict[str, Any] | None = None,
) -> CaptchaPatchReport:
    """Run the cascade if a CAPTCHA was detected on the loaded page."""
    if not captcha_detected:
        return CaptchaPatchReport(detected=False)
    if not orchestrator.config.enabled:
        return CaptchaPatchReport(detected=True, error="captcha solver disabled")

    outcome = await orchestrator.solve(page=page, http_response=http_response)
    report = CaptchaPatchReport(
        detected=True,
        solved=outcome.solved,
        tier_used=outcome.tier_used,
        token=outcome.token,
        vendor=outcome.vendor,
        solver=outcome.solver,
        error=outcome.error,
        tiers_attempted=list(outcome.tiers_attempted),
    )
    if report.solved:
        logger.info(
            "CAPTCHA solved via tier=%s vendor=%s solver=%s.",
            report.tier_used, report.vendor, report.solver,
        )
    else:
        logger.warning(
            "CAPTCHA not solved (tiers=%s): %s",
            report.tiers_attempted, report.error,
        )
    return report