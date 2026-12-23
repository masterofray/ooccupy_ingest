#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "2.0.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-18"
__modified__   = "2026-12-21"

"""Resilient async Ollama client powered by ``asyncio`` and ``httpx``.

Features
--------
* **Wait / Poll for Colab or Kaggle startup** — :meth:`wait_for_ready`
  polls ``GET /api/tags`` asynchronously until the notebook tunnel comes
  online or ``wait_timeout_sec`` expires.
* **Multi-endpoint failover** — tries ``base_url`` first, then every URL
  in ``fallback_urls`` (e.g. Kaggle tunnel if Colab disconnects).
* **Model failover** — if the primary model fails or returns HTTP 404
  (not pulled yet), automatically falls back to ``fallback_models``.
* **Exponential backoff retries** — retries transient network errors,
  timeouts, 429, and 5xx responses before moving to the next endpoint.
* **Structured logging & email alerts** — emits ``logger.debug/info/warning/error``
  at every stage and optionally alerts via :class:`EmailNotifier`.
"""

import asyncio
import time
from typing import Any

import httpx

from ..configs import logger
from ..configs.jobapplyconf import (
    OllamaAgentConfig,
    DEFAULT_OLLAMA_CONNECT_TIMEOUT_SEC,
    DEFAULT_OLLAMA_HEALTH_TIMEOUT_SEC,
)
from .notifier import EmailNotifier

_RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
_SUPPORTED_OCCUPY_TASKS = frozenset({
    "job_extraction",
    "fit_assessment",
    "cover_letter",
    "job_summary",
    "screening_qa",
    "custom_qa",
    "quality_review",
})


class OllamaAllEndpointsFailedError(RuntimeError):
    """Raised when every configured Ollama endpoint and fallback model fails."""


