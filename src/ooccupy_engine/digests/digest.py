#!/usr/bin/env python3

"""Build stable, explainable job digest artifacts from scored job records.

This module applies an age-window filter (30 days by default, 50 max) before
scoring and bucketing :class:`JobRecord` instances against an optional
:class:`CandidateProfile`, then renders the ranked result into JSON, Markdown,
HTML, and CSV files. Each artifact is written independently so a failure in
one format never blocks the others.
"""
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-12"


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
                            DEFAULT_MAX_AGE_DAYS,
                            HTML_ARTIFACT_FILENAME,
                            JSON_ARTIFACT_FILENAME,
                            MARKDOWN_ARTIFACT_FILENAME)
from .digester     import filter_jobs_by_age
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
    """Produce a crash-proof descending sort key on (match_score, published_at).

    The returned tuple is intentionally **heterogeneous-free** (always
    ``(int, str)``) so Python 3 cannot raise ``TypeError`` when comparing two
    items with mismatched raw field types.

    Failure modes handled here:
        * ``item.match is None``          -> score defaults to ``-1`` (unscored bucket).
        * ``item.match.score is None``    -> ``int(None)`` raises ``TypeError``; caught -> ``-1``.
        * ``item.match.score`` non-int    -> ``int("abc")`` raises ``ValueError``; caught -> ``-1``.
        * ``item.job.published_at`` None  -> ``str(None or "")`` yields ``""``.

    Because :func:`build_digest` later calls ``items.sort(key=..., reverse=True)``,
    the *first* tuple element dominates ordering (higher scores bubble up), and
    the *second* element breaks ties lexicographically — for ISO-8601 timestamps
    that is equivalent to chronological order (newer jobs win ties).
    """
    try:
        score = int(getattr(item.match, "score", -1)) if item.match is not None else -1
    except (TypeError, ValueError):
        score = -1
    published_at = str(getattr(item.job, "published_at", "") or "")
    return (score, published_at)


