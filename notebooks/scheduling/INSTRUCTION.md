# Automated Google Colab "Run All" from Windows 10 + WSL Ubuntu 24.04

This bundle lets our Windows 10 PC automatically wake **WSL Ubuntu 24.04**, open our Google Colab notebook with our saved Google login (`~/colab-profile`), and click **Runtime → Run all** every **2 hours** using existing Python 3.13.15 virtual environment.

> **Notebook target:** The scheduler now defaults `COLAB_NOTEBOOK_FILE` to
> `ooccupy_agentic_vllm.ipynb`. Open/upload that exact notebook in Google Colab,
> then copy its Colab URL into `COLAB_URL`. Google Colab URLs identify a Drive
> notebook by ID; the local filename is a safety label/logging setting and cannot
> redirect an existing `COLAB_URL` to a different Drive file. Do not paste the URL
> for `ooccupy_agentic.ipynb` when you intend to schedule the vLLM notebook.


## Files Included

| File | Purpose | 
| ----- | ----- | 
| `run_colab.py` | Main Playwright script (persistent login profile, DOM-ready checks, dialog handling, `Control+F9` + menu fallback, rotating log, error screenshots, clean shutdown). | 
| `run_colab.sh` | Bash wrapper that sets WSLg display variables, activates our exact `.venv`, and launches `run_colab.py`. | 
| `setup_scheduler.ps1` | Windows PowerShell script that wakes WSL and registers (or tests/removes) the 2-hour Windows Task Scheduler job. | 
| `README_colab_playwright.md` | This guide. | 

## Why Windows Task Scheduler Instead of WSL `cron`?

On Windows 10 + WSL2, WSL does not always start automatically after a PC reboot, and `cron` inside WSL stops whenever WSL goes idle. Using **Windows Task Scheduler** to run `wsl.exe` automatically wakes our `Ubuntu-24.04` distro every 2 hours and runs our existing Python 3.13.15 `.venv` reliably.

## Step 1: Copy Files into WSL & Install Playwright

Open **WSL Ubuntu 24.04** and run:

```
# 1. Create a folder for the runner scripts
mkdir -p ~/colab-runner

# 2. Copy run_colab.py and run_colab.sh into ~/colab-runner/
#    (adjust the source path to wherever you unzipped the files)
cp /mnt/c/Users/YOUR_WIN_USER/Downloads/run_colab.py ~/colab-runner/
cp /mnt/c/Users/YOUR_WIN_USER/Downloads/run_colab.sh ~/colab-runner/
chmod +x ~/colab-runner/run_colab.sh

# 3. Activate our existing Python 3.13.15 virtual environment
cd /mnt/d/WORKING/C01_PROJECTS/202604_COOP_RECOMMENDATION/ML_packaging
source .venv/bin/activate
python --version

# 4. Install Playwright & Chromium binary (once)
pip install --upgrade playwright
playwright install chromium
playwright install-deps chromium

```

> **Note:** `playwright install-deps chromium` asks for our `sudo` password once so Linux has all required Chromium libraries.

## Step 2: One-Time Manual Google Login

You only need to sign in once. Cookies are saved permanently in `~/colab-profile`.

```
COLAB_NOTEBOOK_FILE="ooccupy_agentic_vllm.ipynb" \
COLAB_URL="https://colab.research.google.com/drive/YOUR_NOTEBOOK_ID" \
  ~/colab-runner/run_colab.sh --login

```

1. A Chromium window opens via WSLg.

2. Sign in to our Google account (complete 2FA if prompted).

3. Wait until our Colab notebook finishes loading **without asking to log in**.

4. Return to the WSL terminal and press **`ENTER`** to save the session and close Chromium cleanly.

## Step 3: Manual Test Before Scheduling

Run a real test once (with a short 2-minute monitor window):

```
COLAB_NOTEBOOK_FILE="ooccupy_agentic_vllm.ipynb" \
COLAB_URL="https://colab.research.google.com/drive/YOUR_NOTEBOOK_ID" \
COLAB_MAX_MONITOR_SECONDS=120 \
  ~/colab-runner/run_colab.sh

```

Verify the test succeeded:

* **Check logs:**

  ```
  tail -n 30 ~/colab_runner.log
  tail -n 20 ~/colab_runner_wrapper.log
  
  ```

  You should see `Colab editor is ready` and `Triggered 'Run all'`.

* **Check no leftover Chromium processes:**

  ```
  pgrep -a chromium || echo "Clean"
  
  ```

* **Check for error screenshots** (only created if something failed):

  ```
  ls -lh ~/colab_*.png 2>/dev/null || echo "No errors"
  
  ```

## Step 4: Set Up Automatic 2-Hour Scheduling (PowerShell)

