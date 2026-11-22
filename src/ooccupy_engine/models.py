"""Validated domain models shared by scraper, digester, and API client."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit


def _non_empty(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _http_url(value: str) -> str:
    cleaned = _non_empty(value, "url")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("url must be an absolute HTTP or HTTPS URL")
    return cleaned


@dataclass(slots=True, init=False)
class RawJob:
    """Loose source record. Optional company/description fields are normalized later."""

    _title: str
    _company: str | None
    _url: str
    _apply_url: str | None
    _description: str | None
    source: str
    published_at: str | None
    location: str | None
    salary_text: str | None
    raw_meta: dict[str, Any] = field(default_factory=dict)

    def __init__(
        self,
        title: str,
        company: str | None,
        url: str,
        apply_url: str | None = None,
        description: str | None = None,
        source: str = "unknown",
        published_at: str | None = None,
        location: str | None = None,
        salary_text: str | None = None,
        raw_meta: dict[str, Any] | None = None,
    ) -> None:
        self.title = title
        self.company = company
        self.url = url
        self.apply_url = apply_url
        self.description = description
        self.source = _non_empty(source, "source")
        self.published_at = published_at
        self.location = location.strip() if location and location.strip() else None
        self.salary_text = salary_text.strip() if salary_text and salary_text.strip() else None
        self.raw_meta = raw_meta or {}

    @property
    def title(self) -> str:
        return self._title

    @title.setter
    def title(self, value: str) -> None:
        self._title = _non_empty(value, "title")

    @property
    def company(self) -> str | None:
        return self._company

    @company.setter
    def company(self, value: str | None) -> None:
        if value is None or not value.strip():
            self._company = None
        else:
            self._company = value.strip()

    @property
    def url(self) -> str:
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = _http_url(value)

    @property
    def apply_url(self) -> str | None:
        return self._apply_url

    @apply_url.setter
    def apply_url(self, value: str | None) -> None:
        self._apply_url = _http_url(value) if value else None

    @property
    def description(self) -> str | None:
        return self._description

    @description.setter
    def description(self, value: str | None) -> None:
        self._description = value.strip() if isinstance(value, str) and value.strip() else None


@dataclass(slots=True, init=False)
class JobRecord:
    """Fully digested job matching the PostgreSQL ``jobs`` table contract."""

    _title: str
    _company: str
    _url: str
    _apply_url: str | None
    _description: str
    id: str
    title_norm: str
    company_norm: str
    location: str
    is_remote: bool
    salary_min: int | None
    salary_max: int | None
    salary_currency: str | None
    salary_raw: str | None
    tags: list[str]
    match_score: int
    source: str
    raw_meta: dict[str, Any]
    published_at: str
    visa_sponsorship: bool
    employment_type: str | None
    seniority: str | None
    content_hash: str
    quality_score: int
    quality_flags: list[str]
    role_fingerprint: str
    _salary_period: str | None
    _salary_min_annualized: int | None
    _salary_max_annualized: int | None
    _remote_type: str

    def __init__(
        self,
        *,
        id: str,
        title: str,
        company: str,
        title_norm: str,
        company_norm: str,
        url: str,
        apply_url: str | None = None,
        location: str,
        is_remote: bool,
        salary_min: int | None,
        salary_max: int | None,
        salary_currency: str | None,
        salary_raw: str | None,
        tags: list[str],
        description: str,
        match_score: int,
        source: str,
        raw_meta: dict[str, Any],
        published_at: str,
        visa_sponsorship: bool = False,
        employment_type: str | None = None,
        seniority: str | None = None,
        content_hash: str = "",
        quality_score: int = 0,
        quality_flags: list[str] | None = None,
        role_fingerprint: str = "",
        salary_period: str | None = None,
        salary_min_annualized: int | None = None,
        salary_max_annualized: int | None = None,
        remote_type: str = "unknown",
    ) -> None:
        self.id = _non_empty(id, "id")
        self.title = title
        self.company = company
        self.title_norm = _non_empty(title_norm, "title_norm")
        self.company_norm = _non_empty(company_norm, "company_norm")
        self.url = url
        self.apply_url = apply_url
        self.location = _non_empty(location, "location")
        self.is_remote = bool(is_remote)
        self.salary_min = salary_min
        self.salary_max = salary_max
        self.salary_currency = salary_currency
        self.salary_raw = salary_raw
        self.tags = tags
        self.description = description
        self.match_score = max(0, min(100, int(match_score)))
        self.source = _non_empty(source, "source")
        self.raw_meta = raw_meta
        self.published_at = _non_empty(published_at, "published_at")
        self.visa_sponsorship = bool(visa_sponsorship)
        self.employment_type = employment_type.strip() if employment_type else None
        self.seniority = seniority.strip() if seniority else None
        self.content_hash = content_hash
        self.quality_score = max(0, min(100, int(quality_score)))
        self.quality_flags = list(quality_flags or [])
        self.role_fingerprint = role_fingerprint
        self.salary_period = salary_period
        self.salary_min_annualized = salary_min_annualized
        self.salary_max_annualized = salary_max_annualized
        self.remote_type = remote_type
        if self.salary_min_annualized is not None and self.salary_max_annualized is not None:
            if self.salary_max_annualized < self.salary_min_annualized:
                raise ValueError("salary_max_annualized must be >= salary_min_annualized")

    @property
    def title(self) -> str:
        return self._title

    @title.setter
    def title(self, value: str) -> None:
        self._title = _non_empty(value, "title")

    @property
    def company(self) -> str:
        return self._company

    @company.setter
    def company(self, value: str) -> None:
        self._company = _non_empty(value, "company")

    @property
    def url(self) -> str:
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = _http_url(value)

    @property
    def apply_url(self) -> str | None:
        return self._apply_url

    @apply_url.setter
    def apply_url(self, value: str | None) -> None:
        self._apply_url = _http_url(value) if value else None

    @property
    def description(self) -> str:
        return self._description

    @description.setter
    def description(self, value: str) -> None:
        self._description = _non_empty(value, "description")

    @property
    def salary_period(self) -> str | None:
        return self._salary_period

    @salary_period.setter
    def salary_period(self, value: str | None) -> None:
        allowed = {"hourly", "daily", "weekly", "monthly", "annual"}
        if value is not None and value not in allowed:
            raise ValueError(f"salary_period must be one of {sorted(allowed)} or None")
        self._salary_period = value

    @property
    def salary_min_annualized(self) -> int | None:
        return self._salary_min_annualized

    @salary_min_annualized.setter
    def salary_min_annualized(self, value: int | None) -> None:
        if value is not None and (not isinstance(value, int) or value < 0):
            raise ValueError("salary_min_annualized must be a non-negative integer or None")
        self._salary_min_annualized = value

    @property
    def salary_max_annualized(self) -> int | None:
        return self._salary_max_annualized

    @salary_max_annualized.setter
    def salary_max_annualized(self, value: int | None) -> None:
        if value is not None and (not isinstance(value, int) or value < 0):
            raise ValueError("salary_max_annualized must be a non-negative integer or None")
        self._salary_max_annualized = value

    @property
    def remote_type(self) -> str:
        return self._remote_type

    @remote_type.setter
    def remote_type(self, value: str) -> None:
        allowed = {"fully_remote", "hybrid", "onsite", "unknown"}
        if value not in allowed:
            raise ValueError(f"remote_type must be one of {sorted(allowed)}")
        self._remote_type = value

    def to_payload(self) -> dict[str, Any]:
        """Return a JSON-serializable payload using database column names."""
        return {
            "id": self.id,
            "title": self.title,
            "company": self.company,
            "title_norm": self.title_norm,
            "company_norm": self.company_norm,
            "url": self.url,
            "apply_url": self.apply_url,
            "location": self.location,
            "is_remote": self.is_remote,
            "salary_min": self.salary_min,
            "salary_max": self.salary_max,
            "salary_currency": self.salary_currency,
            "salary_raw": self.salary_raw,
            "tags": self.tags,
            "description": self.description,
            "match_score": self.match_score,
            "source": self.source,
            "raw_meta": self.raw_meta,
            "published_at": self.published_at,
            "visa_sponsorship": self.visa_sponsorship,
            "employment_type": self.employment_type,
            "seniority": self.seniority,
            "content_hash": self.content_hash or None,
            "quality_score": self.quality_score,
            "quality_flags": self.quality_flags,
            "role_fingerprint": self.role_fingerprint or None,
            "salary_period": self.salary_period,
            "salary_min_annualized": self.salary_min_annualized,
            "salary_max_annualized": self.salary_max_annualized,
            "remote_type": self.remote_type,
        }
