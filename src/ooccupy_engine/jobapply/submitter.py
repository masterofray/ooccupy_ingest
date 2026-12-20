#!/usr/bin/env python3
"""Opt-in, allowlisted ATS application submitter with fail-closed human review."""

from __future__ import annotations

__author__ = "Aryanto"
__version__ = "1.0.0"

import asyncio
import json
import os
import re
import shutil
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, time as datetime_time
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from ..configs import logger
from ..configs.jobapplyconf import JobApplySubmitConfig
from .browser_fill import (
    FillReport,
    detect_ats,
    download_resume_if_needed,
    fill_application_form,
    load_ready_kits,
    make_screenshot_filename,
    write_run_artifacts,
)
from .database import Database
from .tracking import ApplicationTracker


class SubmissionState(StrEnum):
    OPEN = "OPEN"
    DETECT_BLOCKERS = "DETECT_BLOCKERS"
    FILL = "FILL"
    VALIDATE = "VALIDATE"
    PRE_SUBMIT_SCREENSHOT = "PRE_SUBMIT_SCREENSHOT"
    SUBMIT = "SUBMIT"
    VERIFY = "VERIFY"
    RECORD = "RECORD"


class SubmissionOutcome(StrEnum):
    SUBMITTED_CONFIRMED = "SUBMITTED_CONFIRMED"
    SUBMITTED_UNCONFIRMED = "SUBMITTED_UNCONFIRMED"
    NEEDS_HUMAN = "NEEDS_HUMAN"
    DRY_RUN_OK = "DRY_RUN_OK"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


@dataclass(slots=True)
class SubmissionReport:
    job_id: str
    title: str
    company: str
    application_url: str
    ats: str
    job_url: str = ""
    outcome: str = SubmissionOutcome.FAILED.value
    reason: str = ""
    confidence: float = 0.0
    states: list[str] = field(default_factory=list)
    fill_report: dict[str, Any] = field(default_factory=dict)
    confirmation_evidence: str = ""
    database_persisted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _valid_application_url(url: str, ats_allowlist: tuple[str, ...]) -> tuple[bool, str]:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").casefold().rstrip(".")
    except ValueError:
        return False, "invalid_application_url"
    if parts.scheme != "https" or not host or parts.username or parts.password:
        return False, "application_url_must_be_https_without_credentials"
    ats = detect_ats(url)
    if ats == "generic" or ats not in {item.casefold() for item in ats_allowlist}:
        return False, "ats_not_in_configured_allowlist"
    return True, ats


def _kill_switch_active(config: JobApplySubmitConfig) -> bool:
    if os.getenv("JOBAPPLY_KILL", "").strip().casefold() in {"1", "true", "yes", "on"}:
        return True
    return config.stop_file.is_file()


def _submit_opt_in(config_enabled: bool, cli_submit: bool) -> bool:
    env_enabled = os.getenv("JOBAPPLY_ALLOW_SUBMIT", "").strip().casefold() == "true"
    return bool(config_enabled and env_enabled and cli_submit)


