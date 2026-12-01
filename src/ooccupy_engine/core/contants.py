#!/usr/bin/env python3

from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-11-29"

from re import Pattern, compile as re_compile

# ==============================================================================
# Validation & Schema Constants
# ==============================================================================
ALLOWED_HTTP_SCHEMES:   frozenset[str] = frozenset({"http", "https"})
ALLOWED_SALARY_PERIODS: frozenset[str] = frozenset({
    "hourly",
    "daily",
    "weekly",
    "monthly",
    "annual",
})
ALLOWED_REMOTE_TYPES:   frozenset[str] = frozenset({
    "fully_remote",
    "hybrid",
    "onsite",
    "unknown",
})

# Score clamping boundaries (inclusive)
MIN_SCORE: int = 0
MAX_SCORE: int = 100

# Default fallback values
DEFAULT_SOURCE:      str = "unknown"
DEFAULT_REMOTE_TYPE: str = "unknown"

# Precompiled whitespace pattern for fast normalization
WHITESPACE_PATTERN: Pattern[str] = re_compile(r"\s+")