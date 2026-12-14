#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.3.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-14"

from ooccupy_engine.digests import digest_jobs, extract_salary
from ooccupy_engine.core import RawJob
from ooccupy_engine.utils import clean_html


def test_html_sanitization_removes_scripts_styles_and_decodes_entities() -> None:
    value = "<div>Senior&nbsp;Data <strong>Scientist</strong></div><script>alert(1)</script><style>.x{}</style>"
    cleaned = clean_html(value)
    assert cleaned == "Senior Data Scientist"
    assert "alert" not in cleaned
    assert ".x" not in cleaned


def test_digester_normalizes_fields_extracts_tags_salary_and_remote_flag() -> None:
    raw = RawJob(
        title="Senior Data Scientist",
        company="Example Analytics, Inc.",
        url="https://jobs.example.com/openings/123/?utm_source=feed",
        description="<p>Remote role. Python, SQL, machine learning. Salary: USD 120k - 150k.</p>",
        source="test-feed",
        published_at="2026-11-20T12:30:00Z",
    )
    jobs = digest_jobs(
        [raw],
        {
            "python": ["python"],
            "machine-learning": ["machine learning"],
        },
    )
    assert len(jobs) == 1
    job = jobs[0]
    assert job.company_norm == "example analytics"
    assert job.title_norm == "senior data scientist"
    assert job.url == "https://jobs.example.com/openings/123"
    assert job.is_remote is True
    assert job.salary_min == 120_000
    assert job.salary_max == 150_000
    assert job.salary_currency == "USD"
    assert job.tags == ["machine-learning", "python"]
    assert "<p>" not in job.description
    assert len(job.id) == 32


def test_salary_extraction_handles_single_values_and_currency_symbols() -> None:
    assert extract_salary("Compensation is €85k annually.")[:3] == (85_000, 85_000, "EUR")


def test_tag_matching_uses_word_boundaries_for_short_keywords() -> None:
    raw = RawJob(
        title="HTML Developer",
        company="Example Labs",
        url="https://jobs.example.com/html-developer",
        description="Build HTML interfaces.",
        source="test-feed",
    )
    jobs = digest_jobs([raw], {"machine-learning": ["ml"], "frontend": ["html"]})
    assert len(jobs) == 1
    assert jobs[0].tags == ["frontend"]


def test_content_fingerprint_includes_company_to_avoid_cross_employer_false_duplicates() -> None:
    shared = "Work on distributed data platforms using SQL and Python."
    jobs = digest_jobs(
        [
            RawJob(
                title="Data Engineer",
                company="Northwind Analytics",
                url="https://jobs.example.test/northwind/role",
                description=shared,
                source="test",
            ),
            RawJob(
                title="Data Engineer",
                company="Contoso Data",
                url="https://jobs.example.test/contoso/role",
                description=shared,
                source="test",
            ),
        ],
        {},
    )

    assert len(jobs) == 2
    assert jobs[0].content_hash != jobs[1].content_hash


def test_remote_first_source_is_classified_remote_even_without_keyword_in_description() -> None:
    raw = RawJob(
        title="Senior Machine Learning Scientist",
        company="Acme AI",
        url="https://himalayas.app/jobs/role-42",
        description="Build production models with Python and PyTorch.",
        source="himalayas",
        raw_meta={
            "ooccupy_source": {"remote_scope": "worldwide_and_country_restricted"},
            "candidate_country_codes": ["ID", "SG"],
            "timezone_restrictions": ["UTC+7", "UTC+8", "UTC+9"],
            "salary_period": "annual",
        },
    )
    jobs = digest_jobs([raw], {})
    assert len(jobs) == 1
    assert jobs[0].is_remote is True
    assert jobs[0].raw_meta["remote_type"] == "fully_remote"
    assert jobs[0].raw_meta["candidate_country_codes"] == ["ID", "SG"]
    assert jobs[0].raw_meta["timezone_restrictions"] == ["UTC+7", "UTC+8", "UTC+9"]
    assert jobs[0].raw_meta["salary_period"] == "annual"
