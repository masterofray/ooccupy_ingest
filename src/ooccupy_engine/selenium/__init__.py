#!/usr/bin/env python3

from __future__ import annotations
"""
Selenium scraper package.
Public entry point for the hardened headless browser scraper that supports Chrome, Firefox, and Edge.
Existing code that imports from ``selenium_driver`` keeps working::
    from .selenium_driver import SeleniumScraper, ChromeDriverContext
    from scraper.selenium.selenium_driver import SeleniumScraper
You can now also import directly from the package::
from scraper.selenium import SeleniumScraper, ChromeDriverContext
"""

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


from .exceptions        import (ArtifactWriteError,
                                AccessWallError,
                                DriverSetupError,
                                ElementExtractionError,
                                NavigationError,
                                ScraperError)
from .retry_utils       import async_retry, sync_retry
from .driver_context    import ChromeDriverContext
from .extractors        import (find_element_safe,
                                get_text_safe,
                                require_element)
from .debug_artifacts   import write_debug_artifacts
from .selenium_driver   import SeleniumScraper


__all__ = ["SeleniumScraper",
           "ChromeDriverContext",
           "ScraperError",
           "AccessWallError",
           "DriverSetupError",
           "ElementExtractionError",
           "NavigationError",
           "ArtifactWriteError",
           "sync_retry",
           "async_retry",
           "find_element_safe",
           "get_text_safe",
           "require_element",
           "write_debug_artifacts"]
