#!/usr/bin/env python3

"""Validated domain models shared by scraper, digester, and API client."""
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.1.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-11-27"


import logging
from typing      import Any
from dataclasses import dataclass

# Failover import so models.py runs both inside a package and standalone
try:
    from .constants  import (
        ALLOWED_REMOTE_TYPES,
        ALLOWED_SALARY_PERIODS,
        DEFAULT_REMOTE_TYPE,
    )
    from .raw_models import RawJob
    from .validators import (
        clean_optional_http_url,
        clean_optional_text,
        coerce_non_negative_int,
        coerce_optional_int,
        coerce_score,
        copy_meta_dict,
        copy_string_list,
        make_json_safe,
        validate_http_url,
        validate_non_empty,
    )
except ImportError:  # pragma: no cover
    from constants  import (  # type: ignore[no-redef]
        ALLOWED_REMOTE_TYPES,
        ALLOWED_SALARY_PERIODS,
        DEFAULT_REMOTE_TYPE,
    )
    from raw_models import RawJob  # type: ignore[no-redef]
    from validators import (  # type: ignore[no-redef]
        clean_optional_http_url,
        clean_optional_text,
        coerce_non_negative_int,
        coerce_optional_int,
        coerce_score,
        copy_meta_dict,
        copy_string_list,
        make_json_safe,
        validate_http_url,
        validate_non_empty,
    )

logger = logging.getLogger(__name__)


