# OOCCupy Data Engine 2.3.0 — Personal Setup & Script Walkthrough

**A practical, step-by-step guide for running, understanding, and debugging your own job-discovery and applier-assistant backend.**

This guide is written for someone who is comfortable reading Python but is new to TypeScript, HTTP APIs, Neon Functions, and the first-time deployment process. It is deliberately separate from `README.md`. It is not a marketing overview and it does not use an architecture flowchart. The goal is to help you understand what to do, why you are doing it, which script is responsible, and what you should see after each step.

---

## 0. Read this before running anything

### 0.1 What you actually have

OOccupy Data Engine is a **backend repository**, not a complete website. It has three main parts:

1. **Python worker** — runs on your PC or GitHub Actions. It collects jobs from APIs/RSS, optionally uses Selenium for browser-only career pages, normalizes the data, performs local checks, and sends job batches to Neon.
2. **Neon Function** — a TypeScript HTTP API. It receives the Python worker's requests, validates them, writes to PostgreSQL, and provides the private endpoints used by the applier assistant.
3. **Neon PostgreSQL** — the permanent database. It stores the short-lived job catalog as well as candidate-owned data such as your profile, saved jobs, applications, generated documents, interviews, reminders, and digest history.

There is **no browser dashboard/frontend** in this repository. The TypeScript code is an API that another program can call. You can test it with PowerShell, `curl`, Postman, or the optional MCP server. A separate frontend can be built later.

### 0.2 The simplest mental model

Think of the Python side as the **worker** and the Neon side as the **backend service**.

- You normally start the entire Python collection process with one command: `python -m ooccupy_engine.pipeline`.
- You do not manually run every Python file one by one. The pipeline imports and calls the other Python modules.
- You do not run `assistant.ts`, `ingest.ts`, or `recent-keys.ts` directly with Node. Neon runs them through the single HTTP entry point in `neon-functions/src/index.ts`.
- The Neon database is the **source of truth**. A local JSON digest is useful for inspection, but it is not a substitute for a persisted digest in Neon.

### 0.3 Five web-development terms you need

| Term | Meaning in this project |
|---|---|
| HTTP endpoint / route | A URL such as `/ingest` or `/assistant/profile` that accepts a request. |
| GET | Read information. Example: retrieve recent job keys. |
| POST | Send information or ask the backend to perform an operation. Example: ingest jobs or create a digest. |
| PUT | Update an existing resource. Example: update your candidate profile. |
| JSON | A structured text format used to send data between Python and TypeScript. |
| API key / token | A secret value proving that the caller is allowed to use a private endpoint. |
| Function | A server-side program that runs when an HTTP request reaches its URL. In this project, Neon hosts the TypeScript Function. |
| Migration | A SQL file that adds or changes database structures when upgrading an existing database. |

You will see two different authentication headers:

- Ingestion endpoints use `Authorization: Bearer <INGEST_API_KEY>`.
- Applier-assistant endpoints use `X-Applier-Key: <APPLIER_API_KEY>`.

Those are intentionally separate credentials. Do not reuse one key for both purposes.

### 0.4 The actual first-run order

Do these in order. Do not start with GitHub Actions.

1. Prepare Python and run a local dry run.
2. Inspect the generated digest and correct your source/profile configuration.
3. Create or select a Neon project and initialize the database schema.
4. Link and deploy the Neon Function.
5. Create your candidate profile in Neon.
6. Connect the Python worker to the deployed Function and run one real local ingestion.
7. Only after that works, configure GitHub Actions.

This order isolates problems. If you start by enabling the scheduled workflow, you will have to debug Python, source providers, Neon, authentication, SQL, and GitHub secrets at the same time. That is an avoidable form of entertainment.

---

# Part I — First-time installation and local Python run

## 1. Prepare your computer

The code in this release expects:

| Tool | Required version / reason |
|---|---|
| Python | 3.12 or newer. The project declares `requires-python = ">=3.12"`. |
| `uv` | Python project/dependency manager and runner. |
| Node.js | 24 or newer for the Neon Function package. |
| npm | Installed with Node.js; installs TypeScript/Neon packages. |
| Neon account | Hosts the PostgreSQL database and Function. |
| Chrome + ChromeDriver | Needed only if you later enable Selenium sources. The GitHub workflow installs them. |
| Git | Recommended for version control and GitHub deployment. |

Open **PowerShell** in the extracted `ooccupy-data-engine` repository folder. The examples below use PowerShell because that is the likely shell on your Windows computer.

First, check what is installed:

```powershell
py -3.12 --version
uv --version
node --version
npm --version
```

If a command is not recognized, install that tool before continuing. The official `uv` installer is documented at <https://docs.astral.sh/uv/getting-started/installation/>. The Neon CLI is installed in a later step.

> **Important:** Run Python commands from the repository root — the directory containing `pyproject.toml`, `config`, `src`, `tests`, and `sql`. The program uses the current working directory to locate its default configuration files.

## 2. Create the Python environment

From the repository root:

```powershell
uv python install 3.12
uv lock
uv sync --dev
```

What these commands do:

1. `uv python install 3.12` makes sure `uv` has a Python 3.12 interpreter available.
2. `uv lock` resolves the dependencies declared in `pyproject.toml` and creates `uv.lock`.
3. `uv sync --dev` creates/updates the local virtual environment and installs the application plus the development tools used by the tests and static checks.

The important Python dependencies are:

- `httpx` — asynchronous HTTP requests.
- `feedparser` — RSS and Atom feed parsing.
- `PyYAML` — loads `sources.yaml`, candidate profiles, and filters.
- `selectolax` — strips HTML and extracts clean text.
- `selenium` — controls headless Chrome for browser-only career pages.
- `pytest`, `ruff`, and `mypy` — testing, linting, and static type checking.

Run the tests once before changing configuration:

```powershell
uv run pytest
```

Then run the static checks:

```powershell
uv run ruff check .
uv run mypy src
```

If these commands fail because dependencies were not installed, repeat `uv sync --dev` and read the first actual error. Do not assume a failing test is a source-site problem; tests should run without contacting job portals or Neon.

### What is `uv run` doing?

`uv run` executes a command using the project's managed environment. You do not need to activate `.venv` manually. For example:

```powershell
uv run python -m ooccupy_engine.pipeline --dry-run
```

is the preferred project command. It is not the same as typing `python` from an arbitrary terminal, where you might accidentally use a different Python interpreter.

## 3. Prepare your personal configuration files

There are three example configuration files you may use.

### 3.1 Candidate profile for local Python scoring

Copy the example:

```powershell
Copy-Item config/candidate_profile.example.yaml config/candidate_profile.yaml
```

Open `config/candidate_profile.yaml` in your editor and fill in the information you want the **local Python digest** to use.

Important fields:

| Field | Purpose |
|---|---|
| `anchor_skill` | Your strongest/core professional skill. |
| `target_titles` | Roles you actually want to find. |
| `primary_skills` | Skills that should carry more weight in matching. |
| `secondary_skills` | Useful supporting skills. |
| `years_experience` | Your stated experience in years. |
| `seniority` | One of the profile levels accepted by the matching code, such as `senior`, `lead`, or `manager`. |
| `country` / `location` | Your actual candidate location. |
| `salary_expectation` | Expected minimum, currency, and period. Keep the period explicit. |
| `preferences.remote_policy` | `anywhere`, `country`, `remote_only`, or `onsite_only`. |
| `preferences.allowed_country_codes` | Countries in which you can legally/workplace-wise be considered, represented by country codes. |
| `preferences.timezone_utc_offsets` | UTC offsets where you are comfortable working. |
| `preferences.strict_timezone` | When true, a known timezone mismatch can become a hard blocker. |

Use only true information. A job matcher should not invent your qualifications, visa status, or work eligibility.

**Very important distinction:** `config/candidate_profile.yaml` is the profile used by the local Python matching/digest output. It does **not** automatically upload your profile to Neon. The applier assistant has its own candidate profile stored in the database. You will configure that separately in Section 8.

The file is listed in `.gitignore` because it may contain personal information. Do not commit it to a public repository.

### 3.2 Search filters for local digest output

Copy the example:

```powershell
Copy-Item config/search_filters.example.yaml config/search_filters.yaml
```

The example starts with:

```yaml
minimum_score: 55
minimum_quality: 60
remote_only: true
max_age_days: 14
```

These filters affect the **local digest selection** created by the Python pipeline. They do not remove jobs from the batch sent to Neon. The normal ingestion path sends `applied_filtered` jobs to Neon; the local filters are applied to the digest/artifact selection.

Pass the file explicitly because the pipeline does not automatically load `config/search_filters.yaml`:

```powershell
uv run python -m ooccupy_engine.pipeline --dry-run --filters config/search_filters.yaml
```

If you omit `--filters`, the Python pipeline uses default `SearchFilters` and does not read that file.

### 3.3 Employer-specific ATS examples

`config/company_targets.example.yaml` is a template for company-specific Greenhouse, Lever, Ashby, Recruitee, and Teamtailor connectors.

It is **not automatically loaded** by the pipeline. When you have a real employer board identifier and have checked its public career-page API terms:

1. Copy the relevant source entry from that example file.
2. Paste it as an item under the `sources:` list in `config/sources.yaml`.
3. Replace every `REPLACE_WITH_...` value.
4. Keep `enabled: false` until the endpoint and intended use have been reviewed.
5. Run `source_admin validate` and a single-source probe before enabling it.

---

## 4. Understand and validate your source registry

The main registry is:

```text
config/sources.yaml
```

It currently defines 43 entries. Five are enabled by default:

1. `remoteok`
2. `remotive`
3. `himalayas`
4. `weworkremotely-all`
5. `jobicy-api`

The remaining entries are registered but gated. A source can be blocked because it needs an API credential, is an employer-specific template, has a metered API, or still needs current policy/terms verification.

### 4.1 How the source permission gate works

A source is request-ready only when all the following are true:

1. The registry says `enabled: true`.
2. `policy_status` is `verified`.
3. All required environment variables are present.
4. Any URL or authentication environment variables are available.

