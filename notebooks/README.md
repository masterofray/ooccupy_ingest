# OOCCupy Agentic vLLM Notebook and Scheduler

This folder contains the current Colab/Kaggle notebook used to host the OOCCupy agentic inference API:

- **Notebook:** [`ooccupy_agentic_vllm.ipynb`](ooccupy_agentic_vllm.ipynb)
- **Scheduler:** [`scheduling/`](scheduling/)

The older `ooccupy_agentic.ipynb` is not the notebook targeted by the current scheduler. Use the vLLM notebook unless you intentionally maintain a separate legacy setup.

## 1. Open the correct notebook

1. Upload or open `notebooks/ooccupy_agentic_vllm.ipynb` in Google Colab or Kaggle. In colab, you can open this [link](https://colab.research.google.com/drive/1zW7zS7xzoArVtoOu9Vcx_g4J4JCJprKn).
2. In Google Colab, choose a runtime with a GPU when one is available. The notebook can auto-detect CPU/GPU, but larger models require more VRAM.
3. Read the introductory Markdown cells and configure the first settings cell before running the notebook from top to bottom.
4. Do not run the older notebook by mistake when your scheduled `COLAB_URL` points to the vLLM notebook.

## 2. Configure notebook secrets

Add secrets using the Colab **Secrets** panel (key icon) and enable notebook access. In Kaggle, use **Add-ons → Secrets**. Never paste secret values into a code cell or commit them.

| Secret | Required? | Purpose |
|---|---|---|
| `OLLAMA_GATEWAY_TOKEN` | Yes | Bearer token protecting the authenticated OOCCupy gateway. The same value is supplied to GitHub Actions as `OLLAMA_API_KEY`. |
| `NGROK_AUTHTOKEN` | Recommended | Primary public tunnel provider. |
| `ZROK2_ENABLE_TOKEN` | Recommended | Secondary public tunnel provider. |
| `GH_VARIABLE_TOKEN` | Optional | Fine-grained GitHub token for updating the repository Actions variable `OLLAMA_BASE_URL`. |
| `AGENTIC_ALERT_EMAIL` | Optional | Email destination for runtime alerts. |
| `SMTP_USER` | Optional | SMTP login username. |
| `SMTP_PASSWORD` or `GMAIL_APP_PASSWORD` | Optional | SMTP app password. |

The tunnel preference is **ngrok → zrok → Cloudflare Quick Tunnel**. In the notebook settings cell, `TUNNEL_ORDER` defaults to `ngrok,zrok,cloudflare`. `NGROK_RESERVED_DOMAIN` and `ZROK_RESERVED_NAME` are optional non-secret settings. A reserved domain/name can provide a more stable URL, subject to the provider account and reservation being active. Cloudflare is only attempted as the third fallback and can be disabled with `ENABLE_CLOUDFLARE_TERTIARY = False`.

## 3. Connect OOCCupy to the notebook

The notebook binds the inference server to loopback and exposes only the authenticated gateway through the selected tunnel. Once the endpoint passes its token and active-model health checks, the notebook prints the public gateway URL.

Configure these GitHub Actions values:

- Repository variable `OLLAMA_BASE_URL`: the printed public gateway URL (no `/api/chat` suffix).
- Repository secret `OLLAMA_API_KEY`: the exact same value as notebook secret `OLLAMA_GATEWAY_TOKEN`.
- Repository variable `OLLAMA_MODEL`: the active model identifier printed by the notebook, if your workflow uses it.

The OOCCupy agentic client appends the native Ollama-compatible `/api/chat` and health paths as appropriate. Do not paste `/api/chat` into `OLLAMA_BASE_URL`.

## 4. Scheduler: the correct notebook target

The scheduler uses `COLAB_NOTEBOOK_FILE` with the default `ooccupy_agentic_vllm.ipynb` in:

- `scheduling/run_colab.py`
- `scheduling/run_colab.sh`
- `scheduling/setup_scheduler.ps1`

**Important:** Google Colab opens a notebook by its Drive notebook ID, not by the local filename. Therefore `COLAB_NOTEBOOK_FILE` is a safety label used in logs and configuration; the actual notebook selected is determined by `COLAB_URL`. Make sure `COLAB_URL` is copied from the `ooccupy_agentic_vllm.ipynb` notebook you uploaded to Drive.

For Windows + WSL scheduling instructions, see [`scheduling/INSTRUCTION.md`](scheduling/INSTRUCTION.md). The runner defaults to the vLLM notebook filename, but it cannot correct a `COLAB_URL` that points to a different notebook.

## 5. Troubleshooting

| Symptom | What to check |
|---|---|
| The wrong notebook opens | Confirm that `COLAB_URL` contains the Drive ID for `ooccupy_agentic_vllm.ipynb`; changing `COLAB_NOTEBOOK_FILE` alone does not change the Drive target. |
| ngrok is skipped | Add `NGROK_AUTHTOKEN` to Colab/Kaggle Secrets and enable notebook access. Check the ngrok account's reserved domain setting if one is configured. |
| zrok is skipped | Add `ZROK2_ENABLE_TOKEN`. If using a reserved name, verify it is available and allowed by the zrok account. |
| Cloudflare is selected | ngrok and zrok were unavailable or failed the authenticated health check. Inspect the tunnel logs earlier in the notebook. |
| Gateway returns HTTP 401 | The client token must match `OLLAMA_GATEWAY_TOKEN` in the notebook and `OLLAMA_API_KEY` in GitHub Actions. |
| Gateway is reachable but model check fails | Confirm the selected model completed its download/startup and that `OLLAMA_MODEL` exactly matches the active model identifier. |
| GitHub Actions uses an old URL | Start the notebook, wait for the tunnel/model checks to pass, then update `OLLAMA_BASE_URL` or enable the optional GitHub variable update. |

## 6. Security and operational notes

- Never expose the inference server directly on `0.0.0.0`; the tunnel must terminate at the authenticated gateway.
- Do not print or commit `OLLAMA_GATEWAY_TOKEN`, ngrok/zrok tokens, GitHub tokens, or SMTP credentials.
- A Colab/Kaggle runtime can disconnect or be reclaimed. The public URL is usable only while its runtime and tunnel are alive.
- Review the notebook's runtime/model controls before choosing a model. Free-tier memory limits vary, and a model that is too large may fail to load or restart the runtime.
- The watchdog provides monitoring, not a guarantee of continuous uptime.
