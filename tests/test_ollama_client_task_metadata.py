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
__created__    = "2026-12-21"
__modified__   = "2026-12-21"

import httpx
import pytest
from dataclasses import replace
from ooccupy_engine.agentic.ollama_client import OllamaClient
from ooccupy_engine.configs.jobapplyconf import load_ollama_agent_config


@pytest.mark.asyncio
async def test_chat_uses_gateway_root_native_route_and_task_metadata() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("Authorization")
        captured["task_header"] = request.headers.get("X-OOccupy-Task")
        captured["payload"] = __import__("json").loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"message": {"content": '{"fit_score": 90}'}})

    cfg = replace(
        load_ollama_agent_config(
            base_url="https://colab-gateway.example.test",
            model="qwen3:4b",
            api_key="fixture-token-never-log-this",
        ),
        fallback_urls=(),
        fallback_models=(),
        max_retries=1,
    )
    client = OllamaClient(cfg)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    try:
        result = await client.chat(
            "Evaluate fit.",
            "Job description data.",
            json_mode=True,
            task="fit_assessment",
        )
    finally:
        await client.aclose()

    payload = captured["payload"]
    assert result == '{"fit_score": 90}'
    assert captured["url"] == "https://colab-gateway.example.test/api/chat"
    assert captured["authorization"] == "Bearer fixture-token-never-log-this"
    assert captured["task_header"] == "fit_assessment"
    assert "ooccupy_task" not in payload
    assert payload["format"] == "json"
    assert payload["options"]["temperature"] == cfg.temperature
    assert payload["options"]["num_predict"] == cfg.max_tokens
    # Frequency/presence penalties are intentionally not sent to native /api/chat.
    assert "frequency_penalty" not in payload["options"]
    assert "presence_penalty" not in payload["options"]


@pytest.mark.asyncio
async def test_chat_omits_task_metadata_when_not_requested() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = __import__("json").loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"message": {"content": "ok"}})

    cfg = replace(
        load_ollama_agent_config(base_url="https://gateway.example.test", model="fixture-model"),
        fallback_urls=(),
        fallback_models=(),
        max_retries=1,
    )
    client = OllamaClient(cfg)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        assert await client.chat("system", "user") == "ok"
    finally:
        await client.aclose()

    assert "ooccupy_task" not in captured["payload"]


def test_chat_rejects_unknown_task_before_network_request() -> None:
    cfg = replace(
        load_ollama_agent_config(base_url="https://gateway.example.test", model="fixture-model"),
        fallback_urls=(),
        fallback_models=(),
    )
    client = OllamaClient(cfg)

    with pytest.raises(ValueError, match="Unsupported OOCCupy task"):
        # Validation happens before the HTTP client is created or a request runs.
        import asyncio

        asyncio.run(client.chat("system", "user", task="visit_arbitrary_url"))
