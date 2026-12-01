"""Production ingestion orchestrator with permanent applied-job exclusions and digest dispatch."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from ooccupy_engine.client import NeonIngestionClient
from ooccupy_engine.config import Settings, SourceConfig, load_registry
from ooccupy_engine.digest import build_digest, write_digest_artifacts
from ooccupy_engine.digester import digest_jobs, filter_applied_jobs, filter_recent_jobs
from ooccupy_engine.logger import configure_logging
from ooccupy_engine.matching import CandidateProfile, score_job
from ooccupy_engine.quality import apply_quality_assessments
from ooccupy_engine.identity import collapse_for_digest, find_cross_source_candidates
from ooccupy_engine.filters import SearchFilters, filter_jobs
from ooccupy_engine.search_plan import build_search_plan
from ooccupy_engine.models import RawJob
from ooccupy_engine.scrapers.rss_json import RssJsonScraper
from ooccupy_engine.utils.http import AsyncHttpClient
from ooccupy_engine.utils.text import redact_secrets

LOGGER = logging.getLogger(__name__)


def _as_utc_timestamp(value: Any) -> datetime | None:
    """Parse PostgreSQL/JSON timestamps into aware UTC values."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except ValueError:
        return None


def select_pollable_sources(
    sources: list[SourceConfig],
    source_health: dict[str, dict[str, Any]],
    *,
    now: datetime | None = None,
) -> tuple[list[SourceConfig], dict[str, list[str]]]:
    """Apply server circuit state, minimum poll intervals, and UTC daily budgets."""
    current = now or datetime.now(UTC)
    current = current.astimezone(UTC)
    today_utc = current.date().isoformat()
    skipped: dict[str, list[str]] = {"circuit": list(), "poll_interval": list(), "daily_quota": list()}
    active: list[SourceConfig] = list()
    for source in sources:
        if not source.request_ready:
            continue
        state = source_health.get(source.name, dict())
        circuit_until = _as_utc_timestamp(state.get("circuit_open_until"))
        if circuit_until and circuit_until > current:
            skipped["circuit"].append(source.name)
            continue
        last_attempt = _as_utc_timestamp(state.get("last_attempt_at"))
        if source.poll_interval_sec > 0 and last_attempt:
            if (current - last_attempt).total_seconds() < source.poll_interval_sec:
                skipped["poll_interval"].append(source.name)
                continue
        requests_today = state.get("requests_today", 0)
        requests_day = str(state.get("requests_day") or "")[:10]
        reserved_requests = min(20, max(1, int(source.pagination.get("max_pages", 1))))
        if source.max_requests_per_day is None:
            remaining_requests: int | None = None
        elif requests_day == today_utc and isinstance(requests_today, (int, float)):
            remaining_requests = source.max_requests_per_day - int(requests_today)
        else:
            remaining_requests = source.max_requests_per_day
        if remaining_requests is not None and remaining_requests < reserved_requests:
            skipped["daily_quota"].append(source.name)
            continue
        active.append(source)
    return active, skipped


def filter_selenium_fallbacks(
    active_sources: list[SourceConfig],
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
    allowed: list[SourceConfig] = list()
    suppressed: list[str] = list()
    for source in selenium_sources:
        if source.source_group and source.source_group in preferred_groups:
            suppressed.append(source.name)
        else:
            allowed.append(source)
    return allowed, suppressed


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="OOccupy job discovery, digestion, matching and applier workflow engine.")
    parser.add_argument("--dry-run", action="store_true", help="Scrape and create local digest artifacts without calling Neon.")
    parser.add_argument("--trigger", choices=("schedule", "manual", "local"), default="local")
    parser.add_argument("--sources", type=Path, default=None, help="Override source registry path.")
    parser.add_argument("--profile", type=Path, default=None, help="Candidate profile YAML for local explainable scoring.")
    parser.add_argument("--no-assistant", action="store_true", help="Ingest only; do not trigger Neon digest/AI processing.")
    parser.add_argument("--filters", type=Path, default=None, help="Optional YAML search filters; see config/search_filters.example.yaml.")
    parser.add_argument("--digest-max-jobs", type=int, default=50, help="Maximum recent jobs to score into the persisted digest.")
    return parser.parse_args(argv)


