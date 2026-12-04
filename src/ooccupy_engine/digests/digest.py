#!/usr/bin/env python3

"""Build stable, explainable job digest artifacts from scored job records."""
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.1.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-01"


from pathlib  import Path
from datetime import UTC, datetime
from typing   import Any, Iterable

from ..configs      import logger
from ..core         import JobRecord
from ..search       import CandidateProfile, MatchResult, score_job
from .digconstants  import (BUCKET_LOW,
                            BUCKET_POSSIBLE,
                            BUCKET_STRONG,
                            BUCKET_UNSCORED,
                            CSV_ARTIFACT_FILENAME,
                            HTML_ARTIFACT_FILENAME,
                            JSON_ARTIFACT_FILENAME,
                            MARKDOWN_ARTIFACT_FILENAME)
from .digmodels     import DigestedJob, DigestResult, classify_match_bucket
from .renderers     import (render_csv_content,
                            render_html_content,
                            render_json_content,
                            render_markdown_content,
                            write_text_artifact_safely)


# ==============================================================================
# Internal Sorting Helper
# ==============================================================================
def _digest_sort_key(item: DigestedJob) -> tuple[int, str]:
    """Produce a crash-proof descending sort key on (match_score, published_at)."""
    try:
        score = int(getattr(item.match, "score", -1)) if item.match is not None else -1
    except (TypeError, ValueError):
        score = -1
    published_at = str(getattr(item.job, "published_at", "") or "")
    return (score, published_at)


# ==============================================================================
# Core Public Functions (Signatures Preserved)
# ==============================================================================
def build_digest(jobs: Iterable[JobRecord], profile: CandidateProfile | None) -> DigestResult:
    """Score, bucket, and rank JobRecords against an optional CandidateProfile."""
    profile_available = profile is not None
    logger.info("Building job digest (profile_available=%s).", profile_available)

    items:          list[DigestedJob] = list()
    strong_count:   int               = 0
    possible_count: int               = 0
    low_count:      int               = 0

    if jobs is None:
        logger.warning("build_digest received None for jobs; returning empty DigestResult.")
        jobs_iter: Iterable[JobRecord] = ()
    else:
        jobs_iter = jobs

    for job in jobs_iter:
        if job is None:
            continue

        match: MatchResult | None = None
        if profile_available:
            if callable(score_job):
                try:
                    match = score_job(profile, job)
                except Exception as exc:
                    # Failover: degrade this record to unscored rather than aborting the whole digest
                    logger.warning(
                        "Scoring failed for job id=%r (%s); keeping job as unscored.",
                        getattr(job, "id", None),
                        exc,
                    )
                    match = None
            else:
                logger.error("score_job function is unavailable; degrading job id=%r to unscored.", getattr(job, "id", None))

        bucket = classify_match_bucket(match)
        if bucket == BUCKET_STRONG:
            strong_count += 1
        elif bucket == BUCKET_POSSIBLE:
            possible_count += 1
        elif bucket == BUCKET_LOW:
            low_count += 1

        items.append(DigestedJob(job=job, match=match, bucket=bucket))

    items.sort(key=_digest_sort_key, reverse=True)

    result = DigestResult(
        generated_at      = datetime.now(UTC).isoformat(),
        jobs              = tuple(items),
        strong_matches    = strong_count,
        possible_matches  = possible_count,
        low_matches       = low_count,
        profile_available = profile_available,
    )
    logger.info("Digest built: %s", result.summary)
    return result


