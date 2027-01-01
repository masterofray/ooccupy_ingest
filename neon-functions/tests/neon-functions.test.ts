import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";

import { aiAvailable, parseJsonCompletion } from "../src/ai/index.js";
import { isRetryableSqlState, parseIntSafe } from "../src/ingest/index.js";
import { assessJob, type CandidateProfile, type JobForMatch } from "../src/assistant-matching/index.js";
import { autofillSchema, profileSchema } from "../src/assistant-schema.js";
import { compareJobsSchema, interviewCreateSchema } from "../src/assistant-workflow-schema.js";
import { isAuthorized, isAuthorizedFor, jsonResponse, unauthorizedResponse } from "../src/auth.js";
import { ingestEnvelopeSchema, ingestRequestSchema, jobPayloadSchema } from "../src/schema.js";
import { canonicalizeJobUrl, jobIdFromUrl, normalizeCompanyKey, normalizeRoleKey } from "../src/url.js";

describe("url helpers", () => {
  it("canonicalizes URLs, strips tracking params, and computes stable 32-char IDs", () => {
    const raw = "HTTPS://Jobs.Example.COM/openings/42/?utm_source=rss&gh_jid=99&team=data&fbclid=xyz#apply";
    const canonical = canonicalizeJobUrl(raw);
    assert.equal(canonical, "https://jobs.example.com/openings/42?team=data");
    assert.equal(jobIdFromUrl(raw), jobIdFromUrl("https://jobs.example.com/openings/42?team=data"));
    assert.equal(jobIdFromUrl(raw).length, 32);
  });

  it("rejects non-HTTP(S) URLs and embedded credentials", () => {
    assert.throws(() => canonicalizeJobUrl("ftp://jobs.example.com/1"), TypeError);
    assert.throws(() => canonicalizeJobUrl("https://user:pass@jobs.example.com/1"), TypeError);
  });

  it("normalizes role titles and company legal suffixes", () => {
    assert.equal(normalizeRoleKey("Sr. C++ / Python Engineer!"), "sr. c++ python engineer");
    assert.equal(normalizeCompanyKey("Example Analytics, Inc."), "example analytics");
    assert.equal(normalizeCompanyKey("Acme Corp. LLC"), "acme");
  });
});

describe("auth helpers", () => {
  it("validates Bearer tokens timing-safely and builds secure JSON responses", async () => {
    const prev = process.env.INGEST_API_KEY;
    process.env.INGEST_API_KEY = "super-secret-ingest-key";
    try {
      const okReq = new Request("https://fn.example.test/ingest", {
        headers: { authorization: "Bearer super-secret-ingest-key" },
      });
      const badReq = new Request("https://fn.example.test/ingest", {
        headers: { authorization: "Bearer wrong-key" },
      });
      assert.equal(isAuthorized(okReq), true);
      assert.equal(isAuthorized(badReq), false);
      assert.equal(isAuthorizedFor(okReq, "INGEST_API_KEY"), true);

      const unauth = unauthorizedResponse();
      assert.equal(unauth.status, 401);
      assert.equal(unauth.headers.get("x-content-type-options"), "nosniff");

      const okRes = jsonResponse({ ok: true }, 201);
      assert.equal(okRes.status, 201);
      assert.deepEqual(await okRes.json(), { ok: true });
    } finally {
      if (prev === undefined) delete process.env.INGEST_API_KEY;
      else process.env.INGEST_API_KEY = prev;
    }
  });
});

describe("zod request schemas", () => {
  it("validates ingestRequestSchema payloads", () => {
    const jobUrl = "https://jobs.example.test/1";
    const parsed = ingestRequestSchema.safeParse({
      run_trigger: "manual",
      jobs: [
        {
          id: jobIdFromUrl(jobUrl),
          title: "Data Engineer",
          company: "Acme",
          title_norm: "data engineer",
          company_norm: "acme",
          url: jobUrl,
          apply_url: "https://jobs.example.test/1/apply",
          location: "Remote",
          is_remote: true,
          remote_type: "fully_remote",
          salary_min: 120000,
          salary_max: 150000,
          salary_currency: "USD",
          salary_period: "annual",
          tags: ["python", "sql"],
          description: "Build reliable data pipelines.",
          source: "remoteok",
          raw_meta: {},
          published_at: "2026-12-01T00:00:00Z",
        },
      ],
      source_metrics: [
        {
          source: "remoteok",
          status: "success",
          item_count: 1,
          latency_ms: 120,
          http_status: 200,
        },
      ],
    });
    assert.equal(parsed.success, true);

    const sourceHealthStatuses = ingestRequestSchema.safeParse({
      run_trigger: "manual",
      jobs: [],
      source_metrics: [
        { source: "jooble", status: "failure", item_count: 0, http_status: 403,
          failure_class: "permanent_http", circuit_cooldown_sec: 21600,
          error: "Jooble rejected the regional API key; verify provider access." },
        { source: "weworkremotely", status: "empty", item_count: 0, http_status: 200,
          not_modified: false, response_item_count: 0 },
        { source: "career-page", status: "needs_human", item_count: 0,
          failure_class: "access_denied", circuit_cooldown_sec: 21600 },
      ],
      source_errors: [],
    });
    assert.equal(sourceHealthStatuses.success, true);
  });

  it("validates assistant profile, autofill, interview, and comparison schemas", () => {
    assert.equal(
      profileSchema.safeParse({
        full_name: "Aryanto",
        primary_skills: ["Python", "SQL"],
        target_titles: ["Data Engineer"],
      }).success,
      true,
    );
    assert.equal(
      autofillSchema.safeParse({
        page_url: "https://jobs.example.test/apply",
        fields: [{ id: "f1", kind: "text", label: "Full Name" }],
      }).success,
      true,
    );
    assert.equal(
      interviewCreateSchema.safeParse({
        job_id: "b".repeat(32),
        company: "Acme",
        role: "Data Engineer",
        scheduled_at: "2026-12-10T10:00:00Z",
      }).success,
      true,
    );
    assert.equal(
      compareJobsSchema.safeParse({
        job_ids: ["a".repeat(32), "b".repeat(32)],
      }).success,
      true,
    );
  });
});

