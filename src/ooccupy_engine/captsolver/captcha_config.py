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


"""Typed CAPTCHA configuration shared by all solver tiers."""

from dataclasses import dataclass
from typing import Literal

from ..configs.jobapplyconf import (
    CAPTCHA_BROWSER_SOLVER_TIMEOUT_SEC,
    CAPTCHA_ENABLED,
    CAPTCHA_MANUAL_FALLBACK_PROMPT,
    CAPTCHA_MODE,
    CAPTCHA_NATIVE_MAX_RETRIES,
    CAPTCHA_STEALTH_ENABLED,
    CAPTCHA_STEALTH_EVASIONS,
    CAPTCHA_VOSK_MODEL_PATH,
)

CaptchaMode = Literal["auto", "native_only", "browser_only", "disabled"]


@dataclass(frozen=True, slots=True)
class CaptchaConfig:
    enabled: bool = CAPTCHA_ENABLED
    mode: CaptchaMode = CAPTCHA_MODE  # type: ignore[assignment]
    vosk_model_path: str = CAPTCHA_VOSK_MODEL_PATH
    native_max_retries: int = CAPTCHA_NATIVE_MAX_RETRIES
    browser_solver_timeout_sec: float = CAPTCHA_BROWSER_SOLVER_TIMEOUT_SEC
    stealth_enabled: bool = CAPTCHA_STEALTH_ENABLED
    stealth_evasions: str = CAPTCHA_STEALTH_EVASIONS
    manual_fallback_prompt: bool = CAPTCHA_MANUAL_FALLBACK_PROMPT

    @classmethod
    def from_defaults(cls) -> "CaptchaConfig":
        return cls()

    def native_enabled(self) -> bool:
        return self.enabled and self.mode in {"auto", "native_only"}

    def browser_enabled(self) -> bool:
        return self.enabled and self.mode in {"auto", "browser_only"}