def write_digest_artifacts(result: DigestResult, output_dir: Path) -> dict[str, Path]:
    """Render and persist JSON, Markdown, HTML, and CSV digest artifacts with per-format failover."""
    target_dir = Path(output_dir)
    logger.info("Writing digest artifacts to %s", target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    json_path     = target_dir / JSON_ARTIFACT_FILENAME
    markdown_path = target_dir / MARKDOWN_ARTIFACT_FILENAME
    html_path     = target_dir / HTML_ARTIFACT_FILENAME
    csv_path      = target_dir / CSV_ARTIFACT_FILENAME

    written: dict[str, Path] = dict()

    # Render and write each format independently so one failure does not block others
    artifact_specs: tuple[tuple[str, Path, Any, str], ...] = (
        ("json",     json_path,     render_json_content,     "utf-8"),
        ("markdown", markdown_path, render_markdown_content, "utf-8"),
        ("html",     html_path,     render_html_content,     "utf-8"),
        ("csv",      csv_path,      render_csv_content,      "utf-8-sig"),
    )

    for key, path, renderer, encoding in artifact_specs:
        try:
            content = renderer(result)
        except Exception as exc:
            logger.error("Rendering failed for '%s' digest artifact: %s", key, exc)
            continue

        saved_path = write_text_artifact_safely(
            target_path   = path,
            content       = content,
            artifact_name = key,
            encoding      = encoding,
        )
        if saved_path is not None:
            written[key] = saved_path

    logger.info("Completed writing %d/%d digest artifacts: %s", len(written), len(artifact_specs), list(written.keys()))
    return written

__all__ = ["DigestedJob",
           "DigestResult",
           "build_digest",
           "write_digest_artifacts"]


# ==============================================================================
# Standalone Test Suite
# ==============================================================================
if __name__ == "__main__":
    import json
    import tempfile
    from copy import deepcopy
    from dataclasses import dataclass

    @dataclass(slots=True, frozen=True)
    class _MockJob:
        id:              str
        title:           str
        company:         str
        location:        str
        is_remote:       bool
        salary_min:      int | None
        salary_max:      int | None
        salary_currency: str | None
        source:          str
        published_at:    str
        url:             str
        apply_url:       str | None
        description:     str
        raw_meta:        dict[str, Any]

        def to_payload(self) -> dict[str, Any]:
            return {
                "id":              self.id,
                "title":           self.title,
                "company":         self.company,
                "location":        self.location,
                "is_remote":       self.is_remote,
                "salary_min":      self.salary_min,
                "salary_max":      self.salary_max,
                "salary_currency": self.salary_currency,
                "source":          self.source,
                "published_at":    self.published_at,
                "url":             self.url,
                "apply_url":       self.apply_url,
                "description":     self.description,
                "raw_meta":        self.raw_meta,
            }

    @dataclass(slots=True, frozen=True)
    class _MockMatch:
        score:     int
        strengths: tuple[str, ...]
        gaps:      tuple[str, ...]

        def to_payload(self) -> dict[str, Any]:
            return {
                "score":     self.score,
                "strengths": list(self.strengths),
                "gaps":      list(self.gaps),
            }

    # Inject mock scorer for standalone execution
    def _mock_score_job(profile: Any, job: _MockJob) -> _MockMatch:
        if job.id == "job-broken":
            raise RuntimeError("Simulated scorer crash")
        if "Lead" in job.title:
            return _MockMatch(score=88, strengths=("Strong ML & LTR fit",), gaps=())
        if "Senior" in job.title:
            return _MockMatch(score=68, strengths=("Python & SQL match",), gaps=("Requires Spark",))
        return _MockMatch(score=45, strengths=(), gaps=("Junior scope",))

    score_job = deepcopy(_mock_score_job)  # type: ignore[assignment]

    sample_jobs = [
        _MockJob(
            id              = "job-1",
            title           = "Lead Data Scientist",
            company         = "Acme AI",
            location        = "Remote",
            is_remote       = True,
            salary_min      = 150000,
            salary_max      = 180000,
            salary_currency = "USD",
            source          = "greenhouse",
            published_at    = "2026-11-29T09:00:00Z",
            url             = "https://example.com/jobs/1",
            apply_url       = "https://example.com/jobs/1/apply",
            description     = "Lead recommendation engine & LTR architecture.",
            raw_meta        = {"ooccupy_source": {"attribution": {"name": "Greenhouse Board", "url": "https://boards.greenhouse.io/acme"}}},
        ),
        _MockJob(
            id              = "job-2",
            title           = "=Senior ML Engineer",  # Tests CSV formula-injection guard
            company         = "Beta Corp",
            location        = "Remote Worldwide",
            is_remote       = True,
            salary_min      = 120000,
            salary_max      = 140000,
            salary_currency = "USD",
            source          = "lever",
            published_at    = "2026-11-28T09:00:00Z",
            url             = "https://example.com/jobs/2",
            apply_url       = None,
            description     = "Build ranking pipelines.",
            raw_meta        = dict(),
        ),
        _MockJob(
            id              = "job-broken",
            title           = "Corrupted Role",
            company         = "Gamma Inc",
            location        = "Remote",
            is_remote       = True,
            salary_min      = None,
            salary_max      = None,
            salary_currency = None,
            source          = "unknown",
            published_at    = "2026-11-27T09:00:00Z",
            url             = "https://example.com/jobs/3",
            apply_url       = None,
            description     = "Test failover on scorer exception.",
            raw_meta        = dict(),
        ),
    ]

    # 1. Test scored digest + failover on job-broken
    scored_digest = build_digest(sample_jobs, profile={"role": "Lead DS"})
    assert scored_digest.strong_matches   == 1
    assert scored_digest.possible_matches == 1
    assert scored_digest.low_matches      == 0
    assert scored_digest.jobs[-1].bucket  == BUCKET_UNSCORED  # job-broken degraded gracefully

    with tempfile.TemporaryDirectory() as tmp_dir:
        artifacts = write_digest_artifacts(scored_digest, Path(tmp_dir))
        assert set(artifacts.keys()) == {"json", "markdown", "html", "csv"}

        parsed_json = json.loads(artifacts["json"].read_text(encoding="utf-8"))
        assert parsed_json["counts"]["strong"] == 1

        csv_text = artifacts["csv"].read_text(encoding="utf-8-sig")
        assert "'=Senior ML Engineer" in csv_text  # Formula injection escaped

    # 2. Test unscored digest (no duplicate '## Unscored jobs' heading in Markdown)
    unscored_digest = build_digest(sample_jobs, profile=None)
    assert unscored_digest.profile_available is False
    with tempfile.TemporaryDirectory() as tmp_dir:
        unscored_artifacts = write_digest_artifacts(unscored_digest, Path(tmp_dir))
        md_text = unscored_artifacts["markdown"].read_text(encoding="utf-8")
        assert md_text.count("## Unscored jobs") == 1

    logger.info("All digest build, failover, and artifact rendering tests passed!")
