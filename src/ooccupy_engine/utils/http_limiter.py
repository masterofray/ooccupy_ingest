"""Async sliding-window rate limiter (standalone, no httpx dependency)."""

from __future__ import annotations

import asyncio
import time
from collections import deque

try:
    from ..config import logger
except (ImportError, ValueError):
    import logging
    logger = logging.getLogger(__name__)


class AsyncRateLimiter:
    """Limit calls to ``max_calls`` per ``period_sec`` using a sliding window.

    Parameters
    ----------
    max_calls:
        Maximum number of calls permitted per window (>= 1).
    period_sec:
        Window length in seconds (> 0).
    """

    def __init__(self, max_calls: int, period_sec: float) -> None:
        if max_calls < 1:
            raise ValueError("max_calls must be >= 1")
        if period_sec <= 0:
            raise ValueError("period_sec must be > 0")
        self._max_calls = max_calls
        self._period_sec = period_sec
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Block until a slot is available, then record the call."""
        async with self._lock:
            now = time.monotonic()
            self._purge_expired(now)
            if len(self._timestamps) >= self._max_calls:
                sleep_for = self._period_sec - (now - self._timestamps[0])
                if sleep_for > 0:
                    logger.debug("Rate limiter sleeping %.3fs", sleep_for)
                    await asyncio.sleep(sleep_for)
                now = time.monotonic()
                self._purge_expired(now)
            self._timestamps.append(now)

    @property
    def max_calls(self) -> int:
        return self._max_calls

    @property
    def period_sec(self) -> float:
        return self._period_sec

    def _purge_expired(self, now: float) -> None:
        cutoff = now - self._period_sec
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()


# ── self-test ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import asyncio as _asyncio

    async def _run() -> None:
        limiter = AsyncRateLimiter(max_calls=3, period_sec=0.2)
        t0 = time.monotonic()
        for _ in range(6):
            await limiter.acquire()
        elapsed = time.monotonic() - t0
        # 6 calls @ 3/0.2s → at least one full extra window (~0.2s)
        assert elapsed >= 0.15, elapsed
        print(f"http_limiter: passed (elapsed={elapsed:.3f}s)")

    _asyncio.run(_run())