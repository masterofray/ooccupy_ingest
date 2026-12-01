/* Durable posting evidence for cross-source identity review after seven-day job cleanup. */
ALTER TABLE job_identity_candidates
  ADD COLUMN IF NOT EXISTS snapshot_a JSONB NOT NULL DEFAULT '{}'::JSONB;
ALTER TABLE job_identity_candidates
  ADD COLUMN IF NOT EXISTS snapshot_b JSONB NOT NULL DEFAULT '{}'::JSONB;
