#!/usr/bin/env python3

from __future__ import annotations
"""Retry helpers using tenacity with Selenium-aware exception filtering."""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-01"

import asyncio
import functools
from ..configs import logger
from typing    import Any, Callable, TypeVar

from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException)
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential)

F = TypeVar("F", bound=Callable[..., Any])

_RETRYABLE_EXCEPTIONS = (
    TimeoutException,
    WebDriverException,
    StaleElementReferenceException,
    NoSuchElementException)

RETRY_CONFIG = dict(
    stop    = stop_after_attempt(3),
    wait    = wait_exponential(multiplier=1, min=2, max=10),
    retry   = retry_if_exception_type(_RETRYABLE_EXCEPTIONS),
    reraise = True)


def sync_retry(func: F) -> F:
    """Decorator: retry a synchronous function on transient Selenium errors."""
    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return retry(**RETRY_CONFIG)(func)(*args, **kwargs)
        except Exception:
            logger.exception("Retry exhausted for %s", func.__name__)
            raise

    return wrapper  # type: ignore[return-value]


def async_retry(func: F) -> F:
    """Decorator: retry an async function on transient Selenium errors."""
    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        async def _run() -> Any:
            return await func(*args, **kwargs)

        try:
            return await retry(**RETRY_CONFIG)(_run)()
        except Exception:
            logger.exception("Async retry exhausted for %s", func.__name__)
            raise

    return wrapper  # type: ignore[return-value]
    
if __name__ == "__main__":
    pass