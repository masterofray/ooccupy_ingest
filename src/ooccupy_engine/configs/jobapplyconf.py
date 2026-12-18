#!/usr/bin/env python3

from __future__ import annotations
"""jobapply settings tersentral — dibaca dari ``configs/configuration.ini``.

PUSAT KENAPA?
  Sebelumnya seluruh default jobapply (path profil, model LLM, batas skor,
  folder artefak, ...) di-hard-code di dalam ``jobapply/config.py``.
  Modul ini memindahkan SEMUA sumber konfigurasi itu ke satu tempat:
  section ``[jobapply]`` pada ``configuration.ini``, sehingga konsisten
  dengan fitur pipeline/scraping lainnya.

PRECEDENCE (nilai tertinggi menang):
  1. Argumen eksplisit dari pemanggil (CLI flag / parameter fungsi).
  2. Environment variable (JOBAPPLY_CV_URL, JOBAPPLY_MIN_SCORE, ...).
  3. Nilai pada configuration.ini [jobapply].
  4. Fallback keras di bawah (DEFAULT_*).

CARA PAKAI:
    from ..configs.jobapplyconf import JobApplySettings
    js = JobApplySettings.load()
    js.output_dir      # Path artifacts/jobapply (resolved terhadap root)
    js.minimum_score   # int dari env/ini
"""

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.4.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-18"
__modified__   = "2026-12-18"

import os
import configparser
from dataclasses import dataclass
from pathlib     import Path

LocDir = Path(__file__).resolve().parents[0]

# --- Fallback keras (dipakai hanya bila INI dan env sama-sama kosong) -----
DEFAULT_OPENROUTER_MODEL = "openrouter/free"
DEFAULT_GEMINI_MODEL     = "gemini-3.5-flash-lite"
DEFAULT_RESUME_TIMEOUT   = 10.0


