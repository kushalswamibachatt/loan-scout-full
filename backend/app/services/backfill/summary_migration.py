"""Bulk (re)build of recommendations_summary from eligibility_input.

The cascade analogue of partner-recommender's POST /backfill/summary-migration (which
migrated partner_recommendations → summary). Here there is no separate raw table: the
served read model IS recommendations_summary, produced from eligibility_input by the
cascade engine. So "migration" means rebuilding every user's cascade once, so the read
model is fully populated (or refreshed after a config change).

Cursor-pages distinct mobiles from eligibility_input and calls
CascadeBuildService.build_for_mobile on each — the same writer the per-user build and the
recommend pipeline use, so the kill switch / rollout percentage still apply. Idempotent:
build_for_mobile replaces a user's rows atomically. ``skip_existing`` mirrors the old
ON CONFLICT DO NOTHING — users already present in recommendations_summary are left
untouched (safe to re-run / resume).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from app.clients.database import acquire_connection
from app.repositories.eligibility_repository import EligibilityRepository
from app.repositories.recommendation_repository import RecommendationRepository
from app.services.recommend_pipeline import _build_service

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SummaryMigrationResult:
    scanned: int      # distinct mobiles paged from eligibility_input
    built: int        # cascades written
    skipped: int      # already-present (skip_existing) or not-built (kill switch/rollout)


async def run(
    job_id: str, *, batch_size: int = 1000, skip_existing: bool = True, progress_cb=None
) -> dict:
    logger.info("summary_migration: start",
                extra={"job_id": job_id, "batch_size": batch_size,
                       "skip_existing": skip_existing})
    if progress_cb:
        await progress_cb(5, "paging eligibility_input")

    scanned = built = skipped = 0
    last_mobile: str | None = None
    batch_num = 0
    while True:
        async with acquire_connection(purpose="summary_migration") as conn:
            elig_repo = EligibilityRepository(conn)
            reco_repo = RecommendationRepository(conn)
            mobiles = await elig_repo.distinct_mobiles_page(last_mobile, batch_size)
            if not mobiles:
                break
            batch_num += 1
            last_mobile = mobiles[-1]
            build_service = _build_service(conn)
            for mobile in mobiles:
                scanned += 1
                if skip_existing and await reco_repo.get_by_mobile(mobile):
                    skipped += 1
                    continue
                outcome = await build_service.build_for_mobile(mobile)
                if outcome.built:
                    built += 1
                else:
                    skipped += 1
        logger.info("summary_migration: batch done",
                    extra={"job_id": job_id, "batch_num": batch_num,
                           "scanned": scanned, "built": built, "skipped": skipped})
        if progress_cb:
            await progress_cb(min(95, 5 + batch_num * 5),
                              f"scanned {scanned}, built {built}")

    result = {"scanned": scanned, "built": built, "skipped": skipped}
    logger.info("summary_migration: done", extra={"job_id": job_id, **result})
    return result
