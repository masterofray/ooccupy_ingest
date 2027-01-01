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


import { randomUUID } from "node:crypto";
import { jsonResponse } from "../auth.js";
import { getSql } from "../db.js";
import { canonicalizeJobUrl, jobIdFromUrl, normalizeCompanyKey, normalizeRoleKey } from "../url.js";
import {
  answerSchema, applicationSchema, autofillSchema, bootstrapSchema, digestSchema,
  factsSchema, jobActionSchema, materialsSchema, matchSchema, profileSchema, documentIngestSchema,
} from "../assistant-schema.js";

import { JOB_COLUMNS, readJob, readJsonBody, type QueryRow } from "./shared.js";

export async function handleJobAction(request: Request): Promise<Response> {
  const parsed = jobActionSchema.safeParse(await readJsonBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid job action", details: parsed.error.flatten() }, 400);
  const sql = getSql();
  const rows = await sql.query(
    `WITH current_job AS MATERIALIZED (
       SELECT status FROM jobs WHERE id=$1 FOR UPDATE
     ), changed AS (
       UPDATE jobs j SET status=$2,
         selected_at=CASE WHEN $2='saved' THEN COALESCE(j.selected_at,NOW()) ELSE j.selected_at END,
         updated_at=NOW()
       FROM current_job c WHERE j.id=$1
       RETURNING j.*,c.status AS previous_status
     ), saved AS (
       INSERT INTO saved_jobs (job_id,title,company,job_url,apply_url,location,is_remote,salary_min,salary_max,
         salary_currency,description,source,job_snapshot,notes)
       SELECT id,title,company,url,apply_url,location,is_remote,salary_min,salary_max,salary_currency,
         description,source,jsonb_build_object('id',id,'title',title,'company',company,'url',url,'apply_url',apply_url,
           'location',location,'is_remote',is_remote,'salary_min',salary_min,'salary_max',salary_max,
           'salary_currency',salary_currency,'salary_period',salary_period,
           'salary_min_annualized',salary_min_annualized,'salary_max_annualized',salary_max_annualized,
           'remote_type',remote_type,'quality_score',quality_score,'quality_flags',quality_flags,
           'visa_sponsorship',visa_sponsorship,'employment_type',employment_type,'seniority',seniority,
           'tags',tags,'source',source,
           'candidate_country_codes',raw_meta->'candidate_country_codes',
           'timezone_restrictions',raw_meta->'timezone_restrictions',
           'source_attribution',raw_meta->'ooccupy_source'->'attribution'),$3
       FROM changed WHERE $2='saved'
       ON CONFLICT (job_id) DO UPDATE SET title=EXCLUDED.title,company=EXCLUDED.company,
         job_url=EXCLUDED.job_url,apply_url=EXCLUDED.apply_url,location=EXCLUDED.location,is_remote=EXCLUDED.is_remote,
         salary_min=EXCLUDED.salary_min,salary_max=EXCLUDED.salary_max,salary_currency=EXCLUDED.salary_currency,
         description=EXCLUDED.description,source=EXCLUDED.source,job_snapshot=EXCLUDED.job_snapshot,
         notes=COALESCE(EXCLUDED.notes,saved_jobs.notes),updated_at=NOW()
       RETURNING job_id
     ), unsaved AS (
       DELETE FROM saved_jobs WHERE job_id=$1 AND $2<>'saved' RETURNING job_id
     ), logged AS (
       INSERT INTO application_events (job_id,from_status,to_status,notes,metadata)
       SELECT id,previous_status,$2,$3,jsonb_build_object('action','job-status','saved',($2='saved'))
       FROM changed RETURNING event_id
     )
     SELECT id AS job_id,previous_status,status,(SELECT COUNT(*) FROM saved) AS saved_count,
       (SELECT COUNT(*) FROM unsaved) AS unsaved_count,(SELECT COUNT(*) FROM logged) AS events_written
     FROM changed`,
    [parsed.data.job_id, parsed.data.status, parsed.data.notes || null],
  );
  if (!rows[0]) return jsonResponse({ error: "Job not found" }, 404);
  return jsonResponse({ ...rows[0], saved_permanently: parsed.data.status === "saved" });
}

export async function handleApplication(request: Request): Promise<Response> {
  const parsed = applicationSchema.safeParse(await readJsonBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid application status", details: parsed.error.flatten() }, 400);
  const sql = getSql();
  const job = await readJob(parsed.data.job_id);
  if (!job) {
    const archived = await sql.query(
      `WITH current_application AS MATERIALIZED (
         SELECT * FROM applied_jobs WHERE job_id=$1 FOR UPDATE
       ), changed AS (
         UPDATE applied_jobs a SET status=$2,tailored_notes=a.tailored_notes || $3::jsonb,updated_at=NOW()
         FROM current_application c WHERE a.id=c.id
         RETURNING a.id,a.job_id,a.status,c.status AS previous_status,a.title,a.company,a.job_url,a.apply_url
       ), logged AS (
         INSERT INTO application_events (job_id,applied_job_id,from_status,to_status,notes,metadata)
         SELECT job_id,id,previous_status,status,$4,jsonb_build_object('archive_only_update',TRUE)
         FROM changed RETURNING event_id
       )
       SELECT id AS applied_job_id,job_id,status,title,company,job_url,apply_url,(SELECT COUNT(*) FROM logged) AS events_written
       FROM changed`,
      [parsed.data.job_id, parsed.data.status, JSON.stringify(parsed.data.tailored_notes), parsed.data.notes || null],
    );
    if (!archived[0]) return jsonResponse({ error: "Job or permanent application archive not found" }, 404);
    return jsonResponse({ ...archived[0], archived_permanently: true, discovery_job_expired: true });
  }
  const normalizedContent = `${String(job.company_norm || normalizeCompanyKey(String(job.company)))}\n${String(job.title_norm || normalizeRoleKey(String(job.title)))}\n${String(job.description).toLowerCase().replace(/\s+/g, " ").trim()}`;
  const contentHash = String(job.content_hash || createHash("sha256").update(normalizedContent).digest("hex"));
  const rawMeta = job.raw_meta && typeof job.raw_meta === "object"
    ? job.raw_meta as Record<string, unknown>
    : {};
  const sourceEnvelope = rawMeta.ooccupy_source && typeof rawMeta.ooccupy_source === "object"
    ? rawMeta.ooccupy_source as Record<string, unknown>
    : {};
  const jobSnapshot = JSON.stringify({
    id: job.id, title: job.title, company: job.company, url: job.url, apply_url: job.apply_url ?? null,
    location: job.location, is_remote: job.is_remote, remote_type: (job as QueryRow).remote_type ?? rawMeta.remote_type ?? null,
    salary_min: job.salary_min ?? null, salary_max: job.salary_max ?? null, salary_currency: job.salary_currency ?? null,
    salary_period: (job as QueryRow).salary_period ?? rawMeta.salary_period ?? null,
    salary_min_annualized: (job as QueryRow).salary_min_annualized ?? null,
    salary_max_annualized: (job as QueryRow).salary_max_annualized ?? null,
    employment_type: job.employment_type ?? null, seniority: job.seniority ?? null,
    visa_sponsorship: job.visa_sponsorship ?? false, tags: job.tags ?? [], source: job.source,
    published_at: job.published_at,
    candidate_country_codes: rawMeta.candidate_country_codes ?? [],
    timezone_restrictions: rawMeta.timezone_restrictions ?? [],
    source_attribution: sourceEnvelope.attribution ?? null,
    description_excerpt: String(job.description).slice(0, 5_000),
  });
  const rows = await sql.query(
    `WITH inserted AS (
       INSERT INTO applied_jobs (job_id,title,company,job_url,apply_url,status,tailored_notes,job_description,source,content_hash,job_snapshot)
       VALUES ($1,$2,$3,$4,(SELECT apply_url FROM jobs WHERE id=$1),$5,$6::jsonb,$7,$8,$9,$11::jsonb)
       ON CONFLICT DO NOTHING
       RETURNING id,status
     ), existing AS (
       SELECT id,status FROM applied_jobs
       WHERE (job_id=$1 OR job_url=$4 OR content_hash=$9)
         AND NOT EXISTS (SELECT 1 FROM inserted)
       ORDER BY CASE WHEN job_id=$1 THEN 0 WHEN job_url=$4 THEN 1 ELSE 2 END
       LIMIT 1
     ), updated AS (
       UPDATE applied_jobs a SET status=$5,tailored_notes=a.tailored_notes || $6::jsonb,
         job_snapshot=CASE WHEN a.job_snapshot='{}'::jsonb THEN $11::jsonb ELSE a.job_snapshot END,updated_at=NOW()
       FROM existing e WHERE a.id=e.id
       RETURNING a.id,e.status AS previous_status,a.status AS current_status
     ), chosen AS (
       SELECT id,NULL::varchar(32) AS previous_status,status AS current_status FROM inserted
       UNION ALL
       SELECT id,previous_status,current_status FROM updated
     ), job_changed AS (
       UPDATE jobs SET status='applied',updated_at=NOW() WHERE id=$1 RETURNING id
     ), logged AS (
       INSERT INTO application_events (job_id,applied_job_id,from_status,to_status,notes,metadata)
       SELECT $1,id,previous_status,current_status,$10,
         jsonb_build_object('job_url',$4,'content_hash',$9,'archive_permanent',TRUE)
       FROM chosen RETURNING event_id
     )
     SELECT id AS applied_job_id,current_status AS status,(SELECT COUNT(*) FROM logged) AS events_written
     FROM chosen`,
    [job.id, job.title, job.company, job.url, parsed.data.status, JSON.stringify(parsed.data.tailored_notes),
      job.description, job.source, contentHash, parsed.data.notes || null, jobSnapshot],
  );
  if (!rows[0]) return jsonResponse({ error: "Unable to preserve application history" }, 500);
  return jsonResponse({ ...rows[0], job_id: job.id, archived_permanently: true });
}

export async function handleSavedRemoval(request: Request): Promise<Response> {
  const path = new URL(request.url).pathname.replace(/\/+$/, "");
  const jobId = path.split("/").pop() || "";
  if (!/^[a-f0-9]{32}$/.test(jobId)) return jsonResponse({ error: "Invalid job_id" }, 400);
  const rows = await getSql().query(
    "DELETE FROM saved_jobs WHERE job_id=$1 RETURNING job_id", [jobId],
  );
  if (!rows[0]) return jsonResponse({ error: "Saved job not found" }, 404);
  return jsonResponse({ removed: true, job_id: jobId });
}

export async function handleJobs(request: Request): Promise<Response> {
  const params = new URL(request.url).searchParams;
  const limit = Math.min(100, Math.max(1, Number.parseInt(params.get("limit") || "50", 10) || 50));
  const offset = Math.min(10_000, Math.max(0, Number.parseInt(params.get("offset") || "0", 10) || 0));
  const minimumScore = Math.min(100, Math.max(0, Number.parseInt(params.get("min_score") || "0", 10) || 0));
  const status = params.get("status") || "";
  const allowedStatuses = new Set(["new", "matched", "low_score", "saved", "applied", "skipped", "archived"]);
  if (status && !allowedStatuses.has(status)) return jsonResponse({ error: "Invalid status filter" }, 400);
  const query = (params.get("q") || "").trim().slice(0, 200);
  const conditions = ["created_at >= NOW() - INTERVAL '7 days'", "match_score >= $1"];
  const values: unknown[] = [minimumScore];
  if (status) { values.push(status); conditions.push(`status=$${values.length}`); }
  if (query) {
    values.push(query);
    conditions.push(`search_document @@ websearch_to_tsquery('english',$${values.length})`);
  }
  const where = conditions.join(" AND ");
  const totalRows = await getSql().query(`SELECT COUNT(*)::integer AS total FROM jobs WHERE ${where}`, values);
  values.push(limit, offset);
  const jobs = await getSql().query(
    `SELECT id,title,company,url,apply_url,location,is_remote,remote_type,salary_min,salary_max,
       salary_currency,salary_period,salary_min_annualized,salary_max_annualized,tags,
       match_score,match_reasons,match_details,status,source,published_at,visa_sponsorship,
       employment_type,seniority,quality_score,quality_flags,role_fingerprint,
       raw_meta->'candidate_country_codes' AS candidate_country_codes,
       raw_meta->'timezone_restrictions' AS timezone_restrictions,
       raw_meta->'ooccupy_source'->'attribution' AS source_attribution,
       created_at,first_seen_at,last_seen_at
     FROM jobs WHERE ${where}
     ORDER BY match_score DESC,published_at DESC,created_at DESC
     LIMIT $${values.length - 1} OFFSET $${values.length}`, values,
  );
  return jsonResponse({ jobs, pagination: { total: Number(totalRows[0]?.total || 0), limit, offset }, filters: { min_score: minimumScore, status: status || null, query: query || null } });
}

export async function handleAssistantOverview(): Promise<Response> {
  const rows = await getSql().query(
    `SELECT
       (SELECT profile_version FROM candidate_profile WHERE id=1) AS profile_version,
       (SELECT COUNT(*)::integer FROM jobs WHERE created_at >= NOW()-INTERVAL '7 days') AS active_jobs,
       (SELECT COUNT(*)::integer FROM jobs WHERE created_at >= NOW()-INTERVAL '7 days' AND status IN ('new','low_score')) AS pending_jobs,
       (SELECT COUNT(*)::integer FROM saved_jobs) AS saved_jobs,
       (SELECT COUNT(*)::integer FROM applied_jobs) AS applications,
       (SELECT COUNT(*)::integer FROM tailored_documents) AS tailored_documents,
       (SELECT COUNT(*)::integer FROM job_qa) AS answered_questions,
       (SELECT MAX(started_at) FROM digest_runs) AS last_digest_at,
       EXISTS(SELECT 1 FROM candidate_resumes WHERE is_active=TRUE) AS has_active_resume`, [],
  );
  const providers = await getSql().query(
    "SELECT provider,consecutive_failures,circuit_open_until,last_success_at,average_latency_ms FROM ai_provider_health ORDER BY provider", [],
  );
  const sources = await getSql().query(
    "SELECT source,consecutive_failures,circuit_open_until,last_success_at,last_error FROM source_health ORDER BY source", [],
  );
  return jsonResponse({ overview: rows[0] || {}, ai_providers: providers, sources });
}
