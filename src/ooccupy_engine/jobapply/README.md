# OOccupy JobApply — Complete User Guide

JobApply takes the job list produced by your OOccupy scraper (`digest.json`), filters it against your personal profile (`config/candidate_profile.yaml`), checks that your resume link works, drafts tailored cover letters with AI, and creates an organized review folder for you.

> **Important:** JobApply **never clicks "Submit" automatically** on job boards (such as Greenhouse, Lever, Workday, or LinkedIn). Most job boards forbid automated submission and can ban your account. Instead, JobApply prepares everything so you can review and apply in seconds, then mark the job as done.

---

## 1. Main Components (What Each File Does)

All settings and default values are stored centrally outside this folder:
- `src/ooccupy_engine/configs/configuration.ini` — plain-text defaults (`[jobapply]` and `[ollama_agent]`).
- `src/ooccupy_engine/configs/jobapplyconf.py` — loads `configuration.ini`, `candidate_profile.yaml`, and environment variables.

| File | Plain-English Purpose |
|---|---|
| `__main__.py` | The command-line tool (`python -m ooccupy_engine.jobapply`). Supports 4 commands: `plan`, `agent`, `stats`, and `mark`. |
| `client.py` | Loads jobs either from a local `digest.json` file or from your remote Neon Assistant API (`NEON_INGEST_URL`). |
| `matching.py` | Checks if a job title matches your `target_titles`, validates HTTPS URLs, and blocks disallowed domains (like `linkedin.com`). |
| `resume.py` | Sends a quick `HEAD` request to verify your CV link returns a real PDF (not a 404 or login page). |
| `planner.py` | The core filter & sorter. Removes invalid links, blocked domains, duplicates, low scores, non-matching titles, and already-applied jobs. |
| `coverletter.py` | Writes tailored cover letters with automatic failover: **OpenRouter → Gemini → Ollama (Colab/Kaggle)**. |
| `database.py` | Optional PostgreSQL (Neon) storage for caching cover letters, tracking AI errors, and logging submitted applications. |
| `tracking.py` | Reads and saves `application_tracker.json` so you never get the same job twice across runs. |
| `writer.py` | Creates your output files: `application_review_queue.csv`, `application_review_queue.md`, and per-job briefs inside `briefs/`. |
| `service.py` | Optional FastAPI web server (`/healthz`, `/stats`, `/plan`, `/mark`) if you want to trigger JobApply over HTTP. |
| `agent.py` | Compatibility shortcut that forwards imports to the separate `ooccupy_engine.agentic` folder. |

---

## 2. How to Run JobApply

### Required Environment Variables
```bash
# Required for every run
export JOBAPPLY_CV_URL="https://arydatalabs.pages.dev/files/aryanto-cv.pdf"
export JOBAPPLY_PROFILE="config/candidate_profile.yaml"

# Strongly recommended (PostgreSQL connection string — NOT the https:// function URL)
export DATABASE_URL="postgresql://user:password@host/dbname"

# At least one AI option if you want cover letters
export OPENROUTER_API_KEY="sk-or-..."
export GEMINI_API_KEY="AIza..."
export GEMINI_MODEL="gemini-3.5-flash-lite"

# Optional logging control (DEBUG shows every detailed step)
export LOG_LEVEL="INFO"
```

### Command 1 — `plan` (Standard Preparation)
Use this for your daily batch run using `digest.json`.
```bash
python -m ooccupy_engine.jobapply plan \
  --profile config/candidate_profile.yaml \
  --digest-file artifacts/digest.json \
  --min-score 30 \
  --limit 30
```
Useful flags:
- `--no-covers` — skip AI cover letters (fast, zero API calls).
- `--no-db` — run purely from local files without connecting to PostgreSQL.
- `--output PATH` — save results to a custom folder (default: `artifacts/jobapply/`).

### Command 2 — `agent` (Run the Ollama Agentic AI)
Evaluates jobs step-by-step using your free Google Colab or Kaggle Ollama notebook.
```bash
export OLLAMA_BASE_URL="https://your-tunnel.trycloudflare.com"
python -m ooccupy_engine.jobapply agent \
  --profile config/candidate_profile.yaml \
  --digest-file artifacts/digest.json \
  --min-score 60 \
  --limit 15
```

