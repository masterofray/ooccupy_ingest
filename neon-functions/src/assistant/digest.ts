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


import { aiAvailable, generateWithFallback, parseJsonCompletion } from "../ai/index.js";
import { jsonResponse } from "../auth.js";
import { assessJob, type JobForMatch, type MatchAssessment } from "../assistant-matching/index.js";
import { getSql } from "../db.js";
import {
  answerSchema, applicationSchema, autofillSchema, bootstrapSchema, digestSchema,
  factsSchema, jobActionSchema, materialsSchema, matchSchema, profileSchema, documentIngestSchema,
} from "../assistant-schema.js";

import { aiMatchToAssessment, escapeHtml, JOB_COLUMNS, persistAssessment, readJsonBody, readProfile, safeError, safePositiveInt, SECURITY_GUARD, type QueryRow } from "./shared.js";

async function notifyDigest(
  digestId: string,
  summary: string,
  items: Array<{ job: JobForMatch & QueryRow; assessment: MatchAssessment }>,
): Promise<void> {
  const token = process.env.TELEGRAM_BOT_TOKEN;
  const chatId = process.env.TELEGRAM_CHAT_ID;
  if (!token || !chatId) return;

  const frontend = process.env.FRONTEND_URL;
  const top = items.slice(0, 5).map((item, index) => {
    const title = escapeHtml(String(item.job.title).slice(0, 110));
    const company = escapeHtml(String(item.job.company).slice(0, 90));
    const url = escapeHtml(String(item.job.apply_url || item.job.url).slice(0, 400));
    const sourceMeta = item.job.raw_meta && typeof item.job.raw_meta === "object"
      ? item.job.raw_meta as Record<string, unknown> : {};
    const provider = sourceMeta.ooccupy_source && typeof sourceMeta.ooccupy_source === "object"
      ? sourceMeta.ooccupy_source as Record<string, unknown> : {};
    const attribution = provider.attribution && typeof provider.attribution === "object"
      ? provider.attribution as Record<string, unknown> : {};
    const sourceName = escapeHtml(String(attribution.name || item.job.source || "job source").slice(0, 60));
    const sourceUrl = typeof attribution.url === "string" && /^https?:\/\//i.test(attribution.url)
      ? escapeHtml(attribution.url.slice(0, 400)) : null;
    const sourceCredit = sourceUrl ? `<a href="${sourceUrl}">${sourceName}</a>` : sourceName;
    return `${index + 1}. <a href="${url}">${title}</a> · ${company} · <b>${item.assessment.score}/100</b> · ${sourceCredit}`;
  });
  let footer = "";
  if (frontend) {
    try {
      const dashboardUrl = new URL(frontend);
      if (["https:", "http:"].includes(dashboardUrl.protocol)) {
        footer = `\n\n<a href="${escapeHtml(dashboardUrl.toString())}">Open your job dashboard</a>`;
      }
    } catch { /* Ignore an invalid optional dashboard URL. */ }
  }
  const text = `<b>OOccupy Job Digest</b>\n${escapeHtml(summary.slice(0, 900))}\n\n${top.join("\n") || "No roles passed the configured score threshold."}${footer}`;

  let status = "sent";
  let errorCode: string | null = null;
  let messageId: string | null = null;
  try {
    const response = await fetch(`https://api.telegram.org/bot${token}/sendMessage`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ chat_id: chatId, text, parse_mode: "HTML", disable_web_page_preview: true }),
      signal: AbortSignal.timeout(8_000),
    });
    const result = await response.json().catch(() => ({})) as Record<string, unknown>;
    if (!response.ok || result.ok !== true) {
      status = "failed";
      errorCode = `HTTP_${response.status}`;
    } else if (result.result && typeof result.result === "object") {
      const message = result.result as Record<string, unknown>;
      messageId = message.message_id == null ? null : String(message.message_id);
    }
  } catch (error) {
    status = "failed";
    errorCode = error instanceof Error && error.name === "TimeoutError" ? "TIMEOUT" : "NETWORK_ERROR";
  }
  await getSql().query(
    "INSERT INTO notification_events (digest_id,channel,status,provider_message_id,error_code) VALUES ($1,'telegram',$2,$3,$4)",
    [digestId, status, messageId, errorCode],
  ).catch(() => undefined);
}

