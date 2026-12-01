#!/usr/bin/env python3

from __future__ import annotations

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

from abc       import ABC, abstractmethod
from ..configs import SourceConfig
from ..core    import RawJob

RecentKey = tuple[str, str]

class BaseScraper(ABC):
    """Abstract scraper contract for RSS/JSON and browser-backed sources."""

    @abstractmethod
    async def scrape(
        self,
        source: SourceConfig,
        recent_keys: set[RecentKey] | None = None,
    ) -> list[RawJob]:
        """Fetch jobs from one configured source."""
        raise NotImplementedError