# ==============================================================================
# Normalized Database Contract Model
# ==============================================================================
@dataclass(slots=True, init=False)
class JobRecord:
    """Fully digested job matching the PostgreSQL ``jobs`` table contract."""

    _title:                 str
    _company:               str
    _url:                   str
    _apply_url:             str | None
    _description:           str
    id:                     str
    title_norm:             str
    company_norm:           str
    location:               str
    is_remote:              bool
    salary_min:             int | None
    salary_max:             int | None
    salary_currency:        str | None
    salary_raw:             str | None
    tags:                   list[str]
    match_score:            int
    source:                 str
    raw_meta:               dict[str, Any]
    published_at:           str
    visa_sponsorship:       bool
    employment_type:        str | None
    seniority:              str | None
    content_hash:           str
    quality_score:          int
    quality_flags:          list[str]
    role_fingerprint:       str
    _salary_period:         str | None
    _salary_min_annualized: int | None
    _salary_max_annualized: int | None
    _remote_type:           str

    def __init__(
        self,
        *,
        id:                    str,
        title:                 str,
        company:               str,
        title_norm:            str,
        company_norm:          str,
        url:                   str,
        apply_url:             str | None            = None,
        location:              str,
        is_remote:             bool,
        salary_min:            int | None,
        salary_max:            int | None,
        salary_currency:       str | None,
        salary_raw:            str | None,
        tags:                  list[str],
        description:           str,
        match_score:           int,
        source:                str,
        raw_meta:              dict[str, Any],
        published_at:          str,
        visa_sponsorship:      bool                  = False,
        employment_type:       str | None            = None,
        seniority:             str | None            = None,
        content_hash:          str                   = "",
        quality_score:         int                   = 0,
        quality_flags:         list[str] | None      = None,
        role_fingerprint:      str                   = "",
        salary_period:         str | None            = None,
        salary_min_annualized: int | None            = None,
        salary_max_annualized: int | None            = None,
        remote_type:           str                   = DEFAULT_REMOTE_TYPE,
    ) -> None:
        logger.debug("Validating JobRecord id=%r source=%r", id, source)

        # Initialize private annualized salary backing slots first so setters can cross-check safely
        self._salary_min_annualized = None
        self._salary_max_annualized = None

        self.id                    = validate_non_empty(id, "id")
        self.source                = validate_non_empty(source, "source")
        self.title                 = title
        self.company               = company
        self.title_norm            = validate_non_empty(title_norm, "title_norm")
        self.company_norm          = validate_non_empty(company_norm, "company_norm")
        self.url                   = url
        self.apply_url             = apply_url
        self.location              = validate_non_empty(location, "location")
        self.is_remote             = bool(is_remote)
        self.salary_min            = coerce_optional_int(salary_min, "salary_min")
        self.salary_max            = coerce_optional_int(salary_max, "salary_max")
        self.salary_currency       = clean_optional_text(salary_currency, "salary_currency")
        self.salary_raw            = clean_optional_text(salary_raw, "salary_raw")
        self.tags                  = copy_string_list(tags, "tags")
        self.description           = description
        self.match_score           = coerce_score(match_score, "match_score")
        self.raw_meta              = copy_meta_dict(raw_meta, "raw_meta")
        self.published_at          = validate_non_empty(published_at, "published_at")
        self.visa_sponsorship      = bool(visa_sponsorship)
        self.employment_type       = clean_optional_text(employment_type, "employment_type")
        self.seniority             = clean_optional_text(seniority, "seniority")
        self.content_hash          = (clean_optional_text(content_hash, "content_hash") or "")
        self.quality_score         = coerce_score(quality_score, "quality_score")
        self.quality_flags         = copy_string_list(quality_flags, "quality_flags")
        self.role_fingerprint      = (clean_optional_text(role_fingerprint, "role_fingerprint") or "")
        self.salary_period         = salary_period
        self.salary_min_annualized = salary_min_annualized
        self.salary_max_annualized = salary_max_annualized
        self.remote_type           = remote_type

        logger.info(
            "Constructed JobRecord(id=%r, source=%r, company_norm=%r, quality_score=%d, match_score=%d)",
            self.id,
            self.source,
            self.company_norm,
            self.quality_score,
            self.match_score,
        )

    def _validate_annualized_bounds(self, min_val: int | None, max_val: int | None) -> None:
        """Enforce salary_max_annualized >= salary_min_annualized across init and mutations."""
        if min_val is not None and max_val is not None and max_val < min_val:
            logger.error(
                "Annualized salary range invalid for job id=%r: min=%d > max=%d",
                getattr(self, "id", "<uninitialized>"),
                min_val,
                max_val,
            )
            raise ValueError("salary_max_annualized must be >= salary_min_annualized")

    @property
    def title(self) -> str:
        return self._title

    @title.setter
    def title(self, value: str) -> None:
        self._title = validate_non_empty(value, "title")

    @property
    def company(self) -> str:
        return self._company

    @company.setter
    def company(self, value: str) -> None:
        self._company = validate_non_empty(value, "company")

    @property
    def url(self) -> str:
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = validate_http_url(value, "url")

    @property
    def apply_url(self) -> str | None:
        return self._apply_url

    @apply_url.setter
    def apply_url(self, value: str | None) -> None:
        self._apply_url = clean_optional_http_url(value, "apply_url", fail_open=False)

    @property
    def description(self) -> str:
        return self._description

    @description.setter
    def description(self, value: str) -> None:
        self._description = validate_non_empty(value, "description")

    @property
    def salary_period(self) -> str | None:
        return self._salary_period

    @salary_period.setter
    def salary_period(self, value: str | None) -> None:
        if value is None:
            self._salary_period = None
            return
        if not isinstance(value, str):
            raise ValueError(f"salary_period must be one of {sorted(ALLOWED_SALARY_PERIODS)} or None")
        normalized = value.strip().casefold()
        if not normalized:
            self._salary_period = None
            return
        if normalized not in ALLOWED_SALARY_PERIODS:
            logger.error("Invalid salary_period=%r for job id=%r", value, getattr(self, "id", "<uninitialized>"))
            raise ValueError(f"salary_period must be one of {sorted(ALLOWED_SALARY_PERIODS)} or None")
        self._salary_period = normalized

    @property
    def salary_min_annualized(self) -> int | None:
        return self._salary_min_annualized

    @salary_min_annualized.setter
    def salary_min_annualized(self, value: int | None) -> None:
        validated = coerce_non_negative_int(value, "salary_min_annualized")
        self._validate_annualized_bounds(validated, self._salary_max_annualized)
        self._salary_min_annualized = validated

    @property
    def salary_max_annualized(self) -> int | None:
        return self._salary_max_annualized

    @salary_max_annualized.setter
    def salary_max_annualized(self, value: int | None) -> None:
        validated = coerce_non_negative_int(value, "salary_max_annualized")
        self._validate_annualized_bounds(self._salary_min_annualized, validated)
        self._salary_max_annualized = validated

    @property
    def remote_type(self) -> str:
        return self._remote_type

    @remote_type.setter
    def remote_type(self, value: str) -> None:
        if not isinstance(value, str):
            raise ValueError(f"remote_type must be one of {sorted(ALLOWED_REMOTE_TYPES)}")
        normalized = value.strip().casefold().replace("-", "_").replace(" ", "_")
        if normalized not in ALLOWED_REMOTE_TYPES:
            logger.error("Invalid remote_type=%r for job id=%r", value, getattr(self, "id", "<uninitialized>"))
            raise ValueError(f"remote_type must be one of {sorted(ALLOWED_REMOTE_TYPES)}")
        self._remote_type = normalized

    def to_payload(self) -> dict[str, Any]:
        """Return a JSON-serializable payload using database column names."""
        logger.debug("Serializing JobRecord id=%r to database payload.", self.id)
        try:
            safe_meta  = make_json_safe(copy_meta_dict(self.raw_meta, "raw_meta"))
            safe_tags  = copy_string_list(self.tags, "tags")
            safe_flags = copy_string_list(self.quality_flags, "quality_flags")
        except Exception as exc:
            # Failover: guarantee payload serialization never crashes on corrupted nested metadata
            logger.warning("Payload metadata sanitization failed for job id=%r (%s); using empty fallbacks.", self.id, exc)
            safe_meta  = dict()
            safe_tags  = list()
            safe_flags = list()

        return {
            "id":                    self.id,
            "title":                 self.title,
            "company":               self.company,
            "title_norm":            self.title_norm,
            "company_norm":          self.company_norm,
            "url":                   self.url,
            "apply_url":             self.apply_url,
            "location":              self.location,
            "is_remote":             self.is_remote,
            "salary_min":            self.salary_min,
            "salary_max":            self.salary_max,
            "salary_currency":       self.salary_currency,
            "salary_raw":            self.salary_raw,
            "tags":                  safe_tags,
            "description":           self.description,
            "match_score":           self.match_score,
            "source":                self.source,
            "raw_meta":              safe_meta,
            "published_at":          self.published_at,
            "visa_sponsorship":      self.visa_sponsorship,
            "employment_type":       self.employment_type,
            "seniority":             self.seniority,
            "content_hash":          self.content_hash or None,
            "quality_score":         self.quality_score,
            "quality_flags":         safe_flags,
            "role_fingerprint":      self.role_fingerprint or None,
            "salary_period":         self.salary_period,
            "salary_min_annualized": self.salary_min_annualized,
            "salary_max_annualized": self.salary_max_annualized,
            "remote_type":           self.remote_type,
        }


