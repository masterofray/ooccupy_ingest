"""Explainable job-record quality assessment and source-level quality telemetry."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Iterable

from ooccupy_engine.models import JobRecord


@dataclass(slots=True, frozen=True)
class QualityAssessment:
    score: int
    flags: tuple[str, ...]
    critical: bool

    def to_payload(self) -> dict[str, Any]:
        return {"score": self.score, "flags": list(self.flags), "critical": self.critical}


def assess_job_quality(job: JobRecord) -> QualityAssessment:
    """Score completeness and consistency; do not mistake missing optional data for invalidity."""
    score = 0
    flags: list[str] = []
    if job.title.strip():
        score += 18
    else:
        flags.append("missing_title")
    if job.company.strip() and job.company_norm not in {"unknown", "n a", "n/a"}:
        score += 18
    else:
        flags.append("missing_or_unknown_company")
    if job.url.startswith(("https://", "http://")):
        score += 18
    else:
        flags.append("invalid_job_url")
    description_length = len(job.description.strip())
    if description_length >= 500:
        score += 18
    elif description_length >= 160:
        score += 13
    elif description_length >= 40:
        score += 8
        flags.append("short_description")
    else:
        flags.append("missing_or_short_description")
    if job.published_at:
        score += 8
    else:
        flags.append("missing_published_at")
    if job.location and job.location.casefold() not in {"unspecified", "unknown"}:
        score += 7
    else:
        flags.append("missing_location")
    if job.apply_url:
        score += 7
    else:
        flags.append("missing_direct_apply_url")
    if job.tags:
        score += 4
    else:
        flags.append("no_extracted_tags")
    if job.salary_min is not None or job.salary_max is not None:
        score += 5
        if not job.salary_currency:
            flags.append("salary_currency_unknown")
    elif job.salary_raw:
        flags.append("salary_parse_incomplete")
    critical = "missing_title" in flags or "invalid_job_url" in flags
    return QualityAssessment(min(100, score), tuple(flags), critical)


def apply_quality_assessments(jobs: Iterable[JobRecord]) -> dict[str, Any]:
    """Attach per-job quality metadata and return compact per-source diagnostics."""
    materialized = list(jobs)
    groups: dict[str, list[QualityAssessment]] = defaultdict(list)
    issue_counts: dict[str, Counter[str]] = defaultdict(Counter)
    for job in materialized:
        assessment = assess_job_quality(job)
        job.quality_score = assessment.score
        job.quality_flags = list(assessment.flags)
        job.raw_meta["quality"] = assessment.to_payload()
        groups[job.source].append(assessment)
        issue_counts[job.source].update(assessment.flags)

    by_source: dict[str, dict[str, Any]] = {}
    for source, assessments in groups.items():
        scores = [item.score for item in assessments]
        source_jobs = [job for job in materialized if job.source == source]
        source_keys = sorted({
            str(key)
            for job in source_jobs
            for key in (job.raw_meta.get("source_payload_keys", []) if isinstance(job.raw_meta, dict) else [])
            if isinstance(key, str)
        })
        schema_material = json.dumps(source_keys or ["normalized-record"], separators=(",", ":"))
        by_source[source] = {
            "quality_assessed_count": len(assessments),
            "quality_valid_count": sum(not item.critical for item in assessments),
            "quality_rejected_count": sum(item.critical for item in assessments),
            "quality_avg_score": round(sum(scores) / len(scores), 2),
            "quality_issue_counts": dict(issue_counts[source]),
            "schema_signature": hashlib.sha256(schema_material.encode()).hexdigest(),
        }
    return {"total": sum(len(items) for items in groups.values()), "by_source": by_source}
