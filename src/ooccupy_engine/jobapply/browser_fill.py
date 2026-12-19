#!/usr/bin/env python3

from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-19"
__modified__   = "2026-12-19"

"""Human-in-the-loop Playwright form filler for ATS application kits.

Reads ``APPLY_READY`` kit JSON files produced by ``ooccupy_engine.agentic``,
detects the ATS (Greenhouse, Lever, Ashby, or generic HTML forms), fills
standard profile fields + resume + cover letter + screening Q&A answers,
runs the configured ``captsolver`` hooks (if enabled), and **always stops
before clicking Submit** so the human can review any remaining CAPTCHA,
auth wall, or edge-case question and trigger the real submission.
"""

import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from ..captsolver import (
    CaptchaOrchestrator,
    attempt_captcha_cascade,
    prepare_page_with_stealth,
)
from ..configs import logger
from .database import Database
from .tracking import ApplicationTracker

ACTION_TIMEOUT_MS = 15000
NAVIGATION_TIMEOUT_MS = 45000
SCREENSHOT_TIMEOUT_MS = 20000
ERROR_MAX_LEN = 300

_URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+@)")


class FillErrorCode(StrEnum):
    NONE = "none"
    NAVIGATION_FAILED = "navigation_failed"
    AUTH_WALL = "auth_wall"
    CAPTCHA_UNSOLVED = "captcha_unsolved"
    RESUME_DOWNLOAD_FAILED = "resume_download_failed"
    UNEXPECTED_ERROR = "unexpected_error"


def redact_error_text(text: str | None, *, max_len: int = ERROR_MAX_LEN) -> str:
    """Strip embedded URL credentials and clamp error strings for safe logging."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    cleaned = _URL_CREDS_RE.sub(r"\1***:***@", raw)
    if max_len > 0 and len(cleaned) > max_len:
        return f"{cleaned[: max_len - 3]}..."
    return cleaned


def _slugify(value: str, *, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "job").casefold()).strip("-")
    return (slug or "job")[:max_len]


def make_screenshot_filename(job_id: str, title: str) -> str:
    """Build a collision-free pre-submit screenshot filename."""
    title_slug = _slugify(title, max_len=40)
    id_slug = _slugify(job_id, max_len=16) if (job_id or "").strip() else ""
    if id_slug:
        return f"before_submit_{id_slug}_{title_slug}.png"
    return f"before_submit_{title_slug}.png"


@dataclass(slots=True)
class FillReport:
    job_id: str
    title: str
    company: str
    application_url: str
    ats: str
    filled_fields: list[str] = field(default_factory=list)
    unfilled_questions: list[str] = field(default_factory=list)
    resume_uploaded: bool = False
    cover_letter_filled: bool = False
    captcha_detected: bool = False
    captcha_solved: bool = False
    captcha_solver_tier: str = ""
    auth_wall_detected: bool = False
    screenshot_path: str = ""
    submitted_confirmed: bool = False
    database_persisted: bool = False
    error_code: str = FillErrorCode.NONE.value
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def detect_ats(url: str) -> str:
    """Identify the ATS platform from an application URL."""
    raw = (url or "").strip().casefold()
    parsed = urlparse(raw)
    host = parsed.netloc
    query = parsed.query
    if "greenhouse.io" in host or "gh_jid=" in query:
        return "greenhouse"
    if "lever.co" in host:
        return "lever"
    if "ashbyhq.com" in host:
        return "ashby"
    return "generic"


def load_ready_kits(
    kits_dir: Path,
    *,
    kit_file: Path | None = None,
    decisions_filter: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Load kit JSON dicts eligible for browser form filling."""
    allowed = decisions_filter if decisions_filter is not None else {"APPLY_READY"}
    files: list[Path] = []
    if kit_file is not None:
        if kit_file.is_file():
            files = [kit_file]
    elif kits_dir.is_dir():
        files = sorted(kits_dir.glob("*.json"))

    kits: list[dict[str, Any]] = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Skipping unreadable kit %s: %s", path, redact_error_text(str(exc)))
            continue
        if not isinstance(data, dict):
            continue
        decision = str(data.get("decision") or "").upper()
        if allowed and decision and decision not in allowed:
            continue
        if not str(data.get("application_url") or data.get("job_url") or "").strip():
            continue
        data["_kit_path"] = str(path)
        kits.append(data)
    return kits


