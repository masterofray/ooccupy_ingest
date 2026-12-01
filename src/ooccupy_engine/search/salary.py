"""Compensation period normalization inspired by JobSpy's typed salary model.

Amounts are never FX-converted. Annualized values are only comparable when the
source currency is known and the period is explicit or unambiguously stated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_PERIOD_ALIASES = {
    "hour": "hourly", "hourly": "hourly", "hr": "hourly", "perhour": "hourly",
    "day": "daily", "daily": "daily", "perday": "daily",
    "week": "weekly", "weekly": "weekly", "perweek": "weekly",
    "month": "monthly", "monthly": "monthly", "permonth": "monthly",
    "year": "annual", "yearly": "annual", "annual": "annual", "annually": "annual", "peryear": "annual",
}
_ANNUAL_FACTORS = {"hourly": 2080, "daily": 260, "weekly": 52, "monthly": 12, "annual": 1}
_PERIOD_PATTERNS = (
    ("hourly", re.compile(r"\b(?:per\s+hour|hourly|/\s*hr|/\s*hour)\b", re.I)),
    ("daily", re.compile(r"\b(?:per\s+day|daily|/\s*day)\b", re.I)),
    ("weekly", re.compile(r"\b(?:per\s+week|weekly|/\s*week)\b", re.I)),
    ("monthly", re.compile(r"\b(?:per\s+month|monthly|/\s*month)\b", re.I)),
    ("annual", re.compile(r"\b(?:per\s+year|annually|annual(?:ly)?|yearly|/\s*year)\b", re.I)),
)


@dataclass(slots=True, frozen=True)
class AnnualizedCompensation:
    minimum: int | None
    maximum: int | None
    currency: str | None
    source_period: str | None


def normalize_salary_period(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    key = re.sub(r"[^a-z]", "", value.casefold())
    return _PERIOD_ALIASES.get(key)


def infer_salary_period(text: str, declared: object = None) -> str | None:
    normalized = normalize_salary_period(declared)
    if normalized:
        return normalized
    for period, pattern in _PERIOD_PATTERNS:
        if pattern.search(text):
            return period
    return None


def annualize_compensation(
    minimum: int | None,
    maximum: int | None,
    currency: str | None,
    period: str | None,
) -> AnnualizedCompensation:
    normalized_period = normalize_salary_period(period)
    if normalized_period is None or not currency:
        return AnnualizedCompensation(None, None, currency, normalized_period)
    factor = _ANNUAL_FACTORS[normalized_period]
    return AnnualizedCompensation(
        round(minimum * factor) if minimum is not None else None,
        round(maximum * factor) if maximum is not None else None,
        currency.upper(),
        normalized_period,
    )
