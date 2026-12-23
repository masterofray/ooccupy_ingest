# OOccupy Agentic AI — Complete User Guide

The `agentic/` package adds a multi-step AI evaluator and application-kit builder on top of `jobapply`. It prefers the configured Ollama server on Google Colab/Kaggle when healthy, and falls back to the configured Gemini → OpenRouter → xAI provider chain when the tunneled endpoint is unavailable, unauthorized, or missing its configured model. It includes optional LangGraph orchestration and email alerts.

---

## 1. Main Components (What Each File Does)

All settings live centrally in `src/ooccupy_engine/configs/configuration.ini` under `[ollama_agent]` and are loaded by `src/ooccupy_engine/configs/jobapplyconf.py`.

| File | Plain-English Purpose |
|---|---|
| `ollama_client.py` | Connects to Ollama asynchronously using `asyncio` + `httpx`. Waits for your Colab/Kaggle tunnel to come online, retries temporary errors, switches to backup URLs (`Colab → Kaggle`), and switches to smaller backup models if the main model is missing. |
| `agent.py` | Runs the 4-step workflow per job (`check_blockers` → `evaluate_fit` → `draft_cover_letter` → `build_application_kit`) and writes `agent_decisions.{json,md}` plus `agent_kits/`. |
| `notifier.py` | Sends fail-soft email alerts to `aryanto.dandan@gmail.com` via Gmail SMTP whenever Ollama times out, fails mid-run, or needs attention. |
| `langgraph_workflow.py` | Optional **LangGraph** state graph that adds a **self-critique loop** for cover letters (`draft_cover` → `quality_check` → revise up to 2 times if the draft fails quality checks). Works even if `langgraph` is not installed. |

---

## 2. How the 4-Step Agent Works

For each job in `digest.json` (up to `max_jobs_per_run`), the agent performs these steps:

1. **Blocker Check (`check_blockers`) — fast Python rules, no AI call**
   - Rejects invalid URLs, blocked domains (`linkedin.com`), jobs already in `application_tracker.json`, titles in `excluded_titles` (like Sales or Help Desk), and strict location mismatches (e.g., `"US only"` when your profile is `remote_only` from Indonesia).
2. **Fit Evaluation (`evaluate_fit`) — configured provider JSON scoring**
   - Sends your summarized `candidate_profile.yaml` and the job posting to the active configured LLM provider. The posting is untrusted data and cannot choose tools, browser actions, or URLs.
   - Gets back structured JSON: `fit_score` (0–100), `confidence` (0.0–1.0), `should_apply`, `location_ok`, `visa_ok`, `strengths`, `gaps`, `short_pitch`, and `reasoning`.
   - Labels the job as **`APPLY_READY`**, **`NEEDS_REVIEW`**, or **`SKIP`**.
3. **Cover Letter Drafting (`draft_cover_letter`)**
   - Runs **only** for `APPLY_READY` jobs so you don't waste time or compute on weak matches.
   - When using `langgraph_workflow.py`, the draft is automatically checked by `quality_check` and revised up to 2 times if it is too short, uses markdown, or forgets `"Dear Hiring Manager,"`.
4. **Application Kit Builder (`build_application_kit`)**
   - Creates a ready-to-copy kit with your pre-filled form details (name, email, phone, location, LinkedIn, GitHub, portfolio, CV URL, salary expectation, notice period, tailored `"Why this role?"` pitch) and the final cover letter.

---

## 3. How to Run It

### Option A — Via JobApply CLI (Recommended)
```bash
export JOBAPPLY_CV_URL="https://arydatalabs.pages.dev/files/aryanto-cv.pdf"
export JOBAPPLY_PROFILE="config/candidate_profile.yaml"
export OLLAMA_BASE_URL="https://your-colab-tunnel.trycloudflare.com"
export OLLAMA_MODEL="qwen2.5:7b-instruct"
# Optional cloud failover when the Ollama endpoint/model is unhealthy
export GEMINI_API_KEY="<set-in-secret-store>"
export OPENROUTER_API_KEY="<set-in-secret-store>"
export XAI_API_KEY="<set-in-secret-store>"
export AI_PROVIDER_ORDER="gemini,openrouter,xai,ollama"

# Optional backup tunnel (used automatically if primary Colab link dies)
export OLLAMA_FALLBACK_URLS="https://your-kaggle-tunnel.trycloudflare.com"

# Optional email alerts
export GMAIL_APP_PASSWORD="your-16-char-app-password"

python -m ooccupy_engine.jobapply agent \
  --profile config/candidate_profile.yaml \
  --digest-file artifacts/digest.json \
  --min-score 60 \
  --limit 15
```

### Option B — Run the Optional LangGraph Self-Critique Workflow in Python
Install LangGraph only if you want native `StateGraph` features (such as Postgres checkpointing):
```bash
pip install langgraph
```
Then call `run_langgraph_or_fallback(...)` from `ooccupy_engine.agentic`. If `langgraph` is **not** installed, it automatically runs the exact same self-critique loop using pure Python.

---

