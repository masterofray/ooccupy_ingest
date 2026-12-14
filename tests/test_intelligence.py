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

import hashlib

from ooccupy_engine.search.filters import SearchFilters, filter_jobs
from ooccupy_engine.core import collapse_for_digest, find_cross_source_candidates, normalize_identity_location, role_fingerprint
from ooccupy_engine.search.matching import CandidateProfile
from ooccupy_engine.core import JobRecord
from ooccupy_engine.connector import apply_quality_assessments, assess_job_quality
from ooccupy_engine.search.salary import annualize_compensation, infer_salary_period, normalize_salary_period
from ooccupy_engine.search.search_plan import build_search_plan


def job(
    *, source: str = "feed-a", title: str = "Senior Data Scientist", location: str = "Remote",
    description: str = "Build production machine learning systems with Python and SQL. " * 8,
    quality_score: int = 80, match_score: int = 75, apply_url: str | None = "https://apply.test/1",
) -> JobRecord:
    item = JobRecord(
        id=hashlib.sha256(source.encode()).hexdigest()[:32],
        title=title, company="Acme Analytics", title_norm=title.casefold(), company_norm="acme analytics",
        url=f"https://jobs.test/{source}", apply_url=apply_url, location=location, is_remote=True,
        salary_min=100_000, salary_max=130_000, salary_currency="USD", salary_raw="$100k-$130k annually",
        tags=["python", "machine-learning"], description=description, match_score=match_score,
        source=source, raw_meta={}, published_at="2026-11-20T12:00:00Z", quality_score=quality_score,
    )
    item.role_fingerprint = role_fingerprint(item)
    return item


def test_salary_period_aliases_and_annualization_are_currency_safe() -> None:
    assert normalize_salary_period("per month") == "monthly"
    assert infer_salary_period("USD 5,000 - 7,000 per month") == "monthly"
    result = annualize_compensation(5_000, 7_000, "usd", "monthly")
    assert (result.minimum, result.maximum, result.currency) == (60_000, 84_000, "USD")
    unknown = annualize_compensation(5_000, 7_000, None, "monthly")
    assert unknown.minimum is None and unknown.currency is None


def test_quality_assessment_is_explainable_and_marks_critical_missing_fields() -> None:
    strong = job()
    weak = job(description="Brief role.", apply_url=None)
    assessment = assess_job_quality(strong)
    assert assessment.score >= 90
    report = apply_quality_assessments([strong, weak])
    assert strong.quality_score > weak.quality_score
    assert report["total"] == 2
    assert report["by_source"]["feed-a"]["quality_valid_count"] == 2
    assert "missing_or_short_description" in weak.quality_flags


def test_cross_source_identity_is_review_only_and_digest_collapses_to_best_quality() -> None:
    first = job(source="feed-a", quality_score=60, apply_url=None)
    second = job(source="feed-b", quality_score=95)
    candidates = find_cross_source_candidates([first, second])
    assert len(candidates) == 1
    assert candidates[0].confidence >= 90
    selected = collapse_for_digest([first, second])
    assert selected == [second]


def test_cross_source_identity_does_not_match_different_location() -> None:
    first = job(source="feed-a", location="Remote - United States")
    second = job(source="feed-b", location="Berlin, Germany")
    assert find_cross_source_candidates([first, second]) == []


def test_search_filters_compose_score_quality_remote_and_blocklist() -> None:
    eligible = job()
    low_quality = job(source="feed-c", quality_score=20)
    blocked = job(source="feed-d")
    blocked.company_norm = "blacklisted corp"
    result = filter_jobs(
        [eligible, low_quality, blocked],
        SearchFilters(minimum_score=70, minimum_quality=70, remote_only=True, blocked_companies=("blacklisted corp",)),
    )
    assert result == [eligible]


def test_search_plan_uses_profile_titles_skills_and_candidate_location() -> None:
    profile = CandidateProfile(
        anchor_skill="Python", target_titles=("Senior Data Scientist",),
        primary_skills=("SQL", "Machine Learning"), location="Jayapura", country="Indonesia",
    )
    plan = build_search_plan(profile, locations=(profile.location, profile.country), max_queries=10)
    assert any("Senior Data Scientist" in item.query for item in plan)
    assert any("Indonesia" in item.query for item in plan)


def test_remote_scope_aliases_normalize_without_duplicating_remote_token() -> None:
    assert normalize_identity_location("Remote - Worldwide") == "remote"
    assert normalize_identity_location("Remote - United States") == "remote united states"


def test_job_record_validates_structured_compensation_and_remote_type() -> None:
    item = job()
    item.salary_period = "monthly"
    item.salary_min_annualized = 80_000
    item.salary_max_annualized = 100_000
    item.remote_type = "fully_remote"
    try:
        item.remote_type = "work-from-anywhere-ish"
    except ValueError:
        pass
    else:
        raise AssertionError("invalid remote_type should be rejected")
