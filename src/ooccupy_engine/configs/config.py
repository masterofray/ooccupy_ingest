#!/usr/bin/env python3

from __future__ import annotations
"""Typed settings and strict, extensible source-registry loading backed by configuration.ini.

WHAT THIS FILE DOES (big picture):
  1. Reads configuration.ini (defaults, limits, feature flags).
  2. Reads configuration values from environment variables when they are set.
  3. Reads sources.yaml (the list of job sources/connectors to poll).
  4. Builds two immutable objects: Settings and SourceConfig.
  5. Blocks unsafe sources early (policy blocked, missing secrets, bad config).

RULE OF THUMB:
  - configuration.ini controls HOW the engine behaves.
  - sources.yaml controls WHERE the engine pulls jobs from.
  - Environment variables override both, so secrets never sit in the repo.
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

import os
import re
import yaml
import configparser
from pathlib     import Path
from urllib.parse import urlsplit
from typing      import Any, Literal
from dataclasses import dataclass, field

LocDir       = Path(__file__).resolve().parents[0]
SourceType   = Literal["rss", "json", "selenium", "playwright"]
HttpMethod   = Literal["GET", "POST"]

# Matches ${SOME_NAME} placeholders inside sources.yaml strings.
# Only A-Z, 0-9 and underscore are allowed inside the braces.
_ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _expand_value(value: Any) -> Any:
    """Replace ${ENV_NAME} placeholders with environment values, recursively.

    USE CASE:
      - sources.yaml may contain: url: "${MY_SOURCE_URL}"
      - This function turns that into the actual URL from os.environ.
      - It walks inside lists and dicts too.

    IMPORTANT:
      - If the env var is missing, it is replaced with "" (empty string).
      - It never logs secret values, so you can call it freely.
    """
    if isinstance(value, str):
        # Every ${NAME} gets swapped with os.getenv(NAME) or "" if missing.
        return _ENV_PATTERN.sub(lambda match: os.getenv(match.group(1), ""), value)
    if isinstance(value, list):
        return [_expand_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _expand_value(item) for key, item in value.items()}
    return value


def _as_mapping(value: Any, field_name: str, source_name: str) -> dict[str, Any]:
    """Coerce a YAML value into a dict, with a clear error message on failure.

    USE CASE:
      - YAML rows like headers, params, body, auth, pagination should be mappings.
      - If YAML put a string or list there by mistake, we raise a friendly error
        that names the source and field so you can fix the YAML.

    EDGE CASE:
      - value=None is treated as an empty dict so optional fields stay optional.
    """
    if value is None:
        return dict()
    if not isinstance(value, dict):
        raise ValueError(f"Source {source_name!r}: {field_name} must be a mapping")
    return {str(key): item for key, item in value.items()}


def _resolve_path(root: Path, raw_path: str) -> Path:
    """Resolve a relative path against a root directory.

    USE CASE:
      - configuration.ini may say sources_file = config/sources.yaml.
      - If you run from another folder, the path should still point to the
        same file, so we anchor it to root (the project root).

    EDGE CASE:
      - Absolute paths are returned unchanged.
    """
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else (root / candidate).resolve()


def _parse_csv(raw_value: str) -> tuple[str, ...]:
    """Split a comma-separated string from configuration.ini into a tuple.

    USE CASE:
      - configuration.ini line: allowed_methods = GET, POST
      - Returns ("GET", "POST").
      - Empty items are skipped, so "GET,,POST" still yields two items.
    """
    return tuple(item.strip() for item in raw_value.split(",") if item.strip())


def _load_ini_parser(config_path: Path) -> configparser.ConfigParser:
    """Load configuration.ini without interpolation.

    WHY NO INTERPOLATION:
      - configparser normally expands %(...)s patterns.
      - JSON values or % signs inside settings would break.
      - Setting interpolation=None keeps values literal.

    EDGE CASE:
      - Missing file returns an empty parser, so defaults apply cleanly.
    """
    parser = configparser.ConfigParser(interpolation=None)
    if config_path.is_file():
        parser.read(config_path, encoding="utf-8")
    return parser


def _ini_str(parser: configparser.ConfigParser, section: str, option: str, fallback: str) -> str:
    """Read a string value from configuration.ini, trimmed, with fallback."""
    return parser.get(section, option, fallback=fallback).strip()


def _ini_int(parser: configparser.ConfigParser, section: str, option: str, fallback: int) -> int:
    """Read an integer from configuration.ini.

    USE CASE:
      - Used for limits like concurrency, retries, batch sizes.
      - Raises a readable error if the raw value is not a number, so you
        know exactly which section/option to fix.
    """
    raw = parser.get(section, option, fallback=str(fallback)).strip()
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid integer in configuration.ini [{section}] {option}: {raw!r}") from exc


def _ini_float(parser: configparser.ConfigParser, section: str, option: str, fallback: float) -> float:
    """Read a float from configuration.ini.

    USE CASE:
      - Used for durations and timing like timeout_sec and rate_limit_sec.
      - Raises a readable error if the raw value is not a number.
    """
    raw = parser.get(section, option, fallback=str(fallback)).strip()
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid float in configuration.ini [{section}] {option}: {raw!r}") from exc


@dataclass(slots=True, frozen=True)
class SourceDefaults:
    """Default connector values shared by every source in sources.yaml.

    WHO USES IT:
      - load_registry() applies these defaults when a YAML row omits a field.

    HOW TO TWEAK IT:
      - Edit configuration.ini sections [source_defaults] and [registry].
      - Do NOT edit this class directly unless you are changing a hard floor.

    NOTABLE FIELDS:
      - allowed_* tuple: hard allowlists. Any row that violates them is rejected.
      - blocked_policy_states: any source matching one of these is disabled.
    """

    method                   : HttpMethod      = "GET"
    rate_limit_sec           : float           = 0.0
    wait_timeout_sec         : float           = 20.0
    min_wait_timeout_sec     : float           = 1.0
    poll_interval_sec        : int             = 3600
    pagination_mode          : str             = "none"
    pagination_max_pages     : int             = 1
    category                 : str             = "remote_job_board"
    remote_scope             : str             = "unknown"
    policy_status            : str             = "unknown"
    usage_scope              : str             = "personal_digest"
    allowed_source_types     : tuple[str, ...] = ("rss", "json", "selenium")
    allowed_methods          : tuple[str, ...] = ("GET", "POST")
    allowed_pagination_modes : tuple[str, ...] = ("none", "page", "offset", "cursor")
    allowed_policy_states    : tuple[str, ...] = ("verified", "owner_approved", "review_required", "blocked", "unknown")
    blocked_policy_states    : tuple[str, ...] = ("blocked", "review_required", "unknown")

    @classmethod
    def from_ini(cls, parser: configparser.ConfigParser) -> SourceDefaults:
        """Build SourceDefaults from a loaded configuration.ini parser.

        ORDER OF VALIDATION:
          1. Read allowed_methods from [registry]. Must be a CSV.
          2. Read default_method from [source_defaults]. It must appear in allowed_methods,
             otherwise the whole file raises, so misconfig is loud.
          3. Read numeric defaults with safe parsing helpers.

        RETURNS:
          A frozen SourceDefaults instance, safe to share across threads.
        """
        allowed_methods = tuple(
            item.upper()
            for item in _parse_csv(_ini_str(parser, "registry", "allowed_methods", "GET, POST"))
        )
        default_method = _ini_str(parser, "source_defaults", "method", "GET").upper()
        if default_method not in allowed_methods:
            raise ValueError(
                f"Invalid default method {default_method!r} in configuration.ini [source_defaults]"
            )

        return cls(
            method                   = default_method,  # type: ignore[arg-type]
            rate_limit_sec           = _ini_float(parser, "source_defaults", "rate_limit_sec", 0.0),
            wait_timeout_sec         = _ini_float(parser, "source_defaults", "wait_timeout_sec", 20.0),
            min_wait_timeout_sec     = _ini_float(parser, "source_defaults", "min_wait_timeout_sec", 1.0),
            poll_interval_sec        = _ini_int(parser, "source_defaults", "poll_interval_sec", 3600),
            pagination_mode          = _ini_str(parser, "source_defaults", "pagination_mode", "none"),
            pagination_max_pages     = _ini_int(parser, "source_defaults", "pagination_max_pages", 1),
            category                 = _ini_str(parser, "source_defaults", "category", "remote_job_board"),
            remote_scope             = _ini_str(parser, "source_defaults", "remote_scope", "unknown"),
            policy_status            = _ini_str(parser, "source_defaults", "policy_status", "unknown"),
            usage_scope              = _ini_str(parser, "source_defaults", "usage_scope", "personal_digest"),
            allowed_source_types     = _parse_csv(
                _ini_str(parser, "registry", "allowed_source_types", "rss, json, selenium")
            ),
            allowed_methods          = allowed_methods,
            allowed_pagination_modes = _parse_csv(
                _ini_str(parser, "registry", "allowed_pagination_modes", "none, page, offset, cursor")
            ),
            allowed_policy_states    = _parse_csv(
                _ini_str(
                    parser,
                    "registry",
                    "allowed_policy_states",
                    "verified, owner_approved, review_required, blocked, unknown",
                )
            ),
            blocked_policy_states    = _parse_csv(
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
    """One fully validated job source (one YAML row from sources.yaml).

    HOW TO READ THE FIELDS:
      - Identity: name, type, url, adapter, source_group, company_name.
      - Gatekeeping: enabled, requires_env, requires_env_all, url_env, auth,
                     policy_status, blocked_policy_states.
      - Request shaping: method, headers, params, body, auth, wait_timeout_sec.
      - Response parsing: response_path, field_map, item_selector,
                          title_selector, company_selector, link_selector,
                          desc_selector, detail_page.
      - Polling and quota: poll_interval_sec, max_requests_per_day,
                          rate_limit_sec, pagination.
      - Compliance and attribution: policy_url, usage_scope,
                                    attribution_*, redistribution_allowed.
    """

    name                   : str
    type                   : SourceType
    url                    : str
    enabled                : bool             = True
    rate_limit_sec         : float            = 0.0
    adapter                : str | None       = None
    source_group           : str | None       = None
    company_name           : str | None       = None
    requires_env           : str | None       = None
    requires_env_all       : list[str]        = field(default_factory=list)
    url_env                : str | None       = None
    item_selector          : str | None       = None
    title_selector         : str | None       = None
    company_selector       : str | None       = None
    link_selector          : str | None       = None
    desc_selector          : str | None       = None
    browser_config         : dict[str, Any]   = field(default_factory=dict)
    detail_page            : bool             = False
    wait_timeout_sec       : float            = 20.0
    method                 : HttpMethod       = "GET"
    headers                : dict[str, str]   = field(default_factory=dict)
    params                 : dict[str, Any]   = field(default_factory=dict)
    body                   : dict[str, Any]   = field(default_factory=dict)
    profile_query          : dict[str, Any]   = field(default_factory=dict)
    auth                   : dict[str, Any]   = field(default_factory=dict)
    response_path          : str | None       = None
    field_map              : dict[str, str]   = field(default_factory=dict)
    pagination             : dict[str, Any]   = field(default_factory=dict)
    poll_interval_sec      : int              = 3600
    max_requests_per_day   : int | None       = None
    category               : str              = "remote_job_board"
    remote_scope           : str              = "unknown"
    country_codes          : list[str]        = field(default_factory=list)
    attribution_name       : str | None       = None
    attribution_url        : str | None       = None
    attribution_required   : bool             = False
    policy_url             : str | None       = None
    policy_status          : str              = "unknown"
    usage_scope            : str              = "personal_digest"
    redistribution_allowed : bool             = False
    disabled_reason        : str | None       = None
    configuration_error    : str | None       = None
    configuration_details  : dict[str, Any]   = field(default_factory=dict)
    blocked_policy_states  : tuple[str, ...]  = ("blocked", "review_required", "unknown")
    fallback_endpoints     : tuple[dict[str, Any], ...] = ()

    @property
    def missing_environment(self) -> tuple[str, ...]:
        """Return the names of required environment variables that are NOT set.

        WHY THIS EXISTS:
          - You need a safe way to tell the user "these secrets are missing"
            without ever printing their values.

        WHAT IT CHECKS:
          - requires_env          (single var name).
          - requires_env_all      (list of var names, all must be set).
          - auth["env"]           (env var that supplies the auth token).

        ``url_env`` is an optional URL override. When absent, the static
        ``url`` in sources.yaml remains usable and does not make the source unready.

        USE CASE:
          - Before polling a source, call this. If it returns a non-empty tuple,
            skip the source and log the missing names.
        """
        names = list(self.requires_env_all)
        if self.requires_env:
            names.append(self.requires_env)
        auth_env = self.auth.get("env")
        if isinstance(auth_env, str):
            names.append(auth_env)
        return tuple(sorted({name for name in names if not os.getenv(name)}))

    @property
    def request_ready(self) -> bool:
        """One-shot gate that says whether this source may be polled right now.

        THREE GATES (all must pass):
          1. enabled is True.
          2. policy_status is NOT in blocked_policy_states.
          3. No required env vars are missing.

        USE CASE:
          - In your fetch loop, do: if not src.request_ready: continue.
          - It will already have been enforced at load time, but keeping it here
            lets you re-check later if env vars changed at runtime.
        """
        if not self.enabled or self.policy_status in self.blocked_policy_states:
            return False
        return not self.missing_environment


@dataclass(slots=True, frozen=True)
class Settings:
    """Immutable runtime configuration for the whole engine.

    BUILD IT ONCE:
      settings = Settings.from_env()

    WHAT YOU CAN READ FROM IT:
      - root_dir, config_file, sources_file, artifacts_dir, profile_file.
      - neon_ingest_url, ingest_api_key, applier_api_key.
      - HTTP knobs: timeout_sec, concurrency, retries.
      - Ingest knobs: batch_size.
      - log_level.
      - source_defaults (the SourceDefaults applied to every YAML row).

    WHY IMMUTABLE:
      - Config should not change after startup, so all callers see the same view.
    """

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
    neon_assistant_timeout_sec: float = 120.0
    min_successful_source_coverage: float = 0.50
    permanent_source_cooldown_sec: int = 21_600
    transient_source_cooldown_sec: int = 1_800
    schema_source_cooldown_sec: int = 21_600
    batch_size      : int            = 50
    log_level       : str            = "INFO"
    source_defaults : SourceDefaults = field(default_factory=SourceDefaults)

    @classmethod
    def from_env(
        cls,
        root_dir   : Path | None = None,
        config_file: Path | None = None,
    ) -> Settings:
        """Build a Settings object from environment variables plus configuration.ini.

        PRECEDENCE (highest wins):
          1. Explicit argument (config_file, root_dir).
          2. Environment variable (OCCUPY_CONFIG_FILE, HTTP_TIMEOUT_SEC, ...).
          3. configuration.ini value.
          4. Hardcoded default in this file.

        CLAMPING:
          - timeout_sec is clamped to a minimum of 1.0.
          - concurrency is clamped to [1, max_concurrency from ini].
          - retries is clamped to [0, max_retries from ini].
          - batch_size is clamped to [min_batch, max_batch from ini].

        WHY CLAMP:
          - A bad environment variable (for example, HTTP_CONCURRENCY=99999)
            should not be allowed to overload the API or leak sockets.

        USE CASE:
          - Top of your pipeline: settings = Settings.from_env()
          - Do not edit fields after creation; build a new one if you need a variant.
        """
        root            = (root_dir or Path.cwd()).resolve()
        config_override = os.getenv("OCCUPY_CONFIG_FILE")

        # Pick which configuration.ini to load.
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
                # The packaged configuration lives beside this module in configs/.
                package_fallback = Path(__file__).resolve().parent / "configuration.ini"
                if package_fallback.is_file():
                    resolved_config = package_fallback

        parser = _load_ini_parser(resolved_config)

        # Paths: environment override > configuration.ini.
        raw_sources   = os.getenv("OCCUPY_SOURCES_FILE") or _ini_str(
            parser, "paths", "sources_file", "config/sources.yaml"
        )
        raw_artifacts = os.getenv("OCCUPY_ARTIFACTS_DIR") or _ini_str(
            parser, "paths", "artifacts_dir", "artifacts"
        )
        raw_profile   = os.getenv("CANDIDATE_PROFILE_FILE") or _ini_str(
            parser, "paths", "candidate_profile_file", "config/candidate_profile.yaml"
        )

        # HTTP bounds (ini) then env override.
        ini_timeout     = _ini_float(parser, "http", "timeout_sec", 20.0)
        ini_concurrency = _ini_int(parser, "http", "concurrency", 5)
        max_concurrency = _ini_int(parser, "http", "max_concurrency", 5)
        ini_retries     = _ini_int(parser, "http", "retries", 3)
        max_retries     = _ini_int(parser, "http", "max_retries", 3)

        # Source-health policy is deliberately independent from HTTP retry
        # behavior. A partial failure remains visible, but does not fail a run
        # when successful provider coverage meets the configured threshold.
        min_source_coverage = float(os.getenv(
            "MIN_SUCCESSFUL_SOURCE_COVERAGE",
            str(_ini_float(parser, "source_health", "min_successful_coverage", 0.50)),
        ))
        permanent_cooldown = int(os.getenv(
            "PERMANENT_SOURCE_COOLDOWN_SEC",
            str(_ini_int(parser, "source_health", "permanent_failure_cooldown_sec", 21_600)),
        ))
        transient_cooldown = int(os.getenv(
            "TRANSIENT_SOURCE_COOLDOWN_SEC",
            str(_ini_int(parser, "source_health", "transient_failure_cooldown_sec", 1_800)),
        ))
        schema_cooldown = int(os.getenv(
            "SCHEMA_SOURCE_COOLDOWN_SEC",
            str(_ini_int(parser, "source_health", "schema_failure_cooldown_sec", 21_600)),
        ))

        http_timeout    = float(os.getenv("HTTP_TIMEOUT_SEC", str(ini_timeout)))
        assistant_timeout = float(os.getenv(
            "NEON_ASSISTANT_TIMEOUT_SEC",
            str(_ini_float(parser, "neon", "assistant_timeout_sec", 120.0)),
        ))
        raw_concurrency = int(os.getenv("HTTP_CONCURRENCY", str(ini_concurrency)))
        raw_retries     = int(os.getenv("HTTP_RETRIES", str(ini_retries)))

        # Ingest batch bounds (ini) then env override.
        ini_batch = _ini_int(parser, "ingest", "batch_size", 50)
        min_batch = _ini_int(parser, "ingest", "min_batch_size", 1)
        max_batch = _ini_int(parser, "ingest", "max_batch_size", 100)
        raw_batch = int(os.getenv("INGEST_BATCH_SIZE", str(ini_batch)))

        # Logging: unified under [logging] level, with fallback to legacy LOG_VERBOSE.
        ini_log_level      = _ini_str(parser, "logging", "level", "INFO")
        resolved_log_level = (
            os.getenv("LOG_LEVEL") or os.getenv("LOG_VERBOSE") or ini_log_level
        ).strip().upper()

        return cls(
            root_dir         = root,
            config_file      = resolved_config,
            sources_file     = _resolve_path(root, raw_sources),
            artifacts_dir    = _resolve_path(root, raw_artifacts),
            neon_ingest_url  = os.getenv("NEON_INGEST_URL"),
            ingest_api_key   = os.getenv("INGEST_API_KEY"),
            applier_api_key  = os.getenv("APPLIER_API_KEY"),
            profile_file     = _resolve_path(root, raw_profile),
            http_timeout_sec = max(1.0, http_timeout),
            http_concurrency = min(max_concurrency, max(1, raw_concurrency)),
            http_retries     = min(max_retries, max(0, raw_retries)),
            neon_assistant_timeout_sec = min(300.0, max(20.0, assistant_timeout)),
            min_successful_source_coverage = min(1.0, max(0.0, min_source_coverage)),
            permanent_source_cooldown_sec = min(604_800, max(60, permanent_cooldown)),
            transient_source_cooldown_sec = min(86_400, max(0, transient_cooldown)),
            schema_source_cooldown_sec = min(604_800, max(60, schema_cooldown)),
            batch_size       = max(min_batch, min(max_batch, raw_batch)),
            log_level        = resolved_log_level,
            source_defaults  = SourceDefaults.from_ini(parser),
        )


def _resolve_source_defaults(
    registry_path: Path,
    settings     : Settings | None = None,
) -> SourceDefaults:
    """Find SourceDefaults even when the caller did not build Settings first.

    ORDER OF LOOKUP:
      1. Reuse settings.source_defaults if a Settings instance was passed.
      2. Otherwise, look for configuration.ini one level above the registry folder.
      3. Otherwise, look in the current working directory.

    USE CASE:
      - When you call load_registry() without Settings, this helper still
        picks up the same defaults from configuration.ini.
    """
    if settings is not None:
        return settings.source_defaults
    candidate_ini = registry_path.resolve().parent.parent / "configuration.ini"
    if not candidate_ini.is_file():
        candidate_ini = Path.cwd() / "configuration.ini"
    if not candidate_ini.is_file():
        candidate_ini = Path(__file__).resolve().parent / "configuration.ini"
    return SourceDefaults.from_ini(_load_ini_parser(candidate_ini))


JOOBLE_COUNTRY_HOSTS: dict[str, str] = {
    "ID": "id.jooble.org",
    "GB": "uk.jooble.org",
    "US": "jooble.org",
    "DE": "de.jooble.org",
    "FR": "fr.jooble.org",
    "ES": "es.jooble.org",
    "PL": "pl.jooble.org",
    "NL": "nl.jooble.org",
    "BR": "br.jooble.org",
    "IN": "in.jooble.org",
    "CA": "ca.jooble.org",
    "AU": "au.jooble.org",
}


def diagnose_jooble_url(
    url: str | None,
    country_codes: list[str] | tuple[str, ...] = (),
    *,
    source_name: str = "jooble",
    env_var: str = "JOOBLE_API_URL",
) -> tuple[str | None, dict[str, Any]]:
    """Validate a Jooble regional endpoint URL and return safe structured diagnostics.

    Never includes the full URL, path, query string, user-info, or API key.
    """
    region_codes = [
        str(code).upper() for code in country_codes
        if isinstance(code, str)
    ]
    expected_hosts = sorted({
        JOOBLE_COUNTRY_HOSTS[code] for code in region_codes if code in JOOBLE_COUNTRY_HOSTS
    })
    expected_format = (
        f"https://{expected_hosts[0]}/api/<your-key>"
        if expected_hosts
        else "https://<country-host>.jooble.org/api/<your-key>"
    )
    cleaned = (url or "").strip()
    details: dict[str, Any] = {
        "source": source_name,
        "env_var": env_var,
        "env_var_set": bool(cleaned),
        "country_codes": region_codes,
        "expected_hosts": expected_hosts,
        "received_host": None,
        "issue": None,
        "failure_scope": "configuration",
        "expected_format": expected_format,
    }
    if not cleaned:
        details["issue"] = "missing_env"
        return (
            f"{env_var} is not set. Set {env_var}={expected_format} as a repository secret.",
            details,
        )
    if not cleaned.startswith(("http://", "https://")):
        details["issue"] = "missing_scheme"
        return (
            f"{env_var} must be a complete HTTPS regional endpoint "
            f"in the form {expected_format}.",
            details,
        )
    parsed_url = urlsplit(cleaned)
    hostname = parsed_url.hostname.casefold() if parsed_url.hostname else None
    details["received_host"] = hostname
    path_parts = [part for part in parsed_url.path.split("/") if part]
    placeholder_key = len(path_parts) == 2 and path_parts[1].casefold() in {
        "not-configured", "your_api_key", "your-key", "api_key", "replace-me", "changeme"
    }
    if parsed_url.scheme != "https":
        details["issue"] = "invalid_scheme"
        return f"{env_var} must use HTTPS and must not contain URL user-info.", details
    if not hostname:
        details["issue"] = "invalid_host"
        return f"{env_var} must include a valid regional jooble.org host ({expected_format}).", details
    if parsed_url.username or parsed_url.password:
        details["issue"] = "userinfo_not_allowed"
        return f"{env_var} must use HTTPS and must not contain URL user-info.", details
    if expected_hosts and hostname not in expected_hosts:
        details["issue"] = "wrong_country_host"
        return (
            f"{env_var} host does not match this source's configured country "
            f"(got host: {hostname}). "
            f"Expected one of: {', '.join(expected_hosts)}. "
            f"Set {env_var}={expected_format}.",
            details,
        )
    if not hostname.endswith("jooble.org"):
        details["issue"] = "invalid_host"
        return f"{env_var} must use an official regional jooble.org host.", details
    if len(path_parts) != 2 or path_parts[0].casefold() != "api":
        details["issue"] = "malformed_path"
        return (
            f"{env_var} must include the complete /api/<key> path; "
            f"store the full regional URL ({expected_format}) in the {env_var} GitHub Secret.",
            details,
        )
    if placeholder_key:
        details["issue"] = "placeholder_key"
        return (
            f"{env_var} must include the complete /api/<key> path with a real regional API key; "
            f"store {expected_format} in the {env_var} GitHub Secret.",
            details,
        )
    if parsed_url.query or parsed_url.fragment:
        details["issue"] = "query_or_fragment_not_allowed"
        return f"{env_var} must not include a query string or fragment.", details
    details["failure_scope"] = None
    return None, details


def validate_jooble_url(
    url: str,
    country_codes: list[str] | tuple[str, ...] = (),
) -> str | None:
    """Validate a Jooble regional endpoint URL without ever leaking its API key.

    Returns a safe error message if invalid, or None if the URL matches the
    configured country and expected ``https://<host>.jooble.org/api/<key>`` shape.
    """
    error, _ = diagnose_jooble_url(url, country_codes)
    return error


def _validate_fallback_endpoints(
    raw_fallbacks: Any,
    *,
    source_name: str,
    adapter_name: str,
    default_type: str,
    default_method: str,
    defaults: SourceDefaults,
) -> tuple[tuple[dict[str, Any], ...], str | None]:
    """Validate optional fallback_endpoints entries on a source row."""
    if raw_fallbacks is None:
        return (), None
    if not isinstance(raw_fallbacks, list):
        return (), f"Source {source_name!r} fallback_endpoints must be a list."
    if adapter_name == "jooble" and raw_fallbacks:
        return (), (
            "Jooble does not support fallback endpoints because each key is "
            "bound to a single country-specific jooble.org host."
        )
    validated: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_fallbacks):
        if isinstance(entry, str):
            candidate: dict[str, Any] = {"url": entry.strip()}
        elif isinstance(entry, dict):
            candidate = dict(entry)
        else:
            return (), (
                f"Source {source_name!r} fallback_endpoints[{idx}] must be a "
                "URL string or mapping."
            )
        cand_url = str(candidate.get("url", "")).strip()
        if not cand_url.startswith(("http://", "https://")):
            return (), (
                f"Source {source_name!r} fallback_endpoints[{idx}].url must be "
                "an absolute HTTP(S) URL."
            )
        parsed = urlsplit(cand_url)
        if not parsed.hostname or parsed.username or parsed.password:
            return (), (
                f"Source {source_name!r} fallback_endpoints[{idx}].url must "
                "have a valid host and no URL user-info."
            )
        cand_type = str(candidate.get("type", default_type)).strip().casefold()
        if cand_type not in {"rss", "json"}:
            return (), (
                f"Source {source_name!r} fallback_endpoints[{idx}].type must be "
                "'rss' or 'json'."
            )
        cand_method = str(candidate.get("method", default_method)).strip().upper()
        if cand_method not in defaults.allowed_methods:
            return (), (
                f"Source {source_name!r} fallback_endpoints[{idx}].method must be "
                f"one of {defaults.allowed_methods}."
            )
        pagination = candidate.get("pagination")
        if pagination is not None and not isinstance(pagination, dict):
            return (), (
                f"Source {source_name!r} fallback_endpoints[{idx}].pagination "
                "must be a mapping."
            )
        normalized: dict[str, Any] = {
            "url": cand_url,
            "type": cand_type,
            "method": cand_method,
        }
        for key in ("adapter", "response_path", "pagination", "params", "body", "headers"):
            if key in candidate and candidate[key] is not None:
                normalized[key] = candidate[key]
        validated.append(normalized)
    return tuple(validated), None


def load_registry(
    path    : Path,
    settings: Settings | None = None,
) -> tuple[list[SourceConfig], dict[str, list[str]]]:
    """Load and validate every source row from sources.yaml.

    STEPS:
      1. Read YAML. Root must be a mapping.
      2. sources must be a list of mappings.
      3. For each row:
         - Expand ${ENV} placeholders.
         - Reject empty or duplicate name.
         - Validate type and url.
         - Validate requires_env_all shape.
         - Compute enabled by combining YAML, env availability and policy.
         - Validate method and pagination.
         - Build a SourceConfig.
      4. Read tag_keywords (mapping of group name to list of terms).
      5. Return (sources, tag_keywords).

    WHY ENFORCE HARD REJECTIONS:
      - Misconfigured sources silently polling is worse than a loud error.
      - Anything unsafe (policy, method, url) is rejected with a specific message.

    USE CASE:
      - sources, tags = load_registry(settings.sources_file, settings=settings)
      - Use tag_keywords later to tag jobs by matching terms in the title/description.
    """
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
        # Expand ${ENV} placeholders before validation.
        row  = _expand_value(original)
        name = str(row.get("name", "")).strip()
        if not name or name in names:
            raise ValueError(f"sources[{index}] has an empty or duplicate name: {name!r}")
        names.add(name)

        # Validate type against the allowlist.
        source_type = row.get("type")
        if source_type not in defaults.allowed_source_types:
            raise ValueError(f"Source {name!r} has unsupported type {source_type!r}")

        # URL can come from YAML or from an env var. Env var wins if set.
        url_env         = str(row["url_env"]) if row.get("url_env") else None
        environment_url = os.getenv(url_env, "").strip() if url_env else ""
        url             = environment_url or str(row.get("url", "")).strip()
        adapter_name    = str(row.get("adapter", "")).strip().casefold()
        configuration_error: str | None = None
        configuration_details: dict[str, Any] = {}
        if not url.startswith(("http://", "https://")):
            if adapter_name == "jooble":
                # A malformed GitHub Secret must quarantine only Jooble, not
                # prevent unrelated feeds from loading and running.
                configuration_error, configuration_details = diagnose_jooble_url(
                    environment_url,
                    row.get("country_codes", []) if isinstance(row.get("country_codes", []), list) else [],
                    source_name=name,
                    env_var=url_env or "JOOBLE_API_URL",
                )
                url = str(row.get("url", "https://id.jooble.org/api/not-configured")).strip()
            elif environment_url:
                # Quarantine any source with a malformed url_env override so
                # unrelated healthy feeds continue running.
                configuration_error = (
                    f"{url_env} must be an absolute HTTP(S) URL."
                )
                fallback_url = str(row.get("url", "")).strip()
                url = fallback_url if fallback_url.startswith(("http://", "https://")) else "https://invalid.local/not-configured"
            else:
                raise ValueError(f"Source {name!r} must have an absolute HTTP(S) url")

        if adapter_name == "jooble" and environment_url and configuration_error is None:
            jooble_error, jooble_details = diagnose_jooble_url(
                environment_url,
                row.get("country_codes", []) if isinstance(row.get("country_codes", []), list) else [],
                source_name=name,
                env_var=url_env or "JOOBLE_API_URL",
            )
            if jooble_error is not None:
                configuration_error = jooble_error
                configuration_details = jooble_details
                # Never retain a rejected secret-bearing URL on the SourceConfig.
                url = str(row.get("url", "https://id.jooble.org/api/not-configured")).strip()

        # requires_env_all must be a list of non-empty strings.
        required_env     = row.get("requires_env")
        required_env_all = row.get("requires_env_all", list())
        if not isinstance(required_env_all, list) or not all(
            isinstance(item, str) and item.strip() for item in required_env_all
        ):
            raise ValueError(
                f"Source {name!r} requires_env_all must be a list of non-empty environment variable names"
            )

        # Compute environment readiness by checking every required env var.
        auth              = _as_mapping(row.get("auth"), "auth", name)
        auth_env          = auth.get("env")
        environment_ready = not required_env or bool(os.getenv(str(required_env)))
        environment_ready = environment_ready and all(
            bool(os.getenv(item)) for item in required_env_all
        )
        if auth_env:
            environment_ready = environment_ready and bool(os.getenv(str(auth_env)))

        if adapter_name == "jooble" and not environment_url and configuration_error is None:
            _, configuration_details = diagnose_jooble_url(
                "",
                row.get("country_codes", []) if isinstance(row.get("country_codes", []), list) else [],
                source_name=name,
                env_var=url_env or "JOOBLE_API_URL",
            )

        # Policy check must happen before enabled is finalized.
        policy_status = str(row.get("policy_status", defaults.policy_status))
        if policy_status not in defaults.allowed_policy_states:
            raise ValueError(f"Source {name!r} has invalid policy_status {policy_status!r}")

        enabled = bool(row.get("enabled", False)) and environment_ready and configuration_error is None
        if policy_status in defaults.blocked_policy_states:
            enabled = False

        # Method must be in the allowlist.
        method = str(row.get("method", defaults.method)).upper()
        if method not in defaults.allowed_methods:
            raise ValueError(
                f"Source {name!r} method must be one of {defaults.allowed_methods}"
            )

        # Optional validated fallback endpoints for transient failures.
        fallback_endpoints, fallback_error = _validate_fallback_endpoints(
            row.get("fallback_endpoints"),
            source_name=name,
            adapter_name=adapter_name,
            default_type=str(source_type),
            default_method=method,
            defaults=defaults,
        )
        if fallback_error is not None and configuration_error is None:
            configuration_error = fallback_error
            enabled = False

        # Pagination mode and max_pages checks.
        pagination = _as_mapping(row.get("pagination"), "pagination", name)
        mode       = pagination.get("mode", defaults.pagination_mode)
        if mode not in defaults.allowed_pagination_modes:
            raise ValueError(f"Source {name!r} has unsupported pagination mode {mode!r}")
        if int(pagination.get("max_pages", defaults.pagination_max_pages)) < 1:
            raise ValueError(f"Source {name!r} pagination.max_pages must be at least 1")

        # Coerce structured request-building sections to mappings.
        headers   = _as_mapping(row.get("headers"), "headers", name)
        params    = _as_mapping(row.get("params"), "params", name)
        body      = _as_mapping(row.get("body"), "body", name)
        profile_query = _as_mapping(row.get("profile_query"), "profile_query", name)
        field_map = _as_mapping(row.get("field_map"), "field_map", name)
        browser_config = _as_mapping(row.get("browser_config"), "browser_config", name)

        sources.append(SourceConfig(
            name                   = name,
            type                   = source_type,  # type: ignore[arg-type]
            url                    = url,
            enabled                = enabled,
            rate_limit_sec         = max(0.0, float(row.get("rate_limit_sec", defaults.rate_limit_sec))),
            adapter                = str(row["adapter"]) if row.get("adapter") else None,
            source_group           = str(row["source_group"]) if row.get("source_group") else None,
            company_name           = str(row["company_name"]) if row.get("company_name") else None,
            requires_env           = str(required_env) if required_env else None,
            requires_env_all       = [str(item) for item in required_env_all],
            url_env                = url_env,
            item_selector          = str(row["item_selector"]) if row.get("item_selector") else None,
            title_selector         = str(row["title_selector"]) if row.get("title_selector") else None,
            company_selector       = (
                str(row["company_selector"]) if row.get("company_selector") else None
            ),
            link_selector          = str(row["link_selector"]) if row.get("link_selector") else None,
            desc_selector          = str(row["desc_selector"]) if row.get("desc_selector") else None,
            browser_config         = browser_config,
            detail_page            = bool(row.get("detail_page", False)),
            wait_timeout_sec       = max(
                defaults.min_wait_timeout_sec,
                float(row.get("wait_timeout_sec", defaults.wait_timeout_sec)),
            ),
            method                 = method,  # type: ignore[arg-type]
            headers                = {str(key): str(value) for key, value in headers.items()},
            params                 = params,
            body                   = body,
            profile_query          = profile_query,
            auth                   = auth,
            response_path          = str(row["response_path"]) if row.get("response_path") else None,
            field_map              = {str(key): str(value) for key, value in field_map.items()},
            pagination             = pagination,
            poll_interval_sec      = max(
                0, int(row.get("poll_interval_sec", defaults.poll_interval_sec))
            ),
            max_requests_per_day   = (
                int(row["max_requests_per_day"])
                if row.get("max_requests_per_day") is not None
                else None
            ),
            category               = str(row.get("category", defaults.category)),
            remote_scope           = str(row.get("remote_scope", defaults.remote_scope)),
            country_codes          = (
                [str(code).upper() for code in row.get("country_codes", list())]
                if isinstance(row.get("country_codes", list()), list)
                else list()
            ),
            attribution_name       = (
                str(row["attribution_name"]) if row.get("attribution_name") else None
            ),
            attribution_url        = (
                str(row["attribution_url"]) if row.get("attribution_url") else None
            ),
            attribution_required   = bool(row.get("attribution_required", False)),
            policy_url             = str(row["policy_url"]) if row.get("policy_url") else None,
            policy_status          = policy_status,
            usage_scope            = str(row.get("usage_scope", defaults.usage_scope)),
            redistribution_allowed = bool(row.get("redistribution_allowed", False)),
            disabled_reason        = (
                str(row["disabled_reason"]) if row.get("disabled_reason") else None
            ),
            configuration_error    = configuration_error,
            configuration_details  = configuration_details,
            blocked_policy_states  = defaults.blocked_policy_states,
            fallback_endpoints     = fallback_endpoints,
        ))

    # tag_keywords: mapping of group name to list of casefolded search terms.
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
    """Simple manual smoke test. Run: python config.py

    WHAT IT PRINTS:
      - Which configuration.ini was found.
      - Which sources.yaml was found.
      - Effective log level, HTTP settings, batch size.
      - Default scope and policy.
      - Number of sources and how many are request_ready.

    USE THIS WHEN:
      - You just edited configuration.ini or sources.yaml.
      - You want to confirm your env vars are actually being read.
    """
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