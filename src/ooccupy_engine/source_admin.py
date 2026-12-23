#!/usr/bin/env python3
"""Operational commands for inspecting, validating, and safely probing sources."""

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
__modified__   = "2026-12-03"                          # noqa: E221

import os                                              # noqa: E402
import sys                                             # noqa: E402
import time                                            # noqa: E402
import asyncio                                         # noqa: E402
import logging                                         # noqa: E402
import argparse                                        # noqa: E402
from collections.abc import Sequence                   # noqa: E402
from typing          import Any                        # noqa: E271, E402
from pathlib         import Path                       # noqa: E271, E402


try:
    from .configs   import (Settings,                  # noqa: E271, E402
                            SourceConfig,
                            configure_logging,
                            load_registry,
                            logger)
    from .connector import NeonIngestionClient         # noqa: E271, E402
    from .scrapers  import (_auth_for_source,          # noqa: E271, E402
                            parse_json_jobs,
                            parse_rss)
    from .utils     import (AsyncHttpClient,           # noqa: E271, E402
                            redact_secrets)
except ImportError:
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in sys.path:
        sys.path.insert(0, _pkg_parent)
    from ooccupy_engine.configs   import (Settings,    # noqa: E271, E402
                                          SourceConfig,
                                          configure_logging,
                                          load_registry,
                                          logger)
    from ooccupy_engine.connector import NeonIngestionClient  # noqa: E271, E402
    from ooccupy_engine.scrapers  import (_auth_for_source,   # noqa: E271, E402
                                          parse_json_jobs,
                                          parse_rss)
    from ooccupy_engine.utils     import (AsyncHttpClient,    # noqa: E271, E402
                                          redact_secrets)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Inspect, validate, and probe the OOccupy declarative source registry."
    )
    parser.add_argument("command",            choices=("list", "validate", "probe", "quality"))                                                 # noqa: E241, E501
    parser.add_argument("--sources",          type=Path, default=None,         help="Registry YAML path")                                       # noqa: E241, E501
    parser.add_argument("--only",             action="append", default=list(), help="Limit to a named source; repeatable")                      # noqa: E241, E501
    parser.add_argument("--include-disabled", action="store_true",             help="Include disabled sources in probe diagnostics")            # noqa: E241, E501
    parser.add_argument("--limit",            type=int,  default=30,           help="History rows for quality command (1-100)")                 # noqa: E241, E501
    parser.add_argument("--log-level",        default=os.getenv("LOG_LEVEL", "INFO"))                                                           # noqa: E241, E501
    return parser.parse_args(argv)


def _select(sources: list[SourceConfig], names: list[str]) -> list[SourceConfig]:
    if not names:
        return sources
    wanted   = set(names)                                              # noqa: E221
    selected = [source for source in sources if source.name in wanted]
    missing  = wanted - {source.name for source in selected}           # noqa: E221
    if missing:
        raise ValueError(f"Unknown source name(s): {', '.join(sorted(missing))}")
    return selected


