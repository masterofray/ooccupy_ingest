#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.3.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-14"

import csv
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ooccupy_engine.digests import build_digest, write_digest_artifacts
from ooccupy_engine.digests import digest_jobs
from ooccupy_engine.search.matching import CandidateProfile
from ooccupy_engine.core import RawJob


def _iso_days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def test_digest_artifacts_are_written_and_html_is_escaped(tmp_path: Path) -> None:
    jobs = digest_jobs(
        [RawJob(
            title="Data Engineer <script>", company="Acme & Co", url="https://jobs.example.test/1",
            description="Python and SQL", source="feed", published_at=_iso_days_ago(1),
        )],
        {"python": ["python"], "sql": ["sql"]},
    )
    profile = CandidateProfile.from_mapping({"primary_skills": ["Python", "SQL"], "target_titles": ["Data Engineer"]})
    result = build_digest(jobs, profile)
    outputs = write_digest_artifacts(result, tmp_path)

    assert set(outputs) == {"json", "markdown", "html", "csv"}
    payload = json.loads(outputs["json"].read_text(encoding="utf-8"))
    assert payload["counts"]["total"] == 1
    assert payload["jobs"][0]["assessment"]["score"] >= 60
    html = outputs["html"].read_text(encoding="utf-8")
    assert "&lt;script&gt;" in html
    assert "<script>" not in html
    with outputs["csv"].open(encoding="utf-8-sig", newline="") as stream:
        assert next(csv.DictReader(stream))["title"] == "Data Engineer <script>"


def test_digest_preserves_apply_url_and_source_attribution(tmp_path: Path) -> None:
    source_meta = {
        "ooccupy_source": {
            "attribution": {"name": "Himalayas", "url": "https://himalayas.app", "required": True},
        },
        "salary_period": "annual",
        "remote_type": "fully_remote",
    }
    jobs = digest_jobs(
        [RawJob(
            title="Senior Data Scientist", company="Acme", url="https://himalayas.app/jobs/role-1",
            apply_url="https://apply.example.test/role-1", description="Python, SQL", source="himalayas",
            published_at=_iso_days_ago(1), location="Indonesia", raw_meta=source_meta,
        )],
        {},
    )
    result = build_digest(jobs, None)
    outputs = write_digest_artifacts(result, tmp_path)

    markdown = outputs["markdown"].read_text(encoding="utf-8")
    html = outputs["html"].read_text(encoding="utf-8")
    payload = json.loads(outputs["json"].read_text(encoding="utf-8"))
    assert "https://apply.example.test/role-1" in markdown
    assert "https://himalayas.app" in markdown
    assert 'href="https://apply.example.test/role-1"' in html
    assert 'href="https://himalayas.app"' in html
    assert payload["jobs"][0]["apply_url"] == "https://apply.example.test/role-1"
    assert payload["jobs"][0]["raw_meta"]["salary_period"] == "annual"
