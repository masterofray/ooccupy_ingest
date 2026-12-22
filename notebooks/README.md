# Colab & Kaggle Ollama Notebook — Step-by-Step Guide

This folder contains `ooccupy_ollama_agent_colab_kaggle.ipynb`, a ready-to-run notebook that turns a **free Google Colab or Kaggle session** into a private Ollama AI server for your OOccupy Agentic pipeline—complete with hardware auto-detection, memory protection (to prevent sudden kernel restarts), tunnel failover, file logging, and email alerts.

---

## 1. Quick Start (Step-by-Step)

### Step 1: Open the Notebook
- **Google Colab**: Go to [colab.research.google.com](https://colab.research.google.com) → **Upload** → choose `ooccupy_ollama_agent_colab_kaggle.ipynb`.
  - *(Optional for GPU)*: Click **Runtime → Change runtime type → T4 GPU**.
  - *(For longer uptime on free quota)*: Leave it on **CPU**.
- **Kaggle**: Go to [kaggle.com/code](https://www.kaggle.com/code) → **New Notebook → File → Import Notebook** → upload the `.ipynb` file.
  - Enable **Internet: On** in the right-hand Settings panel (required to download Ollama, models, and open the tunnel).

### Step 2: Set Your Secrets (Optional but Recommended)
Add these secrets so email alerts to `aryanto.dandan@gmail.com` and ngrok failover work:
- **Colab**: Click the **Key icon (Secrets)** on the left sidebar and enable notebook access.
- **Kaggle**: Click **Add-ons → Secrets** in the top menu.

| Secret Name | Required? | Purpose |
|---|---|---|
| `GMAIL_APP_PASSWORD` | Recommended | 16-character Gmail App Password for error and quota alert emails (do **not** use your normal Gmail login password). |
| `AGENTIC_ALERT_EMAIL` | Optional | Recipient email (defaults to `aryanto.dandan@gmail.com`). |
| `NGROK_AUTHTOKEN` | Optional | Backup tunnel token if Cloudflare Quick Tunnel fails to start. |

### Step 3: Configure Cell 1 (Top Control Panel)
Before running the rest of the notebook, adjust the dropdowns in **Cell 1**:
- **`RUN_MODE`**:
  - `auto` *(recommended)* — uses GPU if available, otherwise switches to CPU automatically.
  - `gpu` — forces GPU mode (falls back to CPU with a warning if no GPU is found).
  - `cpu` — forces CPU mode (`OLLAMA_NUM_GPU=0`) to save free GPU quota.
- **`MODEL_CHOICE`**:
  - `auto` *(recommended)* — automatically selects a safe model size for your RAM/VRAM:
    - GPU ≥ 10 GB VRAM → `qwen2.5:7b-instruct`
    - GPU < 10 GB VRAM → `qwen2.5:3b-instruct`
    - CPU ≥ 10 GB RAM → `qwen2.5:3b-instruct`
    - CPU < 10 GB RAM → `qwen2.5:1.5b-instruct`
  - Or pick a specific model (`qwen2.5:7b-instruct`, `qwen2.5:3b-instruct`, `qwen2.5:1.5b-instruct`, `llama3.2:3b`, `llama3.2:1b`, `mistral:7b-instruct`).
- **`CUSTOM_MODEL`**: Leave empty unless you want to pull another Ollama model tag manually.
- **Memory Guardrails** (defaults are tuned for free-tier safety):
  - `NUM_CTX_GPU = 4096`, `NUM_CTX_CPU = 2048`
  - `NUM_PARALLEL = 1`, `MAX_LOADED_MODELS = 1`
  - `KEEP_ALIVE = '10m'` (unloads idle model automatically)
  - `VRAM_WARN_PCT = 88`, `RAM_WARN_PCT = 82`, `DISK_WARN_PCT = 85`

### Step 4: Run Cells 1 → 6 in Order
- **Cell 2** initializes logging (`logs/colab_agent.log`), detects GPU/RAM/Disk, and chooses your effective mode and model.
- **Cell 3** installs Ollama and `cloudflared`.
- **Cell 4** starts Ollama with strict memory limits and pulls your model (with automatic fallback to smaller models if pull fails).
- **Cell 5** opens a free **Cloudflare Quick Tunnel** (or fails over to `ngrok`) and prints your public URL:
  ```text
  Public URL: https://random-words.trycloudflare.com
  ```
- **Cell 6** starts the background **Watchdog**: checks Ollama every 60 seconds, restarts it if it crashes, unloads the model if RAM spikes above `82%`, and sends alert emails.

### Step 5: Connect to GitHub Actions
1. Copy the printed `https://*.trycloudflare.com` URL.
2. In your GitHub repo, go to **Settings → Secrets and variables → Actions → Variables**.
3. Set **`OLLAMA_BASE_URL`** to that URL (and optionally **`OLLAMA_MODEL`** to the printed `Active Model`).
4. Trigger your `ingest.yml` workflow.

> **Tip:** Free Colab/Kaggle tunnel URLs change whenever the notebook restarts. If you start a fresh session, update `OLLAMA_BASE_URL` in GitHub Variables (or keep the session open and let the email alert remind you of the latest URL).

### Optional: Run `jobapply agent` Directly Inside the Notebook
Uncomment **Cell 7** if you want to process `digest.json` directly on the Colab/Kaggle machine (faster, zero tunnel latency, and avoids GitHub Actions timeout limits).

---

## 2. How Anti-Crash / Memory Protection Works

To prevent the common **"Your session crashed after using all available RAM"** restart:
- Only **1 model** is ever allowed in memory (`OLLAMA_MAX_LOADED_MODELS=1`).
- Only **1 request** is processed at a time (`OLLAMA_NUM_PARALLEL=1`).
- Context length is capped (`4096` on GPU, `2048` on CPU).
- Before pulling any model, Cell 4 checks that at least **2.0 GB** of free disk space remains.
- Every 60 seconds, Cell 6 checks RAM usage. If RAM reaches `RAM_WARN_PCT` (`82%`), it immediately sends `keep_alive=0` to unload the model, runs Python garbage collection (`gc.collect()`), logs a warning, and emails you.

---

## 3. Secure tunnel endpoint

Ollama binds only to `127.0.0.1:11434`. The notebook starts `notebooks/scheduling/ollama_gateway.py` on `11435` with a random/owner-supplied `OLLAMA_GATEWAY_TOKEN` (minimum 24 characters); Cloudflare/ngrok tunnels point to the gateway, not directly to Ollama. The gateway requires `Authorization: Bearer <token>` for every allowed request and rejects unauthenticated traffic with HTTP 401. It proxies only required read/chat API paths and does not log the token or prompt body.

Store the same token as the GitHub Actions secret `OLLAMA_API_KEY`, and store the printed public endpoint as the repository variable `OLLAMA_BASE_URL`. The optional `GH_VARIABLE_TOKEN` must be a fine-grained token with Actions Variables write permission; it can update only the repository URL variable from the notebook. The token value is never printed. Alternatively, update the variable manually. Never put the gateway token in a repository variable or notebook output.

The notebook verifies that the tunnel accepts the bearer token and that `ACTIVE_MODEL` is installed before publishing the URL. CI repeats endpoint, token, and model checks; if Ollama is unavailable, invalid, or missing the model, the agent falls back to configured cloud LLM providers.

## 4. Troubleshooting (When Something Goes Wrong)

| Problem | Cause | What to Do |
|---|---|---|
| **Colab/Kaggle kernel restarts anyway** | Model is still too large for your free tier RAM, or browser tab ran multiple notebooks. | In Cell 1, set `MODEL_CHOICE = 'qwen2.5:1.5b-instruct'` (or `llama3.2:1b`), lower `NUM_CTX_CPU = 1024`, close other Colab tabs, and re-run. |
| **No `trycloudflare.com` URL appears** | Temporary Cloudflare outage or blocked outbound tunnel. | Add `NGROK_AUTHTOKEN` to Secrets so Cell 5 fails over to `ngrok`, or re-run Cell 5 once. |
| **Download / `ollama pull` fails** | Disk full, network blip, or typo in `CUSTOM_MODEL`. | Let the notebook fall back to `qwen2.5:3b-instruct` / `1.5b`, or check **Cell 2** output for `DiskFree`. |
| **GitHub Actions says `ollama_unreachable`** | Notebook disconnected, idle-timed out, or `OLLAMA_BASE_URL` is outdated. | Keep the notebook tab open, verify Cell 6 logs show `Health`, and update `OLLAMA_BASE_URL` in GitHub Variables with the newest URL. |
| **Email alerts are not arriving** | Using regular Gmail password, 2FA off, or secret name mismatch. | Generate a 16-char **Gmail App Password** (Google Account → Security → App passwords) and save it as `GMAIL_APP_PASSWORD` with **Notebook access toggled ON**. |
| **CPU inference feels too slow** | Free CPUs take ~15–40s per response on 3B models. | Switch `MODEL_CHOICE` to `qwen2.5:1.5b-instruct`, use T4 GPU when quota allows, or set `JOBAPPLY_LIMIT=10` in GitHub Variables. |
| **Need to inspect detailed history** | Console output only shows `INFO` and above. | Open the file explorer in Colab/Kaggle and download `logs/colab_agent.log` (contains full `DEBUG` logs, rotated at 5 MB). |

---

## 5. Frequently Asked Questions (FAQ)

**Q: Can I run Colab and Kaggle at the same time as primary + backup?**  
Yes! Run Colab as `OLLAMA_BASE_URL` and Kaggle as `OLLAMA_FALLBACK_URLS` in GitHub Variables. Your `OllamaClient` will automatically switch to Kaggle if Colab disconnects.

**Q: Why is `kaggle` unable to install Ollama or download models?**  
Check the right-hand **Settings** panel in Kaggle and make sure **Internet** is turned **On** (requires a verified Kaggle account).

**Q: Does this notebook save my secrets or logs to GitHub?**  
No. Secrets are read strictly in memory from Colab/Kaggle Secrets, and logs stay locally in `logs/colab_agent.log`.

**Q: How long can a free session stay alive?**  
Colab and Kaggle enforce idle and max-runtime limits (typically up to ~12 hours max depending on tier/load). Cell 6 sends you a warning email after `MAX_SESSION_WARN_HOURS` (default `10.0` hours) so you know when to restart.

## **OOCCupy Agentic Notebook**

### **1. New tunnel priority**

#### **01 ngrok**
Primary provider · NGROK_AUTHTOKEN
Supports reserved domains for persistent URLs.&#x20;
[image](https://www.google.com/s2/favicons?domain=https://ngrok.com\&sz=32)
ngrok documentation+1
Primary

#### **02 zrok v2**
Secondary provider · ZROK2_ENABLE_TOKEN
Supports persistent named public shares.&#x20;
[image](https://www.google.com/s2/favicons?domain=https://netfoundry.io\&sz=32)
NetFoundry Documentation+1
Secondary

#### **03 Cloudflare Quick Tunnel**
Fallback · No account token required
Temporary hostname, used only when the first two providers fail.&#x20;
[image](https://www.google.com/s2/favicons?domain=https://developers.cloudflare.com\&sz=32)
Cloudflare Docs
Fallback

### **2. Colab Secrets you need to configure**
I've put the exact variable names and instructions inside the notebook.
| Secret name            | Purpose                                 |
| ---------------------- | --------------------------------------- |
| `NGROK_AUTHTOKEN`      | ngrok authentication                    |
| `ZROK2_ENABLE_TOKEN`   | zrok v2 environment authentication      |
| `OLLAMA_GATEWAY_TOKEN` | Protects the API gateway                |
| `GH_VARIABLE_TOKEN`    | Optional GitHub Actions variable update |
You do not need to add these values to Python code. The notebook retrieves them through Colab Secrets or Kaggle Secrets.
There are also two optional settings in the notebook, which are **not secrets**:
```
NGROK_RESERVED_DOMAIN = ""ZROK_RESERVED_NAME = ""
```
These let you configure persistent addresses.
One important distinction: ordinary ngrok and ephemeral zrok URLs can still change when a session is recreated. To retain the same URL, configure a reserved ngrok domain or zrok name.

### **3. More beginner-friendly Markdown**
I added detailed explanations covering:
- How to obtain and configure both tunnel credentials.
- How to enable notebook access to Colab Secrets.
- How tunnel selection and failover work.
- How to configure persistent addresses.
- How to copy the correct API address into OOCCupy.
- How authentication works.
- Common errors and troubleshooting.
- How to stop the notebook service safely.
- How to update the GitHub Actions variable.

The important API contract remains unchanged:
```
OLLAMA_BASE_URL=https://your-current-public-url
OLLAMA_API_KEY=your-gateway-token
OLLAMA_MODEL=qwen3:8b
```
Your Python client still uses `/api/chat`. No changes to `src/ooccupy_engine/agentic` are necessary.

### **4. Cofiguration**
Configure both `NGROK_AUTHTOKEN` and `ZROK2_ENABLE_TOKEN` in Colab Secrets, then reserve a zrok name or ngrok domain. That gives OOCCupy a much more predictable endpoint than relying on temporary tunnel URLs.
