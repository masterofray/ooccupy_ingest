# OOccupy Ingestion SQL

This folder contains SQL recipe files for building and checking the OOccupy database in Neon.

Think of each `.sql` file as a recipe card. Your Neon database starts empty. Running a file adds tables, columns, indexes, guards, and triggers.

All builder files are written to be safe to run more than once. They use `IF NOT EXISTS` and `ADD COLUMN IF NOT EXISTS`. If you run a file twice, you may see "already exists" notices. That is normal. Nothing breaks.

Do not store API keys, passwords, provider secrets, or raw authorization headers in these tables.

---

## Big picture

The database contains three main kinds of things:

| Kind | Meaning | Example |
|---|---|---|
| Tables | Spreadsheet-like storage with named columns | `jobs`, `applied_jobs` |
| Indexes | Fast lookup structures, like an index in a book | `idx_jobs_score_published` |
| Constraints and triggers | Guards and automatic actions | `match_score` must be 0 to 100 |

The main flow is:

1. Job listings are discovered and stored temporarily in `jobs`.
2. Observations and ingestion runs preserve history and provenance.
3. Matching, digests, saved jobs, applications, documents, and AI events are stored in durable tables.
4. Some short-lived job rows expire. Applied jobs and saved jobs keep snapshots so history remains useful.

---

## Files in run order

Run the files in this exact order:

```text
1. schema.sql
2. migrations/002_source_registry_and_apply_urls.sql
3. migrations/003_assistant_cockpit_and_quality.sql
4. migrations/004_identity_review_snapshots.sql
5. migrations/005_salary_quality_constraints.sql
6. migrations/006_application_job_snapshot.sql
7. verify_ingest_schema.sql
```

Why this order: `schema.sql` creates the foundation. The numbered files add or re-add pieces that depend on that foundation. The verify file checks everything at the end.

---

## 1. `schema.sql`

This is the foundation file. Run it first.

It creates most of the database:

| Object | Purpose |
|---|---|
| `jobs` | Main temporary job catalog. Job rows can expire. Contains title, company, salary, tags, match score, AI status, search vector, and more. |
| `job_observations` | Immutable observation log. Saves source payloads and content hashes so provenance and description changes are preserved. |
| `ingestion_runs` | Audit diary for each ingestion run. Tracks received, inserted, updated, skipped, failed, deleted, duration, idempotency key, and status. |
| `source_health` | Report card for each job source. Tracks failures, circuit breaker state, last success, ETag, cursor, request counts, and latency. |
| `ingestion_dead_letters` | Lost and found box for failed ingestion items. Keeps payload and error details for review. |
| `candidate_profile` | Single-row candidate profile. Stores name, skills, target titles, preferences, and profile version. |
| `candidate_resumes` | Uploaded resume versions. Only one active resume is allowed. |
| `profile_facts` | Verified personal facts. These are the facts the assistant should use for application answers. |
| `job_match_assessments` | Match score history with deterministic score, AI score, strengths, gaps, blockers, and reasoning. |
| `digest_runs` and `digest_items` | Daily digest runs and ranked job items with snapshots and explanations. |
| `applied_jobs` | Durable archive of jobs you applied to. Jobs in `jobs` expire, but this table does not. |
| `saved_jobs` | Durable archive of saved jobs with snapshots and notes. |
| `application_events` | Timeline of application status changes. |
| `tailored_documents` | Generated cover letters, resumes, resume bullets, and interview briefs. |
| `job_qa` | Cache of assistant answers for job questions, keyed by profile version. |
| `autofill_sessions` | Records of form autofill sessions and suggestions. |
| `ai_provider_events` | Append-only log of AI provider calls, outcomes, latency, and character counts. |
| `ai_provider_health` | Provider health state used for failover and circuit breaking. |
| `notification_events` | Notification and digest delivery records. |
| `app_settings` | Key/value settings such as schema version and retention days. |
| `assistant_rate_limits` | Hashed-token rate limit buckets for expensive assistant routes. |

It also creates the `ooccupy_set_updated_at()` trigger function. That function automatically updates `updated_at` when a row changes. It is attached to tables such as `jobs`, `candidate_profile`, `applied_jobs`, `tailored_documents`, `job_qa`, and `saved_jobs`.

It seeds settings including:

- `schema_version = 6`
- `job_retention_days = 7`
- `observation_retention_days = 90`
- `assistant_rate_window_seconds = 60`

Note: `schema.sql` also includes some content that later appears in `003_assistant_cockpit_and_quality.sql` and `005_salary_quality_constraints.sql`. That means running those later files after `schema.sql` is safe and may do nothing if the objects already exist.

---

## 2. `002_source_registry_and_apply_urls.sql`

This is a top-up migration for application links and source polling state.

It adds `apply_url` to `jobs`, `applied_jobs`, and `saved_jobs`. This is useful because the listing URL and the actual apply URL can be different.

It also creates or upgrades `source_health` and adds indexes such as:

- `idx_source_health_circuit`
- `idx_jobs_apply_url`
- `idx_saved_jobs_saved_at`
- `idx_applied_jobs_applied_at`

If you already ran `schema.sql`, many of these objects already exist. Running this file is still safe.

---

## 3. `003_assistant_cockpit_and_quality.sql`

This file adds the assistant cockpit and data quality history.

It adds job quality and identity columns to `jobs`:

