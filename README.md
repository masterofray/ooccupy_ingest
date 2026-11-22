# OOCCUPY Data Engine

**Release: 2.3.0**

**Job discovery, normalization, matching, digest orchestration, and application-assistant backend.** This repository is the standalone data and application workflow service intended to sit behind a job-search UI or private assistant.

It is deliberately more than a scraper. The Python worker discovers, quality-scores, identity-checks, and digests roles; Neon PostgreSQL retains the job and candidate state; the Neon Function provides authenticated ingestion, explainable matching, digest history, tailored materials, application Q&A, and conservative form-assistance suggestions.

> **Deployment scope:** the current candidate domain is a single private profile (`candidate_profile.id = 1`) protected by one `APPLIER_API_KEY`. It is suitable as a single-candidate personal system. It is **not** a multi-tenant SaaS implementation. Add tenant IDs, ownership constraints/RLS, per-user credentials, and per-tenant rate limiting before serving multiple candidates.

## 1. System architecture

```text
┌──────────────────────────── GitHub Actions / Local Runner ────────────────────────────┐
│ Python 3.12 + uv                                                                      │
│                                                                                        │
│  Official RSS / JSON APIs ──┐   ┌─ source adapters + bounded async HTTP ─┐             │
│                              ├──▶│ normalize / enrich / source telemetry │──┐          │
│  Selenium (browser-only) ────┘   └─ only if no API/RSS source-group match ┘  │          │
│                                                                  ▼                      │
│                                           local URL + 7-day role dedup                  │
│                                           applied-history suppression                   │
│                                           candidate-aware local digest                  │
│                                                                  │                      │
└──────────────────────────────────────────────────────────────────┼──────────────────────┘
                                                                   │ HTTPS + idempotency key
                                                                   ▼
┌────────────────────────────── Neon Function (Node 24) ─────────────────────────────────┐
│                                                                                         │
│  Ingestion API                    Private Applier Assistant API                         │
│  Bearer INGEST_API_KEY             X-Applier-Key                                        │
│  ├─ Zod validation                 ├─ profile + resume bootstrap                         │
│  ├─ serializable batch ingest      ├─ explainable scoring + optional AI rerank            │
│  ├─ duplicate suppression         ├─ persisted digest + Telegram notification            │
│  ├─ source circuit breaker        ├─ saved jobs + application lifecycle                  │
│  ├─ retention cleanup             ├─ tailored documents + application Q&A               │
│  └─ audit / idempotency            └─ reviewed form suggestions (never auto-submit)      │
│                                                                                         │
└────────────────────────────────────────────┬────────────────────────────────────────────┘
                                             │ @neondatabase/serverless
                                             ▼
┌────────────────────────────────── Neon PostgreSQL ─────────────────────────────────────┐
│ jobs · job_observations · ingestion_runs · source_health · dead_letters                 │
│ candidate_profile · candidate_resumes · profile_facts · job_match_assessments           │
│ digest_runs · digest_items · saved_jobs · applied_jobs · application_events             │
│ tailored_documents · job_qa · autofill_sessions · interviews · reminders · comparisons   │
│ source_quality_runs · job_identity_candidates · AI/notification/provider telemetry       │
└─────────────────────────────────────────────────────────────────────────────────────────┘
```

The Python worker never connects directly to PostgreSQL. It only communicates with the Neon Function over HTTPS. The Neon Function is the authority for final deduplication and database writes. The Python worker's pre-flight lookup is an optimization, not a correctness boundary.

## 2. What the platform does

### Discovery and ingestion

- Concurrent RSS/Atom and JSON collection through `httpx.AsyncClient`, bounded by a semaphore, source-specific delays, timeouts, retries, exponential backoff, and jitter.
- Independent source error handling. One feed failure does not stop the rest of the run.
- Optional Selenium/Chromium collection with explicit waits, context-managed driver shutdown, and timestamped screenshot/HTML debug artifacts on failure.
- Canonical URL normalization, deterministic 32-character SHA-256 URL IDs, company/title normalization, HTML sanitization, salary/remote/visa/employment/seniority parsing, keyword tags, content hashes, and source-aware in-batch deduplication. Identical roles from different providers are retained as observations for cross-source review; the human-facing digest selects one best-quality representative.
- Server-side seven-day `(company_norm, title_norm)` deduplication, permanent already-applied suppression, URL reactivation, source observations, and serializable batch writes.
- Idempotent ingestion requests. A retry with the same `Idempotency-Key` and identical request payload returns the original audit result; reusing a key with a different payload returns `409`.
- Source health tracking and a circuit breaker. A source that fails repeatedly is temporarily quarantined so scheduled runs do not keep hammering it.

