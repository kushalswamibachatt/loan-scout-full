import pytest
from unittest.mock import AsyncMock

from app.schemas.health import CheckStatus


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


@pytest.mark.asyncio
async def test_liveness_endpoint(client):
    response = await client.get("/livenessProbe")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_readiness_endpoint_all_ok(client):
    response = await client.get("/readinessProbe")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["status"] == "ok"
    assert body["checks"]["db"]["status"] == "ok"
    assert body["checks"]["db"]["required"] is True
    assert body["checks"]["db"]["details"]["pool"]["max_size"] == 10
    assert body["checks"]["bq"]["status"] == "skipped"
    assert body["checks"]["kafka_producer"]["status"] == "skipped"
    # GCS: no client initialized in tests → skipped, not required (no bucket) → healthy
    assert body["checks"]["gcs"]["status"] == "skipped"
    assert body["checks"]["gcs"]["required"] is False


@pytest.mark.asyncio
async def test_readiness_returns_503_when_db_unhealthy(client, monkeypatch):
    monkeypatch.setattr(
        "app.clients.database.check_readiness",
        AsyncMock(
            return_value={
                "status": "error",
                "healthy": False,
                "error": "ConnectionRefusedError",
                "host": "localhost",
                "db": "bre_db",
            }
        ),
    )
    response = await client.get("/readinessProbe")
    assert response.status_code == 503
    body = response.json()
    assert body["ready"] is False
    assert body["checks"]["db"]["status"] == "error"


@pytest.mark.asyncio
async def test_readiness_stays_ready_when_bq_unhealthy(client, monkeypatch):
    # A batch dependency (BigQuery) being down must NOT fail readiness: the serve path
    # only needs the DB. Reported as unhealthy + overall "degraded", but ready=true (200).
    monkeypatch.setattr(
        "app.clients.bigquery.check_health",
        AsyncMock(
            return_value={
                "status": "error",
                "healthy": False,
                "project": "my-gcp-project",
                "error": "Forbidden",
            }
        ),
    )
    response = await client.get("/readinessProbe")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True                       # DB is up → pod serves
    assert body["status"] == "degraded"                # but a dep is unhealthy
    assert body["checks"]["bq"]["status"] == "error"
    assert body["checks"]["bq"]["required"] is False   # non-gating


@pytest.mark.asyncio
async def test_readiness_stays_ready_when_gcs_unhealthy(client, monkeypatch):
    # GCS (ingest dependency) failing must not pull the pod out of rotation.
    monkeypatch.setattr(
        "app.clients.gcs.check_health",
        lambda: {"status": "error", "healthy": False, "details": "GCS ping failed (my-bucket)"},
    )
    response = await client.get("/readinessProbe")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["status"] == "degraded"
    assert body["checks"]["gcs"]["status"] == "error"
    assert body["checks"]["gcs"]["required"] is False


@pytest.mark.asyncio
async def test_readiness_stays_ready_when_mongodb_unhealthy(client, monkeypatch):
    # The exact QA regression: enabling MONGODB_URI must not make Mongo gate readiness.
    # Scrub is a batch job (fail-fasts on its own); serving needs only the DB.
    monkeypatch.setattr(
        "app.clients.mongodb.check_health",
        lambda: {"status": "error", "healthy": False, "details": "connection timed out"},
    )
    response = await client.get("/readinessProbe")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["status"] == "degraded"
    assert body["checks"]["mongodb"]["status"] == "error"
    assert body["checks"]["mongodb"]["required"] is False


@pytest.mark.asyncio
async def test_readiness_ready_when_all_batch_deps_down_but_db_up(client, monkeypatch):
    # Reproduces the QA deploy failure: mongo/gcs/bq/kafka all unhealthy at once. With DB up
    # the pod MUST be Ready (200) so the rollout succeeds — a batch dep can't block serving.
    monkeypatch.setattr("app.clients.bigquery.check_health",
                        AsyncMock(return_value={"status": "error", "healthy": False}))
    monkeypatch.setattr("app.clients.kafka_producer.check_health",
                        lambda: {"status": "error", "healthy": False})
    monkeypatch.setattr("app.clients.mongodb.check_health",
                        lambda: {"status": "error", "healthy": False})
    monkeypatch.setattr("app.clients.gcs.check_health",
                        lambda: {"status": "error", "healthy": False})
    response = await client.get("/readinessProbe")
    assert response.status_code == 200          # <- pod goes Ready, rollout succeeds
    body = response.json()
    assert body["ready"] is True
    assert body["status"] == "degraded"
    assert body["checks"]["db"]["healthy"] is True


def test_check_status_enum_values():
    assert CheckStatus.SKIPPED.value == "skipped"


# ── readiness must NOT ping non-critical deps (user_db / pi_db / redis) ──────
# A slow user/PI/Redis dependency must never stall the readiness probe and pull the pod out of
# rotation. Those live on dedicated endpoints instead (mirrors partner-recommender).

@pytest.mark.asyncio
async def test_readiness_excludes_noncritical_deps(client):
    body = (await client.get("/readinessProbe")).json()
    checks = body["checks"]
    assert "db" in checks and "bureau_db" in checks       # critical / soft_pull deps stay
    assert "user_db" not in checks                          # off the readiness path
    assert "pi_db" not in checks
    assert "redis" not in checks


@pytest.mark.asyncio
async def test_dedicated_health_endpoints_report_not_configured(client):
    # In tests the user/PI/Redis clients are never initialised → not_configured (never an error,
    # never a hang on the readiness path).
    assert (await client.get("/health/redis")).json()["status"] == "not_configured"
    assert (await client.get("/health/user-db")).json()["status"] == "not_configured"
    assert (await client.get("/health/pi-db")).json()["status"] == "not_configured"


# ── /health and /api/v1/health — mirror readinessProbe ──────────────────────

@pytest.mark.asyncio
async def test_health_endpoint_mirrors_readiness(client):
    """GET /health must return the same readiness payload as /readinessProbe."""
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["status"] == "ok"
    assert "checks" in body


@pytest.mark.asyncio
async def test_api_v1_health_endpoint_mirrors_readiness(client):
    """GET /api/v1/health must return the same readiness payload (ELB path)."""
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["status"] == "ok"
    assert "checks" in body


@pytest.mark.asyncio
async def test_health_returns_503_when_db_unhealthy(client, monkeypatch):
    monkeypatch.setattr(
        "app.clients.database.check_readiness",
        AsyncMock(
            return_value={
                "status": "error",
                "healthy": False,
                "error": "ConnectionRefusedError",
                "host": "localhost",
                "db": "bre_db",
            }
        ),
    )
    response = await client.get("/health")
    assert response.status_code == 503
    assert response.json()["ready"] is False


@pytest.mark.asyncio
async def test_api_v1_health_returns_503_when_db_unhealthy(client, monkeypatch):
    monkeypatch.setattr(
        "app.clients.database.check_readiness",
        AsyncMock(
            return_value={
                "status": "error",
                "healthy": False,
                "error": "ConnectionRefusedError",
                "host": "localhost",
                "db": "bre_db",
            }
        ),
    )
    response = await client.get("/api/v1/health")
    assert response.status_code == 503
    assert response.json()["ready"] is False
