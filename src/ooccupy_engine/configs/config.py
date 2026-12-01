#!/usr/bin/env python3

from __future__ import annotations
"""Typed settings and strict, extensible source-registry loading backed by configuration.ini."""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"

import os
import re
import yaml
import configparser
from pathlib     import Path
from typing      import Any, Literal
from dataclasses import dataclass, field

LocDir       = Path(__file__).resolve().parents[0]
SourceType   = Literal["rss", "json", "selenium"]
HttpMethod   = Literal["GET", "POST"]
_ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)\}")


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
        return dict()
    if not isinstance(value, dict):
        raise ValueError(f"Source {source_name!r}: {field_name} must be a mapping")
    return {str(key): item for key, item in value.items()}


def _resolve_path(root: Path, raw_path: str) -> Path:
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else (root / candidate).resolve()


def _parse_csv(raw_value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in raw_value.split(",") if item.strip())


def _load_ini_parser(config_path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    if config_path.is_file():
        parser.read(config_path, encoding="utf-8")
    return parser


def _ini_str(parser: configparser.ConfigParser, section: str, option: str, fallback: str) -> str:
    return parser.get(section, option, fallback=fallback).strip()


def _ini_int(parser: configparser.ConfigParser, section: str, option: str, fallback: int) -> int:
    raw = parser.get(section, option, fallback=str(fallback)).strip()
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid integer in configuration.ini [{section}] {option}: {raw!r}") from exc


def _ini_float(parser: configparser.ConfigParser, section: str, option: str, fallback: float) -> float:
    raw = parser.get(section, option, fallback=str(fallback)).strip()
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid float in configuration.ini [{section}] {option}: {raw!r}") from exc


@dataclass(slots=True, frozen=True)
class SourceDefaults:
    """Default connector values and validation rules loaded from configuration.ini."""

    method                  : HttpMethod      = "GET"
    rate_limit_sec          : float           = 0.0
    wait_timeout_sec        : float           = 20.0
    min_wait_timeout_sec    : float           = 1.0
    poll_interval_sec       : int             = 3600
    pagination_mode         : str             = "none"
    pagination_max_pages    : int             = 1
    category                : str             = "remote_job_board"
    remote_scope            : str             = "unknown"
    policy_status           : str             = "unknown"
    usage_scope             : str             = "personal_digest"
    allowed_source_types    : tuple[str, ...] = ("rss", "json", "selenium")
    allowed_methods         : tuple[str, ...] = ("GET", "POST")
    allowed_pagination_modes: tuple[str, ...] = ("none", "page", "offset", "cursor")
    allowed_policy_states   : tuple[str, ...] = ("verified", "review_required", "blocked", "unknown")
    blocked_policy_states   : tuple[str, ...] = ("blocked", "review_required", "unknown")

    @classmethod
    def from_ini(cls, parser: configparser.ConfigParser) -> SourceDefaults:
        allowed_methods = tuple(
            item.upper()
            for item in _parse_csv(_ini_str(parser, "registry", "allowed_methods", "GET, POST"))
        )
        default_method  = _ini_str(parser, "source_defaults", "method", "GET").upper()
        if default_method not in allowed_methods:
            raise ValueError(
                f"Invalid default method {default_method!r} in configuration.ini [source_defaults]"
            )

        return cls(
            method                  = default_method,  # type: ignore[arg-type]
            rate_limit_sec          = _ini_float(parser, "source_defaults", "rate_limit_sec", 0.0),
            wait_timeout_sec        = _ini_float(parser, "source_defaults", "wait_timeout_sec", 20.0),
            min_wait_timeout_sec    = _ini_float(parser, "source_defaults", "min_wait_timeout_sec", 1.0),
            poll_interval_sec       = _ini_int(parser, "source_defaults", "poll_interval_sec", 3600),
            pagination_mode         = _ini_str(parser, "source_defaults", "pagination_mode", "none"),
            pagination_max_pages    = _ini_int(parser, "source_defaults", "pagination_max_pages", 1),
            category                = _ini_str(parser, "source_defaults", "category", "remote_job_board"),
            remote_scope            = _ini_str(parser, "source_defaults", "remote_scope", "unknown"),
            policy_status           = _ini_str(parser, "source_defaults", "policy_status", "unknown"),
            usage_scope             = _ini_str(parser, "source_defaults", "usage_scope", "personal_digest"),
            allowed_source_types    = _parse_csv(
                _ini_str(parser, "registry", "allowed_source_types", "rss, json, selenium")
            ),
            allowed_methods         = allowed_methods,
            allowed_pagination_modes= _parse_csv(
                _ini_str(parser, "registry", "allowed_pagination_modes", "none, page, offset, cursor")
            ),
            allowed_policy_states   = _parse_csv(
                _ini_str(
                    parser,
                    "registry",
                    "allowed_policy_states",
                    "verified, review_required, blocked, unknown",
                )
            ),
            blocked_policy_states   = _parse_csv(
                _ini_str(
                    parser,
                    "registry",
                    "blocked_policy_states",
                    "blocked, review_required, unknown",
                )
            ),
        )


@dataclass(slots=True, frozen=True)
class SourceConfig:
    """One declarative connector definition."""

    name                  : str
    type                  : SourceType
    url                   : str
    enabled               : bool            = True
    rate_limit_sec        : float           = 0.0
    adapter               : str | None      = None
    source_group          : str | None      = None
    company_name          : str | None      = None
    requires_env          : str | None      = None
    requires_env_all      : list[str]       = field(default_factory=list)
    url_env               : str | None      = None
    item_selector         : str | None      = None
    title_selector        : str | None      = None
    company_selector      : str | None      = None
    link_selector         : str | None      = None
    desc_selector         : str | None      = None
    detail_page           : bool            = False
    wait_timeout_sec      : float           = 20.0
    method                : HttpMethod      = "GET"
    headers               : dict[str, str]  = field(default_factory=dict)
    params                : dict[str, Any]  = field(default_factory=dict)
    body                  : dict[str, Any]  = field(default_factory=dict)
    auth                  : dict[str, Any]  = field(default_factory=dict)
    response_path         : str | None      = None
    field_map             : dict[str, str]  = field(default_factory=dict)
    pagination            : dict[str, Any]  = field(default_factory=dict)
    poll_interval_sec     : int             = 3600
    max_requests_per_day  : int | None      = None
    category              : str             = "remote_job_board"
    remote_scope          : str             = "unknown"
    country_codes         : list[str]       = field(default_factory=list)
    attribution_name      : str | None      = None
    attribution_url       : str | None      = None
    attribution_required  : bool            = False
    policy_url            : str | None      = None
    policy_status         : str             = "unknown"
    usage_scope           : str             = "personal_digest"
    redistribution_allowed: bool            = False
    disabled_reason       : str | None      = None
    blocked_policy_states : tuple[str, ...] = ("blocked", "review_required", "unknown")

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
        if not self.enabled or self.policy_status in self.blocked_policy_states:
            return False
        return not self.missing_environment


@dataclass(slots=True, frozen=True)
class Settings:
    root_dir        : Path
    config_file     : Path
    sources_file    : Path
    artifacts_dir   : Path
    neon_ingest_url : str | None
    ingest_api_key  : str | None
    applier_api_key : str | None     = None
    profile_file    : Path | None    = None
    http_timeout_sec: float          = 20.0
    http_concurrency: int            = 5
    http_retries    : int            = 3
    batch_size      : int            = 50
    log_level       : str            = "INFO"
    source_defaults : SourceDefaults = field(default_factory=SourceDefaults)

    @classmethod
    def from_env(
        cls,
        root_dir   : Path | None = None,
        config_file: Path | None = None,
    ) -> Settings:
        root            = (root_dir or Path.cwd()).resolve()
        config_override = os.getenv("OCCUPY_CONFIG_FILE")
        if config_file is not None:
            resolved_config = _resolve_path(root, str(config_file))
            if not resolved_config.is_file():
                raise FileNotFoundError(f"Configuration file not found: {resolved_config}")
        elif config_override:
            resolved_config = _resolve_path(root, config_override)
            if not resolved_config.is_file():
                raise FileNotFoundError(f"Configuration file not found: {resolved_config}")
        else:
            resolved_config = root / "configuration.ini"
            if not resolved_config.is_file():
                repo_fallback = Path(__file__).resolve().parent.parent / "configuration.ini"
                if repo_fallback.is_file():
                    resolved_config = repo_fallback

        parser = _load_ini_parser(resolved_config)

        # Paths: environment override > configuration.ini
        raw_sources   = os.getenv("OCCUPY_SOURCES_FILE") or _ini_str(
            parser, "paths", "sources_file", "config/sources.yaml"
        )
        raw_artifacts = os.getenv("OCCUPY_ARTIFACTS_DIR") or _ini_str(
            parser, "paths", "artifacts_dir", "artifacts"
        )
        raw_profile   = os.getenv("CANDIDATE_PROFILE_FILE") or _ini_str(
            parser, "paths", "candidate_profile_file", "config/candidate_profile.yaml"
        )

        # HTTP settings & bounds from configuration.ini
        ini_timeout     = _ini_float(parser, "http", "timeout_sec", 20.0)
        ini_concurrency = _ini_int(parser, "http", "concurrency", 5)
        max_concurrency = _ini_int(parser, "http", "max_concurrency", 5)
        ini_retries     = _ini_int(parser, "http", "retries", 3)
        max_retries     = _ini_int(parser, "http", "max_retries", 3)

        http_timeout    = float(os.getenv("HTTP_TIMEOUT_SEC", str(ini_timeout)))
        raw_concurrency = int(os.getenv("HTTP_CONCURRENCY", str(ini_concurrency)))
        raw_retries     = int(os.getenv("HTTP_RETRIES", str(ini_retries)))

        # Ingest settings & bounds from configuration.ini
        ini_batch = _ini_int(parser, "ingest", "batch_size", 50)
        min_batch = _ini_int(parser, "ingest", "min_batch_size", 1)
        max_batch = _ini_int(parser, "ingest", "max_batch_size", 100)
        raw_batch = int(os.getenv("INGEST_BATCH_SIZE", str(ini_batch)))

        # Logging: unified under [logging] level, with fallback to legacy LOG_VERBOSE
        ini_log_level      = _ini_str(parser, "logging", "level", "INFO")
        resolved_log_level = (
            os.getenv("LOG_LEVEL") or os.getenv("LOG_VERBOSE") or ini_log_level
        ).strip().upper()

        return cls(
            root_dir        = root,
            config_file     = resolved_config,
            sources_file    = _resolve_path(root, raw_sources),
            artifacts_dir   = _resolve_path(root, raw_artifacts),
            neon_ingest_url = os.getenv("NEON_INGEST_URL"),
            ingest_api_key  = os.getenv("INGEST_API_KEY"),
            applier_api_key = os.getenv("APPLIER_API_KEY"),
            profile_file    = _resolve_path(root, raw_profile),
            http_timeout_sec= max(1.0, http_timeout),
            http_concurrency= min(max_concurrency, max(1, raw_concurrency)),
            http_retries    = min(max_retries, max(0, raw_retries)),
            batch_size      = max(min_batch, min(max_batch, raw_batch)),
            log_level       = resolved_log_level,
            source_defaults = SourceDefaults.from_ini(parser))


def _resolve_source_defaults(
    registry_path: Path,
    settings     : Settings | None = None,
) -> SourceDefaults:
    if settings is not None:
        return settings.source_defaults
    candidate_ini = registry_path.resolve().parent.parent / "configuration.ini"
    if not candidate_ini.is_file():
        candidate_ini = Path.cwd() / "configuration.ini"
    return SourceDefaults.from_ini(_load_ini_parser(candidate_ini))


def load_registry(
    path    : Path,
    settings: Settings | None = None,
) -> tuple[list[SourceConfig], dict[str, list[str]]]:
    """Load and validate connector definitions and digest keyword taxonomy."""
    if not path.is_file():
        raise FileNotFoundError(f"Source registry not found: {path}")

    defaults = _resolve_source_defaults(path, settings=settings)

    loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or dict()
    if not isinstance(loaded, dict):
        raise ValueError("Source registry root must be a YAML mapping")

    source_rows = loaded.get("sources", list())
    if not isinstance(source_rows, list):
        raise ValueError("sources must be a YAML list")

    sources: list[SourceConfig] = list()
    names  : set[str]           = set()
    for index, original in enumerate(source_rows):
        if not isinstance(original, dict):
            raise ValueError(f"sources[{index}] must be a mapping")
        row  = _expand_value(original)
        name = str(row.get("name", "")).strip()
        if not name or name in names:
            raise ValueError(f"sources[{index}] has an empty or duplicate name: {name!r}")
        names.add(name)

        source_type = row.get("type")
        if source_type not in defaults.allowed_source_types:
            raise ValueError(f"Source {name!r} has unsupported type {source_type!r}")

        url_env         = str(row["url_env"]) if row.get("url_env") else None
        environment_url = os.getenv(url_env, "").strip() if url_env else ""
        url             = environment_url or str(row.get("url", "")).strip()
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"Source {name!r} must have an absolute HTTP(S) url")

        required_env     = row.get("requires_env")
        required_env_all = row.get("requires_env_all", list())
        if not isinstance(required_env_all, list) or not all(
            isinstance(item, str) and item.strip() for item in required_env_all
        ):
            raise ValueError(
                f"Source {name!r} requires_env_all must be a list of non-empty environment variable names"
            )

        auth              = _as_mapping(row.get("auth"), "auth", name)
        auth_env          = auth.get("env")
        environment_ready = not required_env or bool(os.getenv(str(required_env)))
        environment_ready = environment_ready and all(
            bool(os.getenv(item)) for item in required_env_all
        )
        if url_env:
            environment_ready = environment_ready and bool(environment_url)
        if auth_env:
            environment_ready = environment_ready and bool(os.getenv(str(auth_env)))

        policy_status = str(row.get("policy_status", defaults.policy_status))
        if policy_status not in defaults.allowed_policy_states:
            raise ValueError(f"Source {name!r} has invalid policy_status {policy_status!r}")

        enabled = bool(row.get("enabled", False)) and environment_ready
        if policy_status in defaults.blocked_policy_states:
            enabled = False

        method = str(row.get("method", defaults.method)).upper()
        if method not in defaults.allowed_methods:
            raise ValueError(
                f"Source {name!r} method must be one of {defaults.allowed_methods}"
            )

        pagination = _as_mapping(row.get("pagination"), "pagination", name)
        mode       = pagination.get("mode", defaults.pagination_mode)
        if mode not in defaults.allowed_pagination_modes:
            raise ValueError(f"Source {name!r} has unsupported pagination mode {mode!r}")
        if int(pagination.get("max_pages", defaults.pagination_max_pages)) < 1:
            raise ValueError(f"Source {name!r} pagination.max_pages must be at least 1")

        headers   = _as_mapping(row.get("headers"), "headers", name)
        params    = _as_mapping(row.get("params"), "params", name)
        body      = _as_mapping(row.get("body"), "body", name)
        field_map = _as_mapping(row.get("field_map"), "field_map", name)

        sources.append(SourceConfig(
        name                  = name,
        type                  = source_type,  # type: ignore[arg-type]
        url                   = url,
        enabled               = enabled,
        rate_limit_sec        = max(0.0, float(row.get("rate_limit_sec", defaults.rate_limit_sec))),
        adapter               = str(row["adapter"]) if row.get("adapter") else None,
        source_group          = str(row["source_group"]) if row.get("source_group") else None,
        company_name          = str(row["company_name"]) if row.get("company_name") else None,
        requires_env          = str(required_env) if required_env else None,
        requires_env_all      = [str(item) for item in required_env_all],
        url_env               = url_env,
        item_selector         = str(row["item_selector"]) if row.get("item_selector") else None,
        title_selector        = str(row["title_selector"]) if row.get("title_selector") else None,
        company_selector      = (
            str(row["company_selector"]) if row.get("company_selector") else None
        ),
        link_selector         = str(row["link_selector"]) if row.get("link_selector") else None,
        desc_selector         = str(row["desc_selector"]) if row.get("desc_selector") else None,
        detail_page           = bool(row.get("detail_page", False)),
        wait_timeout_sec      = max(
            defaults.min_wait_timeout_sec,
            float(row.get("wait_timeout_sec", defaults.wait_timeout_sec)),
        ),
        method                = method,  # type: ignore[arg-type]
        headers               = {str(key): str(value) for key, value in headers.items()},
        params                = params,
        body                  = body,
        auth                  = auth,
        response_path         = str(row["response_path"]) if row.get("response_path") else None,
        field_map             = {str(key): str(value) for key, value in field_map.items()},
        pagination            = pagination,
        poll_interval_sec     = max(
            0, int(row.get("poll_interval_sec", defaults.poll_interval_sec))
        ),
        max_requests_per_day  = (
            int(row["max_requests_per_day"])
            if row.get("max_requests_per_day") is not None
            else None
        ),
        category              = str(row.get("category", defaults.category)),
        remote_scope          = str(row.get("remote_scope", defaults.remote_scope)),
        country_codes         = (
            [str(code).upper() for code in row.get("country_codes", list())]
            if isinstance(row.get("country_codes", list()), list)
            else list()
        ),
        attribution_name      = (
            str(row["attribution_name"]) if row.get("attribution_name") else None
        ),
        attribution_url       = (
            str(row["attribution_url"]) if row.get("attribution_url") else None
        ),
        attribution_required  = bool(row.get("attribution_required", False)),
        policy_url            = str(row["policy_url"]) if row.get("policy_url") else None,
        policy_status         = policy_status,
        usage_scope           = str(row.get("usage_scope", defaults.usage_scope)),
        redistribution_allowed= bool(row.get("redistribution_allowed", False)),
        disabled_reason       = (
            str(row["disabled_reason"]) if row.get("disabled_reason") else None
        ),
        blocked_policy_states = defaults.blocked_policy_states,
            )
        )

    tags_value = loaded.get("tag_keywords", dict())
    if not isinstance(tags_value, dict):
        raise ValueError("tag_keywords must be a YAML mapping")
    tag_keywords: dict[str, list[str]] = dict()
    for key, terms in tags_value.items():
        if not isinstance(terms, list) or not all(isinstance(term, str) for term in terms):
            raise ValueError(f"tag_keywords.{key} must be a list of strings")
        tag_keywords[str(key)] = [term.casefold().strip() for term in terms if term.strip()]
    return sources, tag_keywords
    
if __name__ == "__main__":
    settings = Settings.from_env()

    assert settings.http_concurrency >= 1
    assert settings.batch_size >= 1

    print(f"Config INI   : {settings.config_file}")
    print(f"Sources YAML : {settings.sources_file}")
    print(f"Log Level    : {settings.log_level}")
    print(f"HTTP Config  : timeout={settings.http_timeout_sec}s, concurrency={settings.http_concurrency}, retries={settings.http_retries}")
    print(f"Batch Size   : {settings.batch_size}")
    print(f"Default Scope: {settings.source_defaults.category} ({settings.source_defaults.policy_status})")

    if settings.sources_file.is_file():
        sources, tag_keywords = load_registry(settings.sources_file, settings=settings)
        ready_count           = sum(1 for src in sources if src.request_ready)
        print(f"Registry     : {len(sources)} sources ({ready_count} ready), {len(tag_keywords)} tag groups")
    else:
        print("Registry     : skipped (sources.yaml is not found.)")