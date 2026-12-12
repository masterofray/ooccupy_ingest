"""GitHub Actions CLI to produce a human-reviewed application checklist."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .api import AssistantAPI
from .queue import build_review_queue, write_review_queue


def _arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(os.getenv("OCCUPY_ARTIFACTS_DIR", "artifacts")) / "jobapply")
    parser.add_argument("--min-score", type=int, default=0)
    parser.add_argument("--limit", type=int, default=50)
    return parser.parse_args(argv)


async def _run(args: argparse.Namespace) -> int:
    base_url = os.getenv("NEON_INGEST_URL", "").strip()
    api_key = os.getenv("APPLIER_API_KEY", "").strip()
    resume_url = os.getenv("JOBAPPLY_CV_URL", "").strip()
    if not base_url or not api_key or not resume_url:
        raise RuntimeError("Set NEON_INGEST_URL, APPLIER_API_KEY, and JOBAPPLY_CV_URL in GitHub Actions secrets")

    async with AssistantAPI(base_url, api_key) as assistant:
        digest = await assistant.latest_digest()

    candidates = build_review_queue(
        digest,
        resume_url,
        minimum_score=max(0, min(100, args.min_score)),
        limit=max(1, min(200, args.limit)),
    )
    csv_path, markdown_path = write_review_queue(candidates, args.output)
    summary: dict[str, Any] = {
        "digest_id": (digest.get("digest") or {}).get("digest_id") if isinstance(digest.get("digest"), dict) else None,
        "prepared": len(candidates),
        "linkedin_excluded": True,
        "applications_submitted": 0,
        "artifacts": [str(csv_path), str(markdown_path)],
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        return asyncio.run(_run(args))
    except Exception as exc:
        # Avoid echoing environment values or URLs, which could contain signed tokens.
        print(json.dumps({"error": type(exc).__name__, "message": str(exc).split("https://", 1)[0][:300]}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
