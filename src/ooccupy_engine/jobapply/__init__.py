#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.4.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-18"

"""Job application preparation & Agentic AI toolkit for OOccupy.

Config lives centrally in ``ooccupy_engine.configs.jobapplyconf`` and
``ooccupy_engine.configs/configuration.ini``.
"""

from ..configs.jobapplyconf import (
    ApplicationConfig,
    OllamaAgentConfig,
    load_config,
    load_ollama_agent_config,
    load_tracker_path,
)
from ..agentic import (
    AgentDecision,
    JobApplyAgent,
    OllamaClient,
    run_agent_pipeline,
)
from .coverletter import (
    AllProvidersFailedError,
    CoverLetterGenerator,
    CoverLetterResult,
    GeminiProvider,
    OllamaProvider,
    OpenRouterProvider,
    make_generator,
)
from .database import Database, ProviderHealth
from .models import ApplicationPacket, ApplicationPlan
from .planner import enrich_with_cover_letters, plan_applications
from .resume import ResumeStatus, validate_resume
from .tracking import ApplicationTracker
from .writer import write_plan

__all__ = [
    "AgentDecision",
    "AllProvidersFailedError",
    "ApplicationConfig",
    "ApplicationPacket",
    "ApplicationPlan",
    "ApplicationTracker",
    "CoverLetterGenerator",
    "CoverLetterResult",
    "Database",
    "GeminiProvider",
    "JobApplyAgent",
    "OllamaAgentConfig",
    "OllamaClient",
    "OllamaProvider",
    "OpenRouterProvider",
    "ProviderHealth",
    "ResumeStatus",
    "enrich_with_cover_letters",
    "load_config",
    "load_ollama_agent_config",
    "load_tracker_path",
    "make_generator",
    "plan_applications",
    "run_agent_pipeline",
    "validate_resume",
    "write_plan",
]