export async function handleDigest(request: Request): Promise<Response> {
  const parsed = digestSchema.safeParse(await readJsonBody(request));
  if (!parsed.success) return jsonResponse({ error: "Invalid digest request", details: parsed.error.flatten() }, 400);
  const sql = getSql();
  const profile = await readProfile();
  if (!profile) return jsonResponse({ error: "Candidate profile not found" }, 404);
  const profileVersion = Number(profile.profile_version || 1);
  const jobs = await sql.query(
    `SELECT ${JOB_COLUMNS} FROM jobs j
     WHERE j.created_at >= NOW() - INTERVAL '7 days'
       AND j.status NOT IN ('applied','skipped','archived')
       AND NOT EXISTS (SELECT 1 FROM applied_jobs a WHERE a.job_url=j.url OR (a.content_hash IS NOT NULL AND a.content_hash=j.content_hash))
       AND ($2::boolean OR NOT EXISTS (
         SELECT 1 FROM job_match_assessments existing
         WHERE existing.job_id=j.id AND existing.profile_version=$3
       ))
     ORDER BY j.published_at DESC,j.created_at DESC LIMIT $1`,
    [parsed.data.max_jobs, parsed.data.refresh_existing, profileVersion],
  );

  const candidates = jobs.map((rawJob) => {
    const job = rawJob as JobForMatch & QueryRow;
    return { job, deterministic: assessJob(profile, job) };
  });
  const aiLimit = parsed.data.include_ai && aiAvailable()
    ? safePositiveInt(process.env.DIGEST_AI_LIMIT, 12, 20) : 0;
  const concurrency = safePositiveInt(process.env.DIGEST_AI_CONCURRENCY, 3, 4);
  let next = 0;
  let aiReserved = 0;
  let aiCount = 0;
  const assessments: Array<{
    job: JobForMatch & QueryRow;
    assessment: MatchAssessment;
    reasoning: string;
    provider?: string;
    model?: string;
    aiError?: string;
  }> = new Array(candidates.length);

  const worker = async (): Promise<void> => {
    while (true) {
      const index = next++;
      if (index >= candidates.length) return;
      const candidate = candidates[index]!;
      const shouldUseAi = aiReserved < aiLimit
        && candidate.deterministic.score >= Math.max(35, parsed.data.min_score - 15);
      if (shouldUseAi) aiReserved += 1;
      try {
        const result = await assessOne(profile, candidate.job, shouldUseAi);
        if (shouldUseAi && result.provider) aiCount += 1;
        assessments[index] = { job: candidate.job, ...result };
      } catch (error) {
        assessments[index] = {
          job: candidate.job,
          assessment: candidate.deterministic,
          reasoning: "AI assessment unavailable; deterministic score retained",
          aiError: safeError(error),
        };
        await sql.query(
          "UPDATE jobs SET ai_attempts=LEAST(ai_attempts+1,32767),ai_error=$2,updated_at=NOW() WHERE id=$1",
          [candidate.job.id, safeError(error)],
        ).catch(() => undefined);
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(concurrency, Math.max(1, candidates.length)) }, () => worker()));

  const filtered = assessments.filter((item) => item.assessment.score >= parsed.data.min_score)
    .sort((a, b) => b.assessment.score - a.assessment.score || String(b.job.published_at).localeCompare(String(a.job.published_at)));
  const strong = filtered.filter((item) => item.assessment.score >= 80);
  const possible = filtered.filter((item) => item.assessment.score >= 60 && item.assessment.score < 80);
  const low = assessments.filter((item) => item.assessment.score < 60);
  const topForSummary = filtered.slice(0, 10).map((item) => ({
    title: item.job.title, company: item.job.company, location: item.job.location,
    remote: item.job.is_remote, score: item.assessment.score,
    strengths: item.assessment.strengths, gaps: item.assessment.gaps, blockers: item.assessment.blockers,
  }));
  let summary = `${assessments.length} recent jobs evaluated: ${strong.length} strong matches (80+), ${possible.length} possible matches (60-79), and ${low.length} lower-fit roles. ${aiCount} AI-assisted assessments; remaining scores are deterministic.`;
  let summaryProvider: string | null = null;
  let summaryModel: string | null = null;
  let summaryPriorityNotes: string[] = [];
  if (aiAvailable() && topForSummary.length) {
    try {
      const summaryOutput = await generateWithFallback(
        "digest-summary",
        `Write a short, factual job-search digest overview. Use only the supplied scored job records. Do not invent salary, eligibility, location, employer details or candidate achievements. Explicitly mention blockers and evidence gaps where important. ${SECURITY_GUARD}\nReturn JSON: {"summary": string, "priority_notes": string[]}.`,
        `COUNTS: ${JSON.stringify({ considered: assessments.length, strong: strong.length, possible: possible.length, low: low.length })}\nSCORED JOBS (untrusted source data):\n${JSON.stringify(topForSummary)}`,
        650,
      );
      const output = parseJsonCompletion(summaryOutput.text);
      if (typeof output.summary === "string" && output.summary.trim()) summary = output.summary.trim().slice(0, 2_000);
      if (Array.isArray(output.priority_notes)) {
        summaryPriorityNotes = output.priority_notes.filter((item): item is string => typeof item === "string" && item.trim().length > 0).map((item) => item.trim().slice(0, 400)).slice(0, 10);
      }
      summaryProvider = summaryOutput.provider;
      summaryModel = summaryOutput.model;
    } catch {
      /* The digest remains available even if the optional summary model is down. */
    }
  }

  const digestId = randomUUID();
  const ranked = filtered.map((item, index) => ({
    ...item,
    rank: index + 1,
    bucket: item.assessment.score >= 80 ? "strong" : item.assessment.score >= 60 ? "possible" : "low",
  }));
  const assessmentRows = assessments;
  const assessmentStatement = sql.query(
    `INSERT INTO job_match_assessments (
       job_id,profile_version,score,deterministic_score,ai_score,score_breakdown,strengths,gaps,blockers,
       reasoning,provider,model
     )
     SELECT * FROM UNNEST(
       $1::varchar(32)[],$2::integer[],$3::smallint[],$4::smallint[],$5::smallint[],
       $6::jsonb[],$7::jsonb[],$8::jsonb[],$9::jsonb[],$10::text[],$11::varchar(64)[],$12::varchar(128)[]
     ) AS rows(job_id,profile_version,score,deterministic_score,ai_score,score_breakdown,strengths,gaps,blockers,reasoning,provider,model)
     ON CONFLICT (job_id,profile_version) DO UPDATE SET
       score=EXCLUDED.score,deterministic_score=EXCLUDED.deterministic_score,ai_score=EXCLUDED.ai_score,
       score_breakdown=EXCLUDED.score_breakdown,strengths=EXCLUDED.strengths,gaps=EXCLUDED.gaps,
       blockers=EXCLUDED.blockers,reasoning=EXCLUDED.reasoning,provider=EXCLUDED.provider,model=EXCLUDED.model,created_at=NOW()`,
    [
      assessmentRows.map((item) => item.job.id),
      assessmentRows.map(() => profileVersion),
      assessmentRows.map((item) => item.assessment.score),
      assessmentRows.map((item) => item.assessment.deterministic_score),
      assessmentRows.map((item) => item.assessment.ai_score ?? null),
      assessmentRows.map((item) => JSON.stringify(item.assessment.breakdown)),
      assessmentRows.map((item) => JSON.stringify(item.assessment.strengths)),
      assessmentRows.map((item) => JSON.stringify(item.assessment.gaps)),
      assessmentRows.map((item) => JSON.stringify(item.assessment.blockers)),
      assessmentRows.map((item) => item.reasoning),
      assessmentRows.map((item) => item.provider ?? null),
      assessmentRows.map((item) => item.model ?? null),
    ],
  );
  const jobUpdateStatement = sql.query(
    `UPDATE jobs j SET
       match_score=m.score,match_reasons=m.reasons,match_details=m.details,
       ai_processed=m.ai_processed,ai_error=m.ai_error,ai_provider=m.provider,ai_model=m.model,
       status=CASE WHEN j.status IN ('saved','skipped','applied','archived') THEN j.status
                   WHEN m.score >= 70 THEN 'matched' ELSE 'low_score' END,
       updated_at=NOW()
     FROM UNNEST($1::varchar(32)[],$2::smallint[],$3::jsonb[],$4::jsonb[],
                 $5::boolean[],$6::text[],$7::varchar(64)[],$8::varchar(128)[])
       AS m(job_id,score,reasons,details,ai_processed,ai_error,provider,model)
     WHERE j.id=m.job_id`,
    [
      assessmentRows.map((item) => item.job.id),
      assessmentRows.map((item) => item.assessment.score),
      assessmentRows.map((item) => JSON.stringify([...item.assessment.strengths, ...item.assessment.gaps])),
      assessmentRows.map((item) => JSON.stringify({ ...item.assessment, reasoning: item.reasoning })),
      assessmentRows.map((item) => Boolean(item.provider)),
      assessmentRows.map((item) => item.aiError ?? null),
      assessmentRows.map((item) => item.provider ?? null),
      assessmentRows.map((item) => item.model ?? null),
    ],
  );
  const digestRunStatement = sql.query(
    `INSERT INTO digest_runs (
       digest_id,run_id,trigger_source,status,profile_version,jobs_considered,strong_matches,
       possible_matches,low_matches,generated_summary,output_json,provider,model,started_at,completed_at
     ) VALUES ($1,$2,$3,'completed',$4,$5,$6,$7,$8,$9,$10::jsonb,$11,$12,NOW(),NOW())`,
    [digestId, parsed.data.run_id ?? null, parsed.data.trigger_source, profileVersion, assessments.length,
      strong.length, possible.length, low.length, summary,
      JSON.stringify({ ai_assessments: aiCount, ai_attempts: aiReserved, min_score: parsed.data.min_score,
        generated_at: new Date().toISOString(), profile_version: profileVersion,
        priority_notes: summaryPriorityNotes, source_job_ids: filtered.map((item) => item.job.id) }), summaryProvider, summaryModel],
  );
  const digestItemsStatement = sql.query(
    `INSERT INTO digest_items (digest_id,job_id,rank,score,bucket,explanation,job_snapshot)
     SELECT $1,job_id,rank,score,bucket,explanation,snapshot
     FROM UNNEST($2::varchar(32)[],$3::integer[],$4::smallint[],$5::varchar(24)[],$6::jsonb[],$7::jsonb[])
       AS item(job_id,rank,score,bucket,explanation,snapshot)
     ON CONFLICT (digest_id,job_id) DO UPDATE SET rank=EXCLUDED.rank,score=EXCLUDED.score,
       bucket=EXCLUDED.bucket,explanation=EXCLUDED.explanation,job_snapshot=EXCLUDED.job_snapshot`,
    [digestId,
      ranked.map((item) => item.job.id),
      ranked.map((item) => item.rank),
      ranked.map((item) => item.assessment.score),
      ranked.map((item) => item.bucket),
      ranked.map((item) => JSON.stringify({ ...item.assessment, reasoning: item.reasoning, provider: item.provider ?? null, model: item.model ?? null })),
      ranked.map((item) => JSON.stringify({
        id: item.job.id, title: item.job.title, company: item.job.company, url: item.job.url,
        apply_url: item.job.apply_url ?? null,
        location: item.job.location, is_remote: item.job.is_remote, salary_min: item.job.salary_min,
        salary_max: item.job.salary_max, salary_currency: item.job.salary_currency,
        salary_period: item.job.salary_period ?? null,
        salary_min_annualized: item.job.salary_min_annualized ?? null,
        salary_max_annualized: item.job.salary_max_annualized ?? null,
        remote_type: item.job.remote_type ?? null,
        quality_score: item.job.quality_score ?? null,
        quality_flags: item.job.quality_flags ?? [],
        visa_sponsorship: item.job.visa_sponsorship ?? false,
        employment_type: item.job.employment_type ?? null,
        seniority: item.job.seniority ?? null,
        tags: item.job.tags, description_excerpt: String(item.job.description).slice(0, 5_000),
        published_at: item.job.published_at, source: item.job.source,
        candidate_country_codes: (item.job.raw_meta as Record<string, unknown> | null)?.candidate_country_codes ?? [],
        timezone_restrictions: (item.job.raw_meta as Record<string, unknown> | null)?.timezone_restrictions ?? [],
        source_attribution: ((item.job.raw_meta as Record<string, unknown> | null)?.ooccupy_source as Record<string, unknown> | undefined)?.attribution ?? null,
        raw_meta: {
          source_payload_keys: (item.job.raw_meta as Record<string, unknown> | null)?.source_payload_keys ?? [],
          remote_type: (item.job.raw_meta as Record<string, unknown> | null)?.remote_type ?? null,
          salary_period: (item.job.raw_meta as Record<string, unknown> | null)?.salary_period ?? null,
        },
      })),
    ],
  );
  try {
    await sql.transaction([assessmentStatement, jobUpdateStatement, digestRunStatement, digestItemsStatement], { isolationLevel: "Serializable" });
  } catch (error) {
    console.error("digest persistence failed", { error: safeError(error), digest_id: digestId });
    return jsonResponse({ error: "Unable to persist digest atomically" }, 500);
  }

  const topItems = ranked.slice(0, 6);
  await notifyDigest(digestId, summary, topItems).catch(() => undefined);
  return jsonResponse({
    digest_id: digestId,
    summary,
    jobs_evaluated: assessments.length,
    strong_matches: strong.length,
    possible_matches: possible.length,
    low_matches: low.length,
    ai_assessments: aiCount,
    profile_version: profileVersion,
    notification: process.env.TELEGRAM_BOT_TOKEN && process.env.TELEGRAM_CHAT_ID ? "attempted" : "not_configured",
    top_jobs: ranked.slice(0, 10).map((item) => ({
      job_id: item.job.id, title: item.job.title, company: item.job.company,
      url: item.job.url, score: item.assessment.score, bucket: item.bucket,
    })),
  });
}

