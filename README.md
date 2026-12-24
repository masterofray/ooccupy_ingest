# OOCCUPY Data Engine

**Release: 1.2.2**

**Job discovery, normalization, matching, digest orchestration, job-application preparation (`jobapply`), Ollama-powered Agentic AI evaluation (`agentic`), and application-assistant backend.** This repository is the standalone data and application workflow service intended to sit behind a job-search UI or private assistant.

It is deliberately more than a scraper. The Python worker discovers, quality-scores, identity-checks, and digests roles; Neon PostgreSQL retains the job and candidate state; the Neon Function provides authenticated ingestion, explainable matching, digest history, tailored materials, application Q&A, and conservative form-assistance suggestions; and the local/CI `jobapply` + `agentic` modules prepare review-ready application kits and tailored cover letters using cloud or self-hosted Ollama (Google Colab / Kaggle) models.

> **Deployment scope:** the current candidate domain is a single private profile (`candidate_profile.id = 1`) protected by one `APPLIER_API_KEY`. It is suitable as a single-candidate personal system. It is **not** a multi-tenant SaaS implementation. Add tenant IDs, ownership constraints/RLS, per-user credentials, and per-tenant rate limiting before serving multiple candidates.

## 1. System architecture
![system architecture](./assets/neonflow.webp)

The Python worker never connects directly to PostgreSQL for ingestion. It communicates with the Neon Function over HTTPS, and the Neon Function is the authority for final deduplication and database writes. The optional `jobapply` module can additionally connect to PostgreSQL (`DATABASE_URL`) solely for caching cover letters, tracking AI errors, and logging application-review state.

## 2. What the platform does

### Discovery and ingestion

* Concurrent RSS/Atom and JSON collection through `httpx.AsyncClient`, bounded by a semaphore, source-specific delays, timeouts, retries, exponential backoff, and jitter.

* Independent source error handling. One feed failure does not stop the rest of the run.

* Optional Selenium/Chromium collection with explicit waits, context-managed driver shutdown, and timestamped screenshot/HTML debug artifacts on failure.

* Canonical URL normalization, deterministic 32-character SHA-256 URL IDs, company/title normalization, HTML sanitization, salary/remote/visa/employment/seniority parsing, keyword tags, content hashes, and source-aware in-batch deduplication. Identical roles from different providers are retained as observations for cross-source review; the human-facing digest selects one best-quality representative.

* Server-side seven-day `(company_norm, title_norm)` deduplication, permanent already-applied suppression, URL reactivation, source observations, and serializable batch writes.

* Idempotent ingestion requests. A retry with the same `Idempotency-Key` and identical request payload returns the original audit result; reusing a key with a different payload returns `409`.

* Source health tracking and a circuit breaker. A source that fails repeatedly is temporarily quarantined so scheduled runs do not keep hammering it.

### Candidate profile and resume intelligence

* Resume-text bootstrap into a structured candidate profile, with extracted fields constrained by a Zod schema.

* Versioned resume history and profile versioning. Profile/fact changes increment the version, so prior match assessments and Q&A caches remain attributable to the profile they used.

* Explicit, user-confirmed candidate facts. Facts have category and sensitivity metadata; sensitive facts are excluded from normal application Q&A context and form suggestions.

* Editable target titles, anchor/primary/secondary skills, seniority, location/country, salary expectations, remote policy, allowed countries, and employment-type preferences.

### Job matching and digests

* Deterministic weighted scoring across skills, target-title relevance, seniority, location/remote eligibility, and salary.

* Hard blockers for incompatible remote/onsite preferences, explicit geography restrictions, required visa sponsorship signals, and disallowed employment types. A hard blocker caps the score below the strong-match band.

* Explainability: score breakdown, matched/missing skills, strengths, gaps, blockers, and optional AI reasoning are persisted separately.

* Optional AI assessment to augment deterministic signals, with model/provider information retained. AI scoring does not override deterministic hard blockers.

* Persisted digest runs and ranked digest items, including immutable job snapshots so digest history remains useful after seven-day job cleanup.

* Digest summary with priority notes and optional Telegram delivery of the top roles. Notification delivery attempts are recorded separately from digest persistence.

* Existing assessments for the current profile version are reused by default. Set `refresh_existing: true` to recompute them.

### Applier assistant (Neon Function)

* Candidate-grounded application screening Q&A. Missing facts are surfaced as `needs_user_input`; the assistant is instructed not to invent work history, qualifications, metrics, eligibility, salary history, or personal facts.

* Tailored cover letters, resume bullets, and interview briefs stored as versioned documents with content hashes and provider/model provenance.

* External document ingestion for a known job URL, including canonical job identity and versioned document storage.

* Saved-job workflow and permanent applied-job archive. The archive survives deletion of the source job row and uses soft job identity, URL, and content hash to avoid repeat applications.

* Application status transitions (`applied`, `interview`, `offer`, `rejected`, `withdrawn`) and append-only application events.

* Form-field suggestion endpoint. It preserves prefilled values, blocks sensitive and consent/attestation fields and unsafe control types, requires exact select-option matches, records an expiring review session, and **never submits an application**. A human must verify every suggested field and submit it themselves.

* Persistent rate limiting for private assistant routes using a SHA-256 hash of the API key, not the raw secret.

### Centralized configuration (`configs/`)

All settings and defaults for `jobapply` and `agentic` are consolidated outside feature folders:

* `src/ooccupy_engine/configs/configuration.ini` — plain-text defaults under `[jobapply]` and `[ollama_agent]`.

* `src/ooccupy_engine/configs/jobapplyconf.py` — typed loader merging `configuration.ini`, `config/candidate_profile.yaml`, and environment variables (honoring `JOBAPPLY_PROFILE`).

* `src/ooccupy_engine/configs/logger.py` — structured logging honoring `LOG_LEVEL`.

* `src/ooccupy_engine/configs/config.py` — source registry loader and policy gates.

### JobApply review-queue engine (`jobapply/`)

A local/CI package that takes `digest.json`, validates your CV URL, filters jobs against `config/candidate_profile.yaml`, drafts tailored cover letters with configured failover (**Gemini → OpenRouter → xAI Grok → Ollama**), and writes a review-ready queue. Its separate Playwright `fill` path can submit only the configured Greenhouse, Lever, and Ashby ATS forms, and only after three opt-ins, hard gates, idempotency checks, caps, screenshot capture, and Neon intent persistence all pass.

