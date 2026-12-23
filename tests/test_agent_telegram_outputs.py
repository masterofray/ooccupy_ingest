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

    monkeypatch.setenv("OLLAMA_AGENT_ENABLED", "true")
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


@pytest.mark.asyncio
async def test_agent_chat_backend_fails_over_to_cloud_after_midrun_local_disconnect() -> None:
    from types import SimpleNamespace
    from ooccupy_engine.agentic.agent import AgentChatBackend
    from ooccupy_engine.agentic.ollama_client import OllamaAllEndpointsFailedError

    class BrokenLocal:
        active_endpoint = "https://vllm.example.test"
        active_model = "qwen3-vllm"

        async def chat(self, *_args, **_kwargs):
            raise OllamaAllEndpointsFailedError("gateway timeout")

    class Cloud:
        providers = ("gemini", "openrouter")
        def __init__(self):
            self.calls = []

        async def generate(self, user_prompt, *, system_prompt=None):
            self.calls.append((user_prompt, system_prompt))
            return SimpleNamespace(content='{"fit_score": 90}', provider="gemini", model="gemini-flash")

    cloud = Cloud()
    backend = AgentChatBackend(BrokenLocal(), cloud)
    output = await backend.chat("strict JSON", "evaluate this job", json_mode=True, task="fit_assessment")

    assert output == '{"fit_score": 90}'
    assert backend.primary is None
    assert backend.active_endpoint == "gemini"
    assert backend.active_model == "gemini/gemini-flash"
    assert cloud.calls[0][0] == "evaluate this job"
    assert "valid JSON object only" in cloud.calls[0][1]


@pytest.mark.asyncio
async def test_agent_chat_backend_prefers_healthy_local_vllm_without_calling_cloud() -> None:
    from ooccupy_engine.agentic.agent import AgentChatBackend

    class Local:
        active_endpoint = "https://vllm.example.test"
        active_model = "qwen3-vllm"
        async def chat(self, system, user, **kwargs):
            assert kwargs["task"] == "cover_letter"
            return "local result"

    class Cloud:
        providers = ("gemini",)
        async def generate(self, *_args, **_kwargs):
            raise AssertionError("cloud should not be called while local succeeds")

    backend = AgentChatBackend(Local(), Cloud())
    assert await backend.chat("system", "user", task="cover_letter") == "local result"
    assert backend.active_model == "qwen3-vllm"


@pytest.mark.asyncio
async def test_agent_pipeline_runs_cloud_only_when_vllm_endpoint_is_not_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace
    from types import SimpleNamespace
    from ooccupy_engine.agentic import agent as agent_module
    from ooccupy_engine.configs.jobapplyconf import load_config

    for name in ("OLLAMA_BASE_URL", "COLAB_API_URL", "KAGGLE_API_URL", "OLLAMA_FALLBACK_URLS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OLLAMA_AGENT_ENABLED", "false")

    class NoLocalClient:
        endpoints: tuple[str, ...] = ()

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "NoLocalClient":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def wait_for_ready(self) -> tuple[bool, str]:
            raise AssertionError("cloud-only mode must not wait for a missing vLLM endpoint")

        async def health_check(self) -> tuple[bool, str]:
            raise AssertionError("cloud-only mode must not probe a missing vLLM endpoint")

    class CloudGenerator:
        providers = ("gemini", "openrouter")

        async def generate(self, _prompt: str, *, system_prompt: str | None = None):
            return SimpleNamespace(content='{"fit_score": 91}', provider="gemini", model="gemini-3.8-flash")

    class CloudOnlyAgent:
        def __init__(self, _app_config: object, _agent_config: object, *, ollama: object, **_kwargs: object) -> None:
            self.backend = ollama

        async def evaluate_job(self, _item: object, *, known_ids: set[str], generate_cover_letter: bool):
            await self.backend.chat("JSON evaluation", "evaluate this job", json_mode=True, task="fit_assessment")
            return replace(_decision(), decision="APPLY_READY", confidence=0.96)

    monkeypatch.setattr(agent_module, "OllamaClient", NoLocalClient)
    monkeypatch.setattr(agent_module, "JobApplyAgent", CloudOnlyAgent)
    monkeypatch.setattr("ooccupy_engine.jobapply.coverletter.make_generator", lambda **_kwargs: CloudGenerator())

    app_config = load_config(
        profile={"target_titles": ["Senior Data Engineer"]},
        output_dir=tmp_path,
        resume_url="https://example.invalid/cv.pdf",
    )
    agent_config = load_ollama_agent_config(max_jobs=1)
    summary = await agent_module.run_agent_pipeline(
        {"jobs": [{"job_id": "cloud-only-job", "title": "Senior Data Engineer"}]},
        app_config,
        agent_config,
        generate_cover_letters=False,
        wait_for_api=True,
    )

    assert summary["status"] == "completed"
    assert summary["processed"] == 1
    assert summary["active_endpoint"] == "gemini"
    assert summary["active_model"] == "gemini/gemini-3.8-flash"
