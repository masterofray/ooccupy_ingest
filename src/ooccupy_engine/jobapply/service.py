#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.4.2"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-18"

"""FastAPI microservice wrapper around the jobapply toolkit."""

import hmac
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..configs import logger
from ..configs.jobapplyconf import (
    ApplicationConfig,
    DB_ERROR_MAX_LEN,
    DEFAULT_ARTIFACTS_SUBDIR,
    MAX_LIMIT,
    MAX_SCORE_CEIL,
    MIN_LIMIT,
    MIN_SCORE_FLOOR,
    SERVICE_TITLE,
    SERVICE_VERSION,
    load_config,
    load_tracker_path,
)
from .client import DigestClient, DigestClientError
from .coverletter import make_generator
from .database import Database
from .planner import enrich_with_cover_letters, plan_applications
from .resume import validate_resume
from .tracking import ApplicationTracker
from .writer import write_plan


class PlanRequest(BaseModel):
    min_score: int | None = Field(default=None, ge=MIN_SCORE_FLOOR, le=MAX_SCORE_CEIL)
    limit: int | None = Field(default=None, ge=MIN_LIMIT, le=MAX_LIMIT)
    no_covers: bool = False
    no_db: bool = False


class MarkRequest(BaseModel):
    job_id: str
    status: str = Field(pattern="^(applied|skipped|interview|offer|rejected|forget)$")
    job_url: str = ""
    title: str = ""
    company: str = ""


def _require_token(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> None:
    expected = os.getenv("JOBAPPLY_SERVICE_TOKEN", "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Server misconfigured: JOBAPPLY_SERVICE_TOKEN is not set.",
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    provided = authorization.removeprefix("Bearer ").strip()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    missing = [
        name for name in (
            "NEON_INGEST_URL",
            "APPLIER_API_KEY",
            "JOBAPPLY_CV_URL",
            "JOBAPPLY_SERVICE_TOKEN",
        )
        if not os.getenv(name, "").strip()
    ]
    if missing:
        logger.warning(
            "jobapply service starting with missing env vars: %s",
            ", ".join(missing),
        )
    yield


app = FastAPI(title=SERVICE_TITLE, version=SERVICE_VERSION, lifespan=_lifespan)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/stats", dependencies=[Depends(_require_token)])
async def stats() -> dict[str, Any]:
    tracker = ApplicationTracker(load_tracker_path())
    return {
        "applied": len(tracker.applied_ids()),
        "skipped": len(tracker.skipped_ids()),
    }


@app.post("/mark", dependencies=[Depends(_require_token)])
async def mark(body: MarkRequest) -> dict[str, Any]:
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
    base_url = os.getenv("NEON_INGEST_URL", "").strip()
    api_key = os.getenv("APPLIER_API_KEY", "").strip()
    if not base_url or not api_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="NEON_INGEST_URL / APPLIER_API_KEY not set.",
        )

    try:
        config = load_config(
            output_dir=Path(os.getenv("OCCUPY_ARTIFACTS_DIR", "artifacts")) / DEFAULT_ARTIFACTS_SUBDIR,
            minimum_score=body.min_score,
            limit=body.limit,
            cover_letter_enabled=False if body.no_covers else None,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Configuration error: {exc}",
        ) from exc

    resume_status = await validate_resume(config.resume_url)
    try:
        async with DigestClient(base_url, api_key) as client:
            digest = dict(await client.latest_digest())
    except DigestClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Digest fetch failed: {exc}",
        ) from exc

    tracker = ApplicationTracker(config.tracking_file)
    plan_obj = plan_applications(digest, config, exclude_ids=tracker.known_ids())

    cover_summary: dict[str, Any] = {"enabled": config.cover_letter_enabled}
    database: Database | None = None
    if config.cover_letter_enabled and not body.no_db and config.database_url:
        try:
            database = await Database.connect(config.database_url)
        except Exception as exc:
            cover_summary["database_error"] = str(exc)[:DB_ERROR_MAX_LEN]

    if config.cover_letter_enabled:
        cv_text = config.profile_cv_text
        if not cv_text and database is not None:
            cv_text = await database.get_cv_text()
        if cv_text:
            config = replace(config, profile_cv_text=cv_text)

        generator = make_generator(
            openrouter_api_key=config.openrouter_api_key,
            gemini_api_key=config.gemini_api_key,
            openrouter_model=config.openrouter_model,
            gemini_model=config.gemini_model,
            database=database,
            xai_api_key=config.xai_api_key,
            xai_model=config.xai_model,
            provider_order=config.provider_order,
            ollama_base_url=config.ollama_base_url if config.ollama_base_url else None,
            ollama_model=config.ollama_model,
            ollama_api_key=config.ollama_api_key,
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