- `quality_score`
- `quality_flags`
- `role_fingerprint`
- `salary_period`
- `salary_min_annualized`
- `salary_max_annualized`
- `remote_type`

It creates:

| Object | Purpose |
|---|---|
| `source_quality_runs` | Historical telemetry for source data quality, issue counts, schema signature, and drift state. |
| `job_identity_candidates` | Review queue for possible duplicate job listings across sources. Listings are never silently merged. |
| `interviews` | Scheduled interview records. |
| `reminders` | Pending, done, or dismissed reminders. |
| `job_comparison_runs` | Stored comparison results for 2 to 5 jobs. |

It also adds triggers for `interviews` and `reminders` so `updated_at` stays current.

---

## 4. `004_identity_review_snapshots.sql`

This is a small migration for identity review evidence.

It adds `snapshot_a` and `snapshot_b` JSONB columns to `job_identity_candidates`.

Why this matters: job rows in `jobs` can expire after 7 days. If a human wants to review whether two listings are the same job later, the database needs saved snapshots of both listings. These columns store those snapshots.

This file is also covered by `003_assistant_cockpit_and_quality.sql`, so running it after that file is safe.

---

## 5. `005_salary_quality_constraints.sql`

This file adds database guards for salary and remote classification.

It adds these CHECK constraints:

| Constraint | Rule |
|---|---|
| `jobs_salary_period_check` | `salary_period` must be `hourly`, `daily`, `weekly`, `monthly`, `annual`, or NULL. |
| `jobs_remote_type_check` | `remote_type` must be `fully_remote`, `hybrid`, `onsite`, or `unknown`. |
| `jobs_annualized_salary_range_check` | Annualized salaries cannot be negative, and maximum cannot be less than minimum. |

These constraints stop bad data at the database door.

This file is also covered by `schema.sql`, so running it again is safe.

---

## 6. `006_application_job_snapshot.sql`

This is a small migration for the permanent application archive.

It adds `job_snapshot` JSONB to `applied_jobs`.

Why this matters: the original job posting may disappear from `jobs` after retention cleanup. `applied_jobs` keeps a full snapshot so your application history remains useful.

---

## 7. `verify_ingest_schema.sql`

This file creates nothing. It is a health check.

Run it last. It checks that the tables, columns, extension, and important unique indexes used by the ingest API exist.

Correct result:

```text
0 rows
```

Meaning:

| Result | Meaning |
|---|---|
| 0 rows | Everything needed by ingest exists. |
| One or more rows | Something is missing. Read the `problem` and `detail` columns. Run the file that creates that object. |

The comments in this file are in Indonesian. "Hasil yang BENAR: 0 baris" means "The CORRECT result: 0 rows".

---

## How to run these files in Neon

You can run these manually in the Neon console.

1. Open https://console.neon.tech
2. Log in.
3. Open your project.
4. Open the SQL Editor.
5. Select the correct branch, usually `master`.
6. Open one `.sql` file on your computer.
7. Select all and copy.
8. Paste into the Neon SQL Editor.
9. Click Run, or press the run shortcut shown by Neon.
10. Wait for success.
11. Clear the editor.
12. Repeat for the next file.

Run one file at a time. Do not paste all files into one huge run. If something fails, you will know exactly which file caused it.

Final check:

1. Run `schema.sql`.
2. Run the numbered files in order.
3. Run `verify_ingest_schema.sql`.
4. If it returns 0 rows, you are done.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `relation "jobs" does not exist` | You skipped `schema.sql`. Run it first. |
| `extension "pgcrypto" is not available` | Run `CREATE EXTENSION IF NOT EXISTS pgcrypto;` alone first, or check your Neon branch permissions. |
| `column ... already exists` | This is not a real error. It means the migration is safe and the column is already there. Continue. |
| `verify_ingest_schema.sql` returns rows | Read the `problem` and `detail` columns. Run the file that creates the missing table, column, extension, or unique index. |
| You ran files in the wrong order | Run them again in the correct order. The files are idempotent and safe to repeat. |
| You see "already exists" notices | Ignore them unless the SQL Editor reports a real failure. |

---

## Golden rules

1. Always run `schema.sql` first.
2. Run the numbered files in order.
3. Run `verify_ingest_schema.sql` last and expect 0 rows.
4. Every builder file is safe to run more than once.
5. `verify_ingest_schema.sql` creates nothing. It only reports.
6. Do not store secrets in these tables.
7. Do not manually delete job rows unless you know what you are doing. Jobs expire automatically based on retention settings.
8. Use the application to archive, skip, save, or apply to jobs instead of editing tables by hand.

---

## Quick cheat sheet

| File | What it is | When to run |
|---|---|---|
| `schema.sql` | Builds the main database foundation | First, always |
| `002_source_registry_and_apply_urls.sql` | Adds apply URLs and source polling state | Second |
| `003_assistant_cockpit_and_quality.sql` | Adds quality history, interviews, reminders, comparisons, identity review | Third |
| `004_identity_review_snapshots.sql` | Adds snapshot columns for identity review evidence | Fourth |
| `005_salary_quality_constraints.sql` | Adds salary and remote type CHECK guards | Fifth |
| `006_application_job_snapshot.sql` | Adds full job snapshot to applied jobs | Sixth |
| `verify_ingest_schema.sql` | Checks that ingest schema is complete | Last, expect 0 rows |

If you run the files in this order and the verify file returns 0 rows, your Neon database is ready.