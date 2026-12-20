#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.0.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-18"
__modified__   = "2026-12-18"

"""Fail-soft email notification helper for OOccupy Agentic AI alerts.

Sends email alerts (errors, Ollama unreachable, failover activations,
Colab/Kaggle quota warnings) to ``aryanto.dandan@gmail.com`` using SMTP
(default: Gmail STARTTLS on port 587).

Required environment variables (keep in GitHub Secrets / Colab Secrets):
  - ``SMTP_USER`` (default: falls back to ``alert_email``)
  - ``SMTP_PASSWORD`` or ``GMAIL_APP_PASSWORD`` (16-char Gmail App Password)

If credentials are missing, the notifier logs a WARNING and returns
``False`` without crashing the pipeline.
"""

import asyncio
import os
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage

from ..configs import logger
from ..configs.jobapplyconf import (
    DEFAULT_AGENTIC_ALERT_EMAIL,
    DEFAULT_SMTP_HOST,
    DEFAULT_SMTP_PORT,
    DEFAULT_SMTP_TIMEOUT_SEC,
    DEFAULT_SMTP_USE_TLS,
)


class EmailNotifier:
    """Thread-safe, fail-soft SMTP email alert sender."""

    def __init__(
        self,
        *,
        to_email: str = DEFAULT_AGENTIC_ALERT_EMAIL,
        smtp_host: str = DEFAULT_SMTP_HOST,
        smtp_port: int = DEFAULT_SMTP_PORT,
        use_tls: bool = DEFAULT_SMTP_USE_TLS,
        smtp_user: str | None = None,
        smtp_password: str | None = None,
    ) -> None:
        self.to_email = to_email.strip()
        self.smtp_host = smtp_host.strip()
        self.smtp_port = int(smtp_port)
        self.use_tls = bool(use_tls)
        self.smtp_user = (smtp_user or os.getenv("SMTP_USER", "") or self.to_email).strip()
        self._smtp_password = (
            smtp_password
            or os.getenv("SMTP_PASSWORD", "")
            or os.getenv("GMAIL_APP_PASSWORD", "")
        ).strip()

    @property
    def is_configured(self) -> bool:
        """True only when recipient, sender, and SMTP password are available."""
        return bool(self.to_email and self.smtp_user and self._smtp_password)

    def send_sync(self, subject: str, body: str, *, level: str = "INFO") -> bool:
        """Send an alert email synchronously (fail-soft, never raises)."""
        if not self.is_configured:
            logger.warning(
                "Email alert skipped (SMTP_PASSWORD / GMAIL_APP_PASSWORD not set): [%s] %s",
                level, subject,
            )
            return False

        msg = EmailMessage()
        msg["Subject"] = f"[OOccupy Agentic | {level.upper()}] {subject}"
        msg["From"] = self.smtp_user
        msg["To"] = self.to_email
        timestamp = datetime.now(UTC).isoformat()
        msg.set_content(f"Time (UTC): {timestamp}\nSeverity  : {level.upper()}\n\n{body}\n")

        try:
            logger.debug(
                "Sending email alert to %s via %s:%d (subject=%r).",
                self.to_email, self.smtp_host, self.smtp_port, subject,
            )
            with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=DEFAULT_SMTP_TIMEOUT_SEC) as server:
                if self.use_tls:
                    server.starttls()
                server.login(self.smtp_user, self._smtp_password)
                server.send_message(msg)
            logger.info("Sent email alert [%s] '%s' to %s.", level.upper(), subject, self.to_email)
            return True
        except Exception as exc:
            # Never log SMTP password or raw credentials.
            logger.error("Failed to send email alert '%s': %s: %s", subject, type(exc).__name__, exc)
            return False

    async def send(self, subject: str, body: str, *, level: str = "INFO") -> bool:
        """Async wrapper around :meth:`send_sync` using a worker thread."""
        return await asyncio.to_thread(self.send_sync, subject, body, level=level)
