#!/usr/bin/env python3
from __future__ import annotations

"""Per-run CAPTCHA summary generator (JSON artifact + GitHub Actions Step Summary)."""

import json
import os
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class CaptchaAttemptRecord:
    url: str
    detected: bool
    captcha_type: str = "none"
    solved: bool = False
    tier_used: str = ""
    solver: str = ""
    vendor: str = ""
    cached: bool = False
    error_code: str = "none"
    duration_ms: int = 0
    tiers_attempted: list[str] = field(default_factory=list)


@dataclass(slots=True)
class CaptchaRunSummary:
    records: list[CaptchaAttemptRecord] = field(default_factory=list)

    def add(self, record: CaptchaAttemptRecord) -> None:
        self.records.append(record)

    def stats(self) -> dict[str, Any]:
        total_detected = sum(1 for r in self.records if r.detected)
        total_solved = sum(1 for r in self.records if r.solved)
        total_cached = sum(1 for r in self.records if r.cached)
        by_tier = Counter(r.tier_used for r in self.records if r.tier_used)
        by_type = Counter(r.captcha_type for r in self.records if r.detected)
        by_error = Counter(
            r.error_code for r in self.records if r.detected and not r.solved and r.error_code
        )
        return {
            "total_records": len(self.records),
            "total_detected": total_detected,
            "total_solved": total_solved,
            "total_unsolved": max(0, total_detected - total_solved),
            "total_cached": total_cached,
            "solve_rate": round(total_solved / total_detected, 3) if total_detected else 0.0,
            "by_tier": dict(by_tier),
            "by_type": dict(by_type),
            "by_error_code": dict(by_error),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "stats": self.stats(),
            "records": [asdict(r) for r in self.records],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def to_markdown(self) -> str:
        st = self.stats()
        lines = [
            "## CAPTCHA Run Summary",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Challenges detected | {st['total_detected']} |",
            f"| Resolved | {st['total_solved']} ({st['solve_rate'] * 100:.1f}%) |",
            f"| Unresolved (manual review) | {st['total_unsolved']} |",
            f"| Cache hits | {st['total_cached']} |",
        ]
        if st["by_tier"]:
            tiers = ", ".join(f"`{k}`: {v}" for k, v in sorted(st["by_tier"].items()))
            lines.append(f"| Tiers used | {tiers} |")
        if st["by_type"]:
            types = ", ".join(f"`{k}`: {v}" for k, v in sorted(st["by_type"].items()))
            lines.append(f"| Detected types | {types} |")
        if st["by_error_code"]:
            errs = ", ".join(f"`{k}`: {v}" for k, v in sorted(st["by_error_code"].items()))
            lines.append(f"| Failure codes | {errs} |")
        lines.append("")
        return "\n".join(lines)

    def write_outputs(
        self,
        *,
        json_path: str | Path = "",
        step_summary_path: str | Path = "",
    ) -> dict[str, bool]:
        """Write JSON artifact and append Markdown to ``$GITHUB_STEP_SUMMARY`` if set."""
        written = {"json": False, "step_summary": False}

        jpath = Path(json_path) if str(json_path).strip() else None
        if jpath is not None:
            try:
                jpath.parent.mkdir(parents=True, exist_ok=True)
                jpath.write_text(self.to_json(), encoding="utf-8")
                written["json"] = True
            except Exception:
                pass

        spath_raw = str(step_summary_path or os.getenv("GITHUB_STEP_SUMMARY") or "").strip()
        if spath_raw:
            try:
                spath = Path(spath_raw)
                spath.parent.mkdir(parents=True, exist_ok=True)
                with spath.open("a", encoding="utf-8") as fh:
                    fh.write(self.to_markdown())
                    fh.write("\n")
                written["step_summary"] = True
            except Exception:
                pass

        return written
