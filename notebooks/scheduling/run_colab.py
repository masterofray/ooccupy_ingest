#!/usr/bin/env python3
"""Automated Google Colab "Run All" runner using Playwright + persistent profile.

Features:
- Uses a persistent Chromium profile at ~/colab-profile (login once manually).
- Single-instance file lock (~/colab_runner.lock) so scheduled runs never collide.
- Waits for stable Colab editor DOM elements (not blind sleep).
- Safely dismisses/accepts common dialogs ("Run anyway", "Reconnect", etc.).
- Triggers Run All via Control+F9, falling back to menu Runtime -> Run all.
- Rotating log file at ~/colab_runner.log with timestamps.
- Automatic error screenshots saved to ~/colab_error_<timestamp>.png.
- Guaranteed cleanup in finally block to avoid zombie Chromium processes.

Usage:
  1. Manual login (once):
       python3 run_colab.py --login
  2. Automated run:
       COLAB_URL="https://colab.research.google.com/drive/YOUR_ID" python3 run_colab.py
"""

from __future__ import annotations

import argparse
import fcntl
import logging
import os
import sys
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from playwright.sync_api import (
    BrowserContext,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

# ---------------------------------------------------------------------------
# Configuration (override via environment variables if needed)
# ---------------------------------------------------------------------------
COLAB_NOTEBOOK_FILE = os.getenv("COLAB_NOTEBOOK_FILE", "ooccupy_agentic_vllm.ipynb").strip()
COLAB_URL = os.getenv(
    "COLAB_URL",
    "https://colab.research.google.com/drive/REPLACE_WITH_YOUR_NOTEBOOK_ID",
).strip()

PROFILE_DIR = Path(os.getenv("COLAB_PROFILE_DIR", "~/colab-profile")).expanduser()
LOG_FILE = Path(os.getenv("COLAB_LOG_FILE", "~/colab_runner.log")).expanduser()
LOCK_FILE = Path(os.getenv("COLAB_LOCK_FILE", "~/colab_runner.lock")).expanduser()
SCREENSHOT_DIR = Path(os.getenv("COLAB_SCREENSHOT_DIR", "~")).expanduser()

# False is more reliable on WSLg (reduces login drops & bot-detection prompts).
# Set COLAB_HEADLESS=true only if you have no display server available.
HEADLESS = os.getenv("COLAB_HEADLESS", "false").strip().lower() in {"1", "true", "yes"}

PAGE_LOAD_TIMEOUT_MS = int(os.getenv("COLAB_LOAD_TIMEOUT_MS", "90000"))
EDITOR_READY_TIMEOUT_MS = int(os.getenv("COLAB_READY_TIMEOUT_MS", "60000"))
# How long to keep monitoring the tab after clicking Run All (default: 10 min)
MAX_MONITOR_SECONDS = int(os.getenv("COLAB_MAX_MONITOR_SECONDS", "600"))
MONITOR_POLL_SECONDS = 15


# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
def setup_logger() -> logging.Logger:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("colab_runner")
    log.setLevel(logging.DEBUG)
    log.handlers.clear()

    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s")

    fh = RotatingFileHandler(LOG_FILE, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)

    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(logging.INFO)
    sh.setFormatter(fmt)

    log.addHandler(fh)
    log.addHandler(sh)
    return log


log = setup_logger()


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------
def save_error_screenshot(page: Page | None, label: str = "error") -> Path | None:
    if page is None:
        return None
    try:
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        shot = SCREENSHOT_DIR / f"colab_{label}_{ts}.png"
        page.screenshot(path=str(shot), full_page=True, timeout=15000)
        log.info("Saved debug screenshot: %s", shot)
        return shot
    except Exception as exc:
        log.warning("Could not capture screenshot: %s", exc)
        return None


def wait_for_colab_ready(page: Page, timeout_ms: int = EDITOR_READY_TIMEOUT_MS) -> None:
    """Wait until the Colab editor toolbar and at least one cell are visible."""
    log.info("Target notebook file configured as %s", COLAB_NOTEBOOK_FILE)
    log.info("Waiting for Colab editor to become ready (timeout=%ds)...", timeout_ms // 1000)

    # Check if redirected to Google login page
    if "accounts.google.com" in page.url:
        raise RuntimeError(
            "Redirected to accounts.google.com — session expired. "
            "Run `python3 run_colab.py --login` to sign in again."
        )

    # Wait for either the top toolbar, connect button, or notebook cell DOM
    ready_selector = "colab-connect-button, #top-toolbar, div.cell, #toolbar"
    page.locator(ready_selector).first.wait_for(state="visible", timeout=timeout_ms)

    # Also ensure the document isn't still showing a login redirect
    if "accounts.google.com" in page.url:
        raise RuntimeError("Google login prompt detected after page load.")

    log.info("Colab editor is ready (url=%s).", page.url)


def handle_common_dialogs(page: Page) -> None:
    """Safely click through common Colab confirmation/reconnect dialogs."""
    dialog_button_labels = (
        "Run anyway",
        "Reconnect",
        "OK",
        "Got it",
        "Dismiss",
    )
    for label in dialog_button_labels:
        try:
            btn = page.get_by_role("button", name=label, exact=False)
            if btn.count() > 0 and btn.first.is_visible(timeout=500):
                log.info("Detected dialog button %r — clicking.", label)
                btn.first.click(timeout=3000)
                time.sleep(0.5)
        except Exception:
            # Absence of an optional dialog is normal
            pass


def trigger_run_all(page: Page) -> None:
    """Trigger Runtime -> Run all via Control+F9, with menu click fallback."""
    log.info("Triggering 'Run all' via keyboard shortcut (Control+F9)...")
    try:
        # Focus the notebook body before sending shortcut
        body = page.locator("div.notebook-content, div.cell, body").first
        body.click(timeout=3000)
    except Exception:
        pass

    page.keyboard.press("Control+F9")
    time.sleep(1.5)
    handle_common_dialogs(page)

    # Verify if Colab started connecting or running; if not, use Runtime menu fallback
    if not _is_runtime_active(page):
        log.warning("Shortcut did not visibly start runtime; trying menu Runtime -> Run all...")
        try:
            runtime_menu = page.locator("#runtime-menu-button, [id*='runtime-menu']").first
            if runtime_menu.is_visible(timeout=3000):
                runtime_menu.click(timeout=5000)
            else:
                page.get_by_text("Runtime", exact=True).first.click(timeout=5000)
            time.sleep(0.5)
            page.get_by_text("Run all", exact=True).first.click(timeout=5000)
            time.sleep(1.5)
            handle_common_dialogs(page)
            log.info("Triggered 'Run all' via Runtime menu.")
        except Exception as exc:
            raise RuntimeError(f"Failed to trigger 'Run all' via shortcut and menu: {exc}") from exc
    else:
        log.info("Triggered 'Run all' via Control+F9.")


def _is_runtime_active(page: Page) -> bool:
    """Best-effort check whether Colab shows busy/connecting/running state."""
    indicators = (
        "colab-connect-button:has-text('Connecting')",
        "colab-connect-button:has-text('Initializing')",
        "colab-connect-button:has-text('RAM')",
        "colab-run-button[running]",
        "div.cell.running",
        "div.cell.pending",
    )
    for sel in indicators:
        try:
            loc = page.locator(sel)
            if loc.count() > 0 and loc.first.is_visible(timeout=300):
                return True
        except Exception:
            continue
    return False


def monitor_execution(page: Page, max_seconds: int = MAX_MONITOR_SECONDS) -> None:
    """Periodically check dialogs and keep the tab alive while cells start/run."""
    deadline = time.monotonic() + max_seconds
    log.info("Monitoring Colab execution for up to %ds...", max_seconds)
    saw_active = False

    while time.monotonic() < deadline:
        handle_common_dialogs(page)
        if "accounts.google.com" in page.url:
            raise RuntimeError("Session logged out during execution.")

        active = _is_runtime_active(page)
        if active:
            saw_active = True
            log.debug("Colab runtime appears active/running...")
        elif saw_active:
            log.info("Runtime appears connected/idle (no pending cells visible).")
            return

        time.sleep(MONITOR_POLL_SECONDS)

    log.info("Reached monitor window (%ds). Exiting cleanly; notebook continues in cloud.", max_seconds)


def launch_context(p, *, headless: bool) -> BrowserContext:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    args = [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-blink-features=AutomationControlled",
    ]
    log.info("Launching Chromium persistent context (profile=%s, headless=%s)", PROFILE_DIR, headless)
    return p.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE_DIR),
        headless=headless,
        viewport={"width": 1366, "height": 850},
        args=args,
        accept_downloads=False,
    )


