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
__modified__   = "2026-12-19"

"""Title matching (substring, token subset, and cosine similarity) and URL safety checks."""

import math
from collections import Counter
from collections.abc import Sequence
from urllib.parse import urlsplit

from ..configs.jobapplyconf import BLOCKED_DOMAINS, TITLE_SEPARATOR_RE

_STOP_TOKENS = frozenset({
    "the", "and", "for", "with", "of", "in", "to", "a", "an",
    "ii", "iii", "iv", "i", "sr", "jr", "remote", "global", "worldwide",
})


def normalize_title(text: str) -> str:
    """Normalize a title for comparison."""
    if not isinstance(text, str):
        return ""
    return TITLE_SEPARATOR_RE.sub(" ", text.casefold()).strip()


def _tokens(text: str) -> set[str]:
    return set(normalize_title(text).split())


# Generic seniority / role words get low weight so 'Senior Fullstack Engineer'
# does NOT falsely match 'Senior MLOps Engineer' via shared 'senior'+'engineer'.
_LOW_SIGNAL_TOKENS = frozenset({
    "senior", "staff", "lead", "principal", "head", "manager",
    "engineer", "engineering", "developer", "specialist", "software",
})


def _tfidf_tokens(text: str) -> Counter[str]:
    raw = [t for t in normalize_title(text).split() if t and t not in _STOP_TOKENS]
    counts: Counter[str] = Counter()
    for t in raw:
        w = 0.2 if t in _LOW_SIGNAL_TOKENS else 1.0
        counts[t] += w  # type: ignore[assignment]
        if len(t) >= 6 and t not in _LOW_SIGNAL_TOKENS:
            counts[t[:5]] += 0.5  # type: ignore[assignment]
    return counts


def title_cosine_similarity(job_title: str, target: str) -> float:
    """Compute pure-Python cosine similarity between a job title and a target title."""
    a = _tfidf_tokens(job_title)
    b = _tfidf_tokens(target)
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _try_match(job_title: str, target: str, *, min_similarity: float = 0.55) -> tuple[str, float] | None:
    job_norm = normalize_title(job_title)
    target_norm = normalize_title(target)
    if not job_norm or not target_norm:
        return None
    if target_norm in job_norm:
        return ("substring", 1.0)
    target_tokens = _tokens(target)
    if len(target_tokens) >= 2 and target_tokens <= _tokens(job_title):
        return ("token_subset", 0.95)
    sim = title_cosine_similarity(job_title, target)
    if sim >= min_similarity:
        return (f"cosine:{sim:.2f}", sim)
    return None


def match_target_title(
    job_title: str,
    target_titles: Sequence[str],
    *,
    min_similarity: float = 0.55,
) -> tuple[str, str] | None:
    """Find the best matching target title using substring, token subset, or cosine similarity."""
    if not isinstance(job_title, str) or not job_title.strip():
        return None
    if not target_titles:
        return None
    best: tuple[str, str, float] | None = None
    for target in target_titles:
        if not isinstance(target, str):
            continue
        res = _try_match(job_title, target, min_similarity=min_similarity)
        if res is None:
            continue
        reason, sim_score = res
        # Prefer higher match score first, then more specific (longer) target title
        if best is None or (sim_score, len(target)) > (best[2], len(best[0])):
            best = (target, reason, sim_score)
    return (best[0], best[1]) if best is not None else None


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
