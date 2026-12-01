"""Job-search & scraping toolkit utilities.

Public façade for the ``utils`` package. Re-exports the stable API from the
split modules so both of these work identically:

    from utils.http import AsyncHttpClient          # explicit module
    from utils      import AsyncHttpClient          # package-level

Module layout
-------------
http.py           → façade (kept stable for existing imports)
  ├── http_client.py     → AsyncHttpClient
  ├── http_limiter.py    → AsyncRateLimiter
  └── http_retry.py      → BackoffPolicy, compute_retry_delay, parse_retry_after

text.py           → façade (kept stable for existing imports)
  ├── text_url.py        → canonicalize_url, stable_job_id, host helpers
  ├── text_html.py       → clean_html, extract_links
  └── text_normalize.py  → normalize_company/title, redact_secrets, slugify, …

constants.py      → shared constants & is_retryable_status()
"""

from __future__ import annotations

# ── logger (same pattern as the rest of the package) ───────────────────────
try:
    from ..config import logger
except (ImportError, ValueError):                # standalone / top-level execution
    import logging

    logger = logging.getLogger(__name__)
    logger.debug("utils imported without parent package; using stdlib logger")

__version__ = "2.3.0"
__all__ = [
    "__version__",
    "logger",
    # ── HTTP ────────────────────────────────────────────────────────────────
    "AsyncHttpClient",
    "AsyncRateLimiter",
    "BackoffPolicy",
    "ACCEPT_HEADER",
    "USER_AGENT",
    "compute_retry_delay",
    "is_retryable_status",
    "parse_retry_after",
    # ── TEXT / URL / HTML ──────────────────────────────────────────────────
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
    "truncate_text",
]


# ── HTTP re-exports ────────────────────────────────────────────────────────
try:
    from .constants import ACCEPT_HEADER, USER_AGENT, is_retryable_status
    from .http_client import AsyncHttpClient
    from .http_limiter import AsyncRateLimiter
    from .http_retry import (
        BackoffPolicy,
        compute_retry_delay,
        parse_retry_after,
    )
    _http_ok = True
except ImportError as exc:                       # e.g. httpx not installed
    _http_ok = False
    logger.warning("utils.http re-exports unavailable: %s", exc)


# ── TEXT re-exports ────────────────────────────────────────────────────────
try:
    from .text_html import clean_html, extract_links
    from .text_normalize import (
        dedupe_preserving_order,
        normalize_company,
        normalize_title,
        normalize_whitespace,
        redact_secrets,
        slugify,
        truncate_text,
    )
    from .text_url import (
        canonicalize_url,
        extract_host,
        is_valid_url,
        stable_job_id,
        strip_www_host,
    )
    _text_ok = True
except ImportError as exc:
    _text_ok = False
    logger.warning("utils.text re-exports unavailable: %s", exc)


# ── self-test ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    assert _text_ok, "text sub-modules failed to import"
    # URL
    assert canonicalize_url("https://x.com/a/?utm_source=y#f") == "https://x.com/a"
    assert is_valid_url("not-a-url") is False
    assert extract_host("https://Example.com/x") == "example.com"
    assert strip_www_host("WWW.Example.com") == "example.com"
    assert stable_job_id("https://x.com/a") == stable_job_id("https://x.com/a")
    # HTML
    assert clean_html("<p>Hi&nbsp;<b>there</b></p>") == "Hi there"
    assert extract_links(
        '<a href="/a">A</a>', base_url="https://x.com/root"
    ) == ["https://x.com/a"]
    # Normalization
    assert normalize_company("Acme Inc.") == "acme"
    assert normalize_title("Sr. C# Engineer") == "sr c# engineer"
    assert redact_secrets("?api_key=abc&x=1") == "?api_key=[REDACTED]&x=1"
    assert slugify("Hello World!") == "hello-world"
    assert truncate_text("abcdef", 4) == "abc…"
    assert dedupe_preserving_order(["a", "b", "a"]) == ["a", "b"]

    if _http_ok:
        import asyncio as _asyncio
        import httpx as _httpx

        async def _run() -> None:
            async def _noop(_: float) -> None:
                return None

            def handler(_req: _httpx.Request) -> _httpx.Response:
                return _httpx.Response(200, json={"ok": True})

            async with AsyncHttpClient(
                transport=_httpx.MockTransport(handler),
                sleep=_noop,
                rate_limit=(5, 1.0),
            ) as client:
                resp = await client.get(
                    "https://example.com/x", request_tag="pkg-smoke"
                )
                assert resp.status_code == 200
                assert client.request_count("pkg-smoke") == 1

        _asyncio.run(_run())

        assert parse_retry_after("2") == 2.0
        assert is_retryable_status(503) is True
        assert is_retryable_status(404) is False

    print(f"utils {__version__}: all package self-tests passed "
          f"(text_ok={_text_ok}, http_ok={_http_ok})")