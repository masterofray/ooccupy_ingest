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


"""Neon PostgreSQL persistence for cover letters, AI telemetry, and applications.

Uses ``asyncpg`` (declared as an optional dependency). The class is
deliberately thin — one async method per schema operation, no ORMs, no
migrations. Any failure is logged and swallowed so a database outage can
never block the planning run.

Tables touched (from ``schema.sql``)
------------------------------------
* ``tailored_documents`` — the generated cover letter, keyed by job URL.
* ``ai_provider_events`` — append-only log of every LLM call.
* ``ai_provider_health`` — circuit-breaker state per provider.
* ``applied_jobs`` — durable archive written by ``mark --status applied``.
* ``application_events`` — status-change audit trail.
* ``candidate_profile`` — read-only access to the CV text.
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ..configs import logger

try:  # pragma: no cover — asyncpg is optional
    import asyncpg  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    asyncpg = None  # type: ignore[assignment]


#: Circuit-breaker thresholds, mirrored from the schema's column names.
_CIRCUIT_FAILURE_THRESHOLD = 3
_CIRCUIT_OPEN_SECONDS = 300  # 5 minutes


def _content_hash(text: str) -> str:
    """SHA-256 hex digest of ``text``. Matches the schema's ``CHAR(64)`` columns."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    """Current circuit-breaker state for one provider."""

    provider: str
    consecutive_failures: int
    circuit_open_until: datetime | None
    average_latency_ms: int | None

    def is_open(self, now: datetime | None = None) -> bool:
        """Return ``True`` when the circuit is currently open (block calls)."""
        reference = now or datetime.now(UTC)
        if self.circuit_open_until is None:
            return False
        # Compare in UTC; asyncpg returns tz-aware datetimes for TIMESTAMPTZ.
        return self.circuit_open_until > reference


class Database:
    """Asyncpg connection pool wrapper with high-level helpers.

    Usage::

        db = await Database.connect(url)
        try:
            existing = await db.get_cover_letter(job_url)
            await db.save_cover_letter(...)
        finally:
            await db.close()

    Every public method catches its own exceptions. A ``RuntimeError`` is
    raised only from :meth:`connect` when asyncpg is not installed or the
    URL is unreachable — callers may choose to treat that as fatal.
    """

    def __init__(self, pool: "asyncpg.Pool") -> None:  # type: ignore[name-defined]
        self._pool = pool

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    @classmethod
    async def connect(cls, url: str) -> Database:
        """Open a connection pool. Raises on unreachable DB.

        Auto-detects Neon's PgBouncer pooler (hostname containing
        ``"-pooler"``) and disables asyncpg's prepared-statement cache,
        which the pooler cannot honor in transaction mode. Using the
        direct (non-pooler) URL also works and is slightly faster for a
        single daily CI run.
        """
        if asyncpg is None:
            raise RuntimeError("asyncpg is not installed; cannot connect to the database.")
        if not url or not url.strip():
            raise ValueError("Database URL is required")

        pool_kwargs: dict[str, Any] = {
            "dsn": url,
            "min_size": 1,
            "max_size": 4,
            "command_timeout": 30,
        }
        if "-pooler" in url:
            # PgBouncer transaction-mode pooler: statement caching is unsafe.
            pool_kwargs["statement_cache_size"] = 0
            logger.info("Detected Neon pooler; statement cache disabled.")

        pool = await asyncpg.create_pool(**pool_kwargs)
        logger.info("Connected to jobapply database.")
        return cls(pool)

    async def close(self) -> None:
        """Close the connection pool."""
        try:
            await self._pool.close()
        except Exception as exc:  # pragma: no cover
            logger.warning("Error closing database pool: %s", exc)

    # ------------------------------------------------------------------
    # Candidate profile
    # ------------------------------------------------------------------
    async def get_cv_text(self) -> str:
        """Return ``candidate_profile.cv_text`` for the singleton profile row.

        Returns an empty string when the row or column is missing. Never
        raises.
        """
        try:
            row = await self._pool.fetchrow(
                "SELECT cv_text FROM candidate_profile WHERE id = 1"
            )
        except Exception as exc:
            logger.warning("Could not read candidate_profile.cv_text: %s", exc)
            return ""
        if not row:
            return ""
        value = row["cv_text"]
        return value if isinstance(value, str) else ""

    # ------------------------------------------------------------------
    # Cover letters
    # ------------------------------------------------------------------
    async def get_cover_letter(self, job_url: str) -> str | None:
        """Return the latest stored cover letter for ``job_url``, or ``None``.

        Uses ``ORDER BY version DESC`` because re-generated letters increment
        the version rather than replacing the previous one (idempotency +
        history). The planner uses this to *skip* LLM calls on re-runs.
        """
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
        """Insert a new cover-letter row into ``tailored_documents``.

        Returns ``True`` on success, ``False`` on any failure. The unique
        constraint ``(job_url, kind, version)`` is honored by incrementing
        ``version`` inside the query.
        """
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

    # ------------------------------------------------------------------
    # AI provider telemetry
    # ------------------------------------------------------------------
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
        """Append a row to ``ai_provider_events``. Fail-soft."""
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
        """Return the current circuit-breaker row for ``provider``, or ``None``."""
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
        """Reset the failure counter and update the latency EMA. Fail-soft."""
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
        """Increment the failure counter; open the circuit at the threshold.

        Fail-soft. The exact circuit-open duration is defined by
        :data:`_CIRCUIT_OPEN_SECONDS`.
        """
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
                    THEN NOW() + ($4::INTEGER || ' seconds')::INTERVAL
                    ELSE ai_provider_health.circuit_open_until
                  END,
                  updated_at           = NOW()
                """,
                provider, error_code,
                _CIRCUIT_FAILURE_THRESHOLD, _CIRCUIT_OPEN_SECONDS,
            )
        except Exception as exc:
            logger.warning("Could not record provider failure for %r: %s", provider, exc)

    # ------------------------------------------------------------------
    # Applied jobs
    # ------------------------------------------------------------------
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
        """Upsert into ``applied_jobs`` and append an ``application_events`` row.

        ``status`` must be one of the schema's allowed values
        (``applied``, ``interview``, ``offer``, ``rejected``, ``withdrawn``).
        Returns ``True`` on success, ``False`` on any failure.
        """
        try:
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        """
                        INSERT INTO applied_jobs
                          (job_id, title, company, job_url, apply_url,
                           status, source, job_snapshot, applied_at, updated_at)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, NOW(), NOW())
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
                        job_snapshot or {},
                    )
                    applied_id = row["id"] if row else None
                    await conn.execute(
                        """
                        INSERT INTO application_events
                          (job_id, applied_job_id, to_status, metadata)
                        VALUES ($1, $2, $3, $4)
                        """,
                        job_id or None, applied_id, status,
                        {"source": "jobapply", "written_at": datetime.now(UTC).isoformat()},
                    )
            return True
        except Exception as exc:
            logger.warning("Could not persist applied_job for %r: %s", job_url, exc)
            return False