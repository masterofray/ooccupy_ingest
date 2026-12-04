#!/usr/bin/env python3

from __future__ import annotations
"""Job-search and scraping toolkit utilities.
Public facade for the ``utils`` package. Re-exports the stable API from
the split sub-modules so both import styles work identically:
    from utils.http_client import AsyncHttpClient
    from utils import AsyncHttpClient
"""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-02"

from ..configs import logger

__all__ = ["ACCEPT_HEADER",
           "AsyncHttpClient",
           "AsyncRateLimiter",
           "BackoffPolicy",
           "USER_AGENT",
           "compute_retry_delay",
           "is_retryable_status",
           "parse_retry_after",
           "canonicalize_url",
           "clean_html",
           "dedupe_preserving_order",
           "extract_host",
           "extract_links",
           "is_valid_url",
           "normalize_company",
           "normalize_title",
           "normalize_whitespace",
           "redact_secrets",
           "slugify",
           "stable_job_id",
           "strip_www_host",
           "truncate_text"]

# HTTP and retry re-exports
try:
    from .constants     import (ACCEPT_HEADER, 
                                USER_AGENT, 
                                is_retryable_status)
    from .http_client   import AsyncHttpClient
    from .http_limiter  import AsyncRateLimiter
    from .http_retry    import (BackoffPolicy,
                                compute_retry_delay,
                                parse_retry_after)

    _http_ok = True
except ImportError as exc:
    _http_ok = False
    logger.warning("utils HTTP re-exports unavailable: %s", exc)

# Text, URL, and HTML re-exports
try:
    from .text_html     import clean_html, extract_links
    from .text_normalize import (dedupe_preserving_order,
                               normalize_company,
                               normalize_title,
                               normalize_whitespace,
                               redact_secrets,
                               slugify,
                               truncate_text)
    from .text_url      import (canonicalize_url,
                                extract_host,
                                is_valid_url,
                                stable_job_id,
                                strip_www_host)
    _text_ok = True
except ImportError as exc:
    _text_ok = False
    logger.warning("utils text re-exports unavailable: %s", exc)


def run_self_test() -> None:
    assert _text_ok, "text sub-modules failed to import"
    assert (canonicalize_url("https://x.com/a/?utm_source=y#f")
            == "https://x.com/a")
    assert is_valid_url("not-a-url") is False
    assert extract_host("https://Example.com/x") == "example.com"
    assert strip_www_host("WWW.Example.com") == "example.com"
    assert stable_job_id("https://x.com/a") == stable_job_id(
            "https://x.com/a")

    # HTML helpers
    assert clean_html("<p>Hi&nbsp;<b>there</b></p>") == "Hi there"
    assert extract_links(
            '<a href="/a">A</a>', base_url="https://x.com/root"
            ) == ["https://x.com/a"]

    # Text normalization helpers
    assert normalize_company("Acme Inc.") == "acme"
    assert normalize_title("Sr. C# Engineer") == "sr c# engineer"
    assert redact_secrets("?api_key=abc&x=1") == "?api_key=[REDACTED]&x=1"
    assert slugify("Hello World!") == "hello-world"
    assert truncate_text("abcdef", 4) == "abc\u2026"
    assert dedupe_preserving_order(["a", "b", "a"]) == ["a", "b"]

    if _http_ok:
        import asyncio
        import httpx

        async def _run_async_check() -> None:
            async def _noop(_: float) -> None:
                return None

            def _handler(_req: httpx.Request) -> httpx.Response:
                return httpx.Response(200, json={"ok": True})

            async with AsyncHttpClient(
                transport  = httpx.MockTransport(_handler),
                sleep      = _noop,
                rate_limit = (5, 1.0),
            ) as client:
                resp = await client.request(
                "GET", "https://example.com/x", request_tag = "pkg-smoke")
                assert resp.status_code == 200
                assert client.request_count("pkg-smoke") == 1

        asyncio.run(_run_async_check())
        assert parse_retry_after("2") == 2.0
        assert is_retryable_status(503) is True
        assert is_retryable_status(404) is False

    logger.info(
        f"utils {__version__}: self-tests passed "
        f"(text_ok={_text_ok}, http_ok={_http_ok})")

if __name__ == "__main__":
    run_self_test()