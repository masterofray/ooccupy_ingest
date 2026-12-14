#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.3.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-14"


"""CLI for the OOccupy job application preparation toolkit.

Flow for ``plan``
-----------------
1. Load config from env + profile.
2. Validate resume URL with a HEAD request.
3. Source the digest — either a local JSON (``--digest-file`` /
   ``$JOBAPPLY_DIGEST_FILE``, the same-job GitHub Actions flow) or the
   assistant API.
4. Plan packets (pure, no network).
5. If cover letters are enabled and a generator can be built:
   a. Connect to Neon (if ``DATABASE_URL`` is set).
   b. Enrich packets with cover letters (OpenRouter → Gemini failover).
6. Write artifacts to disk.
7. Print a JSON summary.
"""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .client import DigestClient, DigestClientError, load_digest_file
from .config import (
    ApplicationConfig,
    load_config,
    load_tracker_path,
)
from .coverletter import make_generator
from .database import Database
from .planner import enrich_with_cover_letters, plan_applications
from .resume import ResumeStatus, validate_resume
from .tracking import ApplicationTracker
from .writer import write_plan


_KNOWN_SUBCOMMANDS = ("plan", "stats", "mark")


def _build_parser() -> argparse.ArgumentParser:
    """Construct the full argparse parser with subcommands wired in."""
    parser = argparse.ArgumentParser(
        prog="python -m ooccupy_engine.jobapply",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=False)

    plan_parser = sub.add_parser("plan", help="Prepare application packets.")
    plan_parser.add_argument(
        "--output", type=Path, default=None,
        help="Directory to write CSV / Markdown / briefs into "
             "(default: $OCCUPY_ARTIFACTS_DIR/jobapply).",
    )
    plan_parser.add_argument(
        "--profile", type=Path, default=None,
        help="Path to candidate_profile.yaml (default: ./candidate_profile.yaml).",
    )
    plan_parser.add_argument(
        "--digest-file", type=Path, default=None,
        help="Path to a local digest JSON file. When set, the HTTP API is "
             "not called. Falls back to $JOBAPPLY_DIGEST_FILE if unset.",
    )
    plan_parser.add_argument("--min-score", type=int, default=None)
    plan_parser.add_argument("--limit", type=int, default=None)
    plan_parser.add_argument(
        "--no-covers", action="store_true",
        help="Skip cover letter generation even if LLM keys are set.",
    )
    plan_parser.add_argument(
        "--no-db", action="store_true",
        help="Do not connect to the database (no persisted artifacts).",
    )
    plan_parser.add_argument(
        "--resume-timeout", type=float, default=10.0,
        help="Timeout for the resume URL HEAD check.",
    )

    stats_parser = sub.add_parser("stats", help="Print tracker statistics.")
    stats_parser.add_argument("--profile", type=Path, default=None)

    mark_parser = sub.add_parser("mark", help="Record an application status.")
    mark_parser.add_argument("--job-id", required=True)
    mark_parser.add_argument(
        "--status", required=True,
        choices=("applied", "skipped", "forget", "interview", "offer", "rejected"),
    )
    mark_parser.add_argument("--profile", type=Path, default=None)
    mark_parser.add_argument("--title", default="", help="Job title (for applied_jobs).")
    mark_parser.add_argument("--company", default="", help="Company (for applied_jobs).")
    mark_parser.add_argument("--job-url", default="", help="Job URL (required for applied_jobs).")

    return parser


def _resolve_digest_path(cli_value: Path | None) -> Path | None:
    """Return the effective digest path: CLI flag wins over env var.

    Both inputs are optional. Returns ``None`` when neither is set, which
    signals "use the HTTP DigestClient".
    """
    if cli_value is not None:
        return cli_value
    env_value = os.getenv("JOBAPPLY_DIGEST_FILE", "").strip()
    if env_value:
        return Path(env_value)
    return None


