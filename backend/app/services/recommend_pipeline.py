"""Bureau precompute pipeline (Track 1) — mirrors partner-recommender's recommender pipeline.

For a bureau dump (``inserted_at`` + ``bureau_type``):

    1. build the customer feature master  (soft_pull / scrub batch builder)
    2. load the pincode checker           (GCS-backed; pass-all fallback for local/dev)
    3. run every partner's run_checks      → concat results
    4. write ELIGIBLE results into eligibility_input   (eligibility_ingest)
    5. build each user's cascade           → recommendations_summary

Full precompute (§ "Option B"): the GET landing then only READS recommendations_summary,
exactly like partner-recommender's summary_v2 read path. Step 5 goes through
``CascadeBuildService.build_for_mobile``, so the kill switch (cascade_model) and the
gradual-rollout percentage still apply — only users the cascade is live for get built.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd

from app.clients import database
from app.clients.database import acquire_connection
from app.config import get_settings
from app.repositories.cohort_repository import CohortRepository
from app.repositories.constituent_repository import ConstituentRepository
from app.repositories.eligibility_repository import EligibilityRepository
from app.repositories.experiment_repository import ExperimentRepository
from app.repositories.feature_flag_repository import FeatureFlagRepository
from app.repositories.level_experiment_repository import LevelExperimentRepository
from app.repositories.level_repository import LevelRepository
from app.repositories.partner_attribute_repository import PartnerAttributeRepository
from app.repositories.priority_rule_repository import PriorityRuleRepository
from app.repositories.propensity_config_repository import PropensityConfigRepository
from app.repositories.recommendation_repository import RecommendationRepository
from app.repositories.shadow_diff_repository import ShadowDiffRepository
from app.services import eligibility_ingest
from app.services.cascade_build_service import CascadeBuildService
from app.services.config_service import ConfigService
from app.services.eligibility import PARTNER_ACTIVE, PARTNER_MODULES
from app.services.eligibility import pincode as pincode_svc
from app.services.features import scrub_builder, softpull_builder

logger = logging.getLogger(__name__)

VALID_BUREAU_TYPES = {"soft_pull", "scrub"}


@dataclass(frozen=True)
class RecommendResult:
    inserted_at: str
    bureau_type: str
    customers: int          # rows in the built master
    eligibility_rows: int   # eligibility_input rows written
    built: int              # cascades written to recommendations_summary
    batch_run_id: str | None = None
    processed_users: int = 0            # soft_pull: user_ids paged from raw_report
    mobiles_resolved: int = 0           # soft_pull: user_id→mobile resolved via the user DB
    mobile_source: str | None = None    # soft_pull: 'user_db' | 'xml_fallback'
    summary: str | None = None          # human-readable one-liner (matches partner-recommender)


def _pincode_checker():
    """Real GCS-backed pincode checker; pass-all fallback when GCS/pincode data is
    unavailable (local/dev), mirroring the "pass everyone through until the whitelist
    lands" behaviour the partner modules document."""
    try:
        config = pincode_svc.build_pincode_config()
        return pincode_svc.make_pincode_checker(config)
    except Exception as exc:  # noqa: BLE001 — resilience: never fail the run on pincode load
        logger.warning(
            "recommend_pipeline: pincode config unavailable — passing all pincodes",
            extra={"error": str(exc)},
        )
        return lambda customer_pincodes, partner_name, lender=None: 1


def _build_service(conn) -> CascadeBuildService:
    config_service = ConfigService(
        CohortRepository(conn),
        LevelRepository(conn),
        ConstituentRepository(conn),
        PartnerAttributeRepository(conn),
        LevelExperimentRepository(conn),
    )
    return CascadeBuildService(
        flag_repo=FeatureFlagRepository(conn),
        config_service=config_service,
        eligibility_repo=EligibilityRepository(conn),
        experiment_repo=ExperimentRepository(conn),
        recommendation_repo=RecommendationRepository(conn),
        propensity_repo=PropensityConfigRepository(conn),
        shadow_diff_repo=ShadowDiffRepository(conn),
        priority_rule_repo=PriorityRuleRepository(conn),
    )


async def _build_master(inserted_at: str, bureau_type: str) -> pd.DataFrame:
    if bureau_type == "soft_pull":
        # raw_report lives in the bureau DB (separate database), read via the bureau pool.
        # The user pool (read-only) resolves the authoritative user_id → mobile so the master
        # is keyed by mobile; None when USER_DB is unset → XML-parsed mobile fallback.
        return await softpull_builder.build(
            inserted_at, database.get_bureau_pool(), database.get_user_pool())
    return await scrub_builder.build(inserted_at, bureau_type)


