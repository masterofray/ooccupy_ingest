"""Conservative cross-source role identity signals.

This module proposes duplicate candidates; it never silently merges listings.
The DB remains the authority for the seven-day company/title suppression rule.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Iterable

from ooccupy_engine.models import JobRecord


def normalize_identity_location(value: str) -> str:
    """Normalize broad remote labels while preserving meaningful country/city terms."""
    tokens = re.findall(r"[a-z0-9]+", value.casefold())
    remote_terms = {"remote", "worldwide", "anywhere", "distributed"}
    normalized: list[str] = []
    for token in tokens:
        mapped = "remote" if token in remote_terms else token
        if mapped == "remote" and mapped in normalized:
            continue
        normalized.append(mapped)
    return " ".join(normalized)


def role_fingerprint(job: JobRecord) -> str:
    """Build a deterministic identity key that includes location and employment type."""
    material = "\n".join((
        job.company_norm,
        job.title_norm,
        normalize_identity_location(job.location),
        (job.employment_type or "").casefold().replace("-", "_"),
    ))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass(slots=True, frozen=True)
class DuplicateCandidate:
    left_job_id: str
    right_job_id: str
    confidence: int
    reasons: tuple[str, ...]


def _ratio(left: str, right: str) -> float:
    return SequenceMatcher(None, left, right, autojunk=False).ratio()


def find_cross_source_candidates(
    jobs: Iterable[JobRecord], *, threshold: float = 0.92,
) -> list[DuplicateCandidate]:
    """Return review candidates only for near-identical employer, role and location."""
    materialized = list(jobs)
    output: list[DuplicateCandidate] = []
    for index, left in enumerate(materialized):
        for right in materialized[index + 1:]:
            if left.source == right.source or left.id == right.id:
                continue
            company_score = _ratio(left.company_norm, right.company_norm)
            title_score = _ratio(left.title_norm, right.title_norm)
            left_location = normalize_identity_location(left.location)
            right_location = normalize_identity_location(right.location)
            location_score = 1.0 if left_location == right_location else _ratio(left_location, right_location)
            if company_score >= 0.97 and title_score >= threshold and location_score >= 0.92:
                confidence = round(100 * (company_score * 0.4 + title_score * 0.4 + location_score * 0.2))
                reasons = (
                    f"company_similarity={company_score:.2f}",
                    f"title_similarity={title_score:.2f}",
                    f"location_similarity={location_score:.2f}",
                )
                output.append(DuplicateCandidate(left.id, right.id, confidence, reasons))
    return output


def collapse_for_digest(jobs: Iterable[JobRecord]) -> list[JobRecord]:
    """Choose one best representative per strict role fingerprint for human-facing digests.

    The original list must still be sent to ingestion so source observations and
    review candidates are retained. This is presentation-level collapsing only.
    """
    materialized = list(jobs)
    selected: dict[str, JobRecord] = {}
    for job in materialized:
        key = job.role_fingerprint or job.id
        current = selected.get(key)
        if current is None:
            selected[key] = job
            continue
        candidate_rank = (
            job.quality_score,
            job.match_score,
            int(bool(job.apply_url)),
            job.published_at,
        )
        current_rank = (
            current.quality_score,
            current.match_score,
            int(bool(current.apply_url)),
            current.published_at,
        )
        if candidate_rank > current_rank:
            selected[key] = job
    selected_ids = {job.id for job in selected.values()}
    return [job for job in materialized if job.id in selected_ids]