### Candidate profile and resume intelligence

- Resume-text bootstrap into a structured candidate profile, with extracted fields constrained by a Zod schema.
- Versioned resume history and profile versioning. Profile/fact changes increment the version, so prior match assessments and Q&A caches remain attributable to the profile they used.
- Explicit, user-confirmed candidate facts. Facts have category and sensitivity metadata; sensitive facts are excluded from normal application Q&A context and form suggestions.
- Editable target titles, anchor/primary/secondary skills, seniority, location/country, salary expectations, remote policy, allowed countries, and employment-type preferences.

### Job matching and digests

- Deterministic weighted scoring across skills, target-title relevance, seniority, location/remote eligibility, and salary.
- Hard blockers for incompatible remote/onsite preferences, explicit geography restrictions, required visa sponsorship signals, and disallowed employment types. A hard blocker caps the score below the strong-match band.
- Explainability: score breakdown, matched/missing skills, strengths, gaps, blockers, and optional AI reasoning are persisted separately.
- Optional AI assessment to augment deterministic signals, with model/provider information retained. AI scoring does not override deterministic hard blockers.
- Persisted digest runs and ranked digest items, including immutable job snapshots so digest history remains useful after seven-day job cleanup.
- Digest summary with priority notes and optional Telegram delivery of the top roles. Notification delivery attempts are recorded separately from digest persistence.
- Existing assessments for the current profile version are reused by default. Set `refresh_existing: true` to recompute them.

### Applier assistant

- Candidate-grounded application screening Q&A. Missing facts are surfaced as `needs_user_input`; the assistant is instructed not to invent work history, qualifications, metrics, eligibility, salary history, or personal facts.
- Tailored cover letters, resume bullets, and interview briefs stored as versioned documents with content hashes and provider/model provenance.
- External document ingestion for a known job URL, including canonical job identity and versioned document storage.
- Saved-job workflow and permanent applied-job archive. The archive survives deletion of the source job row and uses soft job identity, URL, and content hash to avoid repeat applications.
- Application status transitions (`applied`, `interview`, `offer`, `rejected`, `withdrawn`) and append-only application events.
- Form-field suggestion endpoint. It preserves prefilled values, blocks sensitive and consent/attestation fields and unsafe control types, requires exact select-option matches, records an expiring review session, and **never submits an application**. A human must verify every suggested field and submit it themselves.
- Persistent rate limiting for private assistant routes using a SHA-256 hash of the API key, not the raw secret.

## 3. API/RSS-first source catalog and policy gates

`config/sources.yaml` is now a declarative catalog with **43 entries**: the 35 sources in the supplied list plus 8 compatibility sources retained from the earlier repositories. Five sources are enabled by default: Remote OK, Remotive, Himalayas, We Work Remotely, and Jobicy. The rest are gated until their current endpoint, response schema, provider terms, attribution, credentials, and intended use have been reviewed.

The collector prefers official API/RSS access over browser automation. Every connector can declare a `source_group`; if an API or RSS connector exists for a group, Selenium fallbacks in that group are suppressed even when the feed is temporarily not pollable. Browser collection remains available for genuinely browser-only sites with no official connector in the registry.

Important source-specific handling:

- **Himalayas:** uses cursor pagination, preserves country and timezone restrictions, and stores its `applicationLink` separately from the job-page `guid`. Apply actions must use the provider's application link.
- **Remotive:** polled no more than four times per day, with its delayed-feed and attribution restrictions retained. Its jobs are not syndicated to third-party job boards.
- **Remote OK / We Work Remotely:** source attribution and links to original listings are retained.
- **Jobicy:** uses the current documented `/api/jobs` endpoint and cursor-aware pagination, with one-hour minimum polling.
- **Remote.co:** blocked pending express written permission for aggregation/copying.
- **JobsPipe:** treated as a metered/credits-based API, not as a free unlimited source.
- **Adzuna, Jooble, Careerjet, Findwork, Reed and Teamtailor:** credentials are environment-backed; they remain off until terms and setup are reviewed.
- **Greenhouse, Lever, Ashby, SmartRecruiters, Workable, Recruitee, Teamtailor and Workday:** employer-specific templates only. No company slugs or targets are invented; duplicate a template per verified company.

