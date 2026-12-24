from __future__ import annotations

from types import SimpleNamespace

from ooccupy_engine import pipeline


def test_pipeline_returns_nonzero_for_empty_source_results(monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline.Settings,
        "from_env",
        lambda: SimpleNamespace(log_level="INFO"),
    )
    monkeypatch.setattr(pipeline, "configure_logging", lambda _level: None)

    def fake_asyncio_run(coroutine):
        coroutine.close()
        return {"health_verdict": "EMPTY_RESULTS", "ingest_failed": False}

    monkeypatch.setattr(pipeline.asyncio, "run", fake_asyncio_run)

    assert pipeline.main(["--dry-run"]) == 2


def test_pipeline_returns_nonzero_when_all_sources_fail(monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline.Settings,
        "from_env",
        lambda: SimpleNamespace(log_level="INFO"),
    )
    monkeypatch.setattr(pipeline, "configure_logging", lambda _level: None)

    def fake_asyncio_run(coroutine):
        coroutine.close()
        return {"health_verdict": "DEGRADED_ALL_SOURCES_FAILED", "ingest_failed": False}

    monkeypatch.setattr(pipeline.asyncio, "run", fake_asyncio_run)

    assert pipeline.main(["--dry-run"]) == 1


def test_pipeline_returns_zero_but_warns_for_partial_failure_when_coverage_met(monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline.Settings,
        "from_env",
        lambda: SimpleNamespace(log_level="INFO"),
    )
    monkeypatch.setattr(pipeline, "configure_logging", lambda _level: None)

    def fake_asyncio_run(coroutine):
        coroutine.close()
        return {
            "health_verdict": "DEGRADED_PARTIAL_SOURCE_FAILURE",
            "ingest_failed": False,
            "source_success_coverage": 0.8,
            "minimum_source_coverage": 0.5,
            "source_coverage_threshold_met": True,
        }

    monkeypatch.setattr(pipeline.asyncio, "run", fake_asyncio_run)

    assert pipeline.main(["--dry-run"]) == 0


def test_pipeline_fails_partial_source_failure_when_coverage_below_threshold(monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline.Settings,
        "from_env",
        lambda: SimpleNamespace(log_level="INFO"),
    )
    monkeypatch.setattr(pipeline, "configure_logging", lambda _level: None)

    def fake_asyncio_run(coroutine):
        coroutine.close()
        return {
            "health_verdict": "DEGRADED_PARTIAL_SOURCE_FAILURE",
            "ingest_failed": False,
            "source_success_coverage": 0.25,
            "minimum_source_coverage": 0.5,
            "source_coverage_threshold_met": False,
        }

    monkeypatch.setattr(pipeline.asyncio, "run", fake_asyncio_run)
    assert pipeline.main(["--dry-run"]) == 3


def test_pipeline_returns_nonzero_when_no_source_was_polled(monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline.Settings,
        "from_env",
        lambda: SimpleNamespace(log_level="INFO"),
    )
    monkeypatch.setattr(pipeline, "configure_logging", lambda _level: None)

    def fake_asyncio_run(coroutine):
        coroutine.close()
        return {"health_verdict": "NO_SOURCES_POLLED", "ingest_failed": False}

    monkeypatch.setattr(pipeline.asyncio, "run", fake_asyncio_run)

    assert pipeline.main(["--dry-run"]) == 4


def test_pipeline_returns_zero_for_human_review_when_independent_coverage_is_met(monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline.Settings,
        "from_env",
        lambda: SimpleNamespace(log_level="INFO"),
    )
    monkeypatch.setattr(pipeline, "configure_logging", lambda _level: None)

    def fake_asyncio_run(coroutine):
        coroutine.close()
        return {
            "health_verdict": "DEGRADED_HUMAN_REVIEW",
            "ingest_failed": False,
            "source_success_coverage": 0.8,
            "minimum_source_coverage": 0.5,
            "source_coverage_threshold_met": True,
        }

    monkeypatch.setattr(pipeline.asyncio, "run", fake_asyncio_run)
    assert pipeline.main(["--dry-run"]) == 0


def test_pipeline_fails_when_any_neon_job_batch_was_not_persisted(monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline.Settings,
        "from_env",
        lambda: SimpleNamespace(log_level="INFO"),
    )
    monkeypatch.setattr(pipeline, "configure_logging", lambda _level: None)

    def fake_asyncio_run(coroutine):
        coroutine.close()
        return {
            "health_verdict": "HEALTHY",
            "ingest_failed": True,
            "source_success_coverage": 1.0,
            "minimum_source_coverage": 0.5,
            "source_coverage_threshold_met": True,
        }

    monkeypatch.setattr(pipeline.asyncio, "run", fake_asyncio_run)
    assert pipeline.main(["--trigger", "manual"]) == 1
