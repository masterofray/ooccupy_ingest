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


import { isAuthorized, jsonResponse, unauthorizedResponse } from "./auth.js";
import { getSql } from "./db.js";

/** GET /recent-keys: normalized role/employer keys for the authoritative rolling 7-day window. */
export async function getRecentKeys(request: Request): Promise<Response> {
  if (request.method !== "GET") return jsonResponse({ error: "Method not allowed" }, 405);
  if (!isAuthorized(request)) return unauthorizedResponse();
  try {
    const sql = getSql();
    const keys = await sql`
      SELECT DISTINCT company_norm, title_norm
      FROM jobs
      WHERE created_at >= NOW() - INTERVAL '7 days'
      ORDER BY company_norm, title_norm
    `;
    return jsonResponse({ keys, window_days: 7, based_on: "created_at" });
  } catch (error) {
    console.error("recent-keys query failed", error);
    return jsonResponse({ error: "Unable to retrieve recent job keys" }, 500);
  }
}

/** GET /applied-keys: permanent exclusions to avoid rediscovering roles already applied to. */
export async function getAppliedKeys(request: Request): Promise<Response> {
  if (request.method !== "GET") return jsonResponse({ error: "Method not allowed" }, 405);
  if (!isAuthorized(request)) return unauthorizedResponse();
  try {
    const sql = getSql();
    const rows = await sql`
      SELECT job_url, content_hash, lower(regexp_replace(trim(company), '\\s+', ' ', 'g')) AS company_norm,
             lower(regexp_replace(trim(title), '\\s+', ' ', 'g')) AS title_norm
      FROM applied_jobs
      ORDER BY applied_at DESC
    `;
    return jsonResponse({ applied: rows });
  } catch (error) {
    console.error("applied-keys query failed", error);
    return jsonResponse({ error: "Unable to retrieve applied-job exclusions" }, 500);
  }
}

/** GET /source-health: active source quarantines used to avoid hammering known failures. */
export async function getSourceHealth(request: Request): Promise<Response> {
  if (request.method !== "GET") return jsonResponse({ error: "Method not allowed" }, 405);
  if (!isAuthorized(request)) return unauthorizedResponse();
  try {
    const rows = await getSql()`
      SELECT source, enabled, consecutive_failures, circuit_open_until, last_attempt_at,
             last_success_at, last_failure_at, last_http_status, last_failure_class, circuit_cooldown_sec,
             last_error, items_last_success, last_latency_ms,
             last_etag,last_modified,last_next_cursor,last_pages_fetched,last_request_count,requests_day,requests_today,
             average_quality_score,last_schema_signature,schema_drift_state
      FROM source_health
      ORDER BY source
    `;
    return jsonResponse({ sources: rows });
  } catch (error) {
    console.error("source-health query failed", error);
    return jsonResponse({ error: "Unable to retrieve source health" }, 500);
  }
}


/** GET /source-quality: bounded historical source-quality and schema-signature diagnostics. */
export async function getSourceQuality(request: Request): Promise<Response> {
  if (request.method !== "GET") return jsonResponse({ error: "Method not allowed" }, 405);
  if (!isAuthorized(request)) return unauthorizedResponse();
  const params = new URL(request.url).searchParams;
  const source = params.get("source")?.trim().slice(0, 100) || null;
  const requestedLimit = Number(params.get("limit") || 30);
  const limit = Number.isFinite(requestedLimit) ? Math.max(1, Math.min(100, Math.trunc(requestedLimit))) : 30;
  try {
    const rows = await getSql().query(
      `SELECT quality_run_id,ingestion_run_id,source,items_received,items_valid,items_rejected,
              average_quality_score,issue_counts,schema_signature,drift_state,created_at
       FROM source_quality_runs
       WHERE ($1::varchar IS NULL OR source=$1)
       ORDER BY created_at DESC
       LIMIT $2`, [source, limit],
    );
    return jsonResponse({ source, limit, runs: rows });
  } catch (error) {
    console.error("source-quality query failed", error);
    return jsonResponse({ error: "Unable to retrieve source quality history" }, 500);
  }
}