def _split_name(full_name: str) -> tuple[str, str]:
    parts = (full_name or "").strip().split(maxsplit=1)
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[1]


def _phrase_matches(norm_label: str, phrase: str) -> bool:
    """Word-boundary phrase match so e.g. 'email' never matches 'female'."""
    escaped = re.escape(phrase.strip())
    if not escaped:
        return False
    return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", norm_label) is not None


def match_field_value(
    label_text: str,
    form_answers: dict[str, Any],
    *,
    cover_letter: str = "",
) -> tuple[str | None, str]:
    """Deterministically map a form label/name/placeholder to a kit answer.

    Uses word-boundary matching and ordered specificity (e.g., ``email address``
    matches ``email`` before generic ``address`` / ``location``).
    """
    norm = re.sub(r"[^a-z0-9]+", " ", (label_text or "").casefold()).strip()
    if not norm:
        return None, ""

    full_name = str(form_answers.get("full_name") or "").strip()
    first_name = str(form_answers.get("first_name") or "").strip()
    last_name = str(form_answers.get("last_name") or "").strip()
    if not first_name and full_name:
        first_name, last_name = _split_name(full_name)

    preferred_name = str(form_answers.get("preferred_name") or "").strip()
    qa = form_answers.get("screening_qa")
    qa_dict = qa if isinstance(qa, dict) else {}

    def _bool_yes_no(value: Any) -> str:
        return "Yes" if bool(value) else "No"

    # Ordered from most specific to most general.
    patterns: list[tuple[tuple[str, ...], str, str]] = [
        (("preferred name", "nickname", "goes by"), "preferred_name", preferred_name),
        (("first name", "given name", "fname", "first"), "first_name", first_name),
        (("last name", "family name", "surname", "lname", "last"), "last_name", last_name),
        (("full name", "your name", "candidate name", "legal name"), "full_name", full_name),
        (("email address", "e mail address", "email", "e mail"), "email", str(form_answers.get("email") or "")),
        (("phone number", "mobile number", "phone", "mobile", "telephone", "contact number"), "phone", str(form_answers.get("phone") or "")),
        (("linkedin url", "linkedin profile", "linkedin"), "linkedin_url", str(form_answers.get("linkedin_url") or "")),
        (("github url", "github profile", "github", "git hub"), "github_url", str(form_answers.get("github_url") or "")),
        (("portfolio url", "personal website", "portfolio", "website", "personal site", "blog", "other url"), "website_url", str(form_answers.get("website_url") or "")),
        (("current company", "current employer", "most recent company"), "current_company", str(form_answers.get("current_company") or "")),
        (("current title", "current role", "most recent title", "job title"), "current_title", str(form_answers.get("current_title") or "")),
        (("years of experience", "total experience"), "years_of_experience", str(form_answers.get("years_of_experience") or "")),
        (("pronouns",), "pronouns", str(form_answers.get("pronouns") or "")),
        (("current location", "where are you based", "city", "location", "address"), "location", str(form_answers.get("location") or "")),
        (("salary expectation", "expected salary", "expected pay", "rate expectation", "salary", "compensation"), "salary_expectation", str(form_answers.get("salary_expectation") or "")),
        (("start date", "notice period", "when can you start", "availability"), "availability", str(form_answers.get("availability") or "")),
        (("visa sponsorship", "require sponsorship", "require sponsor", "work authorization", "visa", "sponsorship"), "requires_visa_sponsorship", _bool_yes_no(form_answers.get("requires_visa_sponsorship", False))),
        (("open to relocation", "relocate", "relocation"), "open_to_relocation", _bool_yes_no(form_answers.get("open_to_relocation", False))),
        (("cover letter", "additional information", "note to hiring", "message to hiring"), "cover_letter", cover_letter),
        (("why this company", "why do you want to join", "why us", "why work at", "why interested in our"), "screening_qa.why_this_company", str(qa_dict.get("why_this_company") or "")),
        (("why this role", "why are you interested", "why are you a good fit", "why this position", "why apply", "great fit"), "screening_qa.why_this_role", str(qa_dict.get("why_this_role") or form_answers.get("why_this_role") or "")),
        (("project you are proud", "proud of", "relevant project", "biggest impact", "achievement", "accomplishment"), "screening_qa.relevant_project_impact", str(qa_dict.get("relevant_project_impact") or "")),
        (("technical challenge", "difficult problem", "complex problem", "problem solving"), "screening_qa.technical_challenge", str(qa_dict.get("technical_challenge") or "")),
        (("gap", "missing", "ramp up", "weakness"), "screening_qa.gap_mitigation", str(qa_dict.get("gap_mitigation") or "")),
    ]

    for needles, key, value in patterns:
        if not value:
            continue
        if any(_phrase_matches(norm, n) for n in needles):
            return key, value
    return None, ""