def _run_eligibility(master: pd.DataFrame, check_pincode_fn, inserted_at: str,
                     partner_filter: str | None) -> pd.DataFrame:
    # Only run partners flagged active in PARTNER_ACTIVE (mirrors partner-recommender). A retired
    # partner never produces eligibility rows or cascade slots.
    modules = [m for m in PARTNER_MODULES if PARTNER_ACTIVE.get(m.PARTNER_NAME, 1)]
    if partner_filter:
        wanted = partner_filter.upper()
        modules = [m for m in modules if m.PARTNER_NAME == wanted]
        if not modules:
            raise ValueError(f"unknown or inactive partner_filter '{partner_filter}'")
    frames = [m.run_checks(master, check_pincode_fn, inserted_at) for m in modules]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _row_inserted_at(row: dict, fallback_inserted_at: str) -> str:
    """Per-report inserted_at: the report's own report_date (so a batch spanning multiple bureau
    dates stamps each user with their real date), falling back to the run's inserted_at."""
    rd = pd.to_datetime(row.get("report_date"), errors="coerce")
    if pd.notna(rd):
        return rd.date().isoformat()
    return fallback_inserted_at


async def _process_master(
    master: pd.DataFrame, inserted_at: str, source: str, check_pincode_fn,
    partner_filter: str | None, batch_run_id: str | None, conn,
) -> tuple[int, int]:
    """Run eligibility on one master → ingest eligible rows → build each cascade. Returns
    (eligibility_rows_written, cascades_built). Shared by the scrub and soft_pull paths."""
    results = _run_eligibility(master, check_pincode_fn, inserted_at, partner_filter)
    written = await eligibility_ingest.ingest_results(
        EligibilityRepository(conn), results, source=source, batch_run_id=batch_run_id)
    build_service = _build_service(conn)
    built = 0
    for mobile in eligibility_ingest.eligible_mobiles(results):
        outcome = await build_service.build_for_mobile(mobile)
        if outcome.built:
            built += 1
    return written, built


async def run(
    inserted_at: str, bureau_type: str, partner_filter: str | None = None,
    batch_run_id: str | None = None, progress_cb=None,
) -> RecommendResult:
    if bureau_type not in VALID_BUREAU_TYPES:
        raise ValueError(f"bureau_type must be one of {sorted(VALID_BUREAU_TYPES)}")

    logger.info("recommend_pipeline: start",
                extra={"inserted_at": inserted_at, "bureau_type": bureau_type,
                       "partner_filter": partner_filter, "batch_run_id": batch_run_id})

    # soft_pull pages through raw_report by user_id (it can be huge); scrub builds one master.
    if bureau_type == "soft_pull":
        return await _run_soft_pull(inserted_at, partner_filter, batch_run_id, progress_cb)
    return await _run_whole_master(inserted_at, bureau_type, partner_filter, batch_run_id, progress_cb)


async def _run_whole_master(
    inserted_at: str, bureau_type: str, partner_filter: str | None,
    batch_run_id: str | None, progress_cb,
) -> RecommendResult:
    """Non-batched path (scrub): build one master, then eligibility → ingest → build."""
    if progress_cb:
        await progress_cb(10, "building master")
    master = await _build_master(inserted_at, bureau_type)
    if master is None or master.empty:
        logger.warning("recommend_pipeline: empty master — nothing to do",
                       extra={"inserted_at": inserted_at, "bureau_type": bureau_type})
        return RecommendResult(inserted_at, bureau_type, 0, 0, 0, batch_run_id)

    if progress_cb:
        await progress_cb(40, f"running eligibility on {len(master)} customers")
    check_pincode_fn = _pincode_checker()
    async with acquire_connection(purpose="recommend_pipeline") as conn:
        written, built = await _process_master(
            master, inserted_at, bureau_type, check_pincode_fn, partner_filter, batch_run_id, conn)
        if progress_cb:
            await progress_cb(80, f"ingested {written} eligibility rows; built {built} cascades")

    summary = (f"batch_run_id={batch_run_id} customers={len(master)} "
               f"eligibility_rows={written} built={built}")
    logger.info("recommend_pipeline: done",
                extra={"inserted_at": inserted_at, "bureau_type": bureau_type,
                       "customers": len(master), "eligibility_rows": written, "built": built,
                       "batch_run_id": batch_run_id})
    return RecommendResult(inserted_at, bureau_type, len(master), written, built, batch_run_id,
                           summary=summary)


