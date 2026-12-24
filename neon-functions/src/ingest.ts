/*
__________________________________________
author     = "Aryanto"
copyright  = "Copyright 2026, Masterofray/OOccupy"
credits    = ["aryanto"]
version    = "1.2.1"
email      = "aryanto.dandan@gmail.com"
status     = "Development"
created    = "2026-11-24"
__________________________________________
*/


import { createHash } from "node:crypto";
import { isAuthorized, jsonResponse, unauthorizedResponse } from "./auth.js";
import { getSql } from "./db.js";
import { ingestEnvelopeSchema, jobPayloadSchema, type JobPayload } from "./schema.js";

const MAX_BODY_BYTES = 8 * 1024 * 1024;
const IDEMPOTENCY_PATTERN = /^[A-Za-z0-9._:-]{8,128}$/;

type MetricRow = Record<string, unknown>;

function int(value: unknown): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? Math.trunc(parsed) : 0;
}

type RejectedJob = { index: number; source: string | null; url: string | null; issues: string[] };

function describeCandidate(candidate: unknown): { source: string | null; url: string | null } {
  const record = candidate && typeof candidate === "object" ? (candidate as Record<string, unknown>) : {};
  return {
    source: typeof record.source === "string" ? record.source.slice(0, 100) : null,
    url: typeof record.url === "string" ? record.url.slice(0, 300) : null,
  };
}

function metricsResponse(row: MetricRow, replay = false, rejected: RejectedJob[] = []): Response {
  return jsonResponse({
    rejected_invalid: rejected.length,
    rejected_samples: rejected.slice(0, 10),
    run_id: row.run_id,
    received: int(row.received_count),
    inserted: int(row.inserted_count),
    updated: int(row.updated_count),
    skipped_duplicates: int(row.skipped_duplicates),
    skipped_applied: int(row.skipped_applied),
    deleted_expired: int(row.deleted_expired),
    maintenance_deleted: int(row.maintenance_deleted_count),
    observations_recorded: int(row.observations_recorded),
    dead_letters_written: int(row.dead_letters_written),
    failed_sources: int(row.failed_count),
    idempotent_replay: replay,
  });
}

/**
 * POST /ingest. The seven-day company+role test, URL reactivation, source observation,
 * retention purge, source circuit-breaker update, and audit row commit as one transaction.
 * A retried HTTP request with the same key and body returns the first committed result.
 */