A source with `policy_status: review_required`, `blocked`, or `unknown` is not request-ready, even if you add its API key. Adding credentials alone does not activate a source.

Do not change a source's policy status to `verified` merely to make it run. Check the provider's actual current endpoint, terms, attribution requirements, rate limits, and your intended use first.

### 4.2 List sources

```powershell
uv run python -m ooccupy_engine.source_admin list
```

This is a configuration inspection, not a network test. It logs each source's type, adapter, enabled state, policy state, missing environment-variable names, poll interval, request budget, and attribution information.

To inspect one source:

```powershell
uv run python -m ooccupy_engine.source_admin list --only remoteok
```

### 4.3 Validate the registry

```powershell
uv run python -m ooccupy_engine.source_admin validate
```

This checks configuration structure and several safety requirements, including duplicate names, blocked-but-enabled sources, incomplete attribution, Selenium selectors, cursor pagination configuration, and missing required URL settings.

A successful validation means the local registry passed those checks. It does **not** prove a live provider is reachable or that its JSON response still matches the adapter.

### 4.4 Probe one live API/RSS source

Start with one provider:

```powershell
uv run python -m ooccupy_engine.source_admin probe --only remoteok
```

Then try another:

```powershell
uv run python -m ooccupy_engine.source_admin probe --only himalayas
```

The probe makes a real HTTP request, parses the RSS/JSON response with the configured parser, and reports the HTTP status, latency, content type, and number of jobs detected.

`probe` currently targets RSS/JSON sources only. It does not launch Selenium. The `--include-disabled` switch does not override policy or credential gates; a source that is not `request_ready` is still skipped.

### 4.5 Read historical source quality

After the Neon database and Function are deployed and ingestion has run, use:

```powershell
uv run python -m ooccupy_engine.source_admin quality
```

Or limit the history:

```powershell
uv run python -m ooccupy_engine.source_admin quality --only himalayas --limit 20
```

This command contacts the backend. It needs `NEON_INGEST_URL` and `INGEST_API_KEY` in the current terminal environment. It retrieves historical quality records and schema-drift state; it does not probe the provider again.

---

## 5. Run your first scrape without Neon

This is the first actual end-to-end Python test. It does not need a Neon project, database URL, API key, or AI provider.

From the repository root:

```powershell
uv run python -m ooccupy_engine.pipeline --dry-run --trigger local --profile config/candidate_profile.yaml --filters config/search_filters.yaml
```

If you have not created the profile/filter files yet, use the simpler command:

```powershell
uv run python -m ooccupy_engine.pipeline --dry-run --trigger local
```

### 5.1 What the pipeline does in dry-run mode

1. Reads environment-backed settings and `config/sources.yaml`.
2. Loads the local candidate profile if the file exists.
3. Loads the tag keyword dictionary from `sources.yaml`.
4. Scrapes every source that is enabled, policy-verified, and credential-ready. For the default config, that is the five enabled connectors above.
5. Uses the API/RSS adapters for JSON/RSS sources.
6. Uses Selenium only for enabled Selenium entries that are not suppressed by an API/RSS connector sharing the same `source_group`.
7. Normalizes the returned raw records into the common job model.
8. Removes duplicates inside the current run and computes local quality and identity-review candidates.
9. Applies permanent-applied filtering only if those keys have been fetched from Neon. In dry-run mode no Neon key lookup occurs, so this exclusion set is empty.
10. If a local candidate profile exists, computes deterministic local scores.
11. Applies the optional local search filters for the digest output.
12. Writes digest and debugging files under `artifacts/`.

**Dry-run limitation:** because it does not call Neon, it cannot retrieve the authoritative seven-day recent keys, the permanent applied-job exclusions, or source circuit/quota state from the database. It is still useful for checking provider connectivity, parsing, normalization, and local output.

### 5.2 Inspect the files it creates

Look in:

```text
artifacts/
```

Important files include:

| File | What it contains |
|---|---|
| `digest.md` | Human-readable job digest. Start here. |
| `digest.html` | Local HTML version you can open in a browser. |
| `digest.csv` | Spreadsheet-friendly list of jobs and scores. |
| `digest.json` | Machine-readable digest with job payloads and assessments. |
| `dry_run_jobs.json` | Run summary, counts, source errors, quality summary, duplicate candidates, and selected job payloads. |
| `quality_report.json` | Per-job and per-source quality diagnostics. |
| `identity_candidates.json` | Cross-source records that may refer to the same vacancy. These are review candidates, not automatic merges. |
| `search_plan.json` | Search query suggestions generated from the local candidate profile, when available. |
| `*_*.png` / `*_*.html` | Selenium screenshot/page source created when a browser scrape fails. |

Open `digest.md` first. If there are no jobs, inspect `dry_run_jobs.json` and the logs before changing the matching algorithm.

### 5.3 What a dry-run result can tell you

- `raw_count = 0`: no records came back from enabled sources; check source probe, rate limits, provider response, or source registry gates.
- `raw_count > 0` but `digested_count = 0`: records were rejected or removed during normalization/dedup/applied filtering; inspect source payloads and `dry_run_jobs.json`.
- Jobs exist but all are `unscored`: the local candidate profile was not loaded. Check the `--profile` path.
- Jobs exist but disappear from the local digest: inspect `search_filters.yaml`; its score, quality, remote, age, tag, company, source, and keyword filters may be too strict.
- Selenium screenshots exist: inspect the corresponding HTML file and selectors; do not assume the portal has the same DOM structure today.

Do not continue to Neon setup until you can get a useful local dry-run result.

---

# Part II — Neon database and TypeScript API

## 6. What TypeScript is doing here

You do not need to learn the whole TypeScript language before deploying this project. Understand these points first:

1. A TypeScript file defines server-side functions and their types.
2. An HTTP handler receives a `Request` object and returns a `Response` object.
3. `index.ts` looks at the requested URL and sends the request to the correct handler.
4. Zod schemas validate incoming JSON before it reaches database queries.
5. `db.ts` obtains the database connection.
6. The database code uses SQL queries to read/write PostgreSQL.
7. Neon runs the entry point. You do not manually start each `.ts` file.

The `.js` suffixes in TypeScript imports (for example `import { getSql } from "./db.js"`) are intentional for the Node ESM/TypeScript configuration. Do not “correct” them to `.ts` casually.

## 7. Create the Neon project and initialize PostgreSQL

### 7.1 Create a project

1. Sign in to <https://console.neon.tech/>.
2. Create a Neon project, or select the existing project you intend to use.
3. Choose the project/region and branch you want the engine to use.
4. For a first attempt, use a development/staging branch if you have an existing production database.
5. Keep a note of the project and branch. The Neon CLI will link to them in a later step.

The project contains a PostgreSQL database. The Neon Function will run next to that database and receives its `DATABASE_URL` from Neon.

### 7.2 Apply the full schema for a new database

For a brand-new empty database, use only:

```text
sql/schema.sql
```

This file is the complete v2.3.0 schema. It creates the tables, indexes, triggers, checks, and default application settings. It is designed to be re-runnable using `IF NOT EXISTS` and additive column statements.

**Beginner-friendly method: Neon SQL Editor**

1. Open your Neon project in the Neon Console.
2. Select the correct branch/database.
3. Open the SQL Editor.
4. Open `sql/schema.sql` from your local repository in a text editor.
5. Copy the entire file.
6. Paste it into the Neon SQL Editor.
7. Run the script and wait for the result.
8. If Neon reports an error, stop and inspect the first error. Do not blindly run the script repeatedly while an earlier statement has failed.

You do not need to understand every SQL statement before running it, but you should understand the groups it creates:

| Table group | What it stores |
|---|---|
| `jobs` | The searchable short-lived job catalog. |
| `job_observations` | Source-specific observations and content changes for job provenance. |
| `ingestion_runs` | Per-batch ingestion audit and counters. |
| `source_health` | Per-source polling, quota, HTTP validator, failure, and circuit-breaker state. |
| `ingestion_dead_letters` | Source/job failures that need investigation. |
| `source_quality_runs` | Historical source quality and schema signature/drift results. |
| `job_identity_candidates` | Possible cross-source duplicates awaiting human review. |
| `candidate_profile`, `candidate_resumes`, `profile_facts` | Your current profile, resume versions, and confirmed facts. |
| `job_match_assessments` | Explainable job scores tied to a profile version. |
| `digest_runs`, `digest_items` | Persisted digest runs and their job snapshots. |
| `saved_jobs` | Jobs you save, with a snapshot independent of job cleanup. |
| `applied_jobs`, `application_events` | Application archive and status history. |
| `tailored_documents` | Generated or imported cover letters, resume bullets, and interview briefs. |
| `job_qa` | Version-aware cache of job/application Q&A responses. |
| `autofill_sessions` | Review-only form autofill suggestions. |
| `interviews`, `reminders` | Interview appointments and personal reminder records. |
| `job_comparison_runs` | Saved comparison results. |
| `ai_provider_events`, `ai_provider_health` | AI provider latency/outcomes and failover health. |
| `notification_events` | Digest notification attempt history. |
| `assistant_rate_limits` | Backend request counters for private assistant routes. |
| `app_settings` | Engine schema version and retention settings. |

You can verify that tables were created by running this in SQL Editor:

```sql
SELECT table_name
FROM information_schema.tables
WHERE table_schema = 'public'
ORDER BY table_name;
```

You can inspect the engine schema version:

```sql
SELECT setting_key, setting_value
FROM app_settings
WHERE setting_key = 'schema_version';
```

The v2.3.0 schema writes schema version `6`.

### 7.3 New database versus existing database — do not mix the procedures

- **New empty database:** run `sql/schema.sql` once. It already includes the structures from the numbered migrations.
- **Existing earlier OOccupy database:** take a database backup first. Then use the relevant migrations in order, as documented below. Do not apply the old and new schema procedures randomly.

For an existing v2.2-era database that already has the earlier base tables, the migration sequence is:

