/* Preserve structured posting context in the permanent application archive. */
ALTER TABLE applied_jobs
  ADD COLUMN IF NOT EXISTS job_snapshot JSONB NOT NULL DEFAULT '{}'::JSONB;
