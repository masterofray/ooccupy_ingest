"""Typed settings and strict, extensible source-registry loading."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

SourceType = Literal["rss", "json", "selenium"]
_ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)\}")
_ALLOWED_POLICY_STATES = {"verified", "review_required", "blocked", "unknown"}


def _expand_value(value: Any) -> Any:
    """Expand environment placeholders recursively without logging secret values."""
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda match: os.getenv(match.group(1), ""), value)
    if isinstance(value, list):
        return [_expand_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _expand_value(item) for key, item in value.items()}
    return value


def _as_mapping(value: Any, field_name: str, source_name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"Source {source_name!r}: {field_name} must be a mapping")
    return {str(key): item for key, item in value.items()}


@dataclass(slots=True, frozen=True)
class SourceConfig:
    """One declarative connector definition.

    Connector-specific fields are kept as validated mappings so new providers and
    pagination strategies can be added in YAML without growing a class per website.
    """

    name: str
    type: SourceType
    url: str
    enabled: bool = True
    rate_limit_sec: float = 0.0
    adapter: str | None = None
    source_group: str | None = None
    company_name: str | None = None
    requires_env: str | None = None
    requires_env_all: list[str] = field(default_factory=list)
    url_env: str | None = None
    item_selector: str | None = None
    title_selector: str | None = None
    company_selector: str | None = None
    link_selector: str | None = None
    desc_selector: str | None = None
    detail_page: bool = False
    wait_timeout_sec: float = 20.0
    method: Literal["GET", "POST"] = "GET"
    headers: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)
    auth: dict[str, Any] = field(default_factory=dict)
    response_path: str | None = None
    field_map: dict[str, str] = field(default_factory=dict)
    pagination: dict[str, Any] = field(default_factory=dict)
    poll_interval_sec: int = 3600
    max_requests_per_day: int | None = None
    category: str = "remote_job_board"
    remote_scope: str = "unknown"
    country_codes: list[str] = field(default_factory=list)
    attribution_name: str | None = None
    attribution_url: str | None = None
    attribution_required: bool = False
    policy_url: str | None = None
    policy_status: str = "unknown"
    usage_scope: str = "personal_digest"
    redistribution_allowed: bool = False
    disabled_reason: str | None = None

    @property
    def missing_environment(self) -> tuple[str, ...]:
        """Names of required environment variables that are not configured (never values)."""
        names = list(self.requires_env_all)
        if self.requires_env:
            names.append(self.requires_env)
        if self.url_env:
            names.append(self.url_env)
        auth_env = self.auth.get("env")
        if isinstance(auth_env, str):
            names.append(auth_env)
        return tuple(sorted({name for name in names if not os.getenv(name)}))

    @property
    def request_ready(self) -> bool:
        """Whether the source passed configuration, credential, and policy gates."""
        if not self.enabled or self.policy_status in {"blocked", "review_required", "unknown"}:
            return False
        return not self.missing_environment


@dataclass(slots=True, frozen=True)
class Settings:
    root_dir: Path
    sources_file: Path
    artifacts_dir: Path
    neon_ingest_url: str | None
    ingest_api_key: str | None
    applier_api_key: str | None = None
    profile_file: Path | None = None
    http_timeout_sec: float = 20.0
    http_concurrency: int = 5
    http_retries: int = 3
    batch_size: int = 50
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, root_dir: Path | None = None) -> Settings:
        root = (root_dir or Path.cwd()).resolve()
        source_override = os.getenv("OCCUPY_SOURCES_FILE")
        artifacts_override = os.getenv("OCCUPY_ARTIFACTS_DIR")
        return cls(
            root_dir=root,
            sources_file=Path(source_override) if source_override else root / "config" / "sources.yaml",
            artifacts_dir=Path(artifacts_override) if artifacts_override else root / "artifacts",
            neon_ingest_url=os.getenv("NEON_INGEST_URL"),
            ingest_api_key=os.getenv("INGEST_API_KEY"),
            applier_api_key=os.getenv("APPLIER_API_KEY"),
            profile_file=Path(os.getenv("CANDIDATE_PROFILE_FILE", str(root / "config" / "candidate_profile.yaml"))),
            http_timeout_sec=float(os.getenv("HTTP_TIMEOUT_SEC", "20")),
            http_concurrency=min(5, max(1, int(os.getenv("HTTP_CONCURRENCY", "5")))),
            http_retries=min(3, max(0, int(os.getenv("HTTP_RETRIES", "3")))),
            batch_size=max(1, min(100, int(os.getenv("INGEST_BATCH_SIZE", "50")))),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
        )


def load_registry(path: Path) -> tuple[list[SourceConfig], dict[str, list[str]]]:
    """Load and validate connector definitions and digest keyword taxonomy."""
    if not path.is_file():
        raise FileNotFoundError(f"Source registry not found: {path}")
    loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        raise ValueError("Source registry root must be a YAML mapping")

    source_rows = loaded.get("sources", [])
    if not isinstance(source_rows, list):
        raise ValueError("sources must be a YAML list")

    sources: list[SourceConfig] = []
    names: set[str] = set()
    for index, original in enumerate(source_rows):
        if not isinstance(original, dict):
            raise ValueError(f"sources[{index}] must be a mapping")
        row = _expand_value(original)
        name = str(row.get("name", "")).strip()
        if not name or name in names:
            raise ValueError(f"sources[{index}] has an empty or duplicate name: {name!r}")
        names.add(name)

        source_type = row.get("type")
        if source_type not in {"rss", "json", "selenium"}:
            raise ValueError(f"Source {name!r} has unsupported type {source_type!r}")
        url_env = str(row["url_env"]) if row.get("url_env") else None
        environment_url = os.getenv(url_env, "").strip() if url_env else ""
        url = environment_url or str(row.get("url", "")).strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"Source {name!r} must have an absolute HTTP(S) url")

        required_env = row.get("requires_env")
        required_env_all = row.get("requires_env_all", [])
        if not isinstance(required_env_all, list) or not all(isinstance(item, str) and item.strip() for item in required_env_all):
            raise ValueError(f"Source {name!r} requires_env_all must be a list of non-empty environment variable names")
        auth = _as_mapping(row.get("auth"), "auth", name)
        auth_env = auth.get("env")
        environment_ready = not required_env or bool(os.getenv(str(required_env)))
        environment_ready = environment_ready and all(bool(os.getenv(item)) for item in required_env_all)
        if url_env:
            environment_ready = environment_ready and bool(environment_url)
        if auth_env:
            environment_ready = environment_ready and bool(os.getenv(str(auth_env)))
        policy_status = str(row.get("policy_status", "unknown"))
        if policy_status not in _ALLOWED_POLICY_STATES:
            raise ValueError(f"Source {name!r} has invalid policy_status {policy_status!r}")
        enabled = bool(row.get("enabled", False)) and environment_ready
        if policy_status in {"blocked", "review_required", "unknown"}:
            enabled = False

        method = str(row.get("method", "GET")).upper()
        if method not in {"GET", "POST"}:
            raise ValueError(f"Source {name!r} method must be GET or POST")
        pagination = _as_mapping(row.get("pagination"), "pagination", name)
        mode = pagination.get("mode", "none")
        if mode not in {"none", "page", "offset", "cursor"}:
            raise ValueError(f"Source {name!r} has unsupported pagination mode {mode!r}")
        if int(pagination.get("max_pages", 1)) < 1:
            raise ValueError(f"Source {name!r} pagination.max_pages must be at least 1")

        headers = _as_mapping(row.get("headers"), "headers", name)
        params = _as_mapping(row.get("params"), "params", name)
        body = _as_mapping(row.get("body"), "body", name)
        field_map = _as_mapping(row.get("field_map"), "field_map", name)
        sources.append(SourceConfig(
            name=name,
            type=source_type,
            url=url,
            enabled=enabled,
            rate_limit_sec=max(0.0, float(row.get("rate_limit_sec", 0.0))),
            adapter=str(row["adapter"]) if row.get("adapter") else None,
            source_group=str(row["source_group"]) if row.get("source_group") else None,
            company_name=str(row["company_name"]) if row.get("company_name") else None,
            requires_env=str(required_env) if required_env else None,
            requires_env_all=[str(item) for item in required_env_all],
            url_env=url_env,
            item_selector=str(row["item_selector"]) if row.get("item_selector") else None,
            title_selector=str(row["title_selector"]) if row.get("title_selector") else None,
            company_selector=str(row["company_selector"]) if row.get("company_selector") else None,
            link_selector=str(row["link_selector"]) if row.get("link_selector") else None,
            desc_selector=str(row["desc_selector"]) if row.get("desc_selector") else None,
            detail_page=bool(row.get("detail_page", False)),
            wait_timeout_sec=max(1.0, float(row.get("wait_timeout_sec", 20.0))),
            method=method,  # type: ignore[arg-type]
            headers={str(key): str(value) for key, value in headers.items()},
            params=params,
            body=body,
            auth=auth,
            response_path=str(row["response_path"]) if row.get("response_path") else None,
            field_map={str(key): str(value) for key, value in field_map.items()},
            pagination=pagination,
            poll_interval_sec=max(0, int(row.get("poll_interval_sec", 3600))),
            max_requests_per_day=int(row["max_requests_per_day"]) if row.get("max_requests_per_day") is not None else None,
            category=str(row.get("category", "remote_job_board")),
            remote_scope=str(row.get("remote_scope", "unknown")),
            country_codes=[str(code).upper() for code in row.get("country_codes", [])] if isinstance(row.get("country_codes", []), list) else [],
            attribution_name=str(row["attribution_name"]) if row.get("attribution_name") else None,
            attribution_url=str(row["attribution_url"]) if row.get("attribution_url") else None,
            attribution_required=bool(row.get("attribution_required", False)),
            policy_url=str(row["policy_url"]) if row.get("policy_url") else None,
            policy_status=policy_status,
            usage_scope=str(row.get("usage_scope", "personal_digest")),
            redistribution_allowed=bool(row.get("redistribution_allowed", False)),
            disabled_reason=str(row["disabled_reason"]) if row.get("disabled_reason") else None,
        ))

    tags_value = loaded.get("tag_keywords", {})
    if not isinstance(tags_value, dict):
        raise ValueError("tag_keywords must be a YAML mapping")
    tag_keywords: dict[str, list[str]] = {}
    for key, terms in tags_value.items():
        if not isinstance(terms, list) or not all(isinstance(term, str) for term in terms):
            raise ValueError(f"tag_keywords.{key} must be a list of strings")
        tag_keywords[str(key)] = [term.casefold().strip() for term in terms if term.strip()]
    return sources, tag_keywords
