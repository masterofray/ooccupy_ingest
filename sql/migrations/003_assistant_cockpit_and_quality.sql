/*
  OOCCUPY DATA ENGINE 2.3.0
  Assistant cockpit, data quality history, and cross-source identity review.
  Additive and safe to apply repeatedly. No candidate-owned records are purged here.
*/

/* -------------------------------------------------------------------------- */
/* Job-level structured quality and identity features                         */
/* -------------------------------------------------------------------------- */
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS quality_score SMALLINT NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS quality_flags TEXT[] NOT NULL DEFAULT '{}'::TEXT[];
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS role_fingerprint CHAR(64);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS salary_period VARCHAR(16);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS salary_min_annualized BIGINT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS salary_max_annualized BIGINT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS remote_type VARCHAR(20) NOT NULL DEFAULT 'unknown';
CREATE INDEX IF NOT EXISTS idx_jobs_quality_score ON jobs (quality_score DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_role_fingerprint ON jobs (role_fingerprint) WHERE role_fingerprint IS NOT NULL;

/* Source quality is historical telemetry; an empty provider response is not a parser failure. */
CREATE TABLE IF NOT EXISTS source_quality_runs (
    quality_run_id       BIGSERIAL PRIMARY KEY,
    ingestion_run_id     UUID,
    source               VARCHAR(100) NOT NULL,
    items_received       INTEGER NOT NULL DEFAULT 0,
    items_valid          INTEGER NOT NULL DEFAULT 0,
    items_rejected       INTEGER NOT NULL DEFAULT 0,
    average_quality_score NUMERIC(5,2),
    issue_counts         JSONB NOT NULL DEFAULT '{}'::JSONB,
    schema_signature     CHAR(64),
    drift_state          VARCHAR(24) NOT NULL DEFAULT 'unknown',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT source_quality_counts_check CHECK (
      items_received >= 0 AND items_valid >= 0 AND items_rejected >= 0
    ),
    CONSTRAINT source_quality_drift_check CHECK (drift_state IN ('unknown','stable','changed','degraded'))
);
CREATE INDEX IF NOT EXISTS idx_source_quality_source_created
    ON source_quality_runs (source, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_source_quality_recent_score
    ON source_quality_runs (created_at DESC, average_quality_score);

ALTER TABLE source_health ADD COLUMN IF NOT EXISTS average_quality_score NUMERIC(5,2);
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_schema_signature CHAR(64);
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS schema_drift_state VARCHAR(24) NOT NULL DEFAULT 'unknown';

/*
  Identity candidates are deliberately review-only. Similar-looking listings are
  never silently merged: two openings at one employer can share a title.
*/
CREATE TABLE IF NOT EXISTS job_identity_candidates (
    identity_candidate_id BIGSERIAL PRIMARY KEY,
    job_id_a             VARCHAR(32) NOT NULL,
    job_id_b             VARCHAR(32) NOT NULL,
    source_a             VARCHAR(100) NOT NULL,
    source_b             VARCHAR(100) NOT NULL,
    confidence           SMALLINT NOT NULL CHECK (confidence BETWEEN 0 AND 100),
    reasons              JSONB NOT NULL DEFAULT '[]'::JSONB,
    snapshot_a           JSONB NOT NULL DEFAULT '{}'::JSONB,
    snapshot_b           JSONB NOT NULL DEFAULT '{}'::JSONB,
    status               VARCHAR(20) NOT NULL DEFAULT 'review',
    reviewed_at          TIMESTAMPTZ,
    reviewer_note        TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT job_identity_pair_order CHECK (job_id_a < job_id_b),
    CONSTRAINT job_identity_status_check CHECK (status IN ('review','confirmed','dismissed')),
    UNIQUE (job_id_a, job_id_b)
);
CREATE INDEX IF NOT EXISTS idx_job_identity_review_queue
    ON job_identity_candidates (confidence DESC, created_at DESC) WHERE status='review';

/* -------------------------------------------------------------------------- */
/* Application cockpit: interviews, reminders, and job comparisons             */
/* -------------------------------------------------------------------------- */
CREATE TABLE IF NOT EXISTS interviews (
    interview_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id               VARCHAR(32),
    company              TEXT NOT NULL,
    role                 TEXT NOT NULL,
    scheduled_at         TIMESTAMPTZ NOT NULL,
    timezone             VARCHAR(80) NOT NULL DEFAULT 'UTC',
    meeting_url          TEXT,
    status               VARCHAR(20) NOT NULL DEFAULT 'scheduled',
    notes                TEXT NOT NULL DEFAULT '',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT interviews_status_check CHECK (status IN ('scheduled','completed','cancelled'))
);
CREATE INDEX IF NOT EXISTS idx_interviews_schedule
    ON interviews (scheduled_at ASC) WHERE status='scheduled';
CREATE INDEX IF NOT EXISTS idx_interviews_job
    ON interviews (job_id, scheduled_at DESC);

CREATE TABLE IF NOT EXISTS reminders (
    reminder_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id               VARCHAR(32),
    title                VARCHAR(240) NOT NULL,
    message              TEXT NOT NULL DEFAULT '',
    due_at               TIMESTAMPTZ NOT NULL,
    timezone             VARCHAR(80) NOT NULL DEFAULT 'UTC',
    status               VARCHAR(20) NOT NULL DEFAULT 'pending',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT reminders_status_check CHECK (status IN ('pending','done','dismissed'))
);
CREATE INDEX IF NOT EXISTS idx_reminders_due
    ON reminders (due_at ASC) WHERE status='pending';
CREATE INDEX IF NOT EXISTS idx_reminders_job
    ON reminders (job_id, due_at DESC);

CREATE TABLE IF NOT EXISTS job_comparison_runs (
    comparison_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    profile_version      INTEGER NOT NULL,
    job_ids              VARCHAR(32)[] NOT NULL,
    results              JSONB NOT NULL DEFAULT '{}'::JSONB,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT comparison_job_count CHECK (array_length(job_ids, 1) BETWEEN 2 AND 5)
);
CREATE INDEX IF NOT EXISTS idx_job_comparison_created
    ON job_comparison_runs (created_at DESC);

/* Reuse the existing updated_at trigger function from schema.sql. */
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='trg_interviews_updated_at' AND tgrelid='interviews'::regclass) THEN
    CREATE TRIGGER trg_interviews_updated_at BEFORE UPDATE ON interviews
      FOR EACH ROW EXECUTE FUNCTION ooccupy_set_updated_at();
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='trg_reminders_updated_at' AND tgrelid='reminders'::regclass) THEN
    CREATE TRIGGER trg_reminders_updated_at BEFORE UPDATE ON reminders
      FOR EACH ROW EXECUTE FUNCTION ooccupy_set_updated_at();
  END IF;
END $$;

/* Add compact posting snapshots so review remains possible when a short-lived job row expires. */
ALTER TABLE job_identity_candidates ADD COLUMN IF NOT EXISTS snapshot_a JSONB NOT NULL DEFAULT '{}'::JSONB;
ALTER TABLE job_identity_candidates ADD COLUMN IF NOT EXISTS snapshot_b JSONB NOT NULL DEFAULT '{}'::JSONB;
