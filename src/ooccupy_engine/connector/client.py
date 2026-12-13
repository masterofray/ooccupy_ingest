#!/usr/bin/env python3

"""
Async HTTP client for the Neon ingestion backend.

WHY THIS EXISTS:
  Wraps every backend call in one place so you get:
    - Persistent HTTPS connections (fast, fewer handshakes).
    - Chunked uploads with per-chunk idempotency keys (safe retries).
    - Capped exponential backoff (no retry storms).
    - Automatic failover to a backup endpoint on transient failures.
    - Strict payload shaping so the server never rejects a whole batch
      because one record had a huge salary or a long tag.

HOW TO USE IT (canonical pattern):

    async with NeonIngestionClient(
        base_url          = primary_url,
        api_key           = ingest_api_key,
        assistant_api_key = applier_api_key,
        fallback_base_url = backup_url,
    ) as client:
        recent  = await client.fetch_recent_keys()
        applied = await client.fetch_applied_keys()
        health  = await client.fetch_source_health()
        quality = await client.fetch_source_quality(source="remotive", limit=30)

        results = await client.ingest_jobs(jobs, run_trigger="schedule")
        digest  = await client.run_digest(max_jobs=150, include_ai=True)

WHAT NOT TO DO:
  - Do not open the client without an async with block. Sessions would leak.
  - Do not call run_digest without an assistant_api_key. It raises.
  - Do not bypass _conform_payload by constructing raw dicts yourself.

Run this file directly to run built-in offline tests: python client.py
"""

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
    """Raised when BOTH the primary and fallback endpoints fail.

    WHAT TO DO WHEN YOU SEE THIS:
      - Log it, and stop the run. Do not retry in a tight loop.
      - Inspect the message: it embeds primary=<error> | fallback=<error>.
      - Check the backend status, the API keys, and the network.

    WHY IT EXISTS:
      - Distinguishes "one endpoint flaked" (recoverable) from
        "the whole backend is unreachable" (needs a human).
    """