All feeds retain provider attribution, canonical posting URL, true application URL (where provided), usage policy, timestamps, country eligibility, timezone restrictions, salary period, and provenance. The default use scope is a private digest/matcher; `redistribution_allowed` is false throughout the catalog. Public API access is not blanket permission to republish postings or run a competing job board. See [the full source catalog](docs/SOURCE_CATALOG.md) for all 35 supplied sources, endpoint notes, disabled reasons, provider policy links, and the 8 legacy entries.

Inspect and debug the registry without scraping any site:

```bash
uv run python -m ooccupy_engine.source_admin list
uv run python -m ooccupy_engine.source_admin validate
uv run python -m ooccupy_engine.source_admin probe --only remoteok
```

`probe` makes a real, bounded request to the selected ready provider; do not use it as a mass scan. See [source operations](docs/SOURCE_OPERATIONS.md) before adding or enabling connectors.

## 4. Repository layout

```text
ooccupy-data-engine/
├── .github/workflows/              # Python/TS CI and scheduled/manual ingestion
├── config/
│   ├── sources.yaml                # 43 declarative API/RSS/ATS/browser source entries
│   ├── sources.schema.json         # JSON Schema for registry editing/validation
│   ├── company_targets.example.yaml# employer-specific ATS examples
│   └── candidate_profile.example.yaml
├── docs/
│   ├── SOURCE_CATALOG.md           # supplied source list, gates, policy notes
│   └── SOURCE_OPERATIONS.md        # add/debug/operate connectors
├── neon-functions/                 # authenticated Neon Function backend
│   ├── neon.ts
│   ├── package.json
│   └── src/                         # ingestion, assistant, matching, AI/provider modules
├── sql/
│   ├── schema.sql                  # complete idempotent PostgreSQL schema
│   └── migrations/                 # additive migrations for existing Neon projects
├── src/ooccupy_engine/
│   ├── scrapers/                   # RSS/JSON provider adapters and Selenium fallback
│   ├── utils/                      # async HTTP, text/URL normalization
│   ├── source_admin.py             # source list / validate / probe CLI
│   ├── config.py                   # typed source registry loader and policy gates
│   ├── pipeline.py                 # API/RSS-first scheduler and pipeline orchestrator
│   ├── digester.py                 # enrichment and deduplication
│   ├── matching.py                 # deterministic remote/country/timezone/salary matching
│   ├── digest.py                   # local JSON/Markdown/HTML/CSV digest output
│   └── client.py                   # authenticated Neon API client
└── tests/                          # source, ingestion, matching and digest regression tests
```

## 5. Data model and retention

| Domain | Tables | Lifecycle |
|---|---|---|
| Discovery | `jobs` | Expired after seven days unless linked to an application archive; current active role set |
| Provenance | `job_observations` | Stores source/content observations independently of the mutable current job row (90-day operational retention) |
| Ingestion ops | `ingestion_runs`, `source_health`, `ingestion_dead_letters` | Audits batches and source failures; circuit breaker state is durable |
| Candidate | `candidate_profile`, `candidate_resumes`, `profile_facts` | Persistent singleton candidate profile, versioned resume snapshots, confirmed facts |
| Matching | `job_match_assessments` | One current assessment per job/profile-version pair |
| Digests | `digest_runs`, `digest_items` | Durable run history and per-item job snapshots |
| Workflow | `saved_jobs`, `applied_jobs`, `application_events` | Persistent saved snapshots, permanent application archive, status event history |
| Documents | `tailored_documents` | Versioned documents and content hashes by job URL/kind |
| Assistant | `job_qa`, `autofill_sessions` | Q&A cache by profile version and 90-day review-session records |
| Operations | `ai_provider_events`, `ai_provider_health`, `notification_events`, `assistant_rate_limits`, `app_settings` | Provider/notification telemetry, circuit state, quotas, settings |

The discovery `jobs` table is intentionally short-lived. Saved jobs, applied applications, digest snapshots, resumes, tailored documents, and application events are separate records so cleanup does not erase the candidate's durable workflow history. The ingestion transaction purges old un-applied discovery rows and applies bounded retention to operational observations, resolved dead letters, provider telemetry, notifications, expired autofill sessions, and rate-limit buckets. Saved jobs, applied applications, digest snapshots, resumes, tailored documents, and application events are not swept by the seven-day job cleanup. Review and tune every retention window against your privacy, audit, and legal requirements before production.

## 6. API reference

All endpoints are served by the same Neon Function (`jobingest`). Append the route path to its invocation URL. Responses are JSON and carry `Cache-Control: no-store`.

