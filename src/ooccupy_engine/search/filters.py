"""Reusable search filters inspired by JobFunnel's declarative filter workflow."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Iterable

from ooccupy_engine.models import JobRecord


@dataclass(slots=True, frozen=True)
class SearchFilters:
    minimum_score: int = 0
    minimum_quality: int = 0
    remote_only: bool = False
    max_age_days: int | None = None
    include_tags: tuple[str, ...] = ()
    exclude_tags: tuple[str, ...] = ()
    blocked_companies: tuple[str, ...] = ()
    allowed_sources: tuple[str, ...] = ()
    keywords_any: tuple[str, ...] = ()
    keywords_none: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not 0 <= self.minimum_score <= 100:
            raise ValueError("minimum_score must be between 0 and 100")
        if not 0 <= self.minimum_quality <= 100:
            raise ValueError("minimum_quality must be between 0 and 100")
        if self.max_age_days is not None and self.max_age_days < 0:
            raise ValueError("max_age_days must be non-negative")


def filter_jobs(
    jobs: Iterable[JobRecord], filters: SearchFilters, *, now: datetime | None = None,
) -> list[JobRecord]:
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    cutoff = current.astimezone(UTC) - timedelta(days=filters.max_age_days) if filters.max_age_days is not None else None
    blocked = {item.casefold().strip() for item in filters.blocked_companies}
    include_tags = {item.casefold().strip() for item in filters.include_tags}
    exclude_tags = {item.casefold().strip() for item in filters.exclude_tags}
    sources = {item.casefold().strip() for item in filters.allowed_sources}
    any_terms = tuple(item.casefold().strip() for item in filters.keywords_any if item.strip())
    none_terms = tuple(item.casefold().strip() for item in filters.keywords_none if item.strip())
    kept: list[JobRecord] = list()
    for job in jobs:
        if job.match_score < filters.minimum_score or job.quality_score < filters.minimum_quality:
            continue
        if filters.remote_only and not job.is_remote:
            continue
        if job.company_norm in blocked:
            continue
        if sources and job.source.casefold() not in sources:
            continue
        job_tags = {item.casefold() for item in job.tags}
        if include_tags and not include_tags.issubset(job_tags):
            continue
        if exclude_tags.intersection(job_tags):
            continue
        text = f"{job.title} {job.company} {job.description}".casefold()
        if any_terms and not any(term in text for term in any_terms):
            continue
        if any(term in text for term in none_terms):
            continue
        if cutoff is not None:
            try:
                published = datetime.fromisoformat(job.published_at.replace("Z", "+00:00"))
                if published.tzinfo is None or published < cutoff:
                    continue
            except ValueError:
                continue
        kept.append(job)
    return kept