def run_login_mode(url: str) -> int:
    """Open visible browser so the user can sign in to Google manually once."""
    with sync_playwright() as p:
        context = launch_context(p, headless=False)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            log.info("Opening %s for manual login...", url)
            page.goto(url, wait_until="domcontentloaded", timeout=PAGE_LOAD_TIMEOUT_MS)
            input(
                "\n[ACTION REQUIRED] Sign in to your Google account in the opened browser,\n"
                "confirm the Colab notebook loads WITHOUT asking to sign in, then press ENTER here to save & close... "
            )
            log.info("Persistent profile saved at %s.", PROFILE_DIR)
            return 0
        finally:
            try:
                context.close()
            except Exception:
                pass


def run_automated(url: str) -> int:
    """Acquire lock, open notebook, trigger Run All, monitor, and clean up."""
    if "REPLACE_WITH_YOUR_NOTEBOOK_ID" in url:
        log.error("Please set COLAB_URL to your real Google Colab notebook URL.")
        return 2

    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    lock_fp = open(LOCK_FILE, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.warning("Another run_colab.py instance is already running (lock=%s). Skipping.", LOCK_FILE)
        lock_fp.close()
        return 0

    context: BrowserContext | None = None
    page: Page | None = None
    try:
        lock_fp.write(f"pid={os.getpid()} started={datetime.now().isoformat()}\n")
        lock_fp.flush()

        with sync_playwright() as p:
            context = launch_context(p, headless=HEADLESS)
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(30000)

            log.info("Navigating to Colab notebook: %s", url)
            page.goto(url, wait_until="domcontentloaded", timeout=PAGE_LOAD_TIMEOUT_MS)

            wait_for_colab_ready(page, timeout_ms=EDITOR_READY_TIMEOUT_MS)
            handle_common_dialogs(page)
            trigger_run_all(page)
            monitor_execution(page, max_seconds=MAX_MONITOR_SECONDS)
            log.info("Colab automation completed successfully.")
            return 0

    except PlaywrightTimeoutError as exc:
        log.error("Playwright timeout: %s", exc)
        save_error_screenshot(page, "timeout")
        return 1
    except Exception as exc:
        log.error("Colab runner failed (%s): %s", type(exc).__name__, exc)
        save_error_screenshot(page, "error")
        return 1
    finally:
        if context is not None:
            try:
                context.close()
                log.debug("Chromium persistent context closed cleanly.")
            except Exception as exc:
                log.warning("Error closing browser context: %s", exc)
        try:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        lock_fp.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Automate Google Colab Run All with Playwright.")
    parser.add_argument("--login", action="store_true", help="Open browser for one-time manual Google login.")
    parser.add_argument("--url", default=COLAB_URL, help="Override COLAB_URL.")
    args = parser.parse_args()

    if args.login:
        return run_login_mode(args.url)
    return run_automated(args.url)


if __name__ == "__main__":
    raise SystemExit(main())
