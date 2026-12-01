#!/usr/bin/env python3

from __future__ import annotations
"""Safe element/text extraction helpers with failover logging."""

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

from typing       import Any
from ..configs    import logger
from .retry_utils import sync_retry
from .exceptions  import ElementExtractionError
from selenium.webdriver.common.by import By
from selenium.common.exceptions   import WebDriverException


@sync_retry
def find_element_safe(container: Any, selector: str | None) -> Any | None:
    """Return first matching element or None. Retries on transient errors."""
    if not selector:
        return None
    try:
        return container.find_element(By.CSS_SELECTOR, selector)
    except WebDriverException as exc:
        logger.debug(
            "Element not found",
            extra={"selector": selector, "error": str(exc)},
        )
        return None


@sync_retry
def get_text_safe(container: Any, selector: str | None) -> str | None:
    """Return stripped text of first matching element, or None."""
    element = find_element_safe(container, selector)
    if element is None:
        return None
    try:
        value = element.text.strip()
        return value or None
    except WebDriverException as exc:
        logger.warning(
            "Could not read text",
            extra={"selector": selector, "error": str(exc)},
        )
        return None


@sync_retry
def require_element(container: Any, selector: str, *, label: str = "") -> Any:
    """Return an element or raise ``ElementExtractionError`` after retries."""
    element = find_element_safe(container, selector)
    if element is None:
        raise ElementExtractionError(
            f"Required element not found: {label or selector!r}"
        )
    return element

if __name__ == "__main__":
    pass