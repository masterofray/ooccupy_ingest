#!/usr/bin/env python3

"""Low-level, side-effect-free extractors used by the digester pipeline.

Every function here is deliberately **pure** (or nearly so) and has its own
local failover. The higher-level orchestration in :mod:`digester` composes these
extractors and relies on them raising nothing that would nuke an entire record.
"""
from __future__ import annotations

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.2"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-12"

import re
import json
import hashlib
from collections.abc import Mapping
from datetime        import UTC, datetime
from re              import Pattern
from typing          import Any
from ..configs       import logger
from .digconstants import (EMPLOYMENT_TYPE_TERMS,
                           HYBRID_TERMS_RE,
                           MAX_META_STRING_VALUE,
                           MAX_RAW_META_CHARS,
                           ONSITE_TERMS_RE,
                           PRIORITY_META_KEYS,
                           REMOTE_SOURCE_SCOPES,
                           REMOTE_TERMS_RE,
                           SENIORITY_OPENING_PATTERNS,
                           SENIORITY_TITLE_PATTERNS,
                           VISA_NEGATIVE_RE,
                           VISA_POSITIVE_RE)

# ===================================================
# Money & Timestamp Parsing Helpers
# ===================================================
def parse_money_value(value: str, suffix: str | None) -> int:
    """Convert a numeric salary token and optional k/m suffix into an integer amount.

    Contract
    --------
    * ``value`` is a numeric literal string, possibly containing thousands
      separators (``"150,000"``).
    * ``suffix`` is an optional magnitude character: ``"k"`` (×1,000),
      ``"m"`` (×1,000,000), or anything else / ``None`` (×1).
    * The suffix comparison is case-insensitive and whitespace-tolerant, so
      ``" K "`` and ``"k"`` behave identically.

    Raises
    ------
    ValueError
        If ``value`` cannot be parsed as a float (including the empty string).
        The caller (:func:`digester.extract_salary`) wraps this in a broad
        ``try/except`` so a malformed numeric token degrades to "no salary"
        rather than killing the record.

    Rounding uses :func:`round` before :class:`int` truncation to avoid the
    classic `int(1.999)` → `1` surprise.
    """
    number = float(value.replace(",", ""))
    match (suffix or "").strip().casefold():
        case "k":
            multiplier = 1_000
        case "m":
            multiplier = 1_000_000
        case _:
            multiplier = 1
    return int(round(number * multiplier))


def parse_published_iso(value: str | None) -> str:
    """Normalize an ISO timestamp string into UTC, falling back to current ingestion time.

    Accepted inputs: any string parseable by :meth:`datetime.fromisoformat`
    after replacing a trailing ``Z`` with ``+00:00``. Naive timestamps
    (no timezone) are assumed to be UTC. Output is always a full
    ``YYYY-MM-DDTHH:MM:SS+00:00`` string in UTC.

    Why a *string* is returned rather than a :class:`datetime`: the value is
    stored on :class:`JobRecord` and rendered into JSON/CSV/Markdown, so an
    ISO string is the lowest-friction interchange format. All downstream
    comparisons rely on lexicographic ordering, which is valid for ISO-8601.

    Non-string inputs (``None``, ints, floats) are silently treated as
    "missing" — this keeps a bad ``published_at`` from raising inside the
    record constructor.
    """
    if value and isinstance(value, str):
        cleaned = value.strip()
        if cleaned:
            try:
                parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
                # ``fromisoformat`` returns naive datetimes when no offset is
                # present; interpret those as UTC rather than local time.
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                return parsed.astimezone(UTC).isoformat()
            except ValueError:
                logger.debug("Unparseable publication timestamp %r; defaulting to current UTC.", cleaned)
    return datetime.now(UTC).isoformat()


# ==============================================================================
# Tag Compilation & Extraction (O(K) Precompiled Patterns)
# ==============================================================================
def compile_tag_patterns(keywords: Mapping[str, list[str]]) -> dict[str, Pattern[str]]:
    """Compile one combined boundary-aware regex per tag ahead of the ingestion loop.

    Why precompile
    --------------
    Each job record is matched against every tag pattern. If we compiled the
    regex per-record we would pay the ``re.compile`` cost N_jobs × K_tags times.
    Building K compiled patterns once and reusing them collapses that to K.

    Pattern shape
    -------------
    For each tag we join its terms with ``|`` and wrap in:

        ``(?<![a-z0-9])(?:term1|term2)(?![a-z0-9])``

    The lookbehind/lookahead are "word-ish" boundaries that specifically
    permit punctuation (``c++``, ``c#``) and spaces around the term, while
    rejecting the classic false positives where ``"go"`` matches inside
    ``"algorithm"``. Terms are ``re.escape``-ed so a term like ``"c++"``
    becomes a literal match rather than a regex operator.

    Uncompileable tags are logged and skipped — one bad tag must not disable
    tag extraction for the entire run.
    """
    compiled: dict[str, Pattern[str]] = dict()
    if not keywords:
        return compiled

    for tag, terms in keywords.items():
        cleaned_terms = [
            re.escape(term.casefold().strip())
            for term in terms
            if isinstance(term, str) and term.strip()
        ]
        if not cleaned_terms:
            continue

        joined  = "|".join(cleaned_terms)
        pattern = rf"(?<![a-z0-9])(?:{joined})(?![a-z0-9])"
        try:
            compiled[tag] = re.compile(pattern, re.I)
        except re.error as exc:
            logger.warning("Failed to compile tag regex for %r (%s); skipping tag.", tag, exc)

    logger.debug("Compiled %d tag regex patterns.", len(compiled))
    return compiled


