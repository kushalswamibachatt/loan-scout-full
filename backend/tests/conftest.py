import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app


MOCK_DB_READY = {
    "status": "ok",
    "healthy": True,
    "host": "localhost",
    "db": "bre_db",
    "pool": {
        "min_size": 2,
        "max_size": 10,
        "size": 2,
        "idle": 2,
        "in_use": 0,
        "utilization_pct": 0.0,
        "saturated": False,
        "saturation_warn_pct": 80,
        "acquire_total": 0,
        "acquire_timeout_total": 0,
        "acquire_error_total": 0,
        "ping_failure_total": 0,
    },
}

SKIPPED_BQ = {"status": "skipped", "healthy": True, "reason": "GCP_PROJECT_ID not set"}
SKIPPED_KAFKA = {"status": "skipped", "healthy": True, "reason": "KAFKA_BOOTSTRAP_SERVERS not set"}


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr("app.clients.database.init_pool", AsyncMock())
    monkeypatch.setattr("app.clients.database.close_pool", AsyncMock())
    monkeypatch.setattr("app.clients.database.start_pool_monitor", AsyncMock())
    monkeypatch.setattr("app.clients.database.stop_pool_monitor", AsyncMock())
    monkeypatch.setattr(
        "app.clients.database.check_readiness",
        AsyncMock(return_value=MOCK_DB_READY),
    )
    monkeypatch.setattr("app.clients.bigquery.init_bq_client", lambda: None)
    monkeypatch.setattr("app.clients.bigquery.close_bq_client", lambda: None)
    monkeypatch.setattr("app.clients.bigquery.check_health", AsyncMock(return_value=SKIPPED_BQ))
    monkeypatch.setattr("app.clients.bigquery.ping", AsyncMock(return_value=False))
    monkeypatch.setattr("app.clients.kafka_producer.init_kafka_producer", AsyncMock())
    monkeypatch.setattr("app.clients.kafka_producer.close_kafka_producer", AsyncMock())
    monkeypatch.setattr("app.clients.kafka_producer.check_health", lambda: SKIPPED_KAFKA)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
