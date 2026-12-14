#!/usr/bin/env python3

from __future__ import annotations
"""Loose raw-scraper record model.

WHAT THIS FILE DOES (big picture):
  Defines RawJob, the "as scraped" job record. It sits BEFORE validation
  and enrichment.

  Pipeline order:
    1. Scraper produces RawJob objects (this file).
    2. Digester reads RawJob, normalizes it, and produces JobRecord.
    3. Ingestion client uploads JobRecord payloads to the API.

WHY TWO MODELS (RawJob vs JobRecord):
  - RawJob is intentionally LOOSE. The scraper sees whatever the source
    returned. Fields like company or description may be missing or weird.
    We do not fail the scrape because one field is bad.
  - JobRecord is intentionally STRICT. By the time a job is submitted
    for matching and ingestion, it must satisfy the database contract.

DESIGN RULE:
  RawJob fails OPEN. Optional fields that are malformed become None,
  not exceptions. This lets the scraper keep running through bad rows.
  The strictness lives in JobRecord (see models.py).
"""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-12"


from typing      import Any
from dataclasses import dataclass, field

# Failover import block. Keeps this module usable both inside the package
# (relative imports) and standalone for tests (flat imports).
try:
    from ..configs   import logger
    from .constants  import DEFAULT_SOURCE
    from .validators import (
        clean_optional_http_url,
        clean_optional_text,
        copy_meta_dict,
        validate_http_url,
        validate_non_empty,
    )
except ImportError:  # pragma: no cover
    from constants  import DEFAULT_SOURCE  # type: ignore[no-redef]
    from validators import (  # type: ignore[no-redef]
        clean_optional_http_url,
        clean_optional_text,
        copy_meta_dict,
        validate_http_url,
        validate_non_empty)


