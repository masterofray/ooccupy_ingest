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


import { jsonResponse } from "../auth.js";
import { getSql } from "../db.js";
import { errorResponse, type QueryRow } from "./shared.js";

export async function handleAnalytics(): Promise<Response> {
  const sql = getSql();
  const [totals, applications, funnel, sources, quality, calendar] = await Promise.all([
    sql.query(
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

export async function handleExport(request: Request): Promise<Response> {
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
