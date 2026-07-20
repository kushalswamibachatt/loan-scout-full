"""
Application entrypoint — SpringApplication.run equivalent.

Lifespan hooks start/stop connection pools and external clients in a defined order.
"""

import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI

load_dotenv()

from app.clients import bigquery, database, gcs, kafka_producer, mongodb, redis_cache
from app.config import get_settings
from app.services.consumers import user_created_consumer
from app.http_errors import register_exception_handlers
from app.logging_config import log_startup_banner, setup_logging
from app.middleware.request_logging import RequestLoggingMiddleware
from app.middleware.request_timeout import RequestTimeoutMiddleware
from app.routers.v1 import admin, health, recommendations
from app.services.jobs import scheduler

settings = get_settings()
setup_logging(
    settings.log_level,
    service_name=settings.service_name,
    environment=settings.environment,
    level_overrides=settings.log_level_overrides,
    include_caller=settings.log_include_caller,
    json_logs=settings.log_json,
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log_startup_banner(logger, settings)

    # --- Startup ---
    bigquery.init_bq_client()
    await database.init_pool()
    await database.init_bureau_pool()   # 2nd pool for soft_pull's raw_report (bureau DB); non-fatal
    await database.init_user_pool()     # read-only pool for soft_pull's user_id→mobile lookup; non-fatal
    await database.init_pi_pool()       # read-only pool for serve-time rejection gating; non-fatal
    await redis_cache.init_redis_client()   # best-effort serve-response cache; non-fatal
    await kafka_producer.init_kafka_producer()
    gcs.init_gcs_client()
    if settings.mongodb_uri:
        mongodb.init_mongo_client()
    await user_created_consumer.start_user_created_consumer()   # no-source onboarding (Flow B)
    scheduler.start_scheduler()   # cron stale-offer expiry (jobs pod, non-prod only)

    logger.info(
        "Service started",
        extra={
            "event": "service.started",
            "service": settings.service_name,
            "environment": settings.environment,
        },
    )
    yield

    # --- Shutdown ---
    scheduler.stop_scheduler()
    await user_created_consumer.stop_user_created_consumer()
    if settings.mongodb_uri:
        mongodb.close_mongo_client()
    await kafka_producer.close_kafka_producer()
    await redis_cache.close_redis_client()
    await database.close_pi_pool()
    await database.close_user_pool()
    await database.close_bureau_pool()
    await database.close_pool()
    bigquery.close_bq_client()
    logger.info(
        "Service stopped",
        extra={"event": "service.stopped"},
    )


app = FastAPI(
    title="Loan Scout",
    version="0.1.0",
    lifespan=lifespan,
)

# Inner middleware runs closer to routes; outer logging wraps timeouts and handlers.
app.add_middleware(RequestTimeoutMiddleware)
app.add_middleware(RequestLoggingMiddleware)

register_exception_handlers(app)

# Probes live at the root (/livenessProbe, /readinessProbe) so k8s hits the pod directly.
# Domain/admin routers go under {api_root_path}/api/v1 (default /loan-scout/api/v1) so
# gateways / other services reach loan-scout at a stable /loan-scout/... prefix.
_prefix = "/" + settings.api_root_path.strip("/") if settings.api_root_path.strip("/") else ""
app.include_router(health.router)
app.include_router(recommendations.router, prefix=f"{_prefix}/api/v1")
app.include_router(recommendations.best_router, prefix=f"{_prefix}/api/v1")
app.include_router(admin.router, prefix=f"{_prefix}/api/v1")