# ==============================================================================
# Core Public Functions (Signatures Preserved)
# ==============================================================================
def build_digest(
    jobs:         Iterable[JobRecord],
    profile:      CandidateProfile | None,
    *,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
) -> DigestResult:
    """Score, bucket, and rank JobRecords against an optional CandidateProfile.

    Pipeline
    --------
    **Stage 0 — age window.** :func:`digester.filter_jobs_by_age` drops any
    record whose ``published_at`` is older than ``max_age_days``. Runs first so
    we never spend a score call on a job that is about to be dropped. Enforces
    the hard ceiling :data:`digconstants.HARD_MAX_AGE_DAYS` (50) — passing a
    value above that raises ``ValueError``.

    **Stage 1 — scoring (optional).** If a profile is supplied, run
    :func:`score_job(profile, job)`. A scoring failure is isolated per-record:
    the job degrades to ``match=None`` (unscored bucket) rather than aborting
    the whole digest.

    **Stage 2 — bucket classification.** Each surviving job is classified into
    STRONG / POSSIBLE / LOW / UNSCORED via :func:`classify_match_bucket` and
    the three scored-bucket counters are updated.

    **Stage 3 — ordering.** All :class:`DigestedJob` items are sorted
    descending by ``(match_score, published_at)`` via the crash-proof
    :func:`_digest_sort_key`.

    Parameters
    ----------
    jobs:
        Iterable of :class:`JobRecord`. ``None`` is tolerated (treated as empty).
    profile:
        Optional :class:`CandidateProfile`. When ``None``, no scoring is attempted
        and every job lands in the ``UNSCORED`` bucket.
    max_age_days:
        Keyword-only inclusion window. Defaults to
        :data:`digconstants.DEFAULT_MAX_AGE_DAYS` (30). Must be in
        ``[0, HARD_MAX_AGE_DAYS]`` inclusive.

    Returns
    -------
    DigestResult
        Frozen, sortable summary of the entire run including counts and the
        ``profile_available`` flag used downstream by the renderer (to decide
        whether the "Unscored jobs" section should appear).

    Raises
    ------
    ValueError
        If ``max_age_days`` is outside the allowed range — see
        :func:`digester.filter_jobs_by_age` for the exact check.
    """
    profile_available = profile is not None
    logger.info(
        "Building job digest (profile_available=%s, max_age_days=%d).",
        profile_available,
        max_age_days,
    )

    # --- Stage 0: age-window filter -------------------------------------------
    # Runs before scoring so we never waste a score call on a job we are about
    # to drop anyway.
    if jobs is None:
        jobs_iter: Iterable[JobRecord] = ()
        logger.warning("build_digest received None for jobs; returning empty DigestResult.")
    else:
        jobs_iter, age_skipped = filter_jobs_by_age(jobs, max_age_days=max_age_days)
        if age_skipped:
            logger.info(
                "Excluded %d job(s) older than %d day(s) from the digest.",
                age_skipped,
                max_age_days,
            )

    items:          list[DigestedJob] = list()
    strong_count:   int               = 0
    possible_count: int               = 0
    low_count:      int               = 0

    for job in jobs_iter:
        if job is None:
            continue

        # --- Stage 1: optional scoring with per-record failover --------------
        match: MatchResult | None = None
        if profile_available:
            if callable(score_job):
                try:
                    match = score_job(profile, job)
                except Exception as exc:
                    # Failover: degrade THIS record to unscored rather than
                    # aborting the whole digest. Other records are unaffected.
                    logger.warning(
                        "Scoring failed for job id=%r (%s); keeping job as unscored.",
                        getattr(job, "id", None),
                        exc,
                    )
                    match = None
            else:
                logger.error(
                    "score_job function is unavailable; degrading job id=%r to unscored.",
                    getattr(job, "id", None),
                )

        # --- Stage 2: bucket classification + tally --------------------------
        bucket = classify_match_bucket(match)
        if bucket == BUCKET_STRONG:
            strong_count += 1
        elif bucket == BUCKET_POSSIBLE:
            possible_count += 1
        elif bucket == BUCKET_LOW:
            low_count += 1
        # UNSCORED is intentionally NOT tallied into the three scored buckets;
        # it is derived as "total - scored" by the renderer if needed.

        items.append(DigestedJob(job=job, match=match, bucket=bucket))

    # --- Stage 3: deterministic ordering --------------------------------------
    # reverse=True with (score, published_at):
    #   higher score first; on ties, newer ISO timestamp first.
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
    """Render and persist JSON, Markdown, HTML, and CSV digest artifacts with per-format failover.

    Design notes
    ------------
    * **Per-format isolation.** Each renderer runs inside its own ``try/except``.
      A failure rendering HTML (for example) does not prevent the JSON, Markdown,
      or CSV artifacts from being written. The returned ``written`` dict reflects
      only formats that actually succeeded, so callers can assert on partial
      success.
    * **Encoding.** CSV is written as ``utf-8-sig`` so that spreadsheet apps on
      Windows detect UTF-8 correctly. All other formats use plain ``utf-8``.
    * **Directory creation.** ``mkdir(parents=True, exist_ok=True)`` makes the
      function idempotent and safe to call against nested temp directories.

    Parameters
    ----------
    result:
        The :class:`DigestResult` produced by :func:`build_digest`.
    output_dir:
        Target directory. Created if missing.

    Returns
    -------
    dict[str, Path]
        Mapping of format key (``"json"``, ``"markdown"``, ``"html"``, ``"csv"``)
        to the absolute :class:`Path` that was written. Missing keys indicate
        render-or-write failure for that format (already logged at ``ERROR``).
    """
    target_dir = Path(output_dir)
    logger.info("Writing digest artifacts to %s", target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    json_path     = target_dir / JSON_ARTIFACT_FILENAME
    markdown_path = target_dir / MARKDOWN_ARTIFACT_FILENAME
    html_path     = target_dir / HTML_ARTIFACT_FILENAME
    csv_path      = target_dir / CSV_ARTIFACT_FILENAME

    written: dict[str, Path] = dict()

    # Declarative spec table so adding a new format is a one-line change.
    # Each entry: (logical-key, output-path, renderer-callable, file-encoding).
    artifact_specs: tuple[tuple[str, Path, Any, str], ...] = (
        ("json",     json_path,     render_json_content,     "utf-8"),
        ("markdown", markdown_path, render_markdown_content, "utf-8"),
        ("html",     html_path,     render_html_content,     "utf-8"),
        ("csv",      csv_path,      render_csv_content,      "utf-8-sig"),
    )

    for key, path, renderer, encoding in artifact_specs:
        # Stage 1: render into memory (isolated per-format failure boundary)
        try:
            content = renderer(result)
        except Exception as exc:
            logger.error("Rendering failed for '%s' digest artifact: %s", key, exc)
            continue

        # Stage 2: persist to disk (write_text_artifact_safely has its own failover)
        saved_path = write_text_artifact_safely(
            target_path   = path,
            content       = content,
            artifact_name = key,
            encoding      = encoding,
        )
        if saved_path is not None:
            written[key] = saved_path

    logger.info(
        "Completed writing %d/%d digest artifacts: %s",
        len(written),
        len(artifact_specs),
        list(written.keys()),
    )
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
    from datetime    import timedelta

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

    def _mock_score_job(profile: Any, job: _MockJob) -> _MockMatch:
        if job.id == "job-broken":
            raise RuntimeError("Simulated scorer crash")
        if "Lead" in job.title:
            return _MockMatch(score=88, strengths=("Strong ML & LTR fit",), gaps=())
        if "Senior" in job.title:
            return _MockMatch(score=68, strengths=("Python & SQL match",), gaps=("Requires Spark",))
        return _MockMatch(score=45, strengths=(), gaps=("Junior scope",))

    score_job = deepcopy(_mock_score_job)  # type: ignore[assignment]

    # Relative-date helper so these tests do not rot as the wall clock advances.
    _NOW = datetime.now(UTC)
    def _iso_days_ago(days: int) -> str:
        return (_NOW - timedelta(days=days)).isoformat()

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
            published_at    = _iso_days_ago(3),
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
            published_at    = _iso_days_ago(4),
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
            published_at    = _iso_days_ago(5),
            url             = "https://example.com/jobs/3",
            apply_url       = None,
            description     = "Test failover on scorer exception.",
            raw_meta        = dict(),
        ),
    ]

    # 1. Test scored digest + failover on job-broken (all within default 30d)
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

    # 3. Test age-window filtering at the build_digest boundary
    stale_job = _MockJob(
        id              = "job-stale",
        title           = "Ancient Role",
        company         = "Old Co",
        location        = "Nowhere",
        is_remote       = True,
        salary_min      = None,
        salary_max      = None,
        salary_currency = None,
        source          = "test",
        published_at    = _iso_days_ago(90),       # well past the default 30d window
        url             = "https://example.com/jobs/stale",
        apply_url       = None,
        description     = "Should be dropped by the age filter.",
        raw_meta        = dict(),
    )

    aged = build_digest([*sample_jobs, stale_job], profile={"role": "Lead DS"})
    assert all(item.job.id != "job-stale" for item in aged.jobs)
    assert len(aged.jobs) == len(sample_jobs)   # only the three originals survive

    # 4. Default age is 30d; caller may widen to the 50d hard ceiling.
    five_days_short = _MockJob(
        id              = "job-40d",
        title           = "Forty-Day Role",
        company         = "Somewhere Co",
        location        = "Remote",
        is_remote       = True,
        salary_min      = None,
        salary_max      = None,
        salary_currency = None,
        source          = "test",
        published_at    = _iso_days_ago(40),
        url             = "https://example.com/jobs/40d",
        apply_url       = None,
        description     = "Inside the hard ceiling but past the default.",
        raw_meta        = dict(),
    )
    default_cut = build_digest([five_days_short], profile=None)
    assert len(default_cut.jobs) == 0                       # dropped by default 30d

    widened_cut = build_digest([five_days_short], profile=None, max_age_days=50)
    assert len(widened_cut.jobs) == 1                       # kept at 50d

    # 5. Ceiling enforcement at the public boundary.
    for bad in (-1, 51, 365):
        try:
            build_digest([], profile=None, max_age_days=bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"build_digest(max_age_days={bad}) should have raised")

    logger.info("All digest build, age-window, failover, and artifact rendering tests passed!")