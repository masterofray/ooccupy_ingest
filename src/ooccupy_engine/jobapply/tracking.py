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


"""Persist applied / skipped job IDs across planning runs.

Without this, every run of ``jobapply plan`` would re-prepare the same
postings the user already applied to, and the packet count would grow
unboundedly. The tracker is a tiny JSON file::

    {
      "applied": ["job-id-1", "job-id-2"],
      "skipped": ["job-id-3"],
      "updated_at": "2026-12-12T08:30:00+00:00"
    }

The file is intentionally simple enough to edit by hand.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from ..configs import logger


class ApplicationTracker:
    """Load, mutate, and save the applied / skipped history file.

    Usage
    -----
    ::

        tracker = ApplicationTracker(config.tracking_file)
        plan = plan_applications(digest, config, exclude_ids=tracker.known_ids())
        write_plan(plan, config.output_dir)
        # After the user actually applies:
        tracker.mark_applied(packet.job_id)
        tracker.save()

    All mutators are in-memory only — call :meth:`save` to persist. This
    lets a batch of updates succeed or fail atomically from the caller's
    point of view.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._applied: set[str] = set()
        self._skipped: set[str] = set()
        self._dirty: bool = False
        self._load()

    # -- Read API --------------------------------------------------------
    def applied_ids(self) -> set[str]:
        """Return a *copy* of the applied-ID set."""
        return set(self._applied)

    def skipped_ids(self) -> set[str]:
        """Return a *copy* of the skipped-ID set."""
        return set(self._skipped)

    def known_ids(self) -> set[str]:
        """Union of applied and skipped IDs — the set the planner excludes."""
        return set(self._applied) | set(self._skipped)

    # -- Mutate API ------------------------------------------------------
    def mark_applied(self, job_id: str) -> None:
        """Record ``job_id`` as applied. Idempotent."""
        if not job_id:
            return
        if job_id not in self._applied:
            self._applied.add(job_id)
            self._dirty = True

    def mark_skipped(self, job_id: str) -> None:
        """Record ``job_id`` as skipped. Idempotent."""
        if not job_id:
            return
        if job_id not in self._skipped:
            self._skipped.add(job_id)
            self._dirty = True

    def unmark(self, job_id: str) -> None:
        """Forget any prior status for ``job_id`` (applied or skipped)."""
        if job_id in self._applied:
            self._applied.discard(job_id)
            self._dirty = True
        if job_id in self._skipped:
            self._skipped.discard(job_id)
            self._dirty = True

    # -- Persistence -----------------------------------------------------
    def save(self) -> None:
        """Write the tracker to disk if anything changed since load.

        Safe to call after every mutator — a no-op when nothing changed.
        Failures are logged but never raised, matching this package's
        fail-soft philosophy for auxiliary artifacts.
        """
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

    # -- Internals -------------------------------------------------------
    def _load(self) -> None:
        """Populate ``_applied`` / ``_skipped`` from an existing file, if any."""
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