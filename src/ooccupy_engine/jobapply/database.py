#!/usr/bin/env python3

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

"""Neon PostgreSQL persistence for cover letters, AI telemetry, and applications."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ..configs import logger
from ..configs.jobapplyconf import (
    CIRCUIT_FAILURE_THRESHOLD,
    CIRCUIT_OPEN_SECONDS,
    DB_COMMAND_TIMEOUT_SEC,
    DB_MAX_SIZE,
    DB_MIN_SIZE,
    validate_database_url,
)

try:  # pragma: no cover
    import asyncpg  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    asyncpg = None  # type: ignore[assignment]


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safe_db_error(exc: Exception, max_len: int = 180) -> str:
    """Avoid leaking credential-bearing DSNs from driver exceptions."""
    import re

    text = re.sub(
        r"(?i)(postgres(?:ql)?://)[^@/\s]+@",
        r"\1[REDACTED]@",
        str(exc),
    )
    text = re.sub(r"(?i)(password|token|api[_-]?key)=([^&\s]+)", r"\1=[REDACTED]", text)
    return text[:max_len]


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    provider: str
    consecutive_failures: int
    circuit_open_until: datetime | None
    average_latency_ms: int | None

    def is_open(self, now: datetime | None = None) -> bool:
        reference = now or datetime.now(UTC)
        if self.circuit_open_until is None:
            return False
        return self.circuit_open_until > reference


class Database:
    def __init__(self, pool: "asyncpg.Pool") -> None:  # type: ignore[name-defined]
        self._pool = pool

    @classmethod
    async def connect(cls, url: str) -> Database:
        if asyncpg is None:
            raise RuntimeError("asyncpg is not installed; cannot connect to the database.")
        validated_url = validate_database_url(url)
        if not validated_url:
            raise ValueError("Database URL is required")

        pool_kwargs: dict[str, Any] = {
            "dsn": validated_url,
            "min_size": DB_MIN_SIZE,
            "max_size": DB_MAX_SIZE,
            "command_timeout": DB_COMMAND_TIMEOUT_SEC,
        }
        if "-pooler" in validated_url:
            pool_kwargs["statement_cache_size"] = 0
            logger.info("Detected Neon pooler; statement cache disabled.")

        pool = await asyncpg.create_pool(**pool_kwargs)
        logger.info("Connected to jobapply database.")
        return cls(pool)

    async def close(self) -> None:
        try:
            await self._pool.close()
        except Exception as exc:  # pragma: no cover
            logger.warning("Error closing database pool: %s", exc)

    async def get_cv_text(self) -> str:
        try:
            row = await self._pool.fetchrow("SELECT cv_text FROM candidate_profile WHERE id = 1")
        except Exception as exc:
            logger.warning("Could not read candidate_profile.cv_text: %s", exc)
            return ""
        if not row:
            return ""
        value = row["cv_text"]
        return value if isinstance(value, str) else ""

    async def get_cover_letter(self, job_url: str) -> str | None:
        try:
            row = await self._pool.fetchrow(
                """
                SELECT content
                FROM tailored_documents
                WHERE job_url = $1 AND kind = 'cover_letter'
                ORDER BY version DESC
                LIMIT 1
                """,
                job_url,
            )
        except Exception as exc:
            logger.warning("Could not read tailored_documents for %r: %s", job_url, exc)
            return None
        return row["content"] if row else None

    async def save_cover_letter(
        self,
        *,
        job_id: str,
        job_url: str,
        job_title: str,
        company: str,
        content: str,
        provider: str,
        model: str,
    ) -> bool:
        try:
            await self._pool.execute(
                """
                INSERT INTO tailored_documents
                  (job_id, job_url, job_title, company, kind, format,
                   content, content_hash, version, source, provider, model)
                VALUES
                  ($1, $2, $3, $4, 'cover_letter', 'text',
                   $5, $6,
                   COALESCE(
                     (SELECT MAX(version) + 1 FROM tailored_documents
                      WHERE job_url = $2 AND kind = 'cover_letter'), 1),
                   'jobapply', $7, $8)
                """,
                job_id or None,
                job_url,
                job_title,
                company,
                content,
                _content_hash(content),
                provider,
                model,
            )
            return True
        except Exception as exc:
            logger.warning("Could not persist cover letter for %r: %s", job_url, exc)
            return False

    async def log_ai_event(
        self,
        *,
        purpose: str,
        provider: str,
        model: str,
        outcome: str,
        latency_ms: int,
        input_chars: int,
        output_chars: int,
        error_code: str = "",
    ) -> None:
        try:
            await self._pool.execute(
                """
                INSERT INTO ai_provider_events
                  (purpose, provider, model, outcome, latency_ms,
                   input_chars, output_chars, error_code)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                purpose, provider, model, outcome, latency_ms,
                input_chars, output_chars, error_code or None,
            )
        except Exception as exc:
            logger.warning("Could not log ai_provider_event (%s/%s): %s", provider, outcome, exc)

    async def get_provider_health(self, provider: str) -> ProviderHealth | None:
        try:
            row = await self._pool.fetchrow(
                """
                SELECT provider, consecutive_failures, circuit_open_until, average_latency_ms
                FROM ai_provider_health
                WHERE provider = $1
                """,
                provider,
            )
        except Exception as exc:
            logger.warning("Could not read ai_provider_health for %r: %s", provider, exc)
            return None
        if not row:
            return None
        return ProviderHealth(
            provider=row["provider"],
            consecutive_failures=row["consecutive_failures"],
            circuit_open_until=row["circuit_open_until"],
            average_latency_ms=row["average_latency_ms"],
        )

    async def record_provider_success(self, provider: str, latency_ms: int) -> None:
        try:
            await self._pool.execute(
                """
                INSERT INTO ai_provider_health
                  (provider, consecutive_failures, circuit_open_until,
                   last_success_at, average_latency_ms)
                VALUES ($1, 0, NULL, NOW(), $2)
                ON CONFLICT (provider) DO UPDATE SET
                  consecutive_failures = 0,
                  circuit_open_until   = NULL,
                  last_success_at      = NOW(),
                  average_latency_ms   = COALESCE(
                    (ai_provider_health.average_latency_ms * 4 + EXCLUDED.average_latency_ms) / 5,
                    EXCLUDED.average_latency_ms),
                  updated_at           = NOW()
                """,
                provider, latency_ms,
            )
        except Exception as exc:
            logger.warning("Could not record provider success for %r: %s", provider, exc)

    async def record_provider_failure(self, provider: str, error_code: str) -> None:
        try:
            await self._pool.execute(
                """
                INSERT INTO ai_provider_health
                  (provider, consecutive_failures, last_failure_at, last_error_code)
                VALUES ($1, 1, NOW(), $2)
                ON CONFLICT (provider) DO UPDATE SET
                  consecutive_failures = ai_provider_health.consecutive_failures + 1,
                  last_failure_at      = NOW(),
                  last_error_code      = EXCLUDED.last_error_code,
                  circuit_open_until   = CASE
                    WHEN ai_provider_health.consecutive_failures + 1 >= $3
                    THEN NOW() + make_interval(secs => $4::INTEGER)
                    ELSE ai_provider_health.circuit_open_until
                  END,
                  updated_at           = NOW()
                """,
                provider, error_code,
                CIRCUIT_FAILURE_THRESHOLD, CIRCUIT_OPEN_SECONDS,
            )
        except Exception as exc:
            logger.warning("Could not record provider failure for %r: %s", provider, exc)

    async def has_application_attempt(self, *, job_id: str = "", job_url: str) -> bool:
        """Check both the attempt ledger and confirmed application archive."""
        if not job_url.strip():
            return False
        try:
            row = await self._pool.fetchrow(
                """
                SELECT EXISTS (
                    SELECT 1 FROM application_attempts WHERE job_url = $1
                    UNION ALL
                    SELECT 1 FROM applied_jobs
                    WHERE job_url = $1 OR ($2 <> '' AND job_id = $2)
                ) AS already_recorded
                """,
                job_url,
                job_id,
            )
            return bool(row and row["already_recorded"])
        except Exception as exc:
            logger.warning("Could not check application idempotency ledger: %s", _safe_db_error(exc))
            raise

    async def count_application_attempts_since(self, since: datetime) -> int:
        """Count persisted submission intents since a UTC cutoff."""
        try:
            row = await self._pool.fetchrow(
                """
                SELECT COUNT(*) AS attempt_count
                FROM application_attempts
                WHERE created_at >= $1
                  AND status IN ('SUBMISSION_INTENT', 'SUBMITTED_CONFIRMED', 'SUBMITTED_UNCONFIRMED')
                """,
                since,
            )
            return int(row["attempt_count"] if row else 0)
        except Exception as exc:
            logger.warning("Could not count daily application attempts: %s", _safe_db_error(exc))
            raise

    async def record_application_attempt(
        self,
        *,
        job_id: str,
        job_url: str,
        title: str,
        company: str,
        ats: str,
        status: str,
        reason: str = "",
        confidence: float = 0.0,
        metadata: dict[str, Any] | None = None,
        create_only: bool = False,
    ) -> bool:
        """Persist attempt intent / outcome separately from confirmed applied jobs."""
        allowed_statuses = {
            "SUBMISSION_INTENT", "SUBMITTED_CONFIRMED", "SUBMITTED_UNCONFIRMED",
            "NEEDS_HUMAN", "DRY_RUN_OK", "FAILED", "SKIPPED",
        }
        if status not in allowed_statuses:
            raise ValueError(f"Unsupported application attempt status: {status}")
        if not job_url.strip():
            return False
        try:
            if create_only:
                row = await self._pool.fetchrow(
                    """
                    INSERT INTO application_attempts
                      (job_id, job_url, title, company, ats, status, reason, confidence, metadata)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::JSONB)
                    ON CONFLICT (job_url) DO NOTHING
                    RETURNING attempt_id
                    """,
                    job_id or None, job_url, title, company, ats, status,
                    reason[:500], confidence, json.dumps(metadata or {}),
                )
                return bool(row)
            row = await self._pool.fetchrow(
                """
                INSERT INTO application_attempts
                  (job_id, job_url, title, company, ats, status, reason, confidence, metadata)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::JSONB)
                ON CONFLICT (job_url) DO UPDATE SET
                  status = EXCLUDED.status,
                  reason = EXCLUDED.reason,
                  confidence = EXCLUDED.confidence,
                  metadata = application_attempts.metadata || EXCLUDED.metadata,
                  updated_at = NOW()
                RETURNING attempt_id
                """,
                job_id or None, job_url, title, company, ats, status,
                reason[:500], confidence, json.dumps(metadata or {}),
            )
            return bool(row)
        except Exception as exc:
            logger.warning("Could not persist application attempt status=%s: %s", status, _safe_db_error(exc))
            return False

    async def save_applied_job(
        self,
        *,
        job_id: str,
        title: str,
        company: str,
        job_url: str,
        apply_url: str | None,
        source: str,
        status: str,
        job_snapshot: dict[str, Any] | None = None,
    ) -> bool:
        try:
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        """
                        INSERT INTO applied_jobs
                          (job_id, title, company, job_url, apply_url,
                           status, source, job_snapshot, applied_at, updated_at)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8::JSONB, NOW(), NOW())
                        ON CONFLICT (job_url) DO UPDATE SET
                          status       = EXCLUDED.status,
                          apply_url    = COALESCE(EXCLUDED.apply_url, applied_jobs.apply_url),
                          job_snapshot = CASE
                            WHEN EXCLUDED.job_snapshot <> '{}'::JSONB
                            THEN EXCLUDED.job_snapshot
                            ELSE applied_jobs.job_snapshot END,
                          updated_at   = NOW()
                        RETURNING id
                        """,
                        job_id or None, title, company, job_url, apply_url,
                        status, source or None,
                        json.dumps(job_snapshot or {}),
                    )
                    applied_id = row["id"] if row else None
                    await conn.execute(
                        """
                        INSERT INTO application_events
                          (job_id, applied_job_id, to_status, metadata)
                        VALUES ($1, $2, $3, $4::JSONB)
                        """,
                        job_id or None, applied_id, status,
                        json.dumps({"source": "jobapply", "written_at": datetime.now(UTC).isoformat()}),
                    )
            return True
        except Exception as exc:
            logger.warning("Could not persist applied_job for %r: %s", job_url, exc)
            return False

    async def upsert_saved_job(
        self,
        *,
        job_id: str,
        title: str,
        company: str,
        job_url: str,
        apply_url: str | None = None,
        source: str | None = None,
        notes: str | None = None,
        job_snapshot: dict[str, Any] | None = None,
    ) -> bool:
        """Upsert an APPLY_READY or NEEDS_REVIEW candidate into saved_jobs for dashboard review."""
        if not job_url or not job_url.strip():
            return False
        effective_id = (job_id or hashlib.sha256(job_url.encode("utf-8")).hexdigest()[:32])[:32]
        try:
            await self._pool.execute(
                """
                INSERT INTO saved_jobs
                  (job_id, title, company, job_url, apply_url, source, notes, job_snapshot, saved_at, updated_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8::JSONB, NOW(), NOW())
                ON CONFLICT (job_url) DO UPDATE SET
                  title        = EXCLUDED.title,
                  company      = EXCLUDED.company,
                  apply_url    = COALESCE(EXCLUDED.apply_url, saved_jobs.apply_url),
                  source       = COALESCE(EXCLUDED.source, saved_jobs.source),
                  notes        = COALESCE(EXCLUDED.notes, saved_jobs.notes),
                  job_snapshot = CASE
                    WHEN EXCLUDED.job_snapshot <> '{}'::JSONB
                    THEN EXCLUDED.job_snapshot
                    ELSE saved_jobs.job_snapshot END,
                  updated_at   = NOW()
                """,
                effective_id,
                title or "Untitled role",
                company or "Unknown company",
                job_url.strip(),
                apply_url,
                source or None,
                notes,
                json.dumps(job_snapshot or {}),
            )
            return True
        except Exception as exc:
            logger.warning("Could not upsert saved_job for %r: %s", job_url, exc)
            return False

    async def save_agentic_run_and_decisions(
        self,
        summary: dict[str, Any],
        decisions: list[dict[str, Any]],
    ) -> dict[str, int]:
        """Persist full agentic run summary, decisions, saved_jobs, and cover letters."""
        stats = {"run_saved": 0, "decisions_saved": 0, "saved_jobs_upserted": 0, "cover_letters_saved": 0}
        run_id = None
        try:
            row = await self._pool.fetchrow(
                """
                INSERT INTO agentic_runs
                  (status, active_endpoint, active_model, reviewed_count,
                   apply_ready_count, needs_review_count, skip_count, failed_count, metadata)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::JSONB)
                RETURNING run_id
                """,
                str(summary.get("status") or "completed"),
                summary.get("active_endpoint") or None,
                summary.get("active_model") or None,
                int(summary.get("reviewed") or len(decisions)),
                int(summary.get("apply_ready") or 0),
                int(summary.get("needs_review") or 0),
                int(summary.get("skip") or 0),
                int(summary.get("failed_jobs") or 0),
                json.dumps({"artifacts": summary.get("artifacts") or {}}),
            )
            run_id = row["run_id"] if row else None
            stats["run_saved"] = 1 if run_id else 0
        except Exception as exc:
            logger.warning("Could not insert agentic_runs (run migration 007 first?): %s", exc)

        for d in decisions:
            job_url = str(d.get("job_url") or "").strip()
            if not job_url:
                continue
            decision_label = str(d.get("decision") or "SKIP").upper()
            if decision_label not in ("APPLY_READY", "NEEDS_REVIEW", "SKIP"):
                decision_label = "NEEDS_REVIEW"
            fit_score = max(0, min(100, int(d.get("fit_score") or 0)))
            confidence = max(0.0, min(1.0, float(d.get("confidence") or 0.0)))
            title = str(d.get("title") or "Untitled role")
            company = str(d.get("company") or "Unknown company")
            job_id = str(d.get("job_id") or "")
            apply_url = d.get("application_url") or d.get("apply_url") or job_url
            source = str(d.get("source") or "unknown")
            model = str(summary.get("active_model") or d.get("model") or "")
            cover_letter = str(d.get("cover_letter") or "").strip()
            reasoning = str(d.get("reasoning") or "")

            if run_id is not None:
                try:
                    await self._pool.execute(
                        """
                        INSERT INTO agentic_decisions
                          (run_id, job_id, title, company, job_url, apply_url, source,
                           decision, fit_score, confidence, matched_role, location_ok, visa_ok,
                           strengths, gaps, blocker_reasons, reasoning, model, cover_letter, form_answers)
                        VALUES ($1, $2, $3, $4, $5, $6, $7,
                                $8, $9, $10, $11, $12, $13,
                                $14::JSONB, $15::JSONB, $16::JSONB, $17, $18, $19, $20::JSONB)
                        """,
                        run_id,
                        job_id[:32] or None,
                        title,
                        company,
                        job_url,
                        apply_url,
                        source,
                        decision_label,
                        fit_score,
                        confidence,
                        str(d.get("matched_role") or ""),
                        bool(d.get("location_ok", True)),
                        bool(d.get("visa_ok", True)),
                        json.dumps(d.get("strengths") or []),
                        json.dumps(d.get("gaps") or []),
                        json.dumps(d.get("blocker_reasons") or []),
                        reasoning,
                        model or None,
                        cover_letter,
                        json.dumps(d.get("form_answers") or {}),
                    )
                    stats["decisions_saved"] += 1
                except Exception as exc:
                    logger.warning("Could not insert agentic_decision for %r: %s", job_url, exc)

            if decision_label in ("APPLY_READY", "NEEDS_REVIEW"):
                note = f"[agentic:{decision_label}] fit={fit_score} conf={confidence:.2f} | {reasoning[:240]}"
                ok = await self.upsert_saved_job(
                    job_id=job_id,
                    title=title,
                    company=company,
                    job_url=job_url,
                    apply_url=apply_url,
                    source=source,
                    notes=note,
                    job_snapshot={
                        "decision": decision_label,
                        "fit_score": fit_score,
                        "confidence": confidence,
                        "matched_role": d.get("matched_role") or "",
                        "strengths": d.get("strengths") or [],
                        "gaps": d.get("gaps") or [],
                        "model": model,
                    },
                )
                if ok:
                    stats["saved_jobs_upserted"] += 1

            if cover_letter:
                saved_cl = await self.save_cover_letter(
                    job_id=job_id,
                    job_url=job_url,
                    job_title=title,
                    company=company,
                    content=cover_letter,
                    provider="ollama",
                    model=model or "ollama",
                )
                if saved_cl:
                    stats["cover_letters_saved"] += 1

        return stats
