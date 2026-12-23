#!/usr/bin/env python3
"""CLI for the OOccupy job application preparation & Agentic AI toolkit.

Subcommands: ``plan`` (default), ``agent``, ``stats``, ``mark``.
"""

from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.4.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-18"

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..configs import logger
from ..configs.jobapplyconf import (
    ApplicationConfig,
    DB_ERROR_MAX_LEN,
    DEFAULT_RESUME_TIMEOUT_SEC,
    ERROR_MAX_LEN,
    KNOWN_SUBCOMMANDS,
    SENSITIVE_URI_RE,
    load_config,
    load_ollama_agent_config,
    load_submit_config,
    STRICT_MODE_DEFAULT,
    load_tracker_path,
)
from ..agentic import run_agent_pipeline
from .client import DigestClient, DigestClientError, load_digest_file
from .coverletter import make_generator
from .database import Database
from .planner import enrich_with_cover_letters, plan_applications
from .resume import ResumeStatus, validate_resume
from .tracking import ApplicationTracker
from .writer import write_plan


def _sanitize_error_message(exc: Exception, max_len: int = ERROR_MAX_LEN) -> str:
    cleaned = SENSITIVE_URI_RE.sub("[REDACTED_URI]", str(exc)).strip()
    return cleaned[:max_len]


def _build_parser() -> argparse.ArgumentParser:
    logger.debug("Building argparse parser for jobapply CLI.")
    parser = argparse.ArgumentParser(
        prog="python -m ooccupy_engine.jobapply",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=False)

    # plan
    plan_parser = sub.add_parser("plan", help="Prepare application packets.")
    plan_parser.add_argument("--output", type=Path, default=None)
    plan_parser.add_argument("--profile", type=Path, default=None)
    plan_parser.add_argument("--digest-file", type=Path, default=None)
    plan_parser.add_argument("--min-score", type=int, default=None)
    plan_parser.add_argument("--limit", type=int, default=None)
    plan_parser.add_argument("--no-covers", action="store_true")
    plan_parser.add_argument("--no-db", action="store_true")
    plan_parser.add_argument("--resume-timeout", type=float, default=DEFAULT_RESUME_TIMEOUT_SEC)
    plan_parser.add_argument("--strict", action="store_true", help="Exit non-zero when health is degraded.")

    # agent (new Ollama Agentic AI subcommand)
    agent_parser = sub.add_parser(
        "agent",
        help="Run the Ollama Agentic AI evaluator & application-kit builder (Colab/Kaggle).",
    )
    agent_parser.add_argument("--output", type=Path, default=None)
    agent_parser.add_argument("--profile", type=Path, default=None)
    agent_parser.add_argument("--digest-file", type=Path, default=None)
    agent_parser.add_argument("--min-score", type=int, default=None)
    agent_parser.add_argument("--limit", type=int, default=None)
    agent_parser.add_argument("--ollama-url", default=None, help="Ollama tunnel URL (Colab/Kaggle).")
    agent_parser.add_argument("--ollama-model", default=None, help="Ollama model name.")
    agent_parser.add_argument("--no-covers", action="store_true")
    agent_parser.add_argument("--strict", action="store_true", help="Exit non-zero when the agent run is degraded.")

    # fill (semi-auto Playwright ATS form filler)
    fill_parser = sub.add_parser(
        "fill",
        help="Validate and optionally submit allowlisted ATS applications (three opt-ins required).",
    )
    fill_parser.add_argument("--profile", type=Path, default=None)
    fill_parser.add_argument("--kits-dir", type=Path, default=Path("artifacts/jobapply/agent_kits"))
    fill_parser.add_argument("--kit-file", type=Path, default=None)
    fill_parser.add_argument("--resume-file", type=Path, default=None)
    fill_parser.add_argument("--screenshots-dir", type=Path, default=None)
    fill_parser.add_argument("--max-jobs", type=int, default=None)
    fill_parser.add_argument("--headed", action="store_true", help="Show Chromium; default is headless.")
    fill_parser.add_argument("--dry-run", action="store_true", help="Force dry-run, even when all opt-ins are set.")
    fill_parser.add_argument("--submit", action="store_true", help="Third explicit opt-in; also requires config and JOBAPPLY_ALLOW_SUBMIT=true.")
    fill_parser.add_argument("--strict", action="store_true", help="Exit non-zero for degraded submission runs.")

    # stats
    stats_parser = sub.add_parser("stats", help="Print tracker statistics.")
    stats_parser.add_argument("--profile", type=Path, default=None)

    # mark
    mark_parser = sub.add_parser("mark", help="Record an application status.")
    mark_parser.add_argument("--job-id", required=True)
    mark_parser.add_argument(
        "--status",
        required=True,
        choices=("applied", "skipped", "forget", "interview", "offer", "rejected"),
    )
    mark_parser.add_argument("--profile", type=Path, default=None)
    mark_parser.add_argument("--title", default="")
    mark_parser.add_argument("--company", default="")
    mark_parser.add_argument("--job-url", default="")

    return parser