Open **PowerShell** on Windows 10 in the folder where `setup_scheduler.ps1` is saved and run:

```
# Register the task to wake WSL and run every 2 hours
powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 `
  -ColabUrl "https://colab.research.google.com/drive/YOUR_NOTEBOOK_ID"

```

Useful management commands:

```
# Test the scheduled task immediately
powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -RunNow

# Check task status in PowerShell
Get-ScheduledTask -TaskName "OOccupy_Colab_Runner" | Get-ScheduledTaskInfo

# Remove the scheduled task completely
powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -Unregister

```

> **Tip:** To verify our exact WSL distro name before running, execute `wsl -l -v` in PowerShell. If it is named `Ubuntu` instead of `Ubuntu-24.04`, add `-Distro "Ubuntu"` to the command above.

## Optional: Using WSL `crontab -e` Instead

If you prefer running strictly inside WSL (keeping WSL awake manually):

```
sudo service cron start
crontab -e

```

Add:

```
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
COLAB_NOTEBOOK_FILE=ooccupy_agentic_vllm.ipynb
COLAB_URL=https://colab.research.google.com/drive/YOUR_NOTEBOOK_ID

# Run every 2 hours on the hour
0 */2 * * * /home/YOUR_WSL_USER/colab-runner/run_colab.sh >> /home/YOUR_WSL_USER/colab_cron.log 2>&1

```

## Pre-Schedule Verification Checklist

Complete these checks before enabling the 2-hour scheduled task:

- [ ] No other Chromium window using `~/colab-profile` is currently open.
- [ ] our `.venv` activates cleanly and shows Python 3.13.15 (`source .venv/bin/activate && python --version`).
- [ ] `run_colab.sh` is executable (`chmod +x ~/colab-runner/run_colab.sh`).
- [ ] One-time manual login (`--login`) completed and the notebook opened without asking to sign in.
- [ ] Manual test run (`COLAB_MAX_MONITOR_SECONDS=120 ~/colab-runner/run_colab.sh`) succeeded.
- [ ] `~/colab_runner.log` shows `Colab editor is ready` and `Triggered 'Run all'`.
- [ ] No leftover Chromium processes remain (`pgrep -a chromium || echo "Clean"`).
- [ ] No unexpected error screenshots exist (`ls -lh ~/colab_*.png`).
- [ ] Windows Task Scheduler test run (`setup_scheduler.ps1 -RunNow`) triggered cleanly and updated `~/colab_runner_wrapper.log`.

## Troubleshooting

| Symptom | Likely Cause | Fix | 
| ----- | ----- | ----- | 
| `Redirected to accounts.google.com` | Google session expired or logged out. | Run `~/colab-runner/run_colab.sh --login` again to refresh cookies. | 
| `Another run_colab.py instance is already running` | Previous scheduled run is still active or stuck. | Wait for it to finish, or check `pgrep -a chromium` and kill leftover processes. | 
| `Failed to wake WSL distro 'Ubuntu-24.04'` | Distro name mismatch on our Windows PC. | Run `wsl -l -v` and pass the exact name with `-Distro "..."`. | 
| `Target page, context or browser has been closed` / no display | Task Scheduler ran when user wasn't logged in, or `COLAB_HEADLESS=false` without WSLg. | Keep **Run only when user is logged on** enabled in Task Scheduler (set automatically by `setup_scheduler.ps1`). | 
| Notebook opens but doesn't run | Unexpected popup or UI change blocked `Control+F9`. | Open the newest `~/colab_error_*.png` or `~/colab_timeout_*.png` screenshot to see what appeared on screen. | 
| `Virtualenv activate script not found` | Path mismatch or `D:` drive not mounted in WSL. | Verify `ls /mnt/d/WORKING/C01_PROJECTS/202604_COOP_RECOMMENDATION/ML_packaging/.venv/bin/activate`. | 

## Best Practices Inside our Colab Notebook

1. **Save outputs/logs to Google Drive** so nothing is lost if Colab disconnects mid-run:

   ```python
   from pathlib import Path
   from google.colab import drive

   drive.mount('/content/drive', force_remount=False)
   OUT_DIR = Path('/content/drive/MyDrive/ooccupy_logs')
   OUT_DIR.mkdir(parents=True, exist_ok=True)
   ```

2. **Avoid interactive prompts**: remove any `input()` calls or manual popups from cells that run unattended.

3. **Keep cells idempotent**: re-running every 2 hours should safely reuse/update the server instead of crashing on duplicate folders or already-bound ports.

4. **Stay respectful of free-tier limits**: Google Colab may occasionally show CAPTCHAs or disconnect idle free sessions; use the rotating log and screenshots to monitor health.