def extract_tags(text: str, compiled_patterns: Mapping[str, Pattern[str]]) -> list[str]:
    """Match precompiled tag patterns against combined job text.

    Returns the **sorted** list of tag names whose pattern matched. Sorting
    makes the output deterministic regardless of dict insertion order in
    ``compiled_patterns`` — important because tags end up in the content
    hash and in rendered artifacts.

    Any per-tag :class:`re.error` (rare, since we already compiled) is logged
    at ``DEBUG`` and the tag is simply skipped; other tags still match.
    """
    if not text or not compiled_patterns:
        return list()

    matched: list[str] = list()
    for tag, pattern in compiled_patterns.items():
        try:
            if pattern.search(text):
                matched.append(tag)
        except Exception as exc:
            logger.debug("Tag regex search failed for %r (%s).", tag, exc)
            continue

    return sorted(matched)


# ==============================================================================
# Safe Metadata Truncation & Serialization
# ==============================================================================
def _truncate_nested_value(value: Any) -> Any:
    """Bound oversized string or collection values while keeping valid JSON structure.

    Rules
    -----
    * **Strings** longer than :data:`MAX_META_STRING_VALUE` are cut and given
      a ``"...[truncated]"`` suffix so the reader can tell it was clipped.
    * **Dicts** are kept to their first 25 keys (insertion order); each value
      recurses through this same function.
    * **Lists/tuples** are kept to their first 25 elements; each element
      recurses.
    * **Everything else** is returned untouched so scalars (``int``, ``bool``,
      ``None``) and JSON-friendly objects survive.

    This function never raises — the return value is always JSON-serializable
    when passed through ``json.dumps(..., default=str)``.
    """
    if isinstance(value, str):
        return f"{value[:MAX_META_STRING_VALUE]}...[truncated]" if len(value) > MAX_META_STRING_VALUE else value
    if isinstance(value, dict):
        return {str(k): _truncate_nested_value(v) for k, v in list(value.items())[:25]}
    if isinstance(value, (list, tuple)):
        return [_truncate_nested_value(v) for v in value[:25]]
    return value


