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

import json
import httpx
import asyncio
from typing      import Any
from .exceptions import AssistantApiError, AssistantFailoverError


# Default client tuning constants for primary and failover requests
DEFAULT_TIMEOUT_SECONDS : float          = 25.0
DEFAULT_CONNECT_TIMEOUT : float          = 8.0
DEFAULT_MAX_RETRIES     : int            = 2
DEFAULT_BACKOFF_SECONDS : float          = 0.6
RETRYABLE_STATUS_CODES  : frozenset[int] = frozenset({429, 500, 502, 503, 504})


class AssistantApi:
    """Resilient async HTTP client with exponential backoff and endpoint failover."""

    def __init__(
        self,
        base_url     : str,
        api_key      : str,
        fallback_url : str                     = "",
        max_retries  : int                     = DEFAULT_MAX_RETRIES,
        backoff_sec  : float                   = DEFAULT_BACKOFF_SECONDS,
        transport    : httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # Validate mandatory credentials before creating network resources
        if not base_url.strip() or not api_key.strip():
            raise ValueError("NEON_INGEST_URL and APPLIER_API_KEY are required")

        # Build an ordered, deduplicated list of primary and backup endpoints
        candidates : list[str] = [base_url.strip().rstrip("/")]
        clean_fb   : str       = fallback_url.strip().rstrip("/")
        if clean_fb and clean_fb not in candidates:
            candidates.append(clean_fb)

        self.base_urls   : list[str] = candidates
        self.max_retries : int       = max(0, int(max_retries))
        self.backoff_sec : float     = max(0.05, float(backoff_sec))

        # Omit Content-Type globally so httpx sends it only when a JSON body exists
        self.client : httpx.AsyncClient = httpx.AsyncClient(
            timeout          = httpx.Timeout(DEFAULT_TIMEOUT_SECONDS, connect=DEFAULT_CONNECT_TIMEOUT),
            headers          = {
                "X-Applier-Key" : api_key.strip(),
                "Accept"        : "application/json",
            },
            follow_redirects = False,
            transport        = transport,
        )

    @staticmethod
    def _extract_error_detail(response: httpx.Response) -> str:
        """Extract a readable error message from a JSON or plain-text payload."""
        try:
            payload : Any = response.json()
            if isinstance(payload, dict):
                for key in ("detail", "error", "message"):
                    value : Any = payload.get(key)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
        except (ValueError, json.JSONDecodeError):
            pass

        snippet : str = response.text.strip()[:240]
        return snippet or response.reason_phrase or "Unknown HTTP error"

    @staticmethod
    def _parse_retry_after(response: httpx.Response, default_delay: float) -> float:
        """Honor numeric Retry-After headers within a safe upper bound."""
        raw_header : str = response.headers.get("retry-after", "").strip()
        if raw_header.isdigit():
            return min(10.0, max(0.1, float(raw_header)))
        return default_delay

    async def request(
        self,
        method : str,
        path   : str,
        *,
        params : dict[str, Any] | None = None,
        body   : dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute an HTTP request with scenario error handling, retries, and failover."""
        clean_path : str       = path.lstrip("/")
        errors     : list[str] = []

        # Try the primary endpoint first, then fail over to backup endpoints
        for base_url in self.base_urls:
            target_url : str = f"{base_url}/{clean_path}"

            # Retry transient network faults or Neon cold starts on the current endpoint
            for attempt in range(self.max_retries + 1):
                delay : float = self.backoff_sec * (2 ** attempt)

                try:
                    response : httpx.Response = await self.client.request(
                        method,
                        target_url,
                        params = params,
                        json   = body,
                    )
                except httpx.TimeoutException as exc:
                    # Scenario 1: Request timed out (common during Neon compute wake-up)
                    errors.append(f"{target_url} timed out ({type(exc).__name__})")
                    if attempt < self.max_retries:
                        await asyncio.sleep(delay)
                        continue
                    break
                except httpx.RequestError as exc:
                    # Scenario 2: DNS, TLS, or socket connection failure
                    errors.append(f"{target_url} network error ({exc})")
                    if attempt < self.max_retries:
                        await asyncio.sleep(delay)
                        continue
                    break

                status : int = response.status_code

                # Scenario 3: Unexpected HTTP redirect while redirects are disabled
                if 300 <= status < 400:
                    location : str = response.headers.get("location", "unknown")
                    raise AssistantApiError(
                        f"Assistant API redirected ({status}) to {location}; verify NEON_INGEST_URL",
                        status_code = status,
                        endpoint    = target_url,
                    )

                # Scenario 4: Authentication or authorization failure (fail fast, no retry)
                if status in (401, 403):
                    detail : str = self._extract_error_detail(response)
                    raise AssistantApiError(
                        f"Assistant API authentication failed ({status}): {detail}",
                        status_code = status,
                        endpoint    = target_url,
                    )

                # Scenario 5: Invalid payload or missing resource (deterministic client error)
                if status in (400, 404, 422):
                    detail : str = self._extract_error_detail(response)
                    raise AssistantApiError(
                        f"Assistant API rejected request ({status}): {detail}",
                        status_code = status,
                        endpoint    = target_url,
                    )

                # Scenario 6: Rate limit or transient upstream error (retry, then fail over)
                if status in RETRYABLE_STATUS_CODES:
                    detail    : str   = self._extract_error_detail(response)
                    wait_time : float = self._parse_retry_after(response, delay) if status == 429 else delay
                    errors.append(f"{target_url} returned {status}: {detail}")
                    if attempt < self.max_retries:
                        await asyncio.sleep(wait_time)
                        continue
                    break

                # Scenario 7: Any remaining non-2xx HTTP error
                if status >= 400:
                    detail : str = self._extract_error_detail(response)
                    raise AssistantApiError(
                        f"Assistant API error ({status}): {detail}",
                        status_code = status,
                        endpoint    = target_url,
                    )

                # Scenario 8: Validate JSON content-type and decode payload safely
                content_type : str = response.headers.get("content-type", "").lower()
                if "application/json" not in content_type:
                    raise AssistantApiError(
                        f"Assistant API returned a non-JSON response ({content_type or 'missing content-type'})",
                        status_code = status,
                        endpoint    = target_url,
                    )

                try:
                    result : Any = response.json()
                except (ValueError, json.JSONDecodeError) as exc:
                    raise AssistantApiError(
                        f"Assistant API returned malformed JSON: {exc}",
                        status_code = status,
                        endpoint    = target_url,
                    ) from exc

                if not isinstance(result, dict):
                    raise AssistantApiError(
                        "Assistant API returned an unexpected non-object JSON payload",
                        status_code = status,
                        endpoint    = target_url,
                    )

                return result

        # All configured primary and fallback endpoints failed after retries
        summary : str = "; ".join(errors) if errors else "No endpoints configured"
        raise AssistantFailoverError(
            f"All assistant API endpoints failed after retries: {summary}",
            endpoint = self.base_urls[-1],
        )

    async def close(self) -> None:
        """Close the underlying HTTP connection pool cleanly."""
        await self.client.aclose()

if __name__ == '__main__':
    pass