def _list_sources(sources: list[SourceConfig]) -> None:
    for source in sources:
        logger.info(
            "Source registry entry",
            extra={
                "source"              : source.name,                       # noqa: E203
                "source_type"         : source.type,                       # noqa: E203
                "adapter"             : source.adapter,                    # noqa: E203
                "source_group"        : source.source_group,               # noqa: E203
                "enabled"             : source.enabled,                    # noqa: E203
                "request_ready"       : source.request_ready,              # noqa: E203
                "missing_environment" : list(source.missing_environment),  # noqa: E203
                "policy_status"       : source.policy_status,              # noqa: E203
                "category"            : source.category,                   # noqa: E203
                "remote_scope"        : source.remote_scope,               # noqa: E203
                "poll_interval_sec"   : source.poll_interval_sec,          # noqa: E203
                "max_requests_per_day": source.max_requests_per_day,
                "attribution_required": source.attribution_required,
                "message_detail"      : source.disabled_reason or "",      # noqa: E203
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
        pagination = source.pagination if isinstance(source.pagination, dict) else {}
        if pagination.get("mode") == "cursor" and not pagination.get("next_cursor_path"):
            issues.append(prefix + "cursor pagination requires next_cursor_path")
        required_envs = {
            name
            for name in (
                source.requires_env,
                *source.requires_env_all,
                source.auth.get("env") if isinstance(source.auth, dict) else None,
            )
            if isinstance(name, str) and name
        }
        has_fallback_url = bool(source.url and source.url.startswith(("http://", "https://")))
        if (
            source.url_env
            and not os.getenv(source.url_env)
            and source.enabled
            and (source.url_env in required_envs or not has_fallback_url)
        ):
            issues.append(prefix + f"url_env={source.url_env} is unset but source is enabled")
    return issues


def _safe_error(source: SourceConfig, error: Exception) -> str:
    message = redact_secrets(str(error))
    if source.url:
        message = message.replace(source.url, "[REDACTED_SOURCE_URL]")
    auth_cfg     = source.auth if isinstance(source.auth, dict) else {}  # noqa: E221
    secret_names = [source.url_env, source.requires_env, auth_cfg.get("env"), *source.requires_env_all]
    for env_name in secret_names:
        if isinstance(env_name, str) and env_name:
            secret = os.getenv(env_name)
            if secret:
                message = message.replace(secret, "[REDACTED]")
    return message[:1000]


async def _probe_source(source: SourceConfig, http: AsyncHttpClient) -> dict[str, Any]:
    headers, auth, params = _auth_for_source(source)
    started               = time.perf_counter()                          # noqa: E221
    response              = await http.request(                          # noqa: E221
        source.method,
        source.url,
        params             = params,                                     # noqa: E251
        json_body          = source.body if source.method == "POST" else None,  # noqa: E251
        headers            = headers,                                    # noqa: E251
        auth               = auth,                                       # noqa: E251
        allow_not_modified = True,                                       # noqa: E251
        request_tag        = f"probe:{source.name}",                     # noqa: E251
    )
    latency_ms   = int((time.perf_counter() - started) * 1000)           # noqa: E221
    content_type = response.headers.get("content-type", "")

    if response.status_code == 304:
        count = 0
    elif response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code} ({content_type or 'unknown content-type'})")
    elif source.type == "rss":
        count = len(parse_rss(response.content, source))
    else:
        try:
            payload = response.json()
        except ValueError as exc:
            raise ValueError(f"Invalid JSON response (HTTP {response.status_code}): {exc}") from exc
        count = len(parse_json_jobs(payload, source))

    return {
        "source"       : source.name,           # noqa: E203
        "http_status"  : response.status_code,  # noqa: E203
        "latency_ms"   : latency_ms,            # noqa: E203
        "content_type" : content_type,          # noqa: E203
        "jobs_detected": count,
    }


async def _run_probe(sources: list[SourceConfig], include_disabled: bool) -> int:
    candidates = [
        source
        for source in sources
        if source.type in {"rss", "json"} and (source.request_ready or include_disabled)
    ]
    failures = 0
    try:
        async with AsyncHttpClient(timeout_sec=15, concurrency=2, retries=1) as http:
            for source in candidates:
                if not source.request_ready:
                    logger.warning(
                        "Probe skipped by policy, credential, or enabled gate",
                        extra={
                            "source"        : source.name,                                   # noqa: E203
                            "message_detail": source.disabled_reason or source.policy_status,
                        },
                    )
                    continue
                try:
                    result = await _probe_source(source, http)
                    logger.info("Source probe completed", extra=result)
                except Exception as exc:  # source-specific diagnostics must not abort other probes
                    failures += 1
                    logger.error(
                        "Source probe failed",
                        extra={
                            "source": source.name,
                            "error" : _safe_error(source, exc),  # noqa: E203
                        },
                    )
                if source.rate_limit_sec:
                    await asyncio.sleep(source.rate_limit_sec)
    except Exception as exc:
        logger.exception("Probe session failed", extra={"error": redact_secrets(str(exc))})
        return 1

    logger.info("Source probe summary", extra={"count": len(candidates), "source_errors": failures})
    return 1 if failures else 0


async def _show_quality(settings: Settings, source_names: list[str], limit: int) -> int:
    if not settings.neon_ingest_url or not settings.ingest_api_key:
        logger.error("NEON_INGEST_URL and INGEST_API_KEY are required for source quality history")
        return 1

    clamped_limit = max(1, min(100, limit))
    fallback_url  = os.getenv("NEON_INGEST_FALLBACK_URL") or None  # noqa: E221
    client        = NeonIngestionClient(                           # noqa: E221
        settings.neon_ingest_url,
        settings.ingest_api_key,
        fallback_base_url = fallback_url,                          # noqa: E251
        timeout_sec       = settings.http_timeout_sec,             # noqa: E251
    )
    failures = 0
    try:
        names = source_names or [""]
        for name in names:
            try:
                rows = await client.fetch_source_quality(source=name or None, limit=clamped_limit)
                logger.info(
                    "Source quality history",
                    extra={
                        "source" : name or "all",  # noqa: E203
                        "records": len(rows),
                    },
                )
                for row in rows:
                    logger.info("Source quality record", extra=row)
            except Exception as exc:
                failures += 1
                logger.error(
                    "Failed to fetch source quality history",
                    extra={
                        "source": name or "all",                 # noqa: E203
                        "error" : redact_secrets(str(exc)),      # noqa: E203
                    },
                )
        return 1 if failures else 0
    finally:
        try:
            await client.close()
        except Exception as exc:
            logger.debug("Failed to close Neon client cleanly: %s", redact_secrets(str(exc)))


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        configure_logging(args.log_level)
        settings      = Settings.from_env()                                 # noqa: E221
        registry_path = (args.sources or settings.sources_file).resolve()
        sources, _    = load_registry(registry_path, settings=settings)     # noqa: E221
        selected      = _select(sources, args.only)                         # noqa: E221

        if args.command == "list":
            _list_sources(selected)
            return 0

        issues = _validate_sources(selected)
        for issue in issues:
            logger.error("Source registry validation issue", extra={"error": issue})
        logger.info(
            "Source registry validation completed",
            extra={
                "count"        : len(selected),  # noqa: E203
                "source_errors": len(issues),
            },
        )
        if issues:
            return 1

        if args.command == "probe":
            return asyncio.run(_run_probe(selected, args.include_disabled))
        if args.command == "quality":
            return asyncio.run(
                _show_quality(
                    settings,
                    [source.name for source in selected] if args.only else list(),
                    args.limit,
                )
            )
        return 0
    except Exception as exc:
        logger.exception("Source registry command failed", extra={"error": redact_secrets(str(exc))})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())