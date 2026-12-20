# OOccupy JobApply — Complete User Guide

JobApply takes the job list produced by your OOccupy scraper (`digest.json`), filters it against your personal profile (`config/candidate_profile.yaml`), checks that your resume link works, drafts tailored cover letters with AI, and creates an organized review folder for you.

> **Submission safety:** the default workflow prepares a review queue. A separate Playwright `fill` command can submit only Greenhouse, Lever, and Ashby forms when all three opt-ins and every deterministic gate pass. CAPTCHA, bot defenses, login walls, sensitive questions, and unknown required fields always stop for human review. The implementation does not solve CAPTCHAs, evade defenses, or interact with non-allowlisted ATSs. ATS automation may violate employer/ATS Terms of Service and can result in rate limits, spam flags, or account restrictions.

---

## 1. Main Components (What Each File Does)

All settings and default values are stored centrally outside this folder:
- `src/ooccupy_engine/configs/configuration.ini` — plain-text defaults (`[jobapply]` and `[ollama_agent]`).
- `src/ooccupy_engine/configs/jobapplyconf.py` — loads `configuration.ini`, `candidate_profile.yaml`, and environment variables.

| File | Plain-English Purpose |
|---|---|
| `__main__.py` | The command-line tool (`python -m ooccupy_engine.jobapply`). Supports `plan`, `agent`, `fill`, `stats`, and `mark`. |
| `client.py` | Loads jobs either from a local `digest.json` file or from your remote Neon Assistant API (`NEON_INGEST_URL`). |
| `matching.py` | Checks if a job title matches your `target_titles`, validates HTTPS URLs, and blocks disallowed domains (like `linkedin.com`). |
| `resume.py` | Sends a quick `HEAD` request to verify your CV link returns a real PDF (not a 404 or login page). |
| `planner.py` | The core filter & sorter. Removes invalid links, blocked domains, duplicates, low scores, non-matching titles, and already-applied jobs. |
| `coverletter.py` | Writes tailored cover letters with configurable failover: **Gemini → OpenRouter → xAI Grok → Ollama**. |
| `submitter.py` | Fail-closed ATS state machine with three opt-ins, caps, kill switch, screenshot, intent ledger, and confirmation evidence. |
| `database.py` | PostgreSQL (Neon) provider telemetry and idempotent application-attempt ledger. |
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
export XAI_API_KEY="<set-in-secret-store>"  # optional Grok fallback
export XAI_MODEL="grok-4.7"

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

### Command 3 — `fill` (Dry-run first; explicit opt-in for real ATS submission)

Install the optional browser dependency group:

```bash
uv sync --extra jobapply --extra browser
uv run playwright install chromium
```

The normal and explicit dry-run path never clicks Submit:

```bash
python -m ooccupy_engine.jobapply fill \
  --profile config/candidate_profile.yaml \
  --kit-file artifacts/jobapply/agent_kits/<selected-kit>.json \
  --max-jobs 1 --dry-run --strict
```

A real one-job submission requires all of the following: `[jobapply.submit] enabled=true`; `JOBAPPLY_ALLOW_SUBMIT=true`; `--submit`; a PostgreSQL DSN in `DATABASE_URL`; the additive ledger migration applied; an allowed ATS host (`greenhouse`, `lever`, or `ashby` by default); `APPLY_READY`, confidence at or above the configured threshold, explicit passing hard constraints, no existing tracker/database attempt, and available configured daily/run capacity. It also requires a verified resume upload, all required fields filled, and no unresolved sensitive or unknown question. `artifacts/jobapply/STOP` or `JOBAPPLY_KILL=true` always prevents clicks.

After you have personally selected one posting and inspected its dry-run screenshot/report, the real command is:

```bash
export JOBAPPLY_ALLOW_SUBMIT=true
python -m ooccupy_engine.jobapply fill \
  --profile config/candidate_profile.yaml \
  --kit-file artifacts/jobapply/agent_kits/<selected-kit>.json \
  --max-jobs 1 --submit --strict
```

