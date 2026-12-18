#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.4.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-18"

"""Async client for the private assistant digest API and local file reader."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx

from ..configs import logger
from ..configs.jobapplyconf import DEFAULT_DIGEST_TIMEOUT_SEC


class DigestClientError(RuntimeError):
    """Raised when the private assistant API cannot provide a digest."""


class DigestFileError(DigestClientError):
    """Raised when a local digest artifact cannot be read or parsed."""


class DigestClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_sec: float = DEFAULT_DIGEST_TIMEOUT_SEC,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("Assistant base URL is required")
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Assistant API key is required")
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers={"X-Applier-Key": api_key, "Accept": "application/json"},
            timeout=httpx.Timeout(timeout_sec),
            follow_redirects=False,
        )

    async def latest_digest(self) -> Mapping[str, Any]:
        logger.debug("Requesting latest digest from assistant API.")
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
        await self._client.aclose()

    async def __aenter__(self) -> DigestClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()


def load_digest_file(path: str | Path) -> Mapping[str, Any]:
    """Read a digest JSON from local disk."""
    p = Path(path)
    if not p.is_file():
        raise DigestFileError(f"Digest file not found: {p}")
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DigestFileError(f"Could not read digest file {p}: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise DigestFileError(f"Digest file {p} must contain a JSON object")
    logger.debug("Loaded digest JSON from %s (keys=%s).", p, list(payload.keys()))
    return payload
