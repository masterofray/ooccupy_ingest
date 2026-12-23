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

from ooccupy_engine.digests import digest_jobs
from ooccupy_engine.search.matching import CandidateProfile, score_job
from ooccupy_engine.core import JobRecord, RawJob


def _job(
    *,
    title: str = "Senior Data Scientist",
    description: str = "Remote role using Python, SQL, machine learning. USD 120k-150k.",
    location: str = "Remote",
    employment_type: str | None = "full-time",
) -> JobRecord:
    jobs = digest_jobs(
        [RawJob(
            title=title,
            company="Example Analytics Inc.",
            url="https://jobs.example.test/role/1",
            description=description,
            location=location,
            source="test",
            published_at="2026-11-20T00:00:00Z",
        )],
        {},
    )
    assert len(jobs) == 1
    job = jobs[0]
    job.employment_type = employment_type
    return job


def test_explainable_score_rewards_primary_skills_and_title_alignment() -> None:
    profile = CandidateProfile.from_mapping({
        "anchor_skill": "Python",
        "primary_skills": ["SQL", "machine learning"],
        "secondary_skills": ["Airflow"],
        "target_titles": ["Senior Data Scientist"],
        "seniority": "senior",
        "country": "Indonesia",
        "preferences": {"remote_policy": "anywhere"},
    })
    result = score_job(profile, _job())

    assert result.score >= 80
    assert result.breakdown["skills"] == 88
    assert "Python" in result.matched_skills
    assert "Airflow" in result.missing_skills
    assert result.strengths
    assert result.blockers == ()


def test_hard_location_and_employment_blockers_cap_score() -> None:
    profile = CandidateProfile.from_mapping({
        "primary_skills": ["Python"],
        "target_titles": ["Data Scientist"],
        "location": "Jakarta",
        "country": "Indonesia",
        "preferences": {
            "remote_policy": "onsite_only",
            "allowed_employment_types": ["contract"],
        },
    })
    job = _job(location="Remote", employment_type="full-time")
    result = score_job(profile, job)

    assert result.score <= 49
    assert len(result.blockers) == 2
    assert any("onsite-only" in blocker for blocker in result.blockers)
    assert any("Employment type" in blocker for blocker in result.blockers)


def test_salary_currency_mismatch_is_explained_without_fx_conversion() -> None:
    profile = CandidateProfile.from_mapping({
        "salary_expectation": {"minimum": 100_000, "currency": "IDR"},
    })
    result = score_job(profile, _job())

    assert any("no conversion was applied" in gap for gap in result.gaps)
    assert "blockers" in result.to_payload()


def test_multitoken_skill_matching_ignores_terminal_punctuation() -> None:
    profile = CandidateProfile.from_mapping({"primary_skills": ["machine learning.", "C++"]})
    job = _job(description="Build machine learning. systems and C++ services.")
    result = score_job(profile, job)

    assert "machine learning." in result.matched_skills
    assert "C++" in result.matched_skills


def test_country_remote_policy_respects_allowlist() -> None:
    profile = CandidateProfile.from_mapping({
        "country": "Indonesia",
        "preferences": {"remote_policy": "country", "allowed_countries": ["Singapore"]},
    })
    allowed = _job(description="Remote role open to candidates in Singapore.")
    restricted = _job(description="Remote role for US residents only.")

    assert score_job(profile, allowed).breakdown["location"] == 100
    assert score_job(profile, restricted).score <= 49


def test_explicit_remote_geography_is_a_blocker_when_candidate_country_is_unknown() -> None:
    profile = CandidateProfile.from_mapping({
        "primary_skills": ["Python"],
        "preferences": {"remote_policy": "anywhere"},
    })
    job = _job(description="Remote position. Must be located in the United States.")
    result = score_job(profile, job)

    assert result.score <= 49
    assert any("cannot be verified" in blocker for blocker in result.blockers)


def test_employment_type_aliases_are_normalized_before_comparison() -> None:
    profile = CandidateProfile.from_mapping({
        "preferences": {"allowed_employment_types": ["full-time"]},
    })
    result = score_job(profile, _job(employment_type="full_time"))

    assert result.blockers == ()


def test_structured_country_restriction_matches_candidate_iso_code() -> None:
    profile = CandidateProfile.from_mapping({
        "country": "Indonesia",
        "preferences": {"remote_policy": "country"},
    })
    job = _job()
    job.raw_meta = {"candidate_country_codes": ["ID"], "candidate_locations": [{"alpha2": "ID"}]}
    result = score_job(profile, job)
    assert result.breakdown["location"] == 100
    assert result.blockers == ()


def test_structured_country_restriction_blocks_ineligible_candidate() -> None:
    profile = CandidateProfile.from_mapping({
        "country": "Indonesia",
        "preferences": {"remote_policy": "country"},
    })
    job = _job()
    job.raw_meta = {"candidate_country_codes": ["US", "CA"]}
    result = score_job(profile, job)
    assert result.score <= 49
    assert any("restricted to CA, US" in blocker for blocker in result.blockers)


def test_timezone_overlap_and_strict_timezone_blocker() -> None:
    job = _job()
    job.raw_meta = {"timezone_restrictions": ["UTC+8", "UTC+9"], "timezone_open": False}
    matching = CandidateProfile.from_mapping({"preferences": {"timezone_utc_offsets": [9]}})
    mismatch = CandidateProfile.from_mapping({"preferences": {"timezone_utc_offsets": [-5], "strict_timezone": True}})

    assert score_job(matching, job).breakdown["timezone"] == 100
    rejected = score_job(mismatch, job)
    assert rejected.breakdown["timezone"] == 0
    assert rejected.score <= 49
    assert any("does not overlap" in blocker for blocker in rejected.blockers)


def test_salary_period_mismatch_does_not_compare_unlike_values() -> None:
    job = _job(description="Remote role using Python and SQL. USD 80 per hour.")
    job.raw_meta = {"salary_period": "hourly"}
    profile = CandidateProfile.from_mapping({"salary_expectation": {"minimum": 100_000, "currency": "USD", "period": "annual"}})
    result = score_job(profile, job)
    assert result.breakdown["salary"] == 65
    assert any("Salary period differs" in gap for gap in result.gaps)


def test_include_tags_are_alternatives_not_all_required() -> None:
    from ooccupy_engine.search.filters import SearchFilters, filter_jobs

    job = _job(description="Fully remote machine learning role using Python.")
    job.tags = ["machine-learning"]
    filters = SearchFilters(
        include_tags=("data-science", "machine-learning", "data-engineering"),
        remote_only=True,
        fully_remote_only=True,
        allowed_sources=("test",),
    )

    assert filter_jobs([job], filters) == [job]


def test_eligible_country_filter_rejects_explicit_non_indonesia_restrictions_but_keeps_unknown_for_review() -> None:
    from ooccupy_engine.search.filters import SearchFilters, filter_jobs

    eligible = _job()
    eligible.raw_meta = {"candidate_country_codes": ["ID"]}
    worldwide = _job()
    worldwide.raw_meta = {"worldwide_eligibility": True}
    restricted = _job()
    restricted.raw_meta = {"candidate_country_codes": ["US", "CA"]}
    unknown = _job()

    filters = SearchFilters(eligible_country_code="ID", allowed_sources=("test",))
    assert filter_jobs([eligible, worldwide, restricted, unknown], filters) == [
        eligible, worldwide, unknown,
    ]