```text
sql/migrations/002_source_registry_and_apply_urls.sql
sql/migrations/003_assistant_cockpit_and_quality.sql
sql/migrations/004_identity_review_snapshots.sql
sql/migrations/005_salary_quality_constraints.sql
sql/migrations/006_application_job_snapshot.sql
```

Run them in ascending order, one at a time, and verify each succeeds before running the next. These migrations are additive, but “additive” is not a substitute for backing up a database that contains valuable personal application records.

The old Cloudflare/D1 or SQLite database is **not automatically copied** into Neon by these SQL files. They create/upgrade schema structures only. Existing records require a separate data migration if you need to preserve them.

---

## 8. Install and link the Neon CLI

This is the part that connects your local TypeScript project to your Neon project.

### 8.1 Install the current Neon CLI

Open PowerShell:

```powershell
npm install --global neon@latest
neon --version
```

The current Neon CLI package is `neon`, and the command is `neon`. Some older instructions use `neonctl`; the official CLI documentation now recommends the `neon` package. See:

- <https://neon.com/docs/cli/quickstart>
- <https://neon.com/docs/compute/functions/get-started>

### 8.2 Link the Function directory to your Neon project

Change into the Function directory:

```powershell
cd neon-functions
neon login
neon link
```

1. `neon login` authenticates the CLI with your Neon account. Complete the browser sign-in if prompted.
2. `neon link` asks which Neon project and branch the current directory should use.
3. Select the project/branch you initialized in Section 7.
4. The CLI creates a local `.neon` project context file.
5. The CLI also pulls Neon-managed environment values into a local `.env` or `.env.local` file. The precise file depends on what already exists in that directory.

Because you ran the command from `neon-functions`, the context/environment files belong to that Function project directory. The repository `.gitignore` excludes `.neon`, `.env`, `.env.*`, and `node_modules`; do not remove those ignore rules.

### 8.3 Understand the two environment files

This repository has two different environment contexts:

| File / location | Used by | What belongs there |
|---|---|---|
| Repository-root `.env` | Python worker on your PC | `NEON_INGEST_URL`, `INGEST_API_KEY`, `APPLIER_API_KEY`, optional source API credentials, HTTP settings. |
| `neon-functions/.env.local` (or `.env`) | Neon CLI / local Function development / deployment | Neon `DATABASE_URL` values, `INGEST_API_KEY`, `APPLIER_API_KEY`, AI provider credentials, optional Telegram/CORS settings. |

They are not automatically synchronized.

Also, the Python code does **not** import `python-dotenv` or automatically read `.env`. It reads variables from the current operating-system process environment. This means you must load the root `.env` into PowerShell or set the variables manually before running the worker. Section 11 shows how.

The Neon CLI reads its own environment file when you run `neon dev` or pass it to `neon deploy --env ...`.

---

## 9. Configure the Function secrets

### 9.1 Generate two different random keys

In PowerShell, generate the first key:

```powershell
py -3.12 -c "import secrets; print(secrets.token_hex(32))"
```

Run it again to generate a second, different value.

- First value becomes `INGEST_API_KEY`.
- Second value becomes `APPLIER_API_KEY`.

Do not paste the same value into both variables.

### 9.2 Edit the Neon Function environment file

Open the `.env.local` file created under `neon-functions` (or `.env`, if that is what Neon created).

**Do not delete the `DATABASE_URL` or `DATABASE_URL_UNPOOLED` values that Neon placed there.** Append/edit these entries:

```dotenv
INGEST_API_KEY=PASTE_THE_FIRST_RANDOM_KEY_HERE
APPLIER_API_KEY=PASTE_THE_SECOND_RANDOM_KEY_HERE
```

These two variables are marked `required: true` in `neon-functions/neon.ts`. The Function deployment expects them to exist.

### 9.3 Configure an AI provider (optional, but needed for AI features)

The service can run deterministic ingestion and matching without an AI provider. However, these operations need a configured AI provider:

- Resume-to-profile bootstrap (`POST /assistant/bootstrap`).
- AI-assisted job reranking and digest summary.
- Tailored cover letters, resume bullets, and interview briefs.
- Application question answering.
- Form autofill suggestions.

Start with one provider, not six. For example, with OpenRouter:

```dotenv
AI_PROVIDER_ORDER=openrouter
OPENROUTER_API_KEY=YOUR_OPENROUTER_KEY
OPENROUTER_MODEL=openai/gpt-4o-mini
```

Or Gemini:

```dotenv
AI_PROVIDER_ORDER=gemini
GEMINI_API_KEY=YOUR_GEMINI_KEY
GEMINI_MODEL=gemini-2.5-flash
```

You can later configure multiple providers in priority order, for example:

```dotenv
AI_PROVIDER_ORDER=openrouter,gemini,grok,cloudflare
```

The code only activates providers for which the required environment values are present. The order determines failover preference. Review each provider's pricing, data processing, and retention terms before sending resume or candidate-profile text to it.

Optional provider names/environment fields in `neon.ts` include:

| Provider | Required environment values |
|---|---|
| OpenRouter | `OPENROUTER_API_KEY`; optional `OPENROUTER_MODEL` |
| Gemini | `GEMINI_API_KEY`; optional `GEMINI_MODEL` |
| xAI / Grok | `XAI_API_KEY`; optional `XAI_MODEL` |
| Cloudflare Workers AI | `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`; optional `CLOUDFLARE_MODEL` |
| Colab-compatible OpenAI endpoint | `COLAB_API_URL`, `COLAB_API_KEY`; optional `COLAB_MODEL` |
| Kaggle-compatible OpenAI endpoint | `KAGGLE_API_URL`, `KAGGLE_API_KEY`; optional `KAGGLE_MODEL` |

Additional optional settings:

```dotenv
AI_TIMEOUT_MS=28000
DIGEST_AI_LIMIT=12
DIGEST_AI_CONCURRENCY=3
FRONTEND_URL=https://your-frontend.example
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

- `FRONTEND_URL` must be the exact origin allowed to call the assistant from a browser. It is not required for Python-to-Neon server requests.
- Telegram settings enable a Telegram digest notification attempt after assistant digest generation. This is **not** a general reminder scheduler.
- Interviews and reminders are stored in the database, but the current repository does not run a background worker that automatically sends an alert when every reminder becomes due.

### 9.4 Install TypeScript dependencies and type-check

Still inside `neon-functions`:

```powershell
npm install
npm run typecheck
```

What this does:

1. `npm install` installs the dependencies listed in `package.json`, including `@neondatabase/serverless`, `zod`, TypeScript, and Neon configuration tools.
2. It creates `node_modules` and normally creates `package-lock.json` if one is not already present.
3. `npm run typecheck` runs `tsc --noEmit`. It checks TypeScript types without producing JavaScript build files.

If type-checking fails, fix the TypeScript error before deploying. A successful `npm install` is not the same as a successful type-check.

---

## 10. Run the Neon Function locally, then deploy it

### 10.1 Start the local Function development server

From `neon-functions`:

```powershell
neon dev
```

Keep this terminal open. The Neon CLI reads `neon.ts`, starts the Function development server, and reports the local URL. The default local URL in Neon documentation is typically `http://localhost:8787/`; use the URL actually printed by your terminal.

Neon provides the linked branch's database connection to the local Function, including `DATABASE_URL`.

Open a **second PowerShell window** for tests.

Set the base URL to the local server address reported by `neon dev`:

```powershell
$base = "http://localhost:8787"
```

Check the root endpoint:

```powershell
Invoke-RestMethod -Method Get -Uri "$base/"
```

The root endpoint returns service information and the route list. It is a simple way to check that the Function dispatcher is alive.

The root endpoint does not prove that database queries or protected routes work. Test a protected route after setting the key in your second terminal:

```powershell
$ingestKey = "PASTE_THE_INGEST_API_KEY"
$headers = @{ Authorization = "Bearer $ingestKey" }
Invoke-RestMethod -Method Get -Uri "$base/recent-keys" -Headers $headers
```

A successful response should contain a `keys` array. On a new database it may be empty, which is normal.

### 10.2 Understand the Function's one entry point

The Function is configured in:

```text
neon-functions/neon.ts
```

Its permanent Function slug is `jobingest`. The request dispatcher is:

```text
neon-functions/src/index.ts
```

That file routes requests to individual handler files. For example:

- `/ingest` goes to `ingest.ts`.
- `/recent-keys` goes to `recent-keys.ts`.
- `/assistant/...` goes to `assistant.ts`, which can delegate to `assistant-workflows.ts`.

The other TypeScript files are modules imported by the dispatcher. You do not deploy them as separate Functions.

### 10.3 Deploy to Neon

Stop `neon dev` with `Ctrl+C` after local testing, then deploy from the `neon-functions` directory.

If the environment file is named `.env.local`:

```powershell
neon deploy --env .env.local
```

If it is named `.env`:

```powershell
neon deploy --env .env
```

`--env` tells the Neon CLI which file to load before it evaluates `neon.ts`. The manifest then passes the declared variables into the Function environment. Neon supplies `DATABASE_URL` for the Function's linked branch.

Check deployment status:

```powershell
neon functions get jobingest
```

Wait until the deployment status is `completed`. Copy the Function invocation URL. It looks like an HTTPS URL on a Neon compute domain.

Your Python worker will use this URL as `NEON_INGEST_URL`.

Official deployment references:

- <https://neon.com/docs/compute/functions/get-started>
- <https://neon.com/docs/compute/functions/deploy>
- <https://neon.com/docs/cli/quickstart>

---

# Part III — Connect the worker and initialize the applier assistant

## 11. Configure the Python worker environment

Return to a PowerShell terminal at the **repository root** (not inside `neon-functions`).

Copy the root example file:

```powershell
Copy-Item .env.example .env
```

Open `.env` and set these three values:

```dotenv
NEON_INGEST_URL=https://YOUR_DEPLOYED_FUNCTION_INVOCATION_URL/
INGEST_API_KEY=THE_SAME_INGEST_KEY_CONFIGURED_IN_NEON
APPLIER_API_KEY=THE_SAME_APPLIER_KEY_CONFIGURED_IN_NEON
```

