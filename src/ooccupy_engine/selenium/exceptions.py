#!/usr/bin/env python3

from __future__ import annotations
"""Custom exceptions for the Selenium scraper module."""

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

class ScraperError(Exception):
    """Base exception for all scraper-related failures."""


class DriverSetupError(ScraperError):
    """Raised when no browser/driver can be initialised."""


class ElementExtractionError(ScraperError):
    """Raised when a required element cannot be extracted."""


class NavigationError(ScraperError):
    """Raised when page navigation or wait fails."""


class AccessWallError(ScraperError):
    """Raised for CAPTCHA, login, bot-defense, or explicit access-denial pages."""


class ArtifactWriteError(ScraperError):
    """Raised when debug artifacts cannot be written."""