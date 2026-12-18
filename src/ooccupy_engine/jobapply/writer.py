#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.4.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-18"

"""Render an :class:`ApplicationPlan` into on-disk artifacts."""

import csv
import io
import re
from pathlib import Path

from ..configs import logger
from ..configs.jobapplyconf import SLUG_MAX_LENGTH, STANDARD_CHECKLIST
from .models import ApplicationPacket, ApplicationPlan
from .resume import ResumeStatus


def _slugify(value: str, *, max_length: int = SLUG_MAX_LENGTH) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    if not cleaned:
        return "untitled"
    return cleaned[:max_length].rstrip("-")


def _cover_status_line(packet: ApplicationPacket) -> str:
    if packet.cover_letter:
        provider = packet.cover_letter_provider or "unknown"
        model = packet.cover_letter_model or "unknown"
        if provider == "(cached)":
            return f"Generated (from cache, {len(packet.cover_letter)} chars)"
        return f"Generated ({provider}/{model}, {len(packet.cover_letter)} chars)"
    if packet.cover_letter_error:
        return f"Not generated ({packet.cover_letter_error})"
    return "Not generated"


def _brief_markdown(
    index: int,
    packet: ApplicationPacket,
    resume_status: ResumeStatus | None = None,
) -> str:
    lines: list[str] = [
        f"# {index}. {packet.title} — {packet.company}",
        "",
        f"**Score:** {packet.score}/100 &nbsp;&nbsp;|&nbsp;&nbsp; "
        f"**Matched target:** `{packet.matched_target or '(no target configured)'}` "
        f"(_{packet.match_reason}_)",
        "",
        "## Links",
        "",
        f"- Job posting: <{packet.job_url}>",
        f"- Employer application page: <{packet.application_url}>",
        f"- Resume/CV: <{packet.resume_url}>",
        f"- Job ID: `{packet.job_id or 'not available'}`",
        "",
    ]

    if resume_status is not None:
        status = "✅ valid" if resume_status.valid else f"⚠️ {resume_status.reason}"
        lines.append(f"- Resume validation: {status}")
        if resume_status.content_length:
            lines.append(f"- Resume size: {resume_status.content_length:,} bytes")
        lines.append("")

    lines.extend([
        "## Cover letter",
        "",
        f"- Status: {_cover_status_line(packet)}",
    ])
    if packet.cover_letter:
        cover_path = f"briefs/{index:03d}-{_slugify(packet.title)}.txt"
        lines.append(f"- File: `{cover_path}`")
        lines.append("")
        lines.append("```text")
        lines.append(packet.cover_letter)
        lines.append("```")
    lines.append("")

    lines.extend([
        "## Why this posting was selected",
        "",
        f"- Source: `{packet.source}`",
        f"- Matched against target title: `{packet.matched_target or '(none)'}`",
    ])
    if packet.strengths:
        lines.append("- Strengths from the digest:")
        lines.extend(f"  - {s}" for s in packet.strengths)
    if packet.gaps:
        lines.append("- Gaps to address in your cover note:")
        lines.extend(f"  - {g}" for g in packet.gaps)
    lines.extend(["", "## Application checklist", ""])
    lines.extend(f"- [ ] {item}" for item in STANDARD_CHECKLIST)
    lines.append("")
    return "\n".join(lines)


