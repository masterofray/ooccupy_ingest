"""Optional MCP server exposing the private OOccupy assistant as agent tools.

Install with ``uv sync --extra mcp``. The server is a thin authenticated HTTP
bridge; Neon remains the system of record and enforces all authorization/rules.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlencode

import httpx


class AssistantApi:
    """Small HTTP client for private assistant operations."""

    def __init__(self, base_url: str, api_key: str) -> None:
        if not base_url.strip() or not api_key.strip():
            raise ValueError("NEON_INGEST_URL and APPLIER_API_KEY are required")
        self.base_url = base_url.rstrip("/")
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(25.0),
            headers={"X-Applier-Key": api_key, "Accept": "application/json", "Content-Type": "application/json"},
            follow_redirects=False,
        )

    async def request(self, method: str, path: str, *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> dict[str, Any]:
        response = await self.client.request(method, f"{self.base_url}/{path.lstrip('/')}", params=params, json=body)
        response.raise_for_status()
        if "application/json" not in response.headers.get("content-type", ""):
            raise RuntimeError("Assistant API returned a non-JSON response")
        result = response.json()
        if not isinstance(result, dict):
            raise RuntimeError("Assistant API returned an unexpected payload")
        return result

    async def close(self) -> None:
        await self.client.aclose()


def create_server() -> Any:
    """Create the MCP server lazily so the core package has no MCP dependency."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # pragma: no cover - exercised only without optional extra
        raise RuntimeError("Install the MCP extra with `uv sync --extra mcp`") from exc

    base_url = os.getenv("NEON_INGEST_URL", "")
    api_key = os.getenv("APPLIER_API_KEY", "")
    api = AssistantApi(base_url, api_key)
    server = FastMCP("ooccupy-data-engine")

    @server.tool()
    async def search_jobs(query: str = "", min_score: int = 0, status: str = "", limit: int = 30) -> dict[str, Any]:
        """Search the recent private job catalog. Results preserve source and Apply links."""
        safe_limit = max(1, min(100, int(limit)))
        safe_score = max(0, min(100, int(min_score)))
        params: dict[str, Any] = {"limit": safe_limit, "min_score": safe_score}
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
        return await api.request("POST", "assistant/compare", body={"job_ids": job_ids})

    @server.tool()
    async def save_job(job_id: str, notes: str = "") -> dict[str, Any]:
        """Save a job permanently with a snapshot for later review."""
        return await api.request("POST", "assistant/jobs/status", body={"job_id": job_id, "status": "saved", "notes": notes})

    @server.tool()
    async def create_interview(company: str, role: str, scheduled_at: str, timezone: str = "UTC", job_id: str = "", meeting_url: str = "", notes: str = "") -> dict[str, Any]:
        """Schedule an interview event. Provide scheduled_at as an ISO-8601 timestamp with timezone."""
        body: dict[str, Any] = {"company": company, "role": role, "scheduled_at": scheduled_at, "timezone": timezone, "notes": notes}
        if job_id:
            body["job_id"] = job_id
        if meeting_url:
            body["meeting_url"] = meeting_url
        return await api.request("POST", "assistant/interviews", body=body)

    @server.tool()
    async def list_interviews(upcoming_only: bool = True) -> dict[str, Any]:
        """List upcoming or all interview events."""
        return await api.request("GET", "assistant/interviews", params={"upcoming_only": str(upcoming_only).lower()})

    @server.tool()
    async def create_reminder(title: str, due_at: str, message: str = "", timezone: str = "UTC", job_id: str = "") -> dict[str, Any]:
        """Create a job-search or application reminder using an ISO-8601 due_at timestamp."""
        body: dict[str, Any] = {"title": title, "message": message, "due_at": due_at, "timezone": timezone}
        if job_id:
            body["job_id"] = job_id
        return await api.request("POST", "assistant/reminders", body=body)

    @server.tool()
    async def list_reminders(include_done: bool = False) -> dict[str, Any]:
        """List pending reminders or include completed and dismissed reminders."""
        return await api.request("GET", "assistant/reminders", params={"include_done": str(include_done).lower()})

    @server.tool()
    async def list_identity_review(limit: int = 50) -> dict[str, Any]:
        """List cross-source duplicate candidates awaiting human review."""
        return await api.request("GET", "assistant/identity-review", params={"limit": max(1, min(200, int(limit)))})

    @server.tool()
    async def review_identity_candidate(candidate_id: int, status: str, note: str = "") -> dict[str, Any]:
        """Confirm or dismiss a possible duplicate; this never deletes or merges job records."""
        if status not in {"confirmed", "dismissed", "review"}:
            raise ValueError("status must be confirmed, dismissed, or review")
        return await api.request("PUT", f"assistant/identity-review/{int(candidate_id)}", body={"status": status, "reviewer_note": note[:2000]})

    @server.tool()
    async def get_source_quality(source: str = "", limit: int = 30) -> dict[str, Any]:
        """Inspect source quality scores, schema signatures and drift history."""
        params: dict[str, Any] = {"limit": max(1, min(100, int(limit)))}
        if source.strip():
            params["source"] = source.strip()
        return await api.request("GET", "assistant/source-quality", params=params)

    @server.tool()
    async def get_latest_digest() -> dict[str, Any]:
        """Retrieve the most recently persisted ranked job digest."""
        return await api.request("GET", "assistant/digest/latest")

    @server.tool()
    async def create_digest(max_jobs: int = 50, include_ai: bool = True, min_score: int = 0) -> dict[str, Any]:
        """Generate and persist a fresh candidate-aware job digest."""
        return await api.request("POST", "assistant/digest", body={
            "max_jobs": max(1, min(100, int(max_jobs))),
            "include_ai": bool(include_ai),
            "min_score": max(0, min(100, int(min_score))),
            "trigger_source": "manual",
        })

    @server.tool()
    async def export_candidate_data(include_resume: bool = False, include_materials: bool = False) -> dict[str, Any]:
        """Export private candidate/application data. Resume and generated document contents are opt-in."""
        query = urlencode({"include_resume": str(include_resume).lower(), "include_materials": str(include_materials).lower()})
        return await api.request("GET", f"assistant/export?{query}")

    return server


def main() -> None:
    server = create_server()
    server.run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
