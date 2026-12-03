#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-11-28"


import httpx
import asyncio
from typing          import Any
from collections.abc import Callable
from .api_client     import AssistantApi
from .exceptions     import AssistantApiError, AssistantFailoverError
from .tools          import register_tools


# Test configuration constants
PRIMARY_TEST_URL  : str = "https://ooccupy.arydatalabs.workers.dev"
FALLBACK_TEST_URL : str = "https://ooccupy.pages.dev"
TEST_API_KEY      : str = "test-applier-key-001"


class _DummyMcpServer:
    """Lightweight stub when testing tool handlers without running stdio transport."""

    def tool(self) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            return func

        return decorator


async def test_api_retry_and_failover() -> None:
    """Verify transient 503 errors retry on primary and fail over to the backup endpoint."""
    seen_hosts : list[str] = list()

    def handler(request: httpx.Request) -> httpx.Response:
        host : str = request.url.host
        seen_hosts.append(host)

        # Simulate primary endpoint outage so client must fail over
        if host == "primary.ooccupy.internal":
            return httpx.Response(503, json={"error": "Neon compute waking up"})

        # Backup Worker endpoint succeeds and echoes request parameters
        return httpx.Response(
            200,
            json = {
                "status" : "ok",
                "host"   : host,
                "limit"  : request.url.params.get("limit"),
                "score"  : request.url.params.get("min_score"),
            },
        )

    transport : httpx.MockTransport = httpx.MockTransport(handler)
    api       : AssistantApi      = AssistantApi(
    base_url     = PRIMARY_TEST_URL,
    api_key      = TEST_API_KEY,
    fallback_url = FALLBACK_TEST_URL,
    max_retries  = 1,
    backoff_sec  = 0.05,
    transport    = transport)

    try:
        tools  : dict[str, Any] = register_tools(_DummyMcpServer(), api)
        result : dict[str, Any] = await tools["search_jobs"](query="data scientist", min_score=150, limit=500)

        assert seen_hosts == [
            "primary.ooccupy.internal",
            "primary.ooccupy.internal",
            "ooccupy.arydatalabs.workers.dev",
        ]
        assert result["status"] == "ok"
        assert result["host"] == "ooccupy.arydatalabs.workers.dev"
        assert result["limit"] == "100"
        assert result["score"] == "100"
    finally:
        await api.close()


async def test_error_scenarios_and_tool_validation() -> None:
    """Verify fast-fail HTTP scenarios (401, 302), total failover error, and input guards."""
    call_count : int = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        path : str = request.url.path

        if path.endswith("/unauthorized"):
            return httpx.Response(401, json={"detail": "Invalid X-Applier-Key"})
        if path.endswith("/redirect"):
            return httpx.Response(302, headers={"location": "https://login.example.com"})
        return httpx.Response(502, json={"error": "Bad gateway"})

    transport : httpx.MockTransport = httpx.MockTransport(handler)
    api       : AssistantApi        = AssistantApi(
        base_url     = PRIMARY_TEST_URL,
        api_key      = TEST_API_KEY,
        fallback_url = FALLBACK_TEST_URL,
        max_retries  = 1,
        backoff_sec  = 0.05,
        transport    = transport,
    )

    try:
        # 1. Authentication failure must fail immediately in 1 attempt without failover
        try:
            await api.request("GET", "assistant/unauthorized")
            raise AssertionError("Expected AssistantApiError for 401 response")
        except AssistantApiError as exc:
            assert exc.status_code == 401
            assert call_count == 1

        # 2. Redirect response must raise a clear configuration error
        try:
            await api.request("GET", "assistant/redirect")
            raise AssertionError("Expected AssistantApiError for 302 redirect")
        except AssistantApiError as exc:
            assert exc.status_code == 302
            assert "NEON_INGEST_URL" in str(exc)

        # 3. Exhausting both primary and fallback endpoints raises AssistantFailoverError
        try:
            await api.request("GET", "assistant/down")
            raise AssertionError("Expected AssistantFailoverError when all endpoints fail")
        except AssistantFailoverError as exc:
            assert "All assistant API endpoints failed" in str(exc)

        # 4. Tool validation rejects invalid job comparison counts before network I/O
        tools : dict[str, Any] = register_tools(_DummyMcpServer(), api)
        try:
            await tools["compare_jobs"](["only-one-id"])
            raise AssertionError("Expected ValueError when fewer than 2 job IDs are supplied")
        except ValueError as exc:
            assert "between 2 and 5" in str(exc)
    finally:
        await api.close()


async def _run_all_tests() -> None:
    """Execute all unit tests sequentially when run as a standalone script."""
    await test_api_retry_and_failover()
    logger.info("[PASS] test_api_retry_and_failover")

    await test_error_scenarios_and_tool_validation()
    logger.info("[PASS] test_error_scenarios_and_tool_validation")


if __name__ == "__main__":
    asyncio.run(_run_all_tests())