"""FastAPI microservice wrapper around the jobapply toolkit.

Endpoints
---------
* ``GET  /healthz``           — liveness probe.
* ``GET  /stats``             — tracker counts.
* ``POST /plan``              — run a full planning pass (fetch digest,
                                plan, generate cover letters, write files,
                                persist to DB). Returns a summary JSON.
* ``POST /mark``              — record an application status.

Auth
----
Every endpoint except ``/healthz`` requires ``Authorization: Bearer
$JOBAPPLY_SERVICE_TOKEN``. The token is compared with
:func:`hmac.compare_digest` to avoid timing leaks.

Why synchronous?
----------------
A full ``/plan`` request takes 30-90 seconds (digest fetch + ~10-30
LLM calls). FastAPI workers handle this fine for a low-volume daily
job. If you need sub-second latency, put this behind a task queue
(Celery, Cloud Tasks, etc.) — the underlying async code already
supports that with no changes.

Run locally::

    uvicorn ooccupy_engine.jobapply.service:app --host 0.0.0.0 --port 8080

Run in Docker::

    docker build -t ooccupy-jobapply .
    docker run -p 8080:8080 --env-file .env ooccupy-jobapply
"""
from __future__ import annotations

import hmac
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..configs import logger
from .client import DigestClient, DigestClientError
from .config import DEFAULT_GEMINI_MODEL, ApplicationConfig, load_config, load_tracker_path
from .coverletter import make_generator
from .database import Database
from .planner import enrich_with_cover_letters, plan_applications
from .resume import validate_resume
from .tracking import ApplicationTracker
from .writer import write_plan


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------
class PlanRequest(BaseModel):
    """Body for ``POST /plan``. Every field is optional; defaults come from env."""

    min_score: int | None = Field(default=None, ge=0, le=100)
    limit: int | None = Field(default=None, ge=1, le=200)
    no_covers: bool = False
    no_db: bool = False


class MarkRequest(BaseModel):
    """Body for ``POST /mark``."""

    job_id: str
    status: str = Field(pattern="^(applied|skipped|interview|offer|rejected|forget)$")
    job_url: str = ""
    title: str = ""
    company: str = ""