You may also add optional source credentials here when the corresponding source is approved and configured. Do not put `DATABASE_URL` in this file. The Python worker calls the HTTPS Function; it does not connect directly to PostgreSQL.

### 11.1 Load `.env` into the current PowerShell session

Remember: the Python code does not automatically parse `.env`. For this terminal session, run:

```powershell
Get-Content .env | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith('#') -and $line.Contains('=')) {
        $parts = $line.Split('=', 2)
        $name = $parts[0].Trim()
        $value = $parts[1].Trim()
        if ($name) {
            Set-Item -Path "Env:$name" -Value $value
        }
    }
}
```

The environment variables are available only in this PowerShell process and child processes started from it. When you open a new PowerShell window, load the file again.

You can confirm that the variables exist without printing their secret values:

```powershell
[bool]$env:NEON_INGEST_URL
[bool]$env:INGEST_API_KEY
[bool]$env:APPLIER_API_KEY
```

Each should return `True`.

### Bash / Git Bash alternative

If you use Bash, run this from the repository root:

```bash
set -a
source .env
set +a
```

Do not paste actual secrets into screenshots, issue reports, or chat logs.

## 12. Initialize your candidate profile in Neon

There are two candidate profiles in this project, and they serve different purposes:

- The local YAML file is used by Python's local deterministic matching and local digest output.
- The Neon `candidate_profile` record is used by the private applier assistant, persisted digest generation, AI matching, document generation, application Q&A, and autofill.

You must initialize the Neon profile before expecting the applier assistant to produce meaningful results.

### Option A — Bootstrap from resume text using AI

This option requires at least one AI provider configured in `neon-functions/.env.local` and deployed.

1. Put a text-readable copy of your resume in a local file, for example `my-resume.txt`. You can export/copy your CV text from your document; the endpoint accepts text, not a binary DOCX/PDF upload.
2. In PowerShell at the repository root, set the base URL and applier key:

```powershell
$base = "https://YOUR_DEPLOYED_FUNCTION_INVOCATION_URL"
$applierKey = "YOUR_APPLIER_API_KEY"
$headers = @{ "X-Applier-Key" = $applierKey }
$resumeText = Get-Content -Raw .\my-resume.txt
$body = @{
    resume_text = $resumeText
    filename = "my-resume.txt"
} | ConvertTo-Json -Depth 10
```

3. Call the endpoint:

```powershell
$result = Invoke-RestMethod `
    -Method Post `
    -Uri "$base/assistant/bootstrap" `
    -Headers $headers `
    -ContentType "application/json" `
    -Body $body

$result | ConvertTo-Json -Depth 12
```

4. Read the returned profile carefully. Bootstrap extracts facts from the resume and stores a versioned resume/profile. It is a convenience, not proof that every extracted field is correct.
5. Correct any title, skill, experience, location, seniority, or preference values using the profile update endpoint described below.

The request must contain at least 100 characters of `resume_text`; the schema caps it at 100,000 characters. If no AI provider is configured, the endpoint returns an error indicating that no AI provider is available.

### Option B — Enter the structured profile manually

This option does not require an AI provider.

Use this as a template and replace the sample values with your own verified information:

```powershell
$base = "https://YOUR_DEPLOYED_FUNCTION_INVOCATION_URL"
$applierKey = "YOUR_APPLIER_API_KEY"
$headers = @{ "X-Applier-Key" = $applierKey }

$profile = @{
    headline = "Your professional headline"
    country = "Your country"
    location = "Your city or region"
    anchor_skill = "Your strongest core skill"
    target_titles = @("Target Role One", "Target Role Two")
    primary_skills = @("Python", "SQL", "Machine Learning")
    secondary_skills = @("Data Engineering", "Cloud")
    years_experience = 5
    seniority = "senior"
    preferences = @{
        remote_policy = "anywhere"
        allowed_country_codes = @("ID")
        timezone_utc_offsets = @(7, 8, 9, 10, 11, 12)
        strict_timezone = $false
        requires_visa_sponsorship = $false
    }
} | ConvertTo-Json -Depth 10

Invoke-RestMethod `
    -Method Put `
    -Uri "$base/assistant/profile" `
    -Headers $headers `
    -ContentType "application/json" `
    -Body $profile
```

The example is not a recommended candidate profile; replace every example skill and value with facts that apply to you.

You can read the saved server profile with:

```powershell
Invoke-RestMethod -Method Get -Uri "$base/assistant/profile" -Headers $headers
```

Every profile update increments `profile_version`. Historical job-match assessments remain associated with the version of your profile that produced them. This is important: if you change your skills or preferences, old scores are not silently treated as if they were calculated using the new profile.

### 12.1 Add confirmed facts (optional)

The assistant can use additional facts you explicitly confirm. For example, a work achievement or a verified certification can be saved through `PUT /assistant/facts`.

Payload shape:

```json
{
  "facts": [
    {
      "key": "cloud_certification",
      "value": "Exact certification name and issuer",
      "category": "certification",
      "sensitive": false
    }
  ]
}
```

The facts endpoint updates the profile version. Only add facts you are comfortable storing in this private database. Avoid secrets and sensitive personal information. The Q&A workflow uses confirmed, non-sensitive facts.

## 13. Run one real ingestion from your own computer

Before running this, make sure:

- The database schema is initialized.
- The Function deployment status is completed.
- `NEON_INGEST_URL`, `INGEST_API_KEY`, and `APPLIER_API_KEY` are loaded in the current PowerShell session.
- The candidate profile is initialized in Neon if you want persisted assistant digest generation.
- `source_admin validate` passes.

From the repository root:

```powershell
uv run python -m ooccupy_engine.pipeline --trigger local
```

### 13.1 What happens in normal mode

The normal run adds backend coordination that dry-run mode intentionally skips:

1. Python calls `GET /recent-keys` using the ingestion Bearer key. Neon returns normalized `(company_norm, title_norm)` pairs seen in the last seven days.
2. Python calls `GET /applied-keys`. These are permanent exclusions for roles you already applied to, based on canonical URL and/or content hash.
3. Python calls `GET /source-health`. It retrieves each source's previous failure/circuit status, ETag, Last-Modified value, cursor, polling time, and daily request count.
4. `select_pollable_sources()` skips providers that are inside an open circuit, have not reached their polling interval, or do not have enough daily quota for their configured pagination window.
5. `RssJsonScraper` fetches enabled API/RSS sources asynchronously. The Selenium scraper is used only for request-ready Selenium entries that are not suppressed by an API/RSS connector in the same `source_group`.
6. `digester.py` converts raw postings into normalized `JobRecord` objects and removes local duplicates.
7. Quality scoring and cross-source identity comparison are computed. Similar records become review candidates; they are not automatically merged.
8. Jobs already in the permanent applied-job archive are filtered out.
9. Optional local profile scoring and local search filters are applied for the local digest artifacts.
10. The Python client sends the remaining jobs to `POST /ingest` in batches. The default batch size is 50, and the API supports up to 100 jobs per request.
11. Each POST includes an idempotency key. If a network retry replays the same request, Neon can return the earlier result instead of inserting the same batch again.
12. If `APPLIER_API_KEY` is available and `--no-assistant` was not supplied, Python also calls `POST /assistant/digest` after ingestion. That produces a persisted candidate-aware digest using the profile stored in Neon.

The job catalogue has a seven-day discovery retention rule. Candidate-owned data — saved jobs, application history, resume/profile data, digest snapshots, and generated documents — is stored separately so a short-lived discovery row can expire without deleting your application history.

### 13.2 Useful pipeline options

```powershell
# Dry-run only; no Neon calls
uv run python -m ooccupy_engine.pipeline --dry-run --trigger local

# Use a specific source registry
uv run python -m ooccupy_engine.pipeline --sources config/sources.yaml --trigger local

# Use an explicit local candidate profile
uv run python -m ooccupy_engine.pipeline --profile config/candidate_profile.yaml --trigger local

# Apply optional local digest filters
uv run python -m ooccupy_engine.pipeline --filters config/search_filters.yaml --trigger local

# Ingest jobs, but do not trigger the assistant digest afterward
uv run python -m ooccupy_engine.pipeline --no-assistant --trigger local

# Limit the number of jobs the server assistant evaluates for its digest
uv run python -m ooccupy_engine.pipeline --digest-max-jobs 30 --trigger local
```

Available `--trigger` values are `schedule`, `manual`, and `local`. The value is written into the ingestion/digest audit metadata.

---

# Part IV — GitHub Actions automation

## 14. Configure GitHub after the local Neon run works

The workflow file is:

```text
.github/workflows/ingest.yml
```

It has two triggers:

- Scheduled run: `17 */4 * * *`.
- Manual run: `workflow_dispatch`, with a `dry_run` checkbox.

GitHub cron uses UTC. The expression runs at minute 17 every four hours, not at minute 17 of your local timezone. Since Asia/Jayapura is UTC+9, convert the listed UTC times before expecting a run at a particular local time.

### 14.1 Add repository secrets

In GitHub:

1. Open the repository.
2. Select **Settings**.
3. Open **Secrets and variables → Actions**.
4. Add the secrets below.

Required for a real scheduled/manual ingestion:

| GitHub secret | Value |
|---|---|
| `NEON_INGEST_URL` | Deployed Neon Function invocation URL. |
| `INGEST_API_KEY` | Exact `INGEST_API_KEY` configured in the Neon Function. |
| `APPLIER_API_KEY` | Exact `APPLIER_API_KEY` configured in the Neon Function. |

Optional source credentials are only needed if you have intentionally enabled a gated source. Examples include `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`, `JOOBLE_API_URL`, `CAREERJET_API_KEY`, `FINDWORK_API_KEY`, `REED_API_KEY`, `JOBSPIPE_API_KEY`, and `TEAMTAILOR_API_KEY`.

`CAREERJET_USER_IP` is read as a GitHub Actions variable in this workflow, not as a secret.

Do **not** place `DATABASE_URL`, OpenRouter/Gemini/xAI keys, or Telegram bot credentials in the GitHub worker. The worker talks to Neon over HTTPS; AI/provider credentials live with the Neon Function.

