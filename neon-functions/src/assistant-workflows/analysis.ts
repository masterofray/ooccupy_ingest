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


import { assessJob, type CandidateProfile, type JobForMatch } from "../assistant-matching/index.js";
import { jsonResponse } from "../auth.js";
import { getSql } from "../db.js";
import { compareSchema, identityDecisionSchema } from "../assistant-workflow-schema.js";
import { errorResponse, JOB_COLUMNS, readBody, type QueryRow } from "./shared.js";

export async function handleCompare(request: Request): Promise<Response> {
  const parsed = compareJobsSchema.safeParse(await readBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid comparison", details: parsed.error.flatten() }, 400);
  const sql = getSql();
  const [jobs, profiles] = await Promise.all([
    sql.query(`SELECT ${JOB_COLUMNS} FROM jobs WHERE id=ANY($1::varchar[])`, [parsed.data.job_ids]),
    sql.query("SELECT * FROM candidate_profile WHERE id=1", []),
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
  const saved = await sql.query(
    `INSERT INTO job_comparison_runs (profile_version,job_ids,results)
     VALUES ($1,$2::varchar[],$3::jsonb) RETURNING comparison_id`,
    [profileVersion, parsed.data.job_ids, JSON.stringify(resultPayload)],
  );
  return jsonResponse({ comparison_id: saved[0]?.comparison_id, profile_version: profileVersion, ...resultPayload });
}


export async function handleIdentityReview(request: Request, path: string): Promise<Response> {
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

export async function handleAssistantSourceQuality(request: Request): Promise<Response> {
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