def _load_profile(path: Path | None) -> CandidateProfile | None:
    if path is None or not path.is_file():
        return None
    loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or dict()
    if not isinstance(loaded, dict):
        raise ValueError(f"Candidate profile must be a YAML mapping: {path}")
    return CandidateProfile.from_mapping(loaded)


def _load_search_filters(path: Path | None) -> SearchFilters:
    if path is None or not path.is_file():
        return SearchFilters()
    loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or dict()
    if not isinstance(loaded, dict):
        raise ValueError(f"Search filters must be a YAML mapping: {path}")
    allowed = SearchFilters.__dataclass_fields__.keys()
    values = {key: value for key, value in loaded.items() if key in allowed}
    for key in ("include_tags", "exclude_tags", "blocked_companies", "allowed_sources", "keywords_any", "keywords_none"):
        if key in values and isinstance(values[key], list):
            values[key] = tuple(str(item) for item in values[key])
    return SearchFilters(**values)


async def _scrape_selenium_sources(
    sources: list[SourceConfig], recent_keys: set[tuple[str, str]], artifacts_dir: Path,
) -> tuple[list[RawJob], list[dict[str, str]], list[dict[str, Any]]]:
    enabled = [source for source in sources if source.request_ready and source.type == "selenium"]
    if not enabled:
        return list(), list(), list()
    from ooccupy_engine.scrapers.selenium_driver import SeleniumScraper

    scraper = SeleniumScraper(artifacts_dir)
    results = await asyncio.gather(*(scraper.scrape(source, recent_keys) for source in enabled), return_exceptions=True)
    jobs: list[RawJob] = list()
    errors: list[dict[str, str]] = list()
    metrics: list[dict[str, Any]] = list()
    for source, result in zip(enabled, results, strict=True):
        if isinstance(result, BaseException):
            safe_error = redact_secrets(str(result))
            LOGGER.error("Selenium source failed", extra={"source": source.name, "error": safe_error})
            errors.append({"source": source.name, "error": safe_error})
            metrics.append({"source": source.name, "status": "failure", "item_count": 0, "error": safe_error})
        else:
            jobs.extend(result)
            metrics.append({"source": source.name, "status": "success", "item_count": len(result), "latency_ms": None, "http_status": None})
    return jobs, errors, metrics


