"""Controller layer — thin HTTP handlers only."""

from fastapi import APIRouter, Response, status

from app.clients import database, redis_cache
from app.schemas.health import LivenessResponse, ReadinessResponse
from app.services import health_service

router = APIRouter()


@router.get("/livenessProbe", response_model=LivenessResponse)
async def liveness() -> LivenessResponse:
    """
    Liveness probe — process is up.

    Does NOT check DB or external deps. Use for Kubernetes livenessProbe.
    """
    return await health_service.get_liveness()


async def _readiness_handler(response: Response) -> ReadinessResponse:
    """Shared readiness logic used by all health/readiness endpoints."""
    result = await health_service.get_readiness()
    if not result.ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return result


@router.get("/readinessProbe", response_model=ReadinessResponse)
async def readiness(response: Response) -> ReadinessResponse:
    """
    Readiness probe — can this pod serve traffic?

    Gates on PostgreSQL only (the serve path's sole dependency). BigQuery, Kafka,
    MongoDB (scrub) and GCS (ingest) are reported for observability but do NOT gate
    readiness — a batch dependency being down must not pull the pod out of rotation.
    Returns HTTP 503 only when the DB is unreachable — use for Kubernetes readinessProbe.
    """
    return await _readiness_handler(response)


@router.get("/health", response_model=ReadinessResponse)
async def health(response: Response) -> ReadinessResponse:
    """Health check — identical to /readinessProbe. Provides a conventional
    ``/health`` path for load balancers and monitoring tools."""
    return await _readiness_handler(response)


@router.get("/api/v1/health", response_model=ReadinessResponse)
async def health_api_v1(response: Response) -> ReadinessResponse:
    """Health check under the /api/v1 prefix — used by AWS ELB health checkers
    that target ``/api/v1/health``. Same readiness logic as /readinessProbe."""
    return await _readiness_handler(response)


# ── Dedicated dependency endpoints (observability only — NOT readiness probes) ──────────────
# These ping serve-time/soft_pull helpers (Redis, user DB, PI DB). They are intentionally OFF the
# readiness path so a slow non-critical dependency can never stall readiness and pull the pod out
# of rotation. Mirrors partner-recommender's /health/redis and /health/user-db.

@router.get("/health/redis")
async def health_redis() -> dict:
    """Redis connectivity + whether the serve-response cache is enabled."""
    return await redis_cache.healthcheck()


@router.get("/health/user-db")
async def health_user_db() -> dict:
    """User DB connectivity — reads the users table (soft_pull user_id→mobile source)."""
    return await database.user_db_healthcheck()


@router.get("/health/pi-db")
async def health_pi_db() -> dict:
    """PI DB connectivity (serve-time rejection gating / mapping fallback source)."""
    return await database.pi_db_healthcheck()

