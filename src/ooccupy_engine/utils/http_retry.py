#!/usr/bin/env python3

from __future__ import annotations
"""Retry/backoff policy for the async HTTP client."""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-03"

import random
import email.utils
from datetime   import UTC, datetime
from ..configs  import logger
from .constants import (MAX_BACKOFF_BASE_SEC,
                        MAX_RETRY_AFTER_SEC,
                        RETRY_JITTER_RATIO,
                        is_retryable_status)

def parse_retry_after(value: str | None) -> float | None:
    """
    Parse a Retry-After header value 
    (seconds or HTTP-date); return seconds."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except (ValueError, TypeError):
        pass
    finally:
        try:
            parsed = email.utils.parsedate_to_datetime(value)
            if parsed is None:
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return max(0.0, (parsed - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            logger.warning("Could not parse Retry-After value %r", value)
            return None

def compute_retry_delay(
        response, # httpx.Response | None
        attempt   : int,
        *,
        max_delay : float = MAX_RETRY_AFTER_SEC,
    ) -> float:
    """Compute delay: prefer Retry-After, otherwise exponential backoff + jitter."""
    if response is not None:
        try:
            parsed = parse_retry_after(response.headers.get("Retry-After"))
        except Exception:
            parsed = None
        if parsed is not None:
            return min(max_delay, max(0.0, parsed))
    base = min(2 ** max(0, attempt), MAX_BACKOFF_BASE_SEC)
    return base + random.uniform(0.0, base * RETRY_JITTER_RATIO)


class BackoffPolicy:
    """Configurable exponential-backoff policy.
    base_sec, max_sec:
        Exponential backoff base and cap.
    jitter_ratio:
        Random jitter fraction of the chosen delay.
    respect_retry_after:
        If True, the ``Retry-After`` header takes precedence.
    """

    def __init__(
            self,
            *,
            base_sec            : float = 1.0,
            max_sec             : float = MAX_BACKOFF_BASE_SEC,
            jitter_ratio        : float = RETRY_JITTER_RATIO,
            respect_retry_after : bool  = True,
        ) -> None:
        self.base_sec            = max(0.0, base_sec)
        self.max_sec             = max(self.base_sec, max_sec)
        self.jitter_ratio        = max(0.0, jitter_ratio)
        self.respect_retry_after = respect_retry_after

    def delay(self, attempt: int, retry_after: str | None = None) -> float:
        if self.respect_retry_after:
            parsed = parse_retry_after(retry_after)
            if parsed is not None:
                return min(MAX_RETRY_AFTER_SEC, parsed)
        base = min(self.base_sec * (2 ** max(0, attempt)), self.max_sec)
        return base + random.uniform(0.0, base * self.jitter_ratio)


# ── self-test ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    assert parse_retry_after("5")          == 5.0
    assert parse_retry_after(None)         is None
    assert parse_retry_after("not-a-date") is None

    d0 = compute_retry_delay(None, 0)
    d3 = compute_retry_delay(None, 3)
    assert 0.9 <= d0 <= 1.5, d0
    assert 7.0 <= d3 <= 11.0, d3
    assert is_retryable_status(429)     and is_retryable_status(503)
    assert not is_retryable_status(404) and not is_retryable_status(None)

    policy = BackoffPolicy(base_sec=1.0, max_sec=8.0, jitter_ratio=0.0)
    assert policy.delay(0)                  == 1.0
    assert policy.delay(10)                 == 8.0
    assert policy.delay(0, retry_after="3") == 3.0
    logger.info("http_retry: all self-tests passed")