async def _command_plan_async(args: argparse.Namespace) -> int:
    """Full async plan flow: validate → source digest → plan → enrich → write."""
    config = load_config(
        profile=args.profile,
        output_dir=args.output,
        minimum_score=args.min_score,
        limit=args.limit,
        cover_letter_enabled=False if args.no_covers else None,
    )

    # 1. Resume validation (fail-soft — never aborts the run).
    resume_status: ResumeStatus = await validate_resume(
        config.resume_url, timeout_sec=args.resume_timeout,
    )
    if resume_status.valid:
        print(json.dumps({"stage": "resume", "status": "valid", "bytes": resume_status.content_length}))
    else:
        print(json.dumps({"stage": "resume", "status": "invalid", "reason": resume_status.reason}))

    # 2. Source the digest — local artifact wins over HTTP API.
    digest_path = _resolve_digest_path(args.digest_file)
    digest: dict[str, Any]
    if digest_path is not None:
        try:
            digest = dict(load_digest_file(digest_path))
        except DigestClientError as exc:
            raise RuntimeError(str(exc)) from exc
        print(json.dumps({"stage": "digest", "source": "file", "path": str(digest_path)}))
    else:
        base_url = os.getenv("NEON_INGEST_URL", "").strip()
        api_key = os.getenv("APPLIER_API_KEY", "").strip()
        if not base_url or not api_key:
            raise RuntimeError(
                "Provide --digest-file (or $JOBAPPLY_DIGEST_FILE), or set "
                "NEON_INGEST_URL and APPLIER_API_KEY."
            )
        async with DigestClient(base_url, api_key) as client:
            digest = dict(await client.latest_digest())
        print(json.dumps({"stage": "digest", "source": "http"}))

    # 3. Plan (pure)
    tracker = ApplicationTracker(config.tracking_file)
    plan = plan_applications(digest, config, exclude_ids=tracker.known_ids())

    # 4. Cover letters
    cover_summary: dict[str, Any] = {"enabled": config.cover_letter_enabled}
    database: Database | None = None
    if config.cover_letter_enabled and not args.no_db and config.database_url:
        try:
            database = await Database.connect(config.database_url)
        except Exception as exc:
            print(json.dumps({"stage": "database", "status": "disabled", "reason": str(exc)[:200]}))
            database = None

    if config.cover_letter_enabled:
        # If the DB has a fresher CV text than env/profile, use it.
        cv_text = config.profile_cv_text
        if not cv_text and database is not None:
            cv_text = await database.get_cv_text()
        config = _replace_cv_text(config, cv_text)

        generator = make_generator(
            openrouter_api_key=config.openrouter_api_key,
            gemini_api_key=config.gemini_api_key,
            openrouter_model=config.openrouter_model,
            gemini_model=config.gemini_model,
            database=database,
        )
        if generator is not None:
            plan = await enrich_with_cover_letters(
                plan, config,
                generator=generator,
                database=database,
                digest=digest,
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

    if database is not None:
        await database.close()

    # 5. Write artifacts
    written = write_plan(plan, config.output_dir, resume_status=resume_status)
    tracker.save()

    print(json.dumps({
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
        "applications_submitted": 0,
        "artifacts": {name: str(path) for name, path in written.items()},
    }, ensure_ascii=False))
    return 0


def _replace_cv_text(config: ApplicationConfig, cv_text: str) -> ApplicationConfig:
    """Return a copy of ``config`` with an updated ``profile_cv_text``."""
    from dataclasses import replace
    return replace(config, profile_cv_text=cv_text)


async def _command_mark_async(args: argparse.Namespace) -> int:
    """Update the tracker and, when possible, the ``applied_jobs`` table."""
    tracker_path = load_tracker_path(args.profile)
    tracker = ApplicationTracker(tracker_path)

    if args.status == "forget":
        tracker.unmark(args.job_id)
        tracker.save()
        print(json.dumps({"job_id": args.job_id, "status": "forget", "saved": True}))
        return 0

    if args.status == "skipped":
        tracker.mark_skipped(args.job_id)
        tracker.save()
        print(json.dumps({"job_id": args.job_id, "status": "skipped", "saved": True}))
        return 0

    # Applied / interview / offer / rejected — update tracker + DB.
    tracker.mark_applied(args.job_id)
    tracker.save()

    db_url = os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip()
    persisted = False
    if db_url and args.job_url:
        try:
            db = await Database.connect(db_url)
            try:
                persisted = await db.save_applied_job(
                    job_id    = args.job_id,
                    title     = args.title or "(unknown)",
                    company   = args.company or "(unknown)",
                    job_url   = args.job_url,
                    apply_url = None,
                    source    = "jobapply",
                    status    = args.status,
                )
            finally:
                await db.close()
        except Exception as exc:
            print(json.dumps({"warning": f"database write failed: {str(exc)[:200]}"}))

    print(json.dumps({
        "job_id": args.job_id,
        "status": args.status,
        "saved": True,
        "database_persisted": persisted,
    }))
    return 0


def _command_stats(args: argparse.Namespace) -> int:
    """Print tracker statistics."""
    tracker_path = load_tracker_path(args.profile)
    tracker = ApplicationTracker(tracker_path)
    print(json.dumps({
        "tracker_file": str(tracker_path),
        "applied": len(tracker.applied_ids()),
        "skipped": len(tracker.skipped_ids()),
    }, ensure_ascii=False))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point. Implicitly inserts ``plan`` when no subcommand is given."""
    raw_args = list(argv if argv is not None else sys.argv[1:])
    if not raw_args or raw_args[0] not in _KNOWN_SUBCOMMANDS:
        if not raw_args or raw_args[0] not in ("-h", "--help"):
            raw_args = ["plan", *raw_args]

    parser = _build_parser()
    args = parser.parse_args(raw_args)

    try:
        if args.command == "stats":
            return _command_stats(args)
        if args.command == "mark":
            return asyncio.run(_command_mark_async(args))
        return asyncio.run(_command_plan_async(args))
    except Exception as exc:
        safe_message = str(exc).split("https://", 1)[0][:300]
        print(json.dumps({"error": type(exc).__name__, "message": safe_message}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())