#!/usr/bin/env python3

from __future__ import annotations
"""Public HTTP helpers. Re-exports from split modules.
Kept stable so existing imports keep working:
    from utils.http import AsyncHttpClient, USER_AGENT
Adds (advanced, non-breaking):
    BackoffPolicy, compute_retry_delay, parse_retry_after,
    is_retryable_status, AsyncRateLimiter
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
__modified__   = "2026-12-03"

try:
    from .http_client  import AsyncHttpClient
    from .http_limiter import AsyncRateLimiter
    from .constants    import (is_retryable_status,
                               ACCEPT_HEADER,
                               USER_AGENT)
    from .http_retry   import (BackoffPolicy,
                               compute_retry_delay,
                               parse_retry_after)
except ImportError:  # standalone execution fallback
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from http_client   import AsyncHttpClient  # type: ignore
    from http_limiter  import AsyncRateLimiter  # type: ignore
    from constants     import ( # type: ignore
                       is_retryable_status,
                       ACCEPT_HEADER,
                       USER_AGENT)
    from http_retry    import (  # type: ignore
                       BackoffPolicy,
                       compute_retry_delay,
                       parse_retry_after)

__all__ = ["AsyncHttpClient",
           "USER_AGENT",
           "ACCEPT_HEADER",
           "BackoffPolicy",
           "AsyncRateLimiter",
           "compute_retry_delay",
           "parse_retry_after",
           "is_retryable_status"]

if __name__ == "__main__":
    import asyncio as _asyncio
    import httpx as _httpx

    async def _run() -> None:
        async def _noop(_: float) -> None:
            return None

        def handler(request: _httpx.Request) -> _httpx.Response:
            return _httpx.Response(200, json={"ok": True})

        async with AsyncHttpClient(
            transport  = _httpx.MockTransport(handler),
            sleep      = _noop,
            rate_limit = (5, 1.0),
        ) as client:
            resp = await client.get("https://example.com/x",
                   request_tag="smoke")
            assert resp.status_code == 200
            assert client.request_count("smoke") == 1

        assert parse_retry_after("2") == 2.0
        assert is_retryable_status(503) is True
        logger.info("http: all façade self-tests passed")

    _asyncio.run(_run())
