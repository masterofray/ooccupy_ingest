"""Bounded async HTTP transport with conditional GET and retry-after support."""

from __future__ import annotations

import asyncio
import email.utils
import logging
import random
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

LOGGER = logging.getLogger(__name__)
USER_AGENT = (
    "Mozilla/5.0 (compatible; OOccupyDataEngine/2.2; "
    "+https://github.com/ooccupy-data-engine)"
)


class AsyncHttpClient:
    """Shared httpx session with global concurrency and transient-error retries."""

    def __init__(
        self,
        *,
        timeout_sec: float = 20.0,
        concurrency: int = 5,
        retries: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._timeout = httpx.Timeout(timeout_sec, connect=min(timeout_sec, 10.0))
        self._semaphore = asyncio.Semaphore(min(5, max(1, concurrency)))
        self._retries = min(3, max(0, retries))
        self._request_counts: dict[str, int] = dict()
        self._client = httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, application/rss+xml, application/atom+xml, text/xml, text/html;q=0.9, */*;q=0.8",
            },
            transport=transport,
        )

    @staticmethod
    def _retry_delay(response: httpx.Response | None, attempt: int) -> float:
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    return min(120.0, max(0.0, float(retry_after)))
                except ValueError:
                    try:
                        parsed = email.utils.parsedate_to_datetime(retry_after)
                        return min(120.0, max(0.0, (parsed - datetime.now(UTC)).total_seconds()))
                    except (TypeError, ValueError, OverflowError):
                        pass
        base = min(2**attempt, 16)
        return base + random.uniform(0.0, base * 0.35)

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        auth: httpx.Auth | tuple[str, str] | None = None,
        allow_not_modified: bool = False,
        request_tag: str | None = None,
    ) -> httpx.Response:
        """Send a request and retry network, 429, and 5xx failures only."""
        last_error: Exception | None = None
        for attempt in range(self._retries + 1):
            response: httpx.Response | None = None
            try:
                async with self._semaphore:
                    if request_tag:
                        self._request_counts[request_tag] = self._request_counts.get(request_tag, 0) + 1
                    response = await self._client.request(
                        method.upper(), url, params=params, json=json_body,
                        headers=headers, auth=auth,
                    )
                if allow_not_modified and response.status_code == 304:
                    return response
                if response.status_code == 429 or response.status_code >= 500:
                    response.raise_for_status()
                response.raise_for_status()
                return response
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = exc
                retryable = isinstance(exc, httpx.TransportError) or (
                    exc.response.status_code == 429 or exc.response.status_code >= 500
                )
                if not retryable or attempt >= self._retries:
                    break
                delay = self._retry_delay(response if response is not None else getattr(exc, "response", None), attempt)
                target = urlsplit(url)
                LOGGER.warning(
                    "HTTP request failed; retrying",
                    extra={
                        "attempt": attempt + 1,
                        "host": target.hostname or "unknown",
                        "status": response.status_code if response is not None else None,
                        "delay_sec": round(delay, 2),
                    },
                )
                await asyncio.sleep(delay)
        if last_error is not None:
            raise last_error
        raise RuntimeError("HTTP request failed without an exception")

    def request_count(self, tag: str) -> int:
        """Return the number of actual network attempts (including retries) for a tag."""
        return self._request_counts.get(tag, 0)

    async def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        allow_not_modified: bool = False,
    ) -> httpx.Response:
        return await self.request(
            "GET", url, headers=headers, params=params, allow_not_modified=allow_not_modified,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> AsyncHttpClient:
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()
