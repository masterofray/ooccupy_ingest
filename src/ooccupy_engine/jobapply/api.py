"""Read the latest OOccupy digest from the private assistant API."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin

import httpx


class AssistantAPIError(RuntimeError):
    """Raised when the private assistant API cannot provide a digest."""


class AssistantAPI:
    """Small async client for reading the latest persisted job digest."""

    def __init__(self, base_url: str, api_key: str, *, timeout_sec: float = 20.0) -> None:
        if not base_url.strip() or not api_key.strip():
            raise ValueError("Assistant base URL and API key are required")
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers={"X-Applier-Key": api_key, "Accept": "application/json"},
            timeout=httpx.Timeout(timeout_sec),
            follow_redirects=False,
        )

    async def latest_digest(self) -> Mapping[str, Any]:
        """Fetch latest digest records, never following redirects to a login page."""
        try:
            response = await self._client.get(urljoin(str(self._client.base_url), "assistant/digest/latest"))
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AssistantAPIError(f"Could not fetch the latest assistant digest ({type(exc).__name__})") from exc
        if not isinstance(payload, Mapping):
            raise AssistantAPIError("Assistant digest response must be a JSON object")
        return payload

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> AssistantAPI:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()