__all__ = ["RawJob", "JobRecord"]


# ==============================================================================
# Standalone Test Suite
# ==============================================================================
if __name__ == "__main__":
    import json
    from datetime import datetime, timezone

    logging.basicConfig(
        level  = logging.INFO,
        format = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )

    # 1. Test RawJob creation & fail-open behavior on malformed optional apply_url
    raw = RawJob(
        title        = "  Senior Data Scientist  ",
        company      = "  ",
        url          = "https://example.com/jobs/101",
        apply_url    = "/relative/invalid-path",  # Triggers fail-open -> None
        description  = "  Build ML pipelines  ",
        source       = "greenhouse",
        location     = "  Remote  ",
        salary_text  = "  $140k - $160k  ",
        raw_meta     = {"board_id": 42},
    )
    assert raw.title       == "Senior Data Scientist"
    assert raw.company     is None
    assert raw.apply_url   is None
    assert raw.description == "Build ML pipelines"

    # 2. Test JobRecord validation, clamping, normalization & JSON-safe to_payload()
    record = JobRecord(
        id                    = "job-101",
        title                 = "Senior Data Scientist",
        company               = "Acme Corp",
        title_norm            = "senior data scientist",
        company_norm          = "acme corp",
        url                   = "https://example.com/jobs/101",
        apply_url             = "   ",  # Blank whitespace safely becomes None
        location              = "Remote",
        is_remote             = True,
        salary_min            = 140000,
        salary_max            = 160000,
        salary_currency       = "USD",
        salary_raw            = "$140k - $160k",
        tags                  = ["python", "ml", "  "],
        description           = "Build scalable recommendation models.",
        match_score           = 135,   # Clamped to 100
        source                = "greenhouse",
        raw_meta              = {"ingested_at": datetime(2026, 11, 29, tzinfo=timezone.utc), "set_field": {"a"}},
        published_at          = "2026-11-29T10:00:00Z",
        salary_period         = "ANNUAL",
        salary_min_annualized = 140000,
        salary_max_annualized = 160000,
        remote_type           = "Fully-Remote",
    )

    assert record.apply_url        is None
    assert record.match_score      == 100
    assert record.salary_period    == "annual"
    assert record.remote_type      == "fully_remote"
    assert record.tags             == ["python", "ml"]

    payload = record.to_payload()
    assert payload["content_hash"]     is None
    assert payload["role_fingerprint"] is None
    json_blob = json.dumps(payload)  # Must serialize cleanly without TypeError
    assert "job-101" in json_blob

    # 3. Test post-init mutation guards (bool rejection & max < min rejection)
    try:
        record.salary_min_annualized = True  # type: ignore[assignment]
        raise AssertionError("Expected ValueError for boolean salary_min_annualized")
    except ValueError:
        pass

    try:
        record.salary_max_annualized = 50000
        raise AssertionError("Expected ValueError when salary_max_annualized < salary_min_annualized")
    except ValueError:
        pass

    logger.info("All model validation, failover, and serialization tests passed!")
