-- Migration 008: durable job-application submission intent and outcomes.
-- Idempotent. Keep in-flight / uncertain attempts separate from applied_jobs;
-- an application is only added to applied_jobs after confirmation evidence.

CREATE TABLE IF NOT EXISTS application_attempts (
    attempt_id          BIGSERIAL PRIMARY KEY,
    job_id              VARCHAR(64),
    job_url             TEXT NOT NULL UNIQUE,
    title               TEXT NOT NULL DEFAULT '',
    company             TEXT NOT NULL DEFAULT '',
    ats                 VARCHAR(32) NOT NULL,
    status              VARCHAR(32) NOT NULL,
    reason              TEXT NOT NULL DEFAULT '',
    confidence          REAL NOT NULL DEFAULT 0.0 CHECK (confidence BETWEEN 0.0 AND 1.0),
    metadata            JSONB NOT NULL DEFAULT '{}'::JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT application_attempts_status_check CHECK (
        status IN (
            'SUBMISSION_INTENT', 'SUBMITTED_CONFIRMED', 'SUBMITTED_UNCONFIRMED',
            'NEEDS_HUMAN', 'DRY_RUN_OK', 'FAILED', 'SKIPPED'
        )
    )
);

CREATE INDEX IF NOT EXISTS idx_application_attempts_created_at
    ON application_attempts (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_application_attempts_status_created
    ON application_attempts (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_application_attempts_job_id
    ON application_attempts (job_id);
