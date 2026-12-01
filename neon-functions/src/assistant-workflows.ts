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


import { assessJob, type CandidateProfile, type JobForMatch } from "./assistant-matching.js";
import { jsonResponse } from "./auth.js";
import { getSql } from "./db.js";
import {
  compareJobsSchema,
  identityReviewSchema,
  interviewCreateSchema,
  interviewUpdateSchema,
  reminderCreateSchema,
  reminderUpdateSchema,
} from "./assistant-workflow-schema.js";

type QueryRow = Record<string, unknown>;
const JOB_COLUMNS = "id,title,company,title_norm,company_norm,location,is_remote,salary_min,salary_max,salary_currency,salary_period,salary_min_annualized,salary_max_annualized,remote_type,tags,visa_sponsorship,employment_type,seniority,url,apply_url,raw_meta,source,published_at,description,content_hash";

async function readBody(request: Request): Promise<unknown> {
  try {
    return await request.json() as unknown;
  } catch {
    return null;
  }
}

function errorResponse(message: string, status = 400): Response {
  return jsonResponse({ error: message }, status);
}

async function handleInterviews(request: Request, path: string): Promise<Response> {
  const sql = getSql();
  if (path.endsWith("/assistant/interviews")) {
    if (request.method === "GET") {
      const params = new URL(request.url).searchParams;
      const upcomingOnly = params.get("upcoming_only") !== "false";
      const rows = await sql.query(
        `SELECT interview_id,job_id,company,role,scheduled_at,timezone,meeting_url,status,notes,created_at,updated_at
         FROM interviews WHERE ($1::boolean=FALSE OR (status='scheduled' AND scheduled_at >= NOW()))
         ORDER BY scheduled_at ASC LIMIT 200`, [upcomingOnly],
      );
      return jsonResponse({ interviews: rows });
    }
    if (request.method !== "POST") return errorResponse("Method not allowed", 405);
    const parsed = interviewCreateSchema.safeParse(await readBody(request));
    if (!parsed.success) return jsonResponse({ error: "Invalid interview", details: parsed.error.flatten() }, 400);
    const value = parsed.data;
    const rows = await sql.query(
      `INSERT INTO interviews (job_id,company,role,scheduled_at,timezone,meeting_url,notes)
       VALUES ($1,$2,$3,$4::timestamptz,$5,$6,$7)
       RETURNING interview_id,job_id,company,role,scheduled_at,timezone,meeting_url,status,notes,created_at`,
      [value.job_id ?? null, value.company, value.role, value.scheduled_at, value.timezone, value.meeting_url ?? null, value.notes],
    );
    return jsonResponse({ interview: rows[0] }, 201);
  }
  const id = path.split("/").pop() || "";
  if (!/^[0-9a-f-]{36}$/i.test(id)) return errorResponse("Invalid interview_id");
  if (request.method === "PUT") {
    const parsed = interviewUpdateSchema.safeParse(await readBody(request));
    if (!parsed.success) return jsonResponse({ error: "Invalid interview update", details: parsed.error.flatten() }, 400);
    const value = parsed.data;
    const rows = await sql.query(
      `UPDATE interviews SET status=COALESCE($2,status),scheduled_at=COALESCE($3::timestamptz,scheduled_at),
         timezone=COALESCE($4,timezone),meeting_url=CASE WHEN $5::boolean THEN $6 ELSE meeting_url END,
         notes=COALESCE($7,notes),updated_at=NOW()
       WHERE interview_id=$1::uuid
       RETURNING interview_id,job_id,company,role,scheduled_at,timezone,meeting_url,status,notes,updated_at`,
      [id, value.status ?? null, value.scheduled_at ?? null, value.timezone ?? null,
        Object.prototype.hasOwnProperty.call(value, "meeting_url"), value.meeting_url ?? null, value.notes ?? null],
    );
    return rows[0] ? jsonResponse({ interview: rows[0] }) : errorResponse("Interview not found", 404);
  }
  if (request.method === "DELETE") {
    const rows = await sql.query("UPDATE interviews SET status='cancelled',updated_at=NOW() WHERE interview_id=$1::uuid RETURNING interview_id,status", [id]);
    return rows[0] ? jsonResponse({ interview: rows[0] }) : errorResponse("Interview not found", 404);
  }
  return errorResponse("Method not allowed", 405);
}

