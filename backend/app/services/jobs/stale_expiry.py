"""Stale-offer expiry — the cascade equivalent of partner-recommender's stale_expiry.

partner-recommender expired ACTIVE rows in partner_recommendations_v2 whose
max_offer_expiry_date had passed. loan-scout's served output is recommendations_summary,
so this sweep moves stale ``SERVED`` rows to ``EXPIRED`` (serve_status.EXPIRED), which
drops them from the served view and stops them counting as live in the measurement readout.

A row is stale when EITHER:
  - its stored offer-expiry date has passed  (meta->>'max_offer_expiry_date' < today), OR
  - STALE_EXPIRY_TTL_DAYS > 0 and it was served longer than that many days ago.

Triggered by:
  - APScheduler cron  (jobs pod, non-production)   — scheduler.py
  - POST /admin/jobs/trigger {"job_type": "stale_expiry"}
The caller creates the jobs_audit row; run() only updates it, mirroring the pipelines.
"""

from __future__ import annotations

import asyncio
import logging

from app.clients.database import acquire_connection
from app.config import get_settings
from app.repositories.recommendation_repository import RecommendationRepository

logger = logging.getLogger(__name__)

JOB_TYPE = "stale_expiry"


async def run(job_id: str, *, progress_cb=None) -> dict:
    """Expire stale SERVED rows in batches until none remain. Returns summary stats."""
    settings = get_settings()
    batch_size = settings.stale_expiry_batch_size
    ttl_days = settings.stale_expiry_ttl_days

    logger.info("stale_expiry: start",
                extra={"job_id": job_id, "batch_size": batch_size, "ttl_days": ttl_days})
    if progress_cb:
        await progress_cb(5, "scanning for stale rows")

    total_expired = 0
    batch_num = 0
    while True:
        async with acquire_connection(purpose="stale_expiry") as conn:
            expired = await RecommendationRepository(conn).expire_stale_batch(
                ttl_days=ttl_days, limit=batch_size)
        if expired == 0:
            break
        batch_num += 1
        total_expired += expired
        logger.info("stale_expiry: batch done",
                    extra={"job_id": job_id, "batch_num": batch_num,
                           "expired_this_batch": expired, "cumulative": total_expired})
        if progress_cb:
            await progress_cb(min(90, 5 + batch_num * 5),
                              f"expired {total_expired} rows ({batch_num} batches)")
        await asyncio.sleep(0)  # yield between batches

    logger.info("stale_expiry: done",
                extra={"job_id": job_id, "expired": total_expired, "batches": batch_num})
    return {"expired": total_expired, "batches": batch_num}
