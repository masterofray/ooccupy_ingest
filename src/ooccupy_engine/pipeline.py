#!/usr/bin/env python3

from __future__ import annotations
"""Production ingestion orchestrator with permanent applied-job exclusions and digest dispatch."""

import os
import sys
import json
import yaml
import asyncio
import logging
import argparse
from collections.abc import Sequence
from typing     import Any
from pathlib    import Path
from datetime   import UTC, datetime
try:
    from .configs   import (Settings,
                            SourceConfig,
                            configure_logging,
                            load_registry,
                            logger)
    from .connector import (NeonIngestionClient,
                            apply_quality_assessments)
    from .core      import (RawJob,
                            collapse_for_digest,
                            find_cross_source_candidates)
    from .digests   import (build_digest,
                            digest_jobs,
                            filter_applied_jobs,
                            filter_recent_jobs,
                            write_digest_artifacts)
    from .scrapers  import RssJsonScraper
    from .search    import (SearchFilters,
                            filter_jobs,
                            CandidateProfile,
                            candidate_search_terms,
                            score_job,
                            build_search_plan)
    from .utils     import (AsyncHttpClient,
                            redact_secrets)
except ImportError:
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in sys.path:
        sys.path.insert(0, _pkg_parent)
    from ooccupy_engine.configs   import (Settings,
                                          SourceConfig,
                                          configure_logging,
                                          load_registry,
                                          logger)
    from ooccupy_engine.connector import (NeonIngestionClient,
                                          apply_quality_assessments)
    from ooccupy_engine.core      import (RawJob,
                                          collapse_for_digest,
                                          find_cross_source_candidates)
    from ooccupy_engine.digests   import (build_digest,
                                          digest_jobs,
                                          filter_applied_jobs,
                                          filter_recent_jobs,
                                          write_digest_artifacts)
    from ooccupy_engine.scrapers  import RssJsonScraper
    from ooccupy_engine.search    import (SearchFilters,
                                          filter_jobs,
                                          CandidateProfile,
                                          candidate_search_terms,
                                          score_job,
                                          build_search_plan)
    from ooccupy_engine.utils     import (AsyncHttpClient,
                                          redact_secrets)


