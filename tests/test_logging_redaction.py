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
import logging
from ooccupy_engine.configs.logger import JsonFormatter, sanitize_log_text


def test_log_formatter_redacts_dsn_bearer_and_environment_secret(monkeypatch) -> None:
    monkeypatch.setenv("XAI_API_KEY", "xai-fixture-secret-123456")
    record = logging.LogRecord(
        name="ooccupy_engine.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="request failed dsn=%s authorization=Bearer %s key=%s",
        args=(
            "postgresql://user:db-password@db.example.test:5432/jobs",
            "fixture-bearer-token-123456",
            "xai-fixture-secret-123456",
        ),
        exc_info=None,
    )
    output = JsonFormatter().format(record)
    payload = json.loads(output)
    message = payload["message"]

    assert "db-password" not in message
    assert "fixture-bearer-token-123456" not in message
    assert "xai-fixture-secret-123456" not in message
    assert "[REDACTED]" in message


def test_sanitize_log_text_redacts_query_tokens_and_url_credentials() -> None:
    text = sanitize_log_text(
        "https://alice:password@host.example/path?access_token=token123456"
    )
    assert "alice" not in text
    assert "password@" not in text
    assert "token123456" not in text
