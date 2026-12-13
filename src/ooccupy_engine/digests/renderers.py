#!/usr/bin/env python3

"""Render a :class:`DigestResult` into JSON / Markdown / HTML / CSV artifacts.

All renderers are pure string producers — disk I/O is isolated in
:func:`write_text_artifact_safely`. This keeps each format independently
testable and lets :func:`digest.write_digest_artifacts` enforce per-format
failover at the call site.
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
__modified__   = "2026-12-12"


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
    """Convert a JobRecord or MatchResult into a dictionary with safe fallback.

    Preference order:
        1. ``obj.to_payload()`` — the canonical method on both JobRecord and
           MatchResult. Preserves typed fields (ints stay ints, datetimes are
           already serialized to ISO strings by the records themselves).
        2. ``dict(obj)`` — if the object is already a mapping.
        3. ``{"value": str(obj)}`` — last-resort stringification, only used
           for unforeseen types. Guarantees JSON-serializability downstream.
    """
    if obj is None:
        return dict()
    if hasattr(obj, "to_payload") and callable(obj.to_payload):
        return obj.to_payload()
    if isinstance(obj, dict):
        return dict(obj)
    return {"value": str(obj)}


def _sanitize_csv_cell(value: Any) -> Any:
    """Prevent spreadsheet formula injection on string cells starting with =, +, -, @.

    Why this matters
    ----------------
    Spreadsheet apps (Excel, LibreOffice, Google Sheets) interpret cells that
    begin with ``=``, ``+``, ``-``, or ``@`` as formulas and will execute
    them — a well-known attack vector when scraping untrusted job titles.

    The fix (per OWASP): prefix with a single quote ``'`` so the app treats
    the cell as literal text. The quote is not visible in the rendered sheet.

    Non-string cells (numbers, ``None``, bools) are passed through untouched;
    the ``csv`` module handles their serialization correctly.
    """
    if not isinstance(value, str) or not value:
        return value
    if value.startswith(CSV_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _group_jobs_by_bucket(jobs: tuple[DigestedJob, ...]) -> dict[str, list[DigestedJob]]:
    """Group digested jobs into bucket lists in a single O(N) pass.

    Returns a dict pre-seeded with **all four** bucket keys, so callers can
    safely use ``grouped[BUCKET_X]`` without a default-fallback dance even
    when a bucket is empty. Unrecognized bucket labels from ``jobs`` are
    added on demand via ``setdefault`` — the renderer decides how to show
    them.
    """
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
    """Serialize DigestResult into formatted UTF-8 JSON text.

    Structure (stable contract for downstream consumers)::

        {
          "generated_at":      "<ISO-8601>",
          "summary":           "<human-readable one-liner>",
          "profile_available": true | false,
          "counts":            {"total", "strong", "possible", "low"},
          "jobs": [
            { <JobRecord.to_payload()>, "bucket": "<bucket>",
              "assessment": <MatchResult.to_payload() | null> },
            ...
          ]
        }

    Notes
    -----
    * ``ensure_ascii=False`` keeps Unicode job titles readable in the raw
      file — useful when inspecting digests by hand.
    * ``default=str`` handles any non-serializable field by stringification
      (defensive; :meth:`JobRecord.to_payload` already returns JSON-safe
      values).
    * Per-job serialization is wrapped in ``try/except``: a single broken
      record is skipped with a warning rather than failing the whole file.
    """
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
    """Render DigestResult into clean, human-readable Markdown.

    Section layout
    --------------
    * **Profile loaded** → three headings: ``Strong matches``, ``Possible
      matches``, ``Other roles``. This is the normal digest shape.
    * **No profile** → a single ``Unscored jobs`` heading, preceded by a
      blockquote explaining *why* no scores appear. This prevents readers
      from misinterpreting a missing "Strong matches" section as a bug.

    Score display
    -------------
    The previous ``getattr(match, "score", "not scored")`` idiom returned
    ``None`` (not the default) when ``match.score`` was explicitly ``None``,
    rendering a literal "Score: None". ``score_display`` now normalizes
    ``None`` to the string ``"not scored"`` — this is a display fix only;
    the underlying bucket classification is unchanged.

    Markdown-escaping caveat
    ------------------------
    Titles/companies/locations are interpolated **raw** (not escaped). A
    posting whose title contains ``]`` or `` ` `` could break formatting of
    that single bullet. Since the pipeline is fed by curated scrapers this
    has been acceptable; if you ever accept user-submitted listings, wrap
    these interpolations with an ``md_escape`` helper.
    """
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
        # When the profile is absent, ONLY the unscored bucket is rendered.
        # Score-bearing sections would be misleading (they would all say
        # "not scored").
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
            job    = item.job
            match  = item.match
            # Normalize the "no score yet" state to a consistent display
            # string; None should never leak into the rendered output.
            raw_score     = getattr(match, "score", None) if match else None
            score_display = raw_score if raw_score is not None else "not scored"

            source_name, source_url  = resolve_source_attribution(job)
            source_line              = f"[{source_name}]({source_url})" if source_url else source_name
            apply_target             = getattr(job, "apply_url", None) or getattr(job, "url", "")

            md_lines.extend([
                f"### {job.title} at {job.company}",
                f"- Score: {score_display}",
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
    """Render DigestResult into a standalone, XSS-escaped HTML page.

    Security model
    --------------
    * **Every** dynamically interpolated value passes through
      :func:`html.escape` (attribute values additionally use
      ``quote=True`` to escape ``"`` and ``'``).
    * Outbound links carry ``rel="noopener noreferrer"`` to prevent
      ``window.opener`` hijacking.
    * Source URLs are only rendered as clickable links if they start with
      ``http://`` or ``https://``; anything else (``javascript:``,
      ``data:``, ``vbscript:``) is downgraded to plain text.

    Description snippets are clipped to :data:`HTML_DESCRIPTION_MAX_CHARS`
    so a single huge description cannot balloon the page size.

    Styling is inline in a ``<style>`` block so the artifact is fully
    self-contained — no external CSS/font dependencies, no network calls.
    """
    html_cards: list[str] = list()

    for item in result.jobs:
        job    = item.job
        match  = item.match
        raw_score     = getattr(match, "score", None) if match else None
        score_display = raw_score if raw_score is not None else "Not scored"
        strengths     = getattr(match, "strengths", ()) if match else ()
        reasons       = "".join(f"<li>{escape(str(reason))}</li>" for reason in strengths)
        source_name, source_url = resolve_source_attribution(job)

        # Only linkify http(s) URLs; anything else is treated as plain text
        # to neutralize javascript:/data:/vbscript: URI schemes.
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
            f"<p><strong>{escape(str(score_display))}</strong> · {escape(str(job.location))} · Source: {source_credit}</p>"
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
    """Render DigestResult into UTF-8 CSV text with formula-injection protection.

    Encoding note
    -------------
    The caller (:func:`digest.write_digest_artifacts`) writes CSV with
    ``utf-8-sig`` so Excel and Windows spreadsheet apps detect UTF-8
    automatically. The BOM is added by the writer, not by this function —
    here we just produce clean text.

    Formula-injection defense
    -------------------------
    Every cell goes through :func:`_sanitize_csv_cell`, which prefixes a
    literal ``'`` to any string that begins with ``=``, ``+``, ``-``, or
    ``@``. Numbers, bools, and ``None`` pass through unchanged (the ``csv``
    module serializes ``None`` as an empty cell).

    Multi-valued fields (``strengths``, ``gaps``) are joined with ``"; "``
    — safe, human-readable, and unlikely to occur inside a single reason
    string.
    """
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
    """Write a single artifact file with error isolation so other artifacts still succeed.

    Returns the written :class:`Path` on success, or ``None`` on failure
    (already logged at ``ERROR``). The caller (:func:`digest.write_digest_artifacts`)
    uses the return value to build its ``written`` dict, so partial success
    is recoverable and assertable.

    Encoding is parameterized because CSV needs ``utf-8-sig`` (BOM for
    spreadsheet apps) while the other formats use plain ``utf-8``.
    """
    try:
        target_path.write_text(content, encoding=encoding)
        logger.debug("Wrote %s artifact to %s (%d chars).", artifact_name, target_path, len(content))
        return target_path
    except Exception as exc:
        logger.error("Failed to write %s artifact to %s: %s", artifact_name, target_path, exc)
        return None

if __name__ == "__main__":
    pass