### 14.2 First GitHub run should be a dry run

1. Open the **Actions** tab.
2. Select **Job ingestion pipeline**.
3. Click **Run workflow**.
4. Set `dry_run` to `true`.
5. Start the workflow.
6. Open the run and inspect its logs.
7. Download the uploaded `artifacts/` artifact.

This verifies the GitHub Python environment, source registry, provider connectivity, and digestion without writing data to Neon.

When the dry run is healthy and the repository secrets are correct, run the workflow manually again with `dry_run` set to `false`.

The workflow installs Chromium/ChromeDriver because Selenium may be used later. It uploads artifacts even when the run fails, with seven-day artifact retention.

### 14.3 Understand the two GitHub workflows

| File | Trigger | What it checks/does |
|---|---|---|
| `.github/workflows/ingest.yml` | Schedule and manual dispatch | Installs Python, `uv`, Chrome/ChromeDriver, syncs dependencies, runs the pipeline, and uploads artifacts. |
| `.github/workflows/ci.yml` | Push and pull request to `main`/`master` | Runs Ruff, mypy, pytest, source registry validation, Node dependency installation, and TypeScript type-checking. |

The supplied archive does not include a resolved `uv.lock` or `neon-functions/package-lock.json`. Generate those in an internet-connected development environment and commit them if you want repeatable dependency versions. The current ingestion workflow runs `uv lock` before `uv sync --frozen`, so it can create a lock during the runner execution, but a generated lock that is not committed is not a fixed dependency contract across separate workflow runs.

---

# Part V — How to operate the applier assistant

## 15. Understand the assistant endpoints

Every `/assistant/...` route requires the `X-Applier-Key` header. In PowerShell:

```powershell
$base = "https://YOUR_DEPLOYED_FUNCTION_INVOCATION_URL"
$applierKey = "YOUR_APPLIER_API_KEY"
$assistantHeaders = @{ "X-Applier-Key" = $applierKey }
```

The assistant API is not a frontend. These endpoints are the backend operations that a future web UI, PowerShell command, Postman request, or MCP client can call.

### 15.1 Common assistant routes

| Method | Endpoint | What it does |
|---|---|---|
| GET | `/assistant/overview` | Summary of candidate, jobs, source health, and AI health. |
| GET | `/assistant/analytics` | Acquisition, source-quality, application-funnel, and calendar statistics. |
| GET | `/assistant/export` | Exports candidate/application records as JSON. Resume/document contents are opt-in query parameters. |
| GET | `/assistant/profile` | Reads the current server-side candidate profile. |
| PUT | `/assistant/profile` | Updates the profile and increments profile version. |
| POST | `/assistant/bootstrap` | Extracts a profile and stores a resume version from resume text using an AI provider. |
| GET / PUT | `/assistant/facts` | Reads or updates user-confirmed facts. |
| GET | `/assistant/jobs` | Lists/searches recent jobs with stored match details. |
| POST | `/assistant/match` | Runs matching for one job. |
| POST | `/assistant/digest` | Scores recent jobs and persists a digest. |
| GET | `/assistant/digest/latest` | Retrieves the most recent digest. |
| GET | `/assistant/digests` | Lists digest history. |
| POST | `/assistant/compare` | Compares two to five job IDs. |
| POST | `/assistant/jobs/status` | Marks a job as `new`, `saved`, or `skipped`. |
| GET / DELETE | `/assistant/saved` and `/assistant/saved/:job_id` | Lists or removes saved jobs. |
| GET / POST | `/assistant/applications` | Lists or archives an application. |
| GET / POST | `/assistant/materials` | Lists or generates tailored documents. |
| POST | `/assistant/answer` | Answers a job/application question from profile/resume and confirmed facts. |
| POST | `/assistant/autofill` | Returns form-field fill suggestions. It does not submit the form. |
| POST | `/assistant/documents/ingest` | Stores an existing/generated document against a job. |
| GET / POST / PUT / DELETE | `/assistant/interviews` | Manages interview records. DELETE marks an interview cancelled. |
| GET / POST / PUT | `/assistant/reminders` | Manages reminder records. |
| GET / PUT | `/assistant/identity-review` | Lists and reviews possible cross-source duplicate pairs. |
| GET | `/assistant/source-quality` | Reads source quality history and schema drift. |

### 15.2 Create a deterministic digest first

After your Neon profile exists and jobs have been ingested, trigger a digest without AI first:

```powershell
$body = @{
    max_jobs = 50
    min_score = 0
    include_ai = $false
    refresh_existing = $false
    trigger_source = "manual"
} | ConvertTo-Json -Depth 10

Invoke-RestMethod `
    -Method Post `
    -Uri "$base/assistant/digest" `
    -Headers $assistantHeaders `
    -ContentType "application/json" `
    -Body $body
