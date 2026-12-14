#!/usr/bin/env python3

"""Validated domain models shared by scraper, digester, and API client.

WHAT THIS FILE DOES (big picture):
  - Defines JobRecord, the fully validated row object that mirrors the
    PostgreSQL `jobs` table contract.
  - Provides property setters that reject bad values at construction time
    and on mutation, so downstream code never has to re-check.
  - Provides to_payload() that emits a JSON-safe dict matching the columns
    the ingestion API expects.

DESIGN NOTES (important for anyone editing this file):
  - The dataclass uses init=False because the real initialization happens
    in a custom __init__ method that cooperates with property setters.
  - Property setters store into private backing fields (_title, _company,
    _url, _description, _salary_period, _salary_min_annualized,
    _salary_max_annualized, _remote_type).
  - Two of these setters (salary_min_annualized, salary_max_annualized)
    cross-check each other. See __init__ for why ordering matters.
"""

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
__modified__   = "2026-12-12"


from typing      import Any
from dataclasses import dataclass

# Failover import block. Keeps models.py usable both inside the package
# (relative imports work) and standalone (flatchain imports work).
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
    from ..configs import logger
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


# ==============================================================================
# Normalized Database Contract Model
#
# Naming rule: fields with a leading underscore are BACKING STORAGE for
# properties of the same name without the underscore. Do not read them
# directly from outside this class. Use the property.
# ==============================================================================
@dataclass(slots=True, init=False)
class JobRecord:
    """One fully validated job, matching the PostgreSQL `jobs` table.

    WHY init=False:
      The generated dataclass __init__ cannot express the ordering and
      cross-field checks we need (for example, salary_min_annualized must
      be set before salary_max_annualized so the setter can compare them).
      So we wrote a custom __init__ and told the dataclass generator to
      leave initialization to us.

    WHY slots=True:
      Memory efficiency. With thousands of JobRecord objects in flight,
      slots eliminate the per-instance __dict__.

    WHAT IS PUBLIC vs PRIVATE:
      - Public: id, title_norm, company_norm, location, is_remote,
        salary_min, salary_max, salary_currency, salary_raw, tags,
        match_score, source, raw_meta, published_at, visa_sponsorship,
        employment_type, seniority, content_hash, quality_score,
        quality_flags, role_fingerprint.
      - Property-backed: title, company, url, apply_url, description,
        salary_period, salary_min_annualized, salary_max_annualized,
        remote_type. Always read/write through the property.
      - Never touch: _title, _company, _url, _apply_url, _description,
        _salary_period, _salary_min_annualized, _salary_max_annualized,
        _remote_type.

    CONSTRUCTION USE CASE:
      job = JobRecord(id=..., title=..., company=..., ...)
      payload = job.to_payload()
      await client.ingest_jobs([job], run_trigger="schedule")
    """

    # Backing storage for property setters. Do not access directly.
    _title:                 str
    _company:               str
    _url:                   str
    _apply_url:             str | None
    _description:           str

    # Plain public fields validated once in __init__.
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

    # Backing storage for the remaining property setters.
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
        """Validate and assign every field. Do not call directly after construction.

        CRITICAL ORDERING (do not rearrange without understanding this):

          salary_min_annualized and salary_max_annualized are property setters
          that check each other: max must be >= min. That means the "other"
          field must already exist before the first setter runs, or the setter
          will read a stale or missing attribute.

          We therefore initialize BOTH backing slots to None FIRST.
          Then:
            - Setting salary_min_annualized checks against None (max side).
            - Setting salary_max_annualized checks against the freshly set
              min side. If max < min, it raises.

          The same applies in reverse: if only salary_max_annualized were
          provided in the constructor call, the min side is None and the
          check passes cleanly.

        WHY keyword-only:
          The `*` forces all arguments to be passed as keywords. That prevents
          accidental positional mistakes like passing title where company
          was meant. It also matches the verbosity of this many fields.

        FAILURE MODES:
          - validate_non_empty raises on empty strings for id, source,
            title_norm, company_norm, location, published_at.
          - validate_http_url raises on non-http(s) url.
          - coerce_score clamps match_score and quality_score to 0..100.
          - The remote_type setter rejects anything not in ALLOWED_REMOTE_TYPES.
          - The salary_period setter rejects anything not in ALLOWED_SALARY_PERIODS.
          - The two annualized setters reject max < min.
        """
        logger.debug("Validating JobRecord id=%r source=%r", id, source)

        # MUST run before the annualized salary setters below, because those
        # setters cross-check the other side. Leaving them unset would cause
        # an AttributeError inside the setter.
        self._salary_min_annualized = None
        self._salary_max_annualized = None

        self.id                    = validate_non_empty(id, "id")
        self.source                = validate_non_empty(source, "source")

        # Property setters that validate and store into backing slots.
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

        # Property setters for the remaining constrained fields.
        # Order matters here too: min is set first, then max checks against min.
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
        """Enforce salary_max_annualized >= salary_min_annualized.

        WHY THIS IS A METHOD AND NOT INLINE:
          Both the min setter and the max setter need this check. Keeping it
          in one place ensures the rule can never drift between them.

        USE CASE:
          Called by:
            - the salary_min_annualized setter with (new_min, current_max)
            - the salary_max_annualized setter with (current_min, new_max)

        WHAT IT DOES:
          - Only raises when BOTH sides are numeric and max < min.
          - Leaves "one side missing" alone, so partial data is allowed.
        """
        if min_val is not None and max_val is not None and max_val < min_val:
            logger.error(
                "Annualized salary range invalid for job id=%r: min=%d > max=%d",
                getattr(self, "id", "<uninitialized>"),
                min_val,
                max_val,
            )
            raise ValueError("salary_max_annualized must be >= salary_min_annualized")

    # ------------------------------------------------------------------
    # Property: title
    # ------------------------------------------------------------------
    @property
    def title(self) -> str:
        """Job title. Must be non-empty. Validated on assignment."""
        return self._title

    @title.setter
    def title(self, value: str) -> None:
        self._title = validate_non_empty(value, "title")

    # ------------------------------------------------------------------
    # Property: company
    # ------------------------------------------------------------------
    @property
    def company(self) -> str:
        """Company display name. Must be non-empty. Validated on assignment."""
        return self._company

    @company.setter
    def company(self, value: str) -> None:
        self._company = validate_non_empty(value, "company")

    # ------------------------------------------------------------------
    # Property: url
    # ------------------------------------------------------------------
    @property
    def url(self) -> str:
        """Canonical job listing URL. Must be a valid http(s) URL."""
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = validate_http_url(value, "url")

    # ------------------------------------------------------------------
    # Property: apply_url
    # ------------------------------------------------------------------
    @property
    def apply_url(self) -> str | None:
        """Direct application URL, or None if absent or invalid.

        FAIL CLOSED (fail_open=False):
          A malformed apply_url becomes None rather than being kept as raw
          text. This is deliberate. Downstream code assumes apply_url is
          either a working URL or None, so a broken URL is worse than no URL.
        """
        return self._apply_url

    @apply_url.setter
    def apply_url(self, value: str | None) -> None:
        self._apply_url = clean_optional_http_url(value, "apply_url", fail_open=False)

    # ------------------------------------------------------------------
    # Property: description
    # ------------------------------------------------------------------
    @property
    def description(self) -> str:
        """Full job description text. Must be non-empty."""
        return self._description

    @description.setter
    def description(self, value: str) -> None:
        self._description = validate_non_empty(value, "description")

    # ------------------------------------------------------------------
    # Property: salary_period
    # ------------------------------------------------------------------
    @property
    def salary_period(self) -> str | None:
        """Pay period for salary_min/max. One of ALLOWED_SALARY_PERIODS or None."""
        return self._salary_period

    @salary_period.setter
    def salary_period(self, value: str | None) -> None:
        # None and blank both mean "not specified". Clear it silently.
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

    # ------------------------------------------------------------------
    # Property: salary_min_annualized
    # ------------------------------------------------------------------
    @property
    def salary_min_annualized(self) -> int | None:
        """Annualized minimum salary (non-negative integer), or None.

        CROSS-CHECK:
          On assignment, the max side is consulted. If max is already set
          and the new min would exceed it, this raises.
        """
        return self._salary_min_annualized

    @salary_min_annualized.setter
    def salary_min_annualized(self, value: int | None) -> None:
        validated = coerce_non_negative_int(value, "salary_min_annualized")
        # Check against the CURRENT max before committing the new min.
        self._validate_annualized_bounds(validated, self._salary_max_annualized)
        self._salary_min_annualized = validated

    # ------------------------------------------------------------------
    # Property: salary_max_annualized
    # ------------------------------------------------------------------
    @property
    def salary_max_annualized(self) -> int | None:
        """Annualized maximum salary (non-negative integer), or None.

        CROSS-CHECK:
          On assignment, the min side is consulted. If min is already set
          and the new max would be below it, this raises.
        """
        return self._salary_max_annualized

    @salary_max_annualized.setter
    def salary_max_annualized(self, value: int | None) -> None:
        validated = coerce_non_negative_int(value, "salary_max_annualized")
        # Check against the CURRENT min before committing the new max.
        self._validate_annualized_bounds(self._salary_min_annualized, validated)
        self._salary_max_annualized = validated

    # ------------------------------------------------------------------
    # Property: remote_type
    # ------------------------------------------------------------------
    @property
    def remote_type(self) -> str:
        """Remote classification. One of ALLOWED_REMOTE_TYPES.

        NORMALIZATION:
          Casefolded, hyphens and spaces become underscores, so "Fully-Remote"
          and "FULLY REMOTE" both become "fully_remote".
        """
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
        """Serialize this record into a JSON-safe dict for ingestion.

        COLUMN NAMING:
          Keys use database column names exactly (snake_case, same as the
          `jobs` table). No renaming happens between here and the API.

        NULLING CONVENTION:
          Empty strings for content_hash and role_fingerprint are emitted
          as None so the database stores NULL instead of "", which matches
          the partial-index checks in schema.sql.

        JSON SAFETY:
          raw_meta may contain datetime, UUID, or other non-JSON types
          (scrapers put them there). make_json_safe recursively coerces
          them. If that fails for any reason, we fall back to empty
          structures so the payload always serializes.

        USE CASE:
          payload = job.to_payload()
          The ingestion client runs it through _conform_payload() to clamp
          sizes and overflow, then posts it to the API.
        """
        logger.debug("Serializing JobRecord id=%r to database payload.", self.id)
        try:
            # Copy defensively so external mutation of tags or raw_meta
            # after this point cannot corrupt the payload.
            safe_meta  = make_json_safe(copy_meta_dict(self.raw_meta, "raw_meta"))
            safe_tags  = copy_string_list(self.tags, "tags")
            safe_flags = copy_string_list(self.quality_flags, "quality_flags")
        except Exception as exc:
            # Failover: an unsalvageable raw_meta must not crash the payload.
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
            # Empty string means "not computed". Send NULL to the database.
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
#
# Run: python models.py
#
# What it proves:
#   1. RawJob fail-open behavior (invalid relative apply_url becomes None).
#   2. JobRecord validation, clamping (match_score 135 becomes 100),
#      case folding (salary_period "ANNUAL" becomes "annual",
#      remote_type "Fully-Remote" becomes "fully_remote").
#   3. to_payload() is JSON serializable even with datetime and set inside
#      raw_meta.
#   4. Post-init mutation guards:
#      - Setting salary_min_annualized to True raises (bool is rejected).
#      - Setting salary_max_annualized below the min raises.
# ==============================================================================
if __name__ == "__main__":
    import json
    from datetime import datetime, timezone

    # 1. RawJob fail-open.
    raw = RawJob(
        title        = "  Senior Data Scientist  ",
        company      = "  ",
        url          = "https://example.com/jobs/101",
        apply_url    = "/relative/invalid-path",  # Triggers fail-open -> None.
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

    # 2. JobRecord validation and normalization.
    record = JobRecord(
        id                    = "job-101",
        title                 = "Senior Data Scientist",
        company               = "Acme Corp",
        title_norm            = "senior data scientist",
        company_norm          = "acme corp",
        url                   = "https://example.com/jobs/101",
        apply_url             = "   ",  # Blank whitespace safely becomes None.
        location              = "Remote",
        is_remote             = True,
        salary_min            = 140000,
        salary_max            = 160000,
        salary_currency       = "USD",
        salary_raw            = "$140k - $160k",
        tags                  = ["python", "ml", "  "],
        description           = "Build scalable recommendation models.",
        match_score           = 135,   # Clamped to 100.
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

    # 3. to_payload is JSON-safe and uses None for empty string IDs.
    payload = record.to_payload()
    assert payload["content_hash"]     is None
    assert payload["role_fingerprint"] is None
    json_blob = json.dumps(payload)  # Must serialize cleanly without TypeError.
    assert "job-101" in json_blob

    # 4. Post-init mutation guards.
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