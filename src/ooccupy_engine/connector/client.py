#!/usr/bin/env python3

'''
**Authenticated Neon API client with idempotent, retry-safe chunked requests and failover.**
This script provides an asynchronous HTTP client (`NeonIngestionClient`) 
that connects your job-scraping pipeline to your Neon backend API. Its 
main purpose is to handle data synchronization safely: it fetches lists 
of recently seen and previously applied jobs to prevent duplicate scraping, 
monitors scraper source health and quality, uploads newly collected 
job records in fixed-size batches, and triggers AI assistant digest 
evaluations. To keep production runs reliable, the client reuses persistent 
HTTPS connections, attaches a unique idempotency key to every upload batch 
so retries never create duplicate records, backs off automatically during 
rate limits or server errors, and fails over to a backup endpoint if the 
primary server goes down.

To use the client in your code, initialize it inside an `async with` block 
using your primary base URL and API key, along with optional settings like 
`assistant_api_key` (required for digest calls) and `fallback_base_url` 
(for automatic failover). Inside that block, call `await client.fetch_recent_keys()` 
and `await client.fetch_applied_keys()` before scraping to filter out 
known roles, pass your scraped `JobRecord` items into `await client.ingest_jobs()` 
to upload them in chunks, and call `await client.run_digest()` afterward 
to score and summarize the new listings. Running inside `async with` ensures 
all network sessions close cleanly once your task finishes, and you can 
execute the file directly from your terminal anytime to run the built-in 
mock tests and verify retry and failover behavior offline.
'''

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.1.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-11-26"

import json
import httpx
import random
import asyncio
from typing          import Any
from uuid            import uuid4
from urllib.parse    import urljoin
from collections.abc import Iterable, Mapping
from ..configs       import logger
from ..core          import JobRecord

class NeonFailoverError(RuntimeError):
    """Raised when primary and fallback endpoints both
    fail to complete a request.
    """