async def download_resume_if_needed(
    resume_url: str,
    target_dir: Path,
    *,
    local_override: Path | None = None,
) -> Path | None:
    """Return a local resume PDF path, downloading from HTTPS if needed."""
    if local_override is not None and local_override.is_file():
        return local_override
    raw = (resume_url or "").strip()
    if not raw:
        return None
    maybe_local = Path(raw)
    if maybe_local.is_file():
        return maybe_local
    if not raw.startswith(("http://", "https://")):
        return None
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / "resume_cached.pdf"
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            resp = await client.get(raw)
            resp.raise_for_status()
            if len(resp.content) < 200:
                logger.warning("Downloaded resume looks too small (%d bytes).", len(resp.content))
                return None
            dest.write_bytes(resp.content)
            return dest
    except Exception as exc:
        logger.warning("Could not download resume from %s: %s", redact_error_text(raw), redact_error_text(str(exc)))
        return None


async def _ask_ollama_for_question(
    *,
    ollama_url: str,
    ollama_model: str,
    question: str,
    kit: dict[str, Any],
) -> str:
    """Single-pass Ollama request to draft a short grounded ATS answer."""
    base = (ollama_url or "").rstrip("/")
    if not base:
        return ""
    fa = kit.get("form_answers") or {}
    profile_hint = (
        f"Name: {fa.get('full_name', '')}; "
        f"Location: {fa.get('location', '')}; "
        f"Strengths: {', '.join(kit.get('strengths') or [])}; "
        f"Gaps: {', '.join(kit.get('gaps') or [])}; "
        f"Why fit: {fa.get('why_this_role', '')}"
    )
    payload = {
        "model": ollama_model or "qwen2.5:7b-instruct",
        "stream": False,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Answer this job application question concisely in under 80 words. "
                    "Use only the candidate facts provided. Never invent metrics, degrees, or employers. "
                    "Return plain text only."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"ROLE: {kit.get('title', '')} @ {kit.get('company', '')}\n"
                    f"CANDIDATE FACTS: {profile_hint}\n"
                    f"QUESTION: {question.strip()}"
                ),
            },
        ],
        "options": {"temperature": 0.3, "num_predict": 180},
    }
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{base}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            return str((data.get("message") or {}).get("content") or "").strip()
    except Exception as exc:
        logger.warning("On-the-fly Ollama QA failed for %r: %s", question[:60], redact_error_text(str(exc)))
        return ""