def _resolve_digest_path(cli_value: Path | None) -> Path | None:
    if cli_value is not None:
        return cli_value
    env_value = os.getenv("JOBAPPLY_DIGEST_FILE", "").strip()
    return Path(env_value) if env_value else None


def _replace_cv_text(config: ApplicationConfig, cv_text: str) -> ApplicationConfig:
    return replace(config, profile_cv_text=cv_text)


def _record_tracker_status(tracker: ApplicationTracker, job_id: str, status: str) -> None:
    if status == "forget":
        tracker.unmark(job_id)
        return
    if status == "skipped":
        tracker.mark_skipped(job_id)
        return
    status_method_map = {
        "interview": "mark_interview",
        "offer": "mark_offer",
        "rejected": "mark_rejected",
    }
    method_name = status_method_map.get(status)
    if method_name and hasattr(tracker, method_name) and callable(getattr(tracker, method_name)):
        getattr(tracker, method_name)(job_id)
    else:
        tracker.mark_applied(job_id)


async def _load_digest(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    digest_path = _resolve_digest_path(args.digest_file)
    if digest_path is not None:
        digest = dict(load_digest_file(digest_path))
        logger.info("Loaded digest from file: %s", digest_path)
        return digest, {"stage": "digest", "source": "file", "path": str(digest_path)}

    base_url = os.getenv("NEON_INGEST_URL", "").strip()
    api_key = os.getenv("APPLIER_API_KEY", "").strip()
    if not base_url or not api_key:
        raise RuntimeError(
            "Provide --digest-file (or $JOBAPPLY_DIGEST_FILE), or set "
            "NEON_INGEST_URL and APPLIER_API_KEY."
        )
    async with DigestClient(base_url, api_key) as client:
        digest = dict(await client.latest_digest())
    logger.info("Fetched latest digest via HTTP.")
    return digest, {"stage": "digest", "source": "http"}


async def _command_plan_async(args: argparse.Namespace) -> int:
    if args.min_score is not None and args.min_score < 0:
        raise ValueError("--min-score must be greater than or equal to 0.")
    if args.limit is not None and args.limit < 0:
        raise ValueError("--limit must be greater than or equal to 0.")
    if args.resume_timeout <= 0:
        raise ValueError("--resume-timeout must be greater than 0.")

    config = load_config(
        profile=args.profile,
        output_dir=args.output,
        minimum_score=args.min_score,
        limit=args.limit,
        cover_letter_enabled=False if args.no_covers else None,
    )
    logger.info(
        "Loaded jobapply config (targets=%d, min_score=%d, limit=%d, covers=%s).",
        len(config.target_titles),
        config.minimum_score,
        config.limit,
        config.cover_letter_enabled,
    )

    resume_status: ResumeStatus = await validate_resume(
        config.resume_url,
        timeout_sec=args.resume_timeout,
    )
    if resume_status.valid:
        logger.info("Resume valid (bytes=%s).", resume_status.content_length)
        print(json.dumps({"stage": "resume", "status": "valid", "bytes": resume_status.content_length}))
    else:
        logger.warning("Resume validation failed: %s", resume_status.reason)
        print(json.dumps({"stage": "resume", "status": "invalid", "reason": resume_status.reason}))

    digest, digest_event = await _load_digest(args)
    print(json.dumps(digest_event))

    tracker = ApplicationTracker(config.tracking_file)
    plan = plan_applications(digest, config, exclude_ids=tracker.known_ids())

    cover_summary: dict[str, Any] = {"enabled": config.cover_letter_enabled}
    database: Database | None = None
    if config.cover_letter_enabled and not args.no_db and config.database_url:
        try:
            database = await Database.connect(config.database_url)
        except Exception as exc:
            sanitized_exc = _sanitize_error_message(exc, max_len=DB_ERROR_MAX_LEN)
            logger.warning("Database connection failed; continuing without DB: %s", sanitized_exc)
            print(json.dumps({"stage": "database", "status": "disabled", "reason": sanitized_exc}))
            database = None

    try:
        if config.cover_letter_enabled:
            cv_text = config.profile_cv_text
            if not cv_text and database is not None:
                cv_text = await database.get_cv_text()
            config = _replace_cv_text(config, cv_text)

            has_ollama_env = bool(
                os.getenv("OLLAMA_BASE_URL", "").strip()
                or os.getenv("COLAB_API_URL", "").strip()
                or os.getenv("KAGGLE_API_URL", "").strip()
            )
            generator = make_generator(
                openrouter_api_key=config.openrouter_api_key,
                gemini_api_key=config.gemini_api_key,
                openrouter_model=config.openrouter_model,
                gemini_model=config.gemini_model,
                xai_api_key=config.xai_api_key,
                xai_model=config.xai_model,
                provider_order=config.provider_order,
                database=database,
                ollama_base_url=config.ollama_base_url if has_ollama_env else None,
                ollama_model=config.ollama_model,
                ollama_api_key=config.ollama_api_key,
            )
            if generator is not None:
                plan = await enrich_with_cover_letters(
                    plan, config, generator=generator, database=database, digest=digest
                )
                generated = sum(1 for p in plan.packets if p.cover_letter)
                cover_summary.update({
                    "generated": generated,
                    "failed": len(plan.packets) - generated,
                    "providers": list(generator.providers),
                })
            else:
                cover_summary["reason"] = "no_api_keys"
        else:
            cover_summary["reason"] = "disabled"
    finally:
        if database is not None:
            await database.close()

    written = write_plan(plan, config.output_dir, resume_status=resume_status)
    tracker.save()

    health_reasons: list[str] = []
    if not config.profile_data:
        health_reasons.append("candidate_profile_missing_or_empty")
    if not plan.packets:
        health_reasons.append("zero_scored_jobs")
    if config.cover_letter_enabled and plan.packets and not any(p.cover_letter for p in plan.packets):
        health_reasons.append("all_cover_letters_failed")
    health = {"verdict": "DEGRADED" if health_reasons else "HEALTHY", "reasons": health_reasons}
    print(
        json.dumps(
            {
                "digest_id": plan.digest_id,
                "prepared": len(plan.packets),
                "reviewed": plan.total_reviewed,
                "exclusions": plan.exclusions,
                "target_titles": list(config.target_titles),
                "resume": {
                    "url": resume_status.url,
                    "valid": resume_status.valid,
                    "reason": resume_status.reason,
                },
                "cover_letters": cover_summary,
                "submission_mode": "separate three-gate opt-in fill command; planning never submits",
                "health": health,
                "artifacts": {name: str(path) for name, path in written.items()},
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 1 if (args.strict or STRICT_MODE_DEFAULT) and health_reasons else 0


async def _command_agent_async(args: argparse.Namespace) -> int:
    app_config = load_config(
        profile=args.profile,
        output_dir=args.output,
        minimum_score=args.min_score,
        limit=args.limit,
    )
    agent_config = load_ollama_agent_config(
        base_url=args.ollama_url,
        model=args.ollama_model,
        max_jobs=args.limit,
    )
    digest, digest_event = await _load_digest(args)
    print(json.dumps(digest_event))
    tracker = ApplicationTracker(app_config.tracking_file)
    summary = await run_agent_pipeline(
        digest,
        app_config,
        agent_config,
        tracker=tracker,
        generate_cover_letters=not args.no_covers,
    )

    # Auto-sync APPLY_READY / NEEDS_REVIEW & full decision telemetry to Neon PostgreSQL
    db_url = os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip()
    if db_url.startswith(("postgresql://", "postgres://")):
        decisions_path = Path((summary.get("artifacts") or {}).get("decisions_json") or "")
        decisions: list[dict[str, Any]] = []
        if decisions_path.is_file():
            try:
                loaded = json.loads(decisions_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    decisions = loaded
                elif isinstance(loaded, dict) and isinstance(loaded.get("decisions"), list):
                    decisions = loaded["decisions"]
            except Exception as exc:
                logger.warning("Could not parse %s for DB sync: %s", decisions_path, exc)
        db = None
        try:
            db = await Database.connect(db_url)
            summary["db_sync"] = await db.save_agentic_run_and_decisions(summary, decisions)
            logger.info("Agentic DB sync completed: %s", summary["db_sync"])
        except Exception as exc:
            logger.warning("Agentic DB sync skipped: %s", _sanitize_error_message(exc, DB_ERROR_MAX_LEN))
        finally:
            if db is not None:
                await db.close()

    health_reasons: list[str] = []
    if not app_config.profile_data:
        health_reasons.append("candidate_profile_missing_or_empty")
    if summary.get("status") != "completed":
        health_reasons.append("agent_unreachable_or_run_incomplete")
    if summary.get("status") == "completed" and not int(summary.get("processed", 0) or 0):
        health_reasons.append("zero_scored_jobs")
    summary["health"] = {
        "verdict": "DEGRADED" if health_reasons else "HEALTHY",
        "reasons": health_reasons,
    }
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 1 if (args.strict or STRICT_MODE_DEFAULT) and health_reasons else 0


async def _command_mark_async(args: argparse.Namespace) -> int:
    tracker_path = load_tracker_path(args.profile)
    tracker = ApplicationTracker(tracker_path)
    _record_tracker_status(tracker, args.job_id, args.status)
    tracker.save()

    if args.status in ("forget", "skipped"):
        print(json.dumps({"job_id": args.job_id, "status": args.status, "saved": True}))
        return 0

    db_url = os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip()
    persisted = False
    if db_url and args.job_url:
        try:
            db = await Database.connect(db_url)
            try:
                persisted = await db.save_applied_job(
                    job_id=args.job_id,
                    title=args.title or "(unknown)",
                    company=args.company or "(unknown)",
                    job_url=args.job_url,
                    apply_url=None,
                    source="jobapply",
                    status=args.status,
                )
            finally:
                await db.close()
        except Exception as exc:
            sanitized_exc = _sanitize_error_message(exc, max_len=DB_ERROR_MAX_LEN)
            logger.warning("Database write failed for job_id=%s: %s", args.job_id, sanitized_exc)
            print(json.dumps({"warning": f"database write failed: {sanitized_exc}"}))

    print(
        json.dumps({
            "job_id": args.job_id,
            "status": args.status,
            "saved": True,
            "database_persisted": persisted,
        })
    )
    return 0


async def _command_fill_async(args: argparse.Namespace) -> int:
    """Run the fail-closed allowlisted ATS submitter (dry-run unless triple opted-in)."""
    from .submitter import run_submitter

    app_config = load_config(profile=args.profile)
    submit_config = load_submit_config()
    tracker = ApplicationTracker(app_config.tracking_file)
    real_opt_in = (
        submit_config.enabled
        and os.getenv("JOBAPPLY_ALLOW_SUBMIT", "").strip().casefold() == "true"
        and bool(args.submit)
        and not args.dry_run
    )

    database: Database | None = None
    if real_opt_in and app_config.database_url:
        database = await Database.connect(app_config.database_url)
    try:
        reports = await run_submitter(
            kits_dir=args.kits_dir,
            tracker=tracker,
            config=submit_config,
            database=database,
            cli_submit=args.submit,
            dry_run=args.dry_run,
            kit_file=args.kit_file,
            resume_file=args.resume_file,
            screenshots_dir=args.screenshots_dir,
            max_jobs=args.max_jobs if args.max_jobs is not None else submit_config.max_per_run,
            headless=not args.headed,
            resume_url=app_config.resume_url,
        )
    finally:
        if database is not None:
            await database.close()

    summary = {
        "stage": "submit",
        "mode": "submit" if real_opt_in else "dry_run",
        "processed": len(reports),
        "outcomes": {
            name: sum(1 for report in reports if report.outcome == name)
            for name in (
                "SUBMITTED_CONFIRMED", "SUBMITTED_UNCONFIRMED", "NEEDS_HUMAN",
                "DRY_RUN_OK", "FAILED", "SKIPPED",
            )
        },
        "reports": [report.to_dict() for report in reports],
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False), flush=True)
    strict_mode = bool(args.strict or STRICT_MODE_DEFAULT)
    degraded = any(report.outcome in {"FAILED", "NEEDS_HUMAN"} for report in reports)
    return 1 if strict_mode and degraded else 0


def _command_stats(args: argparse.Namespace) -> int:
    tracker_path = load_tracker_path(args.profile)
    tracker = ApplicationTracker(tracker_path)
    print(
        json.dumps(
            {
                "tracker_file": str(tracker_path),
                "applied": len(tracker.applied_ids()),
                "skipped": len(tracker.skipped_ids()),
            },
            ensure_ascii=False,
        )
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(line_buffering=True, write_through=True)
            except (OSError, ValueError):
                pass
    raw_args = list(argv if argv is not None else sys.argv[1:])
    if not raw_args or raw_args[0] not in KNOWN_SUBCOMMANDS:
        if not raw_args or raw_args[0] not in ("-h", "--help"):
            raw_args = ["plan", *raw_args]
    parser = _build_parser()
    args = parser.parse_args(raw_args)
    logger.debug("Executing CLI subcommand=%s.", args.command)
    try:
        if args.command == "stats":
            return _command_stats(args)
        if args.command == "mark":
            return asyncio.run(_command_mark_async(args))
        if args.command == "agent":
            return asyncio.run(_command_agent_async(args))
        if args.command == "fill":
            return asyncio.run(_command_fill_async(args))
        return asyncio.run(_command_plan_async(args))
    except Exception as exc:
        safe_message = _sanitize_error_message(exc, max_len=ERROR_MAX_LEN)
        logger.error("Command %s failed (%s): %s", args.command, type(exc).__name__, safe_message)
        print(json.dumps({"error": type(exc).__name__, "message": safe_message}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