async function handleReminders(request: Request, path: string): Promise<Response> {
  const sql = getSql();
  if (path.endsWith("/assistant/reminders")) {
    if (request.method === "GET") {
      const includeDone = new URL(request.url).searchParams.get("include_done") === "true";
      const rows = await sql.query(
        `SELECT reminder_id,job_id,title,message,due_at,timezone,status,created_at,updated_at
         FROM reminders WHERE ($1::boolean=TRUE OR status='pending')
         ORDER BY due_at ASC LIMIT 300`, [includeDone],
      );
      return jsonResponse({ reminders: rows });
    }
    if (request.method !== "POST") return errorResponse("Method not allowed", 405);
    const parsed = reminderCreateSchema.safeParse(await readBody(request));
    if (!parsed.success) return jsonResponse({ error: "Invalid reminder", details: parsed.error.flatten() }, 400);
    const value = parsed.data;
    const rows = await sql.query(
      `INSERT INTO reminders (job_id,title,message,due_at,timezone)
       VALUES ($1,$2,$3,$4::timestamptz,$5)
       RETURNING reminder_id,job_id,title,message,due_at,timezone,status,created_at`,
      [value.job_id ?? null, value.title, value.message, value.due_at, value.timezone],
    );
    return jsonResponse({ reminder: rows[0] }, 201);
  }
  const id = path.split("/").pop() || "";
  if (!/^[0-9a-f-]{36}$/i.test(id)) return errorResponse("Invalid reminder_id");
  if (request.method !== "PUT") return errorResponse("Method not allowed", 405);
  const parsed = reminderUpdateSchema.safeParse(await readBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid reminder update", details: parsed.error.flatten() }, 400);
  const rows = await sql.query(
    `UPDATE reminders SET status=$2,updated_at=NOW() WHERE reminder_id=$1::uuid
     RETURNING reminder_id,job_id,title,message,due_at,timezone,status,updated_at`,
    [id, parsed.data.status],
  );
  return rows[0] ? jsonResponse({ reminder: rows[0] }) : errorResponse("Reminder not found", 404);
}

async function handleCompare(request: Request): Promise<Response> {
  const parsed = compareJobsSchema.safeParse(await readBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid comparison", details: parsed.error.flatten() }, 400);
  const sql = getSql();
  const [jobs, profiles] = await Promise.all([
    sql.query<QueryRow>(`SELECT ${JOB_COLUMNS} FROM jobs WHERE id=ANY($1::varchar[])`, [parsed.data.job_ids]),
    sql.query<QueryRow>("SELECT * FROM candidate_profile WHERE id=1", []),
  ]);
  if (jobs.length !== parsed.data.job_ids.length) {
    const found = new Set(jobs.map((job) => String(job.id)));
    return jsonResponse({ error: "One or more jobs were not found", missing_job_ids: parsed.data.job_ids.filter((id) => !found.has(id)) }, 404);
  }
  const profile = profiles[0] as (CandidateProfile & QueryRow) | undefined;
  if (!profile) return errorResponse("Candidate profile is not configured", 409);
  const items = jobs.map((job) => {
    const assessment = assessJob(profile, job as JobForMatch);
    return {
      job_id: job.id,
      title: job.title,
      company: job.company,
      location: job.location,
      remote_type: (job.raw_meta as Record<string, unknown> | undefined)?.remote_type || (job.is_remote ? "remote" : "onsite"),
      salary: {
        minimum: job.salary_min, maximum: job.salary_max, currency: job.salary_currency,
        period: job.salary_period ?? (job.raw_meta as Record<string, unknown> | undefined)?.salary_period ?? null,
        annualized_minimum: job.salary_min_annualized ?? null,
        annualized_maximum: job.salary_max_annualized ?? null,
        annualized_currency: job.salary_currency,
      },
      employment_type: job.employment_type,
      source: job.source,
      apply_url: job.apply_url || job.url,
      assessment: {
        score: assessment.score,
        breakdown: assessment.breakdown,
        strengths: assessment.strengths,
        gaps: assessment.gaps,
        blockers: assessment.blockers,
      },
    };
  }).sort((left, right) => right.assessment.score - left.assessment.score);
  const profileVersion = Number(profile.profile_version || 1);
  const resultPayload = { items, note: "Salary amounts are shown in their source currencies. No foreign-exchange conversion is applied." };
  const saved = await sql.query<{ comparison_id: string }>(
    `INSERT INTO job_comparison_runs (profile_version,job_ids,results)
     VALUES ($1,$2::varchar[],$3::jsonb) RETURNING comparison_id`,
    [profileVersion, parsed.data.job_ids, JSON.stringify(resultPayload)],
  );
  return jsonResponse({ comparison_id: saved[0]?.comparison_id, profile_version: profileVersion, ...resultPayload });
}


async function handleIdentityReview(request: Request, path: string): Promise<Response> {
  const sql = getSql();
  if (path.endsWith("/assistant/identity-review")) {
    if (request.method !== "GET") return errorResponse("Method not allowed", 405);
    const params = new URL(request.url).searchParams;
    const status = params.get("status") || "review";
    if (!(["review", "confirmed", "dismissed", "all"] as string[]).includes(status)) {
      return errorResponse("status must be review, confirmed, dismissed, or all");
    }
    const parsedLimit = Number(params.get("limit") || 50);
    const limit = Number.isFinite(parsedLimit) ? Math.max(1, Math.min(200, Math.trunc(parsedLimit))) : 50;
    const rows = await sql.query(
      `SELECT identity_candidate_id,job_id_a,job_id_b,source_a,source_b,confidence,reasons,
              snapshot_a,snapshot_b,status,reviewed_at,reviewer_note,created_at
       FROM job_identity_candidates
       WHERE ($1::varchar='all' OR status=$1)
       ORDER BY CASE WHEN status='review' THEN 0 ELSE 1 END,confidence DESC,created_at DESC
       LIMIT $2`, [status, limit],
    );
    return jsonResponse({ candidates: rows, status, limit, review_only: true });
  }
  const idText = path.split("/").pop() || "";
  if (!/^\d{1,18}$/.test(idText)) return errorResponse("Invalid identity_candidate_id");
  if (request.method !== "PUT") return errorResponse("Method not allowed", 405);
  const parsed = identityReviewSchema.safeParse(await readBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid identity review", details: parsed.error.flatten() }, 400);
  const rows = await sql.query(
    `UPDATE job_identity_candidates SET status=$2,reviewer_note=$3,
       reviewed_at=CASE WHEN $2='review' THEN NULL ELSE NOW() END
     WHERE identity_candidate_id=$1::bigint
     RETURNING identity_candidate_id,job_id_a,job_id_b,source_a,source_b,confidence,status,reviewed_at,reviewer_note`,
    [idText, parsed.data.status, parsed.data.reviewer_note],
  );
  return rows[0] ? jsonResponse({ candidate: rows[0], no_merge_performed: true }) : errorResponse("Identity candidate not found", 404);
}

async function handleAssistantSourceQuality(request: Request): Promise<Response> {
  if (request.method !== "GET") return errorResponse("Method not allowed", 405);
  const params = new URL(request.url).searchParams;
  const source = params.get("source")?.trim().slice(0, 100) || null;
  const value = Number(params.get("limit") || 30);
  const limit = Number.isFinite(value) ? Math.max(1, Math.min(100, Math.trunc(value))) : 30;
  const rows = await getSql().query(
    `SELECT quality_run_id,ingestion_run_id,source,items_received,items_valid,items_rejected,
            average_quality_score,issue_counts,schema_signature,drift_state,created_at
     FROM source_quality_runs WHERE ($1::varchar IS NULL OR source=$1)
     ORDER BY created_at DESC LIMIT $2`, [source, limit],
  );
  return jsonResponse({ source, limit, runs: rows });
}

async function handleAnalytics(): Promise<Response> {
  const sql = getSql();
  const [totals, applications, funnel, sources, quality, calendar] = await Promise.all([
    sql.query<QueryRow>(
      `SELECT (SELECT COUNT(*)::integer FROM jobs WHERE created_at >= NOW()-INTERVAL '30 days') AS jobs_30d,
       (SELECT COUNT(*)::integer FROM saved_jobs) AS saved_jobs,
       (SELECT COUNT(*)::integer FROM applied_jobs) AS applications,
       (SELECT COUNT(*)::integer FROM digest_runs WHERE started_at >= NOW()-INTERVAL '30 days') AS digests_30d,
       (SELECT ROUND(AVG(score))::integer FROM job_match_assessments WHERE created_at >= NOW()-INTERVAL '30 days') AS avg_match_score`, [],
    ),
    sql.query("SELECT status,COUNT(*)::integer AS count FROM applied_jobs GROUP BY status ORDER BY count DESC", []),
    sql.query("SELECT to_status AS status,COUNT(*)::integer AS count FROM application_events WHERE created_at >= NOW()-INTERVAL '90 days' GROUP BY to_status ORDER BY count DESC", []),
    sql.query("SELECT source,COUNT(*)::integer AS jobs,MAX(last_seen_at) AS last_seen FROM jobs WHERE created_at >= NOW()-INTERVAL '30 days' GROUP BY source ORDER BY jobs DESC", []),
    sql.query(
      `SELECT source,COUNT(*)::integer AS runs,ROUND(AVG(average_quality_score),1) AS average_quality,
       SUM(items_received)::integer AS items_received,SUM(items_rejected)::integer AS items_rejected
       FROM source_quality_runs WHERE created_at >= NOW()-INTERVAL '30 days'
       GROUP BY source ORDER BY average_quality ASC NULLS LAST`, [],
    ),
    sql.query(
      `SELECT (SELECT COUNT(*)::integer FROM interviews WHERE status='scheduled' AND scheduled_at >= NOW()) AS upcoming_interviews,
       (SELECT COUNT(*)::integer FROM reminders WHERE status='pending' AND due_at < NOW()) AS overdue_reminders,
       (SELECT COUNT(*)::integer FROM reminders WHERE status='pending' AND due_at >= NOW() AND due_at < NOW()+INTERVAL '7 days') AS reminders_7d`, [],
    ),
  ]);
  return jsonResponse({ generated_at: new Date().toISOString(), window_days: 30, totals: totals[0] || {},
    application_status: applications, application_events_90d: funnel, jobs_by_source: sources,
    source_quality_30d: quality, calendar: calendar[0] || {} });
}

async function handleExport(request: Request): Promise<Response> {
  const includeResume = new URL(request.url).searchParams.get("include_resume") === "true";
  const includeMaterials = new URL(request.url).searchParams.get("include_materials") === "true";
  const sql = getSql();
  const [profile, facts, resumes, savedJobs, applications, events, interviews, reminders, materials] = await Promise.all([
    sql.query("SELECT * FROM candidate_profile WHERE id=1", []),
    sql.query("SELECT fact_key,fact_value,category,source,user_confirmed,sensitive,updated_at FROM profile_facts ORDER BY category,fact_key", []),
    sql.query(includeResume
      ? "SELECT version,filename,content_type,content_text,content_hash,is_active,created_at FROM candidate_resumes ORDER BY version DESC"
      : "SELECT version,filename,content_type,content_hash,is_active,created_at FROM candidate_resumes ORDER BY version DESC", []),
    sql.query("SELECT * FROM saved_jobs ORDER BY saved_at DESC", []),
    sql.query("SELECT * FROM applied_jobs ORDER BY applied_at DESC", []),
    sql.query("SELECT * FROM application_events ORDER BY created_at DESC LIMIT 5000", []),
    sql.query("SELECT * FROM interviews ORDER BY scheduled_at DESC", []),
    sql.query("SELECT * FROM reminders ORDER BY due_at DESC", []),
    sql.query(includeMaterials
      ? "SELECT document_id,job_id,kind,content,content_hash,provider,model,created_at FROM tailored_documents ORDER BY created_at DESC"
      : "SELECT document_id,job_id,kind,content_hash,provider,model,created_at FROM tailored_documents ORDER BY created_at DESC", []),
  ]);
  const bundle = {
    exported_at: new Date().toISOString(),
    format_version: "1.0",
    options: { include_resume: includeResume, include_materials: includeMaterials },
    profile: profile[0] || null,
    profile_facts: facts,
    resumes,
    saved_jobs: savedJobs,
    applications,
    application_events: events,
    interviews,
    reminders,
    tailored_documents: materials,
  };
  const date = new Date().toISOString().slice(0, 10);
  return new Response(JSON.stringify(bundle, null, 2), {
    status: 200,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "content-disposition": `attachment; filename="ooccupy-candidate-export-${date}.json"`,
      "cache-control": "no-store",
    },
  });
}

/** Routes for comparison, calendar, analytics and private candidate-data portability. */
export async function handleAssistantWorkflows(request: Request, path: string): Promise<Response | null> {
  if (path.endsWith("/assistant/compare") && request.method === "POST") return handleCompare(request);
  if (path.endsWith("/assistant/identity-review") || path.includes("/assistant/identity-review/")) return handleIdentityReview(request, path);
  if (path.endsWith("/assistant/source-quality")) return handleAssistantSourceQuality(request);
  if (path.endsWith("/assistant/analytics") && request.method === "GET") return handleAnalytics();
  if (path.endsWith("/assistant/export") && request.method === "GET") return handleExport(request);
  if (path.endsWith("/assistant/interviews") || path.includes("/assistant/interviews/")) return handleInterviews(request, path);
  if (path.endsWith("/assistant/reminders") || path.includes("/assistant/reminders/")) return handleReminders(request, path);
  return null;
}
