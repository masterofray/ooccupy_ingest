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
__modified__   = "2026-12-19"

import pytest
from dataclasses import replace
from ooccupy_engine.agentic.ollama_client import OllamaClient
from ooccupy_engine.configs.jobapplyconf import load_ollama_agent_config

@pytest.mark.asyncio
async def test_health_check_requires_configured_model_to_be_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = replace(
        load_ollama_agent_config(base_url="https://gateway.example.invalid", model="qwen-fixture:7b"),
        fallback_urls=(),
        fallback_models=(),
    )
    client = OllamaClient(cfg)

    async def healthy_but_wrong_model(_endpoint: str):
        return True, ["llama-fixture:3b"], "ok (1 model(s))"

    monkeypatch.setattr(client, "check_endpoint", healthy_but_wrong_model)
    ok, detail = await client.health_check()

    assert not ok
    assert "none of the configured models are installed" in detail


@pytest.mark.asyncio
async def test_health_check_accepts_installed_configured_model(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = replace(
        load_ollama_agent_config(base_url="https://gateway.example.invalid", model="qwen-fixture:7b"),
        fallback_urls=(),
        fallback_models=(),
    )
    client = OllamaClient(cfg)

    async def has_configured_model(_endpoint: str):
        return True, ["qwen-fixture:7b"], "ok (1 model(s))"

    monkeypatch.setattr(client, "check_endpoint", has_configured_model)
    ok, detail = await client.health_check()

    assert ok
    assert "configured model installed" in detail
    assert client.active_model == "qwen-fixture:7b"
