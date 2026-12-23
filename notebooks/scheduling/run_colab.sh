#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
VENV_DIR="/mnt/d/WORKING/C01_PROJECTS/202604_COOP_RECOMMENDATION/ML_packaging"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNNER_PY="${RUNNER_PY:-$SCRIPT_DIR/run_colab.py}"
SH_LOG="${COLAB_SH_LOG:-$HOME/colab_runner_wrapper.log}"

# Replace with your actual Google Colab notebook URL (or pass COLAB_URL env var)
export COLAB_NOTEBOOK_FILE="${COLAB_NOTEBOOK_FILE:-ooccupy_agentic_vllm.ipynb}"
export COLAB_URL="${COLAB_URL:-https://colab.research.google.com/drive/REPLACE_WITH_YOUR_NOTEBOOK_ID}"
export COLAB_PROFILE_DIR="${COLAB_PROFILE_DIR:-$HOME/colab-profile}"
export COLAB_LOG_FILE="${COLAB_LOG_FILE:-$HOME/colab_runner.log}"
export COLAB_HEADLESS="${COLAB_HEADLESS:-false}"
export COLAB_MAX_MONITOR_SECONDS="${COLAB_MAX_MONITOR_SECONDS:-600}"

# WSLg display environment (needed when running non-headless Chromium from Task Scheduler/cron)
export DISPLAY="${DISPLAY:-:0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/mnt/wslg/runtime-dir}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/mnt/wslg/runtime-dir/bus}"

mkdir -p "$(dirname "$SH_LOG")"

log_line() {
  printf '%s | [run_colab.sh] %s\n' "$(date -Iseconds)" "$*" | tee -a "$SH_LOG"
}

log_line "Starting wrapper (args: ${*:-<none>})"

if [[ ! -d "$VENV_DIR" ]]; then
  log_line "ERROR: Project/venv directory not found: $VENV_DIR"
  exit 1
fi

if [[ ! -f "$VENV_DIR/.venv/bin/activate" ]]; then
  log_line "ERROR: Virtualenv activate script not found: $VENV_DIR/.venv/bin/activate"
  exit 1
fi

if [[ ! -f "$RUNNER_PY" ]]; then
  log_line "ERROR: run_colab.py not found at: $RUNNER_PY"
  exit 1
fi

cd "$VENV_DIR"
# shellcheck disable=SC1091
source .venv/bin/activate

log_line "Activated Python: $(python --version) ($(command -v python))"

set +e
python "$RUNNER_PY" "$@"
RC=$?
set -e

log_line "Finished run_colab.py with exit code: $RC"
exit "$RC"
