#!/usr/bin/env python3
"""ooccupy-data-engine scraping and ingestion package."""

from __future__ import annotations

__author__     = "Aryanto"                             # noqa: E221
__copyright__  = "Copyright 2026, Masterofray/OOccupy" # noqa: E221
__credits__    = ["aryanto"]                           # noqa: E221
__license__    = "GNU_Public"                          # noqa: E221
__version__    = "1.2.1"                               # noqa: E221
__maintainer__ = "Aryanto"                             # noqa: E221
__email__      = "aryanto.dandan@gmail.com"            # noqa: E221
__status__     = "Development"                         # noqa: E221
__created__    = "2026-11-24"                          # noqa: E221
__modified__   = "2026-12-04"                          # noqa: E221

from typing    import Any                              # noqa: E271, E402
from importlib import import_module                    # noqa: E402
from .configs  import (                                # noqa: E402
    Settings,
    SourceConfig,
    SourceDefaults,
    configure_logging,
    load_registry,
    logger)


__all__ = [
    # Config & logging
    "Settings",
    "SourceConfig",
    "SourceDefaults",
    "configure_logging",
    "load_registry",
    "logger",
    # Pipeline & admin entrypoints
    "run_pipeline",
    "pipeline_main",
    "select_pollable_sources",
    "filter_selenium_fallbacks",
    "source_admin_main",
    # Connector & quality
    "NeonIngestionClient",
    "apply_quality_assessments",
    "assess_job_quality",
    # Core models & identity
    "JobRecord",
    "RawJob",
    "collapse_for_digest",
    "find_cross_source_candidates",
    # Digests
    "build_digest",
    "digest_jobs",
    "filter_applied_jobs",
    "filter_recent_jobs",
    "write_digest_artifacts",
    # Scrapers & browser
    "RssJsonScraper",
    "parse_json_jobs",
    "parse_rss",
    "SeleniumScraper",
    # Search
    "CandidateProfile",
    "SearchFilters",
    "build_search_plan",
    "filter_jobs",
    "score_job",
    # Utilities
    "AsyncHttpClient",
    "redact_secrets",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "run_pipeline"                : (".pipeline",        "run_pipeline"),                 # noqa: E203, E241
    "pipeline_main"               : (".pipeline",        "main"),                         # noqa: E203, E241
    "select_pollable_sources"     : (".pipeline",        "select_pollable_sources"),      # noqa: E203, E241
    "filter_selenium_fallbacks"   : (".pipeline",        "filter_selenium_fallbacks"),    # noqa: E203, E241
    "source_admin_main"           : (".source_admin",    "main"),                         # noqa: E203, E241
    "NeonIngestionClient"         : (".connector",       "NeonIngestionClient"),          # noqa: E203, E241
    "apply_quality_assessments"   : (".connector",       "apply_quality_assessments"),    # noqa: E203, E241
    "assess_job_quality"          : (".connector",       "assess_job_quality"),           # noqa: E203, E241
    "JobRecord"                   : (".core",            "JobRecord"),                    # noqa: E203, E241
    "RawJob"                      : (".core",            "RawJob"),                       # noqa: E203, E241
    "collapse_for_digest"         : (".core",            "collapse_for_digest"),          # noqa: E203, E241
    "find_cross_source_candidates": (".core",            "find_cross_source_candidates"), # noqa: E241
    "build_digest"                : (".digests",         "build_digest"),                 # noqa: E203, E241
    "digest_jobs"                 : (".digests",         "digest_jobs"),                  # noqa: E203, E241
    "filter_applied_jobs"         : (".digests",         "filter_applied_jobs"),          # noqa: E203, E241
    "filter_recent_jobs"          : (".digests",         "filter_recent_jobs"),           # noqa: E203, E241
    "write_digest_artifacts"      : (".digests",         "write_digest_artifacts"),       # noqa: E203, E241
    "RssJsonScraper"              : (".scrapers",        "RssJsonScraper"),               # noqa: E203, E241
    "parse_json_jobs"             : (".scrapers",        "parse_json_jobs"),              # noqa: E203, E241
    "parse_rss"                   : (".scrapers",        "parse_rss"),                    # noqa: E203, E241
    "SeleniumScraper"             : (".selenium",        "SeleniumScraper"),              # noqa: E203, E241
    "CandidateProfile"            : (".search.matching", "CandidateProfile"),             # noqa: E203
    "score_job"                   : (".search.matching", "score_job"),                    # noqa: E203
    "SearchFilters"               : (".search.filters",  "SearchFilters"),                # noqa: E203, E241
    "filter_jobs"                 : (".search.filters",  "filter_jobs"),                  # noqa: E203, E241
    "build_search_plan"           : (".search.search_plan", "build_search_plan"),         # noqa: E203
    "AsyncHttpClient"             : (".utils",           "AsyncHttpClient"),              # noqa: E203, E241
    "redact_secrets"              : (".utils",           "redact_secrets"),               # noqa: E203, E241
}


def __getattr__(name: str) -> Any:
    """Lazily resolve package-level exports with clear error logging."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module_path, attr_name = target
    try:
        module = import_module(module_path, package=__name__)
        return getattr(module, attr_name)
    except Exception as exc:
        logger.debug("ooccupy_engine.__init__: failed to resolve %r from %s: %s", name, module_path, exc)
        raise


def __dir__() -> list[str]:
    """Expose lazy exports to dir() and IDE completion."""
    return sorted(set(globals()) | set(__all__))