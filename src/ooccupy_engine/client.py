"""Authenticated Neon API client with idempotent, retry-safe chunked requests."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urljoin
from uuid import uuid4

import httpx

from ooccupy_engine.models import JobRecord

LOGGER = logging.getLogger(__name__)


class NeonIngestionClient:
    """Reuse one HTTPS session for key lookups, ingestion and private assistant calls."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        assistant_api_key: str | None = None,
        timeout_sec: float = 20.0,
        chunk_size: int = 50,
        retries: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not base_url.strip():
            raise ValueError("Neon Function base URL is required")
        if not api_key.strip():
            raise ValueError("Ingestion API key is required")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "OOccupyDataEngine/2.3.0",
        }
        if assistant_api_key:
            headers["X-Applier-Key"] = assistant_api_key
        self.base_url = base_url.rstrip("/") + "/"
        self.chunk_size = max(1, min(100, chunk_size))
        self.retries = max(0, min(3, retries))
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_sec),
            headers=headers,
            follow_redirects=False,
            transport=transport,
        )

    def _endpoint(self, path: str) -> str:
        return urljoin(self.base_url, path.lstrip("/"))

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Retry only transient network/429/5xx failures, preserving idempotency headers."""
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                response = await self._client.request(method, self._endpoint(path), **kwargs)
                if response.status_code < 500 and response.status_code != 429:
                    return response
                response.raise_for_status()
                return response
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = exc
                retryable = isinstance(exc, httpx.TransportError) or (
                    exc.response.status_code == 429 or exc.response.status_code >= 500
                )
                if not retryable or attempt >= self.retries:
                    break
                delay = min(2**attempt, 8) + random.uniform(0, 0.3)
                LOGGER.warning("Transient Neon request failure", extra={"attempt": attempt + 1, "delay_sec": round(delay, 2), "path": path})
                await asyncio.sleep(delay)
        if last_error is not None:
            raise last_error
        raise RuntimeError("Neon request failed without an exception")

    async def fetch_recent_keys(self) -> set[tuple[str, str]]:
        response = await self._request("GET", "recent-keys")
        response.raise_for_status()
        payload = response.json()
        keys: set[tuple[str, str]] = set()
        for item in payload.get("keys", []):
            company_norm = item.get("company_norm")
            title_norm = item.get("title_norm")
            if isinstance(company_norm, str) and isinstance(title_norm, str):
                keys.add((company_norm, title_norm))
        LOGGER.info("Fetched recent role keys", extra={"count": len(keys)})
        return keys

    async def fetch_applied_keys(self) -> tuple[set[str], set[str]]:
        response = await self._request("GET", "applied-keys")
        response.raise_for_status()
        payload = response.json()
        urls: set[str] = set()
        hashes: set[str] = set()
        for item in payload.get("applied", []):
            if isinstance(item.get("job_url"), str):
                urls.add(item["job_url"])
            if isinstance(item.get("content_hash"), str):
                hashes.add(item["content_hash"])
        LOGGER.info("Fetched permanent applied-job exclusions", extra={"urls": len(urls), "content_hashes": len(hashes)})
        return urls, hashes

    async def fetch_source_health(self) -> dict[str, dict[str, Any]]:
        """Fetch per-source circuit, polling, quota, and conditional-request state."""
        response = await self._request("GET", "source-health")
        response.raise_for_status()
        result: dict[str, dict[str, Any]] = {}
        for item in response.json().get("sources", []):
            name = item.get("source")
            if isinstance(name, str):
                result[name] = dict(item)
        LOGGER.info("Fetched source operation state", extra={"sources": len(result)})
        return result

    async def fetch_source_quality(
        self, *, source: str | None = None, limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Fetch bounded historical quality and schema-drift telemetry."""
        safe_limit = max(1, min(100, int(limit)))
        params: dict[str, Any] = {"limit": safe_limit}
        if source:
            params["source"] = source
        response = await self._request("GET", "source-quality", params=params)
        response.raise_for_status()
        payload = response.json()
        rows = payload.get("runs", [])
        return [dict(item) for item in rows if isinstance(item, dict)]

    async def ingest_jobs(
        self,
        jobs: Iterable[JobRecord],
        *,
        run_trigger: str,
        source_metrics: Iterable[Mapping[str, Any]] = (),
        source_errors: Iterable[Mapping[str, Any]] = (),
    ) -> list[dict[str, Any]]:
        """Post <=100 jobs per request and replay a failed request with the same idempotency key."""
        materialized = list(jobs)
        metrics = [dict(item) for item in source_metrics]
        errors = [dict(item) for item in source_errors]
        chunks = [materialized[start : start + self.chunk_size] for start in range(0, len(materialized), self.chunk_size)] or [[]]
        responses: list[dict[str, Any]] = []
        for index, chunk in enumerate(chunks, start=1):
            idempotency_key = str(uuid4())
            payload = {
                "run_trigger": run_trigger,
                "jobs": [job.to_payload() for job in chunk],
                "source_metrics": metrics if index == 1 else [],
                "source_errors": errors if index == 1 else [],
            }
            response = await self._request(
                "POST", "ingest", json=payload, headers={"Idempotency-Key": idempotency_key},
            )
            response.raise_for_status()
            result = response.json()
            responses.append(result)
            LOGGER.info(
                "Neon ingestion batch completed",
                extra={
                    "batch": index, "batches": len(chunks), "received": result.get("received", len(chunk)),
                    "inserted": result.get("inserted", 0), "skipped_duplicates": result.get("skipped_duplicates", 0),
                    "skipped_applied": result.get("skipped_applied", 0), "deleted_expired": result.get("deleted_expired", 0),
                    "run_id": result.get("run_id"), "idempotent_replay": result.get("idempotent_replay", False),
                },
            )
        return responses

    async def run_digest(
        self,
        *,
        max_jobs: int = 50,
        trigger_source: str = "manual",
        include_ai: bool = True,
        min_score: int = 0,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        if "X-Applier-Key" not in self._client.headers:
            raise RuntimeError("APPLIER_API_KEY is required to trigger assistant digest processing")
        response = await self._request(
            "POST", "assistant/digest",
            json={"max_jobs": max_jobs, "min_score": min_score, "include_ai": include_ai, "trigger_source": trigger_source, "run_id": run_id},
        )
        response.raise_for_status()
        result = response.json()
        LOGGER.info("Assistant digest persisted", extra={"digest_id": result.get("digest_id"), "jobs": result.get("jobs_evaluated")})
        return result

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> NeonIngestionClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()
