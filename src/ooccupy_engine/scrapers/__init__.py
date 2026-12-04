#!/usr/bin/env python3

from __future__ import annotations
"""Scrapers package.
Contains RSS/JSON/API-based scrapers and their parsing helpers.
Public names are re-exported lazily from `scrapers.rss_json` so that
`from scrapers import parse_json_jobs, parse_rss, RssJsonScraper`
keeps working without eagerly importing optional dependencies.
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
__modified__   = "2026-12-04"

from typing    import Any
from importlib import import_module
from .base     import RecentKey
from ..configs import logger

__all__ = [# Main scraper class
           "RssJsonScraper",
           # Public parsers
           "parse_json_jobs",
           "parse_rss",
           # Stable helpers that external code may import
           "_source_metadata",
           "_source_attribution_meta",
           "_record",
           "_auth_for_source",
           "_has_recent_key",
           # Low-level parse utilities
           "_string",
           "_iso_date",
           "_lookup",
           "_rows",
           "_display",
           "_salary_text",
           "_rss_published",
           "_extract_company_from_title",
           "_parse_hn_jobs",
           "_parse_with_field_map"]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "RssJsonScraper":               (".rss_json", "RssJsonScraper"),
    "parse_json_jobs":              (".rss_json", "parse_json_jobs"),
    "parse_rss":                    (".rss_json", "parse_rss"),
    "_source_metadata":             (".rss_json", "_source_metadata"),
    "_source_attribution_meta":     (".rss_json", "_source_attribution_meta"),
    "_record":                      (".rss_json", "_record"),
    "_auth_for_source":             (".rss_json", "_auth_for_source"),
    "_has_recent_key":              (".rss_json", "_has_recent_key"),
    "_string":                      (".rss_json", "_string"),
    "_iso_date":                    (".rss_json", "_iso_date"),
    "_lookup":                      (".rss_json", "_lookup"),
    "_rows":                        (".rss_json", "_rows"),
    "_display":                     (".rss_json", "_display"),
    "_salary_text":                 (".rss_json", "_salary_text"),
    "_rss_published":               (".rss_json", "_rss_published"),
    "_extract_company_from_title":  (".rss_json", "_extract_company_from_title"),
    "_parse_hn_jobs":               (".rss_json", "_parse_hn_jobs"),
    "_parse_with_field_map":        (".rss_json", "_parse_with_field_map"),
}


def __getattr__(name: str) -> Any:
    """Lazily resolve public names; log and re-raise on failure."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module_path, attr_name = target
    try:
        module = import_module(module_path, package=__name__)
        value = getattr(module, attr_name)
        logger.debug("scrapers.__init__: lazily resolved %r from %s", name, module_path)
        return value
    except Exception as exc:
        # Failover: log clearly, then re-raise so caller knows import failed.
        logger.debug("scrapers.__init__: failed to resolve %r from %s: %s",
                     name, module_path, exc)
        raise


def __dir__() -> list[str]:
    """Expose lazy names to dir() and tab-completion."""
    return sorted(set(globals()) | set(__all__))