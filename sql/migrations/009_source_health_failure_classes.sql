-- Persist permanent/transient source failure classification and explicit cooldowns.
-- Run once against the existing Neon PostgreSQL database before deploying the
-- updated ingestion API, so old and new deployments share the same contract.
ALTER TABLE source_health
  ADD COLUMN IF NOT EXISTS last_failure_class VARCHAR(80);

ALTER TABLE source_health
  ADD COLUMN IF NOT EXISTS circuit_cooldown_sec INTEGER NOT NULL DEFAULT 0;

COMMENT ON COLUMN source_health.last_failure_class IS
  'Sanitized classification such as permanent_http, transient_network, response_shape, or access_denied.';
COMMENT ON COLUMN source_health.circuit_cooldown_sec IS
  'Cooldown requested by the ingestion client for the latest failure; never stores credentials.';
