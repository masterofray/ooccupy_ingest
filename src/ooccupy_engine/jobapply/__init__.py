"""Job application preparation toolkit for OOccupy.

Turns a scored OOccupy digest into human-reviewed application packets that
match the candidate's target job titles. Generates tailored cover letters
via OpenRouter → Gemini failover and persists every artifact to Neon.
Never submits applications.
"""
from .config import ApplicationConfig, load_config, load_tracker_path
from .coverletter import (
    AllProvidersFailedError,
    CoverLetterGenerator,
    CoverLetterResult,
    GeminiProvider,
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
    "AllProvidersFailedError",
    "ApplicationConfig",
    "ApplicationPacket",
    "ApplicationPlan",
    "ApplicationTracker",
    "CoverLetterGenerator",
    "CoverLetterResult",
    "Database",
    "GeminiProvider",
    "OpenRouterProvider",
    "ProviderHealth",
    "ResumeStatus",
    "enrich_with_cover_letters",
    "load_config",
    "load_tracker_path",
    "make_generator",
    "plan_applications",
    "validate_resume",
    "write_plan",
]