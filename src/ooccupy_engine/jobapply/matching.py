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


"""Title matching between OOccupy postings and the candidate's target roles.

The user maintains a list of target titles in ``candidate_profile.yaml``.
This module decides whether a given job title is "the same kind of role":

* **Substring match is primary.** "Senior Data Scientist - GenAI" matches
  the target "Senior Data Scientist".
* **Token-subset match is fallback.** "Data Scientist (Senior)" matches
  "Senior Data Scientist" (target tokens appear in any order).
* **Fuzzy matching is intentionally NOT enabled.** Ratio-based matchers
  (``difflib.SequenceMatcher``) accept "Senior Data Scientist" →
  "Senior Data Analyst" at common thresholds, which is the wrong direction.

When multiple targets match, the longest one wins. A "Senior Data Scientist"
posting reports "Senior Data Scientist" as the match, not "Data Scientist" —
that gives the user a more specific reason in the packet.
"""

import re
from collections.abc import Sequence
from urllib.parse import urlsplit


#: Characters treated as word separators when normalizing titles.
_TITLE_SEPARATOR_RE = re.compile(r"[^a-z0-9]+")

#: Blocklist of domains the plan will never include, regardless of profile.
BLOCKED_DOMAINS: tuple[str, ...] = ("linkedin.com",)


def normalize_title(text: str) -> str:
    """Normalize a title for comparison.

    Lowercases, replaces any run of non-alphanumeric characters with a
    single space, then collapses whitespace and strips. This makes
    ``"Senior  Data-Scientist"``, ``"SENIOR DATA SCIENTIST"``, and
    ``"senior.data.scientist"`` all compare equal.
    """
    if not isinstance(text, str):
        return ""
    return _TITLE_SEPARATOR_RE.sub(" ", text.casefold()).strip()


def _tokens(text: str) -> set[str]:
    """Split a normalized title into a set of tokens (duplicates collapsed)."""
    return set(normalize_title(text).split())


def _try_match(job_title: str, target: str) -> str | None:
    """Return the match reason (``"substring"`` / ``"token_subset"``) or ``None``."""
    job_norm = normalize_title(job_title)
    target_norm = normalize_title(target)
    if not job_norm or not target_norm:
        return None

    # 1. Substring: the cleanest, most common positive signal.
    if target_norm in job_norm:
        return "substring"

    # 2. Token subset: every target token appears somewhere in the job title.
    #    Guarded by requiring >= 2 target tokens so a one-word target like
    #    "Data" would not match any title containing "Data".
    target_tokens = _tokens(target)
    if len(target_tokens) >= 2 and target_tokens <= _tokens(job_title):
        return "token_subset"

    return None


def match_target_title(
    job_title: str,
    target_titles: Sequence[str],
) -> tuple[str, str] | None:
    """Find the best matching target title for a job title.

    Parameters
    ----------
    job_title:
        Posting title as it appears in the digest. Empty or non-string
        input returns ``None`` immediately.
    target_titles:
        Ordered sequence from the candidate profile.

    Returns
    -------
    tuple[str, str] | None
        ``(matched_target, reason)`` on success, ``None`` otherwise.
    """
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
        # Longest target wins so "Senior Data Scientist" beats "Data Scientist".
        if best is None or len(target) > len(best[0]):
            best = (target, reason)
    return best


def safe_https_url(value: object) -> str | None:
    """Return ``value`` only if it is a clean ``https://`` URL.

    Rejects non-strings, empty strings, non-HTTPS schemes, URLs with no
    hostname, and URLs with embedded userinfo (``https://user:pass@...``,
    an easy vector for credential phishing). The returned string is the
    original (stripped) value, so display code can round-trip it.
    """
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
    """Return ``True`` if any URL or bare hostname belongs to a blocked domain.

    Matches against the parsed hostname (exact or subdomain), never the
    raw string. So ``https://linkedin.com``, ``https://www.linkedin.com``,
    ``https://jobs.linkedin.com``, and the bare source label ``"linkedin"``
    all count as blocked. ``https://example.com/linkedin-clone`` does
    not.
    """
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
            base = blocked.split(".", 1)[0]   # "linkedin"
            if host == blocked or host.endswith("." + blocked) or host == base:
                return True
    return False