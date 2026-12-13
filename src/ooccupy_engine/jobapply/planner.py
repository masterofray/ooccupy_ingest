"""Turn a digest payload into an :class:`ApplicationPlan`, then optionally
attach cover letters.

Two clearly separated stages:

1. :func:`plan_applications` — pure, deterministic, no network, no DB.
2. :func:`enrich_with_cover_letters` — async, network + DB, fails soft.

The CLI calls stage 1, then stage 2, then :func:`writer.write_plan`.
"""
from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from ..configs import logger
from .config import ApplicationConfig
from .coverletter import (
    AllProvidersFailedError,
    CoverLetterGenerator,
    build_user_prompt,
)
from .database import Database
from .matching import is_blocked_domain, match_target_title, safe_https_url
from .models import ApplicationPacket, ApplicationPlan


# Exclusion tags — stable strings used by tests and the CLI summary.
EXCLUSION_INVALID_URL    = "invalid_url"
EXCLUSION_BLOCKED_DOMAIN = "blocked_domain"
EXCLUSION_ALREADY_KNOWN  = "already_known"
EXCLUSION_LOW_SCORE      = "low_score"
EXCLUSION_NO_TITLE_MATCH = "no_title_match"
EXCLUSION_DUPLICATE      = "duplicate"
EXCLUSION_LIMIT_REACHED  = "limit_reached"

#: How many cover letters to generate concurrently. Small enough to stay
#: polite to rate-limited APIs, large enough to keep CI runs short.
COVER_LETTER_CONCURRENCY = 3


def _coerce_snapshot(item: Mapping[str, Any]) -> Mapping[str, Any]:
    """Extract a ``job_snapshot`` mapping from a digest item, if present."""
    snapshot = item.get("job_snapshot")
    if isinstance(snapshot, str):
        try:
            snapshot = json.loads(snapshot)
        except json.JSONDecodeError:
            snapshot = None
    return snapshot if isinstance(snapshot, Mapping) else item