```

Then read the latest digest:

```powershell
Invoke-RestMethod -Method Get -Uri "$base/assistant/digest/latest" -Headers $assistantHeaders
```

This is the recommended first assistant test because it validates profile/job/database matching without depending on an AI provider.

The server-side digest uses the candidate profile stored in Neon. It considers recent jobs in the seven-day window, excludes jobs already applied to/skipped/archived, and reuses match assessments for the current profile version unless `refresh_existing` is true.

### 15.3 Understand the match score

The matching code is deliberately explainable. It considers categories such as:

- Skill overlap.
- Target-title alignment.
- Seniority alignment.
- Candidate/job location eligibility.
- Timezone compatibility.
- Remote-work compatibility.
- Salary fit where currency/period data permits comparison.

The API returns strengths, gaps, blockers, and score breakdowns. An AI provider can add an assessment, but deterministic hard blockers still constrain the result. Do not interpret a score as a guarantee that an employer will accept an application or that a role is legally available in your location.

### 15.4 Save a job

Call `POST /assistant/jobs/status` with a job ID:

```json
{
  "job_id": "32_character_lowercase_hex_job_id",
  "status": "saved",
  "notes": "Review the role and prepare a tailored resume."
}
```

The job ID is the `id` field returned by `/assistant/jobs` or a digest item. Do not use the URL in place of the ID.

### 15.5 Archive an application

After you apply on the employer's actual site, record it in OOccupy:

```json
{
  "job_id": "32_character_lowercase_hex_job_id",
  "status": "applied",
  "notes": "Submitted through the employer career page.",
  "tailored_notes": {}
}
```

Send that to `POST /assistant/applications` with `X-Applier-Key`.

This archive is important because the applied keys endpoint permanently excludes jobs already applied to from future worker runs, using canonical URL/content-hash matches.

### 15.6 Generate tailored materials

`POST /assistant/materials` accepts a job ID and one or more document kinds:

- `cover_letter`
- `resume_bullets`
- `interview_brief`

Example JSON:

```json
{
  "job_id": "32_character_lowercase_hex_job_id",
  "kinds": ["cover_letter", "resume_bullets", "interview_brief"]
}
```

This requires an AI provider. Review all generated claims before using them. The assistant should use the candidate's stored information, not invent achievements.

### 15.7 Ask an application question

`POST /assistant/answer` accepts:

```json
{
  "job_id": "32_character_lowercase_hex_job_id",
  "question": "Describe your experience with the required data platform.",
  "kind": "application"
}
```

The assistant uses the profile/resume and confirmed non-sensitive facts. If information is missing, it can mark `needs_user_input` and list missing facts. Treat that as a request for you to supply the truth, not an invitation for the model to guess.

### 15.8 Form autofill is suggestion-only

`POST /assistant/autofill` takes a page URL and a structured list of form fields. It returns proposed values and review reasons.

The code is intentionally conservative. It blocks or refuses to populate categories such as passwords, hidden/file/submit controls, consent/signature fields, protected demographic questions, sensitive identity data, home address, and visa/work-authorization questions. Existing user-entered values are preserved.

**There is no application-submit endpoint.** The assistant does not click Submit or transmit applications to employers. You review and enter the final information yourself.

### 15.9 Interviews and reminders

Use:

- `POST /assistant/interviews` to create an interview record.
- `GET /assistant/interviews` to list scheduled upcoming interviews.
- `PUT /assistant/interviews/:id` to update status/details.
- `POST /assistant/reminders` to create a reminder.
- `GET /assistant/reminders` to list pending reminders.
- `PUT /assistant/reminders/:id` to mark a reminder `done` or `dismissed`.

These are persisted records. The current code does not include a recurring background reminder-delivery service; do not assume a reminder will automatically send a Telegram/email notification at its due time.

---

# Part VI — Script-by-script walkthrough

This section explains what each important file does and where it sits in the execution order. Read it as a code navigation guide; the pipeline orchestrates most Python modules for you.

## 16. Python package: `src/ooccupy_engine/`

### 16.1 `pipeline.py` — the main controller

This is the script you will run most often:

```powershell
uv run python -m ooccupy_engine.pipeline
```

Its responsibilities, in order:

1. Parse command-line arguments such as `--dry-run`, `--trigger`, `--sources`, `--profile`, `--filters`, `--no-assistant`, and `--digest-max-jobs`.
2. Load the source registry, keyword taxonomy, local candidate profile, and optional search filters.
3. In normal mode, construct `NeonIngestionClient` and fetch recent role keys, applied exclusions, and source health from Neon.
4. Decide which sources may be polled by checking circuit-breaker state, last attempt/poll interval, and daily request budget.
5. Suppress Selenium sources that share a `source_group` with an API/RSS connector in the registry.
6. Run API/RSS scraping concurrently and isolate errors by source.
7. Run eligible Selenium sources and collect browser errors/debug artifacts.
8. Filter recent keys, digest/normalize records, calculate quality, and identify possible cross-source duplicates.
9. Remove jobs already applied to, optionally score locally, apply local digest filters, and collapse likely repeated postings for the local digest representation.
10. Write local artifacts.
11. In dry-run mode, stop without calling Neon.
12. In normal mode, post ingestion batches, then optionally request a persisted assistant digest.

Use `pipeline.py` when you want an actual collection run. Use `source_admin.py` when you want to inspect/test configuration without running the full pipeline.

### 16.2 `config.py` — settings and YAML registry loader

This file defines `Settings` and `SourceConfig`.

- `Settings.from_env()` reads environment variables such as `NEON_INGEST_URL`, `INGEST_API_KEY`, `APPLIER_API_KEY`, HTTP limits, source file path, artifact directory, and candidate profile path.
- `load_registry()` reads `config/sources.yaml`, expands `${ENV_VAR}` placeholders, checks source names/types/URLs/pagination values, and creates typed `SourceConfig` objects.
- `SourceConfig.request_ready` applies enabled, policy, and missing-credential checks.

If a source does not run, this is one of the first files to understand. The registry loader does not automatically load `.env`; the environment must already exist in the Python process.

### 16.3 `models.py` — raw and normalized job objects

This file defines the domain objects:

- `RawJob`: what an API/RSS/Selenium connector extracts from a provider.
- `JobRecord`: the normalized internal job record that the digester, matcher, quality logic, digest renderer, and Neon client use.

The model keeps job title, company, URL, Apply URL, description, source, salary, remote classification, and associated metadata. Property setters validate important values. `to_payload()` produces the JSON-compatible shape sent to Neon.

When adding a new field to the job pipeline, check `models.py`, the relevant scraper mapping, `digester.py`, `to_payload()`, the Zod schema in TypeScript, the SQL table, and the insert/update query. A field is not truly end-to-end just because you added it to YAML.

### 16.4 `logger.py` — structured logs

Configures structured JSON-style logging and log levels. Prefer the existing logger over `print()` statements so logs from local runs and GitHub Actions remain searchable and consistent.

Set `LOG_LEVEL=DEBUG` in your shell/environment when you need more detail, if the relevant code emits debug messages.

### 16.5 `utils/http.py` — reusable asynchronous HTTP client

`AsyncHttpClient` wraps `httpx.AsyncClient` and centralizes:

- Request timeout.
- Bounded concurrency using a semaphore.
- Retries for transient failures.
- Exponential backoff and jitter.
- HTTP status/error handling.
- Request counters by source tag.
- Conditional `304 Not Modified` handling where requested.

The pipeline creates one client and reuses it for source requests. This is preferable to creating a new TCP/HTTP client for every job record.

### 16.6 `utils/text.py` — shared text and URL normalization

Important functions include:

- `canonicalize_url()` — normalizes URL scheme/host and removes known tracking parameters.
- `stable_job_id()` — hashes the canonical URL into a stable job identifier.
- `clean_html()` — strips script/style/markup, decodes entities, and cleans whitespace.
- `normalize_company()` — normalizes employer names for comparisons.
- `normalize_title()` — normalizes role names for comparisons.
- `redact_secrets()` — removes likely secret values from error messages before logging.

These functions are central to stable IDs and deduplication. A change in URL canonicalization can change the generated job ID, so test it before changing the logic.

### 16.7 `scrapers/base.py` — common scraper contract

Defines the abstract scraper interface. The RSS/JSON and Selenium scrapers implement the same general `scrape()` shape, allowing the pipeline to handle their outputs consistently.

### 16.8 `scrapers/rss_json.py` — API, RSS, and ATS adapters

This is the main collector for official API/RSS integrations.

It contains:

- JSON path lookup helpers.
- Generic `field_map` parsing.
- Provider-specific adapters such as RemoteOK, Remotive, Himalayas, Jobicy, Arbeitnow, Working Nomads, Greenhouse, Lever, Ashby, SmartRecruiters, Workable, Recruitee, Teamtailor, Workday, Adzuna, Jooble, Careerjet, Findwork, The Muse, Reed, JobTech, and others.
- RSS/Atom parsing.
- Authentication/header/query setup.
- ETag/Last-Modified conditional requests.
- Page, offset, and cursor pagination.
- Source-level metrics and isolated errors.

When a provider changes its JSON response, this is the first adapter file to inspect. If its JSON field names differ from a currently supported adapter, update the mapping and add a fixture test. Do not simply copy the URL into YAML and assume every API response has the same shape.

For a simple endpoint, YAML `field_map` may be enough. For a provider with special fields/pagination/business rules, it may need a named adapter in this file.

### 16.9 `scrapers/selenium_driver.py` — browser-only fallback

This file is for career pages where useful data is only rendered after JavaScript runs and no suitable official API/RSS path is available.

It:

1. Starts Chrome in headless mode with hardened arguments.
2. Uses explicit `WebDriverWait` rather than fixed sleeps.
3. Finds job cards using CSS selectors configured in `sources.yaml`.
4. Extracts title, employer, URL, description, and location.
5. Optionally visits detail pages if `detail_page: true`.
6. Saves a screenshot and HTML snapshot under `artifacts/` if scraping fails.
7. Closes Chrome with a context manager even when an exception occurs.

Do not use Selenium when a reliable permitted API/RSS feed is already available. Before enabling a Selenium entry, provide valid selectors and review the site's access policy.

### 16.10 `digester.py` — turn `RawJob` into `JobRecord`

This is the normalization stage. It handles:

- URL canonicalization and stable ID generation.
- Title/company normalization.
- Description cleanup.
- Published timestamp normalization.
- Salary value/currency/period extraction.
- Tag extraction using `tag_keywords` from the source registry.
- Remote classification.
- Seniority and employment type extraction.
- Visa sponsorship signal detection.
- Content hashing and role fingerprint assignment.
- In-batch duplicate filtering.
- Filtering against previously applied URLs/content hashes.

Raw provider payloads differ. The digester is where they are converted into the internal OOCCupy data contract.

### 16.11 `salary.py` — period normalization without FX conversion

Normalizes salary periods such as hourly, daily, weekly, monthly, and annual. It can calculate an annualized value when the period and currency are known.

It does **not** convert USD into IDR, EUR into USD, or any other currency. Annualized figures retain the original currency, so a numeric USD amount is never treated as directly comparable to an IDR amount.

### 16.12 `quality.py` — job record completeness score

Assesses whether a job record has useful title, employer, URL, description, date, location, Apply URL, tags, salary, and other fields. It returns a quality score plus flags describing missing or suspicious fields.

This is not an employer rating and not a candidate-match score. Keep these concepts separate:

- `quality_score`: how complete/useful the collected record appears.
- `match_score`: how well the job appears to fit the candidate.

### 16.13 `identity.py` — cross-source duplicate candidates

Builds role fingerprints and compares normalized employer/title/location/content signals. Similar postings from different sources may become `job_identity_candidates`.

The system does not automatically merge those records. A human can review and mark a pair as confirmed or dismissed. This avoids incorrectly merging two genuinely different vacancies at the same company with similar titles.

`collapse_for_digest()` reduces repetitive listings in the local digest representation. It is not a replacement for the permanent identity-review workflow.

### 16.14 `matching.py` — local deterministic candidate matching

Loads the local profile model and produces a `MatchResult` with score breakdown, strengths, gaps, and blockers.

Its categories include skill, title, seniority, location, timezone, remote policy, and salary. This is deterministic Python matching; it does not call an AI provider.

The server has a separate TypeScript implementation (`assistant-matching.ts`) because the Neon assistant must calculate matches next to the database. The two sides are related but are not the same code file. When changing scoring rules, check both implementations and their tests so local and server scoring do not drift unexpectedly.

### 16.15 `filters.py` — local digest selection filters

Applies minimum match score, minimum quality, remote-only, maximum age, required/excluded tags, blocked employers, allowed sources, and keyword rules.

These filters affect the Python-generated digest selection. They do not decide which valid job records are inserted into Neon.

### 16.16 `search_plan.py` — query suggestions from candidate profile

Creates prioritized search queries from anchor skill, target titles, primary skills, preferred search terms, and locations. It writes `artifacts/search_plan.json` when a local profile is available.

This produces suggestions; it does not automatically submit those search queries to every job board.

### 16.17 `digest.py` — local digest files

Creates the local digest summary and writes:

- `digest.json`
- `digest.md`
- `digest.html`
- `digest.csv`

This is useful for checking scraping/matching without opening the Neon assistant UI (which this repository does not contain).

### 16.18 `client.py` — Python-to-Neon HTTP client

`NeonIngestionClient` is the boundary between Python and the deployed Function.

It:

- Adds `Authorization: Bearer ...` for ingestion routes.
- Adds `X-Applier-Key` when the assistant key is supplied.
- Fetches recent keys, applied keys, source health, and source quality.
- Sends job batches with an idempotency key.
- Retries transient network/429/5xx failures while preserving the idempotency header for the request.
- Calls the assistant digest endpoint when asked.

If Python can scrape jobs but cannot send them, inspect this file and the Neon URL/key values before changing scraper code.

### 16.19 `source_admin.py` — operator CLI

The module behind:

```powershell
uv run python -m ooccupy_engine.source_admin list
uv run python -m ooccupy_engine.source_admin validate
uv run python -m ooccupy_engine.source_admin probe --only remoteok
uv run python -m ooccupy_engine.source_admin quality
```

Use this as your first debugging tool for source configuration. `quality` is the one command that needs the deployed Neon backend.

### 16.20 `mcp_server.py` — optional assistant tool bridge

This exposes selected private assistant operations as MCP tools over **stdio**. It can provide an MCP-compatible client with tools such as job search, overview, analytics, comparison, save job, interviews, reminders, identity review, source quality, latest/create digest, and candidate export.

It is not a public HTTP server and it is not needed for normal scraping/ingestion.

To enable it:

```powershell
uv sync --extra mcp
```

Set `NEON_INGEST_URL` and `APPLIER_API_KEY` in the environment used by the MCP host, then run:

```powershell
uv run ooccupy-mcp
```

The MCP host must be configured to launch this command using stdio transport. Do not expose an unauthenticated notebook or public tunnel as the MCP host.

---

## 17. TypeScript package: `neon-functions/src/`

These files run inside the Neon Function. They are not launched independently.

### 17.1 `index.ts` — HTTP router / entry point

This is the Function's main entry point.

1. Receives the incoming HTTP `Request`.
2. Reads its method and pathname.
3. Routes `/recent-keys`, `/applied-keys`, `/source-health`, `/source-quality`, and `/ingest` to ingestion handlers.
4. Routes `/assistant/...` to the private assistant handler.
5. Handles the root route `/` by returning a service/endpoint description.
6. Applies exact-origin CORS headers when `FRONTEND_URL` matches the browser request's origin.

CORS is a browser permission mechanism. It is not authentication. The API keys still protect the private routes.

### 17.2 `auth.ts` — authentication helpers and JSON responses

Contains the ingestion and assistant authentication checks. It compares fixed-size SHA-256 digests with Node's `timingSafeEqual` to avoid leaking token length through the comparison operation.

It also creates consistent JSON responses and 401 responses.

### 17.3 `db.ts` — database connection

Uses `@neondatabase/serverless` and obtains `DATABASE_URL` from the Neon Function environment. The first query initializes the shared SQL client.

You do not add `DATABASE_URL` to GitHub Actions. Neon injects it into the Function.

### 17.4 `schema.ts` — ingestion request validation

Defines Zod schemas for incoming job records, source metrics, source errors, and the overall ingest request.

Think of Zod as a gate at the API boundary: it checks that JSON fields have the expected types/ranges before database work begins.

### 17.5 `ingest.ts` — POST `/ingest`

This is the most important TypeScript file for the ingestion path.

1. Requires POST and a valid Bearer ingestion key.
2. Checks request size and JSON validity.
3. Requires an `Idempotency-Key` header.
4. Validates job records and source metrics with Zod.
5. Checks whether the same idempotency key/body has already been processed.
6. Performs recent company/title duplicate checks and bulk insert/update/observation logic.
7. Updates source health/circuit/quota state and stores source quality history.
8. Performs retention cleanup.
9. Writes ingestion audit results.
10. Commits the grouped work in a serializable database transaction.

If the same idempotency key is replayed with a different request body, the API returns a conflict instead of treating it as the same batch.

### 17.6 `recent-keys.ts` — ingestion-side read endpoints

Implements:

- `GET /recent-keys` — role/employer keys seen within the rolling seven-day window.
- `GET /applied-keys` — permanent applied-job URL/content-hash exclusions.
- `GET /source-health` — previous source polling and circuit state.
- `GET /source-quality` — historical source-quality runs.

Each endpoint requires the ingestion Bearer key.

### 17.7 `assistant.ts` — core candidate/application assistant routes

This module handles the main private assistant features:

- Profile read/update.
- Resume bootstrap and versioned resume storage.
- Confirmed profile facts.
- One-job match assessment.
- Digest generation and digest retrieval.
- Tailored document generation and listing.
- Document ingestion.
- Application question answering.
- Form autofill suggestion generation.
- Job status changes.
- Application archive creation/listing.
- Saved-job listing/removal.
- Overview.

All these routes are protected by `X-Applier-Key` and route-specific rate limits.

### 17.8 `assistant-schema.ts` — input contracts for the core assistant

Defines the Zod schemas used by `assistant.ts`. It limits fields, string lengths, enum values, job ID formats, and list sizes.

If you add an assistant request field, update its schema as well as the handler. If you update only the handler, Zod may reject the field before the handler sees it.

### 17.9 `assistant-matching.ts` — server-side deterministic matching

Implements the database-side candidate matching rules. It scores skills, titles, seniority, location/country eligibility, remote policy, timezone, and salary context. It produces strengths, gaps, blockers, and a breakdown.

This is the TypeScript counterpart to Python `matching.py`. Keep both implementations aligned when changing core scoring logic.

### 17.10 `assistant-workflows.ts` — comparison, analytics, calendar, identity/source review, export

Handles the additional cockpit routes:

- Job comparison.
- Identity-review queue and reviewer decisions.
- Source-quality history for assistant operators.
- Application/source/calendar analytics.
- Candidate-data export.
- Interview records.
- Reminder records.

### 17.11 `assistant-workflow-schema.ts` — workflow input validation

Zod schemas for interview creation/update, reminder creation/update, job comparison, and identity-review decisions.

### 17.12 `ai.ts` — AI provider adapters and failover

Supports OpenRouter, Gemini, Grok, Cloudflare Workers AI, and compatible Colab/Kaggle endpoints.

It:

1. Reads provider settings from the Neon Function environment.
2. Orders available providers using `AI_PROVIDER_ORDER`.
3. Checks stored provider circuit state.
4. Calls providers using their API format.
5. records provider events and health/latency.
6. Falls back to the next provider after a failure, where available.

The callers still validate structured AI output before storing it. AI output is not treated as a trusted source of personal facts.

### 17.13 `neon.ts` — deployment manifest

This is not an HTTP route. It tells the Neon CLI:

- The Function slug (`jobingest`).
- The display name.
- The entry file (`./src/index.ts`).
- Which environment variables must or may be supplied to the Function.

When you add a new environment variable that the deployed Function needs, check whether it must also be declared in `neon.ts`. Merely adding a line to a local `.env.local` does not guarantee the Function will receive it if the manifest does not declare it.

### 17.14 `package.json` and `tsconfig.json`

- `package.json` lists Node dependencies and commands such as `npm run dev`, `npm run deploy`, and `npm run typecheck`.
- `tsconfig.json` defines how TypeScript is checked and how modules are interpreted.

Do not install TypeScript packages at the repository root. Work inside `neon-functions` because that is where `package.json` exists.

---

## 18. SQL files and migrations

### 18.1 `sql/schema.sql`

Full current database definition for a new database. It creates both job-ingestion tables and the candidate/application assistant tables.

### 18.2 `sql/migrations/002_...sql` through `006_...sql`

These are upgrade steps for an existing earlier schema:

- `002_source_registry_and_apply_urls.sql`: application links and source polling/health structures.
- `003_assistant_cockpit_and_quality.sql`: source quality, identity, assistant cockpit, and related structures.
- `004_identity_review_snapshots.sql`: preserves evidence snapshots for duplicate review.
- `005_salary_quality_constraints.sql`: validates salary period, annualized range, and remote type fields.
- `006_application_job_snapshot.sql`: preserves structured job details in the permanent application archive.

For a new empty database, use `schema.sql`; do not run the migrations again afterward. For an existing database, use the ordered migration procedure after backup.

---

## 19. Configuration, test, and workflow files

| File | Purpose |
|---|---|
| `pyproject.toml` | Python version, dependencies, build settings, pytest/Ruff/mypy configuration, and CLI commands. |
| `.env.example` | Template for Python worker environment values. It is not loaded automatically. |
| `.gitignore` | Prevents local environments, secrets, Node packages, and candidate profile from being committed. |
| `config/sources.yaml` | Main 43-entry source registry and tag keyword dictionary. |
| `config/sources.schema.json` | JSON Schema documentation/validation contract for editing the source registry. |
| `config/candidate_profile.example.yaml` | Template for local Python matching profile. |
| `config/search_filters.example.yaml` | Template for local digest filters. |
| `config/company_targets.example.yaml` | Company-specific ATS examples to copy into the main source registry. |
| `docs/SOURCE_CATALOG.md` | Source catalog and policy notes. |
| `docs/SOURCE_OPERATIONS.md` | Operator details for source configuration, probing, and debugging. |
| `docs/REFERENCE_REVIEW.md` | Summary of external repository patterns and what was adopted. |
| `.github/workflows/ingest.yml` | Scheduled/manual worker run. |
| `.github/workflows/ci.yml` | Python and TypeScript validation pipeline. |
| `tests/` | Unit tests for scraping, normalization, deduplication, quality, matching, filters, and client behavior. |

---

# Part VII — Debugging and day-to-day use

## 20. If a command fails, locate the layer first

| Symptom | First place to inspect | Next action |
|---|---|---|
| `Source registry not found` | Current directory / `config.py` | Change to repository root and verify `config/sources.yaml` exists. |
| `NEON_INGEST_URL and INGEST_API_KEY are required` | Python environment | Confirm root `.env` was loaded into the current PowerShell session. |
| HTTP 401 from `/recent-keys` or `/ingest` | Ingestion key | Compare worker `INGEST_API_KEY` with the Function environment. Check that the header is `Authorization: Bearer ...`. |
| HTTP 401 from an assistant route | Applier key | Compare `APPLIER_API_KEY`; use the `X-Applier-Key` header, not Bearer auth. |
| Source does not appear in requests | `sources.yaml` / `source_admin list` | Check `enabled`, `policy_status`, required environment variables, poll interval, daily quota, and source circuit status. |
| Probe returns 401/403/404 | Source endpoint/auth | Re-check provider docs, URL, headers, credentials, and whether public access is still supported. |
| Probe returns 200 but zero jobs | `rss_json.py` adapter / response structure | Inspect provider JSON/RSS fixture and the adapter's `response_path`/field mapping. |
| Jobs fetched but digest empty | `digester.py`, `filters.py`, local profile | Inspect `dry_run_jobs.json`, quality flags, and filter settings. |
| Local score is missing | Candidate profile path | Check that `config/candidate_profile.yaml` exists and was passed via `--profile`. |
| Assistant says candidate profile not found | Neon `candidate_profile` | Run bootstrap or `PUT /assistant/profile`; local YAML is separate. |
| Resume bootstrap returns 503 | AI provider config | Confirm at least one provider key/model is configured and was passed through `neon.ts` deployment. |
| `DATABASE_URL is not available` | Neon Function linkage | Re-run `neon link`, verify the branch environment, and redeploy. |
| TypeScript compile error | `neon-functions` package | Run `npm install` then `npm run typecheck`; inspect the first TypeScript error. |
| Selenium fails | Chrome/ChromeDriver/selectors | Inspect the timestamped screenshot and HTML under `artifacts/`. |
| GitHub scheduled run fails but local works | GitHub secrets and workflow env | Compare repository secrets, source credentials, working directory, and artifact logs. |

## 21. Useful debugging commands

Run these from the repository root:

```powershell
# List sources and their configuration gates
uv run python -m ooccupy_engine.source_admin list

