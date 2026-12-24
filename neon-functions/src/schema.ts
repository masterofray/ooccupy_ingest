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
import { z } from "zod";

const jsonObjectSchema = z.record(z.string(), z.unknown());

/** Never throws: zod runs refinements even after .url() failed, and new URL() throws on garbage. */
function isHttpUrl(value: string): boolean {
  try {
    return ["http:", "https:"].includes(new URL(value).protocol);
  } catch {
    return false;
  }
}

function normalizedKeySchema(maxLength: number) {
  return z
    .string()
    .trim()
    .min(1)
    .max(maxLength)
    .refine(
      (value) => value === value.toLowerCase() && !/\s{2,}/.test(value),
      "must be lowercase with collapsed whitespace",
    );
}

export const jobPayloadSchema = z
  .object({
    id: z.string().regex(/^[a-f0-9]{32}$/),
    title: z.string().trim().min(1).max(500),
    company: z.string().trim().min(1).max(300),
    title_norm: normalizedKeySchema(500),
    company_norm: normalizedKeySchema(300),
    url: z
      .string()
      .url()
      .max(4096)
      .refine((value) => isHttpUrl(value), {
        message: "url must use HTTP or HTTPS",
      }),
    apply_url: z.string().url().max(4096).nullable().optional().refine(
      (value) => value == null || isHttpUrl(value),
      { message: "apply_url must use HTTP or HTTPS" },
    ),
    location: z.string().trim().min(1).max(500).default("Remote"),
    is_remote: z.boolean().default(true),
    salary_min: z.number().int().nonnegative().max(2_147_483_647).nullable().default(null),
    salary_max: z.number().int().nonnegative().max(2_147_483_647).nullable().default(null),
    salary_currency: z.string().trim().max(8).nullable().default(null),
    salary_raw: z.string().max(500).nullable().default(null),
    tags: z.array(z.string().trim().min(1).max(80)).max(50).default([]),
    description: z.string().trim().min(1).max(40000),
    match_score: z.number().int().min(0).max(100).default(0),
    source: z.string().trim().min(1).max(100),
    raw_meta: jsonObjectSchema.default({}),
    published_at: z.iso.datetime({ offset: true }),
    visa_sponsorship: z.boolean().default(false),
    employment_type: z.string().trim().max(32).nullable().default(null),
    seniority: z.string().trim().max(32).nullable().default(null),
    content_hash: z.string().regex(/^[a-f0-9]{64}$/).nullable().optional(),
    quality_score: z.number().int().min(0).max(100).default(0),
    quality_flags: z.array(z.string().trim().min(1).max(80)).max(40).default([]),
    role_fingerprint: z.string().regex(/^[a-f0-9]{64}$/).nullable().optional(),
    salary_period: z.enum(["hourly", "daily", "weekly", "monthly", "annual"]).nullable().optional(),
    salary_min_annualized: z.number().int().nonnegative().max(Number.MAX_SAFE_INTEGER).nullable().optional(),
    salary_max_annualized: z.number().int().nonnegative().max(Number.MAX_SAFE_INTEGER).nullable().optional(),
    remote_type: z.enum(["fully_remote", "hybrid", "onsite", "unknown"]).default("unknown"),
  })
  .strict()
  .refine(
    (job) => job.salary_min === null || job.salary_max === null || job.salary_max >= job.salary_min,
    { message: "salary_max must be greater than or equal to salary_min", path: ["salary_max"] },
  )
  .refine(
    (job) => createHash("sha256").update(job.url, "utf8").digest("hex").slice(0, 32) === job.id,
    { message: "id must be the SHA-256 prefix of the canonical url", path: ["id"] },
  );

export const sourceMetricSchema = z.object({
  source: z.string().trim().min(1).max(100),
  status: z.enum(["success", "empty", "failure", "needs_human"]),
  item_count: z.number().int().min(0).max(100_000).default(0),
  latency_ms: z.number().int().min(0).max(3_600_000).nullable().optional(),
  http_status: z.number().int().min(100).max(599).nullable().optional(),
  failure_class: z.string().trim().min(1).max(80).optional(),
  circuit_cooldown_sec: z.number().int().min(0).max(604_800).optional(),
  response_item_count: z.number().int().min(0).max(100_000).optional(),
  not_modified: z.boolean().optional(),
  query_count: z.number().int().min(0).max(100).optional(),
  query_terms: z.array(z.string().max(200)).max(10).optional(),
  error: z.string().max(1_000).optional(),
  etag: z.string().max(1_000).nullable().optional(),
  last_modified: z.string().max(1_000).nullable().optional(),
  next_cursor: z.string().max(2_000).nullable().optional(),
  pages_fetched: z.number().int().min(0).max(10_000).optional(),
  request_count: z.number().int().min(0).max(10_000).optional(),
  quality_assessed_count: z.number().int().min(0).max(100_000).optional(),
  quality_valid_count: z.number().int().min(0).max(100_000).optional(),
  quality_rejected_count: z.number().int().min(0).max(100_000).optional(),
  quality_avg_score: z.number().min(0).max(100).nullable().optional(),
  quality_issue_counts: z.record(z.string(), z.number().int().nonnegative()).optional(),
  schema_signature: z.string().regex(/^[a-f0-9]{64}$/).nullable().optional(),
}).strict();

export const ingestRequestSchema = z
  .object({
    run_trigger: z.enum(["schedule", "manual", "local"]),
    jobs: z.array(jobPayloadSchema).max(100),
    source_metrics: z.array(sourceMetricSchema).max(100).default([]),
    source_errors: z.array(z.object({ source: z.string().max(100), error: z.string().max(1_000) }).strict()).max(100).default([]),
  })
  .strict();

/**
 * Same envelope as ingestRequestSchema, but job rows are validated individually by the handler,
 * so one malformed job is rejected on its own instead of failing the whole 50-job batch with HTTP 400.
 */
export const ingestEnvelopeSchema = ingestRequestSchema.extend({
  jobs: z.array(z.unknown()).max(100),
});

export type JobPayload = z.infer<typeof jobPayloadSchema>;
export type IngestRequest = z.infer<typeof ingestRequestSchema>;
