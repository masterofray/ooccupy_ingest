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
__modified__   = "2026-11-30"


import re
from re import Pattern

# ==============================================================================
# Digest Scoring & Artifact Constants (Used by digest.py & renderers.py)
# ==============================================================================
STRONG_MATCH_THRESHOLD:   int = 80
POSSIBLE_MATCH_THRESHOLD: int = 60

BUCKET_STRONG:   str = "strong"
BUCKET_POSSIBLE: str = "possible"
BUCKET_LOW:      str = "low"
BUCKET_UNSCORED: str = "unscored"

JSON_ARTIFACT_FILENAME:     str = "digest.json"
MARKDOWN_ARTIFACT_FILENAME: str = "digest.md"
HTML_ARTIFACT_FILENAME:     str = "digest.html"
CSV_ARTIFACT_FILENAME:      str = "digest.csv"

HTML_DESCRIPTION_MAX_CHARS: int             = 900
CSV_FORMULA_PREFIXES:       tuple[str, ...] = ("=", "+", "-", "@")

# ==============================================================================
# Digest Age-Window Policy
# ==============================================================================
DEFAULT_MAX_AGE_DAYS : int = 30
HARD_MAX_AGE_DAYS    : int = 50

# ==============================================================================
# Ingestion & Field Extraction Constants (Used by digextractors.py & digester.py)
# ==============================================================================
MAX_TITLE_LENGTH:       int = 500
MAX_COMPANY_LENGTH:     int = 300
MAX_LOCATION_LENGTH:    int = 500
MAX_SOURCE_LENGTH:      int = 100
MAX_DESCRIPTION_LENGTH: int = 40_000
MAX_RAW_META_CHARS:     int = 12_000
MAX_META_STRING_VALUE:  int = 1_500

# Keys preserved first when truncating oversized raw_meta payloads
PRIORITY_META_KEYS: tuple[str, ...] = (
    "ooccupy_source",
    "remote_type",
    "salary_period",
    "salary_min_annualized",
    "salary_max_annualized",
    "salary_currency_normalized",
    "role_fingerprint")

REMOTE_SOURCE_SCOPES: frozenset[str] = frozenset({
    "remote_first",
    "remote_only",
    "geo_filtered_remote",
    "worldwide_and_country_restricted",
    "asia_remote"})

CURRENCY_CODES: dict[str, str] = {
    "$":  "USD",
    "€":  "EUR",
    "£":  "GBP",
    "₹":  "INR",
    "RP": "IDR"}

SENIORITY_LEVELS: tuple[str, ...] = (
    "principal",
    "staff",
    "director",
    "manager",
    "lead",
    "senior",
    "mid",
    "junior",
    "entry")

EMPLOYMENT_TYPE_TERMS: tuple[str, ...] = (
    "full-time",
    "full time",
    "part-time",
    "part time",
    "contract",
    "temporary",
    "internship",
    "freelance")

# Precompiled regular expressions for fast single-pass text extraction
REMOTE_TERMS_RE: Pattern[str] = re.compile(
    r"\b(remote|work from home|distributed|anywhere|fully remote|remote-first)\b",
    re.I,
)
HYBRID_TERMS_RE: Pattern[str] = re.compile(r"\bhybrid\b", re.I)
ONSITE_TERMS_RE: Pattern[str] = re.compile(r"\b(on[- ]?site|in[- ]office|office[- ]based)\b", re.I)

MONEY_RE: Pattern[str] = re.compile(
    r"(?P<currency>USD|EUR|GBP|INR|IDR|CAD|AUD|SGD|PHP|JPY|CHF|\$|€|£|₹|Rp)\s*"
    r"(?P<first>\d[\d,]*(?:\.\d+)?)\s*(?P<suffix>[kKmM])?"
    r"(?:\s*(?:-|–|to)\s*(?:USD|EUR|GBP|INR|IDR|CAD|AUD|SGD|PHP|JPY|CHF|\$|€|£|₹|Rp)?\s*"
    r"(?P<second>\d[\d,]*(?:\.\d+)?)\s*(?P<suffix2>[kKmM])?)?",
    re.I)

VISA_POSITIVE_RE: Pattern[str] = re.compile(
    r"\b(visa sponsorship available|sponsor(?:s|ing)? (?:a )?work visa|will sponsor|"
    r"sponsorship provided|visa support available|relocation and visa support)\b",
    re.I)
VISA_NEGATIVE_RE: Pattern[str] = re.compile(
    r"\b(no|not|without|unable to provide|cannot provide|do not offer)\s+(?:visa )?sponsorship\b",
    re.I)

SENIORITY_TITLE_PATTERNS: tuple[tuple[str, Pattern[str]], ...] = tuple(
    (level, re.compile(rf"\b{re.escape(level)}\b", re.I))
    for level in SENIORITY_LEVELS)
    
SENIORITY_OPENING_PATTERNS: tuple[tuple[str, Pattern[str]], ...] = tuple(
    (level, re.compile(rf"\b(?:this is a|we are hiring a|seeking a)\s+{re.escape(level)}\b", re.I))
    for level in SENIORITY_LEVELS)

if __name__ == "__main__":
    pass