def _as_utc_timestamp(value: Any) -> datetime | None:
    """Parse PostgreSQL/JSON timestamps into aware UTC values."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except ValueError:
        return None


def assess_source_health(
    *,
    ready_count: int,
    attempted_rows: list[dict[str, Any]],
    raw_job_count: int,
    minimum_coverage: float = 0.50,
) -> dict[str, Any]:
    """Aggregate source health without hiding partial failures.

    A valid empty feed and a 304 Not Modified response count as successful
    source coverage. Needs-human outcomes remain distinct from source failure.
    """
    evaluated = len(attempted_rows)
    polled = sum(row.get("status") != "invalid_configuration" for row in attempted_rows)
    successes = sum(row.get("status") in {"success", "empty_results"} for row in attempted_rows)
    configuration_failures = sum(row.get("status") == "invalid_configuration" for row in attempted_rows)
    runtime_failures = sum(row.get("status") == "failed" for row in attempted_rows)
    failures = runtime_failures + configuration_failures
    human = sum(row.get("status") == "needs_human" for row in attempted_rows)
    coverage = successes / evaluated if evaluated else 0.0
    threshold = min(1.0, max(0.0, float(minimum_coverage)))
    threshold_met = evaluated > 0 and coverage >= threshold

    if ready_count == 0:
        verdict = "DEGRADED_NO_READY_SOURCES"
    elif polled == 0:
        verdict = "NO_SOURCES_POLLED"
    elif failures and failures >= polled and successes == 0 and human == 0:
        verdict = "DEGRADED_ALL_SOURCES_FAILED"
    elif failures:
        verdict = "DEGRADED_PARTIAL_SOURCE_FAILURE"
    elif human:
        verdict = "DEGRADED_HUMAN_REVIEW"
    elif raw_job_count == 0 and evaluated:
        verdict = "EMPTY_RESULTS"
    elif not evaluated:
        verdict = "NO_SOURCES_POLLED"
    else:
        verdict = "HEALTHY"

    return {
        "health_verdict": verdict,
        "sources_attempted": polled,
        "sources_evaluated": evaluated,
        "sources_succeeded": successes,
        "sources_failed": failures,
        "sources_configuration_failed": configuration_failures,
        "sources_needs_human": human,
        "source_success_coverage": round(coverage, 4),
        "minimum_source_coverage": threshold,
        "source_coverage_threshold_met": threshold_met,
    }


def select_pollable_sources(
    sources      : list[SourceConfig],            # noqa: E203
    source_health: dict[str, dict[str, Any]],
    *,
    now                : datetime | None = None,  # noqa: E203
    search_query_count : int = 1,
    max_retries        : int = 0,
) -> tuple[list[SourceConfig], dict[str, list[str]]]:
    """Apply server circuit state, minimum poll intervals, and UTC daily budgets."""
    current   = (now or datetime.now(UTC)).astimezone(UTC)  # noqa: E221
    today_utc = current.date().isoformat()
    skipped   : dict[str, list[str]] = {                    # noqa: E203, E221
        "circuit"      : list(),                            # noqa: E203
        "poll_interval": list(),
        "daily_quota"  : list(),                            # noqa: E203
    }
    active    : list[SourceConfig]   = list()               # noqa: E203, E221

    for source in sources:
        if not source.request_ready:
            continue

        state         = source_health.get(source.name, dict())  # noqa: E221
        circuit_until = _as_utc_timestamp(state.get("circuit_open_until"))
        if circuit_until and circuit_until > current:
            skipped["circuit"].append(source.name)
            continue

        last_attempt = _as_utc_timestamp(state.get("last_attempt_at"))
        if source.poll_interval_sec > 0 and last_attempt:
            if (current - last_attempt).total_seconds() < source.poll_interval_sec:
                skipped["poll_interval"].append(source.name)
                continue

        requests_today    = state.get("requests_today", 0)                                     # noqa: E221
        requests_day      = str(state.get("requests_day") or "")[:10]                          # noqa: E221
        pagination        = source.pagination if isinstance(source.pagination, dict) else {}   # noqa: E221
        max_pages = min(20, max(1, int(pagination.get("max_pages", 1))))
        profile_query = source.profile_query if isinstance(source.profile_query, dict) else {}
        query_limit = max(1, min(10, int(profile_query.get("max_queries", 1)))) if profile_query else 1
        if profile_query.get("combine_terms", False):
            query_limit = 1
        base_requests = max_pages * min(max(1, search_query_count), query_limit)
        # Reserve worst-case bounded retries so a source cannot exceed its
        # daily quota because transient failures generated extra attempts.
        reserved_requests = base_requests * (max(0, min(3, max_retries)) + 1)

        if source.max_requests_per_day is None:
            remaining_requests: int | None = None
        elif requests_day == today_utc and isinstance(requests_today, (int, float)):
            remaining_requests = source.max_requests_per_day - int(requests_today)
        else:
            remaining_requests = source.max_requests_per_day

        if source.max_requests_per_day is not None and source.max_requests_per_day < reserved_requests:
            logger.warning(
                "Source daily quota is permanently below worst-case reserved requests "
                "(max_requests_per_day=%d < reserved=%d; base=%d, max_retries=%d). "
                "Raise max_requests_per_day or lower max_pages/max_queries.",
                source.max_requests_per_day,
                reserved_requests,
                base_requests,
                max_retries,
                extra={"source": source.name},
            )
            skipped["daily_quota"].append(source.name)
            continue

        if remaining_requests is not None and remaining_requests < reserved_requests:
            skipped["daily_quota"].append(source.name)
            continue

        active.append(source)

    return active, skipped


def filter_selenium_fallbacks(
    active_sources  : list[SourceConfig],  # noqa: E203
    registry_sources: list[SourceConfig],
) -> tuple[list[SourceConfig], list[str]]:
    """Suppress browser scraping when an official API/RSS connector owns the portal.

    The registry, rather than only the currently pollable subset, is inspected. This
    prevents a temporary quota/poll-interval skip (or an intentionally disabled
    duplicate feed) from causing a Selenium fallback against the same provider. A
    source must explicitly share ``source_group`` to be considered the same portal.
    """
    preferred_groups = {
        source.source_group
        for source in registry_sources
        if source.source_group and source.type in {"rss", "json"}
    }
    selenium_sources = [source for source in active_sources if source.type == "selenium"]
    allowed          : list[SourceConfig] = list()  # noqa: E203, E221
    suppressed       : list[str]          = list()  # noqa: E203, E221

    for source in selenium_sources:
        if source.source_group and source.source_group in preferred_groups:
            suppressed.append(source.name)
        else:
            allowed.append(source)

    return allowed, suppressed


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="OOccupy job discovery, digestion, matching and applier workflow engine."
    )
    parser.add_argument("--dry-run",         action="store_true",                                     help="Scrape and create local digest artifacts without calling Neon.")                  # noqa: E241, E501
    parser.add_argument("--trigger",         choices=("schedule", "manual", "local"), default="local")                                                                                      # noqa: E241, E501
    parser.add_argument("--sources",         type=Path, default=None,                                 help="Override source registry path.")                                                  # noqa: E241, E501
    parser.add_argument("--profile",         type=Path, default=None,                                 help="Candidate profile YAML for local explainable scoring.")                           # noqa: E241, E501
    parser.add_argument("--no-assistant",    action="store_true",                                     help="Ingest only; do not trigger Neon digest/AI processing.")                          # noqa: E241, E501
    parser.add_argument("--filters",         type=Path, default=None,                                 help="Optional YAML search filters; see config/search_filters.example.yaml.")           # noqa: E241, E501
    parser.add_argument("--digest-max-jobs", type=int,  default=50,                                   help="Maximum recent jobs to score into the persisted digest.")                         # noqa: E241, E501
    return parser.parse_args(argv)


def _load_profile(path: Path | None) -> CandidateProfile | None:
    if path is None or not path.is_file():
        return None
    try:
        loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or dict()
        if not isinstance(loaded, dict):
            raise ValueError(f"Candidate profile must be a YAML mapping: {path}")
        return CandidateProfile.from_mapping(loaded)
    except Exception as exc:
        logger.warning(
            "Failed to load candidate profile; continuing without local scoring",
            extra={"path": str(path), "error": redact_secrets(str(exc))},
        )
        return None


def _load_search_filters(path: Path | None) -> SearchFilters:
    if path is None or not path.is_file():
        return SearchFilters()
    try:
        loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or dict()
        if not isinstance(loaded, dict):
            raise ValueError(f"Search filters must be a YAML mapping: {path}")

        allowed     = SearchFilters.__dataclass_fields__.keys()                           # noqa: E221
        values      = {key: value for key, value in loaded.items() if key in allowed}     # noqa: E221
        tuple_keys  = (                                                                   # noqa: E221
            "include_tags",
            "exclude_tags",
            "blocked_companies",
            "allowed_sources",
            "keywords_any",
            "keywords_none",
        )
        for key in tuple_keys:
            if key in values and isinstance(values[key], list):
                values[key] = tuple(str(item) for item in values[key])
        return SearchFilters(**values)
    except Exception as exc:
        logger.warning(
            "Failed to load search filters; failing over to default SearchFilters",
            extra={"path": str(path), "error": redact_secrets(str(exc))},
        )
        return SearchFilters()


def _import_playwright_scraper() -> type[Any] | None:
    """Lazy import of the optional Playwright ingestion backend."""
    try:
        from .scrapers.playwright_browser import PlaywrightScraper
        return PlaywrightScraper
    except Exception as exc:
        logger.warning("PlaywrightScraper unavailable: %s", redact_secrets(str(exc)))
        return None


async def _scrape_playwright_sources(
    sources: list[SourceConfig],
    recent_keys: set[tuple[str, str]],
    artifacts_dir: Path,
    *,
    retries: int = 2,
    transient_cooldown_sec: int = 1_800,
    permanent_cooldown_sec: int = 21_600,
) -> tuple[list[RawJob], list[dict[str, str]], list[dict[str, Any]]]:
    enabled = [source for source in sources if source.request_ready and source.type == "playwright"]
    if not enabled:
        return [], [], []
    scraper_cls = _import_playwright_scraper()
    if scraper_cls is None:
        message = "Playwright scraper module is unavailable"
        return [], [{"source": item.name, "error": message} for item in enabled], [
            {"source": item.name, "status": "failure", "item_count": 0, "error": message}
            for item in enabled
        ]
    scraper = scraper_cls(
        artifacts_dir,
        retries=retries,
        transient_cooldown_sec=transient_cooldown_sec,
        permanent_cooldown_sec=permanent_cooldown_sec,
    )
    return await scraper.scrape_many(enabled, recent_keys)


def _import_selenium_scraper() -> type[Any] | None:
    """Lazy import with package/standalone failover and graceful degradation."""
    try:
        from .selenium import SeleniumScraper

        return SeleniumScraper
    except ImportError:
        try:
            from ooccupy_engine.selenium import SeleniumScraper

            return SeleniumScraper
        except Exception as exc:
            logger.warning("SeleniumScraper unavailable: %s", redact_secrets(str(exc)))
            return None
    except Exception as exc:
        logger.warning("SeleniumScraper unavailable: %s", redact_secrets(str(exc)))
        return None


async def _scrape_selenium_sources(
    sources      : list[SourceConfig],        # noqa: E203
    recent_keys  : set[tuple[str, str]],      # noqa: E203
    artifacts_dir: Path,
    *,
    permanent_cooldown_sec: int = 21_600,
) -> tuple[list[RawJob], list[dict[str, str]], list[dict[str, Any]]]:
    enabled = [source for source in sources if source.request_ready and source.type == "selenium"]
    if not enabled:
        return list(), list(), list()

    scraper_cls = _import_selenium_scraper()
    if scraper_cls is None:
        errors = [
            {
                "source": source.name,
                "error" : "SeleniumScraper unavailable (missing dependency or import error)",  # noqa: E203
            }
            for source in enabled
        ]
        metrics = [
            {
                "source"    : source.name,                  # noqa: E203
                "status"    : "failure",                    # noqa: E203
                "item_count": 0,
                "error"     : "SeleniumScraper unavailable",  # noqa: E203
            }
            for source in enabled
        ]
        return list(), errors, metrics

    try:
        scraper = scraper_cls(artifacts_dir)
        results = await asyncio.gather(
            *(scraper.scrape(source, recent_keys) for source in enabled),
            return_exceptions=True,
        )
    except Exception as exc:
        safe_error = redact_secrets(str(exc))
        logger.error("Selenium scraping batch failed (%s)", type(exc).__name__, extra={"error": safe_error})
        errors = [
            {"source": source.name, "error": safe_error}
            for source in enabled
        ]
        metrics = [
            {"source": source.name, "status": "failure", "item_count": 0, "error": safe_error}
            for source in enabled
        ]
        return list(), errors, metrics

    jobs   : list[RawJob]         = list()  # noqa: E203, E221
    errors : list[dict[str, str]] = list()  # noqa: E203, E221
    metrics: list[dict[str, Any]] = list()  # noqa: E221

    for source, result in zip(enabled, results, strict=True):
        if isinstance(result, BaseException):
            if not isinstance(result, Exception):
                raise result
            is_human = type(result).__name__ == "AccessWallError"
            safe_error = (
                str(result)[:500] if is_human
                else f"Selenium source failed ({type(result).__name__}); inspect the source configuration and browser diagnostics."
            )
            status = "needs_human" if is_human else "failure"
            failure_class = "access_denied" if is_human else "browser_error"
            logger.error("Selenium source failed", extra={"source": source.name, "failure_class": failure_class, "error": redact_secrets(safe_error)})
            errors.append({"source": source.name, "error": safe_error})
            metrics.append({
                "source"    : source.name,  # noqa: E203
                "status"    : status,        # noqa: E203
                "item_count": 0,
                "error"     : safe_error,    # noqa: E203
                "failure_class": failure_class,
                "circuit_cooldown_sec": permanent_cooldown_sec,
            })
        else:
            jobs.extend(result)
            metrics.append({
                "source"     : source.name,  # noqa: E203
                "status"     : "success",    # noqa: E203
                "item_count" : len(result),  # noqa: E203
                "latency_ms" : None,         # noqa: E203
                "http_status": None,
            })

    return jobs, errors, metrics


def _write_json_artifact(path: Path, payload: Any, errors: list[dict[str, str]], label: str) -> None:
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        safe_error = redact_secrets(str(exc))
        logger.warning(
            "Failed to write artifact",
            extra={"artifact": label, "path": str(path), "error": safe_error},
        )
        errors.append({"source": f"artifact:{label}", "error": safe_error})


async def run_pipeline(
    *,
    dry_run        : bool,               # noqa: E203
    trigger        : str,                # noqa: E203
    settings       : Settings,           # noqa: E203
    sources_path   : Path | None = None, # noqa: E203
    profile_path   : Path | None = None, # noqa: E203
    run_assistant  : bool        = True, # noqa: E203
    digest_max_jobs: int         = 50,
    filters_path   : Path | None = None, # noqa: E203
) -> dict[str, Any]:
    """Run source ingestion, permanent-applied filtering, digest creation and optional assistant work."""
    registry_path         = (sources_path or settings.sources_file).resolve()  # noqa: E221
    candidate_profile     = _load_profile(profile_path or settings.profile_file)  # noqa: E221
    search_filters        = _load_search_filters(filters_path)                 # noqa: E221
    sources, tag_keywords = load_registry(registry_path, settings=settings)
    profile_search_terms = candidate_search_terms(candidate_profile, limit=4) if candidate_profile else ()

    settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
    enabled_sources = [source for source in sources if source.request_ready]
    if candidate_profile is None:
        logger.warning("Candidate profile is missing or invalid; profile-based scoring and source queries are disabled")
    elif not profile_search_terms:
        logger.warning("Candidate profile contains no target_titles/search_terms; source queries will use static defaults")

    recent_keys   : set[tuple[str, str]]       = set()   # noqa: E203, E221
    applied_urls  : set[str]                   = set()   # noqa: E203, E221
    applied_hashes: set[str]                   = set()   # noqa: E221
    client        : NeonIngestionClient | None = None    # noqa: E203, E221
    source_health : dict[str, dict[str, Any]]  = dict()  # noqa: E203, E221
    errors        : list[dict[str, str]]       = list()  # noqa: E203, E221
    for source in sources:
        if source.configuration_error:
            logger.error(
                "Source configuration rejected; source quarantined",
                extra={
                    "source": source.name,
                    "failure_class": "configuration",
                    "error": source.configuration_error,
                    "configuration_details": source.configuration_details or None,
                },
            )
            errors.append({"source": source.name, "error": source.configuration_error})

    if not dry_run:
        if not settings.neon_ingest_url or not settings.ingest_api_key:
            raise RuntimeError("NEON_INGEST_URL and INGEST_API_KEY are required for non-dry-run execution")

        fallback_url = os.getenv("NEON_INGEST_FALLBACK_URL") or None
        client       = NeonIngestionClient(  # noqa: E221
            settings.neon_ingest_url,
            settings.ingest_api_key,
            assistant_api_key = settings.applier_api_key,          # noqa: E251
            fallback_base_url = fallback_url,                      # noqa: E251
            timeout_sec       = settings.http_timeout_sec,         # noqa: E251
            assistant_timeout_sec = settings.neon_assistant_timeout_sec, # noqa: E251
            chunk_size        = settings.batch_size,               # noqa: E251
        )
        try:
            recent_keys                    = await client.fetch_recent_keys()    # noqa: E221
            applied_urls, applied_hashes   = await client.fetch_applied_keys()   # noqa: E221
            source_health                  = await client.fetch_source_health()  # noqa: E221
        except Exception as exc:
            safe_error = redact_secrets(str(exc))
            logger.warning(
                "Neon preflight sync failed; failing over to local state without preflight dedup/health",
                extra={"error": safe_error},
            )
            errors.append({"source": "neon-preflight", "error": safe_error})

    active_sources, source_skips = select_pollable_sources(
        enabled_sources,
        source_health,
        search_query_count=max(1, len(profile_search_terms)),
        max_retries=settings.http_retries,
    )
    skipped_by_circuit           = source_skips["circuit"]        # noqa: E221
    skipped_by_poll              = source_skips["poll_interval"]  # noqa: E221
    skipped_by_quota             = source_skips["daily_quota"]    # noqa: E221

    if skipped_by_circuit:
        logger.warning("Sources skipped by backend circuit breaker", extra={"sources": skipped_by_circuit})
    if skipped_by_poll:
        logger.info("Sources skipped by poll interval", extra={"sources": skipped_by_poll})
    if skipped_by_quota:
        logger.warning("Sources skipped by configured daily request quota", extra={"sources": skipped_by_quota})

    selenium_sources, selenium_suppressed = filter_selenium_fallbacks(active_sources, sources)
    playwright_sources = [source for source in active_sources if source.type == "playwright"]
    if selenium_suppressed:
        logger.info(
            "Selenium fallback suppressed because an API/RSS connector exists for the source group",
            extra={"sources": selenium_suppressed},
        )

    started       = datetime.now(UTC)  # noqa: E221
    source_metrics: list[dict[str, Any]] = list()
    http_jobs     : list[RawJob]         = list()  # noqa: E203, E221
    selenium_jobs : list[RawJob]         = list()  # noqa: E203, E221
    playwright_jobs: list[RawJob]        = list()

    try:
        try:
            async with AsyncHttpClient(
                timeout_sec = settings.http_timeout_sec,  # noqa: E251
                concurrency = settings.http_concurrency,  # noqa: E251
                retries     = settings.http_retries,      # noqa: E251
            ) as http:
                scraper              = RssJsonScraper(
                    http,
                    permanent_cooldown_sec=settings.permanent_source_cooldown_sec,
                    transient_cooldown_sec=settings.transient_source_cooldown_sec,
                    schema_cooldown_sec=settings.schema_source_cooldown_sec,
                )
                http_jobs, http_errors = await scraper.scrape_many(
                    active_sources,
                    recent_keys,
                    source_states=source_health,
                    search_terms=profile_search_terms,
                )
                source_metrics.extend(scraper.last_metrics)
                errors.extend(http_errors)
        except Exception as exc:
            safe_error = redact_secrets(str(exc))
            logger.error("HTTP/RSS/JSON scraping stage failed (%s)", type(exc).__name__, extra={"error": safe_error})
            errors.append({"source": "http-scraper", "error": safe_error})

        selenium_jobs, selenium_errors, selenium_metrics = await _scrape_selenium_sources(
            selenium_sources,
            recent_keys,
            settings.artifacts_dir,
            permanent_cooldown_sec=settings.permanent_source_cooldown_sec,
        )
        source_metrics.extend(selenium_metrics)
        errors.extend(selenium_errors)

        playwright_jobs, playwright_errors, playwright_metrics = await _scrape_playwright_sources(
            playwright_sources,
            recent_keys,
            settings.artifacts_dir,
            retries=settings.http_retries,
            transient_cooldown_sec=settings.transient_source_cooldown_sec,
            permanent_cooldown_sec=settings.permanent_source_cooldown_sec,
        )
        source_metrics.extend(playwright_metrics)
        errors.extend(playwright_errors)

        raw_jobs                        = http_jobs + selenium_jobs + playwright_jobs  # noqa: E221
        preflight_jobs, preflight_skipped = filter_recent_jobs(raw_jobs, recent_keys)
        digested                        = digest_jobs(preflight_jobs, tag_keywords)   # noqa: E221

        quality_summary: dict[str, Any] = {"by_source": {}}
        try:
            quality_summary = apply_quality_assessments(digested)
        except Exception as exc:
            safe_error = redact_secrets(str(exc))
            logger.warning("Quality assessment failed; continuing without quality metrics", extra={"error": safe_error})
            errors.append({"source": "quality-assessment", "error": safe_error})

        identity_candidates = list()
        try:
            identity_candidates = find_cross_source_candidates(digested)
        except Exception as exc:
            safe_error = redact_secrets(str(exc))
            logger.warning("Cross-source identity matching failed", extra={"error": safe_error})
            errors.append({"source": "identity-matching", "error": safe_error})

        for metric in source_metrics:
            quality = quality_summary.get("by_source", {}).get(str(metric.get("source")))
            if quality:
                metric.update(quality)

        applied_filtered, skipped_applied = filter_applied_jobs(digested, applied_urls, applied_hashes)
        if candidate_profile:
            for job in applied_filtered:
                try:
                    job.match_score = score_job(candidate_profile, job).score
                except Exception as exc:
                    logger.debug(
                        "Job scoring failed for %s: %s",
                        getattr(job, "title", "unknown"),
                        redact_secrets(str(exc)),
                    )

        selected_jobs        = filter_jobs(applied_filtered, search_filters)  # noqa: E221
        digest_jobs_selected = collapse_for_digest(selected_jobs)
        digest               = build_digest(digest_jobs_selected, candidate_profile)  # noqa: E221

        outputs: dict[str, Path] = {}
        try:
            outputs = write_digest_artifacts(digest, settings.artifacts_dir)
        except Exception as exc:
            safe_error = redact_secrets(str(exc))
            logger.warning("Failed to write digest artifacts", extra={"error": safe_error})
            errors.append({"source": "digest-artifacts", "error": safe_error})

        _write_json_artifact(settings.artifacts_dir / "quality_report.json", quality_summary, errors, "quality_report")
        _write_json_artifact(
            settings.artifacts_dir / "identity_candidates.json",
            [
                {
                    "left_job_id" : item.left_job_id,   # noqa: E203
                    "right_job_id": item.right_job_id,
                    "confidence"  : item.confidence,    # noqa: E203
                    "reasons"     : list(item.reasons), # noqa: E203
                }
                for item in identity_candidates
            ],
            errors,
            "identity_candidates",
        )

        if candidate_profile:
            try:
                profile_preferences = candidate_profile.preferences or dict()
                preferred_locations = profile_preferences.get("search_locations", list())
                locations           = [candidate_profile.location, candidate_profile.country]  # noqa: E221
                if isinstance(preferred_locations, list):
                    locations.extend(str(item) for item in preferred_locations if isinstance(item, str))

                plan = build_search_plan(candidate_profile, locations=locations)
                _write_json_artifact(
                    settings.artifacts_dir / "search_plan.json",
                    [
                        {
                            "query"    : item.query,      # noqa: E203
                            "rationale": item.rationale,
                            "priority" : item.priority,   # noqa: E203
                        }
                        for item in plan
                    ],
                    errors,
                    "search_plan",
                )
            except Exception as exc:
                safe_error = redact_secrets(str(exc))
                logger.warning("Search plan generation failed", extra={"error": safe_error})
                errors.append({"source": "search-plan", "error": safe_error})

        dry_run_payload = {
            "generated_at"                     : digest.generated_at,                             # noqa: E203
            "trigger"                          : trigger,                                         # noqa: E203
            "sources_enabled"                  : len(enabled_sources),                            # noqa: E203
            "sources_quarantined"              : skipped_by_circuit,                              # noqa: E203
            "sources_skipped_poll_interval"    : skipped_by_poll,                                 # noqa: E203
            "sources_skipped_daily_quota"      : skipped_by_quota,                                # noqa: E203
            "sources_selenium_suppressed_api_rss": selenium_suppressed,
            "raw_count"                        : len(raw_jobs),                                   # noqa: E203
            "preflight_skipped_7d"             : preflight_skipped,                               # noqa: E203
            "skipped_previously_applied"       : skipped_applied,                                 # noqa: E203
            "digested_count"                   : len(applied_filtered),                           # noqa: E203
            "selected_after_filters"           : len(selected_jobs),                              # noqa: E203
            "digest_representatives"           : len(digest_jobs_selected),                       # noqa: E203
            "cross_source_collapsed_for_digest": len(selected_jobs) - len(digest_jobs_selected),
            "quality"                          : quality_summary,                                 # noqa: E203
            "cross_source_duplicate_candidates": len(identity_candidates),
            "search_plan_generated"            : bool(candidate_profile),                         # noqa: E203
            "profile_available"                : digest.profile_available,                        # noqa: E203
            "digest_summary"                   : digest.summary,                                  # noqa: E203
            "errors"                           : errors,                                          # noqa: E203
            "jobs"                             : [job.to_payload() for job in digest_jobs_selected],  # noqa: E203
        }
        _write_json_artifact(settings.artifacts_dir / "dry_run_jobs.json", dry_run_payload, errors, "dry_run_jobs")

        ingestion_metrics: list[dict[str, Any]] = list()
        assistant_digest : dict[str, Any] | None = None  # noqa: E203, E221
        ingest_failed    : bool                  = False  # noqa: E203, E221

        if dry_run:
            logger.info(
                "Dry run finished",
                extra={
                    "raw"       : len(raw_jobs),                            # noqa: E203
                    "dedigested": len(applied_filtered),
                    "strong"    : digest.strong_matches,                    # noqa: E203
                    "possible"  : digest.possible_matches,                  # noqa: E203
                    "artifacts" : [str(path) for path in outputs.values()], # noqa: E203
                },
            )
        elif client is not None:
            try:
                ingestion_metrics = await client.ingest_jobs(
                    applied_filtered,
                    run_trigger    = trigger,         # noqa: E251
                    source_metrics = source_metrics,  # noqa: E251
                    source_errors  = errors,          # noqa: E251
                )
            except Exception as exc:
                failure = client._safe_http_failure(exc)
                logger.error(
                    "Neon job ingestion failed; local artifacts preserved",
                    extra={"failure": failure},
                )
                errors.append({
                    "source": "neon-ingest",
                    "error": str(failure.get("error_message") or type(exc).__name__),
                })
                ingest_failed = True

            neon_report = {
                "generated_at": datetime.now(UTC).isoformat(),
                "job_batches_expected": client.last_job_batch_count,
                "job_batches_succeeded": client.last_successful_job_batches,
                "job_batches_failed": bool(client.last_failed_batches),
                "job_batch_failures": client.last_batch_failures,
                "metadata_expected": client.last_metadata_expected,
                "metadata_persisted": client.last_metadata_persisted if client.last_metadata_expected else None,
                "metadata_failure": client.last_metadata_failure,
                "successful_job_run_id": client.last_job_run_id,
                "successful_response_count": len(ingestion_metrics),
                "inserted": sum(int(item.get("inserted", 0)) for item in ingestion_metrics),
                "received": sum(int(item.get("received", 0)) for item in ingestion_metrics),
            }
            _write_json_artifact(
                settings.artifacts_dir / "neon_ingest_report.json",
                neon_report,
                errors,
                "neon_ingest_report",
            )

            if client.last_failed_batches:
                ingest_failed = True
                summary_error = "; ".join(client.last_failed_batches)[:900]
                logger.error(
                    "Some Neon job batches failed",
                    extra={"batches": client.last_batch_failures},
                )
                errors.append({"source": "neon-ingest", "error": summary_error})

            if client.last_metadata_failure is not None:
                # Source metadata is important for health/circuit state but is
                # deliberately isolated from job persistence. Keep the failure
                # visible without reclassifying already persisted jobs as lost.
                metadata_error = str(client.last_metadata_failure.get("error_message") or "Metadata upload failed")
                logger.warning(
                    "Neon source metadata was not persisted; job records remain available",
                    extra={"failure": client.last_metadata_failure},
                )
                errors.append({"source": "neon-source-metadata", "error": metadata_error})

            if run_assistant and settings.applier_api_key:
                try:
                    run_id_val = client.last_job_run_id
                    assistant_digest = await client.run_digest(
                        max_jobs       = max(1, min(150, digest_max_jobs)),  # noqa: E251
                        trigger_source = trigger,                            # noqa: E251
                        include_ai     = True,                               # noqa: E251
                        run_id         = run_id_val,                         # noqa: E251
                    )
                except Exception as exc:
                    assistant_failure = client._safe_http_failure(exc)
                    logger.error(
                        "Neon applier digest failed; job ingestion remains persisted",
                        extra={
                            "endpoint": "assistant/digest",
                            "failure": assistant_failure,
                            "timeout_sec": settings.neon_assistant_timeout_sec,
                        },
                    )
                    errors.append({
                        "source": "neon-assistant",
                        "error": str(assistant_failure.get("error_message") or type(exc).__name__),
                    })
            elif run_assistant:
                logger.warning("APPLIER_API_KEY not set; ingestion completed without assistant digest")

        duration_ms = int((datetime.now(UTC) - started).total_seconds() * 1000)
        metric_by_source = {str(item.get("source")): item for item in source_metrics}
        error_by_source = {str(item.get("source")): str(item.get("error", "Source request failed")) for item in errors}
        skipped_status = {
            **{name: "skipped_circuit" for name in skipped_by_circuit},
            **{name: "skipped_poll_interval" for name in skipped_by_poll},
            **{name: "skipped_daily_quota" for name in skipped_by_quota},
        }
        source_rows: list[dict[str, Any]] = []
        for source in sources:
            metric = metric_by_source.get(source.name, {})
            missing = list(source.missing_environment)
            if missing:
                status = "missing_environment"
                reason = "Missing required environment variables: " + ", ".join(missing)
            elif source.configuration_error:
                status = "invalid_configuration"
                reason = source.configuration_error
            elif source.policy_status in source.blocked_policy_states:
                status = "policy_review_required" if source.policy_status == "review_required" else "policy_blocked"
                reason = source.disabled_reason or f"Source policy status is {source.policy_status}"
            elif not source.enabled:
                status = "disabled_in_registry"
                reason = source.disabled_reason or "Source is disabled in config/sources.yaml"
            elif source.name in skipped_status:
                status = skipped_status[source.name]
                if status == "skipped_poll_interval":
                    reason = f"Skipped by poll_interval_sec={source.poll_interval_sec}"
                elif status == "skipped_daily_quota":
                    reason = f"Skipped by daily request quota (max_requests_per_day={source.max_requests_per_day})"
                else:
                    reason = "Skipped by backend circuit breaker"
            elif metric.get("status") == "needs_human":
                status = "needs_human"
                reason = error_by_source.get(source.name) or str(metric.get("error", "Human review required"))
            elif metric.get("status") == "failure" or source.name in error_by_source:
                status = "failed"
                reason = error_by_source.get(source.name) or str(metric.get("error", "Source request failed"))
            elif metric.get("status") in {"success", "empty"} and int(metric.get("item_count", 0)) == 0:
                status = "empty_results"
                reason = "Provider responded, but no job records were parsed for this query"
            elif metric.get("status") == "success":
                status = "success"
                reason = None
            elif source.request_ready and source.name in {item.name for item in active_sources}:
                status = "not_polled"
                reason = "Source was active but did not emit a scrape metric"
            else:
                status = "not_polled"
                reason = "Source was not polled in this run"
            source_rows.append({
                "name": source.name,
                "adapter": source.adapter,
                "enabled": bool(source.enabled),
                "request_ready": bool(source.request_ready),
                "policy_status": source.policy_status,
                "configuration_error": source.configuration_error,
                "configuration_details": source.configuration_details or None,
                "missing_environment": missing,
                "status": status,
                "reason": reason,
                "item_count": int(metric.get("item_count", 0)),
                "http_status": metric.get("http_status"),
                "failure_class": metric.get("failure_class") or ("configuration" if source.configuration_error else None),
                "circuit_cooldown_sec": metric.get("circuit_cooldown_sec"),
                "response_item_count": metric.get("response_item_count"),
                "request_count": int(metric.get("request_count", 0)),
                "pages_fetched": int(metric.get("pages_fetched", 0)),
                "query_count": int(metric.get("query_count", 0)),
                "endpoint_used": metric.get("endpoint_used"),
                "fallback_used": bool(metric.get("fallback_used", False)),
                "attempted_endpoints": list(metric.get("attempted_endpoints", [])),
            })

        attempted_rows = [row for row in source_rows if row["status"] in {"success", "empty_results", "failed", "needs_human"}]
        assessed_rows = attempted_rows + [row for row in source_rows if row["status"] == "invalid_configuration"]
        health_assessment = assess_source_health(
            ready_count=sum(1 for source in sources if source.request_ready),
            attempted_rows=assessed_rows,
            raw_job_count=len(raw_jobs),
            minimum_coverage=settings.min_successful_source_coverage,
        )
        successful_rows = [row for row in attempted_rows if row["status"] in {"success", "empty_results"}]
        failed_rows = [row for row in assessed_rows if row["status"] in {"failed", "invalid_configuration"}]
        configuration_failed_rows = [row for row in assessed_rows if row["status"] == "invalid_configuration"]
        human_review_rows = [row for row in attempted_rows if row["status"] == "needs_human"]
        ready_count = sum(1 for source in sources if source.request_ready)
        health_verdict = str(health_assessment["health_verdict"])

        next_poll_candidates: list[datetime] = []
        current_utc = datetime.now(UTC)
        for src in sources:
            if src.name in skipped_by_poll and src.poll_interval_sec > 0:
                last_dt = _as_utc_timestamp(source_health.get(src.name, {}).get("last_attempt_at"))
                if last_dt:
                    from datetime import timedelta
                    next_poll_candidates.append(last_dt + timedelta(seconds=src.poll_interval_sec))
        earliest_next_poll_at = min(next_poll_candidates).isoformat() if next_poll_candidates else None

        diagnostics_payload = {
            "generated_at": current_utc.isoformat(),
            "health_verdict": health_verdict,
            "sources_skipped_poll_interval": len(skipped_by_poll),
            "sources_skipped_daily_quota": len(skipped_by_quota),
            "sources_skipped_circuit": len(skipped_by_circuit),
            "earliest_next_poll_at": earliest_next_poll_at,
            "profile_available": candidate_profile is not None,
            "profile_search_terms": list(profile_search_terms),
            "sources_configured": len(sources),
            "sources_ready": ready_count,
            "sources_active": len(active_sources),
            "sources_attempted": len(attempted_rows),
            "sources_evaluated": len(assessed_rows),
            "sources_succeeded": len(successful_rows),
            "sources_failed": len(failed_rows),
            "sources_configuration_failed": len(configuration_failed_rows),
            "sources_needs_human": len(human_review_rows),
            "source_success_coverage": health_assessment["source_success_coverage"],
            "minimum_source_coverage": health_assessment["minimum_source_coverage"],
            "source_coverage_threshold_met": health_assessment["source_coverage_threshold_met"],
            "raw_jobs_fetched": len(raw_jobs),
            "jobs_after_digest": len(applied_filtered),
            "source_errors": errors,
            "sources": source_rows,
        }
        diagnostics_path = settings.artifacts_dir / "source_diagnostics.json"
        try:
            diagnostics_path.write_text(json.dumps(diagnostics_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("Could not write source diagnostics artifact: %s", redact_secrets(str(exc)))

        if health_verdict.startswith("DEGRADED") or health_verdict in {"EMPTY_RESULTS", "NO_SOURCES_POLLED"}:
            logger.warning("Source ingestion health verdict: %s", health_verdict, extra={
                "sources_ready": ready_count, "sources_attempted": len(attempted_rows),
                "sources_failed": len(failed_rows), "sources_configuration_failed": len(configuration_failed_rows),
                "raw_jobs_fetched": len(raw_jobs),
                "diagnostics": str(diagnostics_path),
            })

        return {
            "health_verdict"               : health_verdict,
            "source_success_coverage"       : health_assessment["source_success_coverage"],
            "minimum_source_coverage"        : health_assessment["minimum_source_coverage"],
            "source_coverage_threshold_met"  : health_assessment["source_coverage_threshold_met"],
            "sources_configured"           : len(sources),
            "sources_ready"                : ready_count,
            "sources_active"               : len(active_sources),
            "sources_attempted"            : len(attempted_rows),
            "sources_evaluated"             : len(assessed_rows),
            "sources_failed"               : len(failed_rows),
            "sources_configuration_failed" : len(configuration_failed_rows),
            "sources_needs_human"          : len(human_review_rows),
            "profile_available"            : candidate_profile is not None,
            "profile_search_terms"          : list(profile_search_terms),
            "source_diagnostics"            : str(diagnostics_path),
            "sources_enabled"              : len(enabled_sources),                                                   # noqa: E203
            "sources_quarantined"          : len(skipped_by_circuit),                                                  # noqa: E203
            "sources_skipped_poll_interval": len(skipped_by_poll),
            "sources_skipped_daily_quota"  : len(skipped_by_quota),                                                    # noqa: E203
            "quarantined_source_names"     : skipped_by_circuit,                                                       # noqa: E203
            "poll_interval_skipped_names"  : skipped_by_poll,                                                          # noqa: E203
            "daily_quota_skipped_names"    : skipped_by_quota,                                                         # noqa: E203
            "selenium_suppressed_by_api_rss": len(selenium_suppressed),
            "selenium_suppressed_names"    : selenium_suppressed,                                                      # noqa: E203
            "playwright_sources_polled"    : len(playwright_metrics),
            "playwright_jobs_fetched"      : len(playwright_jobs),
            "raw_fetched"                  : len(raw_jobs),                                                            # noqa: E203
            "preflight_skipped"            : preflight_skipped,                                                        # noqa: E203
            "skipped_applied"              : skipped_applied,                                                          # noqa: E203
            "digested"                     : len(applied_filtered),                                                    # noqa: E203
            "local_strong_matches"         : digest.strong_matches if digest.profile_available else None,              # noqa: E203
            "local_possible_matches"       : digest.possible_matches if digest.profile_available else None,            # noqa: E203
            "ingested"                     : sum(int(item.get("inserted", 0)) for item in ingestion_metrics),          # noqa: E203
            "server_skipped_duplicates"    : sum(int(item.get("skipped_duplicates", 0)) for item in ingestion_metrics), # noqa: E203
            "source_errors"                : len(errors),                                                              # noqa: E203
            "ingest_failed"                : ingest_failed,                                                            # noqa: E203
            "neon_metadata_failed"         : bool(client and client.last_metadata_failure),                            # noqa: E203
            "neon_job_batch_failures"      : len(client.last_batch_failures) if client else 0,                         # noqa: E203
            "neon_ingest_report"           : str(settings.artifacts_dir / "neon_ingest_report.json") if client else None,
            "assistant_digest_id"          : assistant_digest.get("digest_id") if assistant_digest else None,          # noqa: E203
            "assistant_jobs_evaluated"     : assistant_digest.get("jobs_evaluated") if assistant_digest else None,     # noqa: E203
            "duration_ms"                  : duration_ms,                                                              # noqa: E203
        }
    finally:
        if client is not None:
            try:
                await client.close()
            except Exception as exc:
                logger.debug("Failed to close Neon client cleanly: %s", redact_secrets(str(exc)))


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        settings = Settings.from_env()
        configure_logging(settings.log_level)
        summary = asyncio.run(
            run_pipeline(
                dry_run         = args.dry_run,          # noqa: E251
                trigger         = args.trigger,          # noqa: E251
                settings        = settings,              # noqa: E251
                sources_path    = args.sources,          # noqa: E251
                profile_path    = args.profile,          # noqa: E251
                run_assistant   = not args.no_assistant, # noqa: E251
                digest_max_jobs = args.digest_max_jobs,  # noqa: E251
                filters_path    = args.filters,          # noqa: E251
            )
        )
    except Exception as exc:
        logger.error(
            "Pipeline execution failed",
            extra={
                "exception_type": type(exc).__name__,
                "error": redact_secrets(str(exc) or type(exc).__name__),
            },
        )
        return 1

    logger.info("Pipeline summary", extra=summary)
    if summary.get("ingest_failed"):
        # A live run that could not write to Neon must never look green in GitHub Actions.
        logger.error("Neon ingestion failed; failing the run so the problem is visible")
        return 1
    if summary.get("health_verdict") == "DEGRADED_NO_READY_SOURCES":
        logger.error(
            "No job source is ready (config_failed=%d). Check artifacts/source_diagnostics.json and GitHub variables/secrets.",
            int(summary.get("sources_configuration_failed", 0) or 0),
        )
        return 1
    if summary.get("health_verdict") == "DEGRADED_ALL_SOURCES_FAILED":
        logger.error("Every attempted job source failed; this run must not report success.")
        return 1
    if summary.get("health_verdict") == "EMPTY_RESULTS":
        logger.error("No job records were fetched; inspect artifacts/source_diagnostics.json before treating this run as successful.")
        return 2
    if summary.get("health_verdict") == "DEGRADED_PARTIAL_SOURCE_FAILURE":
        coverage = float(summary.get("source_success_coverage", 0.0) or 0.0)
        minimum = float(summary.get("minimum_source_coverage", 0.50) or 0.50)
        if bool(summary.get("source_coverage_threshold_met")):
            logger.warning(
                "Partial source failure; coverage %.1f%% meets the %.1f%% threshold. "
                "Healthy feeds completed; inspect artifacts/source_diagnostics.json for quarantined sources.",
                coverage * 100,
                minimum * 100,
            )
            return 0
        logger.error(
            "Partial source failure; coverage %.1f%% is below the %.1f%% threshold. "
            "Inspect artifacts/source_diagnostics.json.",
            coverage * 100,
            minimum * 100,
        )
        return 3
    if summary.get("health_verdict") == "DEGRADED_HUMAN_REVIEW":
        coverage = float(summary.get("source_success_coverage", 0.0) or 0.0)
        minimum = float(summary.get("minimum_source_coverage", 0.50) or 0.50)
        if bool(summary.get("source_coverage_threshold_met")):
            logger.warning(
                "A browser source requires human review, but independent-source coverage %.1f%% "
                "meets the %.1f%% threshold; inspect artifacts/source_diagnostics.json.",
                coverage * 100,
                minimum * 100,
            )
            return 0
        logger.error(
            "A browser source requires human review and source coverage %.1f%% is below the %.1f%% threshold; "
            "inspect artifacts/source_diagnostics.json and screenshots.",
            coverage * 100,
            minimum * 100,
        )
        return 5
    if summary.get("health_verdict") == "NO_SOURCES_POLLED":
        logger.error(
            "No source was polled (poll_interval=%d, daily_quota=%d, circuit=%d, config_failed=%d); "
            "inspect poll intervals, quotas, and artifacts/source_diagnostics.json.",
            int(summary.get("sources_skipped_poll_interval", 0) or 0),
            int(summary.get("sources_skipped_daily_quota", 0) or 0),
            int(summary.get("sources_quarantined", 0) or 0),
            int(summary.get("sources_configuration_failed", 0) or 0),
        )
        return 4
    return 1 if summary.get("ingest_failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())