# ==============================================================================
# Raw Scraper Record Model
# ==============================================================================
@dataclass(slots=True, init=False)
class RawJob:
    """One job listing as returned by a scraper, before normalization.

    FIELD POLICY (this is the key idea):

      STRICT (raises on bad input):
        - title        Must be a non-empty string. Without a title the record
                       has no meaning, so failing early is better.
        - url          Must be an absolute http(s) URL. A broken URL means the
                       user cannot open the listing, so fail early.
        - source       Must be a non-empty string. Comes from the source config.

      LENIENT (bad input becomes None, does not raise):
        - company      Optional. Some feeds have no company field.
        - apply_url    Optional. Malformed becomes None (fail-open) so the
                       record still flows into enrichment. Enrichment may
                       try to derive an apply_url later.
        - description  Optional. Often only available on the detail page.
        - published_at Optional. Sometimes absent from list endpoints.
        - location     Optional. Sometimes absent.
        - salary_text  Optional. Kept as the raw string, parsed later.
        - raw_meta     Optional. Defensive copy, never None (defaults to {}).

    WHY init=False:
      The property setters below do real validation. If we let the dataclass
      generate __init__, it would bypass the setters and store raw values.
      We need the setters to run so validation and normalization happen
      exactly once, at construction time.

    WHY slots=True:
      Thousands of RawJob objects exist transiently during a scrape.
      Slots keep memory predictable.

    CONSTRUCTION USE CASE:
      raw = RawJob(
          title        = "Senior Data Scientist",
          company      = "Acme Corp",
          url          = "https://example.com/jobs/101",
          apply_url    = "https://example.com/jobs/101/apply",
          description  = "Build ML pipelines.",
          source       = "greenhouse",
          location     = "Remote",
          salary_text  = "$140k - $160k",
          raw_meta     = {"board_id": 42},
      )
    """

    # Backing storage for property setters. Do not read directly from outside.
    _title:       str
    _company:     str | None
    _url:         str
    _apply_url:   str | None
    _description: str | None

    # Plain public fields. Validated once in __init__.
    source:       str
    published_at: str | None
    location:     str | None
    salary_text:  str | None
    raw_meta:     dict[str, Any] = field(default_factory=dict)

    def __init__(
        self,
        title:        str,
        company:      str | None,
        url:          str,
        apply_url:    str | None            = None,
        description:  str | None            = None,
        source:       str                   = DEFAULT_SOURCE,
        published_at: str | None            = None,
        location:     str | None            = None,
        salary_text:  str | None            = None,
        raw_meta:     dict[str, Any] | None = None,
    ) -> None:
        """Validate and store every field. Runs the property setters.

        ORDER MATTERS FOR ONE REASON:
          The source field is set FIRST, before the property setters below.
          If any property setter raises, the error message can still say
          which source produced the bad record, because self.source exists.
          That makes debugging a bad scraper much easier.

        WHAT EACH SETTER DOES:
          - title        -> validate_non_empty. Empty title raises.
          - company      -> clean_optional_text. Blank or None -> None.
          - url          -> validate_http_url. Malformed URL raises.
          - apply_url    -> clean_optional_http_url with fail_open=True.
                            Malformed URL becomes None. Record survives.
          - description  -> clean_optional_text. Blank or None -> None.

        PLAIN FIELDS (not property-backed):
          - published_at, location, salary_text all go through
            clean_optional_text once, so downstream code can trust
            they are either a trimmed non-empty string or None.
          - raw_meta goes through copy_meta_dict, so callers get a fresh
            dict they cannot accidentally mutate from outside.

        FAILURE MODES:
          - Empty or non-string title raises ValueError.
          - Non-http(s) url raises ValueError.
          - Empty or non-string source raises ValueError.

        USE CASE:
          Top of every scraper. Build one RawJob per listing. Do not
          mutate later; construct a new one if you need different values.
        """
        logger.debug("Initializing RawJob from source=%r url=%r", source, url)

        # Source first, so downstream error messages can name the source.
        self.source       = validate_non_empty(source or DEFAULT_SOURCE, "source")

        # Property setters that validate and store.
        self.title        = title
        self.company      = company
        self.url          = url
        self.apply_url    = apply_url
        self.description  = description

        # Plain optional fields. Each one goes through clean_optional_text
        # so we get "trimmed non-empty string or None" in one pass.
        self.published_at = clean_optional_text(published_at, "published_at")
        self.location     = clean_optional_text(location, "location")
        self.salary_text  = clean_optional_text(salary_text, "salary_text")

        # Defensive copy. raw_meta will always be a dict, never None.
        self.raw_meta     = copy_meta_dict(raw_meta, "raw_meta")

        logger.info(
            "Created RawJob(source=%r, title=%r, company=%r)",
            self.source,
            self.title,
            self.company,
        )

    # ------------------------------------------------------------------
    # Property: title
    # ------------------------------------------------------------------
    @property
    def title(self) -> str:
        """Job title. Required. Must be non-empty after trimming."""
        return self._title

    @title.setter
    def title(self, value: str) -> None:
        self._title = validate_non_empty(value, "title")

    # ------------------------------------------------------------------
    # Property: company
    # ------------------------------------------------------------------
    @property
    def company(self) -> str | None:
        """Company display name. Optional.

        None means the scraper did not provide a company. Enrichment or
        downstream matching may still infer one from the source config
        (company_name in sources.yaml).
        """
        return self._company

    @company.setter
    def company(self, value: str | None) -> None:
        self._company = clean_optional_text(value, "company")

    # ------------------------------------------------------------------
    # Property: url
    # ------------------------------------------------------------------
    @property
    def url(self) -> str:
        """Canonical listing URL. Required. Must be absolute http(s)."""
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = validate_http_url(value, "url")

    # ------------------------------------------------------------------
    # Property: apply_url
    # ------------------------------------------------------------------
    @property
    def apply_url(self) -> str | None:
        """Direct application URL. Optional. Malformed values become None.

        FAIL OPEN (fail_open=True):
          This is the key difference from JobRecord.apply_url, which fails
          closed. Here, a malformed apply_url drops to None so the RawJob
          still exists. Enrichment steps downstream can attempt to derive
          a real apply_url later, and the record is not lost.

        WHY THAT MATTERS:
          Some sources put a tracking redirect or a relative path in the
          apply_url field. If we rejected the record, we would lose the
          listing entirely just because one optional field was odd.
        """
        return self._apply_url

    @apply_url.setter
    def apply_url(self, value: str | None) -> None:
        self._apply_url = clean_optional_http_url(value, "apply_url", fail_open=True)

    # ------------------------------------------------------------------
    # Property: description
    # ------------------------------------------------------------------
    @property
    def description(self) -> str | None:
        """Job description text. Optional.

        None is common. Many list endpoints omit descriptions and only
        return them on the detail page. Downstream code must handle None
        here, or enrichment will fail to fetch the full text.
        """
        return self._description

    @description.setter
    def description(self, value: str | None) -> None:
        self._description = clean_optional_text(value, "description")