"""Deterministic, editable search-query planning from the candidate profile."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .matching import CandidateProfile


@dataclass(slots=True, frozen=True)
class SearchQuery:
    query: str
    rationale: str
    priority: int


def build_search_plan(
    profile: CandidateProfile,
    *,
    locations: Iterable[str] = (),
    max_queries: int = 10,
) -> list[SearchQuery]:
    if max_queries < 1:
        raise ValueError("max_queries must be at least 1")
    queries: list[SearchQuery] = list()
    seen: set[str] = set()

    def add(query: str, rationale: str, priority: int) -> None:
        clean = " ".join(query.split())
        key = clean.casefold()
        if clean and key not in seen and len(queries) < max_queries:
            seen.add(key)
            queries.append(SearchQuery(clean, rationale, priority))

    anchor = profile.anchor_skill.strip()
    preferences = profile.preferences or dict()
    for existing in profile.search_terms:
        add(existing, "candidate-provided discovery term", 110)
    for title in profile.target_titles[:10]:
        if anchor:
            add(f'"{title}" "{anchor}" remote', "target title + anchor skill + remote", 100)
        else:
            add(f'"{title}" remote', "target title + remote", 90)
    for existing in preferences.get("search_terms", list()) if isinstance(preferences.get("search_terms"), list) else list():
        if isinstance(existing, str):
            add(existing, "candidate-provided preference search term", 80)
    for skill in profile.primary_skills[:4]:
        if anchor and skill.casefold() != anchor.casefold():
            add(f'"{anchor}" "{skill}"', "anchor skill + primary skill", 70)
    for location in locations:
        if anchor:
            add(f'"{anchor}" {location} remote', "location-specific remote search", 85)
    if not queries and anchor:
        add(f'"{anchor}" remote', "anchor skill fallback", 60)
    return sorted(queries, key=lambda item: item.priority, reverse=True)