### Command 3 — `mark` (Record a Job After You Apply or Skip)
```bash
# After submitting an application manually
python -m ooccupy_engine.jobapply mark \
  --job-id "<JOB_ID>" \
  --status applied \
  --job-url "https://company.com/jobs/123" \
  --title "Senior AI Engineer" \
  --company "Acme AI"

# Skip a job so it never shows up again
python -m ooccupy_engine.jobapply mark --job-id "<JOB_ID>" --status skipped

# Undo (forget) a job so it can appear again
python -m ooccupy_engine.jobapply mark --job-id "<JOB_ID>" --status forget
```
Supported statuses: `applied`, `skipped`, `interview`, `offer`, `rejected`, `forget`.

### Command 4 — `stats` (Check Your Counts)
```bash
python -m ooccupy_engine.jobapply stats
```

---

## 3. Understanding Output Files

After running `plan`, look inside `artifacts/jobapply/`:
- `application_review_queue.csv` — spreadsheet of all matched jobs, scores, links, and cover letter status.
- `application_review_queue.md` — easy-to-read summary report with links and exclusion counts.
- `application_tracker.json` — local memory of jobs marked `applied` or `skipped`.
- `briefs/001-<job-title>.md` — detailed card for each job with links, strengths, gaps, and checklist.
- `briefs/001-<job-title>.txt` — plain-text tailored cover letter (only created if AI generation succeeded).

---

## 4. Troubleshooting (Common Problems & Fixes)

| What You See | Why It Happened | How to Fix It |
|---|---|---|
| `invalid DSN: scheme is expected to be either "postgresql" or "postgres", got 'https'` | `DATABASE_URL` was accidentally set to `NEON_INGEST_URL` (an HTTPS web address) instead of your Postgres URI. | Set `DATABASE_URL` in GitHub Secrets to your real `postgresql://...` string. |
| `404 NOT_FOUND: models/gemini-2.5-flash is no longer available` | Your GitHub Variable `GEMINI_MODEL` is overriding the default with an older retired model. | Set `GEMINI_MODEL` to `gemini-3.5-flash-lite` (or delete the variable to use `configuration.ini`). |
| `openrouter: bad_request (HTTP 404)` | The configured `OPENROUTER_MODEL` name is invalid or unavailable. | Update `OPENROUTER_MODEL` in GitHub Variables to an active OpenRouter model ID. |
| `target_titles: []` or random jobs like Sales/Accounting appear | Your `candidate_profile.yaml` was not loaded (wrong path or missing `--profile`). | Always pass `--profile config/candidate_profile.yaml` and verify `JOBAPPLY_PROFILE` points to an existing file. |
| `match_score: 0` on every job in `digest.json` | The upstream scraper ran without loading your candidate profile (`profile_available: false`). | Check the scraper step so it reads `config/candidate_profile.yaml`, or use `jobapply agent` to re-score jobs with Ollama. |
| No `DEBUG` logs appear even with `LOG_LEVEL=DEBUG` | Using an older version of `configs/__init__.py` that ignored the environment variable. | Replace `configs/` with the refactored files from this package. |
| `A valid HTTPS resume URL is required` | `JOBAPPLY_CV_URL` is empty or starts with `http://`. | Set `JOBAPPLY_CV_URL` to a public `https://...pdf` URL. |
| `applications_submitted: 0` | Normal behavior — JobApply only prepares packets and never auto-submits. | Open the links in `application_review_queue.md`, submit manually, then run `mark --status applied`. |

---

## 5. Frequently Asked Questions (FAQ)

**Q: Where do I edit defaults like `default_min_score`, `default_limit`, or `blocked_domains`?**  
Edit `src/ooccupy_engine/configs/configuration.ini` under `[jobapply]`. You can also override most values temporarily with CLI flags or GitHub Variables.

**Q: Can I run JobApply without any paid API keys?**  
Yes. Either run with `--no-covers` (skips cover letters) or connect your free Google Colab / Kaggle Ollama server via `OLLAMA_BASE_URL`.

**Q: Why did `plan` show fewer jobs after my fix (for example, 6 instead of 30)?**  
That means the filter is now working properly. Previously, when `target_titles` was empty, all 218 scraped jobs passed through—including unrelated roles like Sales and Clinical Budget Planning. Now only jobs matching your `candidate_profile.yaml` appear.

**Q: What happens if my database goes down during a run?**  
JobApply fails soft: it logs a warning, skips DB caching, and still writes your CSV, Markdown briefs, and cover letters to `artifacts/jobapply/`.

**Q: How do I stop a job from appearing again in tomorrow's run?**  
Run `python -m ooccupy_engine.jobapply mark --job-id <ID> --status skipped` (or `applied`).
