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
from ooccupy_engine.utils.text_normalize import redact_secrets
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
                "run_id": f"run-{len([kind for kind, _ in observed if kind == 'ingest'])}",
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
    assert all(not item["source_metrics"] and not item["source_errors"] for item in posted if item is not None)
    assert [item["received"] for item in results] == [50, 50, 20]
    assert client.last_job_run_id is not None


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
async def test_client_sends_source_metrics_and_errors_in_separate_metadata_request() -> None:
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

    assert [len(item["jobs"]) for item in payloads] == [2, 1, 0]
    assert all(item["source_metrics"] == [] and item["source_errors"] == [] for item in payloads[:2])
    assert payloads[2]["source_metrics"] == [{"source": "feed-a", "status": "success", "item_count": 3}]
    assert payloads[2]["source_errors"] == [{"source": "feed-b", "error": "HTTP 503"}]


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


@pytest.mark.asyncio
async def test_failed_job_batch_has_http_diagnostics_and_does_not_stop_later_batches() -> None:
    seen: list[dict[str, object]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen.append(payload)
        if len(seen) == 1:
            return httpx.Response(
                422,
                json={"error": "Invalid ingestion payload", "sqlstate": "23514", "retryable": False},
                headers={"x-request-id": "req-test-422"},
            )
        return httpx.Response(200, json={"received": len(payload["jobs"]), "inserted": len(payload["jobs"]), "run_id": "run-ok"})

    client = NeonIngestionClient(
        "https://example.neon.tech/jobingest", "secret", chunk_size=2,
        retries=2, transport=httpx.MockTransport(handler),
    )
    try:
        results = await client.ingest_jobs(_jobs(3), run_trigger="manual")
    finally:
        await client.close()

    assert [len(payload["jobs"]) for payload in seen] == [2, 1]
    assert len(results) == 1
    assert client.last_failed_batches == ["batch 1/2: HTTPStatusError HTTP 422"]
    assert client.last_batch_failures[0]["status_code"] == 422
    assert client.last_batch_failures[0]["sqlstate"] == "23514"
    assert client.last_batch_failures[0]["retryable"] is False
    assert client.last_batch_failures[0]["request_id"] == "req-test-422"
    assert client.last_job_run_id == "run-ok"


@pytest.mark.asyncio
async def test_assistant_digest_uses_long_timeout_without_ambiguous_post_retries() -> None:
    calls: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"digest_id": "digest-1", "jobs_evaluated": 4})

    client = NeonIngestionClient(
        "https://example.neon.tech/jobingest", "secret",
        assistant_api_key="assistant-secret", assistant_timeout_sec=120,
        retries=3, transport=httpx.MockTransport(handler),
    )
    try:
        result = await client.run_digest(max_jobs=4, include_ai=True, run_id="run-1")
    finally:
        await client.close()

    assert result["digest_id"] == "digest-1"
    assert len(calls) == 1
    assert calls[0].url.path.endswith("/assistant/digest")
    assert calls[0].extensions["timeout"]["read"] == 120.0


@pytest.mark.asyncio
async def test_non_retryable_neon_500_is_not_retried() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, json={"error": "Ingestion transaction failed", "sqlstate": "23514", "retryable": False})

    client = NeonIngestionClient(
        "https://example.neon.tech/jobingest", "secret", retries=3,
        transport=httpx.MockTransport(handler),
    )
    try:
        results = await client.ingest_jobs(_jobs(1), run_trigger="manual")
    finally:
        await client.close()

    assert results == []
    assert calls == 1
    assert client.last_batch_failures[0]["sqlstate"] == "23514"


@pytest.mark.asyncio
async def test_metadata_failure_does_not_discard_successful_job_batches() -> None:
    requests: list[dict[str, object]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        if payload["jobs"]:
            return httpx.Response(
                200,
                json={"received": len(payload["jobs"]), "inserted": len(payload["jobs"]), "run_id": "jobs-run"},
            )
        return httpx.Response(400, json={"error": "Invalid source metric envelope"})

    client = NeonIngestionClient(
        "https://example.neon.tech/jobingest", "secret", chunk_size=2,
        transport=httpx.MockTransport(handler),
    )
    try:
        results = await client.ingest_jobs(
            _jobs(3), run_trigger="manual",
            source_metrics=[{"source": "feed-a", "status": "success", "item_count": 3}],
        )
    finally:
        await client.close()

    assert [len(payload["jobs"]) for payload in requests] == [2, 1, 0]
    assert len(results) == 2
    assert client.last_failed_batches == []
    assert client.last_metadata_failure is not None
    assert client.last_metadata_failure["status_code"] == 400
    assert client.last_metadata_expected is True
    assert client.last_metadata_persisted is False
    assert client.last_successful_job_batches == 2
    assert client.last_job_run_id == "jobs-run"


@pytest.mark.asyncio
async def test_assistant_digest_does_not_fail_over_after_ambiguous_timeout() -> None:
    primary_calls = 0
    fallback_calls = 0

    async def primary_handler(request: httpx.Request) -> httpx.Response:
        nonlocal primary_calls
        primary_calls += 1
        raise httpx.ReadTimeout("read timed out", request=request)

    async def fallback_handler(request: httpx.Request) -> httpx.Response:
        nonlocal fallback_calls
        fallback_calls += 1
        return httpx.Response(200, json={"digest_id": "must-not-run"})

    client = NeonIngestionClient(
        "https://primary.example/jobingest", "secret",
        assistant_api_key="assistant-secret",
        fallback_base_url="https://backup.example/jobingest",
        fallback_api_key="different-secret",
        transport=httpx.MockTransport(primary_handler),
        fallback_transport=httpx.MockTransport(fallback_handler),
        assistant_timeout_sec=30,
    )
    try:
        with pytest.raises(httpx.ReadTimeout):
            await client.run_digest(max_jobs=4, include_ai=True, run_id="run-1")
    finally:
        await client.close()

    assert primary_calls == 1
    assert fallback_calls == 0


def test_neon_http_failure_diagnostics_do_not_leak_credentials() -> None:
    request = httpx.Request(
        "POST", "https://example.neon.tech/ingest?api_key=never-print-this"
    )
    response = httpx.Response(
        500,
        request=request,
        json={
            "error": "authorization: Bearer very-secret-bearer-value",
            "sqlstate": "23514",
            "retryable": False,
        },
        headers={"x-request-id": "req-safe-123"},
    )
    error = httpx.HTTPStatusError("HTTP 500", request=request, response=response)
    details = NeonIngestionClient._safe_http_failure(error)
    rendered = json.dumps(details)

    assert details["status_code"] == 500
    assert details["sqlstate"] == "23514"
    assert details["retryable"] is False
    assert details["request_id"] == "req-safe-123"
    assert "never-print-this" not in rendered
    assert "very-secret-bearer-value" not in rendered


def test_redact_secrets_handles_bearer_and_url_credentials() -> None:
    value = (
        "Authorization: Bearer abcdefghijklmnop "
        "https://user:pass@example.com/path?api_key=supersecret"
    )
    redacted = redact_secrets(value)
    assert "abcdefghijklmnop" not in redacted
    assert "user:pass" not in redacted
    assert "supersecret" not in redacted
