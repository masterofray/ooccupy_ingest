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


"""Async client for the private assistant digest API.

The client owns exactly one responsibility: fetch the latest scored
digest over HTTPS. It is deliberately paranoid:

* **No redirect following.** A 302 to a login page would otherwise turn a
  missing auth key into a silent "everything is fine" response.
* **No query-string logging.** URLs can contain signed tokens, so error
  messages never embed the raw URL.
* **Typed error class.** Callers catch :class:`DigestClientError` rather
  than ``httpx.HTTPError``, keeping the HTTP library out of the CLI layer.

This module also ships :func:`load_digest_file`, a synchronous reader
for the same-tenant GitHub Actions case where the digest artifact is
already on disk and downloading it over HTTPS would be wasteful.
"""

import json
import httpx
from typing          import Any
from pathlib         import Path
from urllib.parse    import urljoin
from collections.abc import Mapping


class DigestClientError(RuntimeError):
    """Raised when the private assistant API cannot provide a digest."""


class DigestFileError(DigestClientError):
    """Raised when a local digest artifact cannot be read or parsed."""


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
            base_url = base_url.rstrip("/") + "/",
            headers  = {"X-Applier-Key": api_key, "Accept": "application/json"},
            timeout  = httpx.Timeout(timeout_sec),
            # Never follow redirects — see the module docstring.
            follow_redirects = False)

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
                urljoin(str(self._client.base_url), "assistant/digest/latest"))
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


def load_digest_file(path: str | Path) -> Mapping[str, Any]:
    """Read a digest JSON from local disk.
    Used by the GitHub Actions flow where the ``digest`` / ``scrape``
    step has already written its artifacts to ``artifacts/`` on the same
    runner. Accepts either a raw digest object (``{"items": [...]}``)
    or an envelope containing a ``digest`` key — the planner already
    handles both shapes.

    Args
        path: Filesystem path to the digest JSON file.

    Returns
        Mapping[str, Any]: The parsed digest. Guaranteed to be a mapping.

    Raises
    DigestFileError: When the file is missing, unreadable, 
                     not valid JSON, or its
                     top-level value is not a JSON object.
    """
    p = Path(path)
    if not p.is_file():
        raise DigestFileError(f"Digest file not found: {p}")
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DigestFileError(f"Could not read digest file {p}: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise DigestFileError(f"Digest file {p} must contain a JSON object")
    return payload

if __name__ == "__main__":
    pass
