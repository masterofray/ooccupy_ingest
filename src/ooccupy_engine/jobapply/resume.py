#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.3.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-14"


"""Validate that the candidate's resume URL really returns a PDF.

The old ``safe_https_url()`` check only validates the *shape* of the URL.
It cannot detect a 404, an HTML redirect, or a page that requires auth.
This module issues a small ``HEAD`` request to confirm the URL is live,
returns ``application/pdf``, and has a plausible content length.

Fail-soft: any network error, timeout, or unexpected response shape is
turned into a :class:`ResumeStatus` with ``valid=False`` and a
human-readable ``reason``. The planning run never aborts because of a
resume problem — it just records it and continues.
"""

import httpx
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class ResumeStatus:
    """Result of validating the resume URL.

    Attributes
    ----------
    valid:
        ``True`` iff the URL returned 2xx with a PDF-ish content type and
        a plausible size. When ``False``, every downstream consumer
        (briefs, cover letters) still works — they just annotate the
        problem in their output.
    url:
        The URL that was checked, verbatim.
    status_code:
        HTTP status, or ``None`` for transport-level failures.
    content_type:
        ``Content-Type`` header, or ``None``.
    content_length:
        ``Content-Length`` header as an int, or ``None``.
    reason:
        Human-readable explanation when ``valid`` is ``False``.
    """

    valid: bool
    url: str
    status_code: int | None
    content_type: str | None
    content_length: int | None
    reason: str = ""


#: Content-type prefixes accepted as "a PDF". ``application/octet-stream``
#: is included because some object stores serve PDFs under that umbrella.
_PDF_CONTENT_TYPES = ("application/pdf", "application/octet-stream")

#: Below this, the "PDF" is almost certainly an HTML error page.
_MIN_PLAUSIBLE_BYTES = 2_000


async def validate_resume(url: str, *, timeout_sec: float = 10.0) -> ResumeStatus:
    """Issue a HEAD request and classify the resume URL.

    Parameters
    ----------
    url:
        Already-validated HTTPS URL from
        :func:`matching.safe_https_url`.
    timeout_sec:
        Per-request timeout.

    Returns
    -------
    ResumeStatus
        Always returned; never raises. On network failure the status has
        ``valid=False`` and a reason of the form ``"transport: ..."``.
    """
    try:
        async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=True) as client:
            response = await client.head(url)
    except Exception as exc:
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

    if content_type and not any(content_type.startswith(p) for p in _PDF_CONTENT_TYPES):
        return ResumeStatus(
            valid=False, url=url, status_code=response.status_code,
            content_type=content_type, content_length=content_length,
            reason=f"unexpected content-type: {content_type}",
        )

    if content_length is not None and content_length < _MIN_PLAUSIBLE_BYTES:
        return ResumeStatus(
            valid=False, url=url, status_code=response.status_code,
            content_type=content_type or None, content_length=content_length,
            reason=f"suspiciously small ({content_length} bytes)",
        )

    return ResumeStatus(
        valid=True, url=url, status_code=response.status_code,
        content_type=content_type or None, content_length=content_length,
    )