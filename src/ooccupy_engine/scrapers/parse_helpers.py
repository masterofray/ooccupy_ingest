#!/usr/bin/env python3

from __future__ import annotations
"""Low-level parsing helpers shared by the JSON and RSS parsers."""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-01"

from typing          import Any
from collections.abc import Mapping
from datetime        import UTC, datetime
from email.utils     import parsedate_to_datetime
from ..configs       import logger


def _string(value: Any) -> str | None:
    """Coerce a scalar into a trimmed string, or return None."""
    try:
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        return None
    except Exception as exc:
        logger.debug("_string failed (type=%s): %s", type(value).__name__, exc)
        return None


def _iso_date(value: Any) -> str | None:
    """Convert various date shapes into an ISO-8601 UTC string."""
    try:
        if isinstance(value, (int, float)):
            try:
                timestamp = value / 1000 if value >= 1_000_000_000_000 else value
                return datetime.fromtimestamp(timestamp, tz=UTC).isoformat()
            except (OverflowError, OSError, ValueError) as exc:
                logger.debug("_iso_date numeric branch failed: %s", exc)
                return None
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(value.strip())
            except (TypeError, ValueError, OverflowError) as exc:
                logger.debug("_iso_date string branch failed: %s", exc)
                return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat()
    except Exception as exc:
        logger.debug("_iso_date unexpected failure: %s", exc)
        return None


def _lookup(value: Any, path: str | None) -> Any:
    """Read a dot-delimited path from mappings without throwing on missing fields."""
    try:
        if not path:
            return value
        current = value
        for segment in path.split("."):
            if isinstance(current, Mapping):
                current = current.get(segment)
            elif isinstance(current, list) and segment.isdigit():
                index   = int(segment)
                current = current[index] if 0 <= index < len(current) else None
            else:
                return None
        return current
    except Exception as exc:
        logger.debug("_lookup failed for path=%r: %s", path, exc)
        return None


def _rows(data: Any, key: str | None = None) -> list[Mapping[str, Any]]:
    """Return list of mapping rows from a payload using an optional key path."""
    try:
        value = _lookup(data, key) if key else data
        if isinstance(value, list):
            return [item for item in value if isinstance(item, Mapping)]
        if isinstance(value, Mapping):
            # Some APIs return a single posting object.
            if any(k in value for k in ("title", "jobTitle", "position", "job_title", "name")):
                return [value]
        return list()
    except Exception as exc:
        logger.debug("_rows failed: %s", exc)
        return list()


def _display(value: Any) -> str | None:
    """Render nested dicts/lists as a human-readable string."""
    try:
        if isinstance(value, Mapping):
            for key in ("name", "display_name", "displayName", "label", "value"):
                found = _string(value.get(key))
                if found:
                    return found
            return None
        if isinstance(value, list):
            items = [item for item in (_display(item) for item in value) if item]
            return ", ".join(items) if items else None
        return _string(value)
    except Exception as exc:
        logger.debug("_display failed: %s", exc)
        return None


def _salary_text(raw: Mapping[str, Any]) -> str | None:
    """Compose a human-readable salary string from common field names."""
    try:
        direct = _string(raw.get("salary") or raw.get("salaryDescription") or raw.get("salary_description"))
        if direct:
            return direct
        minimum  = raw.get("minSalary", raw.get("salary_min", raw.get("salaryMin", raw.get("annualSalaryMin"))))
        maximum  = raw.get("maxSalary", raw.get("salary_max", raw.get("salaryMax", raw.get("annualSalaryMax"))))
        currency = _string(raw.get("currency") or raw.get("salaryCurrency") or raw.get("salary_currency"))
        period   = _string(raw.get("salaryPeriod") or raw.get("salary_period"))
        if minimum is None and maximum is None:
            return None
        values = " - ".join(str(item) for item in (minimum, maximum) if item is not None)
        return " ".join(item for item in (currency, values, period) if item)
    except Exception as exc:
        logger.debug("_salary_text failed: %s", exc)
        return None


# ---------------------------------------------------------------
# Local test drive. Run as:  python -m scrapers.parse_helpers
# ---------------------------------------------------------------
if __name__ == "__main__":
    messy_payload = {
        "meta" : {"request_id": "req-99"},
        "jobs" : [
            {
                "title"         : "  Senior Backend Engineer  ",
                "company"       : {"displayName": "Karya Digital"},
                "locations"     : [{"name": "Jakarta"}, {"name": "Remote"}],
                "minSalary"     : 15000000,
                "maxSalary"     : 25000000,
                "currency"      : "IDR",
                "salaryPeriod"  : "month",
                "published_at"  : "2026-12-01T13:20:00+08:00",
            },
            {
                "title"         : "Data Analyst",
                "company"       : "Analitika Indo",
                "salary"        : "Negotiable",
                "published_at"  : 1735689600,
            },
        ],
    }

    logger.info("Request ID :", _lookup(messy_payload, "meta.request_id"))
    rows = _rows(messy_payload, "jobs")
    logger.info(f"Total rows : {len(rows)}\n")

    for idx, row in enumerate(rows, start=1):
        logger.debug(f"--- Row #{idx} ---")
        logger.debug("  Title     :", repr(_string(row.get("title"))))
        logger.debug("  Company   :", _display(row.get("company")))
        logger.debug("  Location  :", _display(row.get("locations")))
        logger.debug("  Salary    :", _salary_text(row))
        logger.debug("  ISO Date  :", _iso_date(row.get("published_at")))
