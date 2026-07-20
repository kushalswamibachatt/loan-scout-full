"""Unit tests for job/batch_run_id tracking (payload stamping + schema mapping)."""

from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from app.models.job import Job
from app.repositories.eligibility_repository import EligibilityRepository
from app.schemas.admin import JobStatusResponse


@pytest.mark.asyncio
async def test_eligibility_insert_stamps_batch_run_id_into_payload():
    repo = EligibilityRepository(conn=AsyncMock())
    captured = {}

    async def fake_run_query(query, purpose, method, *args):
        captured["args"] = args
        return {"id": 1, "mobile": args[0], "source": args[1],
                "payload": args[2], "created_at": datetime.now()}

    repo._run_query = fake_run_query  # type: ignore[assignment]
    await repo.insert(mobile="9990001101", source="papq",
                      payload={"partner": "PREFR", "eligible": True},
                      batch_run_id="papq_PREFR_abc123")

    inserted_payload = captured["args"][2]
    assert inserted_payload["batch_run_id"] == "papq_PREFR_abc123"
    assert inserted_payload["partner"] == "PREFR"          # original keys preserved


@pytest.mark.asyncio
async def test_eligibility_insert_without_batch_run_id_leaves_payload_untouched():
    repo = EligibilityRepository(conn=AsyncMock())
    captured = {}

    async def fake_run_query(query, purpose, method, *args):
        captured["args"] = args
        return {"id": 1, "mobile": args[0], "source": args[1],
                "payload": args[2], "created_at": datetime.now()}

    repo._run_query = fake_run_query  # type: ignore[assignment]
    await repo.insert(mobile="9990001101", source="papq", payload={"partner": "PREFR"})
    assert "batch_run_id" not in captured["args"][2]


@pytest.mark.asyncio
async def test_job_create_defaults_inserted_at_when_omitted(monkeypatch):
    # jobs_audit.inserted_at is NOT NULL. ingest/backfill/trigger jobs pass no bureau date, so
    # _job_create must fill today's UTC date rather than NULL (which 500'd papq/backfill inserts).
    from datetime import date
    from app.routers.v1 import admin

    captured = {}

    class _FakeRepo:
        def __init__(self, conn):
            pass

        async def create(self, **kwargs):
            captured.update(kwargs)

    class _FakeConnCtx:
        async def __aenter__(self):
            return AsyncMock()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(admin, "JobRepository", _FakeRepo)
    monkeypatch.setattr(admin, "acquire_connection", lambda **kw: _FakeConnCtx())

    # a maintenance job passes NEITHER inserted_at nor bureau_type — both are NOT NULL in
    # jobs_audit, so both must be defaulted (else the insert 500s).
    await admin._job_create("summary_migration_x", job_type="summary_migration")

    assert captured["inserted_at"] == date.today().isoformat()
    assert captured["inserted_at"] is not None
    assert captured["bureau_type"] == "n/a"
    assert captured["bureau_type"] is not None


@pytest.mark.asyncio
async def test_job_create_keeps_explicit_inserted_at(monkeypatch):
    # recommend passes the bureau data date — _job_create must not override it.
    from app.routers.v1 import admin

    captured = {}

    class _FakeRepo:
        def __init__(self, conn):
            pass

        async def create(self, **kwargs):
            captured.update(kwargs)

    class _FakeConnCtx:
        async def __aenter__(self):
            return AsyncMock()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(admin, "JobRepository", _FakeRepo)
    monkeypatch.setattr(admin, "acquire_connection", lambda **kw: _FakeConnCtx())

    await admin._job_create("recommend_scrub_x", job_type="recommend_scrub",
                            bureau_type="scrub", inserted_at="2026-06-19")

    assert captured["inserted_at"] == "2026-06-19"


def test_job_status_response_extracts_batch_run_id_and_error_from_detail():
    # jobs_audit has no batch_run_id/error columns — they live inside detail; the endpoint
    # splits them out of the counts. Mirror that mapping here.
    now = datetime.now()
    job = Job(
        job_id="ingest_papq_x", job_type="ingest_papq", inserted_at=None, bureau_type="papq",
        status="completed", progress_pct=100, current_step="done",
        detail={"eligibility_rows": 4, "built": 3, "batch_run_id": "papq_multi_1"},
        started_at=now, updated_at=now, completed_at=now,
    )
    d = job.detail or {}
    counts = {k: v for k, v in d.items() if k not in ("batch_run_id", "error")}
    resp = JobStatusResponse(
        job_id=job.job_id, job_type=job.job_type, batch_run_id=d.get("batch_run_id"),
        inserted_at=job.inserted_at, status=job.status, progress_pct=job.progress_pct,
        current_step=job.current_step, detail=counts, error=d.get("error"),
        started_at=job.started_at, updated_at=job.updated_at, completed_at=job.completed_at,
    )
    assert resp.status == "completed"
    assert resp.batch_run_id == "papq_multi_1"
    assert resp.detail == {"eligibility_rows": 4, "built": 3}
    assert resp.error is None


def test_job_repository_detail_json_roundtrip():
    from app.repositories.job_repository import _dumps, _loads
    assert _loads(_dumps({"batch_run_id": "x", "error": "boom"})) == {"batch_run_id": "x", "error": "boom"}
    assert _loads(None) == {}
    assert _loads("legacy free text") == {"detail": "legacy free text"}   # partner-recommender rows
