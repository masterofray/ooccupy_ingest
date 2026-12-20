#!/usr/bin/env python3
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.1.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-20"
__modified__   = "2026-12-20"

import json
import pytest
from pathlib import Path
from ooccupy_engine.agentic.agent import AgentDecision, write_agent_outputs
from ooccupy_engine.configs.jobapplyconf import load_ollama_agent_config


def _decision(*, cover_letter: str = "") -> AgentDecision:
    return AgentDecision(
        job_id="agent-job-1",
        title="Senior Data Engineer",
        company="Example Systems",
        job_url="https://example.invalid/jobs/1",
        application_url="https://boards.greenhouse.io/example/jobs/1",
        source="fixture",
        decision="NEEDS_REVIEW",
        fit_score=88,
        confidence=0.72,
        matched_role="Senior Data Engineer",
        location_ok=True,
        visa_ok=True,
        strengths=("Python",),
        gaps=("Cloud platform experience needs review",),
        blocker_reasons=("confidence_below_agent_threshold",),
        reasoning="The agent recommends a human review.",
        cover_letter=cover_letter,
    )


def test_agent_writer_persists_brief_and_cover_file_references(tmp_path: Path) -> None:
    output = tmp_path / "agent-output"
    agent_config = load_ollama_agent_config(max_jobs=5)

    written = write_agent_outputs(
        [_decision(cover_letter="A" * 800)],
        output,
        agent_config,
    )

    kits_dir = Path(written["kits_dir"])
    kit_file = next(kits_dir.glob("*.json"))
    kit = json.loads(kit_file.read_text(encoding="utf-8"))
    brief_path = Path(kit["brief_file"])
    cover_path = Path(kit["cover_letter_file"])

    assert brief_path.is_file()
    assert cover_path.is_file()
    assert "Senior Data Engineer" in brief_path.read_text(encoding="utf-8")
    assert cover_path.read_text(encoding="utf-8") == "A" * 800


@pytest.mark.asyncio
async def test_agent_needs_review_notifies_after_brief_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ooccupy_engine.agentic import agent as agent_module
    from ooccupy_engine.jobapply.notify_telegram import TelegramNotifier
    from ooccupy_engine.configs.jobapplyconf import load_config

    calls: list[list[dict[str, object]]] = []

    async def capture_batch(
        self: TelegramNotifier, packets: list[dict[str, object]]
    ) -> bool:
        calls.append([dict(packet) for packet in packets])
        return True

    class FakeOllamaClient:
        active_endpoint = "fixture"
        active_model = "fixture-model"
        endpoints = ("http://127.0.0.1:11434",)

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "FakeOllamaClient":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def wait_for_ready(self) -> tuple[bool, str]:
            return True, "fixture ready"

    class FakeAgent:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        async def evaluate_job(
            self, _item: object, *, known_ids: set[str], generate_cover_letter: bool
        ) -> AgentDecision:
            return _decision()

    monkeypatch.setattr(agent_module, "OllamaClient", FakeOllamaClient)
    monkeypatch.setattr(agent_module, "JobApplyAgent", FakeAgent)
    monkeypatch.setattr(TelegramNotifier, "send_needs_human_batch", capture_batch)

    app_config = load_config(
        profile={"target_titles": ["Senior Data Engineer"]},
        output_dir=tmp_path,
        resume_url="https://example.invalid/cv.pdf",
    )
    agent_config = load_ollama_agent_config(max_jobs=5)
    summary = await agent_module.run_agent_pipeline(
        {"jobs": [{"job_id": "agent-job-1", "title": "Senior Data Engineer"}]},
        app_config,
        agent_config,
        generate_cover_letters=False,
        wait_for_api=True,
    )

    assert summary["needs_review"] == 1
    assert len(calls) == 1
    assert calls[0][0]["job_id"] == "agent-job-1"
    assert calls[0][0]["reason"] == "confidence_below_agent_threshold"
    brief_path = Path(str(calls[0][0]["brief_file"]))
    assert brief_path.is_file()