> **Important:** submission is disabled unless `[jobapply.submit] enabled=true`, `JOBAPPLY_ALLOW_SUBMIT=true`, and the CLI flag `--submit` are all present. A `STOP` file at `artifacts/jobapply/STOP` or `JOBAPPLY_KILL=true` blocks every click. CAPTCHA, login walls, bot defenses, sensitive legal/demographic/financial questions, and unknown required questions stop with `NEEDS_HUMAN`; no solver, stealth, or evasion is used. The ATS allowlist is an explicit owner decision, not a claim that those employers permit automation.

See `src/ooccupy_engine/jobapply/README.md` for full command usage, architecture, and troubleshooting.

### Agentic AI evaluator (`agentic/`)

A standalone multi-step AI evaluator that prefers self-hosted **Ollama** on Google Colab or Kaggle and falls back to Gemini, OpenRouter, or xAI Grok if the tunnel, bearer token, or configured Ollama model is unavailable (with optional **LangGraph** orchestration):

1. **Blocker Check (`check_blockers`)** — fast Python rules (invalid URL, blocked domains such as `linkedin.com`, already-applied tracker check, `excluded_titles`, strict location mismatch).

2. **Fit Evaluation (`evaluate_fit`)** — structured JSON scoring (`fit_score`, `confidence`, `should_apply`, `location_ok`, `visa_ok`, `strengths`, `gaps`, `short_pitch`, `reasoning`) labeled as `APPLY_READY`, `NEEDS_REVIEW`, or `SKIP`.

3. **Cover Letter Drafting (`draft_cover_letter`)** — drafts tailored cover letters using the active provider, with smaller Ollama models/backup tunnels and cloud provider failover.

4. **Application Kit Builder (`build_application_kit`)** — writes `agent_decisions.{json,md}` and per-job kits under `agent_kits/`.

Key modules:

* `ollama_client.py` — async `asyncio` + `httpx` client with bearer-token health checks, configured-model validation, retries, URL failover, and backup model fallback.

* `langgraph_workflow.py` — optional **LangGraph** state graph adding a self-critique cover-letter loop (`draft_cover` → `quality_check` → revise up to 2 times). Falls back cleanly if `langgraph` is not installed.

* `notifier.py` — fail-soft Gmail SMTP error/timeout alerts (defaults to `AGENTIC_ALERT_EMAIL`).

See `src/ooccupy_engine/agentic/README.md` for the full end-user guide and FAQ.

### Colab / Kaggle Ollama Notebook (`notebooks/`)

`notebooks/ooccupy_agentic_vllm.ipynb` turns a free **Google Colab** or **Kaggle** session into a private Ollama server for `agentic/`:

* Top **`#@param` Control Panel** to choose `RUN_MODE` (`auto`, `gpu`, or `cpu`), `MODEL_CHOICE`, and `CUSTOM_MODEL`.

* **Memory & anti-OOM guardrails** (`OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_NUM_GPU=0` in CPU mode, and watchdog auto-unload via `keep_alive=0`) to prevent sudden kernel restarts.

* **Model pull failover** and **tunnel failover** (ngrok → zrok → Cloudflare Quick Tunnel, with Cloudflare as the final fallback). Ollama remains on `127.0.0.1:11434`; a separate bearer-token gateway is exposed through the tunnel.

* **Rotating file logs** (`logs/colab_agent.log`, rotated at 5 MB) plus optional **email alerts** on error or session duration warning (`MAX_SESSION_WARN_HOURS`, default `10.0`).

See `notebooks/README.md` for step-by-step setup, secret toggles, and troubleshooting.

### Optional local Playwright automation (Windows 10 + WSL Ubuntu 24.04)

To automatically trigger **Runtime → Run all** on Google Colab every 2 hours using a persistent logged-in Chrome/Chromium profile (`~/colab-profile`), the companion automation bundle includes:

* `notebooks/scheduling/run_colab.py` — Playwright script using `launch_persistent_context`, stable DOM readiness checks, pop-up handling, `Control+F9` + menu fallback, rotating logs (`~/colab_runner.log`), error screenshots, and clean process teardown.

* `notebooks/scheduling/run_colab.sh` — Bash wrapper configuring WSLg display variables and activating your Python 3.13 venv.

* `notebooks/scheduling/setup_scheduler.ps1` — PowerShell script to wake WSL Ubuntu 24.04 and register a 2-hour Windows Task Scheduler job (more reliable than WSL `cron` on Windows 10).

See `notebooks/scheduling/INSTRUCTION.md` for the setup guide and Pre-Schedule Verification Checklist.

## 3. API/RSS-first source catalog and policy gates

`config/sources.yaml` is a declarative catalog of supplied and compatibility sources. The active remote-feed set is broader than the original core list and includes RemoteYeah and DevRemotely in addition to Remote OK, Remotive, Himalayas, We Work Remotely, Jobicy and Arbeitnow. Public feeds/APIs available without credentials include Remote OK, Remotive, Himalayas, We Work Remotely, Jobicy, Arbeitnow, RemoteYeah and DevRemotely. Jooble is enabled only when `JOOBLE_API_URL` is a complete HTTPS country-specific endpoint/key whose host matches the configured country; for Indonesia use `https://id.jooble.org/api/<KEY>`. The registry validates URL shape and regional host without printing the key, but only a live provider response can confirm that the credential is active. The collector caps Jooble at eight initial requests per run and 100 per day. Adzuna, Findwork and Reed become ready when their credentials are present. Careerjet and other owner/contract-gated sources remain gated until their provider-specific setup and usage terms have been reviewed.

Before deploying updated Neon Functions, apply `sql/migrations/009_source_health_failure_classes.sql` once to the existing database (Neon SQL Editor or `psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/009_source_health_failure_classes.sql`). This adds the durable failure-class and source-cooldown columns used by `/source-health` and `/ingest`. The GitHub workflow does not auto-run migrations.

