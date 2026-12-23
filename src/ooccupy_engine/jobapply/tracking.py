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
import os
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ..configs import logger


class ApplicationTracker:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._applied: set[str] = set()
        self._skipped: set[str] = set()
        self._attempts: dict[str, dict[str, Any]] = {}
        self._extra: dict[str, Any] = {}
        self._dirty: bool = False
        self._load()

    def applied_ids(self) -> set[str]:
        return set(self._applied)

    def skipped_ids(self) -> set[str]:
        return set(self._skipped)

    def known_ids(self) -> set[str]:
        return set(self._applied) | set(self._skipped)

    def attempts(self) -> dict[str, dict[str, Any]]:
        """Return a defensive copy of application attempt records."""
        return {key: dict(value) for key, value in self._attempts.items()}

    def has_attempt(self, job_id: str = "", job_url: str = "") -> bool:
        """Return true for any prior intent/outcome, preventing duplicate applies."""
        for key, item in self._attempts.items():
            if key in {job_id, job_url} or str(item.get("job_id") or "") == job_id:
                return True
            if job_url and str(item.get("job_url") or "") == job_url:
                return True
        return bool(job_id and job_id in self.known_ids())

    def record_attempt(
        self,
        *,
        job_id: str,
        job_url: str,
        status: str,
        reason: str = "",
        ats: str = "",
        confidence: float | None = None,
        created_at: str | None = None,
    ) -> None:
        """Persist an application intent/outcome under a stable identity key."""
        import hashlib

        identity = job_id.strip() or hashlib.sha256(job_url.encode("utf-8")).hexdigest()
        if not identity:
            raise ValueError("An application attempt requires a job_id or job_url.")
        previous = self._attempts.get(identity, {})
        record = {
            **previous,
            "job_id": job_id,
            "job_url": job_url,
            "status": status,
            "reason": reason,
            "ats": ats,
            "confidence": confidence,
            "created_at": created_at or previous.get("created_at") or datetime.now(UTC).isoformat(),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        self._attempts[identity] = record
        self._dirty = True

    def attempts_today(self, *, today: date | None = None) -> int:
        """Count attempts created on the current UTC date (intents count)."""
        current = today or datetime.now(UTC).date()
        count = 0
        for item in self._attempts.values():
            raw = str(item.get("created_at") or "")
            try:
                created = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            if created.astimezone(UTC).date() == current and str(item.get("status") or "") in {
                "SUBMISSION_INTENT", "SUBMITTED_CONFIRMED", "SUBMITTED_UNCONFIRMED"
            }:
                count += 1
        return count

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

    def save(self) -> bool:
        if not self._dirty:
            return self._path.is_file() or not self._attempts
        payload: dict[str, Any] = {
            **self._extra,
            "applied": sorted(self._applied),
            "skipped": sorted(self._skipped),
            "attempts": self._attempts,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix=f".{self._path.name}.", suffix=".tmp", dir=str(self._path.parent)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, indent=2, ensure_ascii=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self._path)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
            self._dirty = False
            logger.debug(
                "Saved application tracker to %s (%d applied, %d skipped).",
                self._path, len(self._applied), len(self._skipped),
            )
            return True
        except Exception as exc:
            logger.warning("Could not save application tracker to %s: %s", self._path, exc)
            return False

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
        self._extra = {
            key: value for key, value in payload.items()
            if key not in {"applied", "skipped", "attempts", "updated_at"}
        }
        attempts = payload.get("attempts")
        if isinstance(attempts, dict):
            self._attempts = {
                str(key): dict(value)
                for key, value in attempts.items()
                if isinstance(value, dict)
            }
        applied = payload.get("applied")
        if isinstance(applied, list):
            self._applied = {str(x) for x in applied if isinstance(x, str)}
        skipped = payload.get("skipped")
        if isinstance(skipped, list):
            self._skipped = {str(x) for x in skipped if isinstance(x, str)}