async def _detect_page_blockers(page: Any) -> tuple[bool, bool]:
    """Detect CAPTCHA widgets or login walls without attempting bypass."""
    try:
        content = (await page.content()).casefold()
    except Exception:
        return False, False
    captcha_markers = ("recaptcha", "hcaptcha", "cf-turnstile", "turnstile", "i am human", "captcha")
    auth_markers = ("sign in to apply", "log in to apply", "create an account to apply")
    return (
        any(m in content for m in captcha_markers),
        any(m in content for m in auth_markers),
    )


async def fill_application_form(
    page: Any,
    kit: dict[str, Any],
    *,
    resume_path: Path | None = None,
    screenshot_dir: Path | None = None,
    ollama_url: str = "",
    ollama_model: str = "qwen2.5:7b-instruct",
    dry_run: bool = False,
    captcha_orchestrator: CaptchaOrchestrator | None = None,
) -> FillReport:
    """Navigate to ``application_url``, fill known fields, and stop before Submit."""
    url = str(kit.get("application_url") or kit.get("job_url") or "").strip()
    ats = detect_ats(url)
    report = FillReport(
        job_id=str(kit.get("job_id") or ""),
        title=str(kit.get("title") or ""),
        company=str(kit.get("company") or ""),
        application_url=url,
        ats=ats,
    )
    form_answers = dict(kit.get("form_answers") or {})
    cover_letter = str(kit.get("cover_letter") or "").strip()

    orchestrator = captcha_orchestrator or CaptchaOrchestrator()
    await prepare_page_with_stealth(page, orchestrator)

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
        await page.wait_for_timeout(1200)
    except Exception as exc:
        report.error_code = FillErrorCode.NAVIGATION_FAILED.value
        report.error = redact_error_text(f"Navigation failed: {exc}")
        return report

    captcha, auth_wall = await _detect_page_blockers(page)
    report.captcha_detected = captcha
    report.auth_wall_detected = auth_wall
    if auth_wall:
        report.error_code = FillErrorCode.AUTH_WALL.value

    if captcha and orchestrator.config.enabled:
        cascade = await attempt_captcha_cascade(
            page, orchestrator, captcha_detected=True
        )
        report.captcha_solved = cascade.solved
        report.captcha_solver_tier = cascade.tier_used
        if cascade.solved:
            logger.info(
                "CAPTCHA solved automatically via tier=%s (vendor=%s, solver=%s).",
                cascade.tier_used,
                cascade.vendor,
                cascade.solver,
            )
            await page.wait_for_timeout(1500)
        else:
            report.error_code = FillErrorCode.CAPTCHA_UNSOLVED.value
            logger.warning(
                "CAPTCHA remained unsolved after cascade (tiers=%s): %s",
                cascade.tiers_attempted,
                redact_error_text(cascade.error),
            )

    # 1. Resume upload (first file input usually belongs to resume/CV)
    if resume_path is not None and resume_path.is_file() and not dry_run:
        try:
            file_inputs = page.locator('input[type="file"]')
            count = await file_inputs.count()
            if count > 0:
                await file_inputs.nth(0).set_input_files(
                    str(resume_path), timeout=ACTION_TIMEOUT_MS
                )
                report.resume_uploaded = True
                report.filled_fields.append("resume_file")
        except Exception as exc:
            logger.debug("Resume upload failed on %s: %s", url, redact_error_text(str(exc)))

    # 2. Iterate visible text inputs & textareas and match by label/placeholder/name
    controls = page.locator(
        'input[type="text"], input[type="email"], input[type="tel"], '
        'input[type="url"], input:not([type]), textarea'
    )
    count = await controls.count()
    for i in range(count):
        el = controls.nth(i)
        try:
            if not await el.is_visible(timeout=ACTION_TIMEOUT_MS):
                continue
            if not await el.is_enabled(timeout=ACTION_TIMEOUT_MS):
                continue
            existing_val = (await el.input_value(timeout=ACTION_TIMEOUT_MS) or "").strip()
            if existing_val:
                continue
            meta = await el.evaluate(
                """(node) => {
                    const id = node.id || '';
                    let label = '';
                    if (id) {
                        const lbl = document.querySelector(`label[for="${CSS.escape(id)}"]`);
                        if (lbl) label = lbl.innerText || '';
                    }
                    if (!label) {
                        const wrap = node.closest('label, .field, .application-question, [data-qa]');
                        if (wrap) label = wrap.innerText || '';
                    }
                    return {
                        tag: node.tagName.toLowerCase(),
                        readonly: Boolean(node.readOnly),
                        label: (label || '').slice(0, 220),
                        aria: node.getAttribute('aria-label') || '',
                        placeholder: node.getAttribute('placeholder') || '',
                        name: node.getAttribute('name') || '',
                    };
                }""",
                timeout=ACTION_TIMEOUT_MS,
            )
            if meta.get("readonly"):
                continue
        except Exception:
            continue

        descriptor = " ".join(
            str(meta.get(k) or "").strip()
            for k in ("label", "aria", "placeholder", "name")
        ).strip()
        key, value = match_field_value(descriptor, form_answers, cover_letter=cover_letter)

        if key and value:
            if not dry_run:
                try:
                    await el.fill(value, timeout=ACTION_TIMEOUT_MS)
                except Exception:
                    continue
            report.filled_fields.append(key)
            if key == "cover_letter":
                report.cover_letter_filled = True
        elif meta.get("tag") == "textarea" and descriptor:
            q_label = (
                meta.get("label") or meta.get("aria") or meta.get("placeholder") or descriptor
            ).strip()
            if ollama_url and not dry_run:
                draft = await _ask_ollama_for_question(
                    ollama_url=ollama_url,
                    ollama_model=ollama_model,
                    question=q_label,
                    kit=kit,
                )
                if draft:
                    try:
                        await el.fill(draft, timeout=ACTION_TIMEOUT_MS)
                        report.filled_fields.append(f"ollama_qa:{q_label[:40]}")
                        continue
                    except Exception:
                        pass
            report.unfilled_questions.append(q_label[:120])

    if screenshot_dir is not None:
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        shot = screenshot_dir / make_screenshot_filename(report.job_id, report.title)
        try:
            await page.screenshot(path=str(shot), full_page=True, timeout=SCREENSHOT_TIMEOUT_MS)
            report.screenshot_path = str(shot)
        except Exception as exc:
            logger.debug("Could not take screenshot: %s", redact_error_text(str(exc)))

    # Human-in-the-loop invariant: never click Submit here.
    return report


