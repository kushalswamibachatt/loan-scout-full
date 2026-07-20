"""Health check orchestration — keeps routers thin.

Readiness contract (serve-first service): the pod's job is to SERVE recommendations,
and the serve path (`GET /recommendations/{mobile}`) needs only PostgreSQL. Batch/admin
dependencies — BigQuery, the Kafka producer, MongoDB (scrub), GCS (ingest) — are checked
and REPORTED for observability, but they do NOT gate readiness: a scrub/ingest dependency
being down must never take the pod out of rotation or fail a rollout (each of those
endpoints fail-fasts on its own). Only the DB being unreachable returns 503.
"""

from __future__ import annotations

import logging
from typing import Any

from app.clients import bigquery, database, gcs, kafka_producer, mongodb
from app.config import Settings, get_settings
from app.schemas.health import (
    CheckStatus,
    DependencyCheck,
    LivenessResponse,
    ReadinessResponse,
)

logger = logging.getLogger(__name__)


def _dependency_check(raw: dict[str, Any], *, name: str, gates_readiness: bool) -> DependencyCheck:
    """Normalise a client's health payload. ``gates_readiness`` (surfaced as ``required``)
    marks whether an unhealthy state here should fail readiness — only the DB does."""
    status_str = raw.get("status", "error")
    try:
        status = CheckStatus(status_str)
    except ValueError:
        status = CheckStatus.ERROR

    healthy = raw.get("healthy", status == CheckStatus.OK or status == CheckStatus.SKIPPED)
    if gates_readiness:
        healthy = status == CheckStatus.OK

    details = {key: value for key, value in raw.items() if key not in {"status", "healthy"}}
    return DependencyCheck(status=status, required=gates_readiness, healthy=healthy, details=details)


async def _run_checks(settings: Settings) -> dict[str, DependencyCheck]:
    db_raw = await database.check_readiness()
    bq_raw = await bigquery.check_health()
    kafka_producer_raw = kafka_producer.check_health()
    mongodb_raw = mongodb.check_health()
    gcs_raw = gcs.check_health()
    bureau_status = await database.ping_bureau_db()   # 'ok' | 'error' | 'skipped'
    bureau_raw = {"status": bureau_status, "reason": "BUREAU_DB_NAME not set"} \
        if bureau_status == "skipped" else {"status": bureau_status}

    # Only PostgreSQL gates readiness. Everything else is reported but non-gating, so a
    # scrub/ingest/analytics/bureau dependency hiccup can't stop the pod from serving reads.
    #
    # USER_DB, PI_DB and Redis are deliberately NOT pinged here — they are serve-time/soft_pull
    # helpers, not readiness dependencies, and a slow one must never stall the readiness probe and
    # pull the pod out of rotation. They are exposed on dedicated endpoints instead
    # (GET /health/user-db, /health/pi-db, /health/redis), mirroring partner-recommender.
    return {
        "db": _dependency_check(db_raw, name="db", gates_readiness=True),
        "bq": _dependency_check(bq_raw, name="bq", gates_readiness=False),
        "kafka_producer": _dependency_check(
            kafka_producer_raw, name="kafka_producer", gates_readiness=False),
        "mongodb": _dependency_check(mongodb_raw, name="mongodb", gates_readiness=False),
        "gcs": _dependency_check(gcs_raw, name="gcs", gates_readiness=False),
        "bureau_db": _dependency_check(bureau_raw, name="bureau_db", gates_readiness=False),
    }


def _is_ready(checks: dict[str, DependencyCheck]) -> bool:
    """Ready iff every readiness-gating check (the DB) is healthy."""
    gating = [c for c in checks.values() if c.required]
    return all(c.healthy for c in gating)


async def get_liveness() -> LivenessResponse:
    return LivenessResponse()


async def get_readiness() -> ReadinessResponse:
    settings = get_settings()
    checks = await _run_checks(settings)
    ready = _is_ready(checks)
    all_healthy = all(c.healthy for c in checks.values())

    # Surface WHY readiness is not perfect — otherwise a 503 (or a degraded batch dep) is
    # invisible, since probe paths are excluded from HTTP access logging. Log level tracks the
    # actual impact: not-ready means the pod can't serve (503) → ERROR; degraded-but-ready means
    # a non-gating batch dep is down while serving is unaffected → WARNING (don't page on it).
    if not all_healthy:
        unhealthy = {name: c.status.value for name, c in checks.items() if not c.healthy}
        log = logger.warning if ready else logger.error
        log(
            "readiness degraded" if ready else "readiness NOT ready (DB unhealthy)",
            extra={"event": "readiness.degraded" if ready else "readiness.not_ready",
                   "ready": ready, "unhealthy": unhealthy},
        )

    return ReadinessResponse(
        status="ok" if all_healthy else "degraded",
        ready=ready,
        service=settings.service_name,
        environment=settings.environment,
        checks=checks,
    )