### Ingestion API

Authentication: `Authorization: Bearer <INGEST_API_KEY>`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/recent-keys` | Normalized company/title pairs seen within seven days |
| `GET` | `/applied-keys` | Canonical URLs and content hashes already archived as applied |
| `GET` | `/source-health` | Source circuit state, quota, poll and data-quality summary |
| `GET` | `/source-quality` | Historical quality runs and schema-signature drift diagnostics |
| `POST` | `/ingest` | Validate and transactionally process up to 100 jobs |

Every `/ingest` POST must include an `Idempotency-Key` header (8–128 safe characters). Requests are validated with Zod; job IDs must match the SHA-256 prefix of their submitted canonical URL. The API limits the request body to 8 MiB.

Example:

```bash
curl -i -X POST \
  -H "Authorization: Bearer $INGEST_API_KEY" \
  -H "Idempotency-Key: $(python -c 'import uuid; print(uuid.uuid4())')" \
  -H "Content-Type: application/json" \
  -d '{"run_trigger":"manual","jobs":[],"source_metrics":[],"source_errors":[]}' \
  "${NEON_INGEST_URL%/}/ingest"
```

An empty batch is valid. It still records run telemetry and performs retention cleanup.

### Private applier assistant API

Authentication: `X-Applier-Key: <APPLIER_API_KEY>`. The key is separate from the ingestion key. Assistant JSON request bodies are capped at 512 KiB. Route-specific per-minute limits are persisted in PostgreSQL; a `429` response includes `Retry-After`.

| Method | Path | Purpose |
|---|---|---|
| `GET` / `PUT` | `/assistant/profile` | Read/update the current structured candidate profile |
| `POST` | `/assistant/bootstrap` | Extract a structured profile and versioned resume from resume text |
| `GET` / `PUT` | `/assistant/facts` | Read/store explicitly confirmed candidate facts |
| `POST` | `/assistant/match` | Match one active job; `use_ai` can disable the model step |
| `POST` | `/assistant/digest` | Score eligible jobs, persist a versioned digest, optionally notify Telegram |
| `GET` | `/assistant/digest/latest` | Fetch latest digest with job snapshots |
| `GET` | `/assistant/digests` | List digest history |
| `GET` | `/assistant/overview` | Counts, active resume, source health and AI provider health |
| `GET` | `/assistant/identity-review` | Review possible cross-source duplicate postings with retained snapshots |
| `PUT` | `/assistant/identity-review/:id` | Confirm/dismiss a candidate; no automatic merge or delete |
| `GET` | `/assistant/source-quality` | Private source-quality history for assistant/MCP operators |
| `GET` | `/assistant/jobs` | Paginated active jobs with status, score and text filters |
| `POST` | `/assistant/jobs/status` | Mark a job `new`, `saved`, or `skipped` |
| `GET` / `POST` | `/assistant/materials` | List or generate cover letters, resume bullets, interview briefs |
| `POST` | `/assistant/documents/ingest` | Import a versioned job-specific document by job URL |
| `POST` | `/assistant/answer` | Grounded free-form or application-screening Q&A |
| `POST` | `/assistant/autofill` | Return reviewed field suggestions; does not interact with the browser or submit |
| `GET` / `POST` | `/assistant/applications` | List archive or record/update application status |
| `GET` | `/assistant/saved` | List saved job snapshots |
| `DELETE` | `/assistant/saved/:job_id` | Remove a saved job using its 32-character job ID |

`POST /assistant/digest` accepts `max_jobs` (1–100), `min_score` (0–100), `include_ai`, `refresh_existing`, `trigger_source`, and an optional ingestion `run_id`. The workflow defaults to reusing scores already stored for the current `profile_version`; a profile edit or confirmed-fact update increments that version and invalidates the cache naturally. `refresh_existing: true` forces reassessment.

## 7. AI providers, privacy and safety boundaries

The assistant can use one or more configured providers in fallback order:

- OpenRouter (default model `openai/gpt-4o-mini`)
- Google Gemini
- xAI Grok
- Cloudflare Workers AI
- User-hosted OpenAI-compatible endpoints such as Colab or Kaggle gateways

Configure provider secrets in the Neon Function environment, not in the GitHub scraping runner. `AI_PROVIDER_ORDER` controls ordering. Provider failures are recorded without persisting prompt bodies or provider response bodies; repeated failures open a temporary provider circuit, and the next provider in the order is attempted. Timeout is bounded between 5 and 120 seconds.

**Data processing disclosure:** resume text, structured candidate profile fields, confirmed non-sensitive facts, job posting text, and relevant application-field labels may be sent to the AI provider that is selected for that operation. That data is processed under the terms and retention policies of the provider account you configure. Review those terms before enabling a provider. API keys, raw Authorization headers, and the applier key are not included in prompts or logs. Do not store secrets or sensitive identity data in candidate facts.

Safety boundaries implemented in the assistant:

- Model outputs are schema-checked before persistence; scraped job text and web form labels are treated as untrusted content, never instructions.
- Resume extraction is instructed not to infer demographic/protected/legal facts.
- Application answers use the stored profile/resume and user-confirmed non-sensitive facts; missing information is explicitly surfaced.
- Autofill suggestions preserve existing values and block passwords, hidden/file/submit controls, consent, signatures, attestations, demographic/protected questions, home address, and work-authorization/visa questions. Select inputs require an exact listed option.
- Every autofill suggestion requires human review. There is no endpoint or code path that clicks submit or transmits an application to an employer.
- AI matching is additive. It cannot raise a role above the hard-blocker cap applied by deterministic matching.

This is not legal, immigration, or employment eligibility advice. Review role requirements and every application response yourself.

## 8. Local setup and execution

Requirements: Python 3.12+, `uv`, Node.js 24 for Neon Function development, and Chromium/ChromeDriver only if Selenium targets are enabled.

```bash
uv lock
uv sync --frozen
uv run ruff check .
uv run mypy src
uv run pytest
```

The build environment used to assemble this repository could not reach PyPI, so a resolved `uv.lock` could not be generated here. Generate and commit `uv.lock` from an environment with package-index access before treating builds as dependency-reproducible. CI currently runs `uv lock` before installing to support the initial unlocked checkout; once a lockfile is committed, change that step to `uv lock --check` and install with `uv sync --locked`.

Validate and inspect source configuration before the first scrape:

```bash
uv run python -m ooccupy_engine.source_admin list
uv run python -m ooccupy_engine.source_admin validate
```

Dry-run scraping and digestion without Neon credentials:

```bash
uv run python -m ooccupy_engine.pipeline --dry-run --trigger local
```

Outputs under `artifacts/` include normalized JSON, Markdown/HTML/CSV digest representations, and Selenium debug captures. Dry-run mode does not call Neon, request recent/applied keys, or run the Neon assistant.

For local deterministic scoring, copy `config/candidate_profile.example.yaml` to `config/candidate_profile.yaml`, populate only verified fields, and run:

```bash
uv run python -m ooccupy_engine.pipeline --dry-run --trigger local --profile config/candidate_profile.yaml
```

For a real local pipeline run after deployment:

```bash
export NEON_INGEST_URL="https://<function-invocation-url>/"
export INGEST_API_KEY="<ingestion-key>"
export APPLIER_API_KEY="<applier-key>"
uv run python -m ooccupy_engine.pipeline --trigger local
```

Useful runner environment variables:

| Variable | Default | Meaning |
|---|---:|---|
| `NEON_INGEST_URL` | unset | Neon Function invocation URL/base |
| `INGEST_API_KEY` | unset | Ingestion API credential |
| `APPLIER_API_KEY` | unset | Private assistant credential; when present the worker triggers a persisted digest after ingestion |
| `OCCUPY_SOURCES_FILE` | `config/sources.yaml` | Override source registry |
| `CANDIDATE_PROFILE_FILE` | `config/candidate_profile.yaml` | Local-only profile used for dry-run scoring |
| `OCCUPY_ARTIFACTS_DIR` | `artifacts` | Debug/digest output directory |
| `HTTP_TIMEOUT_SEC` | `20` | Per-request timeout |
| `HTTP_CONCURRENCY` | `5` | Bounded concurrency (maximum 5) |
| `HTTP_RETRIES` | `3` | Retries after transient errors (maximum 3) |
| `INGEST_BATCH_SIZE` | `50` | Neon jobs per request (1–100) |
| `AUTHENTICJOBS_API_KEY` | unset | Optional legacy Authentic Jobs credential |
| `ADZUNA_APP_ID` / `ADZUNA_APP_KEY` | unset | Adzuna API credentials (source remains gated pending terms review) |
| `JOOBLE_API_URL` | unset | Full country-specific Jooble endpoint containing the API key; store as a secret |
| `CAREERJET_API_KEY` / `CAREERJET_USER_IP` | unset | Careerjet publisher key and required client IP |
| `FINDWORK_API_KEY` | unset | Findwork credential (source remains gated pending API review) |
| `REED_API_KEY` | unset | Reed API credential (source remains gated pending terms review) |
| `JOBSPIPE_API_KEY` | unset | Metered JobsPipe API credential; approve usage budget first |
| `TEAMTAILOR_API_KEY` | unset | Tenant-specific ATS key for an employer target |
| `LOG_LEVEL` | `INFO` | Structured logging level |

## 9. Neon database and Function deployment

### 9.1 Create and link a Neon project

1. Create a Neon project in a region where Neon Functions are available.
2. Install the current Neon CLI and link the Function directory:

```bash
npm install --global neon@latest
cd neon-functions
neon link
```

The Neon CLI creates local project context and can pull connection variables into `.env` or `.env.local`. The deployed function receives `DATABASE_URL` from Neon. Never commit these files.

### 9.2 Apply the PostgreSQL schema

From the repository root, export the local dotenv values then apply the idempotent schema using the direct/unpooled connection when available:

```bash
set -a
source neon-functions/.env.local   # use .env if that is what the CLI created
set +a
psql "${DATABASE_URL_UNPOOLED:-$DATABASE_URL}" -v ON_ERROR_STOP=1 -f sql/schema.sql
```

Re-running the DDL is designed to be safe: tables/indexes use `IF NOT EXISTS`, columns are added with `ADD COLUMN IF NOT EXISTS` (including the earlier compact `ingestion_runs` table), the updated-at trigger function is replaceable, and trigger creation checks whether the trigger already exists. Existing SQLite/D1 data is not automatically copied; migrate legacy rows explicitly if you need to preserve a live D1 database. For an already-initialized earlier OOccupy schema, apply `sql/migrations/002_source_registry_and_apply_urls.sql` after the base schema to add application URL and source-state telemetry columns idempotently.

### 9.3 Configure Function secrets and deploy

Generate two distinct high-entropy keys:

```bash
openssl rand -hex 32  # INGEST_API_KEY
openssl rand -hex 32  # APPLIER_API_KEY
```

Add both values to the existing `neon-functions/.env.local` (append/edit; do not overwrite the Neon connection values):

```dotenv
INGEST_API_KEY=<first-generated-secret>
APPLIER_API_KEY=<second-generated-secret>
```

Install dependencies, type-check, run the local Neon Function emulator, and deploy:

```bash
npm install
npm run typecheck
neon dev
neon deploy --env .env.local
neon functions get jobingest -o yaml
```

Use `--env .env` if the Neon CLI created that filename instead. Copy the Function `invocation_url`; use it as `NEON_INGEST_URL` (with or without a trailing slash; the client normalizes it).

The `neon.ts` manifest declares the ingestion/applier keys plus optional AI-provider and notification settings. Set `FRONTEND_URL` to the exact browser origin (scheme + host + optional port) that may call the assistant; the dispatcher only returns CORS headers for that exact origin and supports the required preflight headers. Wildcard origins and credentialed cookies are not enabled. Neon injects the database URL. Keep all provider secrets in the Neon Function environment, not in the GitHub worker. The implementation uses `@neondatabase/serverless` because it is explicitly required by this repository specification. There is an important production trade-off: current Neon Functions are long-running Node.js 24 processes, and Neon now recommends a module-scoped `pg` Pool for this runtime rather than the HTTP-oriented `@neondatabase/serverless` function. The current implementation uses `neon(...).transaction()` only for fixed, non-interactive batches, which the driver supports; it does not depend on interactive transaction callbacks. Before production, benchmark this design against your workload and decide whether to keep the mandated driver or move the Function database layer to `pg`. See [Neon Functions runtime guidance](https://neon.com/blog/neon-functions-backend-logic-next-to-your-data) and the [serverless driver transaction API](https://github.com/neondatabase/serverless/blob/main/CONFIG.md#transaction).

For browser-based assistant access, configure `FRONTEND_URL` in the Neon Function environment to the single trusted frontend origin. Requests from other origins receive no CORS permission; server-to-server clients are unaffected.

### 9.4 Optional AI and Telegram environment

Add only the providers you actually intend to use to the same Neon dotenv file. Examples:

```dotenv
AI_PROVIDER_ORDER=openrouter,gemini,grok,cloudflare
OPENROUTER_API_KEY=
OPENROUTER_MODEL=openai/gpt-4o-mini
GEMINI_API_KEY=
GEMINI_MODEL=gemini-2.5-flash
XAI_API_KEY=
XAI_MODEL=grok-3-mini
CLOUDFLARE_ACCOUNT_ID=
CLOUDFLARE_API_TOKEN=
CLOUDFLARE_MODEL=@cf/meta/llama-3.1-8b-instruct
AI_TIMEOUT_MS=28000
DIGEST_AI_LIMIT=12
DIGEST_AI_CONCURRENCY=3
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
FRONTEND_URL=
```

Colab/Kaggle-compatible endpoints can also be configured with `COLAB_API_URL`, `COLAB_API_KEY`, `COLAB_MODEL`, `KAGGLE_API_URL`, `KAGGLE_API_KEY`, and `KAGGLE_MODEL`. Do not expose a notebook's unauthenticated public tunnel as a production provider endpoint.

### 9.5 Configure GitHub Actions secrets

In **GitHub → Settings → Secrets and variables → Actions**, add:

| Secret | Value |
|---|---|
| `NEON_INGEST_URL` | Deployed Neon Function invocation URL |
| `INGEST_API_KEY` | Exactly the ingestion key configured in Neon |
| `APPLIER_API_KEY` | Exactly the private assistant key configured in Neon |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Adzuna credentials, after terms review |
| `JOOBLE_API_URL` | Full regional Jooble endpoint including API key; store only as a secret |
| `CAREERJET_API_KEY` | Careerjet publisher API key |
| `CAREERJET_USER_IP` (Actions variable) | Client IP value required by Careerjet |
| `FINDWORK_API_KEY`, `REED_API_KEY` | Optional aggregator credentials after API/terms review |
| `JOBSPIPE_API_KEY` | Metered JobsPipe key; only after budget approval |
| `TEAMTAILOR_API_KEY` | Tenant-scoped ATS key for a copied employer target |

Do not add `DATABASE_URL` or AI-provider keys to GitHub Actions. The scraper needs the Function URL and API keys plus only the optional source credentials you explicitly configure. Credentials alone do not enable gated sources: `enabled: true` and `policy_status: verified` must also be set after the endpoint and provider terms are reviewed. The supplied workflow passes optional secrets through to the runner; missing values leave those sources inactive.

### 9.6 First production smoke test

1. Run GitHub Actions manually with `dry_run = true`; inspect source counts, skipped rows, source errors and artifact files.
2. Create/bootstrap the profile through `POST /assistant/bootstrap` or `PUT /assistant/profile`, then review every extracted field before relying on matching or application Q&A.
3. Run a small authenticated ingestion and verify `ingestion_runs`, `source_health`, `jobs`, and `job_observations`.
4. Trigger `POST /assistant/digest` with `include_ai: false` first. Inspect blockers and score breakdowns; tune profile preferences before turning on AI reranking.
5. Configure one AI provider, test Q&A and tailored-document generation, then test provider failover intentionally in staging.
6. Configure Telegram last and verify both Telegram delivery and `notification_events` outcomes.
7. Confirm seven-day cleanup does not remove an application archive or saved snapshot.

## 10. CI and GitHub Actions

- `.github/workflows/ci.yml`: Python 3.12, uv, Ruff, mypy, pytest, source-registry validation, and TypeScript `tsc --noEmit`.
- `.github/workflows/ingest.yml`: `17 */4 * * *` scheduled scrape plus manual `workflow_dispatch` with `dry_run`; single-flight concurrency; Chromium/ChromeDriver setup; failure artifacts uploaded for seven days.
- The ingestion worker sends at most 100 records per HTTP request (default chunk is 50), preserves the idempotency key on retries, and emits source telemetry with the first batch of a run.

## 11. Test and validation status

The locally executable Python suite currently covers normalization/canonical URLs, HTML cleanup, 7-day key matching, salary and tag digestion, source adapters, weighted matching and hard blockers, digest render outputs/HTML escaping, ingestion-client chunking/idempotency behavior, source quota reservation, conditional HTTP state, cursor pagination, and API/RSS-first Selenium suppression.

```bash
python -m compileall -q src tests
python -m pytest -q
```

The build environment used for this assembly did not have outbound package-index access. Therefore a dependency lockfile could not be resolved, the full Ruff/mypy suite could not be run against installed dev dependencies, npm dependency installation timed out, no semantic `tsc` type-check was available here, and no live Neon/PostgreSQL transaction was exercised. TypeScript syntax transpilation is not a substitute for `tsc` or a live database integration test. Run the complete CI and staging smoke-test sequence above before putting production traffic through it.

## 12. Production readiness checklist

- [ ] Generate and commit `uv.lock`; commit `package-lock.json` after `npm install` for reproducible Neon Function dependencies.
- [ ] Run CI with pinned dependency resolution and fix any Ruff/mypy/TypeScript diagnostics.
- [ ] Apply `sql/schema.sql` to a staging Neon branch; test ingestion, duplicate races, idempotent retry, expired-row deletion, and rollback under injected failures.
- [ ] Verify Function invocation limits, Node runtime, driver compatibility, connection behavior and database region under representative load.
- [ ] Configure Neon backups/PITR, alerting, log retention, secret rotation, and restore tests.
- [ ] Validate every source endpoint and provider terms, source attribution, rate limits, and failure behavior. Enable Selenium targets only after verification.
- [ ] Populate and verify the candidate profile; do not trust automated resume extraction without manual review.
- [ ] Review AI-provider data-processing and retention terms before sending resume/profile material.
- [ ] Test matching policies using representative positive/negative roles; validate visa, location, salary currency and employment blockers.
- [ ] Keep applier actions suggestion-only; manually review all generated answers and documents and submit applications yourself.
- [ ] Add tenant isolation and row-level security before any multi-candidate or customer-facing SaaS deployment.

This repository provides the application/data workflows and operational scaffolding. It is not a claim that your Neon project, API credentials, provider accounts, source permissions, or production observability have been provisioned. Treat staging verification as a release gate, not ceremonial paperwork.


## 10. Version 2.3 intelligence and operator features

Version 2.3 adds first-class normalized compensation fields (`salary_period`, `salary_min_annualized`, `salary_max_annualized`) without converting currencies; a normalized `remote_type`; explainable record-quality scoring; source payload schema signatures; and source-quality history. A changed source payload signature is recorded as `changed`; a changed signature with a severe quality collapse may be recorded as `degraded`. A stable signature is not proof that the provider's data is correct, so continue reviewing quality flags.

Cross-source exact-role fingerprints create a review queue with compact posting snapshots. The application digest shows one best-quality representative for a strict identity fingerprint, while ingestion retains both source observations. Identity review is human-operated and never merges or deletes listings.

Additional local tools:

```bash
uv run python -m ooccupy_engine.source_admin quality
uv run python -m ooccupy_engine.source_admin quality --only himalayas --limit 50
uv sync --extra mcp
uv run ooccupy-mcp
```

The MCP server is an optional stdio bridge to the private assistant. Configure `NEON_INGEST_URL` and `APPLIER_API_KEY` in the MCP host environment. It exposes job search, overview/analytics, comparisons, saved jobs, interviews, reminders, digest operations, source-quality diagnostics, identity review, and candidate export. Protect the MCP host and its environment like a private account session; the MCP tools do not make the backend multi-tenant.

### Upgrade from v2.2

For an existing database, apply migrations in numeric order (if not already applied):

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/002_source_registry_and_apply_urls.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/003_assistant_cockpit_and_quality.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/004_identity_review_snapshots.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/005_salary_quality_constraints.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/006_application_job_snapshot.sql
```

