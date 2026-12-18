#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.3.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-14"


"""Build an :class:`ApplicationConfig` from the CENTRAL config + profile.

SINCE 2026-12-18 (Task 1 refactor)
----------------------------------
Semua default konfigurasi jobapply TIDAK lagi di-hard-code di folder ini.
Sumber kebenaran tunggal adalah section ``[jobapply]`` pada
``configs/configuration.ini``, dimuat lewat
:mod:`ooccupy_engine.configs.jobapplyconf.JobApplySettings`
(precedence: argumen pemanggil > environment variable > INI > fallback).
Modul ini hanya merangkai settings itu dengan profil kandidat menjadi
:class:`ApplicationConfig`.

The profile supplies target titles and per-run defaults; environment variables
supply credentials and URLs. This module merges both and validates eagerly so
downstream code never has to defend against ``None`` / empty / wrong types.

Added 2026-12-12
----------------
* **Database URL** — ``DATABASE_URL`` / ``NEON_DATABASE_URL``. When set, every
  cover letter and applied-job event is persisted to Neon.
* **LLM credentials** — ``OPENROUTER_API_KEY`` (primary) and
  ``GEMINI_API_KEY`` (fallback). Both optional; when neither is set cover
  letters are skipped and every packet is still prepared.
* **CV text for prompt context** — resolved from ``JOBAPPLY_CV_TEXT`` (inline),
  ``JOBAPPLY_CV_TEXT_PATH`` (file), or the DB's ``candidate_profile.cv_text``.
"""

import os
import yaml
import json
from typing      import Any
from pathlib     import Path
from dataclasses import dataclass
from ..configs   import logger
from ..configs.jobapplyconf import (JobApplySettings,
                                    DEFAULT_OPENROUTER_MODEL,
                                    DEFAULT_GEMINI_MODEL)
from .matching   import safe_https_url


#: Fallback keras; path sebenarnya diambil dari [jobapply] configuration.ini.
DEFAULT_PROFILE_RELATIVE = Path("config/candidate_profile.yaml")

@dataclass(frozen=True, slots=True)
class ApplicationConfig:
    """All immutable settings needed by one planning pass.

    Attributes
    ----------
    target_titles:
        Ordered role titles that qualify a posting. Empty = no title filter.
    minimum_score, limit:
        Score floor and packet cap, applied after sorting.
    resume_url:
        Validated HTTPS URL to the candidate-owned CV (PDF).
    output_dir:
        Where CSV / Markdown / briefs / cover letters are written.
    tracking_file:
        Local JSON tracking applied/skipped IDs across runs.
    database_url:
        Optional Neon/Postgres URL for durable persistence. ``None`` means
        "run stateless" — cover letters are still generated but not saved
        to the DB, and ``mark --status applied`` only updates the JSON file.
    openrouter_api_key, gemini_api_key:
        Optional LLM credentials. When both are ``None`` cover letter
        generation is disabled entirely.
    cover_letter_enabled:
        Master switch. ``True`` when any LLM key is configured, unless the
        user explicitly disabled it with ``JOBAPPLY_COVER_ENABLED=false``.
    cover_letter_model:
        Model name sent to the provider. Provider-specific — see
        :data:`DEFAULT_OPENROUTER_MODEL` and :data:`DEFAULT_GEMINI_MODEL`.
    profile_cv_text:
        Candidate CV text used as LLM context. Empty string means "no
        context available"; cover letter generation then degrades to
        generating from title/company/description only (still useful, but
        less specific).
    """

    target_titles: tuple[str, ...]
    minimum_score: int
    limit: int
    resume_url: str
    output_dir: Path
    tracking_file: Path
    database_url: str | None
    openrouter_api_key: str | None
    gemini_api_key: str | None
    openrouter_model: str
    gemini_model: str
    cover_letter_enabled: bool
    cover_letter_model: str
    profile_cv_text: str


