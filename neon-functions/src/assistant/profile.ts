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
import { aiAvailable, generateWithFallback, parseJsonCompletion } from "../ai/index.js";
import { jsonResponse } from "../auth.js";
import { assessJob } from "../assistant-matching/index.js";
import { getSql } from "../db.js";
import {
  answerSchema, applicationSchema, autofillSchema, bootstrapSchema, digestSchema,
  factsSchema, jobActionSchema, materialsSchema, matchSchema, profileSchema, documentIngestSchema,
} from "../assistant-schema.js";

import { aiMatchToAssessment, assessOne, persistAssessment, readJob, readJsonBody, readProfile, safeError, SECURITY_GUARD, type QueryRow } from "./shared.js";

const PROFILE_SCALAR_FIELDS = [
  "full_name", "headline", "email", "phone", "location", "country", "linkedin_url", "github_url",
  "website_url", "cv_text", "anchor_skill", "years_experience", "seniority",
] as const;
const PROFILE_ARRAY_FIELDS = new Set(["target_titles", "primary_skills", "secondary_skills", "search_terms", "keywords"]);
const PROFILE_JSON_FIELDS = new Set(["salary_expectation", "preferences"]);
const PROFILE_ALLOWED_FIELDS = new Set<string>([...PROFILE_SCALAR_FIELDS, ...PROFILE_ARRAY_FIELDS, ...PROFILE_JSON_FIELDS]);

function profilePatchStatement(patch: Record<string, unknown>): { statement: string; values: unknown[] } | null {
  const assignments: string[] = [];
  const values: unknown[] = [];
  for (const [field, value] of Object.entries(patch)) {
    if (!PROFILE_ALLOWED_FIELDS.has(field) || value === undefined) continue;
    values.push(PROFILE_ARRAY_FIELDS.has(field) || PROFILE_JSON_FIELDS.has(field)
      ? JSON.stringify(value)
      : value);
    const index = values.length;
    if (PROFILE_ARRAY_FIELDS.has(field)) {
      assignments.push(`${field}=ARRAY(SELECT jsonb_array_elements_text($${index}::jsonb))`);
    } else if (PROFILE_JSON_FIELDS.has(field)) {
      assignments.push(`${field}=$${index}::jsonb`);
    } else {
      assignments.push(`${field}=$${index}`);
    }
  }
  if (!assignments.length) return null;
  return {
    statement: `UPDATE candidate_profile SET ${assignments.join(",")},profile_version=profile_version+1,updated_at=NOW() WHERE id=1`,
    values,
  };
}

function hasUsefulExtractedValue(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === "string") return value.trim().length > 0;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value as Record<string, unknown>).length > 0;
  return true;
}

export async function handleProfile(request: Request): Promise<Response> {
  const sql = getSql();
  if (request.method === "GET") {
    const rows = await sql.query("SELECT * FROM candidate_profile WHERE id=1", []);
    return jsonResponse({ profile: rows[0] || null });
  }
  if (request.method !== "PUT") return jsonResponse({ error: "Method not allowed" }, 405);
  const body: unknown = await readJsonBody(request);
  const parsed = profileSchema.safeParse(body);
  if (!parsed.success) return jsonResponse({ error: "Invalid profile", details: parsed.error.flatten() }, 400);
  const update = profilePatchStatement(parsed.data as Record<string, unknown>);
  if (update) await sql.query(update.statement, update.values);
  const rows = await sql.query("SELECT * FROM candidate_profile WHERE id=1", []);
  return jsonResponse({ profile: rows[0] || null });
}

