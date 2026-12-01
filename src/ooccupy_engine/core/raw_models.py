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
__modified__   = "2026-11-29"

import logging
from typing      import Any
from dataclasses import dataclass, field

# Failover import so the module runs both as a package and standalone
try:
    from .constants  import DEFAULT_SOURCE
    from .validators import (
        clean_optional_http_url,
        clean_optional_text,
        copy_meta_dict,
        validate_http_url,
        validate_non_empty,
    )
except ImportError:  # pragma: no cover
    from constants  import DEFAULT_SOURCE  # type: ignore[no-redef]
    from validators import (  # type: ignore[no-redef]
        clean_optional_http_url,
        clean_optional_text,
        copy_meta_dict,
        validate_http_url,
        validate_non_empty,
    )

logger = logging.getLogger(__name__)


# ==============================================================================
# Raw Scraper Record Model
# ==============================================================================
@dataclass(slots=True, init=False)
class RawJob:
    """Loose source record. Optional company/description fields are normalized later."""

    _title:       str
    _company:     str | None
    _url:         str
    _apply_url:   str | None
    _description: str | None
    source:       str
    published_at: str | None
    location:     str | None
    salary_text:  str | None
    raw_meta:     dict[str, Any] = field(default_factory=dict)

    def __init__(
        self,
        title:        str,
        company:      str | None,
        url:          str,
        apply_url:    str | None            = None,
        description:  str | None            = None,
        source:       str                   = DEFAULT_SOURCE,
        published_at: str | None            = None,
        location:     str | None            = None,
        salary_text:  str | None            = None,
        raw_meta:     dict[str, Any] | None = None,
    ) -> None:
        logger.debug("Initializing RawJob from source=%r url=%r", source, url)
        self.source       = validate_non_empty(source or DEFAULT_SOURCE, "source")
        self.title        = title
        self.company      = company
        self.url          = url
        self.apply_url    = apply_url
        self.description  = description
        self.published_at = clean_optional_text(published_at, "published_at")
        self.location     = clean_optional_text(location, "location")
        self.salary_text  = clean_optional_text(salary_text, "salary_text")
        self.raw_meta     = copy_meta_dict(raw_meta, "raw_meta")
        logger.info(
            "Created RawJob(source=%r, title=%r, company=%r)",
            self.source,
            self.title,
            self.company,
        )

    @property
    def title(self) -> str:
        return self._title

    @title.setter
    def title(self, value: str) -> None:
        self._title = validate_non_empty(value, "title")

    @property
    def company(self) -> str | None:
        return self._company

    @company.setter
    def company(self, value: str | None) -> None:
        self._company = clean_optional_text(value, "company")

    @property
    def url(self) -> str:
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = validate_http_url(value, "url")

    @property
    def apply_url(self) -> str | None:
        return self._apply_url

    @apply_url.setter
    def apply_url(self, value: str | None) -> None:
        # Fail-open on malformed optional apply_url in loose raw records
        self._apply_url = clean_optional_http_url(value, "apply_url", fail_open=True)

    @property
    def description(self) -> str | None:
        return self._description

    @description.setter
    def description(self, value: str | None) -> None:
        self._description = clean_optional_text(value, "description")

