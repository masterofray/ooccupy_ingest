"""Build a safe, human-reviewed application queue; this module never submits forms."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


@dataclass(frozen=True, slots=True)
class ApplicationCandidate:
    job_id: str
    title: str
    company: str
    score: int
    source: str
    job_url: str
    application_url: str
    resume_url: str


def _https_url(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    try:
        parts = urlsplit(candidate)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            return None
        return candidate
    except ValueError:
        return None


def _is_linkedin(*values: str) -> bool:
    for value in values:
        if "linkedin" in value.casefold() and "://" not in value:
            return True
        parsed = urlsplit(value if "://" in value else "")
        host = (parsed.hostname or "").casefold().removeprefix("www.")
        if host == "linkedin.com" or host.endswith(".linkedin.com"):
            return True
    return False


def validate_resume_url(value: str) -> str:
    """Require a valid HTTPS link to the candidate-owned resume."""
    safe = _https_url(value)
    if safe is None:
        raise ValueError("JOBAPPLY_CV_URL must be an HTTPS URL without embedded credentials")
    return safe


def build_review_queue(
    digest: Mapping[str, Any],
    resume_url: str,
    *,
    minimum_score: int = 0,
    limit: int = 50,
) -> list[ApplicationCandidate]:
    """Map latest digest items to review records, excluding LinkedIn everywhere.

    This is deliberately preparation-only: it does not browse external sites, fill
    forms, upload a resume, or submit applications.
    """
    safe_resume_url = validate_resume_url(resume_url)
    raw_items = digest.get("items", [])
    if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes)):
        return []

    queue: list[ApplicationCandidate] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        snapshot = item.get("job_snapshot")
        if isinstance(snapshot, str):
            try:
                snapshot = json.loads(snapshot)
            except json.JSONDecodeError:
                snapshot = {}
        job = snapshot if isinstance(snapshot, Mapping) else item

        source = str(job.get("source") or item.get("source") or "unknown").strip()
        job_url = _https_url(job.get("url") or item.get("url"))
        application_url = _https_url(
            job.get("apply_url") or item.get("apply_url") or job_url
        )
        if not job_url or not application_url or _is_linkedin(source, job_url, application_url):
            continue

        try:
            score = int(item.get("score", 0))
        except (TypeError, ValueError):
            score = 0
        if score < minimum_score:
            continue

        job_id = str(item.get("job_id") or job.get("id") or "").strip()
        identity = job_id or job_url
        if identity in seen:
            continue
        seen.add(identity)
        queue.append(
            ApplicationCandidate(
                job_id=job_id,
                title=str(job.get("title") or item.get("title") or "Untitled role").strip(),
                company=str(job.get("company") or item.get("company") or "Unknown company").strip(),
                score=max(0, min(100, score)),
                source=source,
                job_url=job_url,
                application_url=application_url,
                resume_url=safe_resume_url,
            )
        )
        if len(queue) >= max(1, min(200, limit)):
            break
    return queue


def write_review_queue(candidates: Sequence[ApplicationCandidate], output_dir: Path) -> tuple[Path, Path]:
    """Write CSV and Markdown application checklists for private Actions artifacts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "application_review_queue.csv"
    markdown_path = output_dir / "application_review_queue.md"
    fields = list(ApplicationCandidate.__dataclass_fields__)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(asdict(candidate) for candidate in candidates)

    lines = [
        "# Application review queue",
        "",
        f"Prepared {len(candidates)} application packet(s) from the latest OOccupy digest.",
        "",
        "> Review each employer's questions and the CV link yourself. This report does not fill or submit forms.",
        "> LinkedIn listings are excluded.",
        "",
    ]
    if not candidates:
        lines.append("No eligible listings were found in the latest digest.")
    for index, candidate in enumerate(candidates, start=1):
        lines.extend(
            [
                f"## {index}. {candidate.title} — {candidate.company} ({candidate.score}/100)",
                "",
                f"- Source: {candidate.source}",
                f"- [Job posting]({candidate.job_url})",
                f"- [Employer application page]({candidate.application_url})",
                f"- [Resume/CV]({candidate.resume_url})",
                f"- Job ID: `{candidate.job_id or 'not available'}`",
                "",
            ]
        )
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    return csv_path, markdown_path