async def _run_soft_pull(
    inserted_at: str, partner_filter: str | None, batch_run_id: str | None, progress_cb,
) -> RecommendResult:
    """Batched soft_pull path (mirrors partner-recommender's softpull_backfill).

    Pages raw_report by user_id within the configured created_at window; for each page it resolves
    user_id→mobile (user DB authoritative, XML fallback), groups reports by their own report_date,
    builds a mobile-keyed master per group, then eligibility → ingest → build. A connection is held
    only for the duration of one page, and the loop can pause between pages (SOFTPULL_SLEEP_SECS)."""
    settings = get_settings()
    from_ts = softpull_builder.parse_ts(settings.softpull_report_from_ts)
    to_ts = softpull_builder.parse_ts(settings.softpull_report_to_ts)
    batch_size = settings.softpull_batch_size
    sleep_secs = settings.softpull_sleep_secs
    bureau_pool = database.get_bureau_pool()
    user_pool = database.get_user_pool()
    check_pincode_fn = _pincode_checker()

    logger.info("recommend_pipeline: soft_pull batched start",
                extra={"batch_size": batch_size,
                       "from_ts": str(from_ts) if from_ts else "unbounded",
                       "to_ts": str(to_ts) if to_ts else "unbounded",
                       "batch_run_id": batch_run_id})
    if user_pool is None:
        logger.warning("recommend_pipeline: USER_DB unset — soft_pull uses XML-parsed mobile")

    customers = written = built = 0
    processed_users = mobiles_resolved = 0
    last_user_id: int | None = None
    if progress_cb:
        await progress_cb(10, "paging raw_report by user_id")

    while True:
        user_ids = await softpull_builder.fetch_user_ids_batch(
            bureau_pool, last_user_id, batch_size, from_ts, to_ts)
        if not user_ids:
            break

        uid_to_mobile = await softpull_builder.fetch_mobile_by_user_ids(user_pool, user_ids)
        mobiles_resolved += len(uid_to_mobile)
        rows = await softpull_builder.fetch_latest_rows_for_user_ids(
            bureau_pool, user_ids, from_ts, to_ts)

        # Group each user's report by its own report_date so a multi-date page stamps real dates.
        grouped: dict[str, list[dict]] = {}
        for r in rows:
            grouped.setdefault(_row_inserted_at(r, inserted_at), []).append(r)

        async with acquire_connection(purpose="recommend_pipeline.softpull_batch") as conn:
            for run_inserted_at, rows_group in grouped.items():
                master = await asyncio.to_thread(
                    softpull_builder.build_master_from_rows, rows_group, run_inserted_at,
                    uid_to_mobile)
                if master is None or master.empty:
                    continue
                customers += len(master)
                w, b = await _process_master(
                    master, run_inserted_at, "soft_pull", check_pincode_fn, partner_filter,
                    batch_run_id, conn)
                written += w
                built += b

        processed_users += len(user_ids)
        last_user_id = user_ids[-1]
        logger.info("recommend_pipeline: soft_pull batch done",
                    extra={"processed_users": processed_users, "last_user_id": last_user_id,
                           "customers": customers, "eligibility_rows": written, "built": built})
        if progress_cb:
            await progress_cb(min(90, 10 + processed_users % 80),
                              f"processed {processed_users} users")
        if sleep_secs:
            await asyncio.sleep(sleep_secs)

    mobile_source = "user_db" if user_pool is not None else "xml_fallback"
    summary = (f"batch_run_id={batch_run_id} processed_users={processed_users} "
               f"mobiles_resolved={mobiles_resolved} ({mobile_source}) "
               f"eligibility_rows={written} built={built}")
    logger.info("recommend_pipeline: soft_pull done",
                extra={"processed_users": processed_users, "customers": customers,
                       "mobiles_resolved": mobiles_resolved, "mobile_source": mobile_source,
                       "eligibility_rows": written, "built": built, "batch_run_id": batch_run_id})
    return RecommendResult(
        inserted_at, "soft_pull", customers, written, built, batch_run_id,
        processed_users=processed_users, mobiles_resolved=mobiles_resolved,
        mobile_source=mobile_source, summary=summary)


async def run_for_user(
    user_id: str, mobile: str, inserted_at: str | None = None, bureau_type: str = "soft_pull",
) -> RecommendResult | None:
    """Trigger recommendation for ONE user from their latest raw_report (Flow 4 — trigger-user).

    ``mobile`` is authoritative: build_for_user parses the report (keyed by its XML mobile), then we
    override customer_id with the caller-supplied mobile — matching partner-recommender, so the
    cascade is keyed by exactly the mobile the caller intends. Returns None when the user has no
    soft_pull report (→ 404 at the endpoint)."""
    if bureau_type != "soft_pull":
        raise ValueError("trigger-user supports bureau_type=soft_pull only")
    inserted_at = inserted_at or datetime.now(timezone.utc).date().isoformat()
    master = await softpull_builder.build_for_user(
        user_id, database.get_bureau_pool(), inserted_at=inserted_at)
    if master is None or master.empty:
        return None
    master = master.copy()
    master["customer_id"] = str(mobile)   # authoritative identifier from the request body
    check_pincode_fn = _pincode_checker()
    async with acquire_connection(purpose="recommend_pipeline.trigger_user") as conn:
        written, built = await _process_master(
            master, inserted_at, "soft_pull", check_pincode_fn, None, None, conn)
    summary = f"user_id={user_id} mobile={mobile} eligibility_rows={written} built={built}"
    logger.info("recommend_pipeline: trigger-user done",
                extra={"user_id": user_id, "mobile": mobile, "inserted_at": inserted_at,
                       "eligibility_rows": written, "built": built})
    return RecommendResult(inserted_at, "soft_pull", len(master), written, built, None,
                           summary=summary)
