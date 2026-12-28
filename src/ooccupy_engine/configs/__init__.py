#!/usr/bin/env python3

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.3.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-18"

import os
from configparser import ConfigParser
from pathlib import Path

from .config import JOOBLE_COUNTRY_HOSTS, Settings, SourceConfig, SourceDefaults, diagnose_jooble_url, load_registry, validate_jooble_url
from .jobapplyconf import (
    ApplicationConfig,
    BLOCKED_DOMAINS,
    COVER_LETTER_CONCURRENCY,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OLLAMA_BASE_URL,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OPENROUTER_MODEL,
    OllamaAgentConfig,
    TelegramNotifyConfig,
    load_telegram_notify_config,
    load_config,
    load_ollama_agent_config,
    load_tracker_path,
)
from .logger import configure_logging

LocDir = Path(__file__).resolve().parent
_cfg = ConfigParser(interpolation=None)
_cfg.read(LocDir / "configuration.ini", encoding="utf-8")

level = (
    os.getenv("LOG_LEVEL")
    or os.getenv("LOG_VERBOSE")
    or _cfg.get("logging", "level", fallback="INFO")
).strip().upper()
stream = (
    os.getenv("LOG_STREAM")
    or _cfg.get("logging", "stream", fallback="stderr")
).strip().lower()
logger = configure_logging(level=level, stream=stream)

__all__ = [
    "ApplicationConfig",
    "BLOCKED_DOMAINS",
    "COVER_LETTER_CONCURRENCY",
    "DEFAULT_GEMINI_MODEL",
    "DEFAULT_OLLAMA_BASE_URL",
    "DEFAULT_OLLAMA_MODEL",
    "DEFAULT_OPENROUTER_MODEL",
    "JOOBLE_COUNTRY_HOSTS",
    "OllamaAgentConfig",
    "diagnose_jooble_url",
    "validate_jooble_url",
    "TelegramNotifyConfig",
    "load_telegram_notify_config",
    "Settings",
    "SourceConfig",
    "SourceDefaults",
    "configure_logging",
    "load_config",
    "load_ollama_agent_config",
    "load_registry",
    "load_tracker_path",
    "logger",
]
