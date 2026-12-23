#!/usr/bin/env python3

from __future__ import annotations

__author__ = "Aryanto"
__copyright__ = "Copyright 2026, Masterofray/OOccupy"
__license__ = "GNU_Public"
__version__ = "1.0.0"
__status__ = "Development"
__created__ = "2026-12-20"

"""Fail-soft Telegram notifications for the human application-review queue.

Bot credentials and destination are read only from TELEGRAM_BOT_TOKEN and
TELEGRAM_CHAT_ID. Telegram is a notification channel only; this module never
changes application state or triggers browser actions.
"""

import html
import logging
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

# HTTPX includes request URLs in its INFO request log records. Telegram places
# the bot token in the URL path, so suppress those records process-wide.
logging.getLogger("httpx").setLevel(logging.WARNING)

from ..configs import logger
from ..configs.jobapplyconf import TelegramNotifyConfig, load_telegram_notify_config

_MARKDOWN_V2_SPECIAL = re.compile(r"([_\*\[\]\(\)~`>#+\-=|{}.!\\])")


def _one_line(value: object) -> str:
    """Keep untrusted single-field values from injecting message lines."""
    return re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()


def _clip(value: object, limit: int, *, suffix: str = "…") -> str:
    text = str(value or "").strip()
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= len(suffix):
        return text[:limit]
    return text[: limit - len(suffix)].rstrip() + suffix


def _telegram_length(value: str) -> int:
    """Count UTF-16 code units, matching Telegram's message length accounting."""
    return len(value.encode("utf-16-le")) // 2


def _clip_telegram(value: str, max_units: int) -> str:
    """Clip text to a UTF-16-unit budget without splitting a code point."""
    if max_units <= 0:
        return ""
    if _telegram_length(value) <= max_units:
        return value
    # Reserve one UTF-16 unit for the truncation marker.
    content_budget = max(0, max_units - 1)
    result: list[str] = []
    used = 0
    for character in value:
        units = 2 if ord(character) > 0xFFFF else 1
        if used + units > content_budget:
            break
        result.append(character)
        used += units
    return "".join(result).rstrip() + "…"


def _escape(value: object, parse_mode: str) -> str:
    text = str(value or "")
    mode = parse_mode.casefold()
    if mode == "html":
        return html.escape(text, quote=True)
    if mode == "markdownv2":
        return _MARKDOWN_V2_SPECIAL.sub(r"\\\1", text)
    return text


