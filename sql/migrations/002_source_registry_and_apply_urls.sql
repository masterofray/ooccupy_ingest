/* -------------------------------------------------------------------------- */
/* OOccupy Data Engine migration 002                                          */
/* Adds application links and durable source polling state to an existing DB. */
/* Safe to run repeatedly. Apply after sql/schema.sql on the current branch.   */
/* -------------------------------------------------------------------------- */

ALTER TABLE IF EXISTS jobs ADD COLUMN IF NOT EXISTS apply_url TEXT;
ALTER TABLE IF EXISTS applied_jobs ADD COLUMN IF NOT EXISTS apply_url TEXT;
ALTER TABLE IF EXISTS saved_jobs ADD COLUMN IF NOT EXISTS apply_url TEXT;

CREATE TABLE IF NOT EXISTS source_health (
    source               VARCHAR(100) PRIMARY KEY,
    enabled              BOOLEAN NOT NULL DEFAULT TRUE,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    circuit_open_until   TIMESTAMPTZ,
    last_attempt_at      TIMESTAMPTZ,
    last_success_at      TIMESTAMPTZ,
    last_failure_at      TIMESTAMPTZ,
    last_http_status     INTEGER,
    last_error           TEXT,
    last_etag            TEXT,
    last_modified        TEXT,
    last_next_cursor     TEXT,
    last_pages_fetched   INTEGER NOT NULL DEFAULT 0,
    last_request_count   INTEGER NOT NULL DEFAULT 0,
    requests_day         DATE,
    requests_today       INTEGER NOT NULL DEFAULT 0,
    items_last_success   INTEGER NOT NULL DEFAULT 0,
    last_latency_ms      INTEGER,
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE source_health ADD COLUMN IF NOT EXISTS enabled BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS consecutive_failures INTEGER NOT NULL DEFAULT 0;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS circuit_open_until TIMESTAMPTZ;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_attempt_at TIMESTAMPTZ;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_success_at TIMESTAMPTZ;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_failure_at TIMESTAMPTZ;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_http_status INTEGER;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_error TEXT;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_etag TEXT;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_modified TEXT;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_next_cursor TEXT;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_pages_fetched INTEGER NOT NULL DEFAULT 0;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_request_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS requests_day DATE;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS requests_today INTEGER NOT NULL DEFAULT 0;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS items_last_success INTEGER NOT NULL DEFAULT 0;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS last_latency_ms INTEGER;
ALTER TABLE source_health ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

CREATE INDEX IF NOT EXISTS idx_source_health_circuit
    ON source_health (enabled, circuit_open_until);

CREATE INDEX IF NOT EXISTS idx_jobs_apply_url
    ON jobs (apply_url) WHERE apply_url IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_saved_jobs_saved_at
    ON saved_jobs (saved_at DESC);

CREATE INDEX IF NOT EXISTS idx_applied_jobs_applied_at
    ON applied_jobs (applied_at DESC);
