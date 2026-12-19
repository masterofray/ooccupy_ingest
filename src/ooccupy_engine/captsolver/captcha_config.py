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

"""Typed CAPTCHA configuration shared by all solver tiers with env-var overrides."""

import os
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
from .captcha_errors import redact_url_secret

CaptchaMode = Literal["auto", "native_only", "browser_only", "disabled"]
BrowserBackend = Literal["playwright", "patchright", "camoufox"]

_VALID_MODES = {"auto", "native_only", "browser_only", "disabled"}
_VALID_BACKENDS = {"playwright", "patchright", "camoufox"}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    norm = raw.strip().casefold()
    if norm in {"1", "true", "yes", "on"}:
        return True
    if norm in {"0", "false", "no", "off"}:
        return False
    return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _normalize_mode(raw: str) -> CaptchaMode:
    cleaned = (raw or "").split("#", 1)[0].strip().casefold()
    if cleaned in _VALID_MODES:
        return cleaned  # type: ignore[return-value]
    return "disabled"


def _normalize_backend(raw: str) -> BrowserBackend:
    cleaned = (raw or "").split("#", 1)[0].strip().casefold()
    if cleaned in _VALID_BACKENDS:
        return cleaned  # type: ignore[return-value]
    return "playwright"


@dataclass(frozen=True, slots=True)
class CaptchaConfig:
    enabled: bool = CAPTCHA_ENABLED
    mode: CaptchaMode = _normalize_mode(CAPTCHA_MODE)
    vosk_model_path: str = CAPTCHA_VOSK_MODEL_PATH
    native_max_retries: int = CAPTCHA_NATIVE_MAX_RETRIES
    native_timeout_sec: float = 20.0
    browser_solver_timeout_sec: float = CAPTCHA_BROWSER_SOLVER_TIMEOUT_SEC
    stealth_enabled: bool = CAPTCHA_STEALTH_ENABLED
    stealth_evasions: str = CAPTCHA_STEALTH_EVASIONS
    manual_fallback_prompt: bool = CAPTCHA_MANUAL_FALLBACK_PROMPT
    browser_backend: BrowserBackend = "playwright"
    proxy_url: str = ""
    cache_enabled: bool = True
    cache_path: str = ""
    cache_ttl_sec: float = 90.0
    summary_json_path: str = ""
    step_summary_path: str = ""
    smart_routing: bool = True

    def __repr__(self) -> str:
        return (
            f"CaptchaConfig(enabled={self.enabled!r}, mode={self.mode!r}, "
            f"browser_backend={self.browser_backend!r}, "
            f"proxy_url={redact_url_secret(self.proxy_url)!r}, "
            f"cache_enabled={self.cache_enabled!r}, smart_routing={self.smart_routing!r})"
        )

    @classmethod
    def from_defaults(cls) -> "CaptchaConfig":
        """Build configuration from INI defaults overridden by environment variables."""
        raw_mode = os.getenv("CAPTCHA_MODE", CAPTCHA_MODE)
        raw_backend = os.getenv("CAPTCHA_BACKEND", "playwright")
        return cls(
            enabled=_env_bool("CAPTCHA_ENABLED", CAPTCHA_ENABLED),
            mode=_normalize_mode(raw_mode),
            vosk_model_path=os.getenv("CAPTCHA_VOSK_MODEL_PATH", CAPTCHA_VOSK_MODEL_PATH).strip(),
            native_max_retries=max(1, _env_int("CAPTCHA_NATIVE_MAX_RETRIES", CAPTCHA_NATIVE_MAX_RETRIES)),
            native_timeout_sec=max(1.0, _env_float("CAPTCHA_NATIVE_TIMEOUT_SEC", 20.0)),
            browser_solver_timeout_sec=max(
                5.0,
                _env_float("CAPTCHA_BROWSER_SOLVER_TIMEOUT_SEC", CAPTCHA_BROWSER_SOLVER_TIMEOUT_SEC),
            ),
            stealth_enabled=_env_bool("CAPTCHA_STEALTH_ENABLED", CAPTCHA_STEALTH_ENABLED),
            stealth_evasions=os.getenv("CAPTCHA_STEALTH_EVASIONS", CAPTCHA_STEALTH_EVASIONS).strip(),
            manual_fallback_prompt=_env_bool(
                "CAPTCHA_MANUAL_FALLBACK_PROMPT", CAPTCHA_MANUAL_FALLBACK_PROMPT
            ),
            browser_backend=_normalize_backend(raw_backend),
            proxy_url=os.getenv("CAPTCHA_PROXY_URL", "").strip(),
            cache_enabled=_env_bool("CAPTCHA_CACHE_ENABLED", True),
            cache_path=os.getenv("CAPTCHA_CACHE_PATH", "").strip(),
            cache_ttl_sec=max(0.0, _env_float("CAPTCHA_CACHE_TTL_SEC", 90.0)),
            summary_json_path=os.getenv("CAPTCHA_SUMMARY_JSON", "").strip(),
            step_summary_path=os.getenv("GITHUB_STEP_SUMMARY", "").strip(),
            smart_routing=_env_bool("CAPTCHA_SMART_ROUTING", True),
        )

    def native_enabled(self) -> bool:
        return self.enabled and self.mode in {"auto", "native_only"}

    def browser_enabled(self) -> bool:
        return self.enabled and self.mode in {"auto", "browser_only"}

    def redacted_proxy(self) -> str:
        return redact_url_secret(self.proxy_url)