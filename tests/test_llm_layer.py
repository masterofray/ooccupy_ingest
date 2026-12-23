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


from typing import Any

import pytest

from ooccupy_engine.configs.jobapplyconf import validate_database_url
from ooccupy_engine.jobapply.coverletter import (
    AllProvidersFailedError,
    CoverLetterGenerator,
    ProviderError,
    XAIProvider,
    generate_json_output,
)


class FakeProvider:
    def __init__(self, name: str, responses: list[str | Exception]) -> None:
        self.name = name
        self.model = f"{name}-fixture-model"
        self.responses = list(responses)
        self.calls = 0

    async def generate(self, system: str, user: str) -> str:
        del system, user
        self.calls += 1
        value = self.responses.pop(0) if self.responses else RuntimeError("fixture exhausted")
        if isinstance(value, Exception):
            raise value
        return value


@pytest.mark.asyncio
async def test_fatal_provider_is_disabled_for_rest_of_run() -> None:
    bad = FakeProvider("gemini", [ProviderError("401 key=[REDACTED]", error_code="auth", provider="gemini")])
    good = FakeProvider("openrouter", ["recovered", "still-good"])
    generator = CoverLetterGenerator([bad, good], database=None)

    first = await generator.generate("prompt", system_prompt="system")
    second = await generator.generate("prompt", system_prompt="system")

    assert first.content == "recovered"
    assert second.content == "still-good"
    assert bad.calls == 1
    assert good.calls == 2


@pytest.mark.asyncio
async def test_all_configured_providers_down_raises_clean_failover_error() -> None:
    providers = [
        FakeProvider("gemini", [ProviderError("unavailable", error_code="network", provider="gemini")]),
        FakeProvider("openrouter", [ProviderError("rate limited", error_code="rate_limit", provider="openrouter")]),
        FakeProvider("xai", [ProviderError("unknown model", error_code="unknown_model", provider="xai")]),
        FakeProvider("ollama", [ProviderError("offline", error_code="network", provider="ollama")]),
    ]
    generator = CoverLetterGenerator(providers, database=None)

    with pytest.raises(AllProvidersFailedError):
        await generator.generate("prompt")

    assert [provider.calls for provider in providers] == [1, 1, 1, 1]
    assert "Bearer" not in str(generator._disabled)


@pytest.mark.asyncio
async def test_json_helper_validates_and_retries_once() -> None:
    provider = FakeProvider("fixture", ["not json", '{"decision":"APPLY_READY"}'])
    generator = CoverLetterGenerator([provider], database=None)
    value = await generate_json_output(
        generator,
        system="Return JSON only",
        user="make a decision",
        schema={"type": "object", "required": ["decision"], "properties": {"decision": {"type": "string"}}},
    )
    assert value == {"decision": "APPLY_READY"}
    assert provider.calls == 2


def test_database_url_requires_postgres_dsn_and_rejects_function_url() -> None:
    assert validate_database_url("postgresql://app:secret@db.example.invalid:5432/jobs")
    assert validate_database_url("postgres://app:secret@db.example.invalid/jobs")
    with pytest.raises(ValueError, match="postgres"):
        validate_database_url("https://some-function.neon.tech/ingest")
    with pytest.raises(ValueError, match="postgres"):
        validate_database_url("sqlite:///tmp/jobs.sqlite")


@pytest.mark.asyncio
async def test_xai_provider_uses_official_responses_endpoint_and_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    class Response:
        status_code = 200
        text = ""

        @staticmethod
        def json() -> dict[str, Any]:
            return {"output_text": "fixture result"}

    class Client:
        def __init__(self, **kwargs: Any) -> None:
            del kwargs

        async def __aenter__(self) -> "Client":
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> Response:
            calls.append({"url": url, "headers": headers, "body": json})
            return Response()

    monkeypatch.setattr("ooccupy_engine.jobapply.coverletter.httpx.AsyncClient", Client)
    provider = XAIProvider("fixture-secret", "grok-4.7")
    result = await provider.generate("system", "user")

    assert result == "fixture result"
    assert calls[0]["url"] == "https://api.grok.com/v1/responses"
    assert calls[0]["body"]["model"] == "grok-4.7"
    assert calls[0]["body"]["input"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "user"},
    ]
    assert "fixture-secret" not in str(calls[0]["body"])
