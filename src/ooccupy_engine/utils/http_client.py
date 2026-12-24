#!/usr/bin/env python3

from __future__ import annotations
"""Bounded async HTTP transport with conditional GET and retry-after support."""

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

import httpx
import asyncio
from typing          import Any
from urllib.parse    import urlsplit
from collections.abc import Awaitable, Callable, Mapping
from ..configs       import logger
from .http_limiter  import AsyncRateLimiter
from .http_retry    import compute_retry_delay
from .constants      import (ACCEPT_HEADER,
                             DEFAULT_CONCURRENCY,
                             DEFAULT_CONNECT_TIMEOUT_SEC,
                             DEFAULT_RETRIES,
                             DEFAULT_TIMEOUT_SEC,
                             HARD_MAX_CONCURRENCY,
                             HARD_MAX_RETRIES,
                             HTTP_NOT_MODIFIED,
                             MAX_RETRY_AFTER_SEC,
                             USER_AGENT,
                             is_retryable_status)
from .http_retry import parse_retry_after

SleepFn = Callable[[float], Awaitable[None]]


class AsyncHttpClient:
    """Shared httpx session with global concurrency and transient-error retries.
    Backwards-compatible with the original ``utils.http.AsyncHttpClient``.
    Optional extras (all keyword-only and default off):
    * ``rate_limit=(max_calls, period_sec)`` — sliding-window rate limiter.
    * ``sleep=<async fn>`` — injectable sleeper (useful for tests).
    """
    def __init__(
        self,
        *,
        timeout_sec : float                            = DEFAULT_TIMEOUT_SEC,
        concurrency : int                              = DEFAULT_CONCURRENCY,
        retries     : int                              = DEFAULT_RETRIES,
        transport   : httpx.AsyncBaseTransport | None  = None,
        rate_limit  : tuple[int, float] | None         = None,
        sleep       : SleepFn | None                   = None,
    ) -> None:
        self._timeout        = httpx.Timeout(
            timeout_sec,
            connect=min(timeout_sec, DEFAULT_CONNECT_TIMEOUT_SEC),
        )
        self._semaphore      = asyncio.Semaphore(
            min(HARD_MAX_CONCURRENCY, max(1, concurrency))
        )
        self._retries        = min(HARD_MAX_RETRIES, max(0, retries))
        self._request_counts : dict[str, int] = {}
        self._sleep          : SleepFn        = sleep or asyncio.sleep
        self._rate_limiter   = (
            AsyncRateLimiter(rate_limit[0], rate_limit[1]) if rate_limit else None
        )
        self._client         = httpx.AsyncClient(
            timeout          = self._timeout,
            follow_redirects = True,
            headers          = {
                "User-Agent" : USER_AGENT,
                "Accept"     : ACCEPT_HEADER,
            },
            transport        = transport,
        )
        logger.debug(
            "AsyncHttpClient initialised (concurrency=%d, retries=%d, rate_limit=%s)",
            concurrency,
            self._retries,
            bool(rate_limit),
        )

    # ── retry backoff (kept for backwards compatibility) ────────────────────
    @staticmethod
    def _retry_delay(response: httpx.Response | None, attempt: int) -> float:
        return compute_retry_delay(response, attempt)

    # ── core request ────────────────────────────────────────────────────────
    async def request(
        self,
        method             : str,
        url                : str,
        *,
        params             : Mapping[str, Any] | None            = None,
        json_body          : Mapping[str, Any] | None            = None,
        headers            : Mapping[str, str] | None            = None,
        auth               : httpx.Auth | tuple[str, str] | None = None,
        allow_not_modified : bool                                = False,
        request_tag        : str | None                          = None,
        retry_min_interval_sec: float                           = 0.0,
    ) -> httpx.Response:
        """Send a request and retry network, 429, and 5xx failures only."""
        last_error : Exception | None = None
        target                        = urlsplit(url)
        host                          = target.hostname or "unknown"
        # Provider credentials sometimes live in the URL path (Jooble is one
        # example). Logs need only the host, never the path/query/user-info.
        safe_url_label = f"{target.scheme}://{host}/[path-redacted]"

        for attempt in range(self._retries + 1):
            response : httpx.Response | None = None
            try:
                async with self._semaphore:
                    if self._rate_limiter is not None:
                        await self._rate_limiter.acquire()
                    if request_tag:
                        self._request_counts[request_tag] = (
                            self._request_counts.get(request_tag, 0) + 1
                        )
                    logger.debug(
                        "HTTP %s %s (attempt %d/%d, host=%s)",
                        method.upper(),
                        safe_url_label,
                        attempt + 1,
                        self._retries + 1,
                        host,
                    )
                    response = await self._client.request(
                        method.upper(),
                        url,
                        params  = params,
                        json    = json_body,
                        headers = headers,
                        auth    = auth,
                    )

                if allow_not_modified and response.status_code == HTTP_NOT_MODIFIED:
                    logger.debug("HTTP 304 not modified for %s", safe_url_label)
                    return response

                response.raise_for_status()
                return response

            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = exc
                resp       = (
                    response if response is not None else getattr(exc, "response", None)
                )
                status     = resp.status_code if resp is not None else None
                retryable  = isinstance(exc, httpx.TransportError) or is_retryable_status(
                    status
                )
                retry_after = (
                    parse_retry_after(resp.headers.get("Retry-After"))
                    if resp is not None else None
                )
                if retry_after is not None and retry_after > MAX_RETRY_AFTER_SEC:
                    # Do not retry before a provider's longer Retry-After. The
                    # source collector records this value as a circuit cooldown.
                    retryable = False
                    logger.warning(
                        "HTTP retry deferred because provider Retry-After exceeds the bounded in-run wait",
                        extra={"host": host, "status": status, "retry_after_sec": int(retry_after)},
                    )
                if not retryable or attempt >= self._retries:
                    logger.warning(
                        "HTTP request giving up: host=%s status=%s attempt=%d error=%s",
                        host,
                        status,
                        attempt + 1,
                        type(exc).__name__,
                    )
                    break
                delay = self._retry_delay(resp, attempt)
                logger.warning(
                    "HTTP request failed; retrying",
                    extra={
                        "attempt"   : attempt + 1,
                        "host"      : host,
                        "status"    : status,
                        "delay_sec" : round(delay, 2),
                    },
                )
                # Search POST endpoints such as Jooble are read-only, but their
                # provider-specific pacing still applies between retry attempts.
                await self._sleep(max(delay, max(0.0, float(retry_min_interval_sec))))
            except Exception as exc:  # defensive: never leak raw errors
                logger.error(
                    "Unexpected HTTP transport error (host=%s, type=%s)",
                    host,
                    type(exc).__name__,
                )
                last_error = exc
                break

        if last_error is not None:
            raise last_error
        raise RuntimeError("HTTP request failed without an exception")

    # ── convenience wrappers ────────────────────────────────────────────────
    async def get(
        self,
        url                : str,
        *,
        headers            : Mapping[str, str] | None = None,
        params             : Mapping[str, Any] | None = None,
        allow_not_modified : bool                     = False,
    ) -> httpx.Response:
        return await self.request(
            "GET",
            url,
            headers            = headers,
            params             = params,
            allow_not_modified = allow_not_modified,
        )

    async def post(
        self,
        url       : str,
        *,
        json_body : Mapping[str, Any] | None            = None,
        headers   : Mapping[str, str] | None            = None,
        params    : Mapping[str, Any] | None            = None,
        auth      : httpx.Auth | tuple[str, str] | None = None,
    ) -> httpx.Response:
        return await self.request(
            "POST",
            url,
            params    = params,
            json_body = json_body,
            headers   = headers,
            auth      = auth,
        )

    async def head(
        self,
        url     : str,
        *,
        headers : Mapping[str, str] | None = None,
        params  : Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        return await self.request("HEAD", url, headers=headers, params=params)

    async def put(
        self,
        url       : str,
        *,
        json_body : Mapping[str, Any] | None            = None,
        headers   : Mapping[str, str] | None            = None,
        auth      : httpx.Auth | tuple[str, str] | None = None,
    ) -> httpx.Response:
        return await self.request(
            "PUT",
            url,
            json_body = json_body,
            headers   = headers,
            auth      = auth,
        )

    async def delete(
        self,
        url     : str,
        *,
        headers : Mapping[str, str] | None            = None,
        auth    : httpx.Auth | tuple[str, str] | None = None,
    ) -> httpx.Response:
        return await self.request("DELETE", url, headers=headers, auth=auth)

    # ── metrics / lifecycle ─────────────────────────────────────────────────
    def request_count(self, tag: str) -> int:
        """Number of real network attempts (incl. retries) for ``tag``."""
        return self._request_counts.get(tag, 0)

    def reset_request_counts(self) -> None:
        self._request_counts.clear()

    async def close(self) -> None:
        try:
            await self._client.aclose()
        except Exception:
            logger.exception("AsyncHttpClient.close() failed")

    async def __aenter__(self) -> "AsyncHttpClient":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()


# ── self-test ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import asyncio as _asyncio
    import httpx as _httpx

    async def _run() -> None:
        async def _noop_sleep(_: float) -> None:
            return None

        # 1) Happy path
        calls = {"n": 0}

        def handler(request: _httpx.Request) -> _httpx.Response:
            calls["n"] += 1
            return _httpx.Response(200, json={"ok": True})

        async with AsyncHttpClient(
            transport = _httpx.MockTransport(handler),
            sleep     = _noop_sleep,
        ) as client:
            resp = await client.get("https://example.com/x", request_tag="ok")
            assert resp.status_code             == 200
            assert client.request_count("ok")   == 1

        # 2) Retry on 503, then succeed
        state = {"n": 0}

        def flaky(request: _httpx.Request) -> _httpx.Response:
            state["n"] += 1
            if state["n"] == 1:
                return _httpx.Response(503)
            return _httpx.Response(200, json={"ok": True})

        async with AsyncHttpClient(
            transport = _httpx.MockTransport(flaky),
            retries   = 2,
            sleep     = _noop_sleep,
        ) as client:
            resp = await client.get("https://example.com/flaky", request_tag="flaky")
            assert resp.status_code               == 200
            assert client.request_count("flaky")  == 2

        # 3) 304 allowed
        def not_modified(request: _httpx.Request) -> _httpx.Response:
            return _httpx.Response(304)

        async with AsyncHttpClient(
            transport = _httpx.MockTransport(not_modified),
            sleep     = _noop_sleep,
        ) as client:
            resp = await client.get(
                "https://example.com/cond",
                allow_not_modified=True,
            )
            assert resp.status_code == 304

        # 4) Non-retryable 404 raises
        def not_found(request: _httpx.Request) -> _httpx.Response:
            return _httpx.Response(404)

        async with AsyncHttpClient(
            transport = _httpx.MockTransport(not_found),
            retries   = 3,
            sleep     = _noop_sleep,
        ) as client:
            try:
                await client.get("https://example.com/nope", request_tag="404")
            except _httpx.HTTPStatusError:
                pass
            else:
                raise AssertionError("expected HTTPStatusError for 404")
            assert client.request_count("404") == 1

        logger.info("http_client: all self-tests passed")

    _asyncio.run(_run())