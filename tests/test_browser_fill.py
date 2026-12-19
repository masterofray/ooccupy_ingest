#!/usr/bin/env python3
"""Unit tests for screening Q&A fields and browser_fill ATS helpers."""

from __future__ import annotations

import json
from pathlib import Path

from ooccupy_engine.jobapply.browser_fill import (
    detect_ats,
    load_ready_kits,
    match_field_value,
)


def test_detect_ats() -> None:
    assert detect_ats("https://boards.greenhouse.io/acme/jobs/12345") == "greenhouse"
    assert detect_ats("https://company.com/careers?gh_jid=9999") == "greenhouse"
    assert detect_ats("https://jobs.lever.co/acme/abc-123") == "lever"
    assert detect_ats("https://jobs.ashbyhq.com/acme/def-456") == "ashby"
    assert detect_ats("https://careers.example.com/apply") == "generic"


def test_match_field_value_standard_and_screening() -> None:
    fa = {
        "first_name": "Aryanto",
        "last_name": "Dandan",
        "full_name": "Aryanto Dandan",
        "email": "aryanto.dandan@gmail.com",
        "linkedin_url": "https://linkedin.com/in/aryanto",
        "requires_visa_sponsorship": True,
        "screening_qa": {
            "why_this_company": "I admire Acme's applied ML focus.",
            "relevant_project_impact": "Built reliable ML evaluation pipelines.",
        },
    }
    assert match_field_value("First Name *", fa) == ("first_name", "Aryanto")
    assert match_field_value("Email address", fa) == ("email", "aryanto.dandan@gmail.com")
    assert match_field_value("LinkedIn Profile", fa) == ("linkedin_url", "https://linkedin.com/in/aryanto")
    assert match_field_value("Will you now or in the future require visa sponsorship?", fa) == (
        "requires_visa_sponsorship",
        "Yes",
    )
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


def test_load_ready_kits_filters_apply_ready(tmp_path: Path) -> None:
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
    kits = load_ready_kits(tmp_path)
    assert len(kits) == 1
    assert kits[0]["job_id"] == "a1"
