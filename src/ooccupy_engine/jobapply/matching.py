#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.4.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-18"

"""Title matching and URL safety checks using centralized config."""

from collections.abc import Sequence
from urllib.parse import urlsplit

from ..configs.jobapplyconf import BLOCKED_DOMAINS, TITLE_SEPARATOR_RE


def normalize_title(text: str) -> str:
    """Normalize a title for comparison."""
    if not isinstance(text, str):
        return ""
    return TITLE_SEPARATOR_RE.sub(" ", text.casefold()).strip()


def _tokens(text: str) -> set[str]:
    return set(normalize_title(text).split())


def _try_match(job_title: str, target: str) -> str | None:
    job_norm = normalize_title(job_title)
    target_norm = normalize_title(target)
    if not job_norm or not target_norm:
        return None
    if target_norm in job_norm:
        return "substring"
    target_tokens = _tokens(target)
    if len(target_tokens) >= 2 and target_tokens <= _tokens(job_title):
        return "token_subset"
    return None


def match_target_title(
    job_title: str,
    target_titles: Sequence[str],
) -> tuple[str, str] | None:
    """Find the best (longest) matching target title for a job title."""
    if not isinstance(job_title, str) or not job_title.strip():
        return None
    if not target_titles:
        return None
    best: tuple[str, str] | None = None
    for target in target_titles:
        if not isinstance(target, str):
            continue
        reason = _try_match(job_title, target)
        if reason is None:
            continue
        if best is None or len(target) > len(best[0]):
            best = (target, reason)
    return best


def safe_https_url(value: object) -> str | None:
    """Return ``value`` only if it is a clean ``https://`` URL."""
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname:
        return None
    if parts.username or parts.password:
        return None
    return candidate


def is_blocked_domain(*urls: str) -> bool:
    """Return ``True`` if any URL or bare hostname belongs to a blocked domain."""
    for value in urls:
        if not isinstance(value, str) or not value.strip():
            continue
        if "://" not in value:
            host = value.casefold().strip()
        else:
            try:
                host = (urlsplit(value).hostname or "").casefold()
            except ValueError:
                continue
        host = host.removeprefix("www.")
        if not host:
            continue
        for blocked in BLOCKED_DOMAINS:
            base = blocked.split(".", 1)[0]
            if host == blocked or host.endswith("." + blocked) or host == base:
                return True
    return False
