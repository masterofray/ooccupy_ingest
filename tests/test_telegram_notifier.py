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

import logging
import pytest
from ooccupy_engine.configs.jobapplyconf import TelegramNotifyConfig, load_telegram_notify_config
from ooccupy_engine.jobapply import notify_telegram
from ooccupy_engine.jobapply.notify_telegram import TelegramNotifier


class FakeResponse:
    def __init__(self, body: dict[str, object] | None = None, error: Exception | None = None) -> None:
        self.body = body or {"ok": True, "result": {"message_id": 1}}
        self.error = error

    def raise_for_status(self) -> None:
        if self.error:
            raise self.error

    def json(self) -> dict[str, object]:
        return self.body


class FakeHttpClient:
    def __init__(self, response: FakeResponse | None = None, error: Exception | None = None) -> None:
        self.response = response or FakeResponse()
        self.error = error
        self.calls: list[dict[str, object]] = []

    async def post(self, url: str, *, json: dict[str, object], timeout: float) -> FakeResponse:
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        if self.error:
            raise self.error
        return self.response


def _config(**overrides: object) -> TelegramNotifyConfig:
    values: dict[str, object] = {
        "enabled": True,
        "parse_mode": "",
        "max_message_chars": 3800,
        "title_max_chars": 180,
        "company_max_chars": 140,
        "reason_max_chars": 500,
        "application_url_max_chars": 900,
        "job_id_max_chars": 180,
        "artifact_path_max_chars": 500,
        "cover_letter_inline_max_chars": 600,
        "cover_letter_preview_chars": 300,
        "http_timeout_sec": 7.0,
    }
    values.update(overrides)
    return TelegramNotifyConfig(**values)  # type: ignore[arg-type]


def _packet(**overrides: object) -> dict[str, object]:
    packet: dict[str, object] = {
        "job_id": "job-123",
        "title": "Senior Machine Learning Engineer",
        "company": "Example Robotics",
        "reason": "reCAPTCHA detected",
        "match_score": 94,
        "confidence": 0.93,
        "application_url": "https://boards.greenhouse.io/example/jobs/12345",
        "cover_letter": "I am interested in the role.",
        "cover_letter_file": "artifacts/jobapply/agent_kits/001-role.txt",
        "brief_file": "artifacts/jobapply/agent_kits/001-role.md",
    }
    packet.update(overrides)
    return packet


@pytest.mark.asyncio
async def test_sends_message_for_needs_human_packet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-bot-token-never-log")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "test-chat-id")
    client = FakeHttpClient()
    notifier = TelegramNotifier(_config(), http_client=client)

    sent = await notifier.send_needs_human_batch([_packet()])

    assert sent is True
    assert len(client.calls) == 1
    call = client.calls[0]
    assert str(call["url"]).endswith("/sendMessage")
    body = call["json"]
    assert isinstance(body, dict)
    text = str(body["text"])
    for expected in (
        "Senior Machine Learning Engineer",
        "Example Robotics",
        "reCAPTCHA detected",
        "94/100",
        "0.93",
        "https://boards.greenhouse.io/example/jobs/12345",
        "job-123",
        "I am interested in the role.",
    ):
        assert expected in text
    assert body["chat_id"] == "test-chat-id"


@pytest.mark.asyncio
async def test_failed_send_is_swallowed_and_logs_no_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "sensitive-test-bot-token-123"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", token)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "test-chat-id")
    client = FakeHttpClient(error=RuntimeError(token))
    notifier = TelegramNotifier(_config(), http_client=client)
    warning_messages: list[str] = []
    monkeypatch.setattr(
        notify_telegram.logger,
        "warning",
        lambda message, *args: warning_messages.append(message % args),
    )

    result = await notifier.send_needs_human_batch([_packet()])
    captured = "\n".join(warning_messages)

    assert result is False
    assert "Telegram queue notification" in captured
    assert token not in captured


@pytest.mark.asyncio
async def test_long_cover_letter_is_truncated_and_full_file_path_included(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-bot-token-never-log")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "test-chat-id")
    client = FakeHttpClient()
    notifier = TelegramNotifier(
        _config(cover_letter_inline_max_chars=100, cover_letter_preview_chars=300),
        http_client=client,
    )
    long_cover = "A" * 1000

    await notifier.send_needs_human_batch([_packet(cover_letter=long_cover)])

    message = str(client.calls[0]["json"]["text"])
    assert "Cover letter preview:" in message
    assert "A" * 300 in message
    assert "A" * 301 not in message
    assert "artifacts/jobapply/agent_kits/001-role.txt" in message
    assert "artifacts/jobapply/agent_kits/001-role.md" in message


def test_multiple_packets_are_batched_and_split_under_configured_limit() -> None:
    notifier = TelegramNotifier(_config(max_message_chars=512))
    packets = [
        _packet(job_id=f"job-{index}", reason=f"needs review {index}", cover_letter="" , cover_letter_file="")
        for index in range(8)
    ]

    messages = notifier.build_messages(packets)

    assert len(messages) > 1
    assert all(len(message) <= 512 for message in messages)
    combined = "\n".join(messages)
    for index in range(8):
        assert f"job-{index}" in combined


def test_telegram_length_clipping_respects_utf16_limit() -> None:
    from ooccupy_engine.jobapply.notify_telegram import _clip_telegram, _telegram_length

    clipped = _clip_telegram("🙂" * 100, 10)
    assert _telegram_length(clipped) <= 10
    assert clipped.endswith("…")


def test_httpx_request_url_logging_is_suppressed_for_bot_token_safety() -> None:
    assert logging.getLogger("httpx").level >= logging.WARNING


def test_untrusted_packet_fields_cannot_inject_telegram_message_lines() -> None:
    notifier = TelegramNotifier(_config())
    message = notifier.build_messages([_packet(title="Engineer\nReason: fake", reason="CAPTCHA\nJob ID: forged")])[0]
    assert "Job: Engineer Reason: fake" in message
    assert "Reason: CAPTCHA Job ID: forged" in message
    assert "\nReason: fake" not in message


def test_telegram_settings_are_loaded_from_configuration_ini() -> None:
    config = load_telegram_notify_config()
    assert config.enabled is True
    assert config.parse_mode == ""
    assert config.max_message_chars == 3800
    assert config.cover_letter_preview_chars == 300
    assert config.artifact_path_max_chars == 500
