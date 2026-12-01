#!/usr/bin/env python3

from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-01"


import io
import csv
import json
import logging
from html    import escape
from pathlib import Path
from typing  import Any

from ..configs     import logger
from .digconstants import (BUCKET_LOW,
                           BUCKET_POSSIBLE,
                           BUCKET_STRONG,
                           BUCKET_UNSCORED,
                           CSV_FORMULA_PREFIXES,
                           HTML_DESCRIPTION_MAX_CHARS)
from .digmodels    import (DigestedJob,
                           DigestResult,
                           resolve_source_attribution)


# ==================================================
# Internal Formatting & Sanitization Helpers
# ==================================================
def _safe_payload(obj: Any) -> dict[str, Any]:
    """Convert a JobRecord or MatchResult into a dictionary with safe fallback."""
    if obj is None:
        return dict()
    if hasattr(obj, "to_payload") and callable(obj.to_payload):
        return obj.to_payload()
    if isinstance(obj, dict):
        return dict(obj)
    return {"value": str(obj)}


def _sanitize_csv_cell(value: Any) -> Any:
    """Prevent spreadsheet formula injection on string cells starting with =, +, -, @."""
    if not isinstance(value, str) or not value:
        return value
    if value.startswith(CSV_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _group_jobs_by_bucket(jobs: tuple[DigestedJob, ...]) -> dict[str, list[DigestedJob]]:
    """Group digested jobs into bucket lists in a single O(N) pass."""
    grouped: dict[str, list[DigestedJob]] = {
        BUCKET_STRONG:   list(),
        BUCKET_POSSIBLE: list(),
        BUCKET_LOW:      list(),
        BUCKET_UNSCORED: list(),
    }
    for item in jobs:
        grouped.setdefault(item.bucket, list()).append(item)
    return grouped


# ==================================================
# Artifact Renderers (JSON, Markdown, HTML, CSV)
# ==================================================
def render_json_content(result: DigestResult) -> str:
    """Serialize DigestResult into formatted UTF-8 JSON text."""
    jobs_payload: list[dict[str, Any]] = list()
    for item in result.jobs:
        try:
            job_dict   = _safe_payload(item.job)
            match_dict = _safe_payload(item.match) if item.match is not None else None
            jobs_payload.append({
                **job_dict,
                "bucket":     item.bucket,
                "assessment": match_dict,
            })
        except Exception as exc:
            logger.warning(
                "Failed to serialize job id=%r for JSON digest (%s); skipping record.",
                getattr(item.job, "id", None),
                exc,
            )
            continue

    payload: dict[str, Any] = {
        "generated_at":      result.generated_at,
        "summary":           result.summary,
        "profile_available": result.profile_available,
        "counts": {
            "total":    len(result.jobs),
            "strong":   result.strong_matches,
            "possible": result.possible_matches,
            "low":      result.low_matches,
        },
        "jobs": jobs_payload,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


def render_markdown_content(result: DigestResult) -> str:
    """Render DigestResult into clean, human-readable Markdown."""
    md_lines: list[str] = [
        "# OOccupy Job Digest",
        "",
        f"Generated: {result.generated_at}",
        "",
        result.summary,
        "",
    ]

    if not result.profile_available:
        md_lines.extend([
            "> No candidate profile was loaded. Scores are intentionally not generated.",
            "",
        ])
        buckets: tuple[tuple[str, str], ...] = ((BUCKET_UNSCORED, "Unscored jobs"),)
    else:
        buckets = (
            (BUCKET_STRONG,   "Strong matches"),
            (BUCKET_POSSIBLE, "Possible matches"),
            (BUCKET_LOW,      "Other roles"),
        )

    grouped = _group_jobs_by_bucket(result.jobs)

    for bucket, heading in buckets:
        md_lines.extend([f"## {heading}", ""])
        selected = grouped.get(bucket, list())
        if not selected:
            md_lines.extend(["No jobs in this group.", ""])
            continue

        for item in selected:
            job                      = item.job
            match                    = item.match
            score                    = getattr(match, "score", "not scored") if match else "not scored"
            source_name, source_url  = resolve_source_attribution(job)
            source_line              = f"[{source_name}]({source_url})" if source_url else source_name
            apply_target             = getattr(job, "apply_url", None) or getattr(job, "url", "")

            md_lines.extend([
                f"### {job.title} at {job.company}",
                f"- Score: {score}",
                f"- Location: {job.location}",
                f"- Source: {source_line}",
                f"- Published: {job.published_at}",
                f"- Apply: {apply_target}",
                f"- Original posting: {job.url}",
            ])
            if match is not None:
                for reason in getattr(match, "strengths", ()):
                    md_lines.append(f"- Strength: {reason}")
                for gap in getattr(match, "gaps", ()):
                    md_lines.append(f"- Gap: {gap}")
            md_lines.append("")

    return "\n".join(md_lines)


def render_html_content(result: DigestResult) -> str:
    """Render DigestResult into a standalone, XSS-escaped HTML page."""
    html_cards: list[str] = list()

    for item in result.jobs:
        job                     = item.job
        match                   = item.match
        score                   = getattr(match, "score", "Not scored") if match else "Not scored"
        strengths               = getattr(match, "strengths", ()) if match else ()
        reasons                 = "".join(f"<li>{escape(str(reason))}</li>" for reason in strengths)
        source_name, source_url = resolve_source_attribution(job)

        if isinstance(source_url, str) and source_url.startswith(("http://", "https://")):
            source_credit = (
                f'<a href="{escape(source_url, quote=True)}" rel="noopener noreferrer">'
                f"{escape(source_name)}</a>"
            )
        else:
            source_credit = escape(source_name)

        description_snippet = escape(str(getattr(job, "description", ""))[:HTML_DESCRIPTION_MAX_CHARS])
        apply_target        = str(getattr(job, "apply_url", None) or getattr(job, "url", ""))
        original_url        = str(getattr(job, "url", ""))

        html_cards.append(
            f'<article class="job {escape(item.bucket, quote=True)}">'
            f"<h2>{escape(str(job.title))} · {escape(str(job.company))}</h2>"
            f"<p><strong>{escape(str(score))}</strong> · {escape(str(job.location))} · Source: {source_credit}</p>"
            f"<p>{description_snippet}</p>"
            f"<ul>{reasons}</ul>"
            f'<a href="{escape(apply_target, quote=True)}" rel="noopener noreferrer">Apply via source</a> · '
            f'<a href="{escape(original_url, quote=True)}" rel="noopener noreferrer">View original posting</a>'
            f"</article>"
        )

    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width'>"
        "<title>OOccupy Job Digest</title>"
        "<style>"
        "body{font:15px system-ui;max-width:1000px;margin:40px auto;padding:0 20px;color:#26302a;background:#f4f5f1}"
        ".job{background:white;border:1px solid #d9ded7;border-radius:12px;padding:18px;margin:14px 0}"
        ".strong{border-left:5px solid #269b5a}"
        ".possible{border-left:5px solid #d59b34}"
        ".low{border-left:5px solid #9aa39d}"
        ".unscored{border-left:5px solid #9aa39d}"
        "a{color:#236a43}"
        "</style>"
        "<body>"
        "<h1>OOccupy Job Digest</h1>"
        f"<p>{escape(result.summary)}</p>"
        f"{''.join(html_cards)}"
        "</body></html>"
    )


def render_csv_content(result: DigestResult) -> str:
    """Render DigestResult into UTF-8 CSV text with formula-injection protection."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "score",
        "bucket",
        "title",
        "company",
        "location",
        "remote",
        "salary_min",
        "salary_max",
        "currency",
        "source",
        "published_at",
        "url",
        "strengths",
        "gaps",
    ])

    for item in result.jobs:
        job   = item.job
        match = item.match
        row   = [
            getattr(match, "score", "") if match else "",
            item.bucket,
            getattr(job, "title", ""),
            getattr(job, "company", ""),
            getattr(job, "location", ""),
            getattr(job, "is_remote", ""),
            getattr(job, "salary_min", ""),
            getattr(job, "salary_max", ""),
            getattr(job, "salary_currency", ""),
            getattr(job, "source", ""),
            getattr(job, "published_at", ""),
            getattr(job, "url", ""),
            "; ".join(str(s) for s in getattr(match, "strengths", ())) if match else "",
            "; ".join(str(g) for g in getattr(match, "gaps", ())) if match else "",
        ]
        writer.writerow([_sanitize_csv_cell(cell) for cell in row])

    return output.getvalue()


def write_text_artifact_safely(
    target_path:   Path,
    content:       str,
    artifact_name: str,
    encoding:      str = "utf-8",
) -> Path | None:
    """Write a single artifact file with error isolation so other artifacts still succeed."""
    try:
        target_path.write_text(content, encoding=encoding)
        logger.debug("Wrote %s artifact to %s (%d chars).", artifact_name, target_path, len(content))
        return target_path
    except Exception as exc:
        logger.error("Failed to write %s artifact to %s: %s", artifact_name, target_path, exc)
        return None

if __name__ == "__main__":
    pass