describe("assistant matching", () => {
  it("scores strong skill and title alignment higher than blocked locations", () => {
    const profile: CandidateProfile = {
      primary_skills: ["Python", "SQL", "TypeScript"],
      secondary_skills: ["Docker"],
      target_titles: ["Data Engineer"],
      preferences: { remote_only: true },
      country: "Indonesia",
    };

    const goodJob: JobForMatch = {
      id: "a".repeat(32),
      title: "Senior Data Engineer",
      company: "Acme",
      location: "Remote Worldwide",
      is_remote: true,
      salary_min: 120000,
      salary_max: 150000,
      salary_currency: "USD",
      tags: ["python", "sql"],
      description: "Remote role using Python, SQL, and TypeScript.",
      raw_meta: {},
    };

    const onsiteJob: JobForMatch = {
      ...goodJob,
      id: "b".repeat(32),
      location: "Austin, TX (Onsite)",
      is_remote: false,
      raw_meta: { remote_type: "onsite" },
    };

    const goodScore = assessJob(profile, goodJob);
    const blockedScore = assessJob(profile, onsiteJob);
    assert.ok(goodScore.score > blockedScore.score);
    assert.ok(blockedScore.blockers.length > 0);
  });
});

describe("ai helpers", () => {
  it("extracts JSON from fenced or think-tagged completions and checks env availability", () => {
    const parsed = parseJsonCompletion('<think>reasoning</think>\n```json\n{"ok": true, "count": 2}\n```');
    assert.deepEqual(parsed, { ok: true, count: 2 });
    assert.throws(() => parseJsonCompletion("not json at all"), /valid JSON object/);
    assert.equal(typeof aiAvailable(), "boolean");
  });
});
describe("ingest SQL guardrails", () => {
  it("never nests a data-modifying WITH inside a CTE (PostgreSQL SQLSTATE 0A000)", () => {
    const ingestDir = new URL("../../src/ingest/", import.meta.url);
    const tsFiles = readdirSync(ingestDir).filter((name) => name.endsWith(".ts"));
    const source = tsFiles.map((name) => readFileSync(new URL(name, ingestDir), "utf8")).join("\n");
    // A CTE body that itself starts with WITH may not contain DELETE/INSERT/UPDATE.
    const nested = /\bAS\s*\(\s*WITH\b[\s\S]*?\b(DELETE\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET)\b/i;
    assert.equal(nested.test(source), false, "Move data-modifying CTEs to the top-level WITH list");
  });

  it("classifies retryable SQLSTATE codes and safely parses numeric metrics", () => {
    assert.equal(isRetryableSqlState("40001"), true);
    assert.equal(isRetryableSqlState("40P01"), true);
    assert.equal(isRetryableSqlState("08006"), true);
    assert.equal(isRetryableSqlState("23505"), false);
    assert.equal(parseIntSafe("42.9"), 42);
    assert.equal(parseIntSafe(Number.NaN), 0);
  });
});

describe("per-job validation", () => {
  it("never throws on a garbage URL and keeps the batch envelope valid", () => {
    const bad = { id: "0".repeat(32), url: "not a url", title: "x", company: "y" };
    assert.doesNotThrow(() => jobPayloadSchema.safeParse(bad));
    assert.equal(jobPayloadSchema.safeParse(bad).success, false);
    const envelope = ingestEnvelopeSchema.safeParse({ run_trigger: "manual", jobs: [bad, { anything: 1 }], source_metrics: [], source_errors: [] });
    assert.equal(envelope.success, true);
    // the strict whole-batch schema is what used to turn one bad row into HTTP 400 for all 50
    assert.equal(ingestRequestSchema.safeParse({ run_trigger: "manual", jobs: [bad], source_metrics: [], source_errors: [] }).success, false);
  });
});
