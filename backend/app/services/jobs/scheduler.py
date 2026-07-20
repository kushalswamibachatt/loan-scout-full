"""APScheduler setup for the jobs pod — fires the stale-expiry sweep on a cron.

Starts only when SERVICE_TYPE=jobs and ENVIRONMENT != production (prod uses the manual
POST /admin/jobs/trigger instead). apscheduler is imported lazily inside start_scheduler
so api pods — and the test suite — never need the dependency installed.
"""

from __future__ import annotations

import logging
import uuid

from app.clients.database import acquire_connection
from app.config import get_settings
from app.repositories.job_repository import JobRepository
from app.services.jobs import stale_expiry

logger = logging.getLogger(__name__)

_scheduler = None  # AsyncIOScheduler | None (untyped to avoid importing apscheduler here)


def _should_start(settings) -> bool:
    if settings.service_type != "jobs":
        logger.info("scheduler: skipped — SERVICE_TYPE is not 'jobs'",
                    extra={"service_type": settings.service_type})
        return False
    if settings.environment == "production":
        logger.warning("scheduler: skipped — ENVIRONMENT=production; use POST "
                       "/admin/jobs/trigger for manual runs",
                       extra={"environment": settings.environment})
        return False
    return True


async def _run_stale_expiry() -> None:
    """Cron callback — create the jobs_audit row, then delegate to stale_expiry.run()."""
    job_id = f"stale_expiry_scheduled_{uuid.uuid4().hex[:8]}"
    logger.info("scheduler: stale_expiry fired", extra={"job_id": job_id})
    try:
        async with acquire_connection(purpose="jobs.create") as conn:
            await JobRepository(conn).create(job_id=job_id, job_type=stale_expiry.JOB_TYPE)
        result = await stale_expiry.run(job_id)
        async with acquire_connection(purpose="jobs.update") as conn:
            await JobRepository(conn).update(
                job_id=job_id, status="completed", progress_pct=100,
                current_step="done", detail=result)
    except Exception as exc:  # noqa: BLE001 — a scheduled failure must not kill the scheduler
        logger.exception("scheduler: stale_expiry failed", extra={"job_id": job_id})
        try:
            async with acquire_connection(purpose="jobs.update") as conn:
                await JobRepository(conn).update(
                    job_id=job_id, status="failed", current_step="failed",
                    detail={"error": str(exc)})
        except Exception:  # noqa: BLE001
            logger.exception("scheduler: could not record failure", extra={"job_id": job_id})


def start_scheduler() -> None:
    """Start the cron scheduler if this pod is configured for it. Called at app startup."""
    global _scheduler
    settings = get_settings()
    if not _should_start(settings):
        return

    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from apscheduler.triggers.cron import CronTrigger

    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(
        _run_stale_expiry,
        trigger=CronTrigger.from_crontab(settings.stale_expiry_schedule),
        id="stale_expiry",
        name="Stale offer expiry sweep",
        replace_existing=True,
        misfire_grace_time=3600,
        coalesce=True,
    )
    _scheduler.start()
    logger.info("scheduler: started",
                extra={"service_type": settings.service_type,
                       "environment": settings.environment,
                       "stale_expiry_cron": settings.stale_expiry_schedule})


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
        logger.info("scheduler: stopped")
    _scheduler = None
