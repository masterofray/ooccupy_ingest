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

from ooccupy_engine.digests import digest_jobs, filter_recent_jobs
from ooccupy_engine.core import RawJob
from ooccupy_engine.utils import (
    canonicalize_url,
    normalize_company,
    redact_secrets,
    stable_job_id,
)


def test_url_canonicalization_removes_tracking_and_trailing_slashes() -> None:
    raw = "HTTPS://Jobs.Example.COM/openings/42/?utm_source=newsletter&gh_jid=99&team=data&fbclid=abc#apply"
    assert canonicalize_url(raw) == "https://jobs.example.com/openings/42?team=data"


def test_hash_is_stable_for_canonical_url() -> None:
    first = canonicalize_url("https://example.com/job/1/?utm_medium=rss")
    second = canonicalize_url("https://EXAMPLE.com/job/1")
    assert first == second
    assert stable_job_id(first) == stable_job_id(second)


def test_seven_day_key_matching_uses_normalized_company_and_title() -> None:
    existing = {("example analytics", "senior data scientist")}
    jobs = [
        RawJob("Senior Data Scientist", "Example Analytics LLC", "https://x.test/1", source="x"),
        RawJob("Data Engineer", "Example Analytics", "https://x.test/2", source="x"),
    ]
    remaining, skipped = filter_recent_jobs(jobs, existing)
    assert skipped == 1
    assert [job.title for job in remaining] == ["Data Engineer"]


def test_in_batch_deduplication_uses_both_company_title_and_id() -> None:
    raw = [
        RawJob("Data Engineer", "Acme Ltd", "https://jobs.test/a", source="feed-a"),
        RawJob("Data Engineer", "Acme Limited", "https://jobs.test/b", source="feed-b"),
        RawJob("Analytics Engineer", "Acme Ltd", "https://jobs.test/c", source="feed-c"),
    ]
    digested = digest_jobs(raw, {})
    assert len(digested) == 3
    assert {job.title_norm for job in digested} == {"data engineer", "analytics engineer"}
    assert len({job.source for job in digested if job.title_norm == "data engineer"}) == 2


def test_company_suffix_normalization_does_not_remove_middle_words() -> None:
    assert normalize_company("The Company Name, Inc.") == "the company name"
    assert normalize_company("Acme Pte. Ltd.") == "acme"


def test_error_redaction_removes_api_keys_from_urls() -> None:
    message = "request failed for https://jobs.example/api?api_key=secret123&limit=5"
    redacted = redact_secrets(message)
    assert "secret123" not in redacted
    assert "api_key=[REDACTED]" in redacted
    assert "limit=5" in redacted