def summarize_reports(reports: list[FillReport]) -> dict[str, Any]:
    """Compute aggregate statistics across a browser_fill run."""
    total = len(reports)
    nav_errors = sum(1 for r in reports if r.error)
    resumes = sum(1 for r in reports if r.resume_uploaded)
    captchas = sum(1 for r in reports if r.captcha_detected)
    captchas_solved = sum(1 for r in reports if r.captcha_detected and r.captcha_solved)
    auth_walls = sum(1 for r in reports if r.auth_wall_detected)
    avg_fields = (
        round(sum(len(r.filled_fields) for r in reports) / total, 2) if total else 0.0
    )
    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_jobs": total,
        "jobs_with_errors": nav_errors,
        "resumes_uploaded": resumes,
        "captchas_detected": captchas,
        "captchas_solved": captchas_solved,
        "auth_walls_detected": auth_walls,
        "avg_filled_fields": avg_fields,
    }


def render_reports_markdown(reports: list[FillReport]) -> str:
    """Render a compact Markdown summary suitable for ``$GITHUB_STEP_SUMMARY``."""
    stats = summarize_reports(reports)
    lines = [
        "## JobApply Browser Fill Summary",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Jobs processed | {stats['total_jobs']} |",
        f"| Jobs with errors | {stats['jobs_with_errors']} |",
        f"| Avg fields filled | {stats['avg_filled_fields']} |",
        f"| Resumes uploaded | {stats['resumes_uploaded']} |",
        f"| CAPTCHAs detected / solved | {stats['captchas_detected']} / {stats['captchas_solved']} |",
        f"| Auth walls detected | {stats['auth_walls_detected']} |",
        "",
    ]
    if reports:
        lines.extend(
            [
                "| Job | ATS | Fields | Resume | CAPTCHA | Status |",
                "|---|---|---|---|---|---|",
            ]
        )
        for r in reports:
            job_label = f"{r.title or r.job_id} @ {r.company}".replace("|", "/")
            if r.captcha_detected:
                cap_str = f"solved ({r.captcha_solver_tier})" if r.captcha_solved else "unsolved"
            else:
                cap_str = "none"
            status = r.error_code if r.error_code != FillErrorCode.NONE.value else "ready_for_review"
            if r.error:
                status = f"{status}: {r.error[:60]}".replace("|", "/")
            lines.append(
                f"| {job_label} | `{r.ats}` | {len(r.filled_fields)} | "
                f"{'yes' if r.resume_uploaded else 'no'} | {cap_str} | `{status}` |"
            )
        lines.append("")
    return "\n".join(lines)


