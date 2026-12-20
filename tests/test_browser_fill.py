#!/usr/bin/env python3
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.1.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-20"
__modified__   = "2026-12-20"

"""Unit tests for screening Q&A fields, error handling, artifacts, and browser_fill helpers."""

import json
from pathlib import Path
from ooccupy_engine.jobapply.browser_fill import (
    FillErrorCode,
    FillReport,
    detect_ats,
    load_ready_kits,
    make_screenshot_filename,
    match_field_value,
    redact_error_text,
    render_reports_markdown,
    summarize_reports,
    write_run_artifacts,
)


def test_detect_ats() -> None:
    assert detect_ats("https://boards.greenhouse.io/acme/jobs/12345") == "greenhouse"
    # ATS identity is based on hostname only, never query-string hints.
    assert detect_ats("https://company.com/careers?gh_jid=9999") == "generic"
    assert detect_ats("https://jobs.lever.co/acme/abc-123") == "lever"
    assert detect_ats("https://jobs.ashbyhq.com/acme/def-456") == "ashby"
    assert detect_ats("https://careers.example.com/apply") == "generic"


def test_match_field_value_standard_and_screening() -> None:
    fa = {
        "first_name": "Aryanto",
        "last_name": "Dandan",
        "full_name": "Aryanto Dandan",
        "preferred_name": "Ary",
        "email": "aryanto.dandan@gmail.com",
        "linkedin_url": "https://linkedin.com/in/aryanto",
        "current_company": "Acme Corp",
        "current_title": "ML Engineer",
        "location": "Jakarta, Indonesia",
        "requires_visa_sponsorship": True,
        "screening_qa": {
            "why_this_company": "I admire Acme's applied ML focus.",
            "relevant_project_impact": "Built reliable ML evaluation pipelines.",
        },
    }
    assert match_field_value("First Name *", fa) == ("first_name", "Aryanto")
    assert match_field_value("Preferred Name", fa) == ("preferred_name", "Ary")
    assert match_field_value("Email address", fa) == ("email", "aryanto.dandan@gmail.com")
    assert match_field_value("LinkedIn Profile", fa) == ("linkedin_url", "https://linkedin.com/in/aryanto")
    assert match_field_value("Current Company", fa) == ("current_company", "Acme Corp")
    assert match_field_value("Current Title", fa) == ("current_title", "ML Engineer")
    # Visa/work-authorisation questions are never sourced from general profile keys.
    assert match_field_value("Will you now or in the future require visa sponsorship?", fa) == (None, "")
    assert match_field_value("Why do you want to join Acme?", fa) == (
        "screening_qa.why_this_company",
        "I admire Acme's applied ML focus.",
    )
    assert match_field_value("Tell us about a project you are proud of", fa) == (
        "screening_qa.relevant_project_impact",
        "Built reliable ML evaluation pipelines.",
    )
    assert match_field_value("Cover Letter", fa, cover_letter="Dear Hiring Team, ...") == (
        "cover_letter",
        "Dear Hiring Team, ...",
    )


def test_match_field_value_word_boundary_prevents_false_positives() -> None:
    fa = {
        "email": "aryanto@example.com",
        "location": "Jakarta",
        "screening_qa": {
            "relevant_project_impact": "Built pipelines.",
        },
    }
    assert match_field_value("Female", fa) == (None, "")
    assert match_field_value("Email Address", fa) == ("email", "aryanto@example.com")
    assert match_field_value("Project Manager Title", fa) == (None, "")


def test_load_ready_kits_filters_apply_ready_and_skips_bad_json(tmp_path: Path) -> None:
    (tmp_path / "001-ready.json").write_text(
        json.dumps(
            {
                "job_id": "a1",
                "title": "Senior Data Scientist",
                "decision": "APPLY_READY",
                "application_url": "https://boards.greenhouse.io/acme/jobs/1",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "002-review.json").write_text(
        json.dumps(
            {
                "job_id": "a2",
                "title": "ML Engineer",
                "decision": "NEEDS_REVIEW",
                "application_url": "https://jobs.lever.co/acme/2",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "003-broken.json").write_text("{not-json", encoding="utf-8")

    kits = load_ready_kits(tmp_path)
    assert len(kits) == 1
    assert kits[0]["job_id"] == "a1"


def test_redact_error_text_masks_credentials_and_truncates() -> None:
    raw = "Failed via http://alice:supersecret@proxy.example.com:8080/path"
    redacted = redact_error_text(raw)
    assert "supersecret" not in redacted
    assert "http://***:***@proxy.example.com:8080/path" in redacted

    long_err = "x" * 500
    clamped = redact_error_text(long_err, max_len=50)
    assert len(clamped) == 50
    assert clamped.endswith("...")


def test_make_screenshot_filename_includes_job_id() -> None:
    assert make_screenshot_filename("job-42", "Senior ML Engineer!") == (
        "before_submit_job-42_senior-ml-engineer.png"
    )
    assert make_screenshot_filename("", "Senior ML Engineer!") == (
        "before_submit_senior-ml-engineer.png"
    )


def test_write_run_artifacts_outputs_json_md_and_step_summary(tmp_path: Path) -> None:
    reports = [
        FillReport(
            job_id="a1",
            title="Senior Data Scientist",
            company="Acme",
            application_url="https://boards.greenhouse.io/acme/jobs/1",
            ats="greenhouse",
            filled_fields=["first_name", "email", "resume_file"],
            resume_uploaded=True,
        ),
        FillReport(
            job_id="a2",
            title="ML Engineer",
            company="Beta",
            application_url="https://jobs.lever.co/beta/2",
            ats="lever",
            captcha_detected=True,
            captcha_solved=False,
            error_code=FillErrorCode.CAPTCHA_UNSOLVED.value,
        ),
    ]
    out_dir = tmp_path / "artifacts"
    summary_file = tmp_path / "github_step_summary.md"

    stats = summarize_reports(reports)
    assert stats["total_jobs"] == 2
    assert stats["resumes_uploaded"] == 1
    assert stats["captchas_detected"] == 1
    assert stats["captchas_solved"] == 0

    written = write_run_artifacts(reports, out_dir, step_summary_path=summary_file)
    assert Path(written["json"]).is_file()
    assert Path(written["markdown"]).is_file()
    assert summary_file.is_file()

    payload = json.loads(Path(written["json"]).read_text(encoding="utf-8"))
    assert payload["summary"]["total_jobs"] == 2
    assert len(payload["reports"]) == 2

    md = render_reports_markdown(reports)
    assert "JobApply Browser Fill Summary" in md
    assert "Senior Data Scientist @ Acme" in md
    assert "captcha_unsolved" in md
    assert md in summary_file.read_text(encoding="utf-8")