def _read_profile(profile: Path | dict[str, Any]) -> dict[str, Any]:
    """Load a profile from disk, or accept it verbatim as a dict.

    File format is auto-detected from suffix: ``.yaml``/``.yml`` use PyYAML
    (when installed), anything else uses :mod:`json`. Both loaders return
    ``{}`` on missing or malformed input — a broken profile must not crash
    the planning run.
    """
    if isinstance(profile, dict):
        return dict(profile)
    path = Path(profile)
    if not path.is_file():
        logger.warning("Candidate profile %s not found; assuming empty profile.", path)
        return {}

    raw = path.read_text(encoding="utf-8")
    try:
        if path.suffix.casefold() in {".yaml", ".yml"}:
            if yaml is None:
                logger.warning("PyYAML is not installed; cannot parse %s.", path)
                return {}
            loaded = yaml.safe_load(raw)
        else:
            loaded = json.loads(raw)
    except Exception as exc:
        logger.warning("Could not parse candidate profile %s: %s", path, exc)
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _extract_target_titles(profile: dict[str, Any]) -> tuple[str, ...]:
    """Pull ``target_titles`` out of the profile, tolerating common nestings.

    Checked locations, in order:
        1. ``profile["target_titles"]`` (top-level).
        2. ``profile["search"]["target_titles"]``.
        3. ``profile["candidate"]["target_titles"]``.

    Duplicates are removed while preserving order.
    """
    candidates: list[Any] = [
        profile.get("target_titles"),
        (profile.get("search") or {}).get("target_titles")
        if isinstance(profile.get("search"), dict) else None,
        (profile.get("candidate") or {}).get("target_titles")
        if isinstance(profile.get("candidate"), dict) else None,
    ]
    for value in candidates:
        if isinstance(value, list):
            cleaned = [str(item).strip() for item in value if isinstance(item, str) and item.strip()]
            if cleaned:
                seen: set[str] = set()
                unique: list[str] = []
                for title in cleaned:
                    if title not in seen:
                        seen.add(title)
                        unique.append(title)
                return tuple(unique)
    return tuple()


def _resolve_db_url() -> str | None:
    """Return the Postgres URL from either accepted env var, or ``None``."""
    for name in ("DATABASE_URL", "NEON_DATABASE_URL"):
        value = os.getenv(name, "").strip()
        if value:
            return value
    return None


def _resolve_cv_text_from_env() -> str:
    """Read CV text from an inline env var or a file path.

    Priority: ``JOBAPPLY_CV_TEXT`` (inline) first, then
    ``JOBAPPLY_CV_TEXT_PATH``. Returns ``""`` when neither is set.
    """
    inline = os.getenv("JOBAPPLY_CV_TEXT", "").strip()
    if inline:
        return inline
    path_value = os.getenv("JOBAPPLY_CV_TEXT_PATH", "").strip()
    if path_value:
        try:
            return Path(path_value).read_text(encoding="utf-8").strip()
        except Exception as exc:
            logger.warning("Could not read JOBAPPLY_CV_TEXT_PATH=%r: %s", path_value, exc)
    return ""


def load_tracker_path(
    profile: Path | dict[str, Any] | None = None,
    *,
    tracking_file: Path | None = None,
) -> Path:
    """Return the tracker path without requiring a resume URL.

    Sumber default: ``[jobapply]`` pada configuration.ini (via
    :class:`JobApplySettings`); env ``OCCUPY_TRACKER_PATH`` /
    ``OCCUPY_ARTIFACTS_DIR`` tetap menimpa. Dipakai subcommand ``stats``,
    ``mark`` dan ``agent`` yang tidak butuh CV URL.
    """
    if tracking_file is not None:
        return Path(tracking_file)
    return JobApplySettings.load().tracker_file


