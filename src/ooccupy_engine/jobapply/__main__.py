#!/usr/bin/env python3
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
   b. Enrich packets with cover letters (OpenRouter -> Gemini failover).
6. Write artifacts to disk.
7. Print a JSON summary.
"""

from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.3.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-15"

import argparse
import asyncio
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses     import replace
from pathlib         import Path
from typing          import Any

from ..configs    import logger
from .client      import DigestClient, DigestClientError, load_digest_file
from .config      import ApplicationConfig, load_config, load_tracker_path
from .coverletter import make_generator
from .database    import Database
from .planner     import enrich_with_cover_letters, plan_applications
from .resume      import ResumeStatus, validate_resume
from .tracking    import ApplicationTracker
from .writer      import write_plan


_KNOWN_SUBCOMMANDS: tuple[str, ...] = ("plan", "stats", "mark", "agent")
_SENSITIVE_URI_RE                   = re.compile(r"(?:https?|postgres(?:ql)?|redis|mysql)://\S+", re.IGNORECASE)


def _sanitize_error_message(exc: Exception, max_len: int = 300) -> str:
    """Redact URIs/credentials from exception messages before printing."""
    cleaned = _SENSITIVE_URI_RE.sub("[REDACTED_URI]", str(exc)).strip()
    return cleaned[:max_len]


def _build_parser() -> argparse.ArgumentParser:
    """Construct the full argparse parser with subcommands wired in."""
    logger.debug("Building argparse parser for jobapply CLI.")
    parser              = argparse.ArgumentParser(
        prog            = "python -m ooccupy_engine.jobapply",
        description     = __doc__,
        formatter_class = argparse.RawDescriptionHelpFormatter)
    sub                 = parser.add_subparsers(
        dest            = "command",
        required        = False)

    plan_parser         = sub.add_parser("plan", help="Prepare application packets.")
    plan_parser.add_argument(
        "--output",
        type            = Path,
        default         = None,
        help            = "Directory to write CSV / Markdown / briefs into (default: $OCCUPY_ARTIFACTS_DIR/jobapply).")
    plan_parser.add_argument(
        "--profile",
        type            = Path,
        default         = None,
        help            = "Path to candidate_profile.yaml (default: ./candidate_profile.yaml).")
    plan_parser.add_argument(
        "--digest-file",
        type            = Path,
        default         = None,
        help            = (
            "Path to a local digest JSON file. When set, the HTTP API is "
            "not called. Falls back to $JOBAPPLY_DIGEST_FILE if unset."))
    plan_parser.add_argument("--min-score", type=int, default=None)
    plan_parser.add_argument("--limit", type=int, default=None)
    plan_parser.add_argument(
        "--no-covers",
        action          = "store_true",
        help            = "Skip cover letter generation even if LLM keys are set.")
    plan_parser.add_argument(
        "--no-db",
        action          = "store_true",
        help            = "Do not connect to the database (no persisted artifacts).")
    plan_parser.add_argument(
        "--resume-timeout",
        type            = float,
        default         = 10.0,
        help            = "Timeout for the resume URL HEAD check.")

    stats_parser        = sub.add_parser("stats", help="Print tracker statistics.")
    stats_parser.add_argument("--profile", type=Path, default=None)

    mark_parser         = sub.add_parser("mark", help="Record an application status.")
    mark_parser.add_argument("--job-id", required=True)
    mark_parser.add_argument(
        "--status",
        required        = True,
        choices         = ("applied",
                           "skipped",
                           "forget",
                           "interview",
                           "offer",
                           "rejected"))
    mark_parser.add_argument("--profile",
                          type    = Path,
                          default = None)
    mark_parser.add_argument("--title",
                          default = "",
                          help    = "Job title (for applied_jobs).")
    mark_parser.add_argument("--company",
                          default = "",
                          help    = "Company (for applied_jobs).")
    mark_parser.add_argument("--job-url",
                          default = "",
                          help    = "Job URL (required for applied_jobs).")

    return parser


def _resolve_digest_path(cli_value: Path | None) -> Path | None:
    """Return the effective digest path: CLI flag wins over env var.

    Both inputs are optional. Returns ``None`` when neither is set, which
    signals "use the HTTP DigestClient".
    """
    if cli_value is not None:
        logger.debug("Resolved digest path from --digest-file: %s", cli_value)
        return cli_value
    env_value = os.getenv("JOBAPPLY_DIGEST_FILE", "").strip()
    if env_value:
        logger.debug("Resolved digest path from JOBAPPLY_DIGEST_FILE: %s", env_value)
        return Path(env_value)
    logger.debug("No digest file path found; HTTP DigestClient will be used.")
    return None


def _replace_cv_text(config: ApplicationConfig, cv_text: str) -> ApplicationConfig:
    """Return a copy of ``config`` with an updated ``profile_cv_text``."""
    logger.debug("Updating config profile_cv_text (length=%d).", len(cv_text or ""))
    return replace(config, profile_cv_text=cv_text)


def _record_tracker_status(tracker: ApplicationTracker, job_id: str, status: str) -> None:
    """Apply status transition on tracker with graceful fallback for newer statuses."""
    if status == "forget":
        logger.info("Removing job_id=%s from tracker (status=forget).", job_id)
        tracker.unmark(job_id)
        return
    if status == "skipped":
        logger.info("Marking job_id=%s as skipped in tracker.", job_id)
        tracker.mark_skipped(job_id)
        return

    status_method_map: dict[str, str] = {
        "interview" : "mark_interview",
        "offer"     : "mark_offer",
        "rejected"  : "mark_rejected",
    }
    method_name = status_method_map.get(status)
    if method_name and hasattr(tracker, method_name) and callable(getattr(tracker, method_name)):
        logger.info("Recording job_id=%s with status=%s via %s.", job_id, status, method_name)
        getattr(tracker, method_name)(job_id)
    else:
        logger.debug("Recording job_id=%s with status=%s via mark_applied.", job_id, status)
        tracker.mark_applied(job_id)


async def _command_plan_async(args: argparse.Namespace) -> int:
    """Full async plan flow: validate -> source digest -> plan -> enrich -> write."""
    if args.min_score is not None and args.min_score < 0:
        logger.error("Invalid --min-score=%s; must be >= 0.", args.min_score)
        raise ValueError("--min-score must be greater than or equal to 0.")
    if args.limit is not None and args.limit < 0:
        logger.error("Invalid --limit=%s; must be >= 0.", args.limit)
        raise ValueError("--limit must be greater than or equal to 0.")
    if args.resume_timeout <= 0:
        logger.error("Invalid --resume-timeout=%s; must be > 0.", args.resume_timeout)
        raise ValueError("--resume-timeout must be greater than 0.")

    logger.info(
        "Running plan command (profile=%s, output=%s, min_score=%s, limit=%s, no_covers=%s, no_db=%s).",
        args.profile,
        args.output,
        args.min_score,
        args.limit,
        args.no_covers,
        args.no_db)
    config = load_config(
        profile              = args.profile,
        output_dir           = args.output,
        minimum_score        = args.min_score,
        limit                = args.limit,
        cover_letter_enabled = False if args.no_covers else None)

    # 1. Resume validation (fail-soft — never aborts the run).
    logger.debug("Validating resume URL: %s", config.resume_url)
    resume_status: ResumeStatus = await validate_resume(
        config.resume_url,
        timeout_sec                 = args.resume_timeout)
    if resume_status.valid:
        logger.info("Resume valid (bytes=%s).", resume_status.content_length)
        print(
            json.dumps({
                "stage"  : "resume",
                "status" : "valid",
                "bytes"  : resume_status.content_length,
            }))
    else:
        logger.warning("Resume validation failed: %s", resume_status.reason)
        print(
            json.dumps({
                "stage"  : "resume",
                "status" : "invalid",
                "reason" : resume_status.reason,
            }))

    # 2. Source the digest — local artifact wins over HTTP API.
    digest_path = _resolve_digest_path(args.digest_file)
    digest: dict[str, Any]
    if digest_path is not None:
        try:
            digest = dict(load_digest_file(digest_path))
        except DigestClientError as exc:
            logger.error("Failed reading digest file %s: %s", digest_path, _sanitize_error_message(exc))
            raise RuntimeError(str(exc)) from exc
        logger.info("Loaded digest from file: %s", digest_path)
        print(
            json.dumps({
                "stage"  : "digest",
                "source" : "file",
                "path"   : str(digest_path),
            }))
    else:
        base_url = os.getenv("NEON_INGEST_URL", "").strip()
        api_key  = os.getenv("APPLIER_API_KEY", "").strip()
        if not base_url or not api_key:
            logger.error("Missing NEON_INGEST_URL or APPLIER_API_KEY and no digest file provided.")
            raise RuntimeError(
                "Provide --digest-file (or $JOBAPPLY_DIGEST_FILE), or set "
                "NEON_INGEST_URL and APPLIER_API_KEY.")
        logger.debug("Fetching latest digest from HTTP endpoint.")
        async with DigestClient(base_url, api_key) as client:
            digest = dict(await client.latest_digest())
        logger.info("Fetched latest digest via HTTP.")
        print(
            json.dumps({
                "stage"  : "digest",
                "source" : "http",
            }))

    # 3. Plan (pure).
    logger.debug("Loading application tracker from %s.", config.tracking_file)
    tracker = ApplicationTracker(config.tracking_file)
    plan    = plan_applications(digest, config,
              exclude_ids = tracker.known_ids())
    logger.info(
        "Planned %d packet(s) out of %d reviewed (digest_id=%s).",
        len(plan.packets),
        plan.total_reviewed,
        plan.digest_id)

    # 4. Cover letters.
    cover_summary: dict[str, Any] = {"enabled": config.cover_letter_enabled}
    database: Database | None     = None
    if config.cover_letter_enabled and not args.no_db and config.database_url:
        try:
            logger.debug("Connecting to database for cover letter enrichment.")
            database = await Database.connect(config.database_url)
            logger.info("Connected to database.")
        except Exception as exc:
            sanitized_exc = _sanitize_error_message(exc, max_len=200)
            logger.warning("Database connection failed; continuing without DB: %s", sanitized_exc)
            print(
                json.dumps({
                    "stage"  : "database",
                    "status" : "disabled",
                    "reason" : sanitized_exc,
                }))
            database = None

    try:
        if config.cover_letter_enabled:
            # If the DB has a fresher CV text than env/profile, use it.
            cv_text     = config.profile_cv_text
            if not cv_text and database is not None:
                logger.debug("Fetching CV text from database.")
                cv_text = await database.get_cv_text()
            config      = _replace_cv_text(config, cv_text)

            generator   = make_generator(
                openrouter_api_key = config.openrouter_api_key,
                gemini_api_key     = config.gemini_api_key,
                openrouter_model   = config.openrouter_model,
                gemini_model       = config.gemini_model,
                database           = database)
            if generator is not None:
                logger.info("Generating cover letters for %d packet(s).", len(plan.packets))
                plan    = await enrich_with_cover_letters(
                    plan,
                    config,
                    generator = generator,
                    database  = database,
                    digest    = digest)
                generated = sum(1 for p in plan.packets if p.cover_letter)
                failed    = len(plan.packets) - generated
                if failed > 0:
                    logger.warning("Cover letters partially generated: generated=%d, failed=%d.", generated, failed)
                else:
                    logger.info("Generated all %d cover letter(s).", generated)
                cover_summary.update({
                    "generated" : generated,
                    "failed"    : failed,
                    "providers" : list(generator.providers),
                })
            else:
                logger.warning("Cover letters enabled, but generator is None (no_api_keys).")
                cover_summary["reason"] = "no_api_keys"
        else:
            logger.debug("Cover letters disabled for this run.")
            cover_summary["reason"] = "disabled"
    finally:
        if database is not None:
            logger.debug("Closing database connection.")
            await database.close()

    # 5. Write artifacts.
    logger.debug("Writing plan artifacts to %s.", config.output_dir)
    written = write_plan(plan, config.output_dir, resume_status=resume_status)
    tracker.save()
    logger.info("Wrote %d artifact(s) and saved tracker.", len(written))

    print(
        json.dumps(
            {
                "digest_id"     : plan.digest_id,
                "prepared"      : len(plan.packets),
                "reviewed"      : plan.total_reviewed,
                "exclusions"    : plan.exclusions,
                "target_titles" : list(config.target_titles),
                "resume"        : {
                    "url"       : resume_status.url,
                    "valid"     : resume_status.valid,
                    "reason"    : resume_status.reason,
                },
                "cover_letters"          : cover_summary,
                "applications_submitted" : 0,
                "artifacts"              : {name: str(path) for name, path in written.items()},
            },
            ensure_ascii = False))
    return 0


async def _command_mark_async(args: argparse.Namespace) -> int:
    """Update the tracker and, when possible, the ``applied_jobs`` table."""
    logger.debug("Marking job_id=%s as status=%s (profile=%s).", args.job_id, args.status, args.profile)
    tracker_path = load_tracker_path(args.profile)
    tracker      = ApplicationTracker(tracker_path)

    _record_tracker_status(tracker, args.job_id, args.status)
    tracker.save()

    if args.status in ("forget", "skipped"):
        logger.info("Tracker updated for job_id=%s (status=%s).", args.job_id, args.status)
        print(
            json.dumps({
                "job_id" : args.job_id,
                "status" : args.status,
                "saved"  : True,
            }))
        return 0

    # Applied / interview / offer / rejected — persist to DB when available.
    db_url    = os.getenv("DATABASE_URL", "").strip() or \
                os.getenv("NEON_DATABASE_URL", "").strip()
    persisted = False
    if db_url and args.job_url:
        try:
            logger.debug("Connecting to database to save status=%s for job_id=%s.", args.status, args.job_id)
            db = await Database.connect(db_url)
            try:
                persisted = await db.save_applied_job(
                    job_id    = args.job_id,
                    title     = args.title or "(unknown)",
                    company   = args.company or "(unknown)",
                    job_url   = args.job_url,
                    apply_url = None,
                    source    = "jobapply",
                    status    = args.status)
                logger.info("Database save completed for job_id=%s (persisted=%s).", args.job_id, persisted)
            finally:
                await db.close()
        except Exception as exc:
            sanitized_exc = _sanitize_error_message(exc, max_len=200)
            logger.warning("Database write failed for job_id=%s: %s", args.job_id, sanitized_exc)
            print(
                json.dumps({
                    "warning" : f"database write failed: {sanitized_exc}",
                }))
    elif not args.job_url:
        logger.warning("Skipping database persistence for job_id=%s because --job-url is empty.", args.job_id)

    print(
        json.dumps({
            "job_id"             : args.job_id,
            "status"             : args.status,
            "saved"              : True,
            "database_persisted" : persisted,
        }))
    return 0


def _command_stats(args: argparse.Namespace) -> int:
    """Print tracker statistics."""
    logger.debug("Fetching tracker stats (profile=%s).", args.profile)
    tracker_path = load_tracker_path(args.profile)
    tracker      = ApplicationTracker(tracker_path)
    applied_cnt  = len(tracker.applied_ids())
    skipped_cnt  = len(tracker.skipped_ids())
    logger.info("Tracker stats: applied=%d, skipped=%d.", applied_cnt, skipped_cnt)
    print(
        json.dumps(
            {
                "tracker_file" : str(tracker_path),
                "applied"      : applied_cnt,
                "skipped"      : skipped_cnt,
            },
            ensure_ascii = False))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point. Implicitly inserts ``plan`` when no subcommand is given."""
    raw_args = list(argv if argv is not None else sys.argv[1:])
    if not raw_args or raw_args[0] not in _KNOWN_SUBCOMMANDS:
        if not raw_args or raw_args[0] not in ("-h", "--help"):
            raw_args = ["plan", *raw_args]
    parser = _build_parser()
    args   = parser.parse_args(raw_args)
    logger.debug("Executing CLI subcommand=%s.", args.command)
    try:
        if args.command == "stats":
            return _command_stats(args)
        if args.command == "mark":
            return asyncio.run(_command_mark_async(args))
        return asyncio.run(_command_plan_async(args))
    except Exception as exc:
        safe_message = _sanitize_error_message(exc, max_len=300)
        logger.error("Command %s failed (%s): %s", args.command, type(exc).__name__, safe_message)
        print(
            json.dumps({
                "error"   : type(exc).__name__,
                "message" : safe_message,
            }))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())