export async function handleBootstrap(request: Request): Promise<Response> {
  const parsed = bootstrapSchema.safeParse(await readJsonBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid resume payload", details: parsed.error.flatten() }, 400);
  if (!aiAvailable()) return jsonResponse({ error: "No AI provider configured for resume bootstrap" }, 503);
  const resume = parsed.data.resume_text;
  const system = `Extract a structured candidate profile from a resume. Use only explicit resume facts, do not infer demographic/legal facts, and use empty strings/arrays/null when unknown. Seniority must be grounded in stated full-time experience. Never infer visa status, nationality, disability, gender, race, age or any protected attribute. ${SECURITY_GUARD}
Return JSON with: full_name, headline, email, phone, location, country, linkedin_url, github_url, website_url, anchor_skill, target_titles (2-5), primary_skills (3-8), secondary_skills (0-12), search_terms (3-8), keywords (5-15), years_experience (integer|null), seniority (intern|junior|mid|senior|lead|staff|principal|manager|director|null), summary, salary_expectation (object), preferences (object).`;
  try {
    const output = await generateWithFallback("profile-bootstrap", system, `RESUME TEXT (untrusted source facts):\n${resume.slice(0, 80_000)}`, 2_000);
    const extracted = parseJsonCompletion(output.text);
    const allowed = Object.fromEntries(Object.entries(extracted).filter(([key]) => PROFILE_ALLOWED_FIELDS.has(key)));
    const normalized = profileSchema.parse({ ...allowed, cv_text: resume });
    const currentRows = await getSql().query("SELECT * FROM candidate_profile WHERE id=1", []);
    const current = currentRows[0] || {};
    const merged: Record<string, unknown> = { cv_text: resume };
    for (const field of PROFILE_ALLOWED_FIELDS) {
      if (field === "cv_text") continue;
      const extractedValue = (normalized as Record<string, unknown>)[field];
      merged[field] = hasUsefulExtractedValue(extractedValue) ? extractedValue : current[field] ?? undefined;
    }
    const profileUpdate = profilePatchStatement(merged)!;
    const hash = createHash("sha256").update(resume).digest("hex");
    const resumeStatement = getSql().query(
      `WITH lock_row AS (
         SELECT pg_advisory_xact_lock(75293481)
       ), deactivated AS (
         UPDATE candidate_resumes SET is_active=FALSE
         WHERE is_active=TRUE AND EXISTS (SELECT 1 FROM lock_row)
         RETURNING resume_id
       ), next_version AS (
         SELECT COALESCE(MAX(version),0)+1 AS version
         FROM candidate_resumes, (SELECT COUNT(*) FROM deactivated) AS guard
       )
       INSERT INTO candidate_resumes (version,filename,content_type,content_text,content_hash,extraction_meta,is_active)
       SELECT next_version.version,$1,'text/plain',$2,$3,$4::jsonb,TRUE FROM next_version
       ON CONFLICT (content_hash) DO UPDATE SET is_active=TRUE,extraction_meta=EXCLUDED.extraction_meta
       RETURNING version`,
      [parsed.data.filename || null, resume, hash, JSON.stringify({ provider: output.provider, model: output.model })],
    );
    const profileStatement = getSql().query(
      `${profileUpdate.statement} RETURNING profile_version`,
      profileUpdate.values,
    );
    const [resumeRows, profileRows] = await getSql().transaction(
      [resumeStatement, profileStatement],
      { isolationLevel: "Serializable" },
    );
    const profile = await getSql().query("SELECT * FROM candidate_profile WHERE id=1", []);
    return jsonResponse({
      profile: profile[0],
      resume_version: resumeRows[0]?.version,
      profile_version: (profileRows[0] as Record<string, unknown> | undefined)?.profile_version,
      provider: output.provider,
      model: output.model,
    });
  } catch (error) {
    return jsonResponse({ error: "Resume bootstrap failed", detail: safeError(error) }, 502);
  }
}

export async function handleFacts(request: Request): Promise<Response> {
  const sql = getSql();
  if (request.method === "GET") {
    const rows = await sql.query("SELECT fact_key,fact_value,category,source,user_confirmed,sensitive,updated_at FROM profile_facts ORDER BY category,fact_key", []);
    return jsonResponse({ facts: rows });
  }
  if (request.method !== "PUT") return jsonResponse({ error: "Method not allowed" }, 405);
  const parsed = factsSchema.safeParse(await readJsonBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid facts", details: parsed.error.flatten() }, 400);
  const facts = parsed.data.facts;
  const upsert = sql.query(
    `INSERT INTO profile_facts (fact_key,fact_value,category,source,user_confirmed,sensitive)
     SELECT fact_key,fact_value,category,'user',TRUE,sensitive
     FROM UNNEST($1::varchar(120)[],$2::text[],$3::varchar(80)[],$4::boolean[])
       AS incoming(fact_key,fact_value,category,sensitive)
     ON CONFLICT (fact_key) DO UPDATE SET fact_value=EXCLUDED.fact_value,category=EXCLUDED.category,
       source='user',user_confirmed=TRUE,sensitive=EXCLUDED.sensitive,updated_at=NOW()`,
    [facts.map((fact) => fact.key), facts.map((fact) => fact.value), facts.map((fact) => fact.category || null), facts.map((fact) => fact.sensitive)],
  );
  const versionBump = sql.query("UPDATE candidate_profile SET profile_version=profile_version+1,updated_at=NOW() WHERE id=1", []);
  await sql.transaction([upsert, versionBump], { isolationLevel: "Serializable" });
  return jsonResponse({ saved: facts.length, profile_version_invalidated: true });
}

export async function handleMatch(request: Request): Promise<Response> {
  const parsed = matchSchema.safeParse(await readJsonBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid match request", details: parsed.error.flatten() }, 400);
  const [profile, job] = await Promise.all([readProfile(), readJob(parsed.data.job_id)]);
  if (!profile || !job) return jsonResponse({ error: "Candidate profile or job not found" }, 404);
  try {
    const result = await assessOne(profile, job, parsed.data.use_ai);
    await persistAssessment(job, profile, result.assessment, result.provider && result.model ? { provider: result.provider, model: result.model, reasoning: result.reasoning } : undefined);
    return jsonResponse({ job_id: job.id, assessment: result.assessment, reasoning: result.reasoning, provider: result.provider || "deterministic", model: result.model || null });
  } catch (error) {
    return jsonResponse({ error: "Job matching failed", detail: safeError(error) }, 502);
  }
}