export async function handleDigestHistory(request: Request): Promise<Response> {
  const limit = Math.min(100, Math.max(1, Number.parseInt(new URL(request.url).searchParams.get("limit") || "20", 10) || 20));
  const rows = await getSql().query(
    `SELECT digest_id,run_id,trigger_source,status,profile_version,jobs_considered,strong_matches,
       possible_matches,low_matches,generated_summary,provider,model,started_at,completed_at
     FROM digest_runs ORDER BY started_at DESC LIMIT $1`, [limit],
  );
  return jsonResponse({ digests: rows });
}

export async function handleLatestDigest(): Promise<Response> {
  const sql = getSql();
  const runs = await sql.query("SELECT * FROM digest_runs ORDER BY started_at DESC LIMIT 1", []);
  if (!runs[0]) return jsonResponse({ digest: null });
  const digest = runs[0] as Record<string, unknown>;
  const items = await sql.query(
    `SELECT di.*,COALESCE(j.title,di.job_snapshot->>'title') AS title,
       COALESCE(j.company,di.job_snapshot->>'company') AS company,
       COALESCE(j.url,di.job_snapshot->>'url') AS url,
       COALESCE(j.apply_url,di.job_snapshot->>'apply_url') AS apply_url,
       COALESCE(j.location,di.job_snapshot->>'location') AS location,
       COALESCE(j.is_remote,(di.job_snapshot->>'is_remote')::boolean) AS is_remote,
       COALESCE(j.salary_min,(di.job_snapshot->>'salary_min')::integer) AS salary_min,
       COALESCE(j.salary_max,(di.job_snapshot->>'salary_max')::integer) AS salary_max,
       COALESCE(j.salary_currency,di.job_snapshot->>'salary_currency') AS salary_currency,
       COALESCE(j.salary_period,di.job_snapshot->>'salary_period') AS salary_period,
       COALESCE(j.salary_min_annualized,(di.job_snapshot->>'salary_min_annualized')::bigint) AS salary_min_annualized,
       COALESCE(j.salary_max_annualized,(di.job_snapshot->>'salary_max_annualized')::bigint) AS salary_max_annualized,
       COALESCE(j.remote_type,di.job_snapshot->>'remote_type') AS remote_type,
       COALESCE(j.visa_sponsorship,(di.job_snapshot->>'visa_sponsorship')::boolean) AS visa_sponsorship,
       COALESCE(j.employment_type,di.job_snapshot->>'employment_type') AS employment_type,
       COALESCE(j.seniority,di.job_snapshot->>'seniority') AS seniority,
       COALESCE(j.description,di.job_snapshot->>'description_excerpt') AS description,
       COALESCE(j.raw_meta,di.job_snapshot->'raw_meta') AS raw_meta,
       COALESCE(j.raw_meta->'candidate_country_codes',di.job_snapshot->'candidate_country_codes') AS candidate_country_codes,
       COALESCE(j.raw_meta->'timezone_restrictions',di.job_snapshot->'timezone_restrictions') AS timezone_restrictions,
       COALESCE(j.raw_meta->'ooccupy_source'->'attribution',di.job_snapshot->'source_attribution') AS source_attribution
     FROM digest_items di LEFT JOIN jobs j ON j.id=di.job_id
     WHERE di.digest_id=$1 ORDER BY di.rank`, [digest.digest_id],
  );
  return jsonResponse({ digest, items });
}
