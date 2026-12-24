/*
  OOccupy Data Engine - production-oriented Neon PostgreSQL schema.
  Idempotent bootstrap: CREATE statements use IF NOT EXISTS and additive columns use IF NOT EXISTS.
  Job rows are ephemeral discovery records; application history and generated materials are durable.
  All timestamps are TIMESTAMPTZ in UTC. Never put provider secrets or raw authorization headers here.
*/

CREATE EXTENSION IF NOT EXISTS pgcrypto;

/* -------------------------------------------------------------------------- */
/* Canonical job catalog and ingestion lifecycle                              */
/* -------------------------------------------------------------------------- */
CREATE TABLE IF NOT EXISTS jobs (
    id                  VARCHAR(32) PRIMARY KEY,
    title               TEXT NOT NULL,
    company             TEXT NOT NULL,
    title_norm          TEXT NOT NULL,
    company_norm        TEXT NOT NULL,
    url                 TEXT UNIQUE NOT NULL,
    apply_url           TEXT,
    location            TEXT NOT NULL DEFAULT 'Remote',
    is_remote           BOOLEAN NOT NULL DEFAULT TRUE,
    salary_min          INTEGER,
    salary_max          INTEGER,
    salary_currency     VARCHAR(8),
    salary_raw          TEXT,
    tags                TEXT[] NOT NULL DEFAULT '{}'::TEXT[],
    description         TEXT NOT NULL,
    match_score         SMALLINT NOT NULL DEFAULT 0,
    source              TEXT NOT NULL,
    raw_meta            JSONB NOT NULL DEFAULT '{}'::JSONB,
    published_at        TIMESTAMPTZ NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status              VARCHAR(24) NOT NULL DEFAULT 'new',
    match_reasons       JSONB NOT NULL DEFAULT '[]'::JSONB,
    match_details       JSONB NOT NULL DEFAULT '{}'::JSONB,
    content_hash        CHAR(64),
    visa_sponsorship    BOOLEAN NOT NULL DEFAULT FALSE,
    employment_type     VARCHAR(32),
    seniority           VARCHAR(32),
    first_seen_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ai_processed        BOOLEAN NOT NULL DEFAULT FALSE,
    ai_attempts         SMALLINT NOT NULL DEFAULT 0,
    ai_error            TEXT,
    ai_provider         VARCHAR(64),
    ai_model            VARCHAR(128),
    selected_at         TIMESTAMPTZ,
    expires_at          TIMESTAMPTZ,
    search_document     TSVECTOR GENERATED ALWAYS AS (
        setweight(to_tsvector('english', COALESCE(title, '')), 'A') ||
        setweight(to_tsvector('english', COALESCE(company, '')), 'B') ||
        setweight(to_tsvector('english', COALESCE(description, '')), 'C')
    ) STORED,
    CONSTRAINT jobs_salary_range_check CHECK (salary_min IS NULL OR salary_max IS NULL OR salary_max >= salary_min),
    CONSTRAINT jobs_match_score_check CHECK (match_score BETWEEN 0 AND 100),
    CONSTRAINT jobs_status_check CHECK (status IN ('new','matched','low_score','saved','applied','skipped','archived'))
);

/* Upgrade an earlier minimal schema without requiring a destructive migration. */
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS apply_url TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS status VARCHAR(24) NOT NULL DEFAULT 'new';
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS match_reasons JSONB NOT NULL DEFAULT '[]'::JSONB;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS match_details JSONB NOT NULL DEFAULT '{}'::JSONB;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS content_hash CHAR(64);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS visa_sponsorship BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS employment_type VARCHAR(32);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS seniority VARCHAR(32);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ai_processed BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ai_attempts SMALLINT NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ai_error TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ai_provider VARCHAR(64);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ai_model VARCHAR(128);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS selected_at TIMESTAMPTZ;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS search_document TSVECTOR GENERATED ALWAYS AS (
    setweight(to_tsvector('english', COALESCE(title, '')), 'A') ||
    setweight(to_tsvector('english', COALESCE(company, '')), 'B') ||
    setweight(to_tsvector('english', COALESCE(description, '')), 'C')
) STORED;

