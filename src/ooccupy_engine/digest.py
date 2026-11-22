"""Build stable, explainable job digest artifacts from scored job records."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

from ooccupy_engine.matching import CandidateProfile, MatchResult, score_job
from ooccupy_engine.models import JobRecord


@dataclass(slots=True, frozen=True)
class DigestedJob:
    job: JobRecord
    match: MatchResult | None
    bucket: str


@dataclass(slots=True, frozen=True)
class DigestResult:
    generated_at: str
    jobs: tuple[DigestedJob, ...]
    strong_matches: int
    possible_matches: int
    low_matches: int
    profile_available: bool

    @property
    def summary(self) -> str:
        return (
            f"{len(self.jobs)} jobs reviewed: {self.strong_matches} strong matches (80+), "
            f"{self.possible_matches} possible matches (60-79), and {self.low_matches} lower-fit roles."
        )


def build_digest(jobs: list[JobRecord], profile: CandidateProfile | None) -> DigestResult:
    items: list[DigestedJob] = []
    for job in jobs:
        match = score_job(profile, job) if profile else None
        score = match.score if match else 0
        bucket = ("strong" if score >= 80 else "possible" if score >= 60 else "low") if match else "unscored"
        items.append(DigestedJob(job=job, match=match, bucket=bucket))
    items.sort(key=lambda item: (item.match.score if item.match else -1, item.job.published_at), reverse=True)
    return DigestResult(
        generated_at=datetime.now(UTC).isoformat(),
        jobs=tuple(items),
        strong_matches=sum(1 for item in items if item.bucket == "strong"),
        possible_matches=sum(1 for item in items if item.bucket == "possible"),
        low_matches=sum(1 for item in items if item.bucket == "low"),
        profile_available=profile is not None,
    )


def write_digest_artifacts(result: DigestResult, output_dir: Path) -> dict[str, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "digest.json"
    markdown_path = output_dir / "digest.md"
    html_path = output_dir / "digest.html"
    csv_path = output_dir / "digest.csv"
    payload: dict[str, Any] = {
        "generated_at": result.generated_at,
        "summary": result.summary,
        "profile_available": result.profile_available,
        "counts": {"total": len(result.jobs), "strong": result.strong_matches, "possible": result.possible_matches, "low": result.low_matches},
        "jobs": [{
            **item.job.to_payload(), "bucket": item.bucket,
            "assessment": item.match.to_payload() if item.match else None,
        } for item in result.jobs],
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_lines = ["# OOccupy Job Digest", "", f"Generated: {result.generated_at}", "", result.summary, ""]
    if not result.profile_available:
        md_lines.extend(["> No candidate profile was loaded. Scores are intentionally not generated.", ""])
        md_lines.extend(["## Unscored jobs", ""])
        buckets = (("unscored", "Unscored jobs"),)
    else:
        buckets = (("strong", "Strong matches"), ("possible", "Possible matches"), ("low", "Other roles"))
    for bucket, heading in buckets:
        md_lines.extend([f"## {heading}", ""])
        selected = [item for item in result.jobs if item.bucket == bucket]
        if not selected:
            md_lines.extend(["No jobs in this group.", ""])
        for item in selected:
            score = item.match.score if item.match else "not scored"
            source_meta = item.job.raw_meta.get("ooccupy_source", {})
            attribution = source_meta.get("attribution", {}) if isinstance(source_meta, dict) else {}
            source_name = attribution.get("name") or item.job.source if isinstance(attribution, dict) else item.job.source
            source_url = attribution.get("url") if isinstance(attribution, dict) else None
            source_line = f"[{source_name}]({source_url})" if source_url else str(source_name)
            md_lines.extend([
                f"### {item.job.title} at {item.job.company}",
                f"- Score: {score}", f"- Location: {item.job.location}",
                f"- Source: {source_line}", f"- Published: {item.job.published_at}",
                f"- Apply: {item.job.apply_url or item.job.url}",
                f"- Original posting: {item.job.url}",
            ])
            if item.match:
                for reason in item.match.strengths:
                    md_lines.append(f"- Strength: {reason}")
                for gap in item.match.gaps:
                    md_lines.append(f"- Gap: {gap}")
            md_lines.append("")
    markdown_path.write_text("\n".join(md_lines), encoding="utf-8")

    html_cards: list[str] = []
    for item in result.jobs:
        score = item.match.score if item.match else "Not scored"
        reasons = "".join(f"<li>{escape(reason)}</li>" for reason in (item.match.strengths if item.match else ()))
        source_meta = item.job.raw_meta.get("ooccupy_source", {})
        attribution = source_meta.get("attribution", {}) if isinstance(source_meta, dict) else {}
        source_name = attribution.get("name") or item.job.source if isinstance(attribution, dict) else item.job.source
        source_url = attribution.get("url") if isinstance(attribution, dict) else None
        source_credit = (
            f'<a href="{escape(source_url, quote=True)}" rel="noopener noreferrer">{escape(str(source_name))}</a>'
            if isinstance(source_url, str) and source_url.startswith(("http://", "https://"))
            else escape(str(source_name))
        )
        html_cards.append(
            f'<article class="job {item.bucket}"><h2>{escape(item.job.title)} · {escape(item.job.company)}</h2>'
            f'<p><strong>{escape(str(score))}</strong> · {escape(item.job.location)} · Source: {source_credit}</p>'
            f'<p>{escape(item.job.description[:900])}</p><ul>{reasons}</ul>'
            f'<a href="{escape(item.job.apply_url or item.job.url, quote=True)}" rel="noopener noreferrer">Apply via source</a> · '
            f'<a href="{escape(item.job.url, quote=True)}" rel="noopener noreferrer">View original posting</a></article>'
        )
    html_path.write_text(
        "<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        "<title>OOccupy Job Digest</title><style>body{font:15px system-ui;max-width:1000px;margin:40px auto;padding:0 20px;color:#26302a;background:#f4f5f1}"
        ".job{background:white;border:1px solid #d9ded7;border-radius:12px;padding:18px;margin:14px 0}"
        ".strong{border-left:5px solid #269b5a}.possible{border-left:5px solid #d59b34}.low{border-left:5px solid #9aa39d}.unscored{border-left:5px solid #9aa39d}"
        "a{color:#236a43}</style><body><h1>OOccupy Job Digest</h1>"
        f"<p>{escape(result.summary)}</p>{''.join(html_cards)}</body></html>",
        encoding="utf-8",
    )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["score", "bucket", "title", "company", "location", "remote", "salary_min", "salary_max", "currency", "source", "published_at", "url", "strengths", "gaps"])
    for item in result.jobs:
        match = item.match
        writer.writerow([
            match.score if match else "", item.bucket, item.job.title, item.job.company, item.job.location,
            item.job.is_remote, item.job.salary_min, item.job.salary_max, item.job.salary_currency,
            item.job.source, item.job.published_at, item.job.url,
            "; ".join(match.strengths) if match else "", "; ".join(match.gaps) if match else "",
        ])
    csv_path.write_text(output.getvalue(), encoding="utf-8-sig")
    return {"json": json_path, "markdown": markdown_path, "html": html_path, "csv": csv_path}