def _string_field(job: Mapping[str, Any], item: Mapping[str, Any], *keys: str) -> str:
    """Return the first non-empty string value for ``keys`` from ``job`` or ``item``."""
    for source in (job, item):
        for key in keys:
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _assess(item: Mapping[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(strengths, gaps)`` from the digest item, if present."""
    def _as_tuple(value: Any) -> tuple[str, ...]:
        if isinstance(value, (list, tuple)):
            return tuple(
                str(v).strip()
                for v in value
                if isinstance(v, (str, int, float)) and str(v).strip()
            )
        return tuple()

    nested = item.get("assessment")
    if isinstance(nested, Mapping):
        return _as_tuple(nested.get("strengths")), _as_tuple(nested.get("gaps"))
    return _as_tuple(item.get("strengths")), _as_tuple(item.get("gaps"))


def _score(item: Mapping[str, Any]) -> int:
    """Coerce the digest score to an int in ``[0, 100]``, defaulting to 0."""
    try:
        raw = int(item.get("score", 0))
    except (TypeError, ValueError):
        return 0
    return max(0, min(100, raw))


def _extract_description(item: Mapping[str, Any], job: Mapping[str, Any]) -> str:
    """Pull the longest plausible job description from the digest item."""
    for source in (job, item):
        for key in ("description", "job_description", "content", "summary"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def plan_applications(
    digest: Mapping[str, Any],
    config: ApplicationConfig,
    *,
    exclude_ids: set[str] | None = None,
) -> ApplicationPlan:
    """Build an :class:`ApplicationPlan` — pure, no network, no DB."""
    known: set[str] = set(exclude_ids or ())
    exclusions: Counter[str] = Counter()
    packets: list[ApplicationPacket] = []
    seen_identities: set[str] = set()

    raw_items = digest.get("items", []) if isinstance(digest, Mapping) else []
    if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes)):
        raw_items = []

    for item in raw_items:
        if not isinstance(item, Mapping):
            exclusions[EXCLUSION_INVALID_URL] += 1
            continue

        job = _coerce_snapshot(item)

        job_url = safe_https_url(_string_field(job, item, "url"))
        application_url = safe_https_url(
            _string_field(job, item, "apply_url") or job_url
        )
        if not job_url or not application_url:
            exclusions[EXCLUSION_INVALID_URL] += 1
            continue

        source = _string_field(job, item, "source") or "unknown"
        if is_blocked_domain(source, job_url, application_url):
            exclusions[EXCLUSION_BLOCKED_DOMAIN] += 1
            continue

        job_id = _string_field(item, job, "job_id", "id")
        identity = job_id or job_url
        if identity in known or job_url in known:
            exclusions[EXCLUSION_ALREADY_KNOWN] += 1
            continue

        score = _score(item)
        if score < config.minimum_score:
            exclusions[EXCLUSION_LOW_SCORE] += 1
            continue

        title = _string_field(job, item, "title") or "Untitled role"
        match = match_target_title(title, config.target_titles)
        if config.target_titles and match is None:
            exclusions[EXCLUSION_NO_TITLE_MATCH] += 1
            continue
        matched_target, reason = (
            match if match is not None else ("", "no_targets_configured")
        )

        if identity in seen_identities:
            exclusions[EXCLUSION_DUPLICATE] += 1
            continue
        seen_identities.add(identity)

        strengths, gaps = _assess(item)
        packets.append(ApplicationPacket(
            job_id=job_id,
            title=title,
            company=_string_field(job, item, "company") or "Unknown company",
            score=score,
            source=source,
            job_url=job_url,
            application_url=application_url,
            resume_url=config.resume_url,
            matched_target=matched_target,
            match_reason=reason,
            strengths=strengths,
            gaps=gaps,
        ))

    packets.sort(key=lambda p: (-p.score, p.title.casefold()))
    if len(packets) > config.limit:
        exclusions[EXCLUSION_LIMIT_REACHED] += len(packets) - config.limit
        packets = packets[: config.limit]

    digest_id = None
    nested = digest.get("digest") if isinstance(digest, Mapping) else None
    if isinstance(nested, Mapping):
        raw_id = nested.get("digest_id")
        if isinstance(raw_id, str) and raw_id.strip():
            digest_id = raw_id.strip()

    plan = ApplicationPlan(
        generated_at=datetime.now(UTC).isoformat(),
        digest_id=digest_id,
        packets=tuple(packets),
        exclusions=dict(exclusions),
        total_reviewed=len(raw_items),
    )
    logger.info("Planned applications: %s", plan.summary)
    return plan


async def _generate_one(
    packet: ApplicationPacket,
    *,
    generator: CoverLetterGenerator,
    cv_text: str,
    description: str,
    database: Database | None,
) -> ApplicationPacket:
    """Generate a cover letter for one packet, with all failovers applied.

    Order of operations:
        1. Skip if the packet already has a cover letter (e.g. from a
           previous pass).
        2. If a DB is available, ask it first — avoids burning tokens on
           re-runs.
        3. Otherwise, call the generator.
        4. Persist the new cover letter to the DB, but only *after* a
           successful generation (so transient failures leave no junk
           rows).
    """
    if packet.cover_letter:
        return packet

    if database is not None:
        existing = await database.get_cover_letter(packet.job_url)
        if existing:
            logger.info("Reusing stored cover letter for %r", packet.job_url)
            return replace(
                packet,
                cover_letter=existing,
                cover_letter_provider="(cached)",
                cover_letter_model="(cached)",
            )

    prompt = build_user_prompt(
        cv_text=cv_text,
        job_title=packet.title,
        company=packet.company,
        description=description or "(no description available)",
        strengths=packet.strengths,
        gaps=packet.gaps,
    )

    try:
        result = await generator.generate(prompt)
    except AllProvidersFailedError as exc:
        logger.warning("Cover letter generation failed for %r: %s", packet.job_url, exc)
        return replace(packet, cover_letter_error=str(exc))

    if database is not None:
        await database.save_cover_letter(
            job_id=packet.job_id,
            job_url=packet.job_url,
            job_title=packet.title,
            company=packet.company,
            content=result.content,
            provider=result.provider,
            model=result.model,
        )

    return replace(
        packet,
        cover_letter=result.content,
        cover_letter_provider=result.provider,
        cover_letter_model=result.model,
    )


async def enrich_with_cover_letters(
    plan: ApplicationPlan,
    config: ApplicationConfig,
    *,
    generator: CoverLetterGenerator,
    database: Database | None,
    digest: Mapping[str, Any],
    concurrency: int = COVER_LETTER_CONCURRENCY,
) -> ApplicationPlan:
    """Attach cover letters to every packet in ``plan``.

    Runs at most ``concurrency`` LLM calls in parallel. Partial failure is
    fine — each packet ends up either with a letter or with a
    ``cover_letter_error`` describing why not.
    """
    if not plan.packets:
        return plan

    # Cache descriptions by job URL so we don't re-walk the digest per packet.
    descriptions: dict[str, str] = {}
    raw_items = digest.get("items", []) if isinstance(digest, Mapping) else []
    if isinstance(raw_items, Sequence) and not isinstance(raw_items, (str, bytes)):
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            job = _coerce_snapshot(item)
            url = _string_field(job, item, "url")
            if url:
                descriptions[url] = _extract_description(item, job)

    semaphore = asyncio.Semaphore(max(1, min(concurrency, 10)))

    async def _wrap(packet: ApplicationPacket) -> ApplicationPacket:
        async with semaphore:
            return await _generate_one(
                packet,
                generator=generator,
                cv_text=config.profile_cv_text,
                description=descriptions.get(packet.job_url, ""),
                database=database,
            )

    enriched = await asyncio.gather(*(_wrap(p) for p in plan.packets))
    return replace(plan, packets=tuple(enriched))