async def run_pipeline(
    *,
    dry_run: bool,
    trigger: str,
    settings: Settings,
    sources_path: Path | None = None,
    profile_path: Path | None = None,
    run_assistant: bool = True,
    digest_max_jobs: int = 50,
    filters_path: Path | None = None,
) -> dict[str, Any]:
    """Run source ingestion, permanent-applied filtering, digest creation and optional assistant work."""
    registry_path = (sources_path or settings.sources_file).resolve()
    candidate_profile = _load_profile(profile_path or settings.profile_file)
    search_filters = _load_search_filters(filters_path)
    sources, tag_keywords = load_registry(registry_path)
    settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
    enabled_sources = [source for source in sources if source.enabled]

    recent_keys: set[tuple[str, str]] = set()
    applied_urls: set[str] = set()
    applied_hashes: set[str] = set()
    client: NeonIngestionClient | None = None
    source_health: dict[str, dict[str, Any]] = dict()
    if not dry_run:
        if not settings.neon_ingest_url or not settings.ingest_api_key:
            raise RuntimeError("NEON_INGEST_URL and INGEST_API_KEY are required for non-dry-run execution")
        client = NeonIngestionClient(
            settings.neon_ingest_url,
            settings.ingest_api_key,
            assistant_api_key=settings.applier_api_key,
            timeout_sec=settings.http_timeout_sec,
            chunk_size=settings.batch_size,
        )
        try:
            recent_keys = await client.fetch_recent_keys()
            applied_urls, applied_hashes = await client.fetch_applied_keys()
            source_health = await client.fetch_source_health()
        except Exception:
            await client.close()
            raise

    active_sources, source_skips = select_pollable_sources(enabled_sources, source_health)
    skipped_by_circuit = source_skips["circuit"]
    skipped_by_poll = source_skips["poll_interval"]
    skipped_by_quota = source_skips["daily_quota"]
    if skipped_by_circuit:
        LOGGER.warning("Sources skipped by backend circuit breaker", extra={"sources": skipped_by_circuit})
    if skipped_by_poll:
        LOGGER.info("Sources skipped by poll interval", extra={"sources": skipped_by_poll})
    if skipped_by_quota:
        LOGGER.warning("Sources skipped by configured daily request quota", extra={"sources": skipped_by_quota})

    selenium_sources, selenium_suppressed = filter_selenium_fallbacks(active_sources, sources)
    if selenium_suppressed:
        LOGGER.info(
            "Selenium fallback suppressed because an API/RSS connector exists for the source group",
            extra={"sources": selenium_suppressed},
        )

    started = datetime.now(UTC)
    errors: list[dict[str, str]] = list()
    source_metrics: list[dict[str, Any]] = list()
    try:
        async with AsyncHttpClient(
            timeout_sec=settings.http_timeout_sec,
            concurrency=settings.http_concurrency,
            retries=settings.http_retries,
        ) as http:
            scraper = RssJsonScraper(http)
            http_jobs, http_errors = await scraper.scrape_many(
                active_sources, recent_keys, source_states=source_health,
            )
            source_metrics.extend(scraper.last_metrics)
            errors.extend(http_errors)

        selenium_jobs, selenium_errors, selenium_metrics = await _scrape_selenium_sources(
            selenium_sources, recent_keys, settings.artifacts_dir,
        )
        source_metrics.extend(selenium_metrics)
        errors.extend(selenium_errors)

        raw_jobs = http_jobs + selenium_jobs
        preflight_jobs, preflight_skipped = filter_recent_jobs(raw_jobs, recent_keys)
        digested = digest_jobs(preflight_jobs, tag_keywords)
        quality_summary = apply_quality_assessments(digested)
        identity_candidates = find_cross_source_candidates(digested)
        for metric in source_metrics:
            quality = quality_summary["by_source"].get(str(metric.get("source")))
            if quality:
                metric.update(quality)
        applied_filtered, skipped_applied = filter_applied_jobs(digested, applied_urls, applied_hashes)
        if candidate_profile:
            for job in applied_filtered:
                job.match_score = score_job(candidate_profile, job).score
        selected_jobs = filter_jobs(applied_filtered, search_filters)
        digest_jobs_selected = collapse_for_digest(selected_jobs)
        digest = build_digest(digest_jobs_selected, candidate_profile)
        outputs = write_digest_artifacts(digest, settings.artifacts_dir)
        (settings.artifacts_dir / "quality_report.json").write_text(
            json.dumps(quality_summary, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        (settings.artifacts_dir / "identity_candidates.json").write_text(
            json.dumps([{
                "left_job_id": item.left_job_id,
                "right_job_id": item.right_job_id,
                "confidence": item.confidence,
                "reasons": list(item.reasons),
            } for item in identity_candidates], ensure_ascii=False, indent=2), encoding="utf-8",
        )
        if candidate_profile:
            profile_preferences = candidate_profile.preferences or dict()
            preferred_locations = profile_preferences.get("search_locations", list())
            locations = [candidate_profile.location, candidate_profile.country]
            if isinstance(preferred_locations, list):
                locations.extend(str(item) for item in preferred_locations if isinstance(item, str))
            plan = build_search_plan(candidate_profile, locations=locations)
            (settings.artifacts_dir / "search_plan.json").write_text(
                json.dumps([{"query": item.query, "rationale": item.rationale, "priority": item.priority} for item in plan], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        dry_run_payload = {
            "generated_at": digest.generated_at,
            "trigger": trigger,
            "sources_enabled": len(enabled_sources),
            "sources_quarantined": skipped_by_circuit,
            "sources_skipped_poll_interval": skipped_by_poll,
            "sources_skipped_daily_quota": skipped_by_quota,
            "sources_selenium_suppressed_api_rss": selenium_suppressed,
            "raw_count": len(raw_jobs),
            "preflight_skipped_7d": preflight_skipped,
            "skipped_previously_applied": skipped_applied,
            "digested_count": len(applied_filtered),
            "selected_after_filters": len(selected_jobs),
            "digest_representatives": len(digest_jobs_selected),
            "cross_source_collapsed_for_digest": len(selected_jobs) - len(digest_jobs_selected),
            "quality": quality_summary,
            "cross_source_duplicate_candidates": len(identity_candidates),
            "search_plan_generated": bool(candidate_profile),
            "profile_available": digest.profile_available,
            "digest_summary": digest.summary,
            "errors": errors,
            "jobs": [job.to_payload() for job in digest_jobs_selected],
        }
        output_path = settings.artifacts_dir / "dry_run_jobs.json"
        output_path.write_text(json.dumps(dry_run_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        ingestion_metrics: list[dict[str, Any]] = list()
        assistant_digest: dict[str, Any] | None = None
        if dry_run:
            LOGGER.info("Dry run finished", extra={
                "raw": len(raw_jobs), "dedigested": len(applied_filtered), "strong": digest.strong_matches,
                "possible": digest.possible_matches, "artifacts": [str(path) for path in outputs.values()],
            })
        elif client is not None:
            ingestion_metrics = await client.ingest_jobs(
                applied_filtered, run_trigger=trigger, source_metrics=source_metrics, source_errors=errors,
            )
            if run_assistant and settings.applier_api_key:
                try:
                    assistant_digest = await client.run_digest(
                        max_jobs=max(1, min(100, digest_max_jobs)),
                        trigger_source=trigger,
                        include_ai=True,
                        run_id=str(ingestion_metrics[-1].get("run_id")) if ingestion_metrics and ingestion_metrics[-1].get("run_id") else None,
                    )
                except Exception as exc:
                    safe_error = redact_secrets(str(exc))
                    LOGGER.exception("Neon applier digest failed", extra={"error": safe_error})
                    errors.append({"source": "neon-assistant", "error": safe_error})
            elif run_assistant:
                LOGGER.warning("APPLIER_API_KEY not set; ingestion completed without assistant digest")

        duration_ms = int((datetime.now(UTC) - started).total_seconds() * 1000)
        return {
            "sources_enabled": len(enabled_sources),
            "sources_quarantined": len(skipped_by_circuit),
            "sources_skipped_poll_interval": len(skipped_by_poll),
            "sources_skipped_daily_quota": len(skipped_by_quota),
            "quarantined_source_names": skipped_by_circuit,
            "poll_interval_skipped_names": skipped_by_poll,
            "daily_quota_skipped_names": skipped_by_quota,
            "selenium_suppressed_by_api_rss": len(selenium_suppressed),
            "selenium_suppressed_names": selenium_suppressed,
            "raw_fetched": len(raw_jobs),
            "preflight_skipped": preflight_skipped,
            "skipped_applied": skipped_applied,
            "digested": len(applied_filtered),
            "local_strong_matches": digest.strong_matches if digest.profile_available else None,
            "local_possible_matches": digest.possible_matches if digest.profile_available else None,
            "ingested": sum(int(item.get("inserted", 0)) for item in ingestion_metrics),
            "server_skipped_duplicates": sum(int(item.get("skipped_duplicates", 0)) for item in ingestion_metrics),
            "source_errors": len(errors),
            "assistant_digest_id": assistant_digest.get("digest_id") if assistant_digest else None,
            "assistant_jobs_evaluated": assistant_digest.get("jobs_evaluated") if assistant_digest else None,
            "duration_ms": duration_ms,
        }
    finally:
        if client is not None:
            await client.close()


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = Settings.from_env()
    configure_logging(settings.log_level)
    try:
        summary = asyncio.run(run_pipeline(
            dry_run=args.dry_run,
            trigger=args.trigger,
            settings=settings,
            sources_path=args.sources,
            profile_path=args.profile,
            run_assistant=not args.no_assistant,
            digest_max_jobs=args.digest_max_jobs,
            filters_path=args.filters,
        ))
    except Exception:
        LOGGER.exception("Pipeline execution failed")
        return 1
    LOGGER.info("Pipeline summary", extra=summary)
    effective_sources = max(1, summary["sources_enabled"] - summary.get("sources_quarantined", 0))
    return 0 if summary["source_errors"] < effective_sources else 1


if __name__ == "__main__":
    raise SystemExit(main())
