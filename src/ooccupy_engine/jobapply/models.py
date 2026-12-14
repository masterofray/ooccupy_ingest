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


"""Frozen dataclasses describing individual packets and whole plans."""
from typing      import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ApplicationPacket:
    """A single job prepared for manual review.

    Same shape as before, plus four new fields for the cover letter:

    * ``cover_letter`` — the generated text (empty when not generated).
    * ``cover_letter_provider`` — ``"openrouter"`` / ``"gemini"`` / ``""``.
    * ``cover_letter_model`` — the exact model name, or ``""``.
    * ``cover_letter_error`` — human-readable reason when generation failed.

    Because the dataclass is frozen, cover letters are attached after the
    fact via :func:`dataclasses.replace` in
    :func:`planner.enrich_with_cover_letters`.
    """

    job_id: str
    title: str
    company: str
    score: int
    source: str
    job_url: str
    application_url: str
    resume_url: str
    matched_target: str
    match_reason: str
    strengths: tuple[str, ...]
    gaps: tuple[str, ...]
    cover_letter: str = ""
    cover_letter_provider: str = ""
    cover_letter_model: str = ""
    cover_letter_error: str = ""

    def to_row(self) -> dict[str, str | int]:
        """Flat, CSV-friendly representation of this packet."""
        return {
            "job_id": self.job_id,
            "title": self.title,
            "company": self.company,
            "score": self.score,
            "source": self.source,
            "matched_target": self.matched_target,
            "match_reason": self.match_reason,
            "job_url": self.job_url,
            "application_url": self.application_url,
            "resume_url": self.resume_url,
            "strengths": "; ".join(self.strengths),
            "gaps": "; ".join(self.gaps),
            "cover_letter_provider": self.cover_letter_provider,
            "cover_letter_model": self.cover_letter_model,
            "cover_letter_error": self.cover_letter_error,
        }


@dataclass(frozen=True, slots=True)
class ApplicationPlan:
    """The complete output of one planning pass."""
    generated_at: str
    digest_id: str | None
    packets: tuple[ApplicationPacket, ...]
    exclusions: Mapping[str, int]
    total_reviewed: int

    @property
    def summary(self) -> str:
        """One-line summary for logs and CLI output."""
        prepared = len(self.packets)
        if self.total_reviewed == 0:
            return "No digest items were available to review."
        excluded = sum(self.exclusions.values())
        return (
            f"Prepared {prepared} application packet(s) from "
            f"{self.total_reviewed} digest item(s); "
            f"excluded {excluded} ({_format_exclusions(self.exclusions)})."
        )


def _format_exclusions(exclusions: Mapping[str, int]) -> str:
    """Render the exclusions mapping as ``key=count, key=count``."""
    if not exclusions:
        return "no exclusions"
    return ", ".join(f"{key}={count}" for key, count in sorted(exclusions.items()))