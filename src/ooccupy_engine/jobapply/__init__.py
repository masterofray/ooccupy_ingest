#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.3.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-14"

"""Job application preparation toolkit for OOccupy.

Turns a scored OOccupy digest into human-reviewed application packets that
match the candidate's target job titles. Generates tailored cover letters
via OpenRouter → Gemini failover and persists every artifact to Neon.
Never submits applications.
"""

from .config      import (ApplicationConfig, 
                          load_tracker_path,
                          load_config)
from .writer      import write_plan
from .tracking    import ApplicationTracker
from .coverletter import (AllProvidersFailedError,
                          CoverLetterGenerator,
                          CoverLetterResult,
                          GeminiProvider,
                          OpenRouterProvider,
                          make_generator)
from .database    import Database, ProviderHealth
from .resume      import ResumeStatus, validate_resume
from .models      import ApplicationPacket, ApplicationPlan
from .planner     import (enrich_with_cover_letters, 
                          plan_applications)

__all__ = ["AllProvidersFailedError",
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
           "write_plan"]