Source failures are isolated. The pipeline records `failure_class`, HTTP status, and a persisted source cooldown. It retries only bounded transient network errors, 408/425/429 and eligible 5xx responses; permanent 400/401/403/404/410/422 failures are not retried. Partial failures remain visible as `DEGRADED_PARTIAL_SOURCE_FAILURE`, but the workflow succeeds when source coverage meets `[source_health] min_successful_coverage` (default 50%). Override with `MIN_SUCCESSFUL_SOURCE_COVERAGE`; set it to `1.0` for strict all-source coverage. No-ready-source, all-source-failed, no-source-polled, empty-results (existing policy), and Neon ingestion failures still return non-zero. See [source failure and Jooble 403 runbook](docs/SOURCE_CATALOG.md#source-failure-health-and-jooble-403) and `artifacts/source_diagnostics.json`.

The collector prefers official API/RSS access over browser automation. Playwright remains a separate active ingestion backend for permitted public career pages and pages without a supported API/feed; its source definitions use `type: playwright`, bounded same-host pagination, explicit host allowlists and challenge detection. An API/RSS source is preferred when one exists for the same source group; this avoids scraping a portal that provides an official feed and does not disable the Playwright collector.

Important source-specific handling:

* **Himalayas:** uses cursor pagination, preserves country and timezone restrictions, and stores its `applicationLink` separately from the job-page `guid`. Apply actions must use the provider's application link.

* **Remotive:** polled no more than four times per day, with its delayed-feed and attribution restrictions retained. Its jobs are not syndicated to third-party job boards.

* **Remote OK / We Work Remotely:** source attribution and links to original listings are retained.

* **Jobicy:** uses the current documented `/api/jobs` endpoint and cursor-aware pagination, with `geo=apac,anywhere` so listings explicitly scoped to Asia-Pacific or worldwide are included; individual eligibility is still checked downstream.

* **Remote.co:** blocked pending express written permission for aggregation/copying.

* **JobsPipe:** treated as a metered/credits-based API, not as a free unlimited source.

* **Adzuna:** enabled when both `ADZUNA_APP_ID` and `ADZUNA_APP_KEY` are present. The current endpoint is the UK (`gb`) search API; it is not an Indonesia-local source. Role keywords come from the candidate profile; location eligibility is handled by the matcher rather than a literal `where=remote` location filter.

* **Findwork:** enabled when `FINDWORK_API_KEY` is present and marked `owner_approved` for the owner's private personal-digest use. It sends up to four profile-derived role queries and uses `Authorization: Token ...`; verify your account's current API terms/limits. If the provider returns 401, confirm the key and auth scheme in your Findwork developer account.

* **Reed:** enabled when `REED_API_KEY` is present. The API is UK-specific; it uses Basic authentication (key as username, blank password), top-level list responses, and profile-derived keyword queries. Search does not hard-code `locationName=Remote`, which could act as an overly narrow location-name filter.

* **Arbeitnow:** the public API requires no token. It is enabled by default, returns up to 300 jobs per page, and is Europe-oriented; results may be sparse for Indonesia-only searches. The endpoint can be overridden by the optional GitHub Variable `ARBEITNOW_API`.

* **Careerjet:** remains disabled pending owner review. It requires a publisher key, `CAREERJET_USER_IP`, and `CAREERJET_REFERER` (the originating page URL) in addition to its documented required `user_agent` request parameter. A populated key alone does not enable it.

* **Jooble:** enabled when `JOOBLE_API_URL` is configured with the complete country-specific endpoint (including the API key). The Indonesia endpoint is `https://id.jooble.org/api/<KEY>`; current limits are 100 requests/day per regional key. The configured collector uses at most eight requests per run. **Teamtailor:** employer-specific only, pending a verified tenant and approved access.

* **Greenhouse, Lever, Ashby, SmartRecruiters, Workable, Recruitee, Teamtailor and Workday:** employer-specific templates only. No company slugs or targets are invented; duplicate a template per verified company.

All feeds retain provider attribution, canonical posting URL, true application URL (where provided), usage policy, timestamps, country eligibility, timezone restrictions, salary period, and provenance. The default use scope is a private digest/matcher; `redistribution_allowed` is false throughout the catalog. Public API access is not blanket permission to republish postings or run a competing job board. See [the source catalog](docs/SOURCE_CATALOG.md) and inspect `artifacts/source_diagnostics.json` after each run for ready/failed/empty/skipped source status, missing environment-variable names, query terms, and per-provider job counts.

Inspect and debug the registry without scraping any site:

```
uv run python -m ooccupy_engine.source_admin list
uv run python -m ooccupy_engine.source_admin validate
uv run python -m ooccupy_engine.source_admin probe --only remoteok

```

`probe` makes a real, bounded request to the selected ready provider; do not use it as a mass scan. See [source operations](https://www.google.com/search?q=docs%2FSOURCE_OPERATIONS.md) before adding or enabling connectors.

## 4. Repository layout

```text
ooccupy-data-engine/
├── .github/
│   └── workflows/
│       ├── dev_on_check.yml
│       ├── ingest.yml                  # Scheduled/manual ingest + jobapply + optional
│       └── validation.yml              # Python/TS CI checks
├── .gitignore
├── assets/
│   ├── jobapply/
│   │   ├── diagram_architecture_overview.png
│   │   ├── diagram_provider_failover.png
│   │   └── diagram_request_lifecycle.png
│   └── neonflow.webp
├── config/
│   ├── candidate_profile.yaml # Template for candidate_profile.yaml
│   ├── company_targets.yaml   # Employer-specific ATS examples
│   ├── search_filters.yaml    
│   ├── sources.schema.json    # JSON Schema for registry editing/validation
│   └── sources.yaml           # 43 declarative API/RSS/ATS/browser source entries
├── docs/
│   ├── PERSONAL_GUIDE.md
│   ├── REFERENCE_REVIEW.md
│   ├── SOURCE_CATALOG.md
│   └── SOURCE_OPERATIONS.md
├── neon-functions/
│   ├── local-server.mjs
│   ├── neon.ts
│   ├── package.json
│   ├── src/
│   │   ├── ai.ts
│   │   ├── assistant-matching.ts
│   │   ├── assistant-schema.ts
│   │   ├── assistant-workflow-schema.ts
│   │   ├── assistant-workflows.ts
│   │   ├── assistant.ts
│   │   ├── auth.ts
│   │   ├── db.ts
│   │   ├── index.ts
│   │   ├── ingest.ts
│   │   ├── recent-keys.ts
│   │   ├── schema.ts
│   │   └── url.ts
│   ├── tests/
│   │   └── neon-functions.test.ts
│   └── tsconfig.json
├── notebooks/
│   ├── ooccupy_agentic_vllm.ipynb   # Self-hosted VLLM agentic server (GPU/CPU/auto + anti-OOM)
│   ├── README.md               # Step-by-step notebook guide & troubleshooting
│   └── scheduling/
│       ├── INSTRUCTION.md
│       ├── run_colab.py
│       ├── run_colab.sh
│       └── setup_scheduler.ps1
├── pyproject.toml
├── README.md
├── sql/
│   ├── migrations/
│   │   ├── 002_source_registry_and_apply_urls.sql
│   │   ├── 003_assistant_cockpit_and_quality.sql
│   │   ├── 004_identity_review_snapshots.sql
│   │   ├── 005_salary_quality_constraints.sql
│   │   └── 006_application_job_snapshot.sql
│   ├── README.md
│   ├── schema.sql
│   └── verify_ingest_schema.sql
├── src/
│   └── ooccupy_engine/
│       ├── agentic/                    # Multi-step Ollama AI evaluator
│       │   ├── agent.py                # 4-step workflow & application kit builder
│       │   ├── langgraph_workflow.py   # Optional LangGraph self-critique cover-letter loop
│       │   ├── notifier.py             # Fail-soft Gmail SMTP alerts
│       │   ├── ollama_client.py        # Async HTTPX client + polling + failover
│       │   ├── README.md               
│       │   └── __init__.py             # Plain-English Agentic AI user guide
│       ├── configs/                # Centralized configuration & logging
│       │   ├── config.py           # Plain-text defaults ([jobapply], [ollama_agent])
│       │   ├── configuration.ini   # Typed config loader (env + INI + YAML profile)
│       │   ├── jobapplyconf.py     # Structured logger honoring LOG_LEVEL
│       │   ├── logger.py           # Source registry loader and policy gates
│       │   └── __init__.py
│       ├── connector/
│       │   ├── client.py
│       │   ├── quality.py
│       │   └── __init__.py
│       ├── core/
│       │   ├── constants.py
│       │   ├── identity.py
│       │   ├── models.py
│       │   ├── raw_models.py
│       │   ├── validators.py
│       │   └── __init__.py
│       ├── digests/
│       │   ├── digconstants.py
│       │   ├── digest.py
│       │   ├── digester.py
│       │   ├── digextractors.py
│       │   ├── digmodels.py
│       │   ├── renderers.py
│       │   └── __init__.py
│       ├── jobapply/               # Review-queue planner, CV validator, cover letters
│       │   ├── agent.py            
│       │   ├── client.py           # Local digest.json & Neon API loader
│       │   ├── coverletter.py      # OpenRouter -> Gemini -> Ollama failover
│       │   ├── database.py         # Optional PostgreSQL caching & logging
│       │   ├── matching.py         # Title/domain/URL rules
│       │   ├── models.py           
│       │   ├── planner.py          # Core filtering & ranking
│       │   ├── README.md           # application_tracker.json persistence
│       │   ├── resume.py           # HEAD check for CV PDF URL
│       │   ├── service.py          # Optional FastAPI HTTP wrapper
│       │   ├── tracking.py         # Plain-English JobApply user guide
│       │   ├── writer.py           # CSV/Markdown review queue + briefs/
│       │   ├── __init__.py
│       │   └── __main__.py         # CLI: plan, agent, stats, mark
│       ├── mcp/
│       │   ├── api_client.py
│       │   ├── exceptions.py
│       │   ├── mcp_server.py
│       │   ├── test_mcp.py
│       │   ├── tools.py
│       │   └── __init__.py
│       ├── pipeline.py
│       ├── scrapers/
│       │   ├── auth.py
│       │   ├── base.py
│       │   ├── json_parsers.py
│       │   ├── metadata.py
│       │   ├── parse_helpers.py
│       │   ├── rss_json.py
│       │   ├── rss_parsers.py
│       │   └── __init__.py
│       ├── search/
│       │   ├── filters.py
│       │   ├── matching.py
│       │   ├── salary.py
│       │   ├── search_plan.py
│       │   └── __init__.py
│       ├── selenium/
│       │   ├── debug_artifacts.py
│       │   ├── driver_context.py
│       │   ├── exceptions.py
│       │   ├── extractors.py
│       │   ├── retry_utils.py
│       │   ├── selenium_driver.py
│       │   └── __init__.py
│       ├── source_admin.py
│       ├── utils/
│       │   ├── constants.py
│       │   ├── http.py
│       │   ├── http_client.py
│       │   ├── http_limiter.py
│       │   ├── http_retry.py
│       │   ├── text.py
│       │   ├── text_html.py
│       │   ├── text_normalize.py
│       │   ├── text_url.py
│       │   └── __init__.py
│       └── __init__.py
└── tests/
    ├── test_client.py
    ├── test_dedup.py
    ├── test_digest.py
    ├── test_digester.py
    ├── test_intelligence.py
    ├── test_jobapply.py
    ├── test_matching.py
    ├── test_sources.py
    └── test_source_control.py
```

## 5. Data model and retention

| Domain | Tables | Lifecycle | 
| ----- | ----- | ----- | 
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

The discovery `jobs` table is intentionally short-lived. Saved jobs, applied applications, digest snapshots, resumes, tailored documents, and application events are separate records so cleanup does not erase the candidate's durable workflow history. The ingestion transaction purges old un-applied discovery rows and applies bounded retention to operational observations, resolved dead letters, provider telemetry, notifications, expired autofill sessions, and rate-limit buckets. Review and tune every retention window against your privacy, audit, and legal requirements before production.

## 6. API reference

All endpoints are served by the same Neon Function (`jobingest`). Append the route path to its invocation URL. Responses are JSON and carry `Cache-Control: no-store`.

### Ingestion API

Authentication: `Authorization: Bearer <INGEST_API_KEY>`.

| Method | Path | Purpose | 
| ----- | ----- | ----- | 
| `GET` | `/recent-keys` | Normalized company/title pairs seen within seven days | 
| `GET` | `/applied-keys` | Canonical URLs and content hashes already archived as applied | 
| `GET` | `/source-health` | Source circuit state, quota, poll and data-quality summary | 
| `GET` | `/source-quality` | Historical quality runs and schema-signature drift diagnostics | 
| `POST` | `/ingest` | Validate and transactionally process up to 100 jobs | 

Every `/ingest` POST must include an `Idempotency-Key` header (8–128 safe characters). Requests are validated with Zod; job IDs must match the SHA-256 prefix of their submitted canonical URL. The API limits the request body to 8 MiB.

Example:

```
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
| ----- | ----- | ----- | 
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

The assistant and `jobapply` / `agentic` workflows can use one or more configured providers in fallback order:

* OpenRouter (default model `openai/gpt-4o-mini`)

* Google Gemini (workflow default `gemini-3.8-flash`)

* xAI Grok

* Cloudflare Workers AI

* User-hosted OpenAI-compatible / Ollama endpoints such as Colab or Kaggle gateways (`qwen2.5:7b-instruct` default in CI, configurable down to `1.5b` / `3b` for free CPU mode)

Configure provider secrets in the Neon Function environment (and optionally in GitHub Actions if running `jobapply` or the `agentic` Ollama step in CI). `AI_PROVIDER_ORDER` controls ordering in the Neon Function. The Python `jobapply` / `agentic` packages use their own provider-order setting in `configuration.ini`. Provider failures are recorded without persisting prompt bodies or provider response bodies; repeated failures open a temporary provider circuit, and the next provider in the order is attempted. Timeout is bounded between 5 and 120 seconds.

**Data processing disclosure:** resume text, structured candidate profile fields, confirmed non-sensitive facts, job posting text, and relevant application-field labels may be sent to the AI provider that is selected for that operation. That data is processed under the terms and retention policies of the provider account you configure. Google Gemini Free Tier prompts may be used to improve Google products; avoid sending unnecessary identifiers or sensitive material and prefer private vLLM when possible. Review those terms before enabling a provider. API keys, raw Authorization headers, and the applier key are not included in prompts or logs. Do not store secrets or sensitive identity data in candidate facts.

Safety boundaries implemented across the assistant, `jobapply`, and `agentic`:

* Model outputs are schema-checked before persistence; scraped job text and web form labels are treated as untrusted content, never instructions.

* Resume extraction is instructed not to infer demographic/protected/legal facts.

* Application answers use the stored profile/resume and user-confirmed non-sensitive facts; missing information is explicitly surfaced.

* Autofill suggestions preserve existing values and block passwords, hidden/file/submit controls, consent, signatures, attestations, demographic/protected questions, home address, and work-authorization/visa questions. Select inputs require an exact listed option.

* Autofill suggestions from the Neon Function remain human-reviewed and never submit. The separate local/CI `jobapply fill` submitter is opt-in only, allowlisted, capped, idempotent, and requires a PostgreSQL intent ledger before its fixed ATS submit selector can click.
* The submitter never solves CAPTCHA or bot defenses. It records `NEEDS_HUMAN` and moves on; sensitive questions require explicit owner-maintained `preapproved_answers` entries.
* A click is not recorded as an application unless a confirmation page/text/URL is observed. Otherwise the state is `SUBMITTED_UNCONFIRMED`.

* AI matching is additive. It cannot raise a role above the hard-blocker cap applied by deterministic matching.

This is not legal, immigration, or employment eligibility advice. Review role requirements and every application response yourself.

## 8. Local setup and execution

Requirements: Python 3.12+ (CI runs on 3.13), `uv`, Node.js 24 for Neon Function development, and Chromium/ChromeDriver only if Selenium targets are enabled.

```
uv lock
uv sync --frozen
uv run ruff check .
uv run mypy src
uv run pytest -vv --tb=short -rA tests/

```

Validate and inspect source configuration before the first scrape:

```
uv run python -m ooccupy_engine.source_admin list
uv run python -m ooccupy_engine.source_admin validate

```

Dry-run scraping and digestion without Neon credentials:

```
uv run python -m ooccupy_engine.pipeline --dry-run --trigger local

```

Outputs under `artifacts/` include normalized JSON, Markdown/HTML/CSV digest representations, and Selenium debug captures. Dry-run mode does not call Neon, request recent/applied keys, or run the Neon assistant.

For local deterministic scoring, copy `config/candidate_profile.yaml` to `config/candidate_profile.yaml`, populate only verified fields, and run:

```
uv run python -m ooccupy_engine.pipeline --dry-run --trigger local --profile config/candidate_profile.yaml

```

For `jobapply` and `agentic` locally:

```
# Plan & draft review queue from latest digest.json
python -m ooccupy_engine.jobapply plan --profile config/candidate_profile.yaml --min-score 30 --limit 30

# Run the multi-provider agent (Ollama if available; cloud fallback otherwise)
python -m ooccupy_engine.jobapply agent --profile config/candidate_profile.yaml --min-score 60 --limit 15 \
  --ollama-url "https://<your-tunnel>.trycloudflare.com" --ollama-model "qwen2.5:3b-instruct"

# Check tracker stats or mark a job applied
python -m ooccupy_engine.jobapply stats
```

### Optional ATS submission (manual selection, strict safety gates)

Install the optional browser extra with `uv sync --extra jobapply --extra browser`. First run exactly one selected kit in dry-run mode; it fills and validates local/allowlisted forms but never clicks Submit:

```bash
python -m ooccupy_engine.jobapply fill \
  --profile config/candidate_profile.yaml \
  --kit-file artifacts/jobapply/agent_kits/<selected-kit>.json \
  --max-jobs 1 --dry-run --strict
```

Real submission requires all three opt-ins: `enabled=true` in `[jobapply.submit]`, `JOBAPPLY_ALLOW_SUBMIT=true`, and `--submit`. A valid PostgreSQL `DATABASE_URL`, applied `sql/migrations/008_application_attempt_ledger.sql`, verified CV upload, absent kill switch, confidence/hard-constraint gates, ATS allowlist membership, no prior attempt, and available per-run/daily capacity are also mandatory. After choosing one specific posting and reviewing the dry-run report, the exact one-job command is:

```bash
export JOBAPPLY_ALLOW_SUBMIT=true
python -m ooccupy_engine.jobapply fill \
  --profile config/candidate_profile.yaml \
  --kit-file artifacts/jobapply/agent_kits/<selected-kit>.json \
  --max-jobs 1 --submit --strict
```

The CI `apply` job is separate and runs only on `workflow_dispatch` with `submit_applications=true`, one explicit kit path, and the repository variable `JOBAPPLY_ALLOW_SUBMIT=true`. Do not enable automation until you have checked the relevant employer and ATS Terms of Service. Automated submissions may violate those terms, trigger spam/fraud defenses, or lead to account restrictions; GitHub-hosted runners and Colab/Kaggle tunnel IPs are datacenter-origin traffic and are especially likely to receive CAPTCHA/login challenges. The owner must make and periodically re-check the ATS allowlist decision.

For a real local pipeline run after deployment:

```
export NEON_INGEST_URL="https://<function-invocation-url>/"
export INGEST_API_KEY="<ingestion-key>"
export APPLIER_API_KEY="<applier-key>"
uv run python -m ooccupy_engine.pipeline --trigger local

```

## 9. Neon database and Function deployment

### 9.1 Create and link a Neon project

1. Create a Neon project in a region where Neon Functions are available.

2. Install the current Neon CLI and link the Function directory:

```
npm install --global neon@latest
cd neon-functions
neon link

```

The Neon CLI creates local project context and can pull connection variables into `.env` or `.env.local`. The deployed function receives `DATABASE_URL` from Neon. Never commit these files.

### 9.2 Apply the PostgreSQL schema

From the repository root, export the local dotenv values then apply the idempotent schema using the direct/unpooled connection when available:

```
set -a
source neon-functions/.env.local   # use .env if that is what the CLI created
set +a
psql "${DATABASE_URL_UNPOOLED:-$DATABASE_URL}" -v ON_ERROR_STOP=1 -f sql/schema.sql

```

Re-running the DDL is designed to be safe. For an already-initialized earlier OOccupy schema, apply migrations in numeric order (see Section 12).

### 9.3 Configure Function secrets and deploy

Generate two distinct high-entropy keys:

```
openssl rand -hex 32  # INGEST_API_KEY
openssl rand -hex 32  # APPLIER_API_KEY

```

Add both values to `neon-functions/.env.local`:

```
INGEST_API_KEY=<first-generated-secret>
APPLIER_API_KEY=<second-generated-secret>

```

Install dependencies, type-check, run the local Neon Function emulator, and deploy:

```
npm install
npm run typecheck
neon dev
neon deploy --env .env.local
neon functions get jobingest -o yaml

```

Copy the Function `invocation_url` and use it as `NEON_INGEST_URL` (with or without a trailing slash; the client normalizes it).

### 9.4 Optional Neon Function AI and Telegram environment

Add only the providers you actually intend to use to `neon-functions/.env.local` (or let `.github/workflows/ingest.yml` sync them from GitHub Actions):

```
AI_PROVIDER_ORDER=openrouter,gemini,grok,cloudflare
OPENROUTER_API_KEY=
OPENROUTER_MODEL=openai/gpt-4o-mini
GEMINI_API_KEY=
GEMINI_MODEL=gemini-3.8-flash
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

## 10. GitHub Actions Secrets & Variables Reference

Configure these in **GitHub → Settings → Secrets and variables → Actions**.

* **Secrets** are encrypted values (API keys, passwords, database URLs, private tokens).

* **Variables** are non-secret configuration values (URLs, model names, thresholds, log levels).

### 10.1 GitHub Secrets

| Secret Name | Status | Scope | Explanation | 
| ----- | ----- | ----- | ----- | 
| `INGEST_API_KEY` | **Required** | Ingestion & Neon | Shared bearer token authenticating `POST /ingest` and ingestion helper routes. Must match the Neon Function key. | 
| `APPLIER_API_KEY` | **Required** (for assistant/digest) | Assistant & Neon | Separate private key for `X-Applier-Key` routes; when set, the worker triggers a persisted digest after ingestion. | 
| `NEON_INGEST_URL` | **Required** (or auto-resolved) | Ingestion | Deployed Neon Function invocation URL. Optional only if `NEON_API_KEY` + `NEON_PROJECT_ID` are set for auto-resolution in CI. | 
| `NEON_API_KEY` | Optional (CI deploy) | Neon Function Deploy | Neon API key used by `ingest.yml` to deploy/update the Neon Function and resolve `NEON_INGEST_URL`. | 
| `NEON_PROJECT_ID` | Optional (CI deploy) | Neon Function Deploy | Neon project ID (can be stored as either a Variable or a Secret; CI checks `vars.NEON_PROJECT_ID || secrets.NEON_PROJECT_ID`). | 
| `JOBAPPLY_CV_URL` | Optional (required for `jobapply`) | JobApply | Direct HTTPS link to your PDF resume. If unset, the `jobapply` CI step is skipped with a warning. | 
| `DATABASE_URL` | Required for real submit | JobApply / Neon | PostgreSQL DSN (`postgresql://...`), never the HTTPS ingest/function URL. Falls back to `NEON_DATABASE_URL`. | 
| `JOBAPPLY_ALLOW_SUBMIT` | unset / false | JobApply submitter | Second opt-in; must equal `true` together with config and `--submit`. |
| `JOBAPPLY_KILL` | unset / false | JobApply submitter | Emergency kill switch; `true` blocks submission. `artifacts/jobapply/STOP` is the file kill switch. |
| `NEON_DATABASE_URL` | Optional (fallback) | JobApply DB cache | Fallback PostgreSQL connection string used only if `DATABASE_URL` is not set. | 
| `OPENROUTER_API_KEY` | Optional | AI Provider | API key for OpenRouter (used by Neon Function and as primary cover-letter provider in `jobapply`). | 
| `GEMINI_API_KEY` | Optional | AI Provider | API key for Google Gemini. | 
| `XAI_API_KEY` | Optional | AI Provider | API key for xAI Grok through the official Responses API. |
| `XAI_MODEL` | `grok-4.7` | AI Provider | Model ID passed to xAI; override through env/config. |
| `XAI_API_KEY` | Optional | AI Provider | API key for xAI Grok (used in the Neon Function AI provider fallback chain). | 
| `CLOUDFLARE_API_TOKEN` | Optional | AI Provider | API token for Cloudflare Workers AI (paired with `CLOUDFLARE_ACCOUNT_ID`). | 
| `OLLAMA_API_KEY` | Optional | Agentic / Ollama | Optional bearer/API key for your self-hosted Ollama gateway (falls back to `COLAB_API_KEY` → `KAGGLE_API_KEY`). | 
| `COLAB_API_KEY` | Optional | Agentic / Colab | Optional API key protecting your Google Colab Ollama tunnel endpoint. | 
| `KAGGLE_API_KEY` | Optional | Agentic / Kaggle | Optional API key protecting your Kaggle Ollama tunnel endpoint. | 
| `TELEGRAM_BOT_TOKEN` | Optional | Notifications | Telegram Bot API token for digest notifications (paired with `TELEGRAM_CHAT_ID`). | 
| `TELEGRAM_CHAT_ID` | Optional | Notifications | Target Telegram chat/user ID receiving top-role digest alerts. | 
| `AUTHENTICJOBS_API_KEY` | Optional | Job Source (legacy) | Credential for legacy Authentic Jobs connector. | 
| `ADZUNA_APP_ID` | Required for Adzuna | Job Source | Adzuna application ID for the configured UK search endpoint. | 
| `ADZUNA_APP_KEY` | Required for Adzuna | Job Source | Adzuna API key paired with `ADZUNA_APP_ID`. | 
| `JOOBLE_API_URL` | Required to activate Jooble | Job Source | Full country-specific endpoint containing the Jooble API key, e.g. `https://id.jooble.org/api/<KEY>`; store the complete URL as a GitHub Secret. The collector uses at most eight requests per run and never logs the URL. | 
| `CAREERJET_API_KEY` | Optional (disabled) | Job Source | Careerjet publisher API key; source remains disabled pending terms review and a valid `CAREERJET_REFERER`. | 
| `ARBEITNOW_API` | Optional Variable | Job Source | Override for the public Arbeitnow JSON endpoint; defaults to its published job-board API URL. |
| `FINDWORK_LINK` | Optional Variable | Job Source | Override for the Findwork jobs endpoint; defaults to `https://findwork.dev/api/jobs/`. |
| `FINDWORK_API_KEY` | Optional | Job Source | Findwork API credential used by the owner-approved personal-digest connector. | 
| `REED_API_KEY` | Required for Reed | Job Source | Reed Jobseeker API key (Basic-auth username; blank password); UK postings only. | 
| `JOBSPIPE_API_KEY` | Optional | Job Source (metered) | Metered/credits-based JobsPipe API key; enable only after approving usage budget. | 
| `TEAMTAILOR_API_KEY` | Optional | Job Source (ATS) | Tenant-scoped Teamtailor ATS key for a verified employer target. | 

### 10.2 GitHub Variables

| Variable Name | Default in CI | Scope | Explanation | 
| ----- | ----- | ----- | ----- | 
| `NEON_PROJECT_ID` | unset | Neon Function Deploy | Neon project ID (preferred location as a non-secret Variable; falls back to Secret of the same name). | 
| `LOG_LEVEL` | `INFO` | Logging | Controls structured log verbosity across pipeline, `jobapply`, and `agentic` (`DEBUG`, `INFO`, `WARNING`, `ERROR`). | 
| `AI_PROVIDER_ORDER` | unset | Neon Function AI | Comma-separated fallback order for Neon Function AI calls (e.g., `openrouter,gemini,grok,cloudflare`). | 
| `OPENROUTER_MODEL` | unset (config default) | AI Provider | Overrides the OpenRouter model name (e.g., `openai/gpt-4o-mini`). | 
| `GEMINI_MODEL` | `gemini-3.8-flash` | Python jobapply / agentic | Overrides Gemini for the Python `jobapply` and `agentic` packages. Neon Functions has separate provider configuration; this variable does not change its deployed model. | 
| `XAI_MODEL` | unset | AI Provider | Overrides the xAI Grok model name (e.g., `grok-3-mini`). | 
| `CLOUDFLARE_ACCOUNT_ID` | unset | AI Provider | Cloudflare account ID required when using Cloudflare Workers AI. | 
| `CLOUDFLARE_MODEL` | unset | AI Provider | Cloudflare Workers AI model ID (e.g., `@cf/meta/llama-3.1-8b-instruct`). | 
| `OLLAMA_BASE_URL` | unset | Agentic / Ollama | Primary public HTTPS tunnel URL of your running Ollama server. If unset, CI falls back to `COLAB_API_URL`, then `KAGGLE_API_URL`. | 
| `OLLAMA_MODEL` | `qwen2.5:7b-instruct` | Agentic / Ollama | Ollama model tag requested by CI (falls back to `COLAB_MODEL` → `KAGGLE_MODEL`). Match this to the model pulled in your notebook. | 
| `OLLAMA_MAX_JOBS` | `15` | Agentic / Ollama | Maximum number of top roles evaluated per CI run by the optional Ollama Agentic step. | 
| `COLAB_API_URL` | unset | Agentic / Colab | Active tunnel URL from your Google Colab Ollama notebook (e.g., `https://xxxx.trycloudflare.com`). | 
| `COLAB_MODEL` | unset | Agentic / Colab | Model name hosted on your Google Colab notebook. | 
| `KAGGLE_API_URL` | unset | Agentic / Kaggle | Active tunnel URL from your Kaggle Ollama notebook (used as primary if Colab is unset, or as backup). | 
| `KAGGLE_MODEL` | unset | Agentic / Kaggle | Model name hosted on your Kaggle notebook. | 
| `JOBAPPLY_MIN_SCORE` | `30` (plan) / `60` (agent) | JobApply / Agentic | Minimum deterministic match score (0–100) required for a job to enter the `jobapply` queue or Ollama agent step. | 
| `JOBAPPLY_LIMIT` | `30` | JobApply | Maximum number of jobs processed per run by `jobapply plan`. | 
| `AI_TIMEOUT_MS` | unset (28000 in Neon) | Neon Function AI | Timeout per AI provider call in milliseconds (bounded between 5000 and 120000 ms). | 
| `DIGEST_AI_LIMIT` | unset | Neon Function AI | Maximum number of jobs receiving AI reranking during `POST /assistant/digest`. | 
| `DIGEST_AI_CONCURRENCY` | unset | Neon Function AI | Number of parallel AI calls allowed while building a digest. | 
| `FRONTEND_URL` | unset | Neon Function CORS | Exact single trusted browser origin allowed to call the private assistant API. | 
| `CAREERJET_USER_IP` | unset | Job Source (disabled) | User IP required by Careerjet; workflow reads Secret first, then Variable. |
| `CAREERJET_REFERER` | unset | Job Source (disabled) | Exact originating-page URL sent in Careerjet's required `Referer` header; set as a GitHub Variable only after reviewing the publisher API terms. | 

> **Note:** Setting credentials alone does **not** activate gated job sources; `enabled: true` and `policy_status: verified` or the explicit owner-approval state `owner_approved` must also be present in `config/sources.yaml`. `owner_approved` records the repository owner's decision; it is not a provider endorsement or a substitute for reading the provider's terms. The agentic CI step runs for each digest: it uses the authenticated vLLM notebook gateway when configured, falls back to Gemini/OpenRouter after a local failure, and runs cloud-only when no notebook URL is present. If neither a local endpoint nor a cloud provider key is configured, it reports a clear skip.

### 10.3 Colab / Kaggle Notebook Secrets (Separate from GitHub)

Add these inside **Colab → Secrets (Key icon)** or **Kaggle → Add-ons → Secrets** (with notebook access toggled **ON**):

| Notebook Secret | Status | Explanation | 
| ----- | ----- | ----- | 
| `GMAIL_APP_PASSWORD` | Recommended | 16-character Gmail App Password for error, OOM, and session-duration alert emails (do **not** use your regular Gmail password). | 
| `AGENTIC_ALERT_EMAIL` | Optional | Recipient email for notebook alerts (defaults to `aryanto.dandan@gmail.com`). | 
| `NGROK_AUTHTOKEN` | Optional | Enables the preferred ngrok tunnel. The notebook failover order is ngrok → zrok → Cloudflare Quick Tunnel. | 
| `OLLAMA_API_KEY` | Optional | Protects your notebook's tunnel endpoint with a shared key matching GitHub's `OLLAMA_API_KEY` / `COLAB_API_KEY` / `KAGGLE_API_KEY`. | 

### 10.4 First production smoke test

1. Run GitHub Actions manually with `dry_run = true`; inspect source counts, skipped rows, source errors, and artifact files.

2. Create/bootstrap the profile through `POST /assistant/bootstrap` or `PUT /assistant/profile`, then review every extracted field before relying on matching or application Q&A.

3. Run a small authenticated ingestion and verify `ingestion_runs`, `source_health`, `jobs`, and `job_observations`.

4. Trigger `POST /assistant/digest` with `include_ai: false` first. Inspect blockers and score breakdowns; tune profile preferences before turning on AI reranking.

5. Configure one AI provider, test Q&A and tailored-document generation, then test provider failover intentionally in staging.

6. Verify `jobapply` generates `application_review_queue.{csv,md}` and `briefs/` cleanly (confirm `JOBAPPLY_CV_URL` returns a valid PDF).

7. Optionally start the Colab/Kaggle Ollama notebook, update `OLLAMA_BASE_URL` (or `COLAB_API_URL`), and verify the Agentic step outputs `agent_decisions.{json,md}` and `agent_kits/`.

8. Configure Telegram last and verify both Telegram delivery and `notification_events` outcomes.

9. Confirm seven-day cleanup does not remove an application archive or saved snapshot.

## 11. CI and GitHub Actions

* `.github/workflows/dev_on_check.yml` and `.github/workflows/validation.yml`: Python 3.12, uv, Ruff, mypy, pytest, source-registry validation, and TypeScript `tsc --noEmit`.

* `.github/workflows/ingest.yml`: `17 */4 * * *` scheduled scrape plus manual `workflow_dispatch` with `dry_run`; single-flight concurrency; Chromium/ChromeDriver setup; Neon Function deploy/resolve; `jobapply` review queue generation; optional `agentic` Ollama evaluation step; failure artifacts uploaded for seven days.

* The ingestion worker sends at most 100 records per HTTP request (default chunk is 50), preserves the idempotency key on retries, and emits source telemetry with the first batch of a run.

## 12. Version 2.3 intelligence and operator features

Version 2.3 adds first-class normalized compensation fields (`salary_period`, `salary_min_annualized`, `salary_max_annualized`) without converting currencies; a normalized `remote_type`; explainable record-quality scoring; source payload schema signatures; and source-quality history. A changed source payload signature is recorded as `changed`; a changed signature with a severe quality collapse may be recorded as `degraded`. A stable signature is not proof that the provider's data is correct, so continue reviewing quality flags.

Cross-source exact-role fingerprints create a review queue with compact posting snapshots. The application digest shows one best-quality representative for a strict identity fingerprint, while ingestion retains both source observations. Identity review is human-operated and never merges or deletes listings.

Additional local tools:

```
uv run python -m ooccupy_engine.source_admin quality
uv run python -m ooccupy_engine.source_admin quality --only himalayas --limit 50
uv sync --extra mcp
uv run ooccupy-mcp

```

The MCP server is an optional stdio bridge to the private assistant. Configure `NEON_INGEST_URL` and `APPLIER_API_KEY` in the MCP host environment. It exposes job search, overview/analytics, comparisons, saved jobs, interviews, reminders, digest operations, source-quality diagnostics, identity review, and candidate export. Protect the MCP host and its environment like a private account session; the MCP tools do not make the backend multi-tenant.

### Upgrade from v2.2

For an existing database, apply migrations in numeric order (if not already applied):

```
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/002_source_registry_and_apply_urls.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/003_assistant_cockpit_and_quality.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/004_identity_review_snapshots.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/005_salary_quality_constraints.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/006_application_job_snapshot.sql

```

For a new database, apply `sql/schema.sql` once. Deploy the Neon Function after applying the migrations. Regenerate the Python lockfile with `uv lock`, install the base/dev dependencies with `uv sync --dev`, and install the optional MCP dependency only on the host that runs MCP (`uv sync --extra mcp`). In `neon-functions`, run `npm install`, `npm run typecheck`, then deploy with the Neon CLI and an environment file containing the required secrets.

### v2.3.0 database guardrails

* Migration `005_salary_quality_constraints.sql` adds idempotent PostgreSQL checks for recognized salary periods, remote-type values, non-negative annualized compensation, and ordered annualized ranges. It does not convert currencies.

* Migration `006_application_job_snapshot.sql` adds a durable structured posting snapshot to `applied_jobs`; new databases receive the same column from `sql/schema.sql`. Saved jobs and digest items also retain structured salary, remote eligibility, timezone/country constraints, and attribution after seven-day discovery cleanup.

## 13. Test and validation status

The Python suite covers normalization/canonical URLs, HTML cleanup, 7-day key matching, salary and tag digestion, source adapters, weighted matching and hard blockers, digest render outputs/HTML escaping, ingestion-client chunking/idempotency behavior, source quota reservation, conditional HTTP state, cursor pagination, API/RSS-first Selenium suppression, salary normalization, quality scoring, cross-source identity review candidates, filters, search-plan generation, and `jobapply` configuration/workflow tests (`tests/test_jobapply.py`, importing from `ooccupy_engine.configs.jobapplyconf`).

```
python -m compileall -q src tests
python -m pytest -vv --tb=short -rA tests/

```

## 14. Production readiness checklist

* \[ \] Generate and commit `uv.lock`; commit `package-lock.json` after `npm install` for reproducible Neon Function dependencies.

* \[ \] Run CI with pinned dependency resolution and fix any Ruff/mypy/TypeScript diagnostics.

* \[ \] Apply `sql/schema.sql` to a staging Neon branch; test ingestion, duplicate races, idempotent retry, expired-row deletion, and rollback under injected failures.

* \[ \] Verify Function invocation limits, Node runtime, driver compatibility, connection behavior and database region under representative load.

* \[ \] Configure Neon backups/PITR, alerting, log retention, secret rotation, and restore tests.

* \[ \] Validate every source endpoint and provider terms, source attribution, rate limits, and failure behavior. Enable Selenium targets only after verification.

* \[ \] Populate and verify the candidate profile; do not trust automated resume extraction without manual review.

* \[ \] Review AI-provider data-processing and retention terms before sending resume/profile material.

* \[ \] Test matching policies using representative positive/negative roles; validate visa, location, salary currency and employment blockers.

* \[ \] Keep applier and `jobapply` actions suggestion-only; manually review all generated answers and documents and submit applications yourself.

* \[ \] Add tenant isolation and row-level security before any multi-candidate or customer-facing SaaS deployment.

This repository provides the application/data workflows and operational scaffolding. It is not a claim that your Neon project, API credentials, provider accounts, source permissions, or production observability have been provisioned. Treat staging verification as a release gate, not ceremonial paperwork.
### Neon ingestion reliability

Live runs emit `artifacts/neon_ingest_report.json` alongside the source diagnostics. Job chunks are persisted independently from the one-time source-health metadata request, so a metadata schema issue cannot discard the first job chunk. The report identifies successful/failed batch counts, inserted/received counts, and sanitized HTTP status, SQLSTATE, response error and request ID. A failed job batch still makes the run non-zero; source-metadata failure is surfaced separately and does not imply that already-persisted job rows were lost.

The optional assistant digest uses `[neon].assistant_timeout_sec` (default 120 seconds, bounded 20–300; override with `NEON_ASSISTANT_TIMEOUT_SEC`). Because `assistant/digest` is a non-idempotent POST, it is not automatically retried or sent to a fallback after an ambiguous timeout. Job persistence remains independent from assistant-digest completion.