class TelegramNotifier:
    """Send one or more NEEDS_HUMAN queue packets without raising on failure."""

    API_BASE_URL = "https://api.telegram.org/bot{token}/sendMessage"

    def __init__(
        self,
        config: TelegramNotifyConfig | None = None,
        *,
        http_client: Any | None = None,
    ) -> None:
        self.config = config or load_telegram_notify_config()
        self._token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self._chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        self._http_client = http_client

    def _cover_letter_lines(self, packet: Mapping[str, Any]) -> list[str]:
        cover = str(packet.get("cover_letter") or "").strip()
        cover_path = _clip(
            _one_line(packet.get("cover_letter_file")),
            self.config.artifact_path_max_chars,
        )
        brief_path = _clip(
            _one_line(packet.get("brief_file")),
            self.config.artifact_path_max_chars,
        )
        if not cover and not cover_path:
            return []

        if cover and len(cover) <= self.config.cover_letter_inline_max_chars:
            return ["Cover letter:", _escape(cover, self.config.parse_mode)]

        lines: list[str] = []
        if cover:
            preview = _clip(cover, self.config.cover_letter_preview_chars, suffix="")
            lines.extend(["Cover letter preview:", _escape(preview, self.config.parse_mode)])
        if cover_path:
            lines.append(f"Full cover letter file: {_escape(_clip(cover_path, self.config.artifact_path_max_chars), self.config.parse_mode)}")
        if brief_path:
            lines.append(f"Full brief: {_escape(_clip(brief_path, self.config.artifact_path_max_chars), self.config.parse_mode)}")
        return lines

    def _render_packet(self, packet: Mapping[str, Any], index: int) -> str:
        title = _escape(_clip(
            _one_line(packet.get("title") or "(untitled)"), self.config.title_max_chars
        ), self.config.parse_mode)
        company = _escape(_clip(
            _one_line(packet.get("company") or "(unknown company)"), self.config.company_max_chars
        ), self.config.parse_mode)
        reason = _escape(_clip(
            _one_line(packet.get("reason") or "human review required"), self.config.reason_max_chars
        ), self.config.parse_mode)
        application_url = _escape(_clip(
            _one_line(packet.get("application_url") or "(not provided)"),
            self.config.application_url_max_chars,
        ), self.config.parse_mode)
        job_id = _escape(_clip(
            _one_line(packet.get("job_id") or "(not provided)"), self.config.job_id_max_chars
        ), self.config.parse_mode)
        brief_path = _one_line(packet.get("brief_file"))

        score_raw = packet.get("match_score", packet.get("fit_score", packet.get("score")))
        score_text = f"{score_raw}/100" if score_raw is not None and str(score_raw) else "not available"
        try:
            confidence = float(packet.get("confidence", packet.get("agent_confidence", 0.0)))
            confidence_text = f"{confidence:.2f}"
        except (TypeError, ValueError):
            confidence_text = "not available"

        lines = [
            f"[{index}] NEEDS_HUMAN",
            f"Job: {title}",
            f"Company: {company}",
            f"Reason: {reason}",
            f"Match score: {score_text}",
            f"Agent confidence: {confidence_text}",
            f"Application URL: {application_url}",
            f"Job ID: {job_id}",
        ]
        lines.extend(self._cover_letter_lines(packet))
        if brief_path and not any(line.startswith("Full brief:") for line in lines):
            lines.append(f"Brief file: {_escape(_clip(brief_path, self.config.artifact_path_max_chars), self.config.parse_mode)}")
        return "\n".join(lines)

    def build_messages(self, packets: Sequence[Mapping[str, Any]]) -> list[str]:
        """Render queue packets into Telegram-safe chunks below the configured limit."""
        valid = [packet for packet in packets if isinstance(packet, Mapping)]
        if not valid:
            return []

        limit = self.config.max_message_chars
        header = f"OOccupy NEEDS_HUMAN review queue ({len(valid)} job(s))\n\n"
        messages: list[str] = []
        current = header
        item_index = 0

        for packet in valid:
            item_index += 1
            block = self._render_packet(packet, item_index)
            candidate = current + ("\n\n" if current != header else "") + block
            if _telegram_length(candidate) <= limit:
                current = candidate
                continue

            if current != header:
                messages.append(current)
                current = header

            separator = ""
            available = limit - _telegram_length(current) - _telegram_length(separator)
            if _telegram_length(block) > available:
                block = _clip_telegram(block, max(0, available))
            current += separator + block

        if current != header:
            messages.append(current)
        return messages

    async def send_needs_human_batch(self, packets: Sequence[Mapping[str, Any]]) -> bool:
        """Send one batched notification (or length-limited chunks); never raises."""
        if not packets:
            return True
        if not self.config.enabled:
            logger.debug("Telegram queue notifications are disabled in configuration.")
            return False
        if not self._token or not self._chat_id:
            logger.warning(
                "Telegram queue notification skipped: TELEGRAM_BOT_TOKEN and/or "
                "TELEGRAM_CHAT_ID are unavailable in the environment."
            )
            return False

        try:
            messages = self.build_messages(packets)
        except Exception as exc:
            logger.warning(
                "Telegram queue message rendering failed (%s); the human-review queue remains recorded.",
                type(exc).__name__,
            )
            return False
        if not messages:
            return True

        endpoint = self.API_BASE_URL.format(token=self._token)
        payload_base: dict[str, Any] = {"chat_id": self._chat_id}
        if self.config.parse_mode:
            payload_base["parse_mode"] = self.config.parse_mode

        all_sent = True
        try:
            if self._http_client is not None:
                for index, message in enumerate(messages, start=1):
                    try:
                        response = await self._http_client.post(
                            endpoint,
                            json={**payload_base, "text": message},
                            timeout=self.config.http_timeout_sec,
                        )
                        response.raise_for_status()
                        body = response.json()
                        if not isinstance(body, dict) or body.get("ok") is not True:
                            raise RuntimeError("Telegram API returned a non-ok response")
                    except Exception as exc:
                        all_sent = False
                        logger.warning(
                            "Telegram queue notification chunk %d/%d failed (%s); "
                            "the human-review queue remains recorded.",
                            index, len(messages), type(exc).__name__,
                        )
                return all_sent

            async with httpx.AsyncClient(timeout=self.config.http_timeout_sec) as client:
                for index, message in enumerate(messages, start=1):
                    try:
                        response = await client.post(
                            endpoint,
                            json={**payload_base, "text": message},
                        )
                        response.raise_for_status()
                        body = response.json()
                        if not isinstance(body, dict) or body.get("ok") is not True:
                            raise RuntimeError("Telegram API returned a non-ok response")
                    except Exception as exc:
                        all_sent = False
                        logger.warning(
                            "Telegram queue notification chunk %d/%d failed (%s); "
                            "the human-review queue remains recorded.",
                            index, len(messages), type(exc).__name__,
                        )
        except Exception as exc:
            # Do not stringify exceptions: their URL may contain the bot token.
            logger.warning(
                "Telegram queue notification transport failed (%s); "
                "the human-review queue remains recorded.",
                type(exc).__name__,
            )
            return False
        return all_sent


__all__ = ["TelegramNotifier"]