def json_safe_meta(raw_meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize metadata to JSON-safe types and bound payload size without corrupting JSON.

    Two-phase strategy
    ------------------
    1. **Fast path.** Serialize the entire dict; if the byte budget
       (:data:`MAX_RAW_META_CHARS`) is respected, re-parse and return the
       round-tripped structure. Round-tripping via ``json.dumps`` then
       ``json.loads`` guarantees the return value contains only types that
       can be re-serialized by any downstream consumer.
    2. **Structural truncation.** When over budget:
       * Copy priority keys first (``PRIORITY_META_KEYS`` — attribution,
         scores, fingerprints) so the *important* metadata always survives,
         even at the cost of the noisy payload.
       * Then greedily add remaining keys one by one, checking the running
         serialized size after each; the first key that pushes us over budget
         is removed and ``_metadata_truncated`` is set to flag the clipping.

    On any unexpected exception, returns ``{"_metadata_error": True}`` — a
    small, typed sentinel the renderer can recognize.

    Edge case
    ---------
    If the *priority keys alone* exceed ``MAX_RAW_META_CHARS`` after
    ``_truncate_nested_value`` (only possible with pathological inputs like
    25 x MAX_META_STRING_VALUE strings), the result may still be over budget.
    This is accepted: priority data is more valuable than the size cap.
    """
    if not raw_meta:
        return dict()

    try:
        base_dict  = dict(raw_meta)
        serialized = json.dumps(base_dict, ensure_ascii=False, default=str)
        if len(serialized) <= MAX_RAW_META_CHARS:
            loaded = json.loads(serialized)
            return loaded if isinstance(loaded, dict) else {"value": loaded}

        # ---- Phase 2: structural truncation ------------------------------
        bounded: dict[str, Any] = dict()

        # Priority pass: these keys are *never* dropped, only trimmed in-place.
        for priority_key in PRIORITY_META_KEYS:
            if priority_key in base_dict:
                bounded[priority_key] = _truncate_nested_value(base_dict[priority_key])

        # Greedy pass: add remaining keys one by one until we hit the budget.
        for key, val in base_dict.items():
            if key in bounded:
                continue
            bounded[str(key)] = _truncate_nested_value(val)
            candidate_json    = json.dumps(bounded, ensure_ascii=False, default=str)
            if len(candidate_json) > MAX_RAW_META_CHARS:
                # This key tipped us over — drop it and stop adding more.
                bounded.pop(str(key), None)
                bounded["_metadata_truncated"] = True
                break

        final_json = json.dumps(bounded, ensure_ascii=False, default=str)
        loaded     = json.loads(final_json)
        return loaded if isinstance(loaded, dict) else {"_metadata_truncated": True}
    except Exception as exc:
        logger.warning("Metadata JSON normalization failed (%s); returning minimal fallback.", exc)
        return {"_metadata_error": True}


# ==============================================================================
# Domain Attribute Classifiers (match / case)
# ==============================================================================
def extract_seniority(title: str, text: str) -> str | None:
    """Infer seniority from the title first, then from a narrow opening description window.

    Why two passes
    --------------
    The **title** is the highest-precision signal: ``"Senior Engineer"`` is
    almost always accurate. Description text is noisier because it mentions
    adjacent roles (``"reports to a Staff engineer"``), so we only look at the
    first :data:`SENIORITY_OPENING_PATTERNS`-tuned window of ``text`` (1,500
    chars) — enough to capture the "About the role" paragraph but not deep
    into unrelated sections.

    The first pattern that matches wins; ``SENIORITY_TITLE_PATTERNS`` and
    ``SENIORITY_OPENING_PATTERNS`` are ordered by precedence by the caller.

    Returns
    -------
    str | None
        The canonical seniority level, or ``None`` if no pattern matched.
    """
    for level, pattern in SENIORITY_TITLE_PATTERNS:
        if pattern.search(title):
            return level

    opening = text[:1_500]
    for level, pattern in SENIORITY_OPENING_PATTERNS:
        if pattern.search(opening):
            return level

    return None


def extract_employment_type(text: str) -> str | None:
    """Extract and canonicalize employment arrangement from job text.

    Algorithm
    ---------
    * Case-fold the text once.
    * Iterate ``EMPLOYMENT_TYPE_TERMS`` **in precedence order** (defined in
      ``digconstants``) and take the first *substring* hit.

    **FIX (2026-12-12):** the previous implementation used ``case _: return None``
    which aborted the whole scan whenever an unrecognized term (e.g.
    ``"permanent"``, ``"seasonal"``) matched in the text — silently returning
    ``None`` even when a recognized term like ``"full-time"`` was also present
    later in the list. ``case _: continue`` now skips the unrecognized term and
    keeps scanning, which is the intended "first recognizable signal wins"
    semantics.

    Substring matching trade-off
    ----------------------------
    ``"contract" in "contractor"`` is ``True``, so a mention of "contractor"
    will tag the role as ``"contract"``. This is an accepted false-positive:
    employment-type keywords are usually prominent in the listing and the
    consequences (a slightly wrong category label) are far less costly than
    missing a real signal.

    Returns
    -------
    str | None
        One of ``{"full_time", "part_time", "contract", "temporary",
        "internship", "freelance"}`` or ``None``.
    """
    folded = text.casefold()
    for term in EMPLOYMENT_TYPE_TERMS:
        if term in folded:
            match term:
                case "full-time" | "full time":
                    return "full_time"
                case "part-time" | "part time":
                    return "part_time"
                case "contract" | "temporary" | "internship" | "freelance":
                    return term
                case _:
                    # Unrecognized-but-matched term: keep scanning rather than
                    # aborting, so a later recognized term can still win.
                    continue
    return None


def classify_remote_type(raw: Any, text: str) -> str:
    """Classify work arrangement using structured metadata first, then text heuristics.

    Priority ladder (first hit wins)
    --------------------------------
    1. ``raw_meta["remote_type"]`` — declared by the source. Normalized by
       lowercasing and collapsing ``-``/space to ``_`` before matching, so
       ``"Remote-First"``, ``"remote_first"``, and ``"Remote First"`` all
       classify identically.
    2. ``raw_meta["provider_remote_flag"]`` — boolean tri-state. ``True`` →
       fully remote, ``False`` → onsite, anything else falls through.
    3. ``HYBRID_TERMS_RE`` — text mentions "hybrid", "partially remote", etc.
       Checked *before* onsite because "hybrid onsite" should classify as
       hybrid.
    4. ``ONSITE_TERMS_RE`` — text explicitly says onsite/in-office.
    5. ``ooccupy_source.remote_scope`` from the source's declared scope, or
       a generic ``REMOTE_TERMS_RE`` text hit → fully remote.

    The fall-through is ``"unknown"``, not ``"onsite"`` — under-classifying
    is worse than over-classifying because the user might filter by remote
    and miss an ambiguous posting.

    Returns
    -------
    str
        One of ``{"fully_remote", "hybrid", "onsite", "unknown"}``.
    """
    raw_meta = getattr(raw, "raw_meta", None)
    metadata = raw_meta if isinstance(raw_meta, dict) else dict()

    # --- Layer 1: source-declared remote_type ------------------------------
    declared = metadata.get("remote_type")
    if isinstance(declared, str) and declared.strip():
        normalized = declared.strip().casefold().replace("-", "_").replace(" ", "_")
        match normalized:
            case "fully_remote" | "remote" | "remote_first":
                return "fully_remote"
            case "hybrid":
                return "hybrid"
            case "onsite" | "on_site" | "office":
                return "onsite"
            case _:
                # Unrecognized declared value: fall through to lower layers
                # rather than guessing.
                pass

    # --- Layer 2: provider boolean flag -------------------------------------
    match metadata.get("provider_remote_flag"):
        case True:
            return "fully_remote"
        case False:
            return "onsite"
        case _:
            pass

    # --- Layer 3 & 4: textual mentions -------------------------------------
    if HYBRID_TERMS_RE.search(text):
        return "hybrid"
    if ONSITE_TERMS_RE.search(text):
        return "onsite"

    # --- Layer 5: source scope / generic remote keywords -------------------
    source_metadata = metadata.get("ooccupy_source")
    source_scope    = source_metadata.get("remote_scope") if isinstance(source_metadata, dict) else None
    if source_scope in REMOTE_SOURCE_SCOPES or REMOTE_TERMS_RE.search(text):
        return "fully_remote"

    return "unknown"


def resolve_job_location(raw_location: str | None, is_remote: bool) -> str:
    """Normalize display location while preserving country/city qualifiers for remote roles.

    The ``(is_remote, has_raw, mentions_remote)`` matrix is rendered as a
    ``match`` statement for clarity — the goal is a single human-readable
    string for the digest, not a structured address.

    +--------------+-----------+-------------------+---------------------------+
    | is_remote    | has_raw   | "remote" in raw?  | output                    |
    +==============+===========+===================+===========================+
    | True         | False     | –                 | ``"Remote"``              |
    | True         | True      | True              | raw (already says remote) |
    | True         | True      | False             | ``"Remote (<raw>)"``      |
    | False        | True      | –                 | raw                       |
    | – (fallback) | –         | –                 | ``"Unspecified"``         |
    +--------------+-----------+-------------------+---------------------------+

    The middle-remote case wraps the raw string in parentheses so the UI
    can still show "Remote (Berlin)" or "Remote (US timezones)" rather than
    throwing away the location qualifier.
    """
    cleaned = (raw_location or "").strip()
    match (is_remote, bool(cleaned), "remote" in cleaned.casefold()):
        case (True, False, _):
            return "Remote"
        case (True, True, True):
            return cleaned
        case (True, True, False):
            return f"Remote ({cleaned})"
        case (False, True, _):
            return cleaned
        case _:
            return "Unspecified"


def compute_content_hash(company_norm: str, title_norm: str, description: str) -> str:
    """Fingerprint a role within its employer to avoid cross-company false positives.

    The company name is part of the hash input on purpose: two different
    companies posting the *same* boilerplate description (e.g. the same
    staffing-agency template) must **not** collide, because they are different
    opportunities for the user.

    Whitespace is normalized (``" ".join(...split())``) before hashing so
    trivial reflow differences in the description text don't change the hash.
    This is what lets :func:`digester.filter_applied_jobs` reliably recognize
    re-posted listings.

    Returns
    -------
    str
        Hex-encoded SHA-256 digest.
    """
    normalized = " ".join(f"{company_norm}\n{title_norm}\n{description}".casefold().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def detect_visa_sponsorship(text: str) -> bool:
    """Return True only when a positive sponsorship signal exists without explicit negation.

    Both patterns must be evaluated — a job that says *"We offer visa
    sponsorship"* but also *"sponsorship is not available for this role"*
    must yield ``False``. The negative check therefore takes priority over
    the positive one, regardless of textual position.

    This is intentionally conservative: a missing positive mention → ``False``
    (user filters assume explicit confirmation).
    """
    positive = VISA_POSITIVE_RE.search(text)
    negative = VISA_NEGATIVE_RE.search(text)
    return bool(positive and not negative)

if __name__ == '__main__':
    pass