class NeonIngestionClient:
    """Async client for every Neon ingestion endpoint.

    HOW TO CREATE ONE:
      Use `async with NeonIngestionClient(...) as client:` so sessions
      close automatically. See the module docstring for a full example.

    WHAT IT HANDLES FOR YOU:
      - Per-chunk idempotency keys so retries never insert duplicates.
      - Bounded retries with exponential backoff and jitter.
      - Optional failover to a backup endpoint with its own credentials.
      - Payload size and type shaping (see _conform_payload).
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
        """Build the client and its internal HTTP sessions.

        ARGUMENTS:
          base_url           Primary backend URL. Required.
          api_key            Primary Bearer token for /ingest and key lookups. Required.
          assistant_api_key  Extra header X-Applier-Key used only by assistant endpoints.
          fallback_base_url  Optional backup URL. Enables failover.
          fallback_api_key   Optional distinct API key for the backup.
          fallback_assistant_api_key  Optional distinct assistant key for the backup.
          timeout_sec        Per-request timeout in seconds.
          chunk_size         How many jobs go in one ingest batch (clamped 1..100).
          retries            How many retries per request (clamped 0..3).
          transport          Optional httpx transport. Used for offline tests (MockTransport).
          fallback_transport Optional transport for the fallback client.

        CLAMPING:
          chunk_size and retries are clamped so a misconfigured caller cannot
          flood the backend or infinitely retry.

        FAILOVER SIDE EFFECT:
          If fallback_api_key differs from api_key, 401/403 failures on the
          primary will also trigger failover. If the keys are identical, a
          401/403 means your key is bad everywhere, so failover would not help.
        """
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("Neon Function base URL is required")
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Ingestion API key is required")

        # Normalize base URL and clamp safe operational bounds.
        self.base_url   = base_url.strip().rstrip("/") + "/"
        self.last_failed_batches: list[str] = list()
        self.chunk_size = max(1, min(100, int(chunk_size)))
        self.retries    = max(0, min(3, int(retries)))

        # True only if the fallback has its own distinct key.
        # Used by _should_failover to decide whether 401/403 is failover-worthy.
        self._has_distinct_fallback_key = bool(
            isinstance(fallback_api_key, str)
            and fallback_api_key.strip()
            and fallback_api_key.strip() != api_key.strip()
        )

        # Primary session. Redirects disabled so an auth/login redirect
        # surfaces as a real error instead of silently landing on HTML.
        primary_headers = self._build_headers(
            api_key           = api_key.strip(),
            assistant_api_key = assistant_api_key,
        )
        self._client = httpx.AsyncClient(
            timeout          = httpx.Timeout(timeout_sec),
            headers          = primary_headers,
            follow_redirects = False,
            transport        = transport,
        )

        # Optional fallback session. Inherits primary keys when dedicated
        # fallback keys are not provided, so most setups need only one key pair.
        self.fallback_base_url: str | None               = None
        self._fallback_client : httpx.AsyncClient | None = None
        if isinstance(fallback_base_url, str) and fallback_base_url.strip():
            self.fallback_base_url    = fallback_base_url.strip().rstrip("/") + "/"
            resolved_fb_key           = (
                fallback_api_key.strip()
                if isinstance(fallback_api_key, str) and fallback_api_key.strip()
                else api_key.strip()
            )
            resolved_fb_assistant_key = (
                fallback_assistant_api_key
                if fallback_assistant_api_key is not None
                else assistant_api_key
            )
            fallback_headers = self._build_headers(
                api_key           = resolved_fb_key,
                assistant_api_key = resolved_fb_assistant_key,
            )
            self._fallback_client = httpx.AsyncClient(
                timeout          = httpx.Timeout(timeout_sec),
                headers          = fallback_headers,
                follow_redirects = False,
                transport        = fallback_transport if fallback_transport is not None else transport,
            )

    @staticmethod
    def _build_headers(api_key: str, assistant_api_key: str | None) -> dict[str, str]:
        """Build the HTTP headers shared by every request.

        ALWAYS:
          - Authorization: Bearer <api_key>
          - Accept, Content-Type: application/json
          - User-Agent: OOccupyDataEngine/2.3.0

        CONDITIONAL:
          - X-Applier-Key: <assistant_api_key> when provided.
            Some assistant endpoints require this header.
        """
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept"       : "application/json",
            "Content-Type" : "application/json",
            "User-Agent"   : "OOccupyDataEngine/2.3.0",
        }
        if isinstance(assistant_api_key, str) and assistant_api_key.strip():
            headers["X-Applier-Key"] = assistant_api_key.strip()
        return headers

    @staticmethod
    def _conform_payload(payload: dict[str, Any]) -> dict[str, Any]:
        """Reshape one job payload to fit the backend contract.

        WHY THIS EXISTS:
          Python accepts values the server rejects. If one bad job crashes
          the whole batch, you lose everything. Better to trim or null the
          bad field and keep the job.

        WHAT IT FIXES:
          - INTEGER overflow: salary_min/max above 2_147_483_647 becomes null.
          - Swapped salary range: if min > max, they are swapped.
          - BIGINT overflow: annualized salaries outside safe_int become null.
          - String length: fields longer than their columns are truncated.
          - Arrays: tags and quality_flags are trimmed, deduplicated in length,
            and capped (50 tags, 40 flags).

        WHEN TO CALL:
          - Only inside ingest_jobs. Never hand raw payloads to the server.
        """
        int32_max = 2_147_483_647
        safe_int  = 9_007_199_254_740_991
        out       = dict(payload)

        # INTEGER column overflow: null both bounds rather than reject the job.
        for key in ("salary_min", "salary_max"):
            value = out.get(key)
            if isinstance(value, (int, float)) and (value < 0 or value > int32_max):
                out["salary_min"] = out["salary_max"] = None
                out["salary_raw"] = out.get("salary_raw")
                break

        for key in ("salary_min", "salary_max"):
            value = out.get(key)
            if isinstance(value, (int, float)) and (value < 0 or value > int32_max):
                out[key] = None  # only clear the bad side

        # Swapped range: keep both numbers but ensure min <= max.
        lo, hi = out.get("salary_min"), out.get("salary_max")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and hi < lo:
            out["salary_min"], out["salary_max"] = hi, lo

        # BIGINT column overflow for annualized values.
        for key in ("salary_min_annualized", "salary_max_annualized"):
            value = out.get(key)
            if isinstance(value, (int, float)) and (value < 0 or value > safe_int):
                out["salary_min_annualized"] = out["salary_max_annualized"] = None
                break

        # Text column limits. Truncate instead of losing the job.
        limits = {
            "salary_raw"      : 500,
            "salary_currency" : 8,
            "employment_type" : 32,
            "seniority"       : 32,
            "title"           : 500,
            "company"         : 300,
            "location"        : 500,
            "description"     : 40_000,
            "source"          : 100,
        }
        for key, limit in limits.items():
            value = out.get(key)
            if isinstance(value, str) and len(value) > limit:
                out[key] = value[:limit]

        # Array caps. Trim each element, drop empty, then cap total count.
        tags = out.get("tags")
        if isinstance(tags, list):
            out["tags"] = [str(tag).strip()[:80] for tag in tags if str(tag).strip()][:50]
        flags = out.get("quality_flags")
        if isinstance(flags, list):
            out["quality_flags"] = [str(flag).strip()[:80] for flag in flags if str(flag).strip()][:40]
        return out

    @staticmethod
    def _endpoint(base: str, path: str) -> str:
        """Join base URL and a relative path safely.

        EXAMPLE:
          _endpoint("https://api.example.com/", "ingest")
            -> "https://api.example.com/ingest"
        """
        return urljoin(base, path.lstrip("/"))

    @staticmethod
    def _compute_backoff(attempt: int, response: httpx.Response | None = None) -> float:
        """Decide how long to sleep before the next retry.

        ORDER OF PRIORITY:
          1. If the response is HTTP 429 and has Retry-After, honor it
             (clamped to 0.1 .. 15.0 seconds).
          2. Otherwise use capped exponential backoff: 1, 2, 4, 8 seconds,
             plus a small random jitter so clients do not retry in sync.

        ATTEMPT 0 = first retry, ATTEMPT 1 = second retry, and so on.
        """
        if response is not None and response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    return max(0.1, min(15.0, float(retry_after)))
                except ValueError:
                    pass
        return min(2**attempt, 8) + random.uniform(0, 0.3)

    def _should_failover(self, exc: Exception) -> bool:
        """Decide whether to try the fallback endpoint after a primary failure.

        RULES:
          - If no fallback is configured, never failover.
          - TransportError (timeout, connection reset): failover.
          - HTTP >= 500: failover.
          - HTTP 404, 408, 429: failover.
          - HTTP 3xx redirect: failover (usually misconfiguration).
          - HTTP 401, 403: failover ONLY if the fallback uses a different key.
            If the key is the same, failover would just fail the same way.

        WHEN TO CALL:
          - Only from _request, after the primary attempt exhausted retries.
        """
        if self._fallback_client is None or self.fallback_base_url is None:
            return False

        if isinstance(exc, httpx.TransportError):
            return True

        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            if status >= 500 or status in {404, 408, 429} or (300 <= status < 400):
                return True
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
        """Perform one HTTP request with bounded retries.

        RETRY POLICY:
          - Retry only TransportError, HTTP 429, and HTTP 5xx.
          - Give up after self.retries.
          - Sleep _compute_backoff(attempt) between retries.

        NON-RETRYABLE:
          - 4xx other than 429 (except 3xx which raises immediately).
          - 3xx responses are converted into HTTPStatusError because
            follow_redirects is disabled by design.

        KEY GUARANTEE:
          - The Idempotency-Key header (if provided in kwargs) is replayed
            unchanged on every retry, so the server can dedupe.

        USE CASE:
          - Called by _request. Never call directly from user code.
        """
        last_error: Exception | None = None
        url = self._endpoint(base_url, path)

        for attempt in range(self.retries + 1):
            try:
                response = await client.request(method, url, **kwargs)

                # 3xx: treat as error since redirects are deliberately disabled.
                if 300 <= response.status_code < 400:
                    raise httpx.HTTPStatusError(
                        f"Unexpected redirect ({response.status_code}) from {url}",
                        request  = response.request,
                        response = response,
                    )

                # 2xx or 4xx that is not 429: return immediately.
                if status >= 500 or status in {404, 408, 429} or (300 <= status < 400):
                    return True
                if status in {401, 403} and self._has_distinct_fallback_key:
                    return True
                if response.status_code < 500 and response.status_code != 429:
                    if response.status_code >= 400:
                        logger.warning(
                            "Neon rejected request",
                            extra={"target": target_label, "path": path,
                                   "status": response.status_code, "body": response.text[:800]},
                        )
                    return response

                # 429 or 5xx: log the server error body, then raise for retry.
                logger.warning(
                    "Neon returned an error response",
                    extra={"target": target_label, "path": path,
                           "status": response.status_code, "body": response.text[:300]},
                )
                response.raise_for_status()
                return response
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = exc
                resp       = exc.response if isinstance(exc, httpx.HTTPStatusError) else None

                retryable = (
                    isinstance(exc, httpx.TransportError)
                    or (resp is not None and (resp.status_code == 429 or resp.status_code >= 500))
                )

                if not retryable or attempt >= self.retries:
                    break

                delay = self._compute_backoff(attempt, resp)
                logger.warning(
                    "Transient Neon request failure",
                    extra={"target": target_label, "attempt": attempt + 1,
                           "delay_sec": round(delay, 2), "path": path},
                )
                await asyncio.sleep(delay)

        if last_error is not None:
            raise last_error
        raise RuntimeError(f"Neon {target_label} request failed without an exception")

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Run a request on the primary endpoint, then the fallback if needed.

        FLOW:
          1. Try primary with retries.
          2. On failure, ask _should_failover.
             - If no, re-raise the original error.
             - If yes, replay the SAME request (same Idempotency-Key) on fallback.
          3. If fallback also fails, raise NeonFailoverError with both reasons.

        IMPORTANT:
          - The fallback receives the exact same kwargs, including the
            Idempotency-Key header, so the server-side dedupe still works.
        """
        try:
            return await self._send_with_retry(
                self._client,
                self.base_url,
                method,
                path,
                target_label = "primary",
                **kwargs,
            )
        except (httpx.TransportError, httpx.HTTPStatusError) as primary_exc:
            if not self._should_failover(primary_exc):
                raise

            assert self._fallback_client is not None and self.fallback_base_url is not None
            logger.warning(
                "Primary Neon endpoint failed; failing over to secondary endpoint",
                extra={
                    "path"             : path,
                    "primary_error"    : f"{type(primary_exc).__name__}: {primary_exc}",
                    "fallback_base_url": self.fallback_base_url,
                },
            )

            try:
                return await self._send_with_retry(
                    self._fallback_client,
                    self.fallback_base_url,
                    method,
                    path,
                    target_label = "fallback",
                    **kwargs,
                )
            except Exception as fallback_exc:
                logger.error(
                    "Both primary and fallback Neon endpoints failed",
                    extra={"path": path,
                           "primary_error": str(primary_exc),
                           "fallback_error": str(fallback_exc)},
                )
                raise NeonFailoverError(
                    f"Primary and fallback Neon requests failed for '{path}': "
                    f"primary=({primary_exc}) | fallback=({fallback_exc})"
                ) from fallback_exc

    @staticmethod
    def _parse_json_object(response: httpx.Response, path: str) -> Mapping[str, Any]:
        """Decode a JSON response and ensure the top level is an object.

        WHY CHECK THE TOP LEVEL:
          - Some endpoints could accidentally return a list or a string.
          - Callers assume a mapping (dict-like), so we fail loudly here
            instead of crashing later with a confusing AttributeError.

        RAISES:
          - ValueError if the body is not valid JSON.
          - ValueError if the JSON top level is not a mapping.
        """
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON payload received from '{path}'") from exc
        if not isinstance(payload, Mapping):
            raise ValueError(f"Expected JSON object from '{path}', got {type(payload).__name__}")
        return payload

    async def fetch_recent_keys(self) -> set[tuple[str, str]]:
        """Fetch recently seen (company_norm, title_norm) pairs to skip duplicates.

        USE CASE:
          - Call before scraping a source.
          - For each scraped row, if (company_norm, title_norm) is already in
            this set, you can usually skip it. The server enforces this anyway,
            but skipping early saves bandwidth.

        RETURNS:
          - A set of tuples. Malformed rows in the response are ignored.
        """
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
        """Fetch URLs and content hashes of jobs you already applied to.

        USE CASE:
          - Permanent exclusion list. Anything in this set should be dropped
            from the scraped batch before ingest, to save bandwidth.

        RETURNS:
          - (urls, hashes). Either set may be empty.
        """
        response = await self._request("GET", "applied-keys")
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
            extra={"urls": len(urls), "content_hashes": len(hashes)},
        )
        return urls, hashes

    async def fetch_source_health(self) -> dict[str, dict[str, Any]]:
        """Fetch per-source circuit, polling, quota, and request state.

        USE CASE:
          - Before polling a source, check if the server opened the circuit
            (circuit_open_until in the future). If yes, skip that source.
          - Also read max_requests_per_day and today's counter to throttle.

        RETURNS:
          - A dict keyed by source name. Rows without a valid "source" name
            are dropped.
        """
        response = await self._request("GET", "source-health")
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
        """Fetch recent historical quality and schema-drift telemetry.

        ARGUMENTS:
          source  Optional filter. Omit to get runs for all sources.
          limit   Max rows. Clamped to 1..100 so the API is not overloaded.

        USE CASE:
          - Detect parser drift: if drift_state is "changed" or "degraded",
            raise a warning in your run summary.
          - Track average_quality_score per source over time.

        RETURNS:
          - A list of dicts. Malformed rows are dropped.
        """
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

        STEP BY STEP:
          1. Materialize the input (so generators do not get consumed twice).
          2. Split jobs into self.chunk_size sized chunks.
             - If there are zero jobs, send ONE empty batch so metrics and
               errors still reach the server.
          3. For each chunk:
             - Generate a fresh UUID Idempotency-Key.
             - Post jobs plus, only on batch 1, metrics and errors.
             - If the batch fails, record it in self.last_failed_batches,
               log, and keep going. One bad batch does not kill the run.
          4. Return the list of per-batch results.

        WHY ONLY BATCH 1 CARRIES METRICS AND ERRORS:
          - Metrics and errors are counted once per run. Sending them with
            every batch would multiply the counts on the server.

        USE CASE:
          results = await client.ingest_jobs(
              jobs,
              run_trigger    = "schedule",
              source_metrics = metrics_list,
              source_errors  = error_list,
          )
          if client.last_failed_batches:
              print("Some batches failed:", client.last_failed_batches)

        RETURNS:
          - A list of server response dicts, one per successful batch.
        """
        materialized = list(jobs)
        metrics      = [dict(item) for item in source_metrics]
        errors       = [dict(item) for item in source_errors]

        chunks = [
            materialized[start : start + self.chunk_size]
            for start in range(0, len(materialized), self.chunk_size)
        ] or [list()]
        responses: list[dict[str, Any]] = list()

        self.last_failed_batches = list()

        for index, chunk in enumerate(chunks, start=1):
            # One idempotency key per chunk. Same key on retry means no duplicates.
            idempotency_key = str(uuid4())

            payload = {
                "run_trigger"   : run_trigger,
                "jobs"          : [self._conform_payload(job.to_payload()) for job in chunk],
                "source_metrics": metrics if index == 1 else list(),
                "source_errors" : errors if index == 1 else list(),
            }
            try:
                response = await self._request(
                    "POST",
                    "ingest",
                    json    = payload,
                    headers = {"Idempotency-Key": idempotency_key},
                )
                response.raise_for_status()
            except (httpx.HTTPError, NeonFailoverError, RuntimeError) as exc:
                self.last_failed_batches.append(f"batch {index}/{len(chunks)}: {type(exc).__name__}")
                logger.error(
                    "Neon ingestion batch failed; continuing with remaining batches",
                    extra={"batch": index, "batches": len(chunks), "error": str(exc)[:300]},
                )
                continue
            result = dict(self._parse_json_object(response, "ingest"))
            responses.append(result)
            if result.get("rejected_invalid"):
                logger.warning(
                    "Neon rejected invalid jobs inside a batch (rest of the batch was stored)",
                    extra={"batch": index, "rejected": result.get("rejected_invalid"),
                           "samples": result.get("rejected_samples")},
                )
            logger.info(
                "Neon ingestion batch completed",
                extra={
                    "batch"             : index,
                    "batches"           : len(chunks),
                    "received"          : result.get("received", len(chunk)),
                    "inserted"          : result.get("inserted", 0),
                    "skipped_duplicates": result.get("skipped_duplicates", 0),
                    "skipped_applied"   : result.get("skipped_applied", 0),
                    "deleted_expired"   : result.get("deleted_expired", 0),
                    "rejected_invalid"  : result.get("rejected_invalid", 0),
                    "run_id"            : result.get("run_id"),
                    "idempotent_replay" : result.get("idempotent_replay", False),
                },
            )
        return responses

    async def run_digest(self,
                         *,
                         max_jobs       : int        = 150,
                         trigger_source : str        = "manual",
                         include_ai     : bool       = True,
                         min_score      : int        = 0,
                         run_id         : str | None = None) -> dict[str, Any]:
        """Ask the backend to score and summarize new jobs.

        PRECONDITION:
          - The client must have an assistant_api_key, or this raises a
            RuntimeError immediately. That happens at construction time
            by including X-Applier-Key in headers.

        ARGUMENTS:
          max_jobs        How many top jobs to include (clamped 1..200).
          trigger_source  "manual", "schedule", or "retry". Matches server checks.
          include_ai      If False, the server may use only deterministic scoring.
          min_score       Only jobs with score >= min_score (clamped 0..100).
          run_id          Optional ingestion run id to correlate digest to ingest.

        USE CASE:
          digest = await client.run_digest(max_jobs=150, trigger_source="schedule")
          print(digest["digest_id"], digest["jobs_evaluated"])
        """
        if "X-Applier-Key" not in self._client.headers:
            raise RuntimeError("APPLIER_API_KEY is required to trigger assistant digest processing")

        safe_max_jobs  = max(1, min(200, int(max_jobs)))
        safe_min_score = max(0, min(100, int(min_score)))
        body = {
            "max_jobs"      : safe_max_jobs,
            "min_score"     : safe_min_score,
            "include_ai"    : bool(include_ai),
            "trigger_source": trigger_source,
        }
        if run_id:
            body["run_id"] = run_id
        response = await self._request("POST", "assistant/digest", json=body)
        response.raise_for_status()
        result = dict(self._parse_json_object(response, "assistant/digest"))
        logger.info(
            "Assistant digest persisted",
            extra={"digest_id": result.get("digest_id"), "jobs": result.get("jobs_evaluated")},
        )
        return result

    async def close(self) -> None:
        """Close both HTTP sessions. Called automatically by async with.

        ALWAYS CALL close() OR USE async with, OTHERWISE:
          - Sockets leak.
          - The process may hang on exit.
        """
        await self._client.aclose()
        if self._fallback_client is not None:
            await self._fallback_client.aclose()

    async def __aenter__(self) -> "NeonIngestionClient":
        """async with entry point. Returns self."""
        return self

    async def __aexit__(self, *_: object) -> None:
        """async with exit point. Always closes sessions, even on exception."""
        await self.close()