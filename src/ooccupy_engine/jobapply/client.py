"""Async client for the private assistant digest API.

The client owns exactly one responsibility: fetch the latest scored
digest over HTTPS. It is deliberately paranoid:

* **No redirect following.** A 302 to a login page would otherwise turn a
  missing auth key into a silent "everything is fine" response.
* **No query-string logging.** URLs can contain signed tokens, so error
  messages never embed the raw URL.
* **Typed error class.** Callers catch :class:`DigestClientError` rather
  than ``httpx.HTTPError``, keeping the HTTP library out of the CLI layer.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin

import httpx


class DigestClientError(RuntimeError):
    """Raised when the private assistant API cannot provide a digest."""


class DigestClient:
    """Async client for reading the latest persisted job digest.

    Construct with the API's base URL and an applier API key (usually
    pulled from ``NEON_INGEST_URL`` and ``APPLIER_API_KEY`` env vars).
    Use as an async context manager so the underlying ``httpx``
    connection pool is always closed::

        async with DigestClient(base_url, api_key) as client:
            digest = await client.latest_digest()
    """

    def __init__(self, base_url: str, api_key: str, *, timeout_sec: float = 20.0) -> None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("Assistant base URL is required")
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Assistant API key is required")
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers={"X-Applier-Key": api_key, "Accept": "application/json"},
            timeout=httpx.Timeout(timeout_sec),
            # Never follow redirects — see the module docstring.
            follow_redirects=False,
        )

    async def latest_digest(self) -> Mapping[str, Any]:
        """Fetch the latest digest as a JSON object.

        Raises
        ------
        DigestClientError
            On any transport error, non-2xx status, or JSON that is not
            an object. The message never includes the request URL.
        """
        try:
            response = await self._client.get(
                urljoin(str(self._client.base_url), "assistant/digest/latest")
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise DigestClientError(
                f"Could not fetch the latest assistant digest ({type(exc).__name__})"
            ) from exc
        if not isinstance(payload, Mapping):
            raise DigestClientError("Assistant digest response must be a JSON object")
        return payload

    async def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    async def __aenter__(self) -> DigestClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()