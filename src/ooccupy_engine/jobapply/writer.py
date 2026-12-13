#!/usr/bin/env python3

"""Render an :class:`ApplicationPlan` into on-disk artifacts.

Per-packet output is now::

    briefs/001-senior-data-scientist-acme.md      ← checklist + metadata
    briefs/001-senior-data-scientist-acme.txt     ← cover letter (if generated)

The summary files (``application_review_queue.csv`` / ``.md``) gain a
``cover_letter_status`` column and section so the operator can see at a
glance which letters are ready, which used Gemini fallback, and which
failed.
"""
from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.2"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-13"


import csv
import io
import re
from pathlib import Path

from .models import ApplicationPacket, ApplicationPlan
from .resume import ResumeStatus


STANDARD_CHECKLIST: tuple[str, ...] = (
    "Read the full job description end-to-end (open the 'Job posting' link below).",
    "Open the employer application page and create an account if required.",
    "Confirm work-authorization and location requirements are met.",
    "Download the resume/CV from the link below before starting the form.",
    "Review the generated cover letter (if present) and edit for accuracy.",
    "Tailor the resume headline and top 3 bullets to the posting's keywords.",
    "Prepare 2-3 concrete work samples / portfolio links.",
    "Proofread everything, then submit manually through the employer portal.",
    "Mark this posting as applied: "
    "`python -m ooccupy_engine.jobapply mark --job-id <ID> --status applied`.",
)


def _slugify(value: str, *, max_length: int = 60) -> str:
    """Convert an arbitrary string into a filesystem-safe slug.

    Args
    ----
    value:
        Arbitrary text (job title, company, etc.).
    max_length:
        Upper bound on the slug length after the trailing dashes are
        stripped. The resulting slug is guaranteed ``<= max_length``.

    Returns
    -------
    str
        Lowercase, dash-separated slug. Returns ``"untitled"`` when the
        input contains no alphanumeric characters.
    """
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    if not cleaned:
        return "untitled"
    return cleaned[:max_length].rstrip("-")


def _cover_status_line(packet: ApplicationPacket) -> str:
    """One-line status summary for the brief's metadata block.

    Args
    ----
    packet:
        The packet whose cover-letter fields are inspected.

    Returns
    -------
    str
        Human-readable status: ``"Generated (...)"`` when a letter exists
        (with the provider/model or ``"from cache"``), ``"Not generated
        (reason)"`` when an error was recorded, or ``"Not generated"``
        when covers were simply skipped.
    """
    if packet.cover_letter:
        provider = packet.cover_letter_provider or "unknown"
        model = packet.cover_letter_model or "unknown"
        # Cover letters reused from the DB are labelled "(cached)" by
        # the planner — reads oddly next to a real provider/model pair.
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
    """Render a single packet as a standalone Markdown brief.

    Args
    ----
    index:
        1-based rank within the plan. Used in the heading and the
        referenced cover-letter filename.
    packet:
        The packet to render.
    resume_status:
        Optional resume-validation result. When supplied, a validation
        section is added; when ``None``, that section is omitted.

    Returns
    -------
    str
        Full Markdown document, newline-terminated. Never raises.
    """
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
    """Render the plan-level overview Markdown file.

    Args
    ----
    plan:
        The full plan to summarise.
    resume_status:
        Optional resume-validation result; see :func:`_brief_markdown`.

    Returns
    -------
    str
        Full Markdown document, newline-terminated.
    """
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
    """Render the summary CSV text (one row per packet).

    Args
    ----
    plan:
        The plan to render. May have zero packets — an empty CSV with
        just the header row is returned in that case.

    Returns
    -------
    str
        CSV text. Caller must write with ``encoding="utf-8-sig"`` so
        Excel detects UTF-8 without a manual import step.
    """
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
    """Persist a plan to disk and return the paths that were written.

    Args
    ----
    plan:
        The (possibly cover-letter-enriched) plan to render. May have
        zero packets — the empty CSV and Markdown summary are still
        written, which downstream tooling relies on.
    output_dir:
        Directory to write into. Created (with parents) if missing.
        Existing files with the same names are overwritten.
    resume_status:
        Optional :class:`ResumeStatus` from ``resume.validate_resume``.
        When supplied, the briefs and summary annotate the validation
        result. When ``None``, no resume section is rendered.

    Returns
    -------
    dict[str, Path]
        Keys: ``"csv"``, ``"markdown"``, ``"briefs_dir"``. The first two
        are only present when the corresponding file was written
        successfully — per-artifact failures are logged and swallowed
        (fail-open), so the caller can still advertise what exists.
        ``"briefs_dir"`` is always present even when zero briefs were
        written.

    Raises
    ------
    Nothing. All per-file write errors are logged and swallowed so a
    single bad path or permission problem cannot abort the run.
    """
    from ..configs import logger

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

    return written