Before using it, ensure `sql/migrations/008_application_attempt_ledger.sql` has been applied to Neon. The submitter writes an intent before clicking and records an application as applied only when it sees configured confirmation text or a confirmation URL. A click without evidence becomes `SUBMITTED_UNCONFIRMED`. A failed DB write or uncertain gate stops the run.

**Human review is mandatory** for CAPTCHAs, login walls, bot defenses, work authorization/visa, demographic/EEO, disability, criminal record, consent/attestation/signature, salary, and unknown required questions unless an explicit owner-approved answer exists under the dedicated `preapproved_answers` profile key. The system never guesses an answer from ordinary profile fields.

The ATS allowlist is an explicit owner policy decision, not a claim of permission. Review the employer and platform Terms of Service. Automated applications can cause account bans, account restrictions, spam flags, or legal/contractual issues. Datacenter IPs (GitHub runners, Colab, Kaggle) are more likely to trigger security checks; the correct result is `NEEDS_HUMAN`, not evasion.

### Telegram notifications for human review

The agent sends one batched Telegram message after it has written its per-job kit/brief for each `NEEDS_REVIEW` agent-triage decision (the current agent's human-review equivalent; it does not rename or alter the saved decision). The ATS submitter sends one batched message after the run has recorded its `NEEDS_HUMAN` reports, including CAPTCHA, login wall, bot defense, protected/sensitive question, unknown required field, and fail-closed database/capacity checks. Multiple jobs are grouped into one Telegram message where the configured message limit allows; longer batches are split into Telegram-safe chunks. Notification failure is fail-soft and never changes the queue or submit outcome.

Add these GitHub Actions repository secrets (or equivalent environment variables for local runs):

```bash
export TELEGRAM_BOT_TOKEN="<bot-token>"
export TELEGRAM_CHAT_ID="<chat-or-user-id>"
```

`TELEGRAM_WEBHOOK_SECRET` is not used because this feature deliberately has no inbound webhook/reply endpoint. A Telegram reply cannot mark a job applied, change a tracker status, or trigger a submission. Use the existing authenticated `jobapply mark` command after independently confirming an application.

Configuration lives in `src/ooccupy_engine/configs/configuration.ini`:

```ini
[jobapply.notify.telegram]
enabled = true
parse_mode = none
max_message_chars = 3800
title_max_chars = 180
company_max_chars = 140
reason_max_chars = 500
application_url_max_chars = 900
job_id_max_chars = 180
artifact_path_max_chars = 500
cover_letter_inline_max_chars = 600
cover_letter_preview_chars = 300
http_timeout_sec = 10.0
```

The bot token and chat ID are never stored in INI/YAML or logged; the notifier reads them only from `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. When a cover letter is longer than `cover_letter_inline_max_chars`, Telegram includes the first `cover_letter_preview_chars` characters and the local paths to the full text and job brief. Those paths are available in the uploaded GitHub Actions artifact, not public links. The default `parse_mode = none` avoids interpreting untrusted job titles, questions, URLs, or generated text as markup; `HTML` and `MarkdownV2` are also supported if explicitly configured.

Example notification:

```text
OOccupy NEEDS_HUMAN review queue (1 job(s))

[1] NEEDS_HUMAN
Job: Senior Machine Learning Engineer
Company: Example Robotics
Reason: reCAPTCHA detected
Match score: 94/100
Agent confidence: 0.93
Application URL: https://boards.greenhouse.io/example/jobs/12345
Job ID: job-12345
Cover letter preview:
I am interested in the role because my experience building reliable ML systems...
Full cover letter file: artifacts/jobapply/agent_kits/001-senior-machine-learning-engineer.txt
Full brief: artifacts/jobapply/agent_kits/001-senior-machine-learning-engineer.md
```

### Command 4 — `mark` (Record a Job After You Apply or Skip)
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

### Command 5 — `stats` (Check Your Counts)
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