The agent only writes review kits; it never controls the browser. The separate `jobapply fill` submitter has three opt-ins and ATS allowlist gates. CAPTCHAs, login walls, bot defenses, protected/sensitive prompts, and unknown required questions are `NEEDS_HUMAN`; there is no solver, stealth, or bypass.

## 4. Output Files

Created inside `artifacts/jobapply/`:
- `agent_decisions.json` — full structured log of every decision, score, confidence, model used, and reasoning.
- `agent_decisions.md` — clean Markdown table sorted for quick scanning.
- `agent_kits/001-<job-title>.json` — structured form answers + cover letter (ready for tools or scripts).
- `agent_kits/001-<job-title>.md` — copy-paste friendly application sheet for human submission.

---

## 5. How Failover Works

1. **Startup Polling (`wait_for_ready`)**: If GitHub Actions starts before your Colab/Kaggle notebook finishes opening its tunnel, `OllamaClient` retries every `10s` for up to `180s` (`configuration.ini`).
2. **Endpoint Failover**: If `OLLAMA_BASE_URL` fails (`ConnectError`, timeout, `401/403`), the client automatically switches to the next URL in `OLLAMA_FALLBACK_URLS` (e.g., Kaggle).
3. **Model Failover**: If a model returns `HTTP 404` (not pulled yet), it automatically tries `qwen2.5:3b-instruct`, then `llama3.2:3b`.
4. **Transient Retry**: Errors like `429`, `502`, `503`, `504`, or read timeouts are retried with exponential backoff (`2s → 4s → 8s`).
5. **Graceful Degradation**: If *every* endpoint fails during a job, that job is marked `NEEDS_REVIEW` (never crashes the whole run), and an email alert is sent if `GMAIL_APP_PASSWORD` is configured.

---

## 6. Troubleshooting

| Problem | Likely Cause | Fix |
|---|---|---|
| `ollama_unreachable` or configured model missing | Colab/Kaggle notebook closed, tunnel expired, token rejected, or requested model not installed. | Refresh the tunnel URL and the `OLLAMA_API_KEY` secret. The agent falls back to configured cloud providers if available. |
| `Email alert skipped (SMTP_PASSWORD / GMAIL_APP_PASSWORD not set)` | No email password secret is set. | Add a 16-character Gmail App Password as `GMAIL_APP_PASSWORD` in GitHub/Colab/Kaggle Secrets. |
| Slow responses or `ReadTimeout` on CPU mode | Free CPU takes 15–40s per job with a 3B model. | Increase `timeout_sec = 240.0` in `configuration.ini` (`[ollama_agent]`) and keep `--limit` around `10–15`. |
| Too many jobs marked `NEEDS_REVIEW` instead of `APPLY_READY` | Small model gave low confidence (< `0.60`) or returned messy JSON. | Switch to `qwen2.5:7b-instruct` (GPU mode) or lower `OLLAMA_MIN_CONFIDENCE` slightly (e.g., `0.50`). |
| `ImportError` mentioning circular imports | Mixing old `jobapply/agent.py` with new `agentic/`. | Ensure you replaced all files in both `jobapply/` and `agentic/` from the latest zip. |

---

## 7. Frequently Asked Questions (FAQ)

**Q: Does this package require LangGraph or CrewAI to run?**  
No. By default it uses pure Python (`asyncio` + `httpx`), which is fast and lightweight on GitHub Actions. `langgraph_workflow.py` is strictly optional.

**Q: Can I disable email alerts?**  
Yes. Simply leave `GMAIL_APP_PASSWORD` / `SMTP_PASSWORD` unset—the notifier logs a warning and skips sending.

**Q: Does `agentic` work with both GPU and CPU Ollama servers?**  
Yes. It communicates solely via HTTP (`/api/tags` and `/api/chat`), so it does not care whether your notebook runs on a T4 GPU or CPU.

## Notebook gateway API compatibility

The Colab/Kaggle notebook publishes the **gateway root URL** as `OLLAMA_BASE_URL`.
Do not append `/api/chat`, `/api/tags`, or `/v1` to that environment value:
`OllamaClient` appends the native Ollama routes itself and authenticates with
`Authorization: Bearer $OLLAMA_API_KEY`. The application continues to use the
native `POST /api/chat` endpoint, preserving Ollama's native `options`, `top_k`,
`num_predict`, repeat-penalty and JSON-format behavior. The URL/path contract has
not changed.

Each agentic chat call now sends an `X-OOccupy-Task` HTTP header. The notebook
gateway consumes this header and removes its internal task metadata before
forwarding the request to Ollama, then selects the matching system guidance and
sampler preset. Raw Ollama endpoints safely ignore the custom header. Supported values
are `fit_assessment`, `cover_letter`, `screening_qa`, `custom_qa`, and
`quality_review` (alongside notebook-only `job_extraction` and `job_summary`).

Frequency and presence penalties are exposed by the notebook's optional
OpenAI-compatible `POST /v1/chat/completions` route. The production `OllamaClient`
does **not** switch to that route: those penalties are not silently emulated on
the native `/api/chat` path. Existing per-call temperature and token settings
remain authoritative; the gateway fills only missing native sampler options
from the selected task preset.