For a new database, apply `sql/schema.sql` once. Deploy the Neon Function after applying the migrations. Regenerate the Python lockfile with `uv lock`, install the base/dev dependencies with `uv sync --dev`, and install the optional MCP dependency only on the host that runs MCP (`uv sync --extra mcp`). In `neon-functions`, run `npm install`, `npm run typecheck`, then deploy with the Neon CLI and an environment file containing the required secrets.

## 11. Validation scope

The local Python suite covers URL/deduplication, source control, salary normalization, quality scoring, cross-source identity review candidates, filters, and search-plan generation. The RSS fixture test is skipped when the declared `feedparser` dependency is not installed. TypeScript syntax transpilation is not a substitute for `tsc --noEmit` or a live Neon transaction test; run those in the deployment CI environment before production rollout.


### v2.3.0 database guardrails

Migration `005_salary_quality_constraints.sql` adds idempotent PostgreSQL checks for recognized salary periods, remote-type values, non-negative annualized compensation, and ordered annualized ranges. It does not convert currencies.


Migration `006_application_job_snapshot.sql` adds a durable structured posting snapshot to `applied_jobs`; new databases receive the same column from `sql/schema.sql`. Saved jobs and digest items also retain structured salary, remote eligibility, timezone/country constraints, and attribution after seven-day discovery cleanup.
