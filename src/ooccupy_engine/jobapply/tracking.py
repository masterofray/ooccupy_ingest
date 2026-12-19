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

"""Persist applied / skipped job IDs across planning runs."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..configs import logger


class ApplicationTracker:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._applied: set[str] = set()
        self._skipped: set[str] = set()
        self._dirty: bool = False
        self._load()

    def applied_ids(self) -> set[str]:
        return set(self._applied)

    def skipped_ids(self) -> set[str]:
        return set(self._skipped)

    def known_ids(self) -> set[str]:
        return set(self._applied) | set(self._skipped)

    def mark_applied(self, job_id: str) -> None:
        if not job_id:
            return
        if job_id not in self._applied:
            self._applied.add(job_id)
            self._dirty = True

    def mark_skipped(self, job_id: str) -> None:
        if not job_id:
            return
        if job_id not in self._skipped:
            self._skipped.add(job_id)
            self._dirty = True

    def unmark(self, job_id: str) -> None:
        if job_id in self._applied:
            self._applied.discard(job_id)
            self._dirty = True
        if job_id in self._skipped:
            self._skipped.discard(job_id)
            self._dirty = True

    def save(self) -> None:
        if not self._dirty:
            return
        payload: dict[str, Any] = {
            "applied": sorted(self._applied),
            "skipped": sorted(self._skipped),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            self._dirty = False
            logger.debug(
                "Saved application tracker to %s (%d applied, %d skipped).",
                self._path, len(self._applied), len(self._skipped),
            )
        except Exception as exc:
            logger.warning("Could not save application tracker to %s: %s", self._path, exc)

    def _load(self) -> None:
        if not self._path.is_file():
            return
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Could not read application tracker %s: %s", self._path, exc)
            return
        if not isinstance(payload, dict):
            return
        applied = payload.get("applied")
        if isinstance(applied, list):
            self._applied = {str(x) for x in applied if isinstance(x, str)}
        skipped = payload.get("skipped")
        if isinstance(skipped, list):
            self._skipped = {str(x) for x in skipped if isinstance(x, str)}
