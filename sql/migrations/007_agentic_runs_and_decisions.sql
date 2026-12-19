-- Migration 007: Agentic AI run telemetry & per-job evaluation history (for analytics/dashboards)
-- Safe to re-run (idempotent).

CREATE TABLE IF NOT EXISTS agentic_runs (
    run_id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    status              VARCHAR(32) NOT NULL DEFAULT 'completed',
    active_endpoint     TEXT,
    active_model        VARCHAR(128),
    reviewed_count      INTEGER NOT NULL DEFAULT 0,
    apply_ready_count   INTEGER NOT NULL DEFAULT 0,
    needs_review_count  INTEGER NOT NULL DEFAULT 0,
    skip_count          INTEGER NOT NULL DEFAULT 0,
    failed_count        INTEGER NOT NULL DEFAULT 0,
    metadata            JSONB NOT NULL DEFAULT '{}'::JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS agentic_decisions (
    decision_id         BIGSERIAL PRIMARY KEY,
    run_id              UUID REFERENCES agentic_runs(run_id) ON DELETE CASCADE,
    job_id              VARCHAR(32),
    title               TEXT NOT NULL,
    company             TEXT NOT NULL,
    job_url             TEXT NOT NULL,
    apply_url           TEXT,
    source              VARCHAR(100),
    decision            VARCHAR(24) NOT NULL,
    fit_score           SMALLINT NOT NULL DEFAULT 0 CHECK (fit_score BETWEEN 0 AND 100),
    confidence          REAL NOT NULL DEFAULT 0.0 CHECK (confidence BETWEEN 0.0 AND 1.0),
    matched_role        TEXT,
    location_ok         BOOLEAN NOT NULL DEFAULT TRUE,
    visa_ok             BOOLEAN NOT NULL DEFAULT TRUE,
    strengths           JSONB NOT NULL DEFAULT '[]'::JSONB,
    gaps                JSONB NOT NULL DEFAULT '[]'::JSONB,
    blocker_reasons     JSONB NOT NULL DEFAULT '[]'::JSONB,
    reasoning           TEXT NOT NULL DEFAULT '',
    model               VARCHAR(128),
    cover_letter        TEXT NOT NULL DEFAULT '',
    form_answers        JSONB NOT NULL DEFAULT '{}'::JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT agentic_decisions_decision_check CHECK (decision IN ('APPLY_READY', 'NEEDS_REVIEW', 'SKIP'))
);

CREATE INDEX IF NOT EXISTS idx_agentic_decisions_run_id
    ON agentic_decisions (run_id);
CREATE INDEX IF NOT EXISTS idx_agentic_decisions_decision
    ON agentic_decisions (decision, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agentic_decisions_fit_score
    ON agentic_decisions (fit_score DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agentic_decisions_job_url
    ON agentic_decisions (job_url);
