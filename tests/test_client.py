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


import json
import httpx
import pytest
from ooccupy_engine.connector import NeonIngestionClient
from ooccupy_engine.digests import digest_jobs
from ooccupy_engine.core import JobRecord, RawJob


def _jobs(count: int) -> list[JobRecord]:
    raw = [
        RawJob(
            title=f"Data Engineer {index}",
            company=f"Company {index}",
            url=f"https://jobs.example.com/{index}",
            description="Python and SQL role",
            source="unit-test",
            published_at="2026-11-20T00:00:00Z",
        )
        for index in range(count)
    ]
    return digest_jobs(raw, {})


@pytest.mark.asyncio
async def test_client_fetches_recent_keys_and_pushes_chunks_of_fifty() -> None:
    observed: list[tuple[str, dict[str, object] | None]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer test-secret"
        if request.url.path.endswith("/recent-keys"):
            observed.append(("recent-keys", None))
            return httpx.Response(200, json={"keys": [{"company_norm": "acme", "title_norm": "engineer"}]})
        payload = json.loads(request.content)
        observed.append(("ingest", payload))
        return httpx.Response(
            200,
            json={
                "received": len(payload["jobs"]),
                "inserted": len(payload["jobs"]),
                "skipped_duplicates": 0,
                "deleted_expired": 0,
            },
        )

    transport = httpx.MockTransport(handler)
    client = NeonIngestionClient(
        "https://example.neon.tech/jobingest/",
        "test-secret",
        transport=transport,
    )
    try:
        keys = await client.fetch_recent_keys()
        assert keys == {("acme", "engineer")}
        results = await client.ingest_jobs(_jobs(120), run_trigger="manual")
    finally:
        await client.close()

    posted = [payload for kind, payload in observed if kind == "ingest"]
    assert [len(item["jobs"]) for item in posted if item is not None] == [50, 50, 20]
    assert all(item["run_trigger"] == "manual" for item in posted if item is not None)
    assert [item["received"] for item in results] == [50, 50, 20]


@pytest.mark.asyncio
async def test_client_sends_empty_batch_for_audited_zero_job_run() -> None:
    seen = False

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seen
        assert request.url.path.endswith("/ingest")
        payload = json.loads(request.content)
        assert payload == {"run_trigger": "schedule", "jobs": [], "source_metrics": [], "source_errors": []}
        seen = True
        return httpx.Response(
            200,
            json={"received": 0, "inserted": 0, "skipped_duplicates": 0, "deleted_expired": 0},
        )

    client = NeonIngestionClient(
        "https://example.neon.tech/jobingest", "secret", transport=httpx.MockTransport(handler)
    )
    try:
        await client.ingest_jobs([], run_trigger="schedule")
    finally:
        await client.close()
    assert seen is True


@pytest.mark.asyncio
async def test_client_sends_source_metrics_and_errors_only_with_first_chunk() -> None:
    payloads: list[dict[str, object]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        payloads.append(payload)
        return httpx.Response(200, json={"received": len(payload["jobs"]), "inserted": 0})

    client = NeonIngestionClient(
        "https://example.neon.tech/jobingest", "secret", chunk_size=2, transport=httpx.MockTransport(handler)
    )
    try:
        await client.ingest_jobs(
            _jobs(3), run_trigger="manual",
            source_metrics=[{"source": "feed-a", "status": "success", "item_count": 3}],
            source_errors=[{"source": "feed-b", "error": "HTTP 503"}],
        )
    finally:
        await client.close()

    assert [len(item["jobs"]) for item in payloads] == [2, 1]
    assert payloads[0]["source_metrics"] == [{"source": "feed-a", "status": "success", "item_count": 3}]
    assert payloads[0]["source_errors"] == [{"source": "feed-b", "error": "HTTP 503"}]
    assert payloads[1]["source_metrics"] == []
    assert payloads[1]["source_errors"] == []


@pytest.mark.asyncio
async def test_client_fetches_source_quality_history_with_bounded_query() -> None:
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"runs": [{"source": "remoteok", "drift_state": "stable", "items_valid": 12}]},
        )

    client = NeonIngestionClient(
        "https://example.neon.tech/api", "secret", transport=httpx.MockTransport(handler)
    )
    try:
        rows = await client.fetch_source_quality(source="remoteok", limit=999)
    finally:
        await client.close()

    assert rows == [{"source": "remoteok", "drift_state": "stable", "items_valid": 12}]
    assert len(seen) == 1
    assert seen[0].url.path.endswith("/source-quality")
    assert seen[0].url.params["source"] == "remoteok"
    assert seen[0].url.params["limit"] == "100"
    assert seen[0].headers["user-agent"] == "OOccupyDataEngine/2.3.0"