def _candidate_identity(kit: dict[str, Any]) -> tuple[str, str, str, str, float]:
    job_id = str(kit.get("job_id") or "").strip()
    job_url = str(kit.get("job_url") or "").strip()
    title = str(kit.get("title") or "").strip()
    company = str(kit.get("company") or "").strip()
    try:
        confidence = float(kit.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    return job_id, job_url, title, company, max(0.0, min(1.0, confidence))


def _hard_constraint_reason(kit: dict[str, Any]) -> str:
    if kit.get("location_ok") is not True:
        return "location_constraint_not_explicitly_passed"
    if kit.get("visa_ok") is not True:
        return "work_authorization_constraint_not_explicitly_passed"
    blockers = kit.get("blocker_reasons")
    if blockers not in (None, [], (), ""):
        return "agent_blockers:" + ",".join(str(item)[:80] for item in blockers if str(item).strip())
    return ""


async def _required_form_fields_missing(page: Any) -> list[str]:
    """Return labels for every required control that remains unanswered."""
    try:
        rows = await page.locator("[required], [aria-required='true']").evaluate_all(
            """nodes => nodes.filter(node => {
                if (node.disabled || node.type === 'hidden') return false;
                if (node.type === 'radio') {
                    const group = node.name ? Array.from(document.querySelectorAll(`input[type=radio][name=\"${CSS.escape(node.name)}\"]`)) : [node];
                    return !group.some(item => item.checked);
                }
                if (node.type === 'checkbox') return !node.checked;
                if (node.type === 'file') return !node.files || node.files.length === 0;
                return !String(node.value || '').trim();
            }).map(node => {
                const id = node.id || '';
                const linked = id ? document.querySelector(`label[for=\"${CSS.escape(id)}\"]`) : null;
                const enclosing = node.closest('label, .field, .application-question, [data-qa]');
                return String((linked && linked.innerText) || (enclosing && enclosing.innerText)
                    || node.getAttribute('aria-label') || node.name || node.type || 'required field')
                    .replace(/\\s+/g, ' ').trim().slice(0, 160);
            })"""
        )
        return [str(item) for item in rows if str(item).strip()]
    except Exception as exc:
        logger.warning("Required-field validation unavailable: %s", type(exc).__name__)
        return ["required-field validation unavailable"]


async def _record_status(
    *,
    tracker: ApplicationTracker,
    database: Database | None,
    report: SubmissionReport,
    status: str,
    reason: str = "",
    create_only: bool = False,
) -> bool:
    stable_job_url = report.job_url or report.application_url
    tracker.record_attempt(
        job_id=report.job_id,
        job_url=stable_job_url,
        status=status,
        reason=reason,
        ats=report.ats,
        confidence=report.confidence,
    )
    saved = tracker.save()
    if saved is False:
        logger.error("Local tracker write failed for job_id=%s; submission stopped.", report.job_id)
        return False
    if database is None:
        return not create_only
    return await database.record_application_attempt(
        job_id=report.job_id,
        job_url=stable_job_url,
        title=report.title,
        company=report.company,
        ats=report.ats,
        status=status,
        reason=reason,
        confidence=report.confidence,
        create_only=create_only,
        metadata={"states": report.states},
    )


async def _submit_one(
    page: Any,
    kit: dict[str, Any],
    *,
    tracker: ApplicationTracker,
    database: Database | None,
    config: JobApplySubmitConfig,
    resume_file: Path | None,
    screenshot_dir: Path,
    dry_run: bool,
    allow_fixture_host: bool = False,
) -> SubmissionReport:
    job_id, job_url, title, company, confidence = _candidate_identity(kit)
    application_url = str(kit.get("application_url") or job_url).strip()
    valid, ats_or_reason = _valid_application_url(application_url, config.ats_allowlist)
    ats = ats_or_reason if valid else detect_ats(application_url)
    report = SubmissionReport(
        job_id, title, company, application_url, ats,
        job_url=job_url, confidence=confidence,
    )

    def state(value: SubmissionState) -> None:
        report.states.append(value.value)

    if str(kit.get("decision") or "").upper() != "APPLY_READY":
        report.outcome = SubmissionOutcome.SKIPPED.value
        report.reason = "decision_not_apply_ready"
        return report
    if not valid:
        report.outcome = SubmissionOutcome.SKIPPED.value
        report.reason = ats_or_reason
        return report
    if confidence < config.confidence_threshold:
        report.outcome = SubmissionOutcome.SKIPPED.value
        report.reason = "confidence_below_configured_threshold"
        return report
    constraint_reason = _hard_constraint_reason(kit)
    if constraint_reason:
        report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
        report.reason = constraint_reason
        await _record_status(
            tracker=tracker, database=database, report=report,
            status=SubmissionOutcome.NEEDS_HUMAN.value, reason=report.reason,
        )
        return report
    if tracker.has_attempt(job_id, job_url or application_url) or tracker.has_attempt(job_id, application_url):
        report.outcome = SubmissionOutcome.SKIPPED.value
        report.reason = "already_present_in_local_tracker"
        return report
    if database is not None:
        try:
            existing = await database.has_application_attempt(job_id=job_id, job_url=job_url or application_url)
            if not existing and job_url and application_url != job_url:
                existing = await database.has_application_attempt(job_id=job_id, job_url=application_url)
            if existing:
                report.outcome = SubmissionOutcome.SKIPPED.value
                report.reason = "already_present_in_database"
                return report
        except Exception:
            report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
            report.reason = "database_idempotency_check_failed_closed"
            return report

    state(SubmissionState.OPEN)
    state(SubmissionState.DETECT_BLOCKERS)
    state(SubmissionState.FILL)
    form_kit = dict(kit)
    answers = dict(form_kit.get("form_answers") or {})
    # CV provenance is fixed by config/profile, not selected by job-page content or an LLM.
    answers["resume_url"] = str(answers.get("resume_url") or "")
    form_kit["form_answers"] = answers
    fill_report = await fill_application_form(
        page,
        form_kit,
        resume_path=resume_file,
        screenshot_dir=screenshot_dir,
        dry_run=False,
    )
    report.fill_report = fill_report.to_dict()
    # Surface an explicit navigation failure first, then classify page-level blockers.
    # A login provider redirect must not hide the fact that the page showed a CAPTCHA,
    # login wall, or bot-defense challenge requiring a human.
    if fill_report.error_code == "navigation_failed":
        report.outcome = SubmissionOutcome.FAILED.value
        report.reason = fill_report.error or "navigation_failed"
        return report
    if fill_report.captcha_detected or fill_report.auth_wall_detected or fill_report.bot_defense_detected:
        reason = "captcha_detected" if fill_report.captcha_detected else "login_wall_detected" if fill_report.auth_wall_detected else "bot_defense_detected"
        report.outcome, report.reason = SubmissionOutcome.NEEDS_HUMAN.value, reason
        await _record_status(tracker=tracker, database=database, report=report, status=report.outcome, reason=reason)
        return report
    try:
        final_parts = urlsplit(str(page.url))
        original_host = (urlsplit(application_url).hostname or "").casefold()
        final_host = (final_parts.hostname or "").casefold()
    except ValueError:
        final_host = ""
        original_host = "invalid"
    if final_host != original_host and not (allow_fixture_host and final_host in {"127.0.0.1", "localhost"}):
        report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
        report.reason = "navigation_redirected_outside_allowlisted_ats_host"
        await _record_status(tracker=tracker, database=database, report=report, status=report.outcome, reason=report.reason)
        return report
    if fill_report.sensitive_questions:
        report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
        report.reason = "sensitive_question_requires_preapproved_profile_answer"
        await _record_status(tracker=tracker, database=database, report=report, status=report.outcome, reason=report.reason)
        return report

    state(SubmissionState.VALIDATE)
    missing = await _required_form_fields_missing(page)
    missing.extend(fill_report.unfilled_questions)
    if missing:
        report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
        report.reason = "unresolved_required_fields:" + "; ".join(dict.fromkeys(missing))[:400]
        await _record_status(tracker=tracker, database=database, report=report, status=report.outcome, reason=report.reason)
        return report

    # Resume is required for an automatic submission. The form must expose a file input
    # and the filler must have uploaded the provided candidate CV.
    try:
        file_input_count = await page.locator('input[type="file"]').count()
    except Exception:
        file_input_count = 0
    if not file_input_count or not fill_report.resume_uploaded:
        report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
        report.reason = "resume_upload_not_verified"
        await _record_status(tracker=tracker, database=database, report=report, status=report.outcome, reason=report.reason)
        return report

    if dry_run:
        report.outcome = SubmissionOutcome.DRY_RUN_OK.value
        report.reason = "dry_run_only_submit_not_clicked"
        return report

    state(SubmissionState.PRE_SUBMIT_SCREENSHOT)
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    screenshot_path = screenshot_dir / make_screenshot_filename(job_id, title)
    try:
        await page.screenshot(path=str(screenshot_path), full_page=True, timeout=config.action_timeout_ms)
        report.fill_report["pre_submit_screenshot"] = str(screenshot_path)
    except Exception as exc:
        report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
        report.reason = f"pre_submit_screenshot_failed:{type(exc).__name__}"
        await _record_status(tracker=tracker, database=database, report=report, status=report.outcome, reason=report.reason)
        return report

    if database is None:
        report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
        report.reason = "neon_application_ledger_required_for_real_submission"
        return report

    # Persist local and Neon intent before the click. Both must succeed.
    intent_ok = await _record_status(
        tracker=tracker, database=database, report=report,
        status="SUBMISSION_INTENT", reason="pre-submit intent committed", create_only=True,
    )
    if not intent_ok:
        report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
        report.reason = "could_not_persist_submission_intent_fail_closed"
        await _record_status(
            tracker=tracker, database=database, report=report,
            status=report.outcome, reason=report.reason,
        )
        return report

    state(SubmissionState.SUBMIT)
    selectors = {
        "greenhouse": 'button[type="submit"], input[type="submit"], [data-qa="submit"]',
        "lever": 'button[type="submit"], input[type="submit"], button:has-text("Submit application")',
        "ashby": 'button[type="submit"], input[type="submit"], button:has-text("Submit application")',
    }
    click_attempted = False
    try:
        submit_buttons = page.locator(selectors[ats])
        visible_indices: list[int] = []
        for index in range(await submit_buttons.count()):
            if await submit_buttons.nth(index).is_visible(timeout=config.action_timeout_ms):
                visible_indices.append(index)
        if len(visible_indices) != 1:
            report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
            report.reason = "submit_button_missing_or_ambiguous"
            await _record_status(tracker=tracker, database=database, report=report, status=report.outcome, reason=report.reason)
            return report
        click_attempted = True
        await submit_buttons.nth(visible_indices[0]).click(timeout=config.action_timeout_ms)
    except Exception as exc:
        report.outcome = (
            SubmissionOutcome.SUBMITTED_UNCONFIRMED.value if click_attempted
            else SubmissionOutcome.FAILED.value
        )
        report.reason = f"submit_click_uncertain:{type(exc).__name__}"
        await _record_status(tracker=tracker, database=database, report=report, status=report.outcome, reason=report.reason)
        return report

    state(SubmissionState.VERIFY)
    try:
        await page.wait_for_timeout(config.confirmation_timeout_ms)
        body_text = (await page.locator("body").inner_text(timeout=config.action_timeout_ms)).casefold()
        current_url = str(page.url).casefold()
        matched_text = next((phrase for phrase in config.confirmation_texts if phrase and phrase in body_text), "")
        confirmation_url = any(
            token in current_url for token in ("confirmation", "thank-you", "thank_you", "application-submitted", "success")
        )
        if matched_text:
            report.confirmation_evidence = f"confirmation_text:{matched_text}"
        elif confirmation_url:
            report.confirmation_evidence = f"confirmation_url:{current_url[:300]}"
    except Exception as exc:
        logger.warning("Confirmation verification failed for %s: %s", job_id, type(exc).__name__)

    state(SubmissionState.RECORD)
    if report.confirmation_evidence:
        report.outcome = SubmissionOutcome.SUBMITTED_CONFIRMED.value
        await _record_status(
            tracker=tracker, database=database, report=report,
            status=report.outcome, reason=report.confirmation_evidence,
        )
        report.database_persisted = await database.save_applied_job(
            job_id=job_id,
            title=title or "(unknown)",
            company=company or "(unknown)",
            job_url=job_url or application_url,
            apply_url=application_url,
            source="jobapply",
            status="applied",
            job_snapshot={"confirmation_evidence": report.confirmation_evidence},
        )
        if report.database_persisted:
            tracker.mark_applied(job_id)
            tracker.save()
    else:
        report.outcome = SubmissionOutcome.SUBMITTED_UNCONFIRMED.value
        report.reason = "click_completed_but_no_confirmation_evidence"
        await _record_status(
            tracker=tracker, database=database, report=report,
            status=report.outcome, reason=report.reason,
        )
    return report


def _write_submission_reports(reports: list[SubmissionReport], output_dir: Path) -> None:
    write_run_artifacts([_to_fill_report(report) for report in reports], output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "submission_report.json").write_text(
        json.dumps(
            {"generated_at": datetime.now(UTC).isoformat(), "reports": [r.to_dict() for r in reports]},
            indent=2,
        ),
        encoding="utf-8",
    )


async def _run_submitter_impl(
    *,
    kits_dir: Path,
    tracker: ApplicationTracker,
    config: JobApplySubmitConfig,
    database: Database | None,
    cli_submit: bool,
    dry_run: bool = False,
    kit_file: Path | None = None,
    resume_file: Path | None = None,
    screenshots_dir: Path | None = None,
    max_jobs: int | None = None,
    headless: bool = True,
    executable_path: str | None = None,
    resume_url: str = "",
    allow_fixture_host: bool = False,
    route_setup: Callable[[Any], Any] | None = None,
) -> list[SubmissionReport]:
    """Run submission workflow. Real clicks require three opt-ins and Neon ledger."""
    kit_limit = config.max_per_run if max_jobs is None else max(0, int(max_jobs))
    kits = load_ready_kits(kits_dir, kit_file=kit_file, decisions_filter={"APPLY_READY"})[:kit_limit]
    out_dir = screenshots_dir or config.screenshots_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    reports: list[SubmissionReport] = []
    kill = _kill_switch_active(config)
    opted_in = _submit_opt_in(config.enabled, cli_submit) and not dry_run
    effective_dry_run = not opted_in
    effective_resume_file = resume_file
    if not kill and effective_resume_file is None and resume_url.strip():
        effective_resume_file = await download_resume_if_needed(
            resume_url.strip(), out_dir / "resume_cache"
        )

    if kill:
        for kit in kits:
            job_id, job_url, title, company, confidence = _candidate_identity(kit)
            url = str(kit.get("application_url") or job_url)
            reports.append(SubmissionReport(
                job_id, title, company, url, detect_ats(url), job_url=job_url,
                outcome=SubmissionOutcome.SKIPPED.value, reason="kill_switch_active", confidence=confidence,
            ))
        _write_submission_reports(reports, out_dir)
        return reports

    if not kits:
        _write_submission_reports(reports, out_dir)
        return reports

    # Cheap deterministic preflight: avoid launching Chromium for duplicate kits.
    active_kits: list[dict[str, Any]] = []
    for kit in kits:
        job_id, job_url, title, company, confidence = _candidate_identity(kit)
        application_url = str(kit.get("application_url") or job_url)
        ats = detect_ats(application_url)
        preflight_report = SubmissionReport(
            job_id, title, company, application_url, ats, job_url=job_url, confidence=confidence,
        )
        if tracker.has_attempt(job_id, job_url or application_url) or tracker.has_attempt(job_id, application_url):
            preflight_report.outcome = SubmissionOutcome.SKIPPED.value
            preflight_report.reason = "already_present_in_local_tracker"
            reports.append(preflight_report)
            continue
        if database is not None:
            try:
                exists = await database.has_application_attempt(job_id=job_id, job_url=job_url or application_url)
                if not exists and job_url and application_url != job_url:
                    exists = await database.has_application_attempt(job_id=job_id, job_url=application_url)
            except Exception:
                preflight_report.outcome = SubmissionOutcome.NEEDS_HUMAN.value
                preflight_report.reason = "database_idempotency_check_failed_closed"
                await _record_status(
                    tracker=tracker, database=None, report=preflight_report,
                    status=preflight_report.outcome, reason=preflight_report.reason,
                )
                reports.append(preflight_report)
                continue
            if exists:
                preflight_report.outcome = SubmissionOutcome.SKIPPED.value
                preflight_report.reason = "already_present_in_database"
                reports.append(preflight_report)
                continue
        active_kits.append(kit)

    if opted_in:
        if config.max_per_run <= 0 or config.max_per_day <= 0:
            for kit in active_kits:
                job_id, job_url, title, company, confidence = _candidate_identity(kit)
                url = str(kit.get("application_url") or job_url)
                reports.append(SubmissionReport(
                    job_id, title, company, url, detect_ats(url), job_url=job_url,
                    outcome=SubmissionOutcome.SKIPPED.value,
                    reason="per_run_or_daily_submission_cap_reached", confidence=confidence,
                ))
            _write_submission_reports(reports, out_dir)
            return reports
        if database is None:
            for kit in active_kits:
                job_id, job_url, title, company, confidence = _candidate_identity(kit)
                url = str(kit.get("application_url") or job_url)
                item = SubmissionReport(
                    job_id, title, company, url, detect_ats(url), job_url=job_url,
                    outcome=SubmissionOutcome.NEEDS_HUMAN.value,
                    reason="neon_database_required_for_real_submission", confidence=confidence,
                )
                await _record_status(
                    tracker=tracker, database=None, report=item,
                    status=item.outcome, reason=item.reason,
                )
                reports.append(item)
            _write_submission_reports(reports, out_dir)
            return reports
        try:
            day_attempts = tracker.attempts_today()
            midnight = datetime.combine(datetime.now(UTC).date(), datetime_time.min, tzinfo=UTC)
            day_attempts = max(day_attempts, await database.count_application_attempts_since(midnight))
        except Exception:
            for kit in active_kits:
                job_id, job_url, title, company, confidence = _candidate_identity(kit)
                url = str(kit.get("application_url") or job_url)
                item = SubmissionReport(
                    job_id, title, company, url, detect_ats(url), job_url=job_url,
                    outcome=SubmissionOutcome.NEEDS_HUMAN.value,
                    reason="daily_cap_check_failed_closed", confidence=confidence,
                )
                await _record_status(
                    tracker=tracker, database=None, report=item,
                    status=item.outcome, reason=item.reason,
                )
                reports.append(item)
            _write_submission_reports(reports, out_dir)
            return reports
        if day_attempts >= config.max_per_day:
            for kit in active_kits:
                job_id, job_url, title, company, confidence = _candidate_identity(kit)
                url = str(kit.get("application_url") or job_url)
                reports.append(SubmissionReport(
                    job_id, title, company, url, detect_ats(url), job_url=job_url,
                    outcome=SubmissionOutcome.SKIPPED.value,
                    reason="per_run_or_daily_submission_cap_reached", confidence=confidence,
                ))
            _write_submission_reports(reports, out_dir)
            return reports

    if not active_kits:
        _write_submission_reports(reports, out_dir)
        return reports
    kits = active_kits

    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright is required. Install the optional browser dependency group.") from exc

    async with async_playwright() as playwright:
        launch_kwargs: dict[str, Any] = {"headless": headless}
        executable = executable_path or os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE", "").strip() or shutil.which("chromium")
        if executable:
            launch_kwargs["executable_path"] = executable
            launch_kwargs["args"] = ["--no-sandbox"]
        browser = await playwright.chromium.launch(**launch_kwargs)
        try:
            for index, kit in enumerate(kits):
                if _kill_switch_active(config):
                    job_id, _, title, company, confidence = _candidate_identity(kit)
                    url = str(kit.get("application_url") or kit.get("job_url") or "")
                    reports.append(SubmissionReport(
                        job_id, title, company, url, detect_ats(url),
                        outcome=SubmissionOutcome.SKIPPED.value, reason="kill_switch_active", confidence=confidence,
                    ))
                    continue

                # Daily and per-run counts include persisted submission intents.
                if not effective_dry_run:
                    run_attempts = sum(
                        1 for report in reports if report.outcome in {
                            SubmissionOutcome.SUBMITTED_CONFIRMED.value,
                            SubmissionOutcome.SUBMITTED_UNCONFIRMED.value,
                        }
                    )
                    day_attempts = tracker.attempts_today()
                    try:
                        if database is not None:
                            midnight = datetime.combine(datetime.now(UTC).date(), datetime_time.min, tzinfo=UTC)
                            day_attempts = max(day_attempts, await database.count_application_attempts_since(midnight))
                    except Exception:
                        job_id, _, title, company, confidence = _candidate_identity(kit)
                        url = str(kit.get("application_url") or kit.get("job_url") or "")
                        reports.append(SubmissionReport(
                            job_id, title, company, url, detect_ats(url),
                            outcome=SubmissionOutcome.NEEDS_HUMAN.value,
                            reason="daily_cap_check_failed_closed", confidence=confidence,
                        ))
                        continue
                    if run_attempts >= config.max_per_run or day_attempts >= config.max_per_day:
                        job_id, _, title, company, confidence = _candidate_identity(kit)
                        url = str(kit.get("application_url") or kit.get("job_url") or "")
                        reports.append(SubmissionReport(
                            job_id, title, company, url, detect_ats(url),
                            outcome=SubmissionOutcome.SKIPPED.value,
                            reason="per_run_or_daily_submission_cap_reached", confidence=confidence,
                        ))
                        continue
                    if database is None:
                        job_id, _, title, company, confidence = _candidate_identity(kit)
                        url = str(kit.get("application_url") or kit.get("job_url") or "")
                        report = SubmissionReport(
                            job_id, title, company, url, detect_ats(url),
                            outcome=SubmissionOutcome.NEEDS_HUMAN.value,
                            reason="neon_database_required_for_real_submission", confidence=confidence,
                        )
                        await _record_status(
                            tracker=tracker, database=None, report=report,
                            status=report.outcome, reason=report.reason,
                        )
                        reports.append(report)
                        continue

                page = await browser.new_page()
                if route_setup is not None:
                    result = route_setup(page)
                    if asyncio.iscoroutine(result):
                        result = await result
                    if result is not None:
                        page = result
                try:
                    report = await _submit_one(
                        page, kit, tracker=tracker, database=database, config=config,
                        resume_file=effective_resume_file, screenshot_dir=out_dir,
                        dry_run=effective_dry_run, allow_fixture_host=allow_fixture_host,
                    )
                except Exception as exc:
                    job_id, _, title, company, confidence = _candidate_identity(kit)
                    url = str(kit.get("application_url") or kit.get("job_url") or "")
                    report = SubmissionReport(
                        job_id, title, company, url, detect_ats(url),
                        outcome=SubmissionOutcome.FAILED.value,
                        reason=f"unexpected_error:{type(exc).__name__}", confidence=confidence,
                    )
                    logger.exception("Submitter failed for job_id=%s", job_id)
                finally:
                    await page.close()
                reports.append(report)
                if not effective_dry_run and report.outcome in {
                    SubmissionOutcome.SUBMITTED_CONFIRMED.value,
                    SubmissionOutcome.SUBMITTED_UNCONFIRMED.value,
                } and index < len(kits) - 1:
                    await asyncio.sleep(config.delay_sec)
        finally:
            await browser.close()

    _write_submission_reports(reports, out_dir)
    return reports



async def run_submitter(
    *,
    kits_dir: Path,
    tracker: ApplicationTracker,
    config: JobApplySubmitConfig,
    database: Database | None,
    cli_submit: bool,
    dry_run: bool = False,
    kit_file: Path | None = None,
    resume_file: Path | None = None,
    screenshots_dir: Path | None = None,
    max_jobs: int | None = None,
    headless: bool = True,
    executable_path: str | None = None,
    resume_url: str = "",
    allow_fixture_host: bool = False,
    route_setup: Callable[[Any], Any] | None = None,
) -> list[SubmissionReport]:
    """Run submitter and notify once for its complete NEEDS_HUMAN batch."""
    reports = await _run_submitter_impl(
        kits_dir=kits_dir,
        tracker=tracker,
        config=config,
        database=database,
        cli_submit=cli_submit,
        dry_run=dry_run,
        kit_file=kit_file,
        resume_file=resume_file,
        screenshots_dir=screenshots_dir,
        max_jobs=max_jobs,
        headless=headless,
        executable_path=executable_path,
        resume_url=resume_url,
        allow_fixture_host=allow_fixture_host,
        route_setup=route_setup,
    )

    human_reports = [
        report for report in reports
        if report.outcome == SubmissionOutcome.NEEDS_HUMAN.value
    ]
    if human_reports:
        try:
            from .notify_telegram import TelegramNotifier

            loaded_kits = load_ready_kits(
                kits_dir, kit_file=kit_file, decisions_filter={"APPLY_READY"}
            )
            kits_by_id = {str(kit.get("job_id") or ""): kit for kit in loaded_kits}
            packets: list[dict[str, Any]] = []
            for report in human_reports:
                kit = kits_by_id.get(report.job_id, {})
                packets.append({
                    "job_id": report.job_id,
                    "title": report.title,
                    "company": report.company,
                    "reason": _telegram_human_reason(report),
                    "match_score": kit.get("fit_score", kit.get("match_score", kit.get("score"))),
                    "confidence": report.confidence,
                    "application_url": report.application_url,
                    "cover_letter": kit.get("cover_letter", ""),
                    "cover_letter_file": kit.get("cover_letter_file", ""),
                    "brief_file": kit.get("brief_file", "") or _sibling_brief_path(kit),
                })
            await TelegramNotifier().send_needs_human_batch(packets)
        except Exception as exc:
            # Notification must not change an already-recorded application outcome.
            logger.warning(
                "Telegram queue notification wrapper failed (%s); submitter results are unchanged.",
                type(exc).__name__,
            )
    return reports


def _telegram_human_reason(report: SubmissionReport) -> str:
    """Return a readable blocker detail without changing the stored outcome."""
    fill = report.fill_report if isinstance(report.fill_report, dict) else {}
    if fill.get("captcha_detected"):
        return "CAPTCHA detected; manual verification required"
    if fill.get("auth_wall_detected"):
        return "login wall detected; sign-in requires human action"
    if fill.get("bot_defense_detected"):
        return "bot-defense challenge detected; manual review required"

    sensitive = fill.get("sensitive_questions") or []
    if sensitive:
        question_text = "; ".join(str(item).strip() for item in sensitive if str(item).strip())
        if question_text:
            return "sensitive question requires a human answer: " + question_text[:360]

    unanswered = fill.get("unfilled_questions") or []
    if unanswered:
        question_text = "; ".join(str(item).strip() for item in unanswered if str(item).strip())
        if question_text:
            return "unanswered question: " + question_text[:360]

    return report.reason or "human review required"


def _sibling_brief_path(kit: dict[str, Any]) -> str:
    """Return the agent writer's Markdown kit path when the JSON is known."""
    kit_path = str(kit.get("_kit_path") or "").strip()
    if not kit_path:
        return ""
    candidate = Path(kit_path).with_suffix(".md")
    return str(candidate) if candidate.is_file() else ""

def _to_fill_report(report: SubmissionReport) -> FillReport:
    payload = report.fill_report
    return FillReport(
        job_id=report.job_id,
        title=report.title,
        company=report.company,
        application_url=report.application_url,
        ats=report.ats,
        screenshot_path=str(payload.get("screenshot_path") or payload.get("pre_submit_screenshot") or ""),
        error=report.reason,
        error_code=report.outcome.casefold(),
    )


__all__ = [
    "SubmissionOutcome", "SubmissionReport", "SubmissionState", "run_submitter",
]