def _load_ini() -> configparser.ConfigParser:
    """Baca configuration.ini tanpa interpolation (nilai literal)."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(LocDir / "configuration.ini", encoding="utf-8")
    return parser


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_bool(name: str) -> bool | None:
    """Tri-state env boolean: None bila variabel tidak diset."""
    raw = _env(name).casefold()
    if not raw:
        return None
    return raw not in {"0", "false", "no", "off"}


def _ini_str(parser: configparser.ConfigParser, option: str, fallback: str) -> str:
    return parser.get("jobapply", option, fallback=fallback).strip()


def _ini_int(parser: configparser.ConfigParser, option: str, fallback: int) -> int:
    raw = _ini_str(parser, option, str(fallback))
    try:
        return int(raw)
    except ValueError:
        return fallback


def _ini_float(parser: configparser.ConfigParser, option: str, fallback: float) -> float:
    raw = _ini_str(parser, option, str(fallback))
    try:
        return float(raw)
    except ValueError:
        return fallback


def _ini_bool(parser: configparser.ConfigParser, option: str, fallback: bool) -> bool:
    raw = _ini_str(parser, option, "true" if fallback else "false").casefold()
    return raw not in {"0", "false", "no", "off"}


def _resolve(root: Path, raw: str) -> Path:
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else (root / candidate).resolve()


@dataclass(frozen=True, slots=True)
class JobApplySettings:
    """Snapshot immutable dari seluruh setting jobapply (INI + env)."""

    root_dir             : Path
    profile_file         : Path
    output_dir           : Path
    tracker_file         : Path
    minimum_score        : int
    limit                : int
    cv_url               : str
    cv_text              : str
    cv_text_path         : str
    cover_enabled        : bool
    cover_model          : str
    openrouter_model     : str
    gemini_model         : str
    resume_timeout_sec   : float
    database_url         : str
    # Agentic AI (fitur baru: kolaborator otonom via Colab/Kaggle + Ollama)
    agent_enabled        : bool
    agent_endpoint       : str
    agent_token          : str
    agent_model          : str
    agent_timeout_sec    : float
    agent_max_steps      : int
    agent_dry_run        : bool

    @classmethod
    def load(cls, *, root_dir: Path | None = None) -> "JobApplySettings":
        """Bangun settings dengan precedence env > configuration.ini."""
        parser = _load_ini()
        root   = (root_dir or Path.cwd()).resolve()

        # Paths — reuse [paths] milik engine bila ada, override [jobapply].
        artifacts_raw = (_env("OCCUPY_ARTIFACTS_DIR")
                         or _ini_str(parser, "artifacts_dir", "")
                         or parser.get("paths", "artifacts_dir", fallback="artifacts"))
        artifacts_dir = _resolve(root, artifacts_raw)
        output_subdir = _ini_str(parser, "output_subdir", "jobapply") or "jobapply"
        tracker_name  = _ini_str(parser, "tracker_filename", "application_tracker.json")

        profile_raw = (_env("JOBAPPLY_PROFILE")
                       or _ini_str(parser, "candidate_profile_file",
                                   parser.get("paths", "candidate_profile_file",
                                              fallback="config/candidate_profile.yaml")))

        # Batas perencanaan: env dulu, lalu INI.
        min_raw = _env("JOBAPPLY_MIN_SCORE")
        minimum_score = int(min_raw) if min_raw.isdigit() else _ini_int(parser, "min_score", 30)
        lim_raw = _env("JOBAPPLY_LIMIT")
        limit = int(lim_raw) if lim_raw.isdigit() else _ini_int(parser, "limit", 30)

        # CV & DB
        cv_url = _env("JOBAPPLY_CV_URL") or _ini_str(parser, "cv_url", "")
        cv_text = _env("JOBAPPLY_CV_TEXT") or _ini_str(parser, "cv_text", "")
        cv_text_path = _env("JOBAPPLY_CV_TEXT_PATH") or _ini_str(parser, "cv_text_path", "")
        db_url = (_env("DATABASE_URL") or _env("NEON_DATABASE_URL")
                  or _ini_str(parser, "database_url", ""))

        # Cover letter / model
        ini_cover = _ini_bool(parser, "cover_enabled", True)
        env_cover = _env_bool("JOBAPPLY_COVER_ENABLED")
        cover_enabled = ini_cover if env_cover is None else env_cover
        cover_model = (_env("JOBAPPLY_COVER_MODEL")
                       or _ini_str(parser, "cover_model", DEFAULT_OPENROUTER_MODEL))
        openrouter_model = (_env("OPENROUTER_MODEL")
                            or _ini_str(parser, "openrouter_model", DEFAULT_OPENROUTER_MODEL))
        gemini_model = (_env("GEMINI_MODEL")
                        or _ini_str(parser, "gemini_model", DEFAULT_GEMINI_MODEL))

        resume_timeout = float(_env("JOBAPPLY_RESUME_TIMEOUT") or
                               _ini_float(parser, "resume_timeout_sec", DEFAULT_RESUME_TIMEOUT))

        # Agentic AI
        agent_enabled = _env_bool("JOBAPPLY_AGENT_ENABLED")
        if agent_enabled is None:
            agent_enabled = _ini_bool(parser, "agent_enabled", False)
        agent_endpoint = _env("JOBAPPLY_AGENT_ENDPOINT") or _ini_str(parser, "agent_endpoint", "")
        agent_token = _env("JOBAPPLY_AGENT_TOKEN") or _ini_str(parser, "agent_token", "")
        agent_model = _env("JOBAPPLY_AGENT_MODEL") or _ini_str(parser, "agent_model", "llama3.1")
        agent_timeout = float(_env("JOBAPPLY_AGENT_TIMEOUT_SEC") or
                              _ini_float(parser, "agent_timeout_sec", 60.0))
        steps_raw = _env("JOBAPPLY_AGENT_MAX_STEPS")
        agent_max_steps = int(steps_raw) if steps_raw.isdigit() else _ini_int(parser, "agent_max_steps", 8)
        agent_dry = _env_bool("JOBAPPLY_AGENT_DRY_RUN")
        if agent_dry is None:
            agent_dry = _ini_bool(parser, "agent_dry_run", True)

        return cls(
            root_dir           = root,
            profile_file       = _resolve(root, profile_raw),
            output_dir         = artifacts_dir / output_subdir,
            tracker_file       = Path(_env("OCCUPY_TRACKER_PATH") or
                                      str(artifacts_dir / output_subdir / tracker_name)),
            minimum_score      = minimum_score,
            limit              = limit,
            cv_url             = cv_url,
            cv_text            = cv_text,
            cv_text_path       = cv_text_path,
            cover_enabled      = cover_enabled,
            cover_model        = cover_model,
            openrouter_model   = openrouter_model,
            gemini_model       = gemini_model,
            resume_timeout_sec = resume_timeout,
            database_url       = db_url,
            agent_enabled      = agent_enabled,
            agent_endpoint     = agent_endpoint,
            agent_token        = agent_token,
            agent_model        = agent_model,
            agent_timeout_sec  = agent_timeout,
            agent_max_steps    = agent_max_steps,
            agent_dry_run      = agent_dry,
        )


if __name__ == "__main__":
    s = JobApplySettings.load()
    for field_name, value in s.__dict__.items():
        print(f"{field_name:20s}: {value}")