export async function postIngest(request: Request): Promise<Response> {
  if (request.method !== "POST") return jsonResponse({ error: "Method not allowed" }, 405);
  if (!isAuthorized(request)) return unauthorizedResponse();

  const declaredLength = Number(request.headers.get("content-length") ?? "0");
  if (declaredLength > MAX_BODY_BYTES) {
    return jsonResponse({ error: "Request body exceeds the 8 MiB limit" }, 413);
  }
  const idempotencyKey = request.headers.get("idempotency-key")?.trim() || "";
  if (!IDEMPOTENCY_PATTERN.test(idempotencyKey)) {
    return jsonResponse({ error: "A valid Idempotency-Key header is required" }, 400);
  }

  let rawBody: unknown;
  try {
    const bodyText = await request.text();
    if (new TextEncoder().encode(bodyText).byteLength > MAX_BODY_BYTES) {
      return jsonResponse({ error: "Request body exceeds the 8 MiB limit" }, 413);
    }
    rawBody = JSON.parse(bodyText);
  } catch {
    return jsonResponse({ error: "Request body must be valid JSON" }, 400);
  }

  const envelope = ingestEnvelopeSchema.safeParse(rawBody);
  if (!envelope.success) {
    return jsonResponse({
      error: "Invalid ingestion payload",
      issues: envelope.error.issues.map((issue) => ({ path: issue.path.join("."), message: issue.message })),
    }, 400);
  }

  // Validate each job on its own: a single bad row must not discard the other valid rows in the batch.
  const validJobs: JobPayload[] = [];
  const rejected: RejectedJob[] = [];
  envelope.data.jobs.forEach((candidate, index) => {
    let result: ReturnType<typeof jobPayloadSchema.safeParse>;
    try {
      result = jobPayloadSchema.safeParse(candidate);
    } catch (error) {
      rejected.push({ index, ...describeCandidate(candidate), issues: [`validator error: ${String(error).slice(0, 120)}`] });
      return;
    }
    if (result.success) {
      validJobs.push(result.data);
    } else {
      rejected.push({
        index,
        ...describeCandidate(candidate),
        issues: result.error.issues.slice(0, 5).map((issue) => `${issue.path.join(".")}: ${issue.message}`),
      });
    }
  });
  if (rejected.length > 0) {
    console.warn("ingest rejected invalid jobs", { rejected: rejected.length, sample: rejected.slice(0, 3) });
  }
  const parsed = { data: { ...envelope.data, jobs: validJobs } };

  const started = Date.now();
  const { jobs, source_metrics: sourceMetrics, source_errors: sourceErrors } = parsed.data;
  const requestHash = createHash("sha256").update(JSON.stringify(parsed.data), "utf8").digest("hex");

  try {
    const sql = getSql();
    const previous = await sql.query(
      `SELECT run_id,request_hash,received_count,inserted_count,updated_count,skipped_duplicates,
              skipped_applied,deleted_expired,maintenance_deleted_count,dead_letters_written,
              failed_count,observations_recorded
       FROM ingestion_runs WHERE idempotency_key=$1 LIMIT 1`,
      [idempotencyKey],
    );
    if (previous[0]) {
      if (previous[0].request_hash !== requestHash) {
        return jsonResponse({ error: "Idempotency-Key was already used with a different request body" }, 409);
      }
      return metricsResponse(previous[0], true, rejected);
    }

    const jobsByField = [
      jobs.map((job) => job.id),
      jobs.map((job) => job.title),
      jobs.map((job) => job.company),
      jobs.map((job) => job.title_norm),
      jobs.map((job) => job.company_norm),
      jobs.map((job) => job.url),
      jobs.map((job) => job.apply_url ?? null),
      jobs.map((job) => job.location),
      jobs.map((job) => job.is_remote),
      jobs.map((job) => job.salary_min),
      jobs.map((job) => job.salary_max),
      jobs.map((job) => job.salary_currency),
      jobs.map((job) => job.salary_raw),
      jobs.map((job) => JSON.stringify(job.tags)),
      jobs.map((job) => job.description),
      jobs.map((job) => job.match_score),
      jobs.map((job) => job.source),
      jobs.map((job) => JSON.stringify(job.raw_meta)),
      jobs.map((job) => job.published_at),
      jobs.map((job) => job.visa_sponsorship),
      jobs.map((job) => job.employment_type),
      jobs.map((job) => job.seniority),
      jobs.map((job) => job.role_fingerprint ?? null),
      jobs.map((job) => job.quality_score),
      jobs.map((job) => JSON.stringify(job.quality_flags)),
      jobs.map((job) => job.salary_period ?? null),
      jobs.map((job) => job.salary_min_annualized ?? null),
      jobs.map((job) => job.salary_max_annualized ?? null),
      jobs.map((job) => job.remote_type),
    ];

    const ingestStatement = sql.query(
      `WITH incoming AS (
         SELECT * FROM UNNEST(
           $1::text[],$2::text[],$3::text[],$4::text[],$5::text[],$6::text[],$7::text[],
           $8::text[],$9::boolean[],$10::integer[],$11::integer[],$12::varchar(8)[],$13::text[],
           $14::text[],$15::text[],$16::smallint[],$17::text[],$18::text[],
           $19::timestamptz[],$20::boolean[],$21::text[],$22::text[],
           $23::char(64)[],$24::smallint[],$25::text[],
           $26::varchar(16)[],$27::bigint[],$28::bigint[],$29::varchar(20)[]
         ) AS i(id,title,company,title_norm,company_norm,url,apply_url,location,is_remote,salary_min,salary_max,
                salary_currency,salary_raw,tags_json,description,match_score,source,raw_meta_json,
                published_at,visa_sponsorship,employment_type,seniority,role_fingerprint,quality_score,quality_flags_json,
                salary_period,salary_min_annualized,salary_max_annualized,remote_type)
       ),
       hashed AS (
         SELECT incoming.*,
           encode(digest(lower(regexp_replace(trim(company_norm || E'\\n' || title_norm || E'\\n' || description), '\\s+', ' ', 'g')), 'sha256'), 'hex') AS content_hash
         FROM incoming
       ),
       ranked AS (
         SELECT hashed.*, ROW_NUMBER() OVER (
           PARTITION BY company_norm,title_norm ORDER BY published_at DESC,id
         ) AS key_rank
         FROM hashed
       ),
       purged AS (
         DELETE FROM jobs expired
         WHERE expired.created_at < NOW() - INTERVAL '7 days'
           AND NOT EXISTS (SELECT 1 FROM applied_jobs a WHERE a.job_id=expired.id)
           AND NOT EXISTS (SELECT 1 FROM incoming i WHERE i.id=expired.id)
         RETURNING expired.id
       ),
       expired_observations AS (
         DELETE FROM job_observations WHERE observed_at < NOW() - INTERVAL '90 days' RETURNING 1
       ),
       expired_dead_letters AS (
         DELETE FROM ingestion_dead_letters
         WHERE resolved_at IS NOT NULL AND created_at < NOW() - INTERVAL '90 days' RETURNING 1
       ),
       expired_ai_events AS (
         DELETE FROM ai_provider_events WHERE created_at < NOW() - INTERVAL '90 days' RETURNING 1
       ),
       expired_notifications AS (
         DELETE FROM notification_events WHERE created_at < NOW() - INTERVAL '180 days' RETURNING 1
       ),
       expired_autofill AS (
         DELETE FROM autofill_sessions WHERE expires_at < NOW() RETURNING 1
       ),
       expired_rate_limits AS (
         DELETE FROM assistant_rate_limits WHERE expires_at < NOW() - INTERVAL '1 hour' RETURNING 1
       ),
       maintenance AS (
         SELECT (
           (SELECT COUNT(*) FROM expired_observations) +
           (SELECT COUNT(*) FROM expired_dead_letters) +
           (SELECT COUNT(*) FROM expired_ai_events) +
           (SELECT COUNT(*) FROM expired_notifications) +
           (SELECT COUNT(*) FROM expired_autofill) +
           (SELECT COUNT(*) FROM expired_rate_limits)
         )::integer AS maintenance_deleted_count
       ),
       classified AS (
         SELECT ranked.*,
           CASE
             WHEN key_rank > 1 THEN 'in_batch_duplicate'
             WHEN EXISTS (
               SELECT 1 FROM jobs existing
               WHERE existing.company_norm=ranked.company_norm
                 AND existing.title_norm=ranked.title_norm
                 AND existing.created_at >= NOW() - INTERVAL '7 days'
             ) THEN 'recent_duplicate'
             WHEN EXISTS (
               SELECT 1 FROM applied_jobs applied
               WHERE applied.job_url=ranked.url OR applied.content_hash=ranked.content_hash
             ) THEN 'applied_duplicate'
             ELSE 'new'
           END AS skip_reason
         FROM ranked
       ),
       upserted AS (
         INSERT INTO jobs (
           id,title,company,title_norm,company_norm,url,apply_url,location,is_remote,salary_min,salary_max,
           salary_currency,salary_raw,tags,description,match_score,source,raw_meta,published_at,
           content_hash,first_seen_at,last_seen_at,created_at,visa_sponsorship,employment_type,seniority,
           role_fingerprint,quality_score,quality_flags,salary_period,salary_min_annualized,salary_max_annualized,remote_type
         )
         SELECT id,title,company,title_norm,company_norm,url,apply_url,location,is_remote,salary_min,salary_max,
           salary_currency,salary_raw,ARRAY(SELECT jsonb_array_elements_text(tags_json::jsonb)),
           description,match_score,source,raw_meta_json::jsonb,published_at,content_hash,NOW(),NOW(),NOW(),
           visa_sponsorship,employment_type,seniority,role_fingerprint,quality_score,
           ARRAY(SELECT jsonb_array_elements_text(quality_flags_json::jsonb)),salary_period,salary_min_annualized,salary_max_annualized,remote_type
         FROM classified WHERE skip_reason='new'
         ON CONFLICT (id) DO UPDATE SET
           title=EXCLUDED.title,company=EXCLUDED.company,title_norm=EXCLUDED.title_norm,
           company_norm=EXCLUDED.company_norm,url=EXCLUDED.url,apply_url=EXCLUDED.apply_url,location=EXCLUDED.location,
           is_remote=EXCLUDED.is_remote,salary_min=EXCLUDED.salary_min,salary_max=EXCLUDED.salary_max,
           salary_currency=EXCLUDED.salary_currency,salary_raw=EXCLUDED.salary_raw,tags=EXCLUDED.tags,
           description=EXCLUDED.description,source=EXCLUDED.source,raw_meta=EXCLUDED.raw_meta,
           published_at=EXCLUDED.published_at,content_hash=EXCLUDED.content_hash,
           last_seen_at=NOW(),created_at=NOW(),visa_sponsorship=EXCLUDED.visa_sponsorship,
           employment_type=EXCLUDED.employment_type,seniority=EXCLUDED.seniority,
           role_fingerprint=EXCLUDED.role_fingerprint,quality_score=EXCLUDED.quality_score,quality_flags=EXCLUDED.quality_flags,
           salary_period=EXCLUDED.salary_period,salary_min_annualized=EXCLUDED.salary_min_annualized,
           salary_max_annualized=EXCLUDED.salary_max_annualized,remote_type=EXCLUDED.remote_type,
           ai_processed=FALSE,ai_attempts=0,ai_error=NULL,match_score=0,
           status='new',match_reasons='[]'::jsonb,match_details='{}'::jsonb,updated_at=NOW()
         RETURNING id,(xmax=0) AS was_inserted
       ),
       identity_pairs AS (
         SELECT LEAST(existing.id, classified.id) AS job_id_a,
                GREATEST(existing.id, classified.id) AS job_id_b,
                CASE WHEN existing.id < classified.id THEN existing.source ELSE classified.source END AS source_a,
                CASE WHEN existing.id < classified.id THEN classified.source ELSE existing.source END AS source_b,
                jsonb_build_array('exact_role_fingerprint','company','title','location') AS reasons,
                CASE WHEN existing.id < classified.id THEN
                  jsonb_build_object(
                    'id',existing.id,'title',existing.title,'company',existing.company,
                    'location',existing.location,'url',existing.url,'apply_url',existing.apply_url,
                    'source',existing.source,'published_at',existing.published_at,
                    'salary_min',existing.salary_min,'salary_max',existing.salary_max,
                    'salary_currency',existing.salary_currency,'salary_period',existing.salary_period,
                    'salary_min_annualized',existing.salary_min_annualized,
                    'salary_max_annualized',existing.salary_max_annualized,
                    'remote_type',existing.remote_type,'tags',existing.tags,
                    'description_excerpt',left(existing.description,3000)
                  )
                ELSE jsonb_build_object(
                    'id',classified.id,'title',classified.title,'company',classified.company,
                    'location',classified.location,'url',classified.url,'apply_url',classified.apply_url,
                    'source',classified.source,'published_at',classified.published_at,
                    'salary_min',classified.salary_min,'salary_max',classified.salary_max,
                    'salary_currency',classified.salary_currency,'salary_period',classified.salary_period,
                    'salary_min_annualized',classified.salary_min_annualized,
                    'salary_max_annualized',classified.salary_max_annualized,
                    'remote_type',classified.remote_type,'tags',ARRAY(SELECT jsonb_array_elements_text(classified.tags_json::jsonb)),
                    'description_excerpt',left(classified.description,3000)
                  ) END AS snapshot_a,
                CASE WHEN existing.id < classified.id THEN
                  jsonb_build_object(
                    'id',classified.id,'title',classified.title,'company',classified.company,
                    'location',classified.location,'url',classified.url,'apply_url',classified.apply_url,
                    'source',classified.source,'published_at',classified.published_at,
                    'salary_min',classified.salary_min,'salary_max',classified.salary_max,
                    'salary_currency',classified.salary_currency,'salary_period',classified.salary_period,
                    'salary_min_annualized',classified.salary_min_annualized,
                    'salary_max_annualized',classified.salary_max_annualized,
                    'remote_type',classified.remote_type,'tags',ARRAY(SELECT jsonb_array_elements_text(classified.tags_json::jsonb)),
                    'description_excerpt',left(classified.description,3000)
                  )
                ELSE jsonb_build_object(
                    'id',existing.id,'title',existing.title,'company',existing.company,
                    'location',existing.location,'url',existing.url,'apply_url',existing.apply_url,
                    'source',existing.source,'published_at',existing.published_at,
                    'salary_min',existing.salary_min,'salary_max',existing.salary_max,
                    'salary_currency',existing.salary_currency,'salary_period',existing.salary_period,
                    'salary_min_annualized',existing.salary_min_annualized,
                    'salary_max_annualized',existing.salary_max_annualized,
                    'remote_type',existing.remote_type,'tags',existing.tags,
                    'description_excerpt',left(existing.description,3000)
                  ) END AS snapshot_b
         FROM classified
         JOIN jobs existing ON existing.role_fingerprint=classified.role_fingerprint
           AND existing.id<>classified.id AND existing.source<>classified.source
         WHERE classified.role_fingerprint IS NOT NULL
         UNION
         SELECT LEAST(left_job.id,right_job.id),GREATEST(left_job.id,right_job.id),
                left_job.source,right_job.source,
                jsonb_build_array('same_batch_role_fingerprint','company','title','location'),
                jsonb_build_object(
                  'id',left_job.id,'title',left_job.title,'company',left_job.company,
                  'location',left_job.location,'url',left_job.url,'apply_url',left_job.apply_url,
                  'source',left_job.source,'published_at',left_job.published_at,
                  'salary_min',left_job.salary_min,'salary_max',left_job.salary_max,
                  'salary_currency',left_job.salary_currency,'salary_period',left_job.salary_period,
                  'salary_min_annualized',left_job.salary_min_annualized,
                  'salary_max_annualized',left_job.salary_max_annualized,
                  'remote_type',left_job.remote_type,'tags',ARRAY(SELECT jsonb_array_elements_text(left_job.tags_json::jsonb)),
                  'description_excerpt',left(left_job.description,3000)
                ),
                jsonb_build_object(
                  'id',right_job.id,'title',right_job.title,'company',right_job.company,
                  'location',right_job.location,'url',right_job.url,'apply_url',right_job.apply_url,
                  'source',right_job.source,'published_at',right_job.published_at,
                  'salary_min',right_job.salary_min,'salary_max',right_job.salary_max,
                  'salary_currency',right_job.salary_currency,'salary_period',right_job.salary_period,
                  'salary_min_annualized',right_job.salary_min_annualized,
                  'salary_max_annualized',right_job.salary_max_annualized,
                  'remote_type',right_job.remote_type,'tags',ARRAY(SELECT jsonb_array_elements_text(right_job.tags_json::jsonb)),
                  'description_excerpt',left(right_job.description,3000)
                )
         FROM classified left_job JOIN classified right_job
           ON left_job.role_fingerprint=right_job.role_fingerprint
          AND left_job.id<right_job.id AND left_job.source<>right_job.source
         WHERE left_job.role_fingerprint IS NOT NULL
       ),
       identity_candidates AS (
         INSERT INTO job_identity_candidates (job_id_a,job_id_b,source_a,source_b,confidence,reasons,snapshot_a,snapshot_b)
         SELECT job_id_a,job_id_b,source_a,source_b,100,reasons,snapshot_a,snapshot_b FROM identity_pairs
         ON CONFLICT (job_id_a,job_id_b) DO NOTHING
         RETURNING identity_candidate_id
       ),
       observations AS (
         INSERT INTO job_observations (job_id,source,source_url,content_hash,payload)
         SELECT id,source,url,content_hash,
           jsonb_build_object('title',title,'company',company,'published_at',published_at,'raw_meta',raw_meta_json::jsonb)
         FROM hashed
         ON CONFLICT (source,source_url,content_hash) DO NOTHING
         RETURNING observation_id
       ),
       counts AS (
         SELECT
           (SELECT COUNT(*) FILTER (WHERE was_inserted)::integer FROM upserted) AS inserted_count,
           (SELECT COUNT(*) FILTER (WHERE NOT was_inserted)::integer FROM upserted) AS updated_count,
           (SELECT COUNT(*)::integer FROM observations) AS observations_recorded,
           (SELECT COUNT(*)::integer FROM classified WHERE skip_reason='applied_duplicate') AS skipped_applied,
           (SELECT COUNT(*)::integer FROM purged) AS deleted_expired,
           (SELECT maintenance_deleted_count FROM maintenance) AS maintenance_deleted_count
       ),
       audit AS (
         INSERT INTO ingestion_runs (
           trigger_source,received_count,inserted_count,updated_count,skipped_duplicates,deleted_expired,
           maintenance_deleted_count,dead_letters_written,skipped_applied,failed_count,error_summary,finished_at,status,duration_ms,
           idempotency_key,request_hash,observations_recorded
         )
         SELECT $30::varchar(32),$31::integer,counts.inserted_count,counts.updated_count,
           GREATEST(0,$31::integer-counts.inserted_count-counts.updated_count-counts.skipped_applied),
           counts.deleted_expired,counts.maintenance_deleted_count,$32::integer,counts.skipped_applied,$32::integer,$33::jsonb,NOW(),
           CASE WHEN $32::integer > 0 THEN 'partial' ELSE 'completed' END,
           $34::integer,$35::varchar(128),$36::char(64),counts.observations_recorded
         FROM counts
         RETURNING run_id,received_count,inserted_count,updated_count,skipped_duplicates,skipped_applied,
                   deleted_expired,maintenance_deleted_count,dead_letters_written,failed_count,observations_recorded
       ),
       dead_letters AS (
         INSERT INTO ingestion_dead_letters (run_id,source,error_code,error_message,payload)
         SELECT audit.run_id,source_error.source,'SOURCE_FETCH_ERROR',source_error.error,
           jsonb_build_object('source',source_error.source)
         FROM audit
         CROSS JOIN UNNEST($37::text[],$38::text[]) AS source_error(source,error)
         RETURNING id
       )
       SELECT audit.*,counts.observations_recorded
       FROM audit CROSS JOIN counts`,
      [
        ...jobsByField,
        parsed.data.run_trigger,
        jobs.length,
        sourceErrors.length,
        JSON.stringify(sourceErrors),
        Math.max(0, Date.now() - started),
        idempotencyKey,
        requestHash,
        sourceErrors.map((item) => item.source),
        sourceErrors.map((item) => item.error),
      ],
    );

    const healthStatement = sql.query(
      `INSERT INTO source_health (
         source,consecutive_failures,last_attempt_at,last_success_at,last_failure_at,
         last_http_status,last_failure_class,circuit_cooldown_sec,last_error,items_last_success,last_latency_ms,circuit_open_until,
         last_etag,last_modified,last_next_cursor,last_pages_fetched,last_request_count,
         requests_day,requests_today
       )
       SELECT source,CASE WHEN status IN ('success','empty') THEN 0 ELSE 1 END,NOW(),
         CASE WHEN status IN ('success','empty') THEN NOW() ELSE NULL END,
         CASE WHEN status IN ('failure','needs_human') THEN NOW() ELSE NULL END,
         http_status,failure_class,circuit_cooldown_sec,error,
         CASE WHEN status IN ('success','empty') THEN item_count ELSE 0 END,
         latency_ms,
         CASE WHEN status IN ('failure','needs_human') AND COALESCE(circuit_cooldown_sec,0)>0
              THEN NOW() + (circuit_cooldown_sec * INTERVAL '1 second') ELSE NULL END,
         etag,last_modified,next_cursor,pages_fetched,request_count,
         timezone('UTC',NOW())::date,request_count
       FROM UNNEST($1::text[],$2::text[],$3::integer[],$4::integer[],$5::text[],$6::integer[],
                   $7::text[],$8::text[],$9::text[],$10::integer[],$11::integer[],$12::text[],$13::integer[])
         AS metric(source,status,item_count,latency_ms,error,http_status,etag,last_modified,next_cursor,pages_fetched,request_count,failure_class,circuit_cooldown_sec)
       ON CONFLICT (source) DO UPDATE SET
         consecutive_failures=CASE WHEN EXCLUDED.consecutive_failures=0 THEN 0 ELSE source_health.consecutive_failures+1 END,
         last_attempt_at=NOW(),
         last_success_at=CASE WHEN EXCLUDED.consecutive_failures=0 THEN NOW() ELSE source_health.last_success_at END,
         last_failure_at=CASE WHEN EXCLUDED.consecutive_failures=0 THEN source_health.last_failure_at ELSE NOW() END,
         last_http_status=COALESCE(EXCLUDED.last_http_status,source_health.last_http_status),
         last_failure_class=CASE WHEN EXCLUDED.consecutive_failures=0 THEN NULL ELSE EXCLUDED.last_failure_class END,
         circuit_cooldown_sec=CASE WHEN EXCLUDED.consecutive_failures=0 THEN 0 ELSE COALESCE(EXCLUDED.circuit_cooldown_sec,0) END,
         last_error=CASE WHEN EXCLUDED.consecutive_failures=0 THEN NULL ELSE EXCLUDED.last_error END,
         items_last_success=CASE WHEN EXCLUDED.consecutive_failures=0 THEN EXCLUDED.items_last_success ELSE source_health.items_last_success END,
         last_latency_ms=COALESCE(EXCLUDED.last_latency_ms,source_health.last_latency_ms),
         last_etag=COALESCE(EXCLUDED.last_etag,source_health.last_etag),
         last_modified=COALESCE(EXCLUDED.last_modified,source_health.last_modified),
         last_next_cursor=COALESCE(EXCLUDED.last_next_cursor,source_health.last_next_cursor),
         last_pages_fetched=EXCLUDED.last_pages_fetched,
         last_request_count=EXCLUDED.last_request_count,
         requests_today=CASE WHEN source_health.requests_day=timezone('UTC',NOW())::date THEN source_health.requests_today+EXCLUDED.requests_today ELSE EXCLUDED.requests_today END,
         requests_day=timezone('UTC',NOW())::date,
         circuit_open_until=CASE
           WHEN EXCLUDED.consecutive_failures=0 THEN NULL
           WHEN COALESCE(EXCLUDED.circuit_cooldown_sec,0)>0
             THEN GREATEST(COALESCE(source_health.circuit_open_until,NOW()), NOW() + (EXCLUDED.circuit_cooldown_sec * INTERVAL '1 second'))
           WHEN source_health.consecutive_failures+1 >= 3 THEN NOW()+INTERVAL '30 minutes'
           ELSE source_health.circuit_open_until END,
         updated_at=NOW()`,
      [
        sourceMetrics.map((item) => item.source),
        sourceMetrics.map((item) => item.status),
        sourceMetrics.map((item) => item.item_count),
        sourceMetrics.map((item) => item.latency_ms ?? null),
        sourceMetrics.map((item) => item.error ?? null),
        sourceMetrics.map((item) => item.http_status ?? null),
        sourceMetrics.map((item) => item.etag ?? null),
        sourceMetrics.map((item) => item.last_modified ?? null),
        sourceMetrics.map((item) => item.next_cursor ?? null),
        sourceMetrics.map((item) => item.pages_fetched ?? 0),
        sourceMetrics.map((item) => item.request_count ?? 0),
        sourceMetrics.map((item) => item.failure_class ?? null),
        sourceMetrics.map((item) => item.circuit_cooldown_sec ?? 0),
      ],
    );

    const qualityStatement = sql.query(
      `WITH incoming_metrics AS (
         SELECT metric.*
         FROM UNNEST($2::text[],$3::integer[],$4::integer[],$5::integer[],$6::numeric[],$7::text[],$8::char(64)[])
           AS metric(source,quality_assessed_count,quality_valid_count,quality_rejected_count,quality_avg_score,quality_issue_counts,schema_signature)
         WHERE metric.schema_signature IS NOT NULL
           AND (metric.quality_valid_count IS NOT NULL OR metric.quality_rejected_count IS NOT NULL)
       ), compared AS (
         SELECT metric.*,
           CASE
             WHEN previous.schema_signature IS NULL THEN 'unknown'
             WHEN previous.schema_signature=metric.schema_signature THEN 'stable'
             WHEN metric.quality_avg_score IS NOT NULL AND metric.quality_avg_score < 40 THEN 'degraded'
             ELSE 'changed'
           END AS drift_state
         FROM incoming_metrics metric
         LEFT JOIN LATERAL (
           SELECT schema_signature FROM source_quality_runs
           WHERE source=metric.source AND schema_signature IS NOT NULL
           ORDER BY created_at DESC LIMIT 1
         ) previous ON TRUE
       ), inserted AS (
         INSERT INTO source_quality_runs (
           ingestion_run_id,source,items_received,items_valid,items_rejected,average_quality_score,
           issue_counts,schema_signature,drift_state
         )
         SELECT (SELECT run_id FROM ingestion_runs WHERE idempotency_key=$1 LIMIT 1),
           source,quality_assessed_count,quality_valid_count,quality_rejected_count,quality_avg_score,
           quality_issue_counts::jsonb,schema_signature,drift_state
         FROM compared
         RETURNING source,average_quality_score,schema_signature,drift_state
       )
       UPDATE source_health health SET
         average_quality_score=inserted.average_quality_score,
         last_schema_signature=inserted.schema_signature,
         schema_drift_state=inserted.drift_state,
         updated_at=NOW()
       FROM inserted WHERE health.source=inserted.source`,
      [idempotencyKey,
        sourceMetrics.map((item) => item.source),
        sourceMetrics.map((item) => item.quality_assessed_count ?? 0),
        sourceMetrics.map((item) => item.quality_valid_count ?? 0),
        sourceMetrics.map((item) => item.quality_rejected_count ?? 0),
        sourceMetrics.map((item) => item.quality_avg_score ?? null),
        sourceMetrics.map((item) => JSON.stringify(item.quality_issue_counts ?? {})),
        sourceMetrics.map((item) => item.schema_signature ?? null),
      ],
    );

    const [ingestRows] = await sql.transaction([ingestStatement, healthStatement, qualityStatement], { isolationLevel: "Serializable" });
    const result = ingestRows[0] as MetricRow | undefined;
    if (!result) return jsonResponse({ error: "Ingestion transaction returned no audit result" }, 500);
    return metricsResponse(result, false, rejected);
  } catch (error) {
    const code = error && typeof error === "object" && "code" in error
      ? String((error as { code: unknown }).code)
      : "unknown";
    console.error("ingest transaction failed", { code, idempotency_key_prefix: idempotencyKey.slice(0, 8) });
    const retryable = ["40001", "40P01"].includes(code) || code.startsWith("08") || code.startsWith("57");
    return jsonResponse({ error: "Ingestion transaction failed", sqlstate: code, retryable }, 500);
  }
}