def _summary_markdown(plan: ApplicationPlan, resume_status: ResumeStatus | None = None) -> str:
    lines: list[str] = [
        "# Application review queue",
        "",
        f"Generated: {plan.generated_at}",
        f"Source digest: `{plan.digest_id or 'unknown'}`",
        "",
        plan.summary,
        "",
    ]
    if resume_status is not None:
        lines.extend([
            "## Resume",
            "",
            f"- URL: <{resume_status.url}>",
            f"- Status: {'✅ valid' if resume_status.valid else f'⚠️ {resume_status.reason}'}",
        ])
        if resume_status.content_length:
            lines.append(f"- Size: {resume_status.content_length:,} bytes")
        lines.append("")

    cover_count = sum(1 for p in plan.packets if p.cover_letter)
    if plan.packets:
        lines.extend([
            "## Cover letters",
            "",
            f"- Generated: {cover_count}/{len(plan.packets)}",
            "",
        ])

    lines.extend([
        "> **Safety:** this report does not submit applications on your behalf.",
        "> Open each employer's page and submit manually after reviewing.",
        "",
    ])
    if plan.exclusions:
        lines.extend(["## Exclusions", ""])
        for reason, count in sorted(plan.exclusions.items()):
            lines.append(f"- `{reason}`: {count}")
        lines.append("")
    if not plan.packets:
        lines.append("No eligible postings were found in the latest digest.")
        return "\n".join(lines)

    lines.extend(["## Prepared packets", ""])
    for idx, p in enumerate(plan.packets, start=1):
        lines.extend([
            f"### {idx}. {p.title} — {p.company} ({p.score}/100)",
            "",
            f"- Matched target: `{p.matched_target or '(none)'}` ({p.match_reason})",
            f"- Source: `{p.source}`",
            f"- Cover letter: {_cover_status_line(p)}",
            f"- [Job posting]({p.job_url})",
            f"- [Employer application page]({p.application_url})",
            f"- Job ID: `{p.job_id or 'not available'}`",
            f"- Detailed brief: `briefs/{idx:03d}-{_slugify(p.title)}.md`",
            "",
        ])
    return "\n".join(lines)


def _summary_csv(plan: ApplicationPlan) -> str:
    output = io.StringIO()
    fields = [
        "rank", "score", "title", "company", "source",
        "matched_target", "match_reason", "job_id",
        "job_url", "application_url", "resume_url",
        "cover_letter_provider", "cover_letter_model", "cover_letter_error",
        "strengths", "gaps",
    ]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for idx, p in enumerate(plan.packets, start=1):
        row = p.to_row()
        row["rank"] = idx
        writer.writerow(row)
    return output.getvalue()


def write_plan(
    plan: ApplicationPlan,
    output_dir: Path,
    *,
    resume_status: ResumeStatus | None = None,
) -> dict[str, Path]:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    briefs_dir = output_dir / "briefs"
    briefs_dir.mkdir(parents=True, exist_ok=True)

    written: dict[str, Path] = {}

    csv_path = output_dir / "application_review_queue.csv"
    try:
        csv_path.write_text(_summary_csv(plan), encoding="utf-8-sig")
        written["csv"] = csv_path
    except Exception as exc:  # pragma: no cover
        logger.error("Could not write application CSV to %s: %s", csv_path, exc)

    markdown_path = output_dir / "application_review_queue.md"
    try:
        markdown_path.write_text(_summary_markdown(plan, resume_status), encoding="utf-8")
        written["markdown"] = markdown_path
    except Exception as exc:  # pragma: no cover
        logger.error("Could not write application Markdown to %s: %s", markdown_path, exc)

    written["briefs_dir"] = briefs_dir
    for idx, packet in enumerate(plan.packets, start=1):
        slug = _slugify(packet.title)
        brief_path = briefs_dir / f"{idx:03d}-{slug}.md"
        try:
            brief_path.write_text(
                _brief_markdown(idx, packet, resume_status), encoding="utf-8",
            )
        except Exception as exc:  # pragma: no cover
            logger.warning("Could not write brief for job %r: %s", packet.job_id, exc)

        if packet.cover_letter:
            cover_path = briefs_dir / f"{idx:03d}-{slug}.txt"
            try:
                cover_path.write_text(packet.cover_letter, encoding="utf-8")
            except Exception as exc:  # pragma: no cover
                logger.warning("Could not write cover letter for job %r: %s", packet.job_id, exc)

    logger.info("Wrote %d brief(s) into %s.", len(plan.packets), briefs_dir)
    return written
