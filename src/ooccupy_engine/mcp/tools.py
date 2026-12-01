#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-11-28"


from typing import Any
from .api_client import AssistantApi


# Allowed status values for human duplicate review
VALID_REVIEW_STATUSES : frozenset[str] = frozenset({"confirmed", "dismissed", "review"})


def require_non_empty(value: str, field_name: str) -> str:
    """Validate that a required string argument is not blank."""
    cleaned : str = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    return cleaned


def register_tools(server: Any, api: AssistantApi) -> dict[str, Any]:
    """Register all private assistant MCP tools on the given FastMCP server."""

    @server.tool()
    async def search_jobs(
        query     : str = "",
        min_score : int = 0,
        status    : str = "",
        limit     : int = 30,
    ) -> dict[str, Any]:
        """Search the recent private job catalog. Results preserve source and Apply links."""
        safe_limit : int            = max(1, min(100, int(limit)))
        safe_score : int            = max(0, min(100, int(min_score)))
        params     : dict[str, Any] = {"limit": safe_limit, "min_score": safe_score}

        if query.strip():
            params["q"] = query.strip()[:200]
        if status.strip():
            params["status"] = status.strip()

        return await api.request("GET", "assistant/jobs", params=params)

    @server.tool()
    async def get_overview() -> dict[str, Any]:
        """Get system, source and AI-provider health overview."""
        return await api.request("GET", "assistant/overview")

    @server.tool()
    async def get_analytics() -> dict[str, Any]:
        """Get job acquisition quality, application funnel and calendar analytics."""
        return await api.request("GET", "assistant/analytics")

    @server.tool()
    async def compare_jobs(job_ids: list[str]) -> dict[str, Any]:
        """Compare two to five jobs using the current profile and explainable score breakdowns."""
        cleaned_ids : list[str] = [item.strip() for item in job_ids if isinstance(item, str) and item.strip()]
        if not 2 <= len(cleaned_ids) <= 5:
            raise ValueError("job_ids must contain between 2 and 5 non-empty job IDs")

        return await api.request("POST", "assistant/compare", body={"job_ids": cleaned_ids})

    @server.tool()
    async def save_job(job_id: str, notes: str = "") -> dict[str, Any]:
        """Save a job permanently with a snapshot for later review."""
        clean_id : str = require_non_empty(job_id, "job_id")
        return await api.request(
            "POST",
            "assistant/jobs/status",
            body = {"job_id": clean_id, "status": "saved", "notes": notes},
        )

    @server.tool()
    async def create_interview(
        company      : str,
        role         : str,
        scheduled_at : str,
        timezone     : str = "UTC",
        job_id       : str = "",
        meeting_url  : str = "",
        notes        : str = "",
    ) -> dict[str, Any]:
        """Schedule an interview event. Provide scheduled_at as an ISO-8601 timestamp with timezone."""
        body : dict[str, Any] = {
            "company"      : require_non_empty(company, "company"),
            "role"         : require_non_empty(role, "role"),
            "scheduled_at" : require_non_empty(scheduled_at, "scheduled_at"),
            "timezone"     : timezone.strip() or "UTC",
            "notes"        : notes,
        }
        if job_id.strip():
            body["job_id"] = job_id.strip()
        if meeting_url.strip():
            body["meeting_url"] = meeting_url.strip()

        return await api.request("POST", "assistant/interviews", body=body)

    @server.tool()
    async def list_interviews(upcoming_only: bool = True) -> dict[str, Any]:
        """List upcoming or all interview events."""
        params : dict[str, str] = {"upcoming_only": str(bool(upcoming_only)).lower()}
        return await api.request("GET", "assistant/interviews", params=params)

    @server.tool()
    async def create_reminder(
        title    : str,
        due_at   : str,
        message  : str = "",
        timezone : str = "UTC",
        job_id   : str = "",
    ) -> dict[str, Any]:
        """Create a job-search or application reminder using an ISO-8601 due_at timestamp."""
        body : dict[str, Any] = {
            "title"    : require_non_empty(title, "title"),
            "message"  : message,
            "due_at"   : require_non_empty(due_at, "due_at"),
            "timezone" : timezone.strip() or "UTC",
        }
        if job_id.strip():
            body["job_id"] = job_id.strip()

        return await api.request("POST", "assistant/reminders", body=body)

    @server.tool()
    async def list_reminders(include_done: bool = False) -> dict[str, Any]:
        """List pending reminders or include completed and dismissed reminders."""
        params : dict[str, str] = {"include_done": str(bool(include_done)).lower()}
        return await api.request("GET", "assistant/reminders", params=params)

    @server.tool()
    async def list_identity_review(limit: int = 50) -> dict[str, Any]:
        """List cross-source duplicate candidates awaiting human review."""
        params : dict[str, int] = {"limit": max(1, min(200, int(limit)))}
        return await api.request("GET", "assistant/identity-review", params=params)

    @server.tool()
    async def review_identity_candidate(
        candidate_id : int,
        status       : str,
        note         : str = "",
    ) -> dict[str, Any]:
        """Confirm or dismiss a possible duplicate; this never deletes or merges job records."""
        clean_id     : int = int(candidate_id)
        clean_status : str = status.strip().lower()
        if clean_id <= 0:
            raise ValueError("candidate_id must be a positive integer")
        if clean_status not in VALID_REVIEW_STATUSES:
            raise ValueError("status must be confirmed, dismissed, or review")

        return await api.request(
            "PUT",
            f"assistant/identity-review/{clean_id}",
            body = {"status": clean_status, "reviewer_note": note[:2000]},
        )

    @server.tool()
    async def get_source_quality(source: str = "", limit: int = 30) -> dict[str, Any]:
        """Inspect source quality scores, schema signatures and drift history."""
        params : dict[str, Any] = {"limit": max(1, min(100, int(limit)))}
        if source.strip():
            params["source"] = source.strip()

        return await api.request("GET", "assistant/source-quality", params=params)

    @server.tool()
    async def get_latest_digest() -> dict[str, Any]:
        """Retrieve the most recently persisted ranked job digest."""
        return await api.request("GET", "assistant/digest/latest")

    @server.tool()
    async def create_digest(
        max_jobs   : int  = 50,
        include_ai : bool = True,
        min_score  : int  = 0,
    ) -> dict[str, Any]:
        """Generate and persist a fresh candidate-aware job digest."""
        body : dict[str, Any] = {
            "max_jobs"       : max(1, min(100, int(max_jobs))),
            "include_ai"     : bool(include_ai),
            "min_score"      : max(0, min(100, int(min_score))),
            "trigger_source" : "manual",
        }
        return await api.request("POST", "assistant/digest", body=body)

    @server.tool()
    async def export_candidate_data(
        include_resume    : bool = False,
        include_materials : bool = False,
    ) -> dict[str, Any]:
        """Export private candidate/application data. Resume and generated document contents are opt-in."""
        params : dict[str, str] = {
            "include_resume"    : str(bool(include_resume)).lower(),
            "include_materials" : str(bool(include_materials)).lower(),
        }
        return await api.request("GET", "assistant/export", params=params)

    return {
        "search_jobs"               : search_jobs,
        "get_overview"              : get_overview,
        "get_analytics"             : get_analytics,
        "compare_jobs"              : compare_jobs,
        "save_job"                  : save_job,
        "create_interview"          : create_interview,
        "list_interviews"           : list_interviews,
        "create_reminder"           : create_reminder,
        "list_reminders"            : list_reminders,
        "list_identity_review"      : list_identity_review,
        "review_identity_candidate" : review_identity_candidate,
        "get_source_quality"        : get_source_quality,
        "get_latest_digest"         : get_latest_digest,
        "create_digest"             : create_digest,
        "export_candidate_data"     : export_candidate_data,
    }

if __name__ == '__main__':
    pass
