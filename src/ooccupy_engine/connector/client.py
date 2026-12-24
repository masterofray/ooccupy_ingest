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
__version__    = "1.1.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-13"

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
from ..utils.text_normalize import redact_secrets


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
                 assistant_timeout_sec       : float                           = 120.0,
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
          timeout_sec        Ingestion request timeout in seconds.
          assistant_timeout_sec  Separate timeout for the expensive assistant digest POST.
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
        self.last_batch_failures: list[dict[str, Any]] = list()
        self.last_metadata_failure: dict[str, Any] | None = None
        self.last_job_run_id: str | None = None
        self.last_job_batch_count = 0
        self.last_successful_job_batches = 0
        self.last_metadata_persisted = False
        self.last_metadata_expected = False
        self.assistant_timeout_sec = max(20.0, min(300.0, float(assistant_timeout_sec)))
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
    def _safe_http_failure(exc: Exception) -> dict[str, Any]:
        """Return actionable diagnostics without including URLs or credentials."""
        details: dict[str, Any] = {
            "exception_type": type(exc).__name__,
            "error_message": type(exc).__name__,
        }
        if isinstance(exc, httpx.HTTPStatusError):
            response = exc.response
            details["status_code"] = response.status_code
            details["error_message"] = f"HTTP {response.status_code} from Neon endpoint"
            details["request_id"] = (
                response.headers.get("x-request-id")
                or response.headers.get("request-id")
                or response.headers.get("cf-ray")
            )
            try:
                body = response.json()
            except Exception:
                body = None
            if isinstance(body, Mapping):
                # Keep only operational fields. Never echo arbitrary server text,
                # which can accidentally contain credentials or personal data.
                error_value = body.get("error") or body.get("detail")
                if isinstance(error_value, str):
                    details["response_error"] = redact_secrets(error_value, limit=500)
                sqlstate = body.get("sqlstate")
                if isinstance(sqlstate, str) and len(sqlstate) <= 5:
                    details["sqlstate"] = sqlstate
                retryable = body.get("retryable")
                if isinstance(retryable, bool):
                    details["retryable"] = retryable
                issues = body.get("issues")
                if isinstance(issues, list):
                    # Validation issues are useful, but bound and redact each item.
                    details["issues"] = [redact_secrets(str(item), limit=240) for item in issues[:5]]
            elif response.status_code >= 500:
                details["response_error"] = "Server error response was not JSON"
        elif isinstance(exc, httpx.TransportError):
            # HTTPX exception strings may include the complete request URL.
            # The class identifies ConnectTimeout/ReadTimeout/ConnectError safely.
            details["transport_error"] = type(exc).__name__
        else:
            # Avoid echoing untrusted exception strings in artifacts/logs.
            details["error_message"] = type(exc).__name__
        return details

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
            if status >= 500 or status in {404, 408, 425, 429} or (300 <= status < 400):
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
                               retry_limit  : int | None = None,
                               retry_transport: bool = True,
                               **kwargs     : Any) -> httpx.Response:
        """Perform one HTTP request with bounded retries.

        RETRY POLICY:
          - Retry only TransportError, HTTP 429, and HTTP 5xx.
          - Give up after self.retries.
          - Sleep _compute_backoff(attempt) between retries.

        NON-RETRYABLE:
          - 4xx other than 408, 425, and 429 (returned to caller as-is).
          - 5xx responses with JSON retryable=false.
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

        max_retries = self.retries if retry_limit is None else max(0, min(3, int(retry_limit)))
        for attempt in range(max_retries + 1):
            try:
                response = await client.request(method, url, **kwargs)

                # 3xx: treat as error since redirects are deliberately disabled.
                if 300 <= response.status_code < 400:
                    raise httpx.HTTPStatusError(
                        f"Unexpected redirect ({response.status_code}) from {url}",
                        request  = response.request,
                        response = response,
                    )

                retry_status = response.status_code in {408, 425, 429} or response.status_code >= 500
                if not retry_status:
                    if response.status_code >= 400:
                        logger.warning(
                            "Neon rejected request",
                            extra={
                                "target": target_label,
                                "path": path,
                                "status": response.status_code,
                                "request_id": response.headers.get("x-request-id") or response.headers.get("cf-ray"),
                            },
                        )
                    return response

                # A 5xx response may explicitly state that retrying cannot help
                # (for example, a non-retryable SQLSTATE). Honor that contract.
                retryable_hint: bool | None = None
                if response.status_code >= 500:
                    try:
                        payload = response.json()
                        if isinstance(payload, Mapping) and isinstance(payload.get("retryable"), bool):
                            retryable_hint = payload["retryable"]
                    except Exception:
                        pass
                response.raise_for_status()
                if retryable_hint is False:
                    return response
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = exc
                resp       = exc.response if isinstance(exc, httpx.HTTPStatusError) else None

                retryable = (
                    (isinstance(exc, httpx.TransportError) and retry_transport)
                    or (resp is not None and (resp.status_code in {408, 425, 429} or resp.status_code >= 500))
                )
                if resp is not None and resp.status_code >= 500:
                    try:
                        payload = resp.json()
                        if isinstance(payload, Mapping) and payload.get("retryable") is False:
                            retryable = False
                    except Exception:
                        pass

                if not retryable or attempt >= max_retries:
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
        retry_limit = kwargs.pop("_retry_limit", None)
        retry_transport = bool(kwargs.pop("_retry_transport", True))
        request_timeout = kwargs.pop("_request_timeout", None)
        allow_failover = bool(kwargs.pop("_allow_failover", True))
        if request_timeout is not None:
            kwargs["timeout"] = httpx.Timeout(float(request_timeout))
        try:
            return await self._send_with_retry(
                self._client,
                self.base_url,
                method,
                path,
                target_label = "primary",
                retry_limit = retry_limit,
                retry_transport = retry_transport,
                **kwargs,
            )
        except (httpx.TransportError, httpx.HTTPStatusError) as primary_exc:
            if not allow_failover or not self._should_failover(primary_exc):
                raise

            assert self._fallback_client is not None and self.fallback_base_url is not None
            logger.warning(
                "Primary Neon endpoint failed; failing over to secondary endpoint",
                extra={
                    "path"             : path,
                    "primary_error_type": type(primary_exc).__name__,
                    "fallback_host": httpx.URL(self.fallback_base_url).host if self.fallback_base_url else None,
                },
            )

            try:
                return await self._send_with_retry(
                    self._fallback_client,
                    self.fallback_base_url,
                    method,
                    path,
                    target_label = "fallback",
                    retry_limit = retry_limit,
                    retry_transport = retry_transport,
                    **kwargs,
                )
            except Exception as fallback_exc:
                logger.error(
                    "Both primary and fallback Neon endpoints failed",
                    extra={"path": path,
                           "primary_error_type": type(primary_exc).__name__,
                           "fallback_error_type": type(fallback_exc).__name__},
                )
                raise NeonFailoverError(
                    f"Primary and fallback Neon requests failed for '{path}': "
                    f"primary={type(primary_exc).__name__}; fallback={type(fallback_exc).__name__}"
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
          3. Post each job chunk independently with its own idempotency key.
          4. Post source metrics/errors once in a separate metadata-only request.
             A source-health schema failure can no longer reject the first job chunk.
          5. Record job-batch failures and continue with later independent batches.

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
        metrics = [dict(item) for item in source_metrics]
        errors = [dict(item) for item in source_errors]
        chunks = [
            materialized[start : start + self.chunk_size]
            for start in range(0, len(materialized), self.chunk_size)
        ]
        self.last_failed_batches = []
        self.last_batch_failures = []
        self.last_metadata_failure = None
        self.last_job_run_id = None
        self.last_job_batch_count = len(chunks)
        self.last_successful_job_batches = 0
        self.last_metadata_persisted = False
        self.last_metadata_expected = bool(metrics or errors or not chunks)
        responses: list[dict[str, Any]] = []

        async def post_batch(
            chunk: list[JobRecord], *, batch_index: int, include_metadata: bool = False
        ) -> dict[str, Any] | None:
            idempotency_key = str(uuid4())
            payload = {
                "run_trigger": run_trigger,
                "jobs": [self._conform_payload(job.to_payload()) for job in chunk],
                "source_metrics": metrics if include_metadata else [],
                "source_errors": errors if include_metadata else [],
            }
            try:
                response = await self._request(
                    "POST",
                    "ingest",
                    json=payload,
                    headers={"Idempotency-Key": idempotency_key},
                )
                response.raise_for_status()
                result = dict(self._parse_json_object(response, "ingest"))
                if chunk:
                    self.last_successful_job_batches += 1
                    if result.get("run_id"):
                        self.last_job_run_id = str(result["run_id"])
                elif include_metadata:
                    self.last_metadata_persisted = True
                logger.info(
                    "Neon source metadata batch completed" if include_metadata else "Neon ingestion batch completed",
                    extra={
                        "batch_type": "source_metadata" if include_metadata else "jobs",
                        "batch": None if include_metadata else batch_index,
                        "batches": None if include_metadata else len(chunks),
                        "source_metrics": len(metrics) if include_metadata else None,
                        "source_errors": len(errors) if include_metadata else None,
                        "received": result.get("received", len(chunk)),
                        "inserted": result.get("inserted", 0),
                        "skipped_duplicates": result.get("skipped_duplicates", 0),
                        "skipped_applied": result.get("skipped_applied", 0),
                        "deleted_expired": result.get("deleted_expired", 0),
                        "rejected_invalid": result.get("rejected_invalid", 0),
                        "run_id": result.get("run_id"),
                        "idempotent_replay": result.get("idempotent_replay", False),
                    },
                )
                if result.get("rejected_invalid"):
                    logger.warning(
                        "Neon rejected invalid jobs inside a batch (valid jobs were retained)",
                        extra={"batch": batch_index, "rejected": result.get("rejected_invalid"),
                               "samples": result.get("rejected_samples")},
                    )
                return result
            except (httpx.HTTPError, NeonFailoverError, RuntimeError, ValueError) as exc:
                detail = self._safe_http_failure(exc)
                record = {
                    "batch_type": "source_metadata" if include_metadata else "jobs",
                    "payload_bytes": len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                    "source_metrics_count": len(metrics) if include_metadata else 0,
                    "source_errors_count": len(errors) if include_metadata else 0,
                    "batch": batch_index if not include_metadata else None,
                    "batches": len(chunks) if not include_metadata else None,
                    "job_count": len(chunk),
                    "job_ids": [str(getattr(job, "id", "")) for job in chunk[:100]],
                    "idempotency_key": idempotency_key,
                    **detail,
                }
                if include_metadata:
                    self.last_metadata_failure = record
                    logger.error("Neon source metadata batch failed; job batches remain persisted", extra=record)
                else:
                    self.last_failed_batches.append(
                        f"batch {batch_index}/{len(chunks)}: {detail.get('exception_type')}"
                        + (f" HTTP {detail['status_code']}" if detail.get("status_code") else "")
                    )
                    self.last_batch_failures.append(record)
                    logger.error("Neon job batch failed; continuing with remaining batches", extra=record)
                return None

        # Job records are posted independently from source-health metadata.
        # Previously batch 1 carried the whole metadata envelope; a schema or
        # health-write issue could therefore discard the first 50 jobs while
        # later batches succeeded. Metadata is now a final, separate request.
        for index, chunk in enumerate(chunks, start=1):
            result = await post_batch(chunk, batch_index=index)
            if result is not None:
                responses.append(result)

        if metrics or errors or not chunks:
            # The metadata-only call also supports a legitimate zero-job run.
            metadata_index = len(chunks) + 1 if chunks else 1
            metadata_result = await post_batch([], batch_index=metadata_index, include_metadata=True)
            if metadata_result is not None:
                responses.append(metadata_result)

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
        # Digest is a non-idempotent POST: the server may finish and persist
        # after the client times out. Give it a larger configurable window and
        # do not blindly replay it, which could create duplicate digest_runs.
        response = await self._request(
            "POST",
            "assistant/digest",
            json=body,
            _request_timeout=self.assistant_timeout_sec,
            _retry_limit=0,
            _retry_transport=False,
            _allow_failover=False,
        )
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