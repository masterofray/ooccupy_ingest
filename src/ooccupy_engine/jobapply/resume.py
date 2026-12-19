#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.4.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-18"

"""Validate that the candidate's resume URL really returns a PDF."""

from dataclasses import dataclass

import httpx

from ..configs import logger
from ..configs.jobapplyconf import (
    DEFAULT_RESUME_TIMEOUT_SEC,
    MIN_PLAUSIBLE_RESUME_BYTES,
    PDF_CONTENT_TYPES,
)


@dataclass(frozen=True, slots=True)
class ResumeStatus:
    valid: bool
    url: str
    status_code: int | None
    content_type: str | None
    content_length: int | None
    reason: str = ""


async def validate_resume(
    url: str,
    *,
    timeout_sec: float = DEFAULT_RESUME_TIMEOUT_SEC,
) -> ResumeStatus:
    """Issue a HEAD request and classify the resume URL (fail-soft)."""
    logger.debug("Checking resume URL with timeout=%ss", timeout_sec)
    try:
        async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=True) as client:
            response = await client.head(url)
    except Exception as exc:
        logger.warning("Resume HEAD request failed: %s: %s", type(exc).__name__, exc)
        return ResumeStatus(
            valid=False, url=url, status_code=None,
            content_type=None, content_length=None,
            reason=f"transport: {type(exc).__name__}: {exc}",
        )

    content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    raw_len = response.headers.get("content-length")
    try:
        content_length = int(raw_len) if raw_len is not None else None
    except ValueError:
        content_length = None

    if response.status_code >= 400:
        return ResumeStatus(
            valid=False, url=url, status_code=response.status_code,
            content_type=content_type or None, content_length=content_length,
            reason=f"HTTP {response.status_code}",
        )

    if content_type and not any(content_type.startswith(p) for p in PDF_CONTENT_TYPES):
        return ResumeStatus(
            valid=False, url=url, status_code=response.status_code,
            content_type=content_type, content_length=content_length,
            reason=f"unexpected content-type: {content_type}",
        )

    if content_length is not None and content_length < MIN_PLAUSIBLE_RESUME_BYTES:
        return ResumeStatus(
            valid=False, url=url, status_code=response.status_code,
            content_type=content_type or None, content_length=content_length,
            reason=f"suspiciously small ({content_length} bytes)",
        )

    return ResumeStatus(
        valid=True, url=url, status_code=response.status_code,
        content_type=content_type or None, content_length=content_length,
    )
