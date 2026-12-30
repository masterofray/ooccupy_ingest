CREATE TABLE IF NOT EXISTS gateway_saved_jobs (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     TEXT NOT NULL,
  job_id      VARCHAR(32) NOT NULL,
  job_url     TEXT NOT NULL,
  notes       TEXT,
  saved_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (user_id, job_id),
  UNIQUE (user_id, job_url)
);
CREATE INDEX IF NOT EXISTS gateway_saved_jobs_user_saved_idx
  ON gateway_saved_jobs (user_id, saved_at DESC);

CREATE TABLE IF NOT EXISTS gateway_applied_jobs (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id        TEXT NOT NULL,
  job_id         VARCHAR(32),
  job_url        TEXT NOT NULL,
  apply_url      TEXT,
  job_title      TEXT,
  company        TEXT,
  status         TEXT NOT NULL DEFAULT 'applied'
                 CHECK (status IN ('applied','screening','interviewing','offer','rejected','withdrawn','skipped')),
  notes          TEXT,
  tailored_notes TEXT,
  follow_up_at   TIMESTAMPTZ,
  applied_at     TIMESTAMPTZ,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (user_id, job_url)
);
CREATE UNIQUE INDEX IF NOT EXISTS gateway_applied_jobs_user_job_idx
  ON gateway_applied_jobs (user_id, job_id) WHERE job_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS gateway_applied_jobs_user_status_idx
  ON gateway_applied_jobs (user_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS gateway_applied_jobs_follow_up_idx
  ON gateway_applied_jobs (user_id, follow_up_at) WHERE follow_up_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS gateway_applied_job_events (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  applied_job_id UUID NOT NULL REFERENCES gateway_applied_jobs(id) ON DELETE CASCADE,
  user_id        TEXT NOT NULL,
  from_status    TEXT,
  to_status      TEXT NOT NULL,
  note           TEXT,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS gateway_applied_job_events_user_created_idx
  ON gateway_applied_job_events (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS gateway_applied_job_events_job_idx
  ON gateway_applied_job_events (applied_job_id, created_at);