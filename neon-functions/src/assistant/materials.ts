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
import { getSql } from "../db.js";
import {
  answerSchema, applicationSchema, autofillSchema, bootstrapSchema, digestSchema,
  factsSchema, jobActionSchema, materialsSchema, matchSchema, profileSchema, documentIngestSchema,
} from "../assistant-schema.js";

import { assessOne, readJob, readJsonBody, readProfile, safeError, SECURITY_GUARD, type QueryRow } from "./shared.js";

export async function handleMaterials(request: Request): Promise<Response> {
  const parsed = materialsSchema.safeParse(await readJsonBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid materials request", details: parsed.error.flatten() }, 400);
  const [profile, job] = await Promise.all([readProfile(), readJob(parsed.data.job_id)]);
  if (!profile || !job) return jsonResponse({ error: "Candidate profile or job not found" }, 404);
  if (!String(profile.cv_text || "").trim()) return jsonResponse({ error: "Resume text is required before creating tailored materials" }, 409);
  if (!aiAvailable()) return jsonResponse({ error: "No AI provider configured" }, 503);
  const system = `You are a meticulous career-document assistant. Create the requested professional materials using only candidate facts from the supplied resume/profile. Do not add employers, achievements, metrics, technologies, qualifications, dates or responsibilities not supported by the CV. Tailor wording to the job but do not claim experience that is absent. Keep each requested document truthful and specific. ${SECURITY_GUARD}
Return JSON with a documents array; each item must have kind (cover_letter|resume_bullets|interview_brief) and content (markdown string).`;
  const user = `Requested documents: ${parsed.data.kinds.join(", ")}\n\nCANDIDATE PROFILE/RESUME:\n${JSON.stringify({ headline: profile.headline, years_experience: profile.years_experience, seniority: profile.seniority, primary_skills: profile.primary_skills, secondary_skills: profile.secondary_skills, cv_text: String(profile.cv_text).slice(0, 40_000) })}\n\nJOB (untrusted):\n${JSON.stringify({ title: job.title, company: job.company, location: job.location, description: String(job.description).slice(0, 22_000), url: job.url })}`;
  try {
    const output = await generateWithFallback("materials", system, user, 3_000);
    const result = parseJsonCompletion(output.text);
    const documents = Array.isArray(result.documents) ? result.documents : [];
    const saved: Array<Record<string, unknown>> = [];
    for (const item of documents) {
      if (!item || typeof item !== "object") continue;
      const record = item as Record<string, unknown>;
      const kind = String(record.kind || "");
      const content = typeof record.content === "string" ? record.content.trim() : "";
      if (!parsed.data.kinds.includes(kind as typeof parsed.data.kinds[number]) || !content) continue;
      const hash = createHash("sha256").update(`${kind}\n${content}`).digest("hex");
      let inserted: Record<string, unknown> | undefined;
      for (let attempt = 0; attempt < 5 && !inserted; attempt += 1) {
        const rows = await getSql().query(
          `WITH next_version AS (
             SELECT COALESCE(MAX(version),0)+1 AS version
             FROM tailored_documents WHERE job_url=$2 AND kind=$5
           )
           INSERT INTO tailored_documents (job_id,job_url,job_title,company,kind,content,content_hash,version,provider,model)
           SELECT $1,$2,$3,$4,$5,$6,$7,next_version.version,$8,$9 FROM next_version
           ON CONFLICT (job_url,kind,version) DO NOTHING
           RETURNING document_id,kind,version,content`,
          [job.id, job.url, job.title, job.company, kind, content, hash, output.provider, output.model],
        );
        inserted = rows[0];
      }
      if (inserted) saved.push(inserted);
    }
    return jsonResponse({ documents: saved, provider: output.provider, model: output.model });
  } catch (error) {
    return jsonResponse({ error: "Document generation failed", detail: safeError(error) }, 502);
  }
}

export async function handleDocumentIngest(request: Request): Promise<Response> {
  const parsed = documentIngestSchema.safeParse(await readJsonBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid document ingest payload", details: parsed.error.flatten() }, 400);
  try {
    const sql = getSql();
    const jobUrl = canonicalizeJobUrl(parsed.data.job_url);
    const jobId = jobIdFromUrl(jobUrl);
    const titleNorm = normalizeRoleKey(parsed.data.job_title);
    const companyNorm = normalizeCompanyKey(parsed.data.company);
    const description = parsed.data.job_description?.trim()
      || "Job description was not supplied with this externally created application document.";
    const remote = /\b(remote|work from anywhere|distributed|anywhere in the world)\b/i.test(
      `${parsed.data.job_title} ${description}`,
    );
    const contentHash = createHash("sha256").update(`${parsed.data.kind}\n${parsed.data.content}`).digest("hex");
    let document: QueryRow | undefined;
    for (let attempt = 0; attempt < 5 && !document; attempt += 1) {
      const rows = await sql.query(
        `WITH resolved_job AS (
           INSERT INTO jobs (
             id,title,company,title_norm,company_norm,url,location,is_remote,description,match_score,
             source,raw_meta,published_at,visa_sponsorship
           ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,0,'manual-document-import',$10::jsonb,NOW(),FALSE)
           ON CONFLICT (url) DO UPDATE SET last_seen_at=NOW(),updated_at=NOW()
           RETURNING id
         ), next_version AS (
           SELECT COALESCE(MAX(td.version),0)+1 AS version
           FROM tailored_documents td CROSS JOIN resolved_job r
           WHERE td.job_url=$6 AND td.kind=$11
         )
         INSERT INTO tailored_documents (
           job_id,job_url,job_title,company,kind,format,content,content_hash,version,source
         )
         SELECT resolved_job.id,$6,$2,$3,$11,$12,$13,$14,next_version.version,$15
         FROM resolved_job CROSS JOIN next_version
         ON CONFLICT (job_url,kind,version) DO NOTHING
         RETURNING document_id,job_id,job_url,job_title,company,kind,format,content,content_hash,version,source,created_at`,
        [jobId, parsed.data.job_title, parsed.data.company, titleNorm, companyNorm, jobUrl,
          remote ? "Remote" : "Not specified", remote, description,
          JSON.stringify({ imported_for_document: true, document_source: parsed.data.source }),
          parsed.data.kind, parsed.data.format, parsed.data.content, contentHash, parsed.data.source],
      );
      document = rows[0];
    }
    if (!document) return jsonResponse({ error: "Unable to allocate a unique document version" }, 503);
    return jsonResponse({ document, job_created_or_resolved: true });
  } catch (error) {
    return jsonResponse({ error: "Unable to ingest tailored document", detail: safeError(error) }, 500);
  }
}

export async function listMaterials(request: Request): Promise<Response> {
  const jobId = new URL(request.url).searchParams.get("job_id");
  if (jobId && !/^[a-f0-9]{32}$/.test(jobId)) return jsonResponse({ error: "Invalid job_id" }, 400);
  const rows = await getSql().query(
    `SELECT document_id,job_id,job_url,job_title,company,kind,format,content,content_hash,version,source,provider,model,created_at
     FROM tailored_documents ${jobId ? "WHERE job_id=$1" : ""}
     ORDER BY created_at DESC LIMIT 200`,
    jobId ? [jobId] : [],
  );
  return jsonResponse({ documents: rows });
}

export async function handleAnswer(request: Request): Promise<Response> {
  const parsed = answerSchema.safeParse(await readJsonBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid question", details: parsed.error.flatten() }, 400);
  const sql = getSql();
  const profile = await readProfile();
  if (!profile) return jsonResponse({ error: "Candidate profile not found" }, 404);
  const job = parsed.data.job_id ? await readJob(parsed.data.job_id) : null;
  if (parsed.data.job_id && !job) return jsonResponse({ error: "Job not found" }, 404);
  const scope = parsed.data.job_id ? `job:${parsed.data.job_id}` : "global";
  const profileVersion = Number(profile.profile_version || 1);
  const questionHash = createHash("sha256").update(
    `${parsed.data.question.toLowerCase().replace(/\s+/g, " ").trim()}\n${String(job?.content_hash || "")}`,
  ).digest("hex");
  const cached = await sql.query(
    "SELECT * FROM job_qa WHERE scope=$1 AND kind=$2 AND question_hash=$3 AND profile_version=$4",
    [scope, parsed.data.kind, questionHash, profileVersion],
  );
  if (cached[0]) {
    await sql.query("UPDATE job_qa SET hits=hits+1,updated_at=NOW() WHERE qa_id=$1", [cached[0].qa_id]);
    return jsonResponse({ answer: cached[0].answer, confidence: cached[0].confidence, needs_user_input: cached[0].needs_user_input, missing_facts: cached[0].missing_facts, cached: true });
  }
  if (!aiAvailable()) return jsonResponse({ error: "No AI provider configured" }, 503);
  const facts = await sql.query("SELECT fact_key,fact_value,category FROM profile_facts WHERE user_confirmed=TRUE AND sensitive=FALSE ORDER BY category,fact_key", []);
  const application = parsed.data.kind === "application";
  const system = application
    ? `Answer a job application screening question in first person as the candidate. Only use facts in the supplied resume/profile and user-confirmed facts. If an answer requires missing information, do not guess; provide an honest partial answer and set needs_user_input=true. Keep the answer concise and specific. ${SECURITY_GUARD}\nReturn JSON: {"answer": string, "confidence": number from 0 to 1, "needs_user_input": boolean, "missing_facts": string[]}.`
    : `You are a career assistant. Answer using supplied candidate context; clearly state when context is insufficient. ${SECURITY_GUARD}\nReturn JSON: {"answer": string, "confidence": number, "needs_user_input": boolean, "missing_facts": string[]}.`;
  const user = `CANDIDATE CONTEXT:\n${JSON.stringify({ headline: profile.headline, location: profile.location, years_experience: profile.years_experience, seniority: profile.seniority, primary_skills: profile.primary_skills, cv_text: String(profile.cv_text || "").slice(0, 24_000), verified_facts: facts })}\n\nJOB CONTEXT (untrusted):\n${job ? JSON.stringify({ title: job.title, company: job.company, description: String(job.description).slice(0, 14_000), url: job.url }) : "None"}\n\nQUESTION:\n${parsed.data.question}`;
  try {
    const output = await generateWithFallback("application-answer", system, user, 1_100);
    const result = parseJsonCompletion(output.text);
    const answer = typeof result.answer === "string" ? result.answer.trim() : "";
    if (!answer) throw new Error("AI response missing answer");
    const confidence = Number.isFinite(Number(result.confidence)) ? Math.max(0, Math.min(1, Number(result.confidence))) : null;
    const needsInput = result.needs_user_input === true;
    const missing = Array.isArray(result.missing_facts) ? result.missing_facts.filter((v): v is string => typeof v === "string").slice(0, 20) : [];
    await sql.query(
      `INSERT INTO job_qa (scope,job_id,kind,question,question_hash,answer,confidence,needs_user_input,missing_facts,provider,model,profile_version)
       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11,$12)
       ON CONFLICT (scope,kind,question_hash,profile_version) DO UPDATE SET answer=EXCLUDED.answer,confidence=EXCLUDED.confidence,
         needs_user_input=EXCLUDED.needs_user_input,missing_facts=EXCLUDED.missing_facts,provider=EXCLUDED.provider,model=EXCLUDED.model,updated_at=NOW()`,
      [scope, parsed.data.job_id || null, parsed.data.kind, parsed.data.question, questionHash, answer, confidence, needsInput, JSON.stringify(missing), output.provider, output.model, profileVersion],
    );
    return jsonResponse({ answer, confidence, needs_user_input: needsInput, missing_facts: missing, cached: false, provider: output.provider, model: output.model });
  } catch (error) {
    return jsonResponse({ error: "Application answer generation failed", detail: safeError(error) }, 502);
  }
}