class NeonIngestionClient:
    """Async HTTP client for Neon API operations.

    Reuses persistent HTTPS sessions for key lookups,
    batch job ingestion, assistant digest calls, and
    automatic endpoint failover.
    """

    def __init__(self,
                 base_url                   : str,
                 api_key                    : str,
                 *,
                 assistant_api_key          : str | None                      = None,
                 fallback_base_url          : str | None                      = None,
                 fallback_api_key           : str | None                      = None,
                 fallback_assistant_api_key : str | None                      = None,
                 timeout_sec                : float                           = 20.0,
                 chunk_size                 : int                             = 50,
                 retries                    : int                             = 3,
                 transport                  : httpx.AsyncBaseTransport | None = None,
                 fallback_transport         : httpx.AsyncBaseTransport | None = None) -> None:
        # Validate required primary URL and API key.
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("Neon Function base URL is required")
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Ingestion API key is required")

        # Normalize base URL and clamp batch/retry limits
        # to safe operational bounds.
        self.base_url   = base_url.strip().rstrip("/") + "/"
        self.last_failed_batches : list[str] = list()
        self.chunk_size = max(1, min(100, int(chunk_size)))
        self.retries    = max(0, min(3, int(retries)))

        # Check if fallback uses a separate API key.
        # Used later to decide if 401/403 triggers
        # a failover attempt.
        self._has_distinct_fallback_key = bool(isinstance(fallback_api_key, str)
                                               and fallback_api_key.strip()
                                               and fallback_api_key.strip() != api_key.strip())

        # Build primary session with redirects disabled
        # to catch unexpected auth/login redirects.
        primary_headers = self._build_headers(
                          api_key           = api_key.strip(),
                          assistant_api_key = assistant_api_key)
        self._client    = httpx.AsyncClient(
                          timeout          = httpx.Timeout(timeout_sec),
                          headers          = primary_headers,
                          follow_redirects = False,
                          transport        = transport)

        # Configure optional fallback session if a backup
        # URL is provided, inheriting primary keys when
        # dedicated fallback keys are omitted.
        self.fallback_base_url : str | None               = None
        self._fallback_client  : httpx.AsyncClient | None = None
        if isinstance(fallback_base_url, str) and fallback_base_url.strip():
            self.fallback_base_url    = fallback_base_url.strip().rstrip("/") + "/"
            resolved_fb_key           = (fallback_api_key.strip()
                                         if isinstance(fallback_api_key, str) and fallback_api_key.strip()
                                         else api_key.strip())
            resolved_fb_assistant_key = (fallback_assistant_api_key
                                         if fallback_assistant_api_key is not None
                                         else assistant_api_key)
            fallback_headers          = self._build_headers(
                                        api_key           = resolved_fb_key,
                                        assistant_api_key = resolved_fb_assistant_key)
            self._fallback_client     = httpx.AsyncClient(
                                        timeout          = httpx.Timeout(timeout_sec),
                                        headers          = fallback_headers,
                                        follow_redirects = False,
                                        transport        = fallback_transport if fallback_transport is not None else transport)

    @staticmethod
    def _build_headers(api_key: str, assistant_api_key: str | None) -> dict[str, str]:
        # Attach Bearer auth and optional applier key
        # required for assistant digest endpoints.
        headers = {
            "Authorization" : f"Bearer {api_key}",
            "Accept"        : "application/json",
            "Content-Type"  : "application/json",
            "User-Agent"    : "OOccupyDataEngine/2.3.0"}
        if isinstance(assistant_api_key, str) and assistant_api_key.strip():
            headers["X-Applier-Key"] = assistant_api_key.strip()
        return headers

    @staticmethod
    def _conform_payload(payload: dict[str, Any]) -> dict[str, Any]:
        """Clamp a job payload to the server contract (zod + Postgres column limits).

        Python accepts values the backend rejects, e.g. salaries above INTEGER range
        (IDR/KRW ranges), overlong tags or labels. Dropping an unusable optional value is
        better than losing the entire job, so out-of-range optionals become None.
        """
        int32_max = 2_147_483_647
        safe_int  = 9_007_199_254_740_991
        out       = dict(payload)

        for key in ("salary_min", "salary_max"):
            value = out.get(key)
            if isinstance(value, (int, float)) and (value < 0 or value > int32_max):
                out["salary_min"] = out["salary_max"] = None
                out["salary_raw"] = out.get("salary_raw")
                break
        lo, hi = out.get("salary_min"), out.get("salary_max")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and hi < lo:
            out["salary_min"], out["salary_max"] = hi, lo
        for key in ("salary_min_annualized", "salary_max_annualized"):
            value = out.get(key)
            if isinstance(value, (int, float)) and (value < 0 or value > safe_int):
                out["salary_min_annualized"] = out["salary_max_annualized"] = None
                break

        limits = {"salary_raw": 500, "salary_currency": 8, "employment_type": 32, "seniority": 32,
                  "title": 500, "company": 300, "location": 500, "description": 40_000, "source": 100}
        for key, limit in limits.items():
            value = out.get(key)
            if isinstance(value, str) and len(value) > limit:
                out[key] = value[:limit]

        tags = out.get("tags")
        if isinstance(tags, list):
            out["tags"] = [str(tag).strip()[:80] for tag in tags if str(tag).strip()][:50]
        flags = out.get("quality_flags")
        if isinstance(flags, list):
            out["quality_flags"] = [str(flag).strip()[:80] for flag in flags if str(flag).strip()][:40]
        return out

    @staticmethod
    def _endpoint(base: str, path: str) -> str:
        # Safely join base URL and relative API path.
        return urljoin(base, path.lstrip("/"))

    @staticmethod
    def _compute_backoff(attempt: int, response: httpx.Response | None = None) -> float:
        # Respect server Retry-After header on HTTP 429
        # rate limits, capped between 0.1s and 15.0s.
        if response is not None and response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    return max(0.1, min(15.0, float(retry_after)))
                except ValueError:
                    pass

        # Fall back to capped exponential backoff
        # (1s, 2s, 4s, max 8s) plus random jitter
        # to prevent synchronized retry spikes.
        return min(2**attempt, 8) + random.uniform(0, 0.3)

    def _should_failover(self, exc: Exception) -> bool:
        # Abort failover if no backup client exists.
        if self._fallback_client is None or self.fallback_base_url is None:
            return False

        # Fail over on network/timeout transport errors.
        if isinstance(exc, httpx.TransportError):
            return True

        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            # Fail over on 5xx server errors, 404/408/429,
            # or unexpected 3xx redirects.
            if status >= 500 or status in {404, 408, 429} or (300 <= status < 400):
                return True
            # Fail over on auth errors only when fallback
            # has its own distinct API key.
            if status in {401, 403} and self._has_distinct_fallback_key:
                return True

        return False

    async def _send_with_retry(self,
                               client       : httpx.AsyncClient,
                               base_url     : str,
                               method       : str,
                               path         : str,
                               *,
                               target_label : str,
                               **kwargs     : Any) -> httpx.Response:
        """Send request with bounded retries.

        Retries only transient network, 429, or 5xx
        errors while preserving idempotency headers.
        """
        last_error : Exception | None = None
        url                           = self._endpoint(base_url, path)

        for attempt in range(self.retries + 1):
            try:
                response = await client.request(method, url, **kwargs)

                # Treat 3xx redirects as errors because
                # auto-redirects are disabled.
                if 300 <= response.status_code < 400:
                    raise httpx.HTTPStatusError(
                          f"Unexpected redirect ({response.status_code}) from {url}",
                          request  = response.request,
                          response = response)

                # Return immediately on 2xx success or
                # non-retryable 4xx client errors.
                if response.status_code < 500 and response.status_code != 429:
                    if response.status_code >= 400:
                        logger.warning(
                            "Neon rejected request",
                            extra={"target": target_label, "path": path,
                                   "status": response.status_code, "body": response.text[:800]})
                    return response

                # Surface the server's own error body (e.g. {"error":..., "sqlstate":...}).
                # It is our own JSON and never contains credentials.
                logger.warning(
                    "Neon returned an error response",
                    extra={"target": target_label, "path": path,
                           "status": response.status_code, "body": response.text[:300]})

                # Trigger HTTPStatusError for 429 or 5xx.
                response.raise_for_status()
                return response
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = exc
                resp       = exc.response if isinstance(exc, httpx.HTTPStatusError) else None

                # Only retry network errors, 429, or 5xx.
                retryable = (isinstance(exc, httpx.TransportError)
                             or (resp is not None and (resp.status_code == 429 or resp.status_code >= 500)))

                # Stop retrying on non-retryable errors or
                # once max retry attempts are exhausted.
                if not retryable or attempt >= self.retries:
                    break

                delay = self._compute_backoff(attempt, resp)
                logger.warning(
                    "Transient Neon request failure",
                    extra={
                        "target"    : target_label,
                        "attempt"   : attempt + 1,
                        "delay_sec" : round(delay, 2),
                        "path"      : path})
                await asyncio.sleep(delay)

        if last_error is not None:
            raise last_error
        raise RuntimeError(f"Neon {target_label} request failed without an exception")

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Run request with automatic endpoint failover.

        Tries primary endpoint first, then switches to
        fallback endpoint on eligible failures.
        """
        # Step 1: Attempt request on primary endpoint.
        try:
            return await self._send_with_retry(
                         self._client,
                         self.base_url,
                         method,
                         path,
                         target_label = "primary",
                         **kwargs)
        except (httpx.TransportError, httpx.HTTPStatusError) as primary_exc:
            # Re-raise immediately if error is not
            # eligible for failover (e.g., HTTP 400).
            if not self._should_failover(primary_exc):
                raise

            assert self._fallback_client is not None and self.fallback_base_url is not None
            logger.warning(
                "Primary Neon endpoint failed; failing over to secondary endpoint",
                extra={
                    "path"              : path,
                    "primary_error"     : f"{type(primary_exc).__name__}: {primary_exc}",
                    "fallback_base_url" : self.fallback_base_url})

            # Step 2: Replay identical request (with same
            # Idempotency-Key) on fallback endpoint.
            try:
                return await self._send_with_retry(
                             self._fallback_client,
                             self.fallback_base_url,
                             method,
                             path,
                             target_label = "fallback",
                             **kwargs)
            except Exception as fallback_exc:
                # Both endpoints failed; raise combined
                # error preserving exception chain.
                logger.error(
                    "Both primary and fallback Neon endpoints failed",
                    extra={
                        "path"           : path,
                        "primary_error"  : str(primary_exc),
                        "fallback_error" : str(fallback_exc)})
                raise NeonFailoverError(
                      f"Primary and fallback Neon requests failed for '{path}': "
                      f"primary=({primary_exc}) | fallback=({fallback_exc})") from fallback_exc

    @staticmethod
    def _parse_json_object(response: httpx.Response, path: str) -> Mapping[str, Any]:
        # Safely decode response body and ensure the
        # top-level JSON structure is a dictionary.
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON payload received from '{path}'") from exc
        if not isinstance(payload, Mapping):
            raise ValueError(f"Expected JSON object from '{path}', got {type(payload).__name__}")
        return payload

    async def fetch_recent_keys(self) -> set[tuple[str, str]]:
        # Retrieve normalized (company, title) pairs
        # seen recently to avoid duplicate scraping.
        response = await self._request("GET", "recent-keys")
        response.raise_for_status()
        payload  = self._parse_json_object(response, "recent-keys")
        keys     : set[tuple[str, str]] = set()
        raw_keys = payload.get("keys")
        if isinstance(raw_keys, Iterable) and not isinstance(raw_keys, (str, bytes, Mapping)):
            for item in raw_keys:
                if not isinstance(item, Mapping):
                    continue
                company_norm = item.get("company_norm")
                title_norm   = item.get("title_norm")
                if isinstance(company_norm, str) and isinstance(title_norm, str):
                    keys.add((company_norm, title_norm))
        logger.info("Fetched recent role keys", extra={"count": len(keys)})
        return keys

    async def fetch_applied_keys(self) -> tuple[set[str], set[str]]:
        # Retrieve permanently excluded job URLs and
        # content hashes that were already applied to.
        response    = await self._request("GET", "applied-keys")
        response.raise_for_status()
        payload     = self._parse_json_object(response, "applied-keys")
        urls        : set[str] = set()
        hashes      : set[str] = set()
        raw_applied = payload.get("applied")
        if isinstance(raw_applied, Iterable) and not isinstance(raw_applied, (str, bytes, Mapping)):
            for item in raw_applied:
                if not isinstance(item, Mapping):
                    continue
                if isinstance(item.get("job_url"), str):
                    urls.add(item["job_url"])
                if isinstance(item.get("content_hash"), str):
                    hashes.add(item["content_hash"])
        logger.info(
            "Fetched permanent applied-job exclusions",
            extra={"urls": len(urls), "content_hashes": len(hashes)})
        return urls, hashes

    async def fetch_source_health(self) -> dict[str, dict[str, Any]]:
        """Fetch per-source circuit, polling, quota,
        and conditional-request state.
        """
        response    = await self._request("GET", "source-health")
        response.raise_for_status()
        payload     = self._parse_json_object(response, "source-health")
        result      : dict[str, dict[str, Any]] = dict()
        raw_sources = payload.get("sources")
        if isinstance(raw_sources, Iterable) and not isinstance(raw_sources, (str, bytes, Mapping)):
            for item in raw_sources:
                if not isinstance(item, Mapping):
                    continue
                name = item.get("source")
                if isinstance(name, str):
                    result[name] = dict(item)
        logger.info("Fetched source operation state", extra={"sources": len(result)})
        return result

    async def fetch_source_quality(self,
                                   *,
                                   source : str | None = None,
                                   limit  : int        = 30) -> list[dict[str, Any]]:
        """Fetch bounded historical quality and
        schema-drift telemetry.
        """
        # Clamp limit to [1, 100] to protect API.
        safe_limit                  = max(1, min(100, int(limit)))
        params     : dict[str, Any] = {"limit": safe_limit}
        if source and source.strip():
            params["source"] = source.strip()
        response = await self._request("GET", "source-quality", params=params)
        response.raise_for_status()
        payload  = self._parse_json_object(response, "source-quality")
        rows     = payload.get("runs")
        if not isinstance(rows, Iterable) or isinstance(rows, (str, bytes, Mapping)):
            return list()
        return [dict(item) for item in rows if isinstance(item, Mapping)]

    async def ingest_jobs(self,
                          jobs           : Iterable[JobRecord],
                          *,
                          run_trigger    : str,
                          source_metrics : Iterable[Mapping[str, Any]] = (),
                          source_errors  : Iterable[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
        """Upload jobs in idempotent chunks.

        Splits jobs into bounded batches and replays
        failed chunks with the same idempotency key.
        """
        materialized = list(jobs)
        metrics      = [dict(item) for item in source_metrics]
        errors       = [dict(item) for item in source_errors]

        # Split jobs into fixed-size chunks; send at
        # least one empty batch if jobs list is empty
        # so metrics/errors still get recorded.
        chunks    = [materialized[start : start + self.chunk_size]
                     for start in range(0, len(materialized), self.chunk_size)] or [list()]
        responses : list[dict[str, Any]] = list()

        self.last_failed_batches = list()

        for index, chunk in enumerate(chunks, start=1):
            # Generate one UUID per chunk so retries and
            # failovers never insert duplicate jobs.
            idempotency_key = str(uuid4())

            # Attach run-level metrics and errors only
            # on the first batch to avoid double-counting.
            payload = {
                "run_trigger"    : run_trigger,
                "jobs"           : [self._conform_payload(job.to_payload()) for job in chunk],
                "source_metrics" : metrics if index == 1 else list(),
                "source_errors"  : errors if index == 1 else list()}
            try:
                response = await self._request(
                           "POST",
                           "ingest",
                           json    = payload,
                           headers = {"Idempotency-Key": idempotency_key})
                response.raise_for_status()
            except httpx.HTTPError as exc:
                # One bad batch must not discard the remaining batches.
                self.last_failed_batches.append(f"batch {index}/{len(chunks)}: {type(exc).__name__}")
                logger.error(
                    "Neon ingestion batch failed; continuing with remaining batches",
                    extra={"batch": index, "batches": len(chunks), "error": str(exc)[:300]})
                continue
            result = dict(self._parse_json_object(response, "ingest"))
            responses.append(result)
            if result.get("rejected_invalid"):
                logger.warning(
                    "Neon rejected invalid jobs inside a batch (rest of the batch was stored)",
                    extra={"batch": index, "rejected": result.get("rejected_invalid"),
                           "samples": result.get("rejected_samples")})
            logger.info(
                "Neon ingestion batch completed",
                extra={
                    "batch"              : index,
                    "batches"            : len(chunks),
                    "received"           : result.get("received", len(chunk)),
                    "inserted"           : result.get("inserted", 0),
                    "skipped_duplicates" : result.get("skipped_duplicates", 0),
                    "skipped_applied"    : result.get("skipped_applied", 0),
                    "deleted_expired"    : result.get("deleted_expired", 0),
                    "rejected_invalid"   : result.get("rejected_invalid", 0),
                    "run_id"             : result.get("run_id"),
                    "idempotent_replay"  : result.get("idempotent_replay", False)})
        return responses

    async def run_digest(self,
                         *,
                         max_jobs       : int        = 50,
                         trigger_source : str        = "manual",
                         include_ai     : bool       = True,
                         min_score      : int        = 0,
                         run_id         : str | None = None) -> dict[str, Any]:
        # Ensure assistant key is configured before
        # triggering protected AI digest evaluation.
        if "X-Applier-Key" not in self._client.headers:
            raise RuntimeError("APPLIER_API_KEY is required to trigger assistant digest processing")

        # Clamp job count and score threshold limits.
        safe_max_jobs  = max(1, min(200, int(max_jobs)))
        safe_min_score = max(0, min(100, int(min_score)))
        body           = {
                         "max_jobs"       : safe_max_jobs,
                         "min_score"      : safe_min_score,
                         "include_ai"     : bool(include_ai),
                         "trigger_source" : trigger_source}
        if run_id:
            body["run_id"] = run_id
        response       = await self._request("POST", "assistant/digest", json=body)
        response.raise_for_status()
        result = dict(self._parse_json_object(response, "assistant/digest"))
        logger.info(
            "Assistant digest persisted",
            extra={"digest_id": result.get("digest_id"), "jobs": result.get("jobs_evaluated")})
        return result

    async def close(self) -> None:
        # Close both primary and fallback HTTP pools.
        await self._client.aclose()
        if self._fallback_client is not None:
            await self._fallback_client.aclose()

    async def __aenter__(self) -> NeonIngestionClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

if __name__ == "__main__":
    import hashlib
    import math

    # =========================================================================
    # KONFIGURASI TEST (Cukup ubah variabel di blok ini)
    # =========================================================================
    # 1. Endpoint & Kredensial
    PRIMARY_BASE_URL      = "https://ooccupy.arydatalabs.workers.dev/api"
    FALLBACK_BASE_URL     = "https://ooccupy-backup.arydatalabs.workers.dev/api"
    REDIRECT_LOGIN_URL    = "https://ooccupy.arydatalabs.workers.dev/login"

    PRIMARY_API_KEY       = "test-primary-api-key"
    FALLBACK_API_KEY      = "test-fallback-api-key"
    APPLIER_API_KEY       = "test-applier-secret-key"

    # 2. Parameter Client & Batching
    TEST_TIMEOUT_SEC      = 10.0
    TEST_CHUNK_SIZE       = 2
    TEST_RETRIES          = 1
    TEST_RUN_TRIGGER      = "cron"
    TEST_MANUAL_TRIGGER   = "manual"
    TEST_DIGEST_MAX_JOBS  = 10

    # 3. Variabel Keys, URL, & Content Hash (SHA-256)
    SAMPLE_RECENT_COMPANY = "acme"
    SAMPLE_RECENT_TITLE   = "senior ml engineer"

    SAMPLE_APPLIED_URL    = "https://ooccupy.arydatalabs.workers.dev/jobs/applied-001"
    SAMPLE_APPLIED_HASH   = hashlib.sha256(SAMPLE_APPLIED_URL.encode("utf-8")).hexdigest()

    SAMPLE_JOB_URL_PREFIX = "https://ooccupy.arydatalabs.workers.dev/jobs/role"
    SAMPLE_JOB_COUNT      = 3
    SAMPLE_JOBS           = [
        JobRecord(
            company_norm = f"company_{i}",
            title_norm   = f"data_scientist_{i}",
            job_url      = f"{SAMPLE_JOB_URL_PREFIX}-{i}",
            content_hash = hashlib.sha256(f"{SAMPLE_JOB_URL_PREFIX}-{i}".encode("utf-8")).hexdigest())
        for i in range(1, SAMPLE_JOB_COUNT + 1)]

    # 4. Variabel Telemetry & Mock Response IDs
    SAMPLE_SOURCE_NAME   = "weworkremotely"
    SAMPLE_SOURCE_STATUS = "healthy"
    SAMPLE_VALID_RATIO   = 0.98
    SAMPLE_QUALITY_LIMIT = 10

    MOCK_PRIMARY_RUN_ID  = "run_ooccupy_001"
    MOCK_FALLBACK_RUN_ID = "run_ooccupy_fallback_001"
    MOCK_DIGEST_ID       = "dig_ooccupy_001"
    # =========================================================================

    async def _run_self_tests() -> None:
        logger.info("=== Running NeonIngestionClient Self-Tests ===")
        expected_batches = math.ceil(SAMPLE_JOB_COUNT / TEST_CHUNK_SIZE)

        # 1. Test normal operations (GET endpoints, chunked POST ingest, assistant digest)
        captured_idempotency_keys: list[str] = list()

        def normal_handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path.endswith("/recent-keys"):
                return httpx.Response(
                       200,
                       json={
                           "keys": [
                               {"company_norm": SAMPLE_RECENT_COMPANY, "title_norm": SAMPLE_RECENT_TITLE},
                               None]})
            if path.endswith("/applied-keys"):
                return httpx.Response(
                       200,
                       json={
                           "applied": [
                               {"job_url": SAMPLE_APPLIED_URL, "content_hash": SAMPLE_APPLIED_HASH}]})
            if path.endswith("/source-health"):
                return httpx.Response(
                       200,
                       json={
                           "sources": [
                               {"source": SAMPLE_SOURCE_NAME, "status": SAMPLE_SOURCE_STATUS}]})
            if path.endswith("/source-quality"):
                return httpx.Response(
                       200,
                       json={
                           "runs": [
                               {"source": SAMPLE_SOURCE_NAME, "valid_ratio": SAMPLE_VALID_RATIO}]})
            if path.endswith("/ingest"):
                captured_idempotency_keys.append(request.headers["Idempotency-Key"])
                body = json.loads(request.content.decode("utf-8"))
                return httpx.Response(
                       200,
                       json={
                           "received" : len(body["jobs"]),
                           "inserted" : len(body["jobs"]),
                           "run_id"   : MOCK_PRIMARY_RUN_ID})
            if path.endswith("/assistant/digest"):
                assert request.headers.get("X-Applier-Key") == APPLIER_API_KEY
                return httpx.Response(
                       200,
                       json={
                           "digest_id"      : MOCK_DIGEST_ID,
                           "jobs_evaluated" : SAMPLE_JOB_COUNT})
            return httpx.Response(404, json={"error": "not found"})

        async with NeonIngestionClient(
            PRIMARY_BASE_URL,
            PRIMARY_API_KEY,
            assistant_api_key = APPLIER_API_KEY,
            timeout_sec       = TEST_TIMEOUT_SEC,
            chunk_size        = TEST_CHUNK_SIZE,
            retries           = TEST_RETRIES,
            transport         = httpx.MockTransport(normal_handler)) as client:
            recent = await client.fetch_recent_keys()
            assert recent == {(SAMPLE_RECENT_COMPANY, SAMPLE_RECENT_TITLE)}

            urls, hashes = await client.fetch_applied_keys()
            assert urls == {SAMPLE_APPLIED_URL} and hashes == {SAMPLE_APPLIED_HASH}

            health = await client.fetch_source_health()
            assert health[SAMPLE_SOURCE_NAME]["status"] == SAMPLE_SOURCE_STATUS

            quality = await client.fetch_source_quality(
                      source = SAMPLE_SOURCE_NAME,
                      limit  = SAMPLE_QUALITY_LIMIT)
            assert len(quality) == 1 and quality[0]["valid_ratio"] == SAMPLE_VALID_RATIO

            ingest_res = await client.ingest_jobs(SAMPLE_JOBS, run_trigger=TEST_RUN_TRIGGER)
            assert len(ingest_res) == expected_batches
            assert len(set(captured_idempotency_keys)) == expected_batches

            digest_res = await client.run_digest(max_jobs=TEST_DIGEST_MAX_JOBS)
            assert digest_res["digest_id"] == MOCK_DIGEST_ID
        logger.info("[PASS] Test 1: Normal GET/POST/Digest & chunking berhasil.")

        # 2. Test Failover Scenario: Primary mengalami ConnectTimeout -> otomatis pindah ke Fallback
        failover_keys_seen: list[str] = list()

        def failing_primary_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("Simulated primary endpoint timeout", request=request)

        def healthy_fallback_handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("Authorization") == f"Bearer {FALLBACK_API_KEY}"
            failover_keys_seen.append(request.headers["Idempotency-Key"])
            return httpx.Response(
                   200,
                   json={
                       "received"          : 1,
                       "inserted"          : 1,
                       "run_id"            : MOCK_FALLBACK_RUN_ID,
                       "idempotent_replay" : False})

        async with NeonIngestionClient(
            PRIMARY_BASE_URL,
            PRIMARY_API_KEY,
            fallback_base_url  = FALLBACK_BASE_URL,
            fallback_api_key   = FALLBACK_API_KEY,
            timeout_sec        = TEST_TIMEOUT_SEC,
            retries            = TEST_RETRIES,
            transport          = httpx.MockTransport(failing_primary_handler),
            fallback_transport = httpx.MockTransport(healthy_fallback_handler)) as client:
            res = await client.ingest_jobs([SAMPLE_JOBS[0]], run_trigger=TEST_MANUAL_TRIGGER)
            assert res[0]["run_id"] == MOCK_FALLBACK_RUN_ID
            assert len(failover_keys_seen) == 1
        logger.info("[PASS] Test 2: Failover dari primary timeout ke fallback endpoint berhasil.")

        # 3. Test Failover Exhaustion: Primary (503) & Fallback (502) gagal -> lempar NeonFailoverError
        def primary_503(_: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"error": "primary unavailable"})

        def fallback_502(_: httpx.Request) -> httpx.Response:
            return httpx.Response(502, json={"error": "bad gateway"})

        async with NeonIngestionClient(
            PRIMARY_BASE_URL,
            PRIMARY_API_KEY,
            fallback_base_url  = FALLBACK_BASE_URL,
            timeout_sec        = TEST_TIMEOUT_SEC,
            retries            = TEST_RETRIES,
            transport          = httpx.MockTransport(primary_503),
            fallback_transport = httpx.MockTransport(fallback_502)) as client:
            try:
                await client.fetch_recent_keys()
                raise AssertionError("Seharusnya melempar NeonFailoverError")
            except NeonFailoverError as exc:
                assert "primary=" in str(exc) and "fallback=" in str(exc)
        logger.info("[PASS] Test 3: NeonFailoverError tertangkap saat primary & fallback keduanya down.")

        # 4. Test Unexpected 302 Redirect Guard
        def redirect_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                   302,
                   headers = {"Location": REDIRECT_LOGIN_URL},
                   request = request)

        async with NeonIngestionClient(
            PRIMARY_BASE_URL,
            PRIMARY_API_KEY,
            timeout_sec = TEST_TIMEOUT_SEC,
            retries     = TEST_RETRIES,
            transport   = httpx.MockTransport(redirect_handler)) as client:
            try:
                await client.fetch_recent_keys()
                raise AssertionError("Seharusnya gagal pada status 302")
            except httpx.HTTPStatusError as exc:
                assert exc.response.status_code == 302
        logger.info("[PASS] Test 4: Unexpected 302 redirect tertangani dengan eksplisit.")

        logger.info("=== Semua test lulus! ===")

    asyncio.run(_run_self_tests())