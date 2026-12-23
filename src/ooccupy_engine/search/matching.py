"""Explainable profile-to-role scoring for local digests and assistant previews."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..core import JobRecord


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#.]+", " ", value.casefold())).strip()


def _has(text: str, term: str) -> bool:
    normalized_term = _norm(term)
    if not normalized_term:
        return False
    expression = r"\s+".join(re.escape(part) for part in normalized_term.split())
    return re.search(rf"(?<![a-z0-9]){expression}(?![a-z0-9])", text.casefold()) is not None


@dataclass(slots=True, frozen=True)
class CandidateProfile:
    """Candidate inputs must come from their resume or explicit, verified entries."""

    anchor_skill: str = ""
    target_titles: tuple[str, ...] = ()
    search_terms: tuple[str, ...] = ()
    primary_skills: tuple[str, ...] = ()
    secondary_skills: tuple[str, ...] = ()
    years_experience: int | None = None
    seniority: str = ""
    location: str = ""
    country: str = ""
    preferences: dict[str, Any] | None = None
    salary_expectation: dict[str, Any] | None = None

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> CandidateProfile:
        def string_tuple(key: str) -> tuple[str, ...]:
            value = raw.get(key, list())
            if not isinstance(value, list):
                return ()
            return tuple(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))

        years = raw.get("years_experience")
        years_value = int(years) if isinstance(years, (int, float)) and years >= 0 else None
        return cls(
            anchor_skill=str(raw.get("anchor_skill") or "").strip(),
            target_titles=string_tuple("target_titles"),
            search_terms=string_tuple("search_terms"),
            primary_skills=string_tuple("primary_skills"),
            secondary_skills=string_tuple("secondary_skills"),
            years_experience=years_value,
            seniority=str(raw.get("seniority") or "").strip(),
            location=str(raw.get("location") or "").strip(),
            country=str(raw.get("country") or "").strip(),
            preferences=raw.get("preferences") if isinstance(raw.get("preferences"), dict) else dict(),
            salary_expectation=raw.get("salary_expectation") if isinstance(raw.get("salary_expectation"), dict) else dict(),
        )


def candidate_search_terms(profile: CandidateProfile, *, limit: int = 4) -> tuple[str, ...]:
    """Return a small, profile-derived query set spanning the candidate's role tracks.

    Search terms are explicit candidate preferences, not model-generated text. The
    selection favors one query per role family so a long Data Scientist list does
    not crowd out ML engineering, AI/LLM, and data engineering searches.
    """
    if limit < 1:
        return ()

    raw_terms = (*profile.search_terms, *profile.target_titles)
    unique: list[str] = []
    seen: set[str] = set()
    for raw in raw_terms:
        term = " ".join(str(raw).split())
        key = _norm(term)
        if term and key and key not in seen:
            seen.add(key)
            unique.append(term)

    families = (
        ("data_science", ("data scientist", "data science")),
        ("machine_learning", ("machine learning", "ml engineer", "mlops")),
        ("ai_llm", ("ai engineer", "agentic", "llm", "generative ai", "genai", "applied scientist")),
        ("data_engineering", ("data engineer", "analytics engineer")),
    )
    selected: list[str] = []
    selected_keys: set[str] = set()
    for _, needles in families:
        match = next((term for term in unique if any(needle in _norm(term) for needle in needles)), None)
        if match is not None:
            selected.append(match)
            selected_keys.add(_norm(match))
            if len(selected) >= limit:
                return tuple(selected)

    for term in unique:
        if _norm(term) not in selected_keys:
            selected.append(term)
            selected_keys.add(_norm(term))
            if len(selected) >= limit:
                break
    return tuple(selected)


@dataclass(slots=True, frozen=True)
class MatchResult:
    score: int
    breakdown: dict[str, int]
    strengths: tuple[str, ...]
    gaps: tuple[str, ...]
    blockers: tuple[str, ...]
    matched_skills: tuple[str, ...]
    missing_skills: tuple[str, ...]

    def to_payload(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "breakdown": self.breakdown,
            "strengths": list(self.strengths),
            "gaps": list(self.gaps),
            "blockers": list(self.blockers),
            "matched_skills": list(self.matched_skills),
            "missing_skills": list(self.missing_skills),
        }


def _skill_score(profile: CandidateProfile, haystack: str) -> tuple[int, list[str], list[str]]:
    weights: dict[str, tuple[str, int]] = dict()
    candidates = (
        (profile.anchor_skill, 3),
        *((skill, 2) for skill in profile.primary_skills),
        *((skill, 1) for skill in profile.secondary_skills),
    )
    for skill, weight in candidates:
        key = _norm(skill)
        if key and (key not in weights or weight > weights[key][1]):
            weights[key] = (skill, weight)
    weighted = list(weights.values())
    total_weight = sum(weight for _, weight in weighted)
    if not total_weight:
        return 50, list(), list()
    matched = [(skill, weight) for skill, weight in weighted if _has(haystack, skill)]
    matched_names = {skill for skill, _ in matched}
    earned = sum(weight for _, weight in matched)
    missing = [skill for skill, _ in weighted if skill not in matched_names]
    return round(100 * earned / total_weight), [skill for skill, _ in matched], missing


def _title_score(profile: CandidateProfile, title: str) -> int:
    if not profile.target_titles:
        return 65
    normalized = _norm(title)
    targets = [_norm(target) for target in profile.target_titles if _norm(target)]
    if any(target == normalized for target in targets):
        return 100
    if any(target in normalized or normalized in target for target in targets):
        return 85
    tokens = {token for token in normalized.split() if len(token) > 2}
    overlaps = [len(tokens & {token for token in target.split() if len(token) > 2}) / max(1, len(target.split())) for target in targets]
    return min(75, round(max(overlaps, default=0.0) * 100))


def _seniority_score(profile: CandidateProfile, job: JobRecord) -> int:
    levels = ("intern", "junior", "entry", "mid", "senior", "lead", "staff", "principal", "manager", "director")
    candidate_text = _norm(profile.seniority)
    role_text = _norm(job.seniority or job.title)
    candidate = next((index for index, level in enumerate(levels) if level in candidate_text), None)
    role = next((index for index, level in enumerate(levels) if level in role_text), None)
    if candidate is None or role is None:
        return 65
    distance = abs(candidate - role)
    return {0: 100, 1: 80, 2: 55}.get(distance, 25)


_COUNTRY_ALIASES = {
    "indonesia": "ID", "singapore": "SG", "malaysia": "MY", "philippines": "PH",
    "thailand": "TH", "vietnam": "VN", "japan": "JP", "south korea": "KR",
    "korea": "KR", "australia": "AU", "new zealand": "NZ", "united states": "US",
    "usa": "US", "us": "US", "united kingdom": "GB", "uk": "GB", "canada": "CA",
    "germany": "DE", "france": "FR", "netherlands": "NL", "india": "IN",
}


def _candidate_country_codes(profile: CandidateProfile) -> set[str]:
    preferences = profile.preferences or dict()
    values: list[str] = list()
    for key in ("country_code", "allowed_country_codes"):
        raw = preferences.get(key)
        if isinstance(raw, list):
            values.extend(str(item) for item in raw)
        elif isinstance(raw, str):
            values.append(raw)
    values.extend([profile.country, *[str(item) for item in preferences.get("allowed_countries", list()) if isinstance(item, str)]])
    result: set[str] = set()
    for value in values:
        folded = value.strip().casefold()
        if not folded:
            continue
        if re.fullmatch(r"[a-z]{2,3}", folded):
            result.add(folded.upper())
        for country, code in _COUNTRY_ALIASES.items():
            if country == folded or re.search(rf"\b{re.escape(country)}\b", folded):
                result.add(code)
    return result


def _structured_country_restriction(job: JobRecord) -> list[str]:
    meta = job.raw_meta if isinstance(job.raw_meta, dict) else dict()
    values = meta.get("candidate_country_codes") or list()
    if isinstance(values, str):
        values = [values]
    codes = {str(item).upper() for item in values if isinstance(item, str) and item.strip()}
    if not codes:
        locations = meta.get("candidate_locations") or list()
        if isinstance(locations, list):
            for item in locations:
                if isinstance(item, dict) and isinstance(item.get("alpha2"), str):
                    codes.add(item["alpha2"].upper())
    return sorted(codes)


def _explicit_geo_restriction(job: JobRecord) -> str | None:
    text = f"{job.location} {job.description[:8_000]}"
    patterns = (
        r"\b(?:us|u\.s\.|united states)(?:[- ]only| based only| residents only)\b",
        r"\b(?:uk|u\.k\.|united kingdom)(?:[- ]only| based only| residents only)\b",
        r"\b(?:canada|australia|india|europe)(?:[- ]only| based only| residents only)\b",
        r"\bmust be (?:located|based|resident) in ([a-z][a-z .-]{1,40})",
        r"\bonly (?:accepting|considering) candidates (?:who are )?(?:located|based) in ([a-z][a-z .-]{1,40})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).strip(" .,-") if match.lastindex else match.group(0)
    return None


def _location_score(profile: CandidateProfile, job: JobRecord) -> tuple[int, str | None]:
    preferences = profile.preferences or dict()
    meta = job.raw_meta if isinstance(job.raw_meta, dict) else dict()
    geo_restriction = _explicit_geo_restriction(job)
    candidate_geo = " ".join(value for value in (profile.country, profile.location) if value)
    if job.is_remote:
        policy = str(preferences.get("remote_policy", "anywhere")).casefold()
        remote_type = str(meta.get("remote_type") or "fully_remote").casefold()
        if policy == "onsite_only":
            return 10, "Candidate preference is onsite-only but the posting is remote"
        if policy == "remote_only" and remote_type in {"hybrid", "onsite", "on_site"}:
            return 10, f"Candidate requires fully remote work but the posting is marked {remote_type}"

        restricted_codes = _structured_country_restriction(job)
        if restricted_codes and not bool(meta.get("worldwide_eligibility")):
            accepted_codes = _candidate_country_codes(profile)
            if accepted_codes and accepted_codes.intersection(restricted_codes):
                return 100, None
            if accepted_codes:
                return 20, f"Remote job is restricted to {', '.join(restricted_codes)}; candidate allowlist is {', '.join(sorted(accepted_codes))}"
            return 45, f"Remote job has country restrictions ({', '.join(restricted_codes)}); candidate country code is not configured"

        if geo_restriction and not any(_has(geo_restriction, value) for value in (profile.country, profile.location, *[str(item) for item in preferences.get("allowed_countries", list()) if isinstance(item, str)])):
            return 20, f"Remote role has an explicit geographic restriction that cannot be verified for this profile: {geo_restriction}"
        allowed = [str(item) for item in preferences.get("allowed_countries", list()) if isinstance(item, str) and item.strip()]
        accepted = [value for value in (profile.country, profile.location, *allowed) if value]
        if policy == "country" and accepted:
            if any(value and (_has(job.location, value) or _has(job.description[:8_000], value)) for value in accepted):
                return 100, None
            if bool(meta.get("worldwide_eligibility")) or re.search(r"\b(worldwide|global|anywhere|work from anywhere)\b", job.description, re.I):
                return 95, None
            return 45, None
        if policy == "anywhere":
            return 100, None
        return 65, None

    if str(preferences.get("remote_policy", "anywhere")).casefold() == "remote_only":
        return 10, "Candidate preference is remote-only but this role is not remote"
    allowed_countries = preferences.get("allowed_countries", list())
    allowed = [str(item) for item in allowed_countries] if isinstance(allowed_countries, list) else list()
    if any(value and _has(job.location, value) for value in (profile.country, profile.location, *allowed)):
        return 100, None
    if bool(preferences.get("requires_visa_sponsorship")) and not job.visa_sponsorship:
        return 10, "International onsite role has no explicit visa sponsorship signal"
    if not candidate_geo:
        return 65, None
    return 35, "Role location differs from the candidate's stated location"


def _parse_timezone_offset(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    match = re.fullmatch(r"(?:UTC|GMT)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?", text, re.I)
    if match:
        sign = 1 if match.group(1) == "+" else -1
        minutes = int(match.group(3) or "0")
        if int(match.group(2)) > 14 or minutes >= 60:
            return None
        return sign * (int(match.group(2)) + minutes / 60)
    try:
        offset = datetime.now(ZoneInfo(text)).utcoffset()
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return offset.total_seconds() / 3600 if offset else 0.0


def _timezone_score(profile: CandidateProfile, job: JobRecord) -> tuple[int, str | None]:
    meta = job.raw_meta if isinstance(job.raw_meta, dict) else dict()
    restrictions = meta.get("timezone_restrictions") or list()
    if isinstance(restrictions, str):
        restrictions = [restrictions]
    if not isinstance(restrictions, list) or not restrictions or bool(meta.get("timezone_open")):
        return 100, None
    preferences = profile.preferences or dict()
    candidate_values: list[Any] = list()
    for key in ("timezone_utc_offsets", "timezone_utc_offset", "timezone", "time_zone"):
        value = preferences.get(key)
        if isinstance(value, list):
            candidate_values.extend(value)
        elif value is not None:
            candidate_values.append(value)
    candidate_offsets = {offset for value in candidate_values if (offset := _parse_timezone_offset(value)) is not None}
    if not candidate_offsets:
        return 65, "Job has explicit timezone restrictions; candidate timezone preference is not configured"
    job_offsets = {offset for value in restrictions if (offset := _parse_timezone_offset(value)) is not None}
    if not job_offsets:
        return 65, "Job timezone restrictions could not be normalized; verify the source value"
    if candidate_offsets.intersection(job_offsets):
        return 100, None
    message = f"Candidate timezone offset {', '.join(map(str, sorted(candidate_offsets)))} does not overlap job restrictions {', '.join(map(str, sorted(job_offsets)))}"
    if bool(preferences.get("strict_timezone")):
        return 0, message
    return 20, message

def _normalize_salary_period(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    period = re.sub(r"[^a-z]", "", value.casefold())
    aliases = {
        "hour": "hourly", "hourly": "hourly", "hr": "hourly",
        "day": "daily", "daily": "daily", "week": "weekly", "weekly": "weekly",
        "month": "monthly", "monthly": "monthly", "year": "annual", "yearly": "annual",
        "annual": "annual", "annually": "annual",
    }
    return aliases.get(period)


def _salary_score(profile: CandidateProfile, job: JobRecord) -> int:
    expectation = profile.salary_expectation or dict()
    minimum = expectation.get("minimum")
    expected_currency = str(expectation.get("currency") or "").upper()
    job_currency = (job.salary_currency or "").upper()
    if not isinstance(minimum, (int, float)) or job.salary_min is None:
        return 65
    if expected_currency and job_currency and expected_currency != job_currency:
        return 65
    meta = job.raw_meta if isinstance(job.raw_meta, dict) else dict()
    expected_period = _normalize_salary_period(expectation.get("period"))
    job_period = _normalize_salary_period(meta.get("salary_period"))
    if expected_period and job_period and expected_period != job_period:
        return 65
    if expected_period and not job_period:
        return 65
    return 100 if job.salary_min >= minimum else 35

def score_job(profile: CandidateProfile, job: JobRecord) -> MatchResult:
    """Score six weighted signals, retain explanations, and cap hard blockers below match."""
    combined = f"{job.title} {job.description} {' '.join(job.tags)}"
    skills, matched, missing = _skill_score(profile, combined)
    title = _title_score(profile, job.title)
    seniority = _seniority_score(profile, job)
    location, location_blocker = _location_score(profile, job)
    timezone, timezone_note = _timezone_score(profile, job)
    meta = job.raw_meta if isinstance(job.raw_meta, dict) else dict()
    remote_type = str(meta.get("remote_type") or ("fully_remote" if job.is_remote else "onsite")).casefold()
    remote = 100 if remote_type in {"fully_remote", "remote", "remote_first"} else 60 if remote_type == "hybrid" else 70
    salary = _salary_score(profile, job)
    preferences = profile.preferences or dict()
    allowed_types = preferences.get("allowed_employment_types", list())
    if not isinstance(allowed_types, list):
        allowed_types = list()
    employment_blocker = (
        "Employment type is outside the candidate's stated preferences"
        if allowed_types and job.employment_type
        and job.employment_type.casefold().replace("-", "_").replace(" ", "_")
        not in {str(item).casefold().replace("-", "_").replace(" ", "_") for item in allowed_types}
        else None
    )
    expected_currency = str((profile.salary_expectation or dict()).get("currency") or "").upper()
    salary_currency_mismatch = bool(
        (profile.salary_expectation or dict()).get("minimum") is not None
        and expected_currency and job.salary_currency and expected_currency != job.salary_currency.upper()
    )
    breakdown = {
        "skills": skills, "title": title, "seniority": seniority, "location": location,
        "timezone": timezone, "remote": remote, "salary": salary,
    }
    score = round(
        skills * 0.32 + title * 0.19 + seniority * 0.14 + location * 0.14
        + timezone * 0.06 + remote * 0.08 + salary * 0.07
    )
    strengths: list[str] = list()
    gaps: list[str] = list()
    blockers: list[str] = list()
    if matched:
        strengths.append(f"Skills overlap: {', '.join(matched[:8])}")
    if title >= 80:
        strengths.append("Role title aligns with a target title")
    if seniority >= 80:
        strengths.append("Seniority appears aligned")
    if job.is_remote:
        strengths.append(f"Role is marked {remote_type.replace('_', ' ')}")
    if missing:
        gaps.append(f"Not found in posting: {', '.join(missing[:8])}")
    if title < 50:
        gaps.append("Weak title alignment")
    if seniority < 50:
        gaps.append("Seniority may be materially different")
    if location_blocker:
        blockers.append(location_blocker)
        gaps.append(location_blocker)
    if employment_blocker:
        blockers.append(employment_blocker)
        gaps.append(employment_blocker)
    if timezone_note:
        gaps.append(timezone_note)
        if bool((profile.preferences or dict()).get("strict_timezone")) and timezone < 1:
            blockers.append(timezone_note)
    if salary_currency_mismatch:
        gaps.append(
            f"Salary currency differs from the candidate expectation ({job.salary_currency} vs {expected_currency}); no conversion was applied"
        )
    job_period = _normalize_salary_period((job.raw_meta if isinstance(job.raw_meta, dict) else dict()).get("salary_period"))
    expected_period = _normalize_salary_period((profile.salary_expectation or dict()).get("period"))
    if job_period and expected_period and job_period != expected_period:
        gaps.append(f"Salary period differs ({job_period} vs {expected_period}); values were not compared")
    elif expected_period and not job_period and job.salary_min is not None:
        gaps.append(f"Salary period is missing from the posting; values were not compared to {expected_period} expectation")
    if blockers:
        score = min(score, 49)
    return MatchResult(
        max(0, min(100, score)), breakdown, tuple(strengths), tuple(gaps),
        tuple(blockers), tuple(matched), tuple(missing),
    )
