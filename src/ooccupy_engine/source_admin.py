"""Operational commands for inspecting, validating, and safely probing sources."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ooccupy_engine.client import NeonIngestionClient
from ooccupy_engine.config import Settings, SourceConfig, load_registry
from ooccupy_engine.logger import configure_logging
from ooccupy_engine.scrapers.rss_json import _auth_for_source, parse_json_jobs, parse_rss
from ooccupy_engine.utils.http import AsyncHttpClient

LOGGER = logging.getLogger(__name__)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Inspect, validate, and probe the OOccupy declarative source registry."
    )
    parser.add_argument("command", choices=("list", "validate", "probe", "quality"))
    parser.add_argument("--sources", type=Path, default=None, help="Registry YAML path")
    parser.add_argument("--only", action="append", default=list(), help="Limit to a named source; repeatable")
    parser.add_argument("--include-disabled", action="store_true", help="Include disabled sources in probe diagnostics")
    parser.add_argument("--limit", type=int, default=30, help="History rows for quality command (1-100)")
    parser.add_argument("--log-level", default=os.getenv("LOG_LEVEL", "INFO"))
    return parser.parse_args(argv)


def _select(sources: list[SourceConfig], names: list[str]) -> list[SourceConfig]:
    if not names:
        return sources
    wanted = set(names)
    selected = [source for source in sources if source.name in wanted]
    missing = wanted - {source.name for source in selected}
    if missing:
        raise ValueError(f"Unknown source name(s): {', '.join(sorted(missing))}")
    return selected


def _list_sources(sources: list[SourceConfig]) -> None:
    for source in sources:
        LOGGER.info(
            "Source registry entry",
            extra={
                "source": source.name,
                "source_type": source.type,
                "adapter": source.adapter,
                "source_group": source.source_group,
                "enabled": source.enabled,
                "request_ready": source.request_ready,
                "missing_environment": list(source.missing_environment),
                "policy_status": source.policy_status,
                "category": source.category,
                "remote_scope": source.remote_scope,
                "poll_interval_sec": source.poll_interval_sec,
                "max_requests_per_day": source.max_requests_per_day,
                "attribution_required": source.attribution_required,
                "message_detail": source.disabled_reason or "",
            },
        )


def _validate_sources(sources: list[SourceConfig]) -> list[str]:
    issues: list[str] = list()
    for source in sources:
        prefix = f"{source.name}: "
        if source.attribution_required and (not source.attribution_name or not source.attribution_url):
            issues.append(prefix + "attribution is required but attribution_name/attribution_url is incomplete")
        if source.type == "selenium":
            if not source.item_selector or not source.title_selector or not source.link_selector:
                issues.append(prefix + "Selenium sources require item_selector, title_selector, and link_selector")
            if not source.company_selector and not source.company_name:
                issues.append(prefix + "Selenium sources need company_selector or company_name")
        if source.max_requests_per_day is not None and source.max_requests_per_day < 1:
            issues.append(prefix + "max_requests_per_day must be positive")
        if source.policy_status == "blocked" and source.enabled:
            issues.append(prefix + "blocked source must never be enabled")
        if source.redistribution_allowed and source.policy_status != "verified":
            issues.append(prefix + "redistribution_allowed requires a verified policy review")
        if source.pagination.get("mode") == "cursor" and not source.pagination.get("next_cursor_path"):
            issues.append(prefix + "cursor pagination requires next_cursor_path")
        if source.url_env and not os.getenv(source.url_env) and source.enabled:
            issues.append(prefix + f"url_env={source.url_env} is unset but source is enabled")
    return issues


def _safe_error(source: SourceConfig, error: Exception) -> str:
    message = str(error).replace(source.url, "[REDACTED_SOURCE_URL]")
    secret_names = [source.url_env, source.requires_env, source.auth.get("env"), *source.requires_env_all]
    for env_name in secret_names:
        if isinstance(env_name, str):
            secret = os.getenv(env_name)
            if secret:
                message = message.replace(secret, "[REDACTED]")
    return message[:1000]


async def _probe_source(source: SourceConfig, http: AsyncHttpClient) -> dict[str, Any]:
    headers, auth, params = _auth_for_source(source)
    started = time.perf_counter()
    response = await http.request(
        source.method,
        source.url,
        params=params,
        json_body=source.body if source.method == "POST" else None,
        headers=headers,
        auth=auth,
        allow_not_modified=True,
    )
    latency_ms = int((time.perf_counter() - started) * 1000)
    content_type = response.headers.get("content-type", "")
    if response.status_code == 304:
        count = 0
    elif source.type == "rss":
        count = len(parse_rss(response.content, source))
    else:
        payload = response.json()
        count = len(parse_json_jobs(payload, source))
    return {
        "source": source.name,
        "http_status": response.status_code,
        "latency_ms": latency_ms,
        "content_type": content_type,
        "jobs_detected": count,
    }


async def _run_probe(sources: list[SourceConfig], include_disabled: bool) -> int:
    candidates = [
        source for source in sources
        if source.type in {"rss", "json"} and (source.request_ready or include_disabled)
    ]
    failures = 0
    async with AsyncHttpClient(timeout_sec=15, concurrency=2, retries=1) as http:
        for source in candidates:
            if not source.request_ready:
                LOGGER.warning(
                    "Probe skipped by policy, credential, or enabled gate",
                    extra={"source": source.name, "message_detail": source.disabled_reason or source.policy_status},
                )
                continue
            try:
                result = await _probe_source(source, http)
                LOGGER.info("Source probe completed", extra=result)
            except Exception as exc:  # source-specific diagnostics must not abort other probes
                failures += 1
                LOGGER.error(
                    "Source probe failed",
                    extra={"source": source.name, "error": _safe_error(source, exc)},
                )
            if source.rate_limit_sec:
                await asyncio.sleep(source.rate_limit_sec)
    LOGGER.info("Source probe summary", extra={"count": len(candidates), "source_errors": failures})
    return 1 if failures else 0


async def _show_quality(settings: Settings, source_names: list[str], limit: int) -> int:
    if not settings.neon_ingest_url or not settings.ingest_api_key:
        LOGGER.error("NEON_INGEST_URL and INGEST_API_KEY are required for source quality history")
        return 1
    client = NeonIngestionClient(settings.neon_ingest_url, settings.ingest_api_key)
    try:
        names = source_names or [""]
        for name in names:
            rows = await client.fetch_source_quality(source=name or None, limit=limit)
            LOGGER.info("Source quality history", extra={"source": name or "all", "records": len(rows)})
            for row in rows:
                LOGGER.info("Source quality record", extra=row)
        return 0
    finally:
        await client.close()


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    configure_logging(args.log_level)
    settings = Settings.from_env()
    registry_path = (args.sources or settings.sources_file).resolve()
    try:
        sources, _ = load_registry(registry_path)
        selected = _select(sources, args.only)
        if args.command == "list":
            _list_sources(selected)
            return 0
        issues = _validate_sources(selected)
        for issue in issues:
            LOGGER.error("Source registry validation issue", extra={"error": issue})
        LOGGER.info(
            "Source registry validation completed",
            extra={"count": len(selected), "source_errors": len(issues)},
        )
        if issues:
            return 1
        if args.command == "probe":
            return asyncio.run(_run_probe(selected, args.include_disabled))
        if args.command == "quality":
            return asyncio.run(_show_quality(settings, [source.name for source in selected] if args.only else list(), args.limit))
        return 0
    except Exception:
        LOGGER.exception("Source registry command failed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