# ---------------------------------------------------------------------------
# Auth dependency
# ---------------------------------------------------------------------------
def _require_token(authorization: str | None = None) -> None:
    """Verify the bearer token against ``JOBAPPLY_SERVICE_TOKEN``.

    Raises ``HTTPException(401)`` when the token is missing or wrong.
    """
    from fastapi import Header  # local import keeps module import fast

    expected = os.getenv("JOBAPPLY_SERVICE_TOKEN", "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Server misconfigured: JOBAPPLY_SERVICE_TOKEN is not set.",
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token.")
    provided = authorization.removeprefix("Bearer ").strip()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token.")


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------
@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Validate environment on startup; log warnings, do not fail hard."""
    missing = [
        name for name in ("NEON_INGEST_URL", "APPLIER_API_KEY", "JOBAPPLY_CV_URL", "JOBAPPLY_SERVICE_TOKEN")
        if not os.getenv(name, "").strip()
    ]
    if missing:
        logger.warning("jobapply service starting with missing env vars: %s", ", ".join(missing))
    yield


app = FastAPI(title="OOccupy JobApply", version="1.4.0", lifespan=_lifespan)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness probe. Returns 200 as long as the process is up."""
    return {"status": "ok"}


@app.get("/stats", dependencies=[Depends(_require_token)])
async def stats() -> dict[str, Any]:
    """Return tracker statistics."""
    tracker = ApplicationTracker(load_tracker_path())
    return {
        "applied": len(tracker.applied_ids()),
        "skipped": len(tracker.skipped_ids()),
    }


@app.post("/mark", dependencies=[Depends(_require_token)])
async def mark(body: MarkRequest) -> dict[str, Any]:
    """Record an application status, updating both the tracker and the DB."""
    tracker = ApplicationTracker(load_tracker_path())

    if body.status == "forget":
        tracker.unmark(body.job_id)
        tracker.save()
        return {"job_id": body.job_id, "status": "forget", "saved": True}

    if body.status == "skipped":
        tracker.mark_skipped(body.job_id)
        tracker.save()
        return {"job_id": body.job_id, "status": "skipped", "saved": True}

    tracker.mark_applied(body.job_id)
    tracker.save()

    persisted = False
    db_url = os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip()
    if db_url and body.job_url:
        try:
            db = await Database.connect(db_url)
            try:
                persisted = await db.save_applied_job(
                    job_id=body.job_id,
                    title=body.title or "(unknown)",
                    company=body.company or "(unknown)",
                    job_url=body.job_url,
                    apply_url=None,
                    source="jobapply-service",
                    status=body.status,
                )
            finally:
                await db.close()
        except Exception as exc:  # pragma: no cover
            logger.warning("DB write failed in /mark: %s", exc)

    return {
        "job_id": body.job_id,
        "status": body.status,
        "saved": True,
        "database_persisted": persisted,
    }


@app.post("/plan", dependencies=[Depends(_require_token)])
async def plan(body: PlanRequest) -> JSONResponse:
    """Run a full planning pass. See the module docstring for what this does."""
    base_url = os.getenv("NEON_INGEST_URL", "").strip()
    api_key = os.getenv("APPLIER_API_KEY", "").strip()
    if not base_url or not api_key:
        raise HTTPException(status_code=500, detail="NEON_INGEST_URL / APPLIER_API_KEY not set.")

    config = load_config(
        output_dir=Path(os.getenv("OCCUPY_ARTIFACTS_DIR", "artifacts")) / "jobapply",
        minimum_score=body.min_score,
        limit=body.limit,
        cover_letter_enabled=False if body.no_covers else None,
    )

    resume_status = await validate_resume(config.resume_url)

    try:
        async with DigestClient(base_url, api_key) as client:
            digest = dict(await client.latest_digest())
    except DigestClientError as exc:
        raise HTTPException(status_code=502, detail=f"Digest fetch failed: {exc}") from exc

    tracker = ApplicationTracker(config.tracking_file)
    plan_obj = plan_applications(digest, config, exclude_ids=tracker.known_ids())

    cover_summary: dict[str, Any] = {"enabled": config.cover_letter_enabled}
    database: Database | None = None
    if config.cover_letter_enabled and not body.no_db and config.database_url:
        try:
            database = await Database.connect(config.database_url)
        except Exception as exc:
            cover_summary["database_error"] = str(exc)[:200]

    if config.cover_letter_enabled:
        cv_text = config.profile_cv_text
        if not cv_text and database is not None:
            cv_text = await database.get_cv_text()
        if cv_text:
            config = _replace_cv_text(config, cv_text)

        generator = make_generator(
                    openrouter_api_key = config.openrouter_api_key,
                    gemini_api_key     = config.gemini_api_key,
                    openrouter_model   = config.openrouter_model,
                    gemini_model       = config.gemini_model,
                    database           = database,
                    )
        if generator is not None:
            plan_obj = await enrich_with_cover_letters(
                plan_obj, config,
                generator=generator,
                database=database,
                digest=digest,
            )
            generated = sum(1 for p in plan_obj.packets if p.cover_letter)
            cover_summary.update({
                "generated": generated,
                "failed": len(plan_obj.packets) - generated,
                "providers": list(generator.providers),
            })
        else:
            cover_summary["reason"] = "no_api_keys"

    if database is not None:
        await database.close()

    written = write_plan(plan_obj, config.output_dir, resume_status=resume_status)
    tracker.save()

    return JSONResponse({
        "digest_id": plan_obj.digest_id,
        "prepared": len(plan_obj.packets),
        "reviewed": plan_obj.total_reviewed,
        "exclusions": plan_obj.exclusions,
        "target_titles": list(config.target_titles),
        "resume": {
            "url": resume_status.url,
            "valid": resume_status.valid,
            "reason": resume_status.reason,
        },
        "cover_letters": cover_summary,
        "artifacts": {k: str(v) for k, v in written.items()},
    })


def _replace_cv_text(config: ApplicationConfig, cv_text: str) -> ApplicationConfig:
    """Return a copy of ``config`` with an updated ``profile_cv_text``."""
    from dataclasses import replace
    return replace(config, profile_cv_text=cv_text)