def load_config(
    profile: Path | dict[str, Any] | None = None,
    *,
    output_dir: Path | None = None,
    minimum_score: int | None = None,
    limit: int | None = None,
    resume_url: str | None = None,
    tracking_file: Path | None = None,
    database_url: str | None = None,
    openrouter_api_key: str | None = None,
    gemini_api_key: str | None = None,
    openrouter_model: str | None = None,
    gemini_model: str | None = None,
    cover_letter_enabled: bool | None = None,
    cover_letter_model: str | None = None,
    profile_cv_text: str | None = None,
) -> ApplicationConfig:
    """Assemble a validated :class:`ApplicationConfig`.

    Every parameter is optional; omitted values fall back to the central
    configuration (:class:`JobApplySettings`, which already merges env >
    ``configuration.ini [jobapply]``), then the profile, then a module
    default. This keeps the CLI thin while still supporting full
    programmatic construction from tests.

    Raises
    ------
    ValueError
        If the resume URL is not a clean HTTPS URL. (Target titles may be
        empty — that disables title filtering.)
    """
    js = JobApplySettings.load()

    # Profil kandidat: argumen eksplisit > [jobapply] candidate_profile_file.
    if profile is not None:
        profile_path: Path | dict[str, Any] = profile
    else:
        profile_path = js.profile_file
    profile_data = _read_profile(profile_path)

    target_titles = _extract_target_titles(profile_data)

    resolved_output = Path(output_dir) if output_dir is not None else js.output_dir
    resolved_tracker = Path(tracking_file) if tracking_file is not None else js.tracker_file

    raw_resume = (
        resume_url if resume_url is not None
        else (js.cv_url or os.getenv("JOBAPPLY_CV_URL", "").strip())
    )
    safe_resume = safe_https_url(raw_resume)
    if safe_resume is None:
        raise ValueError(
            "A valid HTTPS resume URL is required (set JOBAPPLY_CV_URL / "
            "[jobapply] cv_url in configuration.ini, or pass resume_url=...)."
        )

    # Batas perencanaan: argumen > env/INI (sudah digabung di js) > profil.
    resolved_min = (minimum_score if minimum_score is not None
                    else int(profile_data.get("minimum_score", js.minimum_score)))
    resolved_limit = (limit if limit is not None
                      else int(profile_data.get("limit", js.limit)))

    resolved_db = database_url if database_url is not None else (js.database_url or None)
    resolved_or = openrouter_api_key if openrouter_api_key is not None else os.getenv("OPENROUTER_API_KEY", "").strip() or None
    resolved_gem = gemini_api_key if gemini_api_key is not None else os.getenv("GEMINI_API_KEY", "").strip() or None

    # Cover letters are enabled only when at least one key exists AND the
    # operator has not turned them off (INI/env switch sudah digabung js).
    env_toggle = os.getenv("JOBAPPLY_COVER_ENABLED", "").strip().casefold()
    env_disabled = env_toggle in {"0", "false", "no", "off"}
    if cover_letter_enabled is None:
        cover_letter_enabled = ((resolved_or is not None or resolved_gem is not None)
                                and js.cover_enabled and not env_disabled)

    resolved_model = (
        cover_letter_model
        or js.cover_model
        or DEFAULT_OPENROUTER_MODEL
    )

    resolved_cv_text = (
        profile_cv_text if profile_cv_text is not None
        else (js.cv_text or _resolve_cv_text_from_env())
    )

    resolved_openrouter_model = (
        openrouter_model
        or js.openrouter_model
        or DEFAULT_OPENROUTER_MODEL
    )
    resolved_gemini_model = (
        gemini_model
        or js.gemini_model
        or DEFAULT_GEMINI_MODEL
    )

    return ApplicationConfig(
        target_titles=target_titles,
        minimum_score=max(0, min(100, resolved_min)),
        limit=max(1, min(200, resolved_limit)),
        resume_url=safe_resume,
        output_dir=resolved_output,
        tracking_file=resolved_tracker,
        database_url=resolved_db,
        openrouter_api_key=resolved_or,
        gemini_api_key=resolved_gem,
        openrouter_model=resolved_openrouter_model,
        gemini_model=resolved_gemini_model,
        cover_letter_enabled=cover_letter_enabled,
        cover_letter_model=resolved_model,
        profile_cv_text=resolved_cv_text,
    )