CREATE INDEX IF NOT EXISTS idx_jobs_company_title_recent
    ON jobs (company_norm, title_norm, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_score_published
    ON jobs (match_score DESC, published_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_tags ON jobs USING GIN (tags);
CREATE INDEX IF NOT EXISTS idx_jobs_status_score ON jobs (status, match_score DESC, published_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_source_published ON jobs (source, published_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_ai_queue ON jobs (ai_processed, ai_attempts, created_at) WHERE status IN ('new','low_score');
CREATE INDEX IF NOT EXISTS idx_jobs_content_hash ON jobs (content_hash) WHERE content_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_jobs_search_document ON jobs USING GIN (search_document);
CREATE INDEX IF NOT EXISTS idx_jobs_last_seen ON jobs (last_seen_at DESC);

/* Immutable source observations preserve provenance and description changes across reposts. */
CREATE TABLE IF NOT EXISTS job_observations (
    observation_id      BIGSERIAL PRIMARY KEY,
    job_id              VARCHAR(32) NOT NULL,
    source              VARCHAR(100) NOT NULL,
    source_job_id       TEXT,
    source_url          TEXT NOT NULL,
    content_hash        CHAR(64) NOT NULL,
    payload             JSONB NOT NULL DEFAULT '{}'::JSONB,
    observed_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source, source_url, content_hash)
);
CREATE INDEX IF NOT EXISTS idx_job_observations_job ON job_observations (job_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_job_observations_source ON job_observations (source, observed_at DESC);

/* -------------------------------------------------------------------------- */
/* Source health, scrape runs, ingestion audit, idempotency and dead letters   */
/* -------------------------------------------------------------------------- */
CREATE TABLE IF NOT EXISTS ingestion_runs (
    run_id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    trigger_source      VARCHAR(32) NOT NULL,
    received_count      INTEGER NOT NULL DEFAULT 0,
    inserted_count      INTEGER NOT NULL DEFAULT 0,
    skipped_duplicates  INTEGER NOT NULL DEFAULT 0,
    deleted_expired     INTEGER NOT NULL DEFAULT 0,
    maintenance_deleted_count INTEGER NOT NULL DEFAULT 0,
    dead_letters_written INTEGER NOT NULL DEFAULT 0,
    error_summary       JSONB NOT NULL DEFAULT '[]'::JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at         TIMESTAMPTZ,
    status              VARCHAR(24) NOT NULL DEFAULT 'completed',
    updated_count       INTEGER NOT NULL DEFAULT 0,
    skipped_applied     INTEGER NOT NULL DEFAULT 0,
    failed_count        INTEGER NOT NULL DEFAULT 0,
    observations_recorded INTEGER NOT NULL DEFAULT 0,
    duration_ms         INTEGER,
    idempotency_key     VARCHAR(128),
    request_hash        CHAR(64),
    CONSTRAINT ingestion_runs_trigger_check CHECK (trigger_source IN ('schedule','manual','local','retry')),
    CONSTRAINT ingestion_runs_status_check CHECK (status IN ('running','completed','partial','failed')),
    CONSTRAINT ingestion_runs_counts_check CHECK (
        received_count >= 0 AND inserted_count >= 0 AND skipped_duplicates >= 0 AND deleted_expired >= 0
    )
);
/* Upgrade the original compact audit table before creating newer indexes/queries. */
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ;
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS status VARCHAR(24) NOT NULL DEFAULT 'completed';
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS updated_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS skipped_applied INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS failed_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS observations_recorded INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS duration_ms INTEGER;
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(128);
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS request_hash CHAR(64);
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS maintenance_deleted_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ingestion_runs ADD COLUMN IF NOT EXISTS dead_letters_written INTEGER NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS idx_ingestion_idempotency ON ingestion_runs (idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_ingestion_runs_created_at ON ingestion_runs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ingestion_runs_status ON ingestion_runs (status, created_at DESC);

CREATE TABLE IF NOT EXISTS source_health (
    source              VARCHAR(100) PRIMARY KEY,
    enabled             BOOLEAN NOT NULL DEFAULT TRUE,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    circuit_open_until  TIMESTAMPTZ,
    last_attempt_at     TIMESTAMPTZ,
    last_success_at     TIMESTAMPTZ,
    last_failure_at     TIMESTAMPTZ,
    last_http_status    INTEGER,
    last_failure_class  VARCHAR(80),
    circuit_cooldown_sec INTEGER NOT NULL DEFAULT 0,
    last_error           TEXT,
    last_etag           TEXT,
    last_modified       TEXT,
    last_next_cursor    TEXT,
    last_pages_fetched  INTEGER NOT NULL DEFAULT 0,
    last_request_count  INTEGER NOT NULL DEFAULT 0,
    requests_day        DATE,
    requests_today      INTEGER NOT NULL DEFAULT 0,
    items_last_success  INTEGER NOT NULL DEFAULT 0,
    last_latency_ms     INTEGER,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_latency_ms INTEGER;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_failure_class VARCHAR(80);
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS circuit_cooldown_sec INTEGER NOT NULL DEFAULT 0;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_etag TEXT;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_modified TEXT;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_next_cursor TEXT;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_pages_fetched INTEGER NOT NULL DEFAULT 0;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_request_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS requests_day DATE;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS requests_today INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_source_health_circuit ON source_health (enabled, circuit_open_until);

CREATE TABLE IF NOT EXISTS ingestion_dead_letters (
    id                  BIGSERIAL PRIMARY KEY,
    run_id              UUID,
    source              VARCHAR(100) NOT NULL,
    error_code          VARCHAR(80) NOT NULL,
    error_message       TEXT NOT NULL,
    payload             JSONB NOT NULL DEFAULT '{}'::JSONB,
    attempts            SMALLINT NOT NULL DEFAULT 1,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at         TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_dead_letters_unresolved ON ingestion_dead_letters (created_at DESC) WHERE resolved_at IS NULL;

/* -------------------------------------------------------------------------- */
/* Candidate profile, resume versions and verified personal facts            */
/* -------------------------------------------------------------------------- */
CREATE TABLE IF NOT EXISTS candidate_profile (
    id                  SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    full_name           TEXT,
    headline            TEXT,
    email               TEXT,
    phone               TEXT,
    location            TEXT,
    country             TEXT,
    linkedin_url        TEXT,
    github_url          TEXT,
    website_url         TEXT,
    cv_text             TEXT NOT NULL DEFAULT '',
    anchor_skill        TEXT,
    target_titles       TEXT[] NOT NULL DEFAULT '{}'::TEXT[],
    primary_skills      TEXT[] NOT NULL DEFAULT '{}'::TEXT[],
    secondary_skills    TEXT[] NOT NULL DEFAULT '{}'::TEXT[],
    search_terms        TEXT[] NOT NULL DEFAULT '{}'::TEXT[],
    keywords            TEXT[] NOT NULL DEFAULT '{}'::TEXT[],
    years_experience    SMALLINT,
    seniority           VARCHAR(32),
    salary_expectation  JSONB NOT NULL DEFAULT '{}'::JSONB,
    preferences         JSONB NOT NULL DEFAULT '{}'::JSONB,
    profile_version     INTEGER NOT NULL DEFAULT 1,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
INSERT INTO candidate_profile (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS candidate_resumes (
    resume_id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    version             INTEGER NOT NULL,
    filename            TEXT,
    content_type        VARCHAR(100),
    content_text        TEXT NOT NULL,
    content_hash        CHAR(64) NOT NULL UNIQUE,
    extraction_meta     JSONB NOT NULL DEFAULT '{}'::JSONB,
    is_active           BOOLEAN NOT NULL DEFAULT FALSE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (version)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_candidate_resume_active ON candidate_resumes (is_active) WHERE is_active = TRUE;

CREATE TABLE IF NOT EXISTS profile_facts (
    fact_key            VARCHAR(120) PRIMARY KEY,
    fact_value          TEXT NOT NULL,
    category            VARCHAR(80),
    source              VARCHAR(40) NOT NULL DEFAULT 'user',
    user_confirmed      BOOLEAN NOT NULL DEFAULT TRUE,
    sensitive           BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_profile_facts_category ON profile_facts (category, fact_key);

/* -------------------------------------------------------------------------- */
/* Matching, digests and explainability                                        */
/* -------------------------------------------------------------------------- */
CREATE TABLE IF NOT EXISTS job_match_assessments (
    assessment_id       BIGSERIAL PRIMARY KEY,
    job_id              VARCHAR(32) NOT NULL,
    profile_version     INTEGER NOT NULL,
    score               SMALLINT NOT NULL CHECK (score BETWEEN 0 AND 100),
    deterministic_score SMALLINT NOT NULL CHECK (deterministic_score BETWEEN 0 AND 100),
    ai_score            SMALLINT CHECK (ai_score BETWEEN 0 AND 100),
    score_breakdown     JSONB NOT NULL DEFAULT '{}'::JSONB,
    strengths           JSONB NOT NULL DEFAULT '[]'::JSONB,
    gaps                JSONB NOT NULL DEFAULT '[]'::JSONB,
    blockers            JSONB NOT NULL DEFAULT '[]'::JSONB,
    reasoning           TEXT NOT NULL DEFAULT '',
    provider            VARCHAR(64),
    model               VARCHAR(128),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (job_id, profile_version)
);
CREATE INDEX IF NOT EXISTS idx_match_score_recent ON job_match_assessments (score DESC, created_at DESC);

CREATE TABLE IF NOT EXISTS digest_runs (
    digest_id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id              UUID,
    trigger_source      VARCHAR(32) NOT NULL DEFAULT 'schedule',
    status              VARCHAR(24) NOT NULL DEFAULT 'completed',
    profile_version     INTEGER NOT NULL DEFAULT 1,
    jobs_considered     INTEGER NOT NULL DEFAULT 0,
    strong_matches     INTEGER NOT NULL DEFAULT 0,
    possible_matches   INTEGER NOT NULL DEFAULT 0,
    low_matches        INTEGER NOT NULL DEFAULT 0,
    generated_summary  TEXT NOT NULL DEFAULT '',
    output_json         JSONB NOT NULL DEFAULT '{}'::JSONB,
    provider             VARCHAR(64),
    model                VARCHAR(128),
    started_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at         TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_digest_runs_started ON digest_runs (started_at DESC);

CREATE TABLE IF NOT EXISTS digest_items (
    digest_id           UUID NOT NULL REFERENCES digest_runs(digest_id) ON DELETE CASCADE,
    job_id              VARCHAR(32) NOT NULL,
    rank                INTEGER NOT NULL,
    score               SMALLINT NOT NULL CHECK (score BETWEEN 0 AND 100),
    bucket              VARCHAR(24) NOT NULL,
    explanation         JSONB NOT NULL DEFAULT '{}'::JSONB,
    job_snapshot        JSONB NOT NULL DEFAULT '{}'::JSONB,
    PRIMARY KEY (digest_id, job_id),
    UNIQUE (digest_id, rank)
);
ALTER TABLE digest_items ADD COLUMN IF NOT EXISTS job_snapshot JSONB NOT NULL DEFAULT '{}'::JSONB;
CREATE INDEX IF NOT EXISTS idx_digest_items_job ON digest_items (job_id);

/* -------------------------------------------------------------------------- */
/* Application lifecycle and durable applied-job archive                      */
/* -------------------------------------------------------------------------- */
CREATE TABLE IF NOT EXISTS applied_jobs (
    id                  BIGSERIAL PRIMARY KEY,
    job_id              VARCHAR(32) UNIQUE,
    title               TEXT NOT NULL,
    company             TEXT NOT NULL,
    job_url             TEXT UNIQUE NOT NULL,
    apply_url           TEXT,
    status              VARCHAR(32) NOT NULL DEFAULT 'applied',
    tailored_notes      JSONB NOT NULL DEFAULT '{}'::JSONB,
    job_description     TEXT NOT NULL DEFAULT '',
    source              VARCHAR(100),
    content_hash        CHAR(64),
    job_snapshot        JSONB NOT NULL DEFAULT '{}'::JSONB,
    applied_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT applied_jobs_status_check CHECK (status IN ('applied','interview','offer','rejected','withdrawn'))
);
ALTER TABLE applied_jobs ADD COLUMN IF NOT EXISTS apply_url TEXT;
ALTER TABLE applied_jobs ADD COLUMN IF NOT EXISTS job_description TEXT NOT NULL DEFAULT '';
ALTER TABLE applied_jobs ADD COLUMN IF NOT EXISTS source VARCHAR(100);
ALTER TABLE applied_jobs ADD COLUMN IF NOT EXISTS content_hash CHAR(64);
ALTER TABLE applied_jobs ADD COLUMN IF NOT EXISTS job_snapshot JSONB NOT NULL DEFAULT '{}'::JSONB;
CREATE UNIQUE INDEX IF NOT EXISTS idx_applied_jobs_content_hash_unique ON applied_jobs (content_hash);
CREATE INDEX IF NOT EXISTS idx_applied_jobs_applied_at ON applied_jobs (applied_at DESC);
CREATE INDEX IF NOT EXISTS idx_applied_jobs_company ON applied_jobs (company);
CREATE INDEX IF NOT EXISTS idx_applied_jobs_job_id ON applied_jobs (job_id);

/* Saved jobs have their own durable snapshot because the discovery catalog expires. */
CREATE TABLE IF NOT EXISTS saved_jobs (
    job_id              VARCHAR(32) PRIMARY KEY,
    title               TEXT NOT NULL,
    company             TEXT NOT NULL,
    job_url             TEXT NOT NULL UNIQUE,
    apply_url           TEXT,
    location            TEXT NOT NULL DEFAULT 'Remote',
    is_remote           BOOLEAN NOT NULL DEFAULT TRUE,
    salary_min          INTEGER,
    salary_max          INTEGER,
    salary_currency     VARCHAR(8),
    description         TEXT NOT NULL DEFAULT '',
    source              VARCHAR(100),
    job_snapshot        JSONB NOT NULL DEFAULT '{}'::JSONB,
    notes               TEXT,
    saved_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE saved_jobs ADD COLUMN IF NOT EXISTS apply_url TEXT;
CREATE INDEX IF NOT EXISTS idx_saved_jobs_saved_at ON saved_jobs (saved_at DESC);

CREATE TABLE IF NOT EXISTS application_events (
    event_id            BIGSERIAL PRIMARY KEY,
    job_id              VARCHAR(32),
    applied_job_id      BIGINT REFERENCES applied_jobs(id) ON DELETE SET NULL,
    from_status         VARCHAR(32),
    to_status           VARCHAR(32) NOT NULL,
    notes               TEXT,
    metadata             JSONB NOT NULL DEFAULT '{}'::JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_application_events_job ON application_events (job_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_application_events_created ON application_events (created_at DESC);

CREATE TABLE IF NOT EXISTS tailored_documents (
    document_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id              VARCHAR(32),
    job_url             TEXT NOT NULL,
    job_title           TEXT NOT NULL,
    company             TEXT NOT NULL,
    kind                VARCHAR(32) NOT NULL,
    format              VARCHAR(24) NOT NULL DEFAULT 'markdown',
    content             TEXT NOT NULL,
    content_hash        CHAR(64) NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1,
    source              VARCHAR(32) NOT NULL DEFAULT 'internal',
    provider            VARCHAR(64),
    model               VARCHAR(128),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT tailored_documents_kind_check CHECK (kind IN ('cover_letter','resume','resume_bullets','interview_brief')),
    CONSTRAINT tailored_documents_format_check CHECK (format IN ('markdown','html','text','pdf_url')),
    UNIQUE (job_url, kind, version)
);
CREATE INDEX IF NOT EXISTS idx_tailored_documents_job ON tailored_documents (job_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tailored_documents_created ON tailored_documents (created_at DESC);

CREATE TABLE IF NOT EXISTS job_qa (
    qa_id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scope               VARCHAR(64) NOT NULL,
    job_id              VARCHAR(32),
    kind                VARCHAR(24) NOT NULL,
    question            TEXT NOT NULL,
    question_hash       CHAR(64) NOT NULL,
    answer              TEXT NOT NULL,
    confidence          NUMERIC(4,3),
    needs_user_input    BOOLEAN NOT NULL DEFAULT FALSE,
    missing_facts       JSONB NOT NULL DEFAULT '[]'::JSONB,
    provider            VARCHAR(64),
    model               VARCHAR(128),
    context_job_ids     JSONB NOT NULL DEFAULT '[]'::JSONB,
    hits                INTEGER NOT NULL DEFAULT 0,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT job_qa_kind_check CHECK (kind IN ('free','application'))
);
ALTER TABLE job_qa ADD COLUMN IF NOT EXISTS profile_version INTEGER NOT NULL DEFAULT 1;
/* Drop the old cache key once; the replacement includes profile_version. */
DROP INDEX IF EXISTS idx_qa_cache;
CREATE UNIQUE INDEX IF NOT EXISTS idx_qa_cache_v2 ON job_qa (scope, kind, question_hash, profile_version);
CREATE INDEX IF NOT EXISTS idx_qa_job ON job_qa (job_id);
CREATE INDEX IF NOT EXISTS idx_qa_recent ON job_qa (updated_at DESC);

CREATE TABLE IF NOT EXISTS autofill_sessions (
    session_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id              VARCHAR(32),
    page_url            TEXT NOT NULL,
    page_title          TEXT,
    field_count         INTEGER NOT NULL,
    suggestions         JSONB NOT NULL DEFAULT '[]'::JSONB,
    requires_review     BOOLEAN NOT NULL DEFAULT TRUE,
    profile_version     INTEGER NOT NULL DEFAULT 1,
    auto_submit         BOOLEAN NOT NULL DEFAULT FALSE,
    expires_at          TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '90 days'),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE autofill_sessions ADD COLUMN IF NOT EXISTS profile_version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE autofill_sessions ADD COLUMN IF NOT EXISTS auto_submit BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE autofill_sessions ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '90 days');
CREATE INDEX IF NOT EXISTS idx_autofill_sessions_created ON autofill_sessions (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_autofill_sessions_expiry ON autofill_sessions (expires_at);

/* -------------------------------------------------------------------------- */
/* AI provider reliability and observability                                  */
/* -------------------------------------------------------------------------- */
CREATE TABLE IF NOT EXISTS ai_provider_events (
    event_id            BIGSERIAL PRIMARY KEY,
    purpose             VARCHAR(64) NOT NULL,
    provider            VARCHAR(64) NOT NULL,
    model               VARCHAR(128),
    outcome             VARCHAR(24) NOT NULL,
    latency_ms          INTEGER,
    input_chars         INTEGER NOT NULL DEFAULT 0,
    output_chars        INTEGER NOT NULL DEFAULT 0,
    error_code          VARCHAR(80),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ai_provider_events_recent ON ai_provider_events (created_at DESC, provider);

/* Provider health is separate from the append-only event log and drives failover. */
CREATE TABLE IF NOT EXISTS ai_provider_health (
    provider            VARCHAR(64) PRIMARY KEY,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    circuit_open_until  TIMESTAMPTZ,
    last_success_at     TIMESTAMPTZ,
    last_failure_at     TIMESTAMPTZ,
    last_error_code     VARCHAR(80),
    average_latency_ms  INTEGER,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ai_provider_health_circuit ON ai_provider_health (circuit_open_until);

CREATE TABLE IF NOT EXISTS notification_events (
    notification_id     BIGSERIAL PRIMARY KEY,
    digest_id           UUID REFERENCES digest_runs(digest_id) ON DELETE SET NULL,
    channel             VARCHAR(32) NOT NULL,
    status              VARCHAR(24) NOT NULL,
    provider_message_id TEXT,
    error_code          VARCHAR(80),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_notification_events_digest ON notification_events (digest_id, created_at DESC);

CREATE TABLE IF NOT EXISTS app_settings (
    setting_key         VARCHAR(120) PRIMARY KEY,
    setting_value       JSONB NOT NULL,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

/* Hashed-token route quotas protect expensive assistant operations without storing credentials. */
CREATE TABLE IF NOT EXISTS assistant_rate_limits (
    bucket_hash         CHAR(64) NOT NULL,
    route_key           VARCHAR(64) NOT NULL,
    window_start        TIMESTAMPTZ NOT NULL,
    request_count       INTEGER NOT NULL DEFAULT 0,
    expires_at          TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (bucket_hash, route_key, window_start),
    CONSTRAINT assistant_rate_limits_count_check CHECK (request_count >= 0)
);
CREATE INDEX IF NOT EXISTS idx_assistant_rate_limits_expiry ON assistant_rate_limits (expires_at);

/* -------------------------------------------------------------------------- */
/* Updated-at trigger. Keep data history in events/observations, not mutations. */
/* -------------------------------------------------------------------------- */
CREATE OR REPLACE FUNCTION ooccupy_set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $function$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$function$;

DO $triggers$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_jobs_updated_at' AND tgrelid = 'jobs'::regclass) THEN
        CREATE TRIGGER trg_jobs_updated_at BEFORE UPDATE ON jobs
        FOR EACH ROW EXECUTE FUNCTION ooccupy_set_updated_at();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_profile_updated_at' AND tgrelid = 'candidate_profile'::regclass) THEN
        CREATE TRIGGER trg_profile_updated_at BEFORE UPDATE ON candidate_profile
        FOR EACH ROW EXECUTE FUNCTION ooccupy_set_updated_at();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_applied_jobs_updated_at' AND tgrelid = 'applied_jobs'::regclass) THEN
        CREATE TRIGGER trg_applied_jobs_updated_at BEFORE UPDATE ON applied_jobs
        FOR EACH ROW EXECUTE FUNCTION ooccupy_set_updated_at();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_tailored_documents_updated_at' AND tgrelid = 'tailored_documents'::regclass) THEN
        CREATE TRIGGER trg_tailored_documents_updated_at BEFORE UPDATE ON tailored_documents
        FOR EACH ROW EXECUTE FUNCTION ooccupy_set_updated_at();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_job_qa_updated_at' AND tgrelid = 'job_qa'::regclass) THEN
        CREATE TRIGGER trg_job_qa_updated_at BEFORE UPDATE ON job_qa
        FOR EACH ROW EXECUTE FUNCTION ooccupy_set_updated_at();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_saved_jobs_updated_at' AND tgrelid = 'saved_jobs'::regclass) THEN
        CREATE TRIGGER trg_saved_jobs_updated_at BEFORE UPDATE ON saved_jobs
        FOR EACH ROW EXECUTE FUNCTION ooccupy_set_updated_at();
    END IF;
END;
$triggers$;

INSERT INTO app_settings (setting_key, setting_value)
VALUES ('schema_version', '6'::JSONB), ('job_retention_days', '7'::JSONB), ('observation_retention_days', '90'::JSONB), ('assistant_rate_window_seconds', '60'::JSONB)
ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value, updated_at = NOW();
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

/* Structured compensation and remote classification integrity guardrails. */
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname='jobs_salary_period_check' AND conrelid='jobs'::regclass
  ) THEN
    ALTER TABLE jobs ADD CONSTRAINT jobs_salary_period_check
      CHECK (salary_period IS NULL OR salary_period IN ('hourly','daily','weekly','monthly','annual'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname='jobs_remote_type_check' AND conrelid='jobs'::regclass
  ) THEN
    ALTER TABLE jobs ADD CONSTRAINT jobs_remote_type_check
      CHECK (remote_type IN ('fully_remote','hybrid','onsite','unknown'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname='jobs_annualized_salary_range_check' AND conrelid='jobs'::regclass
  ) THEN
    ALTER TABLE jobs ADD CONSTRAINT jobs_annualized_salary_range_check
      CHECK (
        (salary_min_annualized IS NULL OR salary_min_annualized >= 0)
        AND (salary_max_annualized IS NULL OR salary_max_annualized >= 0)
        AND (salary_min_annualized IS NULL OR salary_max_annualized IS NULL
             OR salary_max_annualized >= salary_min_annualized)
      );
  END IF;
END $$;