def write_run_artifacts(
    reports: list[FillReport],
    output_dir: Path,
    *,
    step_summary_path: str | Path = "",
) -> dict[str, str]:
    """Write ``fill_reports.json``, ``fill_summary.md``, and append ``$GITHUB_STEP_SUMMARY``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}

    json_path = output_dir / "fill_reports.json"
    payload = {
        "summary": summarize_reports(reports),
        "reports": [r.to_dict() for r in reports],
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    written["json"] = str(json_path)

    md_content = render_reports_markdown(reports)
    md_path = output_dir / "fill_summary.md"
    md_path.write_text(md_content, encoding="utf-8")
    written["markdown"] = str(md_path)

    summary_target = str(step_summary_path or os.getenv("GITHUB_STEP_SUMMARY") or "").strip()
    if summary_target:
        try:
            spath = Path(summary_target)
            spath.parent.mkdir(parents=True, exist_ok=True)
            with spath.open("a", encoding="utf-8") as fh:
                fh.write(md_content)
                fh.write("\n")
            written["step_summary"] = str(spath)
        except Exception as exc:
            logger.warning("Could not write GITHUB_STEP_SUMMARY: %s", redact_error_text(str(exc)))

    return written


async def record_submission(
    kit: dict[str, Any],
    *,
    tracker_path: Path,
    database_url: str = "",
) -> bool:
    """Mark job as applied in local tracker and Neon PostgreSQL (if configured)."""
    job_id = str(kit.get("job_id") or "")
    tracker = ApplicationTracker(tracker_path)
    if job_id:
        tracker.mark_applied(job_id)
        tracker.save()

    persisted = False
    db_url = (database_url or os.getenv("DATABASE_URL") or os.getenv("NEON_DATABASE_URL") or "").strip()
    if db_url:
        try:
            db = await Database.connect(db_url)
            try:
                persisted = await db.save_applied_job(
                    job_id=job_id,
                    title=str(kit.get("title") or "Untitled role"),
                    company=str(kit.get("company") or "Unknown company"),
                    job_url=str(kit.get("job_url") or kit.get("application_url") or ""),
                    apply_url=str(kit.get("application_url") or ""),
                    source=str(kit.get("source") or "browser_fill"),
                    status="applied",
                    job_snapshot={
                        "fit_score": kit.get("fit_score"),
                        "model_used": kit.get("model_used"),
                        "decision": kit.get("decision"),
                    },
                )
            finally:
                await db.close()
        except Exception as exc:
            logger.warning("Could not persist applied job to Neon: %s", redact_error_text(str(exc)))
    return persisted


async def run_browser_fill(
    *,
    kits_dir: Path,
    tracker_path: Path,
    kit_file: Path | None = None,
    resume_file: Path | None = None,
    screenshot_dir: Path | None = None,
    ollama_url: str = "",
    ollama_model: str = "qwen2.5:7b-instruct",
    headless: bool = False,
    dry_run: bool = False,
    interactive: bool = True,
    max_jobs: int = 5,
    database_url: str = "",
    write_artifacts: bool = True,
) -> list[FillReport]:
    """Open eligible kits in Playwright, fill fields, and pause for human submit."""
    cache_dir = screenshot_dir or kits_dir.parent / "browser_fill"
    kits = load_ready_kits(kits_dir, kit_file=kit_file)[: max(1, max_jobs)]
    if not kits:
        logger.info("No APPLY_READY kits found in %s.", kits_dir)
        if write_artifacts:
            write_run_artifacts([], cache_dir)
        return []

    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run: "
            "`uv pip install playwright && playwright install chromium`"
        ) from exc

    captcha_orchestrator = CaptchaOrchestrator()
    reports: list[FillReport] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        try:
            context = await browser.new_context()
            context.set_default_timeout(ACTION_TIMEOUT_MS)
            page = await context.new_page()

            for idx, kit in enumerate(kits, start=1):
                url = str(kit.get("application_url") or kit.get("job_url") or "")
                try:
                    fa = kit.get("form_answers") or {}
                    local_resume = await download_resume_if_needed(
                        str(fa.get("resume_url") or ""),
                        cache_dir,
                        local_override=resume_file,
                    )
                    print(
                        f"\n[{idx}/{len(kits)}] Opening: {kit.get('title')} @ {kit.get('company')} "
                        f"({detect_ats(url)})"
                    )
                    report = await fill_application_form(
                        page,
                        kit,
                        resume_path=local_resume,
                        screenshot_dir=cache_dir,
                        ollama_url=ollama_url,
                        ollama_model=ollama_model,
                        dry_run=dry_run,
                        captcha_orchestrator=captcha_orchestrator,
                    )
                except Exception as exc:
                    logger.warning(
                        "Job %s failed unexpectedly: %s",
                        kit.get("job_id"),
                        redact_error_text(str(exc)),
                    )
                    report = FillReport(
                        job_id=str(kit.get("job_id") or ""),
                        title=str(kit.get("title") or ""),
                        company=str(kit.get("company") or ""),
                        application_url=url,
                        ats=detect_ats(url),
                        error_code=FillErrorCode.UNEXPECTED_ERROR.value,
                        error=redact_error_text(f"Unhandled error: {exc}"),
                    )

                print(
                    f"  Filled: {len(report.filled_fields)} field(s) {report.filled_fields} | "
                    f"Resume uploaded: {report.resume_uploaded} | "
                    f"Cover letter: {report.cover_letter_filled}"
                )
                if report.captcha_detected:
                    if report.captcha_solved:
                        print(
                            f"  CAPTCHA solved automatically "
                            f"(tier={report.captcha_solver_tier})."
                        )
                    else:
                        print(
                            "  WARNING: CAPTCHA detected and could not be solved — "
                            "please solve it manually in the browser."
                        )
                if report.auth_wall_detected:
                    print("  WARNING: Sign-in/account wall detected — please log in manually in the browser.")
                if report.unfilled_questions:
                    print("  Unfilled custom questions to review:")
                    for q in report.unfilled_questions:
                        print(f"    - {q}")
                if report.screenshot_path:
                    print(f"  Screenshot saved: {report.screenshot_path}")

                # Human-in-the-loop submit gate: never prompt in headless/CI mode.
                if interactive and not headless and not dry_run and not report.error:
                    answer = input(
                        "  Review the form & click Submit manually. "
                        "Did you submit and want to record it as APPLIED? [y/N]: "
                    ).strip().casefold()
                    if answer in ("y", "yes"):
                        report.submitted_confirmed = True
                        report.database_persisted = await record_submission(
                            kit,
                            tracker_path=tracker_path,
                            database_url=database_url,
                        )
                        print(
                            f"  Recorded APPLIED (local tracker=True, neon={report.database_persisted})."
                        )
                reports.append(report)
        finally:
            await browser.close()

    if write_artifacts:
        write_run_artifacts(reports, cache_dir)
    return reports
