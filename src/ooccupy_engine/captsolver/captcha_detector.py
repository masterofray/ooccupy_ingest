#!/usr/bin/env python3
from __future__ import annotations

"""Passive CAPTCHA widget/iframe detection for human-review flagging."""

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class CaptchaType(StrEnum):
    NONE = "none"
    RECAPTCHA_V2 = "recaptcha_v2"
    RECAPTCHA_V3 = "recaptcha_v3"
    HCAPTCHA = "hcaptcha"
    TURNSTILE = "turnstile"
    FUNCAPTCHA = "funcaptcha"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CaptchaDetection:
    detected: bool = False
    captcha_type: CaptchaType = CaptchaType.NONE
    sitekey: str = ""
    evidence: str = ""


_SITEKEY_PATTERNS: tuple[tuple[CaptchaType, re.Pattern[str], str], ...] = (
    (
        CaptchaType.TURNSTILE,
        re.compile(r'class=["\'][^"\']*\bcf-turnstile\b[^"\']*["\'][^>]*data-sitekey=["\']([^"\']+)["\']', re.I),
        "cf-turnstile-div",
    ),
    (
        CaptchaType.HCAPTCHA,
        re.compile(r'class=["\'][^"\']*\bh-captcha\b[^"\']*["\'][^>]*data-sitekey=["\']([^"\']+)["\']', re.I),
        "h-captcha-div",
    ),
    (
        CaptchaType.RECAPTCHA_V2,
        re.compile(r'class=["\'][^"\']*\bg-recaptcha\b[^"\']*["\'][^>]*data-sitekey=["\']([^"\']+)["\']', re.I),
        "g-recaptcha-div",
    ),
    (
        CaptchaType.RECAPTCHA_V3,
        re.compile(r'recaptcha/api\.js\?[^"\']*render=([0-9A-Za-z_-]{20,})', re.I),
        "recaptcha-v3-script",
    ),
    (
        CaptchaType.FUNCAPTCHA,
        re.compile(r'data-pkey=["\']([^"\']+)["\']', re.I),
        "funcaptcha-pkey",
    ),
)

_IFRAME_SRC_PATTERNS: tuple[tuple[CaptchaType, re.Pattern[str], str], ...] = (
    (CaptchaType.TURNSTILE, re.compile(r"challenges\.cloudflare\.com/cdn-cgi/challenge-platform", re.I), "turnstile-iframe"),
    (CaptchaType.HCAPTCHA, re.compile(r"hcaptcha\.com/captcha", re.I), "hcaptcha-iframe"),
    (CaptchaType.RECAPTCHA_V2, re.compile(r"google\.com/recaptcha/(?:api2|enterprise)/anchor", re.I), "recaptcha-iframe"),
    (CaptchaType.FUNCAPTCHA, re.compile(r"(?:arkoselabs|funcaptcha)\.com", re.I), "funcaptcha-iframe"),
)


def detect_captcha_from_html(html: str) -> CaptchaDetection:
    """Detect CAPTCHA vendor/type from HTML markup without generic word false positives."""
    raw = html or ""
    if not raw:
        return CaptchaDetection()

    for ctype, pattern, evidence in _SITEKEY_PATTERNS:
        match = pattern.search(raw)
        if match:
            return CaptchaDetection(
                detected=True,
                captcha_type=ctype,
                sitekey=match.group(1),
                evidence=evidence,
            )

    for ctype, pattern, evidence in _IFRAME_SRC_PATTERNS:
        if pattern.search(raw):
            return CaptchaDetection(
                detected=True,
                captcha_type=ctype,
                evidence=evidence,
            )

    lowered = raw.casefold()
    if "cf-turnstile" in lowered:
        return CaptchaDetection(detected=True, captcha_type=CaptchaType.TURNSTILE, evidence="cf-turnstile-token")
    if "h-captcha" in lowered or "hcaptcha-response" in lowered:
        return CaptchaDetection(detected=True, captcha_type=CaptchaType.HCAPTCHA, evidence="hcaptcha-token")
    if "g-recaptcha-response" in lowered:
        return CaptchaDetection(detected=True, captcha_type=CaptchaType.RECAPTCHA_V2, evidence="g-recaptcha-response")
    if "i am human" in lowered and "challenge" in lowered:
        return CaptchaDetection(detected=True, captcha_type=CaptchaType.UNKNOWN, evidence="human-check-text")

    return CaptchaDetection()


async def detect_captcha_on_page(page: Any, *, timeout_ms: int = 5000) -> CaptchaDetection:
    """Inspect a live Playwright page for CAPTCHA widgets/iframes."""
    try:
        frame_urls: list[str] = []
        for frame in getattr(page, "frames", []) or []:
            url = str(getattr(frame, "url", "") or "")
            if url:
                frame_urls.append(url)
        for url in frame_urls:
            for ctype, pattern, evidence in _IFRAME_SRC_PATTERNS:
                if pattern.search(url):
                    return CaptchaDetection(
                        detected=True,
                        captcha_type=ctype,
                        evidence=evidence,
                    )
    except Exception:
        pass

    try:
        html = await page.content() if timeout_ms <= 0 else await page.evaluate(
            "() => document.documentElement ? document.documentElement.outerHTML : ''"
        )
        return detect_captcha_from_html(str(html or ""))
    except Exception:
        return CaptchaDetection()