# Validate all source configuration
uv run python -m ooccupy_engine.source_admin validate

# Probe one API/RSS provider
uv run python -m ooccupy_engine.source_admin probe --only remoteok

# Read source-quality history from Neon
uv run python -m ooccupy_engine.source_admin quality --only remoteok --limit 10

# Run the Python tests
uv run pytest

# Lint Python
uv run ruff check .

# Type-check Python
uv run mypy src

# Dry-run all configured/ready collection sources
uv run python -m ooccupy_engine.pipeline --dry-run --trigger local
```

From `neon-functions`:

```powershell
# Install Node packages
npm install

# Check TS types
npm run typecheck

# Run Neon Function locally
neon dev

# Deploy Function using the local Neon env file
neon deploy --env .env.local

# Inspect deployed Function
neon functions get jobingest
```

## 22. Understand the most important counters

When reading the pipeline summary or `dry_run_jobs.json`, these counters answer different questions:

| Counter | Meaning |
|---|---|
| `sources_enabled` | Registry sources marked enabled, before operational skips. |
| `sources_quarantined` | Sources skipped because their server circuit breaker is open. |
| `sources_skipped_poll_interval` | Sources not due for another poll yet. |
| `sources_skipped_daily_quota` | Sources skipped because the available daily request budget is too small for the configured pagination window. |
| `raw_fetched` / `raw_count` | Number of raw jobs returned by source adapters before digestion. |
| `preflight_skipped` | Jobs already matching the recent company/title keys. |
| `skipped_applied` | Jobs excluded because they match permanent applied history. |
| `digested` | Normalized job records that remain after the relevant local filters. |
| `ingested` | Job records inserted by the Neon ingestion response. |
| `server_skipped_duplicates` | Records skipped by backend duplicate logic. |
| `source_errors` | Number of source/assistant errors collected during the run. |
| `assistant_digest_id` | ID of the persisted assistant digest, when successfully created. |

A source error does not necessarily make the entire pipeline fail. The pipeline is designed to continue when an individual feed breaks. Inspect the error count and per-source error records rather than treating a zero exit code as proof that every provider succeeded.

---

# Part VIII — Extending the project safely

## 23. How to add a new API source

For a new JSON API, use this sequence:

1. Read the provider's official API documentation and terms.
2. Confirm the endpoint, authentication method, rate limit, pagination, attribution rules, and permitted use.
3. Add a source entry to `config/sources.yaml` with `enabled: false` until it is reviewed.
4. Set `type: json` and the correct `adapter` if one already exists.
5. If the JSON structure is simple, use `field_map` or `response_path` where supported.
6. If the provider has a unique response shape, pagination scheme, or special field logic, implement a named adapter branch in `scrapers/rss_json.py`.
7. Confirm the adapter returns `RawJob` values with correct `url` and `apply_url` semantics.
8. Add/adjust tests using a saved provider response fixture. Unit tests should not depend on the live provider.
9. Run `source_admin validate`.
10. Run `source_admin probe --only your-source-name`.
11. Inspect the job count and a sample normalized record in a dry run.
12. Only then set `enabled: true` and `policy_status: verified` when the policy review genuinely supports it.

### A note about generic field maps

A generic source can map the provider's JSON fields to the internal job fields. For example, a provider might use `job_title`, `employer`, and `application_url` instead of `title`, `company`, and `apply_url`.

The field map belongs to the provider schema, not the name you wish the fields had. Inspect one real API response first. If the provider uses nested arrays/objects or unusual salary/date semantics, a generic field map may not be sufficient and a custom adapter branch is safer.

## 24. How to add a new RSS source

1. Verify that the publisher really exposes an RSS/Atom feed.
2. Add a source entry with `type: rss`, official feed URL, attribution fields, poll interval, policy URL/status, and intended usage.
3. Keep Selenium disabled for the same `source_group`.
4. Run registry validation and a single-source probe.
5. Inspect `published_at`, item title, company extraction, and Apply URL in dry-run output.

Do not scrape the same board's HTML simply because the RSS description is short. First check whether the API/RSS feed already contains a link to the original listing or a permitted detail endpoint.

## 25. How to add an employer ATS target

The examples in `company_targets.example.yaml` are per-company, not global aggregators.

For example, a Greenhouse connector needs the real public board token/slug for the company. A Lever connector needs the correct posting slug. An Ashby connector needs the actual job board identifier. A template with `REPLACE_WITH_...` is not a working source.

After copying an entry into `sources.yaml`, configure its company name and attribution links, verify that the public endpoint is actually exposed, test the adapter, and only then enable it.

## 26. How to change a job field end to end

If you want to add a field such as a new schedule type, compensation detail, or workplace eligibility attribute, check all of these layers:

1. Provider JSON/RSS mapping in `scrapers/rss_json.py`.
2. Raw record field in `models.py` (`RawJob`).
3. Normalized field in `models.py` (`JobRecord`).
4. Extraction/normalization in `digester.py` or `salary.py`.
5. `JobRecord.to_payload()` output.
6. Python tests and sample fixtures.
7. Zod input schema in `neon-functions/src/schema.ts`.
8. Database column/check/index in `sql/schema.sql` and upgrade migration.
9. Insert/update mapping in `neon-functions/src/ingest.ts`.
10. Digest/snapshot serialization and assistant read queries if the field should survive job cleanup.
11. TypeScript tests/type-check and a real Neon staging ingestion test.

A common integration mistake is adding a property only to the Python dataclass. It may appear in local JSON but be rejected, ignored, or lost at the TypeScript/database boundary if the rest of the chain is not updated.

---

# Part IX — Production readiness and safety

## 27. Important limitations to understand before using it continuously

1. **No frontend:** this repository provides APIs and an optional MCP tool bridge, not a web dashboard.
2. **Single-candidate design:** the candidate profile tables are a singleton profile, not a multi-tenant account system. Do not expose this instance to multiple unrelated users without redesigning authorization and row ownership.
3. **No automatic employer submission:** autofill suggestions require review. The code does not submit applications.
4. **No scheduled reminder delivery:** reminders and interviews are stored, but no independent notification scheduler currently sends due reminders.
5. **No automatic D1/SQLite import:** applying PostgreSQL SQL does not copy old records from Cloudflare or SQLite.
6. **Policy gates are deliberate:** adding an API key does not automatically enable a source that is under policy review or blocked.
7. **Salary comparison does not perform foreign-exchange conversion:** an annualized USD amount is not directly compared as though it were IDR.
8. **AI is optional and fallible:** deterministic matching is available without an AI provider. Resume extraction, generative documents, application Q&A, and AI-assisted matching require an AI provider and must be reviewed.
9. **Provider data is untrusted input:** a scraped description or webpage field is not an instruction to the assistant. Still, review generated content before using it.
10. **Dependency lockfiles need to be generated/committed:** the archive does not contain `uv.lock` or `package-lock.json`.
11. **Run staging tests before production:** the code needs real Neon tests for authentication, transaction rollback, retries, concurrent ingestion, retention, and assistant persistence.
12. **Database driver choice:** this version follows the specified `@neondatabase/serverless` driver. Neon Functions run on a long-running Node.js 24 runtime; benchmark the driver and transaction approach under your workload before assuming it is optimal. Check current Neon guidance before changing the database layer.

## 28. A sensible first-week operating routine

For the first few real runs:

1. Run one local dry run and inspect the digest.
2. Run one local real ingestion and confirm jobs appear in Neon.
3. Create a deterministic server digest with `include_ai: false`.
4. Review source quality and job match breakdowns.
5. Save a few jobs manually and verify they remain in `saved_jobs` even after job cleanup.
6. Record one test application and verify it appears in `applied_jobs` and application history.
7. Verify applied URLs/content hashes are excluded from a later ingestion run.
8. Test one AI feature at a time after deterministic behavior is reliable.
9. Enable GitHub dry-run and inspect the artifact.
10. Enable scheduled GitHub ingestion only after the above steps succeed.

Do not enable all 43 registered sources at once. Five default sources are enough to validate the basic system. Add sources gradually, because when 20 providers fail at the same time, diagnosing which adapter or policy changed becomes unnecessarily difficult.

---

# Quick reference — the commands you will use most

All Python commands below run from the repository root.

| Task | Command |
|---|---|
| Install/resolve dependencies | `uv lock` then `uv sync --dev` |
| Run tests | `uv run pytest` |
| Lint | `uv run ruff check .` |
| Python type-check | `uv run mypy src` |
| List sources | `uv run python -m ooccupy_engine.source_admin list` |
| Validate sources | `uv run python -m ooccupy_engine.source_admin validate` |
| Probe one source | `uv run python -m ooccupy_engine.source_admin probe --only remoteok` |
| Inspect source quality | `uv run python -m ooccupy_engine.source_admin quality` |
| Local dry-run | `uv run python -m ooccupy_engine.pipeline --dry-run --trigger local` |
| Real local ingestion | `uv run python -m ooccupy_engine.pipeline --trigger local` |
| Run without assistant digest | `uv run python -m ooccupy_engine.pipeline --no-assistant --trigger local` |
| Start optional MCP bridge | `uv sync --extra mcp` then `uv run ooccupy-mcp` |

Run these Node/Neon commands from `neon-functions`.

| Task | Command |
|---|---|
| Install Node packages | `npm install` |
| Type-check TypeScript | `npm run typecheck` |
| Start local Neon Function | `neon dev` |
| Deploy | `neon deploy --env .env.local` |
| Inspect deployment | `neon functions get jobingest` |

---

## Official external references

These links are included for the tools around the repository, not as a replacement for the actual source code walkthrough above.

- Neon CLI quickstart: <https://neon.com/docs/cli/quickstart>
- Neon Functions getting started: <https://neon.com/docs/compute/functions/get-started>
- Neon Functions deployment: <https://neon.com/docs/compute/functions/deploy>
- Neon CLI reference: <https://neon.com/docs/cli>
- `uv` installation: <https://docs.astral.sh/uv/getting-started/installation/>

**End of guide.** Start with Section 1 and follow the numbered steps in order. Do not skip the local dry run.