class OllamaClient:
    """Async HTTP client for Ollama with endpoint/model failover and polling."""

    def __init__(
        self,
        cfg: OllamaAgentConfig,
        *,
        notifier: EmailNotifier | None = None,
    ) -> None:
        self.cfg = cfg
        self.notifier = notifier

        # Build ordered, deduplicated list of endpoints (primary -> fallbacks)
        endpoints: list[str] = []
        for raw in (cfg.base_url, *cfg.fallback_urls):
            clean = (raw or "").strip().rstrip("/")
            if clean and clean not in endpoints:
                endpoints.append(clean)
        self.endpoints: tuple[str, ...] = tuple(endpoints)

        # Build ordered, deduplicated list of models (primary -> fallbacks)
        models: list[str] = []
        for raw in (cfg.model, *cfg.fallback_models):
            clean = (raw or "").strip()
            if clean and clean not in models:
                models.append(clean)
        self.models: tuple[str, ...] = tuple(models)

        # Tracks the last working endpoint & model so subsequent jobs skip dead ones
        self.active_endpoint: str = self.endpoints[0] if self.endpoints else cfg.base_url.rstrip("/")
        self.active_model: str = self.models[0] if self.models else cfg.model
        self._client: httpx.AsyncClient | None = None

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "User-Agent": self.cfg.user_agent,
        }
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        return headers

    def _get_client(self) -> httpx.AsyncClient:
        """Lazily create a persistent ``httpx.AsyncClient`` connection pool."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.cfg.timeout_sec, connect=DEFAULT_OLLAMA_CONNECT_TIMEOUT_SEC),
                follow_redirects=False,
            )
            logger.debug(
                "Initialized persistent httpx.AsyncClient (timeout=%ss).",
                self.cfg.timeout_sec,
            )
        return self._client

    async def aclose(self) -> None:
        """Close the underlying ``httpx.AsyncClient`` if open."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            logger.debug("Closed OllamaClient httpx pool.")

    async def __aenter__(self) -> OllamaClient:
        self._get_client()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def check_endpoint(self, base_url: str) -> tuple[bool, list[str], str]:
        """Probe one endpoint via ``GET /api/tags``.

        Returns ``(is_healthy, available_models, detail)``.
        """
        url = f"{base_url.rstrip('/')}/api/tags"
        client = self._get_client()
        try:
            resp = await client.get(url, headers=self._headers(), timeout=DEFAULT_OLLAMA_HEALTH_TIMEOUT_SEC)
            if resp.status_code >= 400:
                logger.debug("Health probe %s returned HTTP %d.", url, resp.status_code)
                return False, [], f"HTTP {resp.status_code}"
            data = resp.json()
            models = [
                str(m.get("name", "")).strip()
                for m in (data.get("models") or [])
                if isinstance(m, dict) and str(m.get("name", "")).strip()
            ]
            return True, models, f"ok ({len(models)} model(s))"
        except Exception as exc:
            logger.debug("Health probe %s failed: %s: %s", url, type(exc).__name__, exc)
            return False, [], f"{type(exc).__name__}: {exc}"

    async def health_check(self) -> tuple[bool, str]:
        """Check all endpoints in order; updates ``active_endpoint`` on first hit."""
        errors: list[str] = []
        for ep in self.endpoints:
            ok, models, detail = await self.check_endpoint(ep)
            if ok:
                matched_model = next((candidate for candidate in self.models if candidate in models), None)
                if matched_model is None:
                    errors.append(f"{ep} (none of the configured models are installed)")
                    continue
                self.active_endpoint = ep
                self.active_model = matched_model
                logger.info(
                    "Ollama ready at %s (active_model=%s, pulled=%d).",
                    ep, self.active_model, len(models),
                    extra={"host": ep, "model": self.active_model},
                )
                return True, f"{ep}: {detail}; configured model installed"
            errors.append(f"{ep} ({detail})")
        return False, "; ".join(errors) or "no endpoints configured"

    async def wait_for_ready(
        self,
        *,
        wait_timeout_sec: float | None = None,
        poll_interval_sec: float | None = None,
    ) -> tuple[bool, str]:
        """Poll Colab/Kaggle Ollama endpoints until one responds or timeout hits.

        Useful when GitHub Actions starts slightly before the Colab/Kaggle
        notebook finishes installing Ollama and opening its tunnel.
        """
        timeout = self.cfg.wait_timeout_sec if wait_timeout_sec is None else wait_timeout_sec
        interval = self.cfg.wait_interval_sec if poll_interval_sec is None else poll_interval_sec
        deadline = time.monotonic() + max(0.0, timeout)
        attempt = 0

        logger.info(
            "Waiting for Ollama API across %d endpoint(s) (timeout=%.0fs, interval=%.0fs).",
            len(self.endpoints), timeout, interval,
        )

        last_detail = ""
        while True:
            attempt += 1
            ok, detail = await self.health_check()
            if ok:
                logger.info("Ollama API came online on attempt #%d: %s", attempt, detail)
                return True, detail

            last_detail = detail
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break

            sleep_for = min(interval, max(0.5, remaining))
            logger.warning(
                "Ollama not ready yet (attempt #%d): %s. Retrying in %.1fs (%.0fs left).",
                attempt, detail, sleep_for, remaining,
                extra={"attempt": attempt, "error": detail},
            )
            await asyncio.sleep(sleep_for)

        logger.error(
            "Ollama API did not become ready within %.0fs across %d endpoint(s): %s",
            timeout, len(self.endpoints), last_detail,
        )
        if self.notifier is not None:
            await self.notifier.send(
                "Ollama API Unreachable (Timeout)",
                f"Endpoints tried: {', '.join(self.endpoints)}\n"
                f"Last error: {last_detail}\n"
                f"Waited: {timeout:.0f}s ({attempt} attempt(s)).",
                level="ERROR",
            )
        return False, f"timeout after {timeout:.0f}s: {last_detail}"

    def _ordered_endpoints(self) -> list[str]:
        """Put the last known healthy endpoint first for minimal latency."""
        if self.active_endpoint in self.endpoints:
            return [self.active_endpoint] + [e for e in self.endpoints if e != self.active_endpoint]
        return list(self.endpoints)

    def _ordered_models(self) -> list[str]:
        """Put the last known healthy model first."""
        if self.active_model in self.models:
            return [self.active_model] + [m for m in self.models if m != self.active_model]
        return list(self.models)

    async def chat(
        self,
        system: str,
        user: str,
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
        task: str | None = None,
    ) -> str:
        """Send a native Ollama chat completion with retry and failover.

        ``task`` is optional OOCCupy gateway metadata. When present, the
        authenticated notebook gateway uses the ``X-OOccupy-Task`` request
        header to select the matching task prompt and sampler preset. The
        gateway consumes this header; it is never added to the Ollama payload.

        The endpoint remains the native ``/api/chat`` route: this preserves
        Ollama options such as ``top_k`` and its native JSON format contract.
        """
        if task is not None and task not in _SUPPORTED_OCCUPY_TASKS:
            raise ValueError(
                f"Unsupported OOCCupy task {task!r}; expected one of "
                f"{', '.join(sorted(_SUPPORTED_OCCUPY_TASKS))}."
            )
        client = self._get_client()
        temp = self.cfg.temperature if temperature is None else temperature
        num_predict = self.cfg.max_tokens if max_tokens is None else max_tokens
        errors: list[str] = []

        for ep in self._ordered_endpoints():
            url = f"{ep}/api/chat"
            endpoint_unreachable = False

            for model in self._ordered_models():
                if endpoint_unreachable:
                    break

                payload: dict[str, Any] = {
                    "model": model,
                    "stream": False,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "options": {
                        "temperature": temp,
                        "num_predict": num_predict,
                    },
                }
                if json_mode:
                    payload["format"] = "json"

                for attempt in range(1, self.cfg.max_retries + 1):
                    started = time.monotonic()
                    try:
                        logger.debug(
                            "POST %s (model=%s, task=%s, attempt=%d/%d, json_mode=%s).",
                            url, model, task or "default", attempt, self.cfg.max_retries, json_mode,
                        )
                        request_headers = self._headers()
                        if task is not None:
                            # Custom header is ignored by raw Ollama and consumed by the notebook gateway.
                            request_headers["X-OOccupy-Task"] = task
                        resp = await client.post(url, headers=request_headers, json=payload)
                        latency_ms = int((time.monotonic() - started) * 1000)

                        # Model missing (HTTP 404) -> skip retries, failover to next model
                        if resp.status_code == 404:
                            msg = f"{ep}/{model}: HTTP 404 (model not found or endpoint invalid)"
                            logger.warning("Failover model: %s", msg)
                            errors.append(msg)
                            break

                        # Auth failure -> no point retrying same endpoint
                        if resp.status_code in (401, 403):
                            msg = f"{ep}/{model}: HTTP {resp.status_code} (auth error)"
                            logger.error("Auth failure on Ollama endpoint: %s", msg)
                            errors.append(msg)
                            endpoint_unreachable = True
                            break

                        # Transient server/rate-limit error -> retry with exponential backoff
                        if resp.status_code in _RETRYABLE_STATUS_CODES:
                            msg = f"{ep}/{model}: HTTP {resp.status_code}"
                            logger.warning(
                                "Retryable HTTP error (attempt %d/%d): %s",
                                attempt, self.cfg.max_retries, msg,
                                extra={"http_status": resp.status_code, "attempt": attempt},
                            )
                            errors.append(msg)
                            if attempt < self.cfg.max_retries:
                                await asyncio.sleep(self.cfg.retry_backoff_sec * (2 ** (attempt - 1)))
                                continue
                            break

                        resp.raise_for_status()
                        data = resp.json()
                        content = (data.get("message") or {}).get("content", "")
                        if not isinstance(content, str) or not content.strip():
                            raise ValueError("empty message.content from Ollama")

                        # Cache winning endpoint & model for subsequent calls
                        if ep != self.active_endpoint or model != self.active_model:
                            logger.info(
                                "Switched active Ollama target to %s (model=%s).", ep, model
                            )
                        self.active_endpoint = ep
                        self.active_model = model
                        logger.debug(
                            "Ollama chat succeeded (%s/%s, %dms, %d chars).",
                            ep, model, latency_ms, len(content),
                            extra={"host": ep, "model": model, "latency_ms": latency_ms},
                        )
                        return content.strip()

                    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                        msg = f"{ep}/{model}: {type(exc).__name__}"
                        logger.warning(
                            "Endpoint unreachable (attempt %d/%d): %s",
                            attempt, self.cfg.max_retries, msg,
                        )
                        errors.append(msg)
                        if attempt < self.cfg.max_retries:
                            await asyncio.sleep(self.cfg.retry_backoff_sec * (2 ** (attempt - 1)))
                            continue
                        endpoint_unreachable = True
                        break
                    except (httpx.ReadTimeout, httpx.HTTPError, ValueError) as exc:
                        msg = f"{ep}/{model}: {type(exc).__name__}: {exc}"
                        logger.warning(
                            "Ollama request failed (attempt %d/%d): %s",
                            attempt, self.cfg.max_retries, msg,
                        )
                        errors.append(msg)
                        if attempt < self.cfg.max_retries:
                            await asyncio.sleep(self.cfg.retry_backoff_sec * (2 ** (attempt - 1)))
                            continue
                        break

        summary = "; ".join(errors[-6:]) if errors else "no endpoints/models available"
        logger.error("All Ollama endpoints and fallback models failed: %s", summary)
        raise OllamaAllEndpointsFailedError(summary)
