"""Common asynchronous scraper contract."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ooccupy_engine.config import SourceConfig
from ooccupy_engine.models import RawJob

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
