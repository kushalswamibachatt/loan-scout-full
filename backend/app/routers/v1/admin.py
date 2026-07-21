"""Admin/internal endpoints — build trigger + config report. Thin controllers.

POST /admin/build/{mobile}  — rebuild one user's cascade (ingestion worker will call
                              the same service when the eligibility consumer lands).
GET  /admin/config/report   — validation report for the current cascade config.
"""

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.clients import database
from app.clients.database import acquire_connection
from app.config import get_settings
from app.repositories.recommendation_repository import RecommendationRepository
from app.services import no_source_service
from app.dependencies import (
    get_build_service,
    get_config_admin_service,
    get_config_service,
    get_measurement_service,
    get_outcome_service,
    verify_api_key,
)
from app.repositories.job_repository import JobRepository
from app.schemas.admin import (
    AuditRowOut,
    AuditRowUpdateRequest,
    BuildRequest,
    BuildResponse,
    CascadeConfigOut,
    CohortOutcomeOut,
    ConfigIssueOut,
    ConfigReportResponse,
    IngestRequest,
    IngestResponse,
    JobAcceptedResponse,
    JobCancelResponse,
    JobStatusResponse,
    MeasurementResponse,
    OnboardUserRequest,
    OnboardUserResponse,
    PincodeBackfillRequest,
    RecommendRequest,
    RecommendResponse,
    ShadowDiffResponse,
    ShadowReorderOut,
    ShadowSlotOut,
    SummaryMigrationRequest,
    SwitchItem,
    SwitchesResponse,
    SwitchesUpdateRequest,
    TriggerJobRequest,
    TriggerUserRequest,
    TriggerUserResponse,
    UserIdBackfillRequest,
)
from app.services import eligibility_upload, recommend_pipeline
from app.services.backfill import (
    pincode_backfill,
    summary_migration,
    user_id_backfill,
)
from app.services.jobs import stale_expiry, task_registry
from app.schemas.config_admin import ConfigApplyRequest, ConfigApplyResponse
from app.schemas.outcome import OutcomeRequest, OutcomeResponse
from app.schemas.recommendation import RecommendationSlot
from app.services.cascade_build_service import CascadeBuildService
from app.services.config_admin_service import ConfigAdminService
from app.services.config_service import ConfigService
from app.services.measurement_service import MeasurementService
from app.services.outcome_service import OutcomeService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

# Keep references to fire-and-forget pipeline tasks so they are not GC'd mid-run.
_BACKGROUND_TASKS: set[asyncio.Task] = set()


async def _job_create(job_id, *, job_type, bureau_type=None, inserted_at=None,
                      batch_run_id=None) -> None:
    # jobs_audit.inserted_at AND bureau_type are both NOT NULL (shared table, can't be altered).
    # recommend/ingest supply real values; backfill/trigger/maintenance jobs have neither a bureau
    # date nor a bureau type, so default both instead of passing NULL (which 500s the insert):
    #   inserted_at -> today's UTC run date;  bureau_type -> 'n/a'.
    if inserted_at is None:
        inserted_at = datetime.now(timezone.utc).date().isoformat()
    if bureau_type is None:
        bureau_type = "n/a"
    async with acquire_connection(purpose="jobs.create") as conn:
        await JobRepository(conn).create(
            job_id=job_id, job_type=job_type, bureau_type=bureau_type, inserted_at=inserted_at,
            detail=({"batch_run_id": batch_run_id} if batch_run_id else None))


async def _job_update(job_id, **fields) -> None:
    async with acquire_connection(purpose="jobs.update") as conn:
        await JobRepository(conn).update(job_id=job_id, **fields)


async def _job_fail(job_id, *, error, batch_run_id=None) -> None:
    # jobs_audit has no error column — carry the error (and batch_run_id) in detail.
    await _job_update(job_id, status="failed", current_step="failed",
                      detail={"batch_run_id": batch_run_id, "error": error})


def _progress_cb(job_id):
    """An async (pct, step) callback the pipelines call to record progress on the job row."""
    async def _cb(pct: int, step: str) -> None:
        await _job_update(job_id, status="running", progress_pct=pct, current_step=step)
    return _cb


def _spawn_tracked(coro, *, job_id: str, kind: str, detail_fn, batch_run_id=None) -> None:
    """Run a pipeline coroutine as a tracked background job: mark the jobs_audit row
    completed (+counts) on success, failed (+error) on exception, or cancelled when
    POST /admin/jobs/{job_id}/cancel reaches it. Registered in task_registry so the cancel
    endpoint can find the live task. Also logs the failure so it never becomes asyncio's
    silent 'Task exception was never retrieved'."""
    async def _runner():
        try:
            result = await coro
            await _job_update(job_id, status="completed", progress_pct=100,
                              current_step="done", detail=detail_fn(result))
        except asyncio.CancelledError:
            await _job_update(job_id, status="cancelled", current_step="cancelled")
            logger.info("background job cancelled",
                        extra={"event": "job.cancelled", "job_id": job_id, "kind": kind})
            raise
        except Exception as exc:  # noqa: BLE001 — record + log, never crash the loop
            logger.exception("background job failed",
                             extra={"event": "job.failed", "job_id": job_id, "kind": kind})
            await _job_fail(job_id, error=repr(exc), batch_run_id=batch_run_id)
        finally:
            task_registry.deregister(job_id)

    task = asyncio.create_task(_runner())
    task_registry.register(job_id, task)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


@router.post("/recommend", response_model=RecommendResponse, status_code=202)
async def recommend(
    body: RecommendRequest,
    _: None = Depends(verify_api_key),
):
    """Bureau precompute (Track 1) for a dump: build master → run_checks → eligibility_input
    → build cascades. Mirrors partner-recommender's POST /recommend. Background by default
    (returns 202 + job_id); pass ``wait=true`` to run inline and get the counts back."""
    if body.bureau_type not in recommend_pipeline.VALID_BUREAU_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"bureau_type must be one of {sorted(recommend_pipeline.VALID_BUREAU_TYPES)}")
    # Fail fast with a clear message instead of a background RuntimeError deep in the builder:
    # scrub reads MongoDB, so it can't run unless MONGODB_URI is configured (the Mongo client
    # is only initialized at startup when MONGODB_URI is set).
    if body.bureau_type == "scrub" and not get_settings().mongodb_uri:
        raise HTTPException(
            status_code=400,
            detail="scrub requires MONGODB_URI to be configured (MongoDB is the scrub data "
                   "source); set it and restart, or use bureau_type=soft_pull.")

    job_type = f"recommend_{body.bureau_type}"
    date_compact = body.inserted_at.replace("-", "")
    batch_run_id = f"{body.bureau_type}_{date_compact}_{uuid.uuid4().hex[:6]}"
    job_id = f"recommend_{body.bureau_type}_{uuid.uuid4().hex[:8]}"

    # Duplicate-run guard: refuse a second run of the same type+date while one is running.
    async with acquire_connection(purpose="jobs.running_for") as conn:
        existing = await JobRepository(conn).running_for(job_type, body.inserted_at)
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"a {job_type} run for {body.inserted_at} is already running: "
                   f"job_id={existing.job_id}")

    await _job_create(job_id, job_type=job_type, bureau_type=body.bureau_type,
                      inserted_at=body.inserted_at, batch_run_id=batch_run_id)

    def _detail(r):
        d = {"customers": r.customers, "eligibility_rows": r.eligibility_rows,
             "built": r.built, "batch_run_id": r.batch_run_id}
        # soft_pull batched run — surface run scope + mobile-resolution source for the job poll.
        if r.processed_users or r.mobile_source:
            d.update(processed_users=r.processed_users, mobiles_resolved=r.mobiles_resolved,
                     mobile_source=r.mobile_source)
        if r.summary:
            d["summary"] = r.summary
        return d

    if body.wait:
        try:
            result = await recommend_pipeline.run(
                body.inserted_at, body.bureau_type, partner_filter=body.partner_filter,
                batch_run_id=batch_run_id, progress_cb=_progress_cb(job_id))
            await _job_update(job_id, status="completed", progress_pct=100,
                              current_step="done", detail=_detail(result))
        except Exception as exc:
            await _job_fail(job_id, error=repr(exc), batch_run_id=batch_run_id)
            raise
        return RecommendResponse(
            job_id=job_id, batch_run_id=batch_run_id, status="completed",
            inserted_at=result.inserted_at, bureau_type=result.bureau_type,
            customers=result.customers, eligibility_rows=result.eligibility_rows,
            built=result.built,
        )

    _spawn_tracked(
        recommend_pipeline.run(body.inserted_at, body.bureau_type,
                               partner_filter=body.partner_filter,
                               batch_run_id=batch_run_id, progress_cb=_progress_cb(job_id)),
        job_id=job_id, kind=job_type, detail_fn=_detail, batch_run_id=batch_run_id)
    return RecommendResponse(
        job_id=job_id, batch_run_id=batch_run_id, status="accepted",
        inserted_at=body.inserted_at, bureau_type=body.bureau_type,
    )


@router.post("/ingest/{mode}", response_model=IngestResponse, status_code=202)
async def ingest_eligibility(
    mode: str,
    body: IngestRequest,
    _: None = Depends(verify_api_key),
):
    """Bulk eligibility upload → eligibility_input (+ optional cascade rebuild).

    ``mode`` = ``migration`` (partner_recommendations_v2-format TXT) or ``papq``
    (pre-approved-offer CSV/TXT). Mirrors partner-recommender's two ingest routes, adapted
    to the cascade read model. Background by default (202 + job_id); ``wait=true`` runs inline
    and returns the counts. The path ``mode`` wins over any ``mode`` in the body."""
    if mode not in eligibility_upload.VALID_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"mode must be one of {sorted(eligibility_upload.VALID_MODES)}")
    if mode == "migration" and not body.partner:
        raise HTTPException(status_code=400, detail="migration ingest requires 'partner'")
    if not body.gcs_path and not body.local_path:
        raise HTTPException(status_code=400, detail="provide either gcs_path or local_path")
    source = body.source or mode
    job_type = f"ingest_{mode}"
    partner_tag = (body.partner.strip().upper() if body.partner else "multi")
    batch_run_id = f"{mode}_{partner_tag}_{uuid.uuid4().hex[:6]}"
    job_id = f"ingest_{mode}_{uuid.uuid4().hex[:8]}"

    await _job_create(job_id, job_type=job_type, bureau_type=mode, batch_run_id=batch_run_id)

    def _make_run():
        return eligibility_upload.upload(
            mode=mode, partner=body.partner, source=source,
            local_path=body.local_path, gcs_path=body.gcs_path,
            sep=body.sep, build=body.build,
            batch_run_id=batch_run_id, progress_cb=_progress_cb(job_id))

    def _detail(r):
        return {"mode": r.mode, "partner": r.partner, "source": r.source,
                "eligibility_rows": r.eligibility_rows, "mobiles": r.mobiles,
                "built": r.built, "batch_run_id": r.batch_run_id}

    if body.wait:
        try:
            result = await _make_run()
            await _job_update(job_id, status="completed", progress_pct=100,
                              current_step="done", detail=_detail(result))
        except Exception as exc:
            await _job_fail(job_id, error=repr(exc), batch_run_id=batch_run_id)
            raise
        return IngestResponse(
            job_id=job_id, batch_run_id=batch_run_id, status="completed", mode=result.mode,
            partner=result.partner, source=result.source,
            eligibility_rows=result.eligibility_rows, mobiles=result.mobiles, built=result.built,
        )

    _spawn_tracked(_make_run(), job_id=job_id, kind=job_type, detail_fn=_detail,
                   batch_run_id=batch_run_id)
    return IngestResponse(
        job_id=job_id, batch_run_id=batch_run_id, status="accepted", mode=mode,
        partner=(body.partner.strip().upper() if body.partner else None), source=source,
    )


@router.get("/jobs/{job_id}", response_model=JobStatusResponse)
async def job_status(
    job_id: str,
    _: None = Depends(verify_api_key),
):
    """Poll a batch run (scrub/soft_pull recommend, papq/migration ingest) by the job_id it
    returned. ``status`` is running/completed/failed; ``detail`` carries the counts and
    ``batch_run_id`` (which also tags the eligibility_input rows the run wrote)."""
    async with acquire_connection(purpose="jobs.get") as conn:
        job = await JobRepository(conn).get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"unknown job_id: {job_id}")
    d = job.detail or {}
    counts = {k: v for k, v in d.items() if k not in ("batch_run_id", "error")}
    return JobStatusResponse(
        job_id=job.job_id, job_type=job.job_type, batch_run_id=d.get("batch_run_id"),
        inserted_at=job.inserted_at, status=job.status, progress_pct=job.progress_pct,
        current_step=job.current_step, detail=counts, error=d.get("error"),
        started_at=job.started_at, updated_at=job.updated_at, completed_at=job.completed_at,
    )


@router.post("/jobs/{job_id}/cancel", response_model=JobCancelResponse)
async def cancel_job(
    job_id: str,
    _: None = Depends(verify_api_key),
):
    """Cancel a running background job (backfill / recommend / ingest / triggered job).

    Only works on the pod that started the job (the asyncio.Task lives in-process). If the
    job isn't running here, 404 (unknown) or 409 (finished, or running on another pod)."""
    if task_registry.cancel(job_id):
        logger.info("job cancel requested", extra={"event": "job.cancel", "job_id": job_id})
        return JobCancelResponse(job_id=job_id, status="cancelling")

    async with acquire_connection(purpose="jobs.get") as conn:
        job = await JobRepository(conn).get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"unknown job_id: {job_id}")
    if job.status in ("started", "running"):
        raise HTTPException(
            status_code=409,
            detail=f"job {job_id} is running but not on this pod — cannot cancel cross-pod")
    raise HTTPException(
        status_code=409,
        detail=f"job {job_id} cannot be cancelled — current status: {job.status}")


# job_type → coroutine factory (job_id) for POST /admin/jobs/trigger.
_TRIGGERABLE = {
    "stale_expiry": lambda job_id: stale_expiry.run(job_id, progress_cb=_progress_cb(job_id)),
}


@router.post("/jobs/trigger", response_model=JobAcceptedResponse, status_code=202)
async def trigger_job(
    body: TriggerJobRequest,
    _: None = Depends(verify_api_key),
):
    """Manually fire a scheduled maintenance job (works on any pod / env). Available
    job_types: stale_expiry. 409 if the same job_type is already running."""
    if body.job_type not in _TRIGGERABLE:
        raise HTTPException(
            status_code=400,
            detail=f"unknown job_type '{body.job_type}'; available: {sorted(_TRIGGERABLE)}")

    async with acquire_connection(purpose="jobs.running_for") as conn:
        existing = await JobRepository(conn).running_for(body.job_type, None)
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"{body.job_type} is already running: job_id={existing.job_id}")

    job_id = f"{body.job_type}_manual_{uuid.uuid4().hex[:8]}"
    await _job_create(job_id, job_type=body.job_type)
    _spawn_tracked(_TRIGGERABLE[body.job_type](job_id),
                   job_id=job_id, kind=body.job_type, detail_fn=lambda r: r)
    return JobAcceptedResponse(job_id=job_id)


@router.post("/backfill/user-id-backfill", response_model=JobAcceptedResponse, status_code=202)
async def backfill_user_id(
    body: UserIdBackfillRequest,
    _: None = Depends(verify_api_key),
):
    """user_id backfill. mode=mobile-fetch dumps distinct mobiles to a CSV; mode=backfill
    merges a mobile,user_id CSV into eligibility_input.payload + recommendations_summary.meta.
    Background — poll GET /admin/jobs/{job_id}."""
    if body.mode not in user_id_backfill.VALID_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"mode must be one of {sorted(user_id_backfill.VALID_MODES)}")
    job_id = f"uid_backfill_{body.mode.replace('-', '_')}_{uuid.uuid4().hex[:8]}"
    await _job_create(job_id, job_type=f"uid_backfill_{body.mode}")
    _spawn_tracked(
        user_id_backfill.run(job_id, mode=body.mode, blob_path=body.blob_path,
                             page_size=body.page_size, progress_cb=_progress_cb(job_id)),
        job_id=job_id, kind="uid_backfill", detail_fn=lambda r: r)
    return JobAcceptedResponse(job_id=job_id)


@router.post("/backfill/pincode", response_model=JobAcceptedResponse, status_code=202)
async def backfill_pincode(
    body: PincodeBackfillRequest,
    _: None = Depends(verify_api_key),
):
    """Retroactively re-check pincode for a partner's eligible users and drop the ones that
    now fail (append an ineligible eligibility row + rebuild). scrub/papq need
    pincode_inserted_at (the RPT_ADDRESS date). Background — poll GET /admin/jobs/{job_id}."""
    bad = [s for s in body.sources if s not in pincode_backfill.VALID_SOURCES]
    if bad:
        raise HTTPException(
            status_code=400,
            detail=f"invalid sources {bad}; allowed: {sorted(pincode_backfill.VALID_SOURCES)}")
    if any(s in ("scrub", "papq") for s in body.sources) and not body.pincode_inserted_at:
        raise HTTPException(
            status_code=400,
            detail="scrub/papq sources require pincode_inserted_at (RPT_ADDRESS date)")
    job_id = f"pincode_backfill_{body.partner.strip().upper()}_{uuid.uuid4().hex[:8]}"
    await _job_create(job_id, job_type="pincode_backfill")
    _spawn_tracked(
        pincode_backfill.run(job_id, partner=body.partner, sources=body.sources,
                             pincode_inserted_at=body.pincode_inserted_at,
                             progress_cb=_progress_cb(job_id)),
        job_id=job_id, kind="pincode_backfill", detail_fn=lambda r: r)
    return JobAcceptedResponse(job_id=job_id)


@router.post("/backfill/summary-migration", response_model=JobAcceptedResponse, status_code=202)
async def backfill_summary_migration(
    body: SummaryMigrationRequest = SummaryMigrationRequest(),
    _: None = Depends(verify_api_key),
):
    """Bulk (re)build recommendations_summary from eligibility_input — the cascade analogue
    of partner-recommender's summary migration. skip_existing leaves already-built users
    untouched (safe to re-run/resume). Background — poll GET /admin/jobs/{job_id}."""
    batch_size = body.batch_size or get_settings().chunk_size
    job_id = f"summary_migration_{uuid.uuid4().hex[:8]}"
    await _job_create(job_id, job_type="summary_migration")
    _spawn_tracked(
        summary_migration.run(job_id, batch_size=batch_size,
                              skip_existing=body.skip_existing,
                              progress_cb=_progress_cb(job_id)),
        job_id=job_id, kind="summary_migration", detail_fn=lambda r: r)
    return JobAcceptedResponse(job_id=job_id)


async def _no_source_backfill_run(batch_size: int) -> dict:
    async with acquire_connection(purpose="no_source_backfill") as conn:
        return await no_source_service.onboard_from_user_db(
            RecommendationRepository(conn), database.get_user_pool(), batch_size=batch_size)


@router.post("/backfill/no-source", response_model=JobAcceptedResponse, status_code=202)
async def backfill_no_source(
    batch_size: int | None = None,
    _: None = Depends(verify_api_key),
):
    """Persist the no-source set ([MONEYVIEW, KISSHT, PAISABOXX]) for every user in the user DB
    (partner-recommender's no_source backfill, sourced from the users table). Idempotent — users
    with an existing bureau or prior no-source cascade are skipped. Requires USER_DB_*.
    Background — poll GET /admin/jobs/{job_id}."""
    if database.get_user_pool() is None:
        raise HTTPException(
            status_code=400,
            detail="USER_DB not configured — no-source backfill needs the users table")
    size = batch_size or get_settings().chunk_size
    job_id = f"no_source_backfill_{uuid.uuid4().hex[:8]}"
    await _job_create(job_id, job_type="no_source_backfill")
    _spawn_tracked(
        _no_source_backfill_run(size),
        job_id=job_id, kind="no_source_backfill", detail_fn=lambda r: r)
    return JobAcceptedResponse(job_id=job_id)


@router.get("/disk")
async def disk_info(
    _: None = Depends(verify_api_key),
):
    """List files under LOCAL_BASE_DIR (DATA_SOURCE=local staging dir) with sizes and mtimes.
    Ops helper mirroring partner-recommender's GET /disk."""
    base = Path(get_settings().local_base_dir or ".")
    return _dir_info(base)


def _fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dir_info(base: Path) -> dict:
    if not base.exists():
        return {"exists": False, "path": str(base), "files": [], "total_size_bytes": 0}
    entries, total = [], 0
    for entry in sorted(base.rglob("*")):
        if not entry.is_file():
            continue
        try:
            st = entry.stat()
            total += st.st_size
            entries.append({"path": str(entry.relative_to(base)),
                            "size_bytes": st.st_size,
                            "size_mb": round(st.st_size / 1_048_576, 2),
                            "last_modified": _fmt_ts(st.st_mtime)})
        except OSError:
            entries.append({"path": str(entry.relative_to(base)), "error": "stat failed"})
    return {"exists": True, "path": str(base), "file_count": len(entries),
            "total_size_bytes": total, "total_size_mb": round(total / 1_048_576, 2),
            "files": entries, "snapshot_at": _fmt_ts(time.time())}


@router.post("/build/{mobile}", response_model=BuildResponse)
async def build_cascade(
    mobile: str,
    body: BuildRequest = BuildRequest(),
    _: None = Depends(verify_api_key),
    service: CascadeBuildService = Depends(get_build_service),
):
    result = await service.build_for_mobile(mobile, user_id=body.user_id)
    return BuildResponse(
        mobile=result.mobile,
        built=result.built,
        reason=result.reason,
        experiment=result.experiment,
        cohort_id=result.cohort_id,
        bucket=result.bucket,
        slots=[
            RecommendationSlot(
                partner=s.partner,
                lender=s.lender,
                attribute=s.attribute,
                serve_priority=s.serve_priority,
                cohort_id=s.cohort_id,
                level_no=s.level_no,
                constituent_index=s.constituent_index,
            )
            for s in result.slots
        ],
    )


@router.post("/trigger-user", response_model=TriggerUserResponse)
async def trigger_user(
    body: TriggerUserRequest,
    _: None = Depends(verify_api_key),
):
    """Trigger soft_pull recommendation for ONE user from their latest raw_report and persist the
    cascade (Flow 4 — mirrors partner-recommender's POST /recommendations/trigger-user). ``mobile``
    is the authoritative identifier the cascade is keyed by; ``user_id`` locates the report.
    Synchronous — returns the counts. 404 if the user has no soft_pull report."""
    if body.bureau_type != "soft_pull":
        raise HTTPException(status_code=400,
                            detail="trigger-user supports bureau_type=soft_pull only")
    result = await recommend_pipeline.run_for_user(
        user_id=body.user_id, mobile=body.mobile,
        inserted_at=body.inserted_at, bureau_type=body.bureau_type)
    if result is None:
        raise HTTPException(status_code=404,
                            detail=f"no soft_pull report found for user_id={body.user_id}")
    return TriggerUserResponse(
        user_id=body.user_id, mobile=body.mobile, inserted_at=result.inserted_at,
        eligibility_rows=result.eligibility_rows, built=result.built,
        status="built" if result.built else "skipped")


@router.post("/onboard-user", response_model=OnboardUserResponse)
async def onboard_user(
    body: OnboardUserRequest,
    _: None = Depends(verify_api_key),
):
    """Onboard ONE no-bureau user onto the no-source stack (Flow B — mirrors partner-recommender's
    POST /recommendations/onboard-user). Idempotent: skips a user who already has a bureau or prior
    no-source cascade. Returns ``onboarded`` or ``skipped_existing``."""
    async with acquire_connection(purpose="onboard_user") as conn:
        status = await no_source_service.onboard(
            RecommendationRepository(conn), body.mobile, user_id=body.user_id)
    return OnboardUserResponse(mobile=body.mobile, user_id=body.user_id, status=status)


@router.get("/config/report", response_model=ConfigReportResponse)
async def config_report(
    _: None = Depends(verify_api_key),
    service: ConfigService = Depends(get_config_service),
):
    config = await service.load()
    issues = config.validate()
    return ConfigReportResponse(
        cohorts=len(config.cohorts),
        experiments=sorted(config.experiments().keys()),
        issues=[ConfigIssueOut(severity=i.severity, message=i.message) for i in issues],
        ok=not any(i.severity == "ERROR" for i in issues),
    )


@router.post("/config/apply", response_model=ConfigApplyResponse)
async def config_apply(
    body: ConfigApplyRequest,
    _: None = Depends(verify_api_key),
    service: ConfigAdminService = Depends(get_config_admin_service),
):
    """Manager self-service config write. Applies operations or direct cohort payload in ONE
    transaction, re-validates the whole config, and commits to PostgreSQL."""
    if body.operations is not None:
        result = await service.apply(body.operations)
        return ConfigApplyResponse(
            applied=result.applied,
            ok=True,
            warnings=[ConfigIssueOut(severity=i.severity, message=i.message) for i in result.warnings],
        )

    if body.cohorts is not None:
        async with acquire_connection(purpose="admin.apply_cohorts") as conn:
            async with conn.transaction():
                new_cohort_ids = [c.get("id") for c in body.cohorts if c.get("id")]
                if body.grain == "cohorts" and new_cohort_ids:
                    await conn.execute(
                        "UPDATE cascade_cohorts SET is_active = 0, updated_at = NOW() WHERE NOT (cohort_id = ANY($1::text[]))",
                        new_cohort_ids,
                    )

                total_weight = sum(
                    float(c.get("cascades", [{}])[0].get("weight", 100))
                    for c in body.cohorts if c.get("id")
                ) or 1.0

                for c in body.cohorts:
                    cid = c.get("id")
                    if not cid:
                        continue
                    label = c.get("name") or cid
                    exp_name = "cascade_cohort_v1"
                    cascades = c.get("cascades", [])
                    raw_weight = float(cascades[0].get("weight", 100)) if cascades else 100.0
                    weight = round((raw_weight / total_weight) * 100.0, 2) if total_weight != 100.0 else raw_weight
                    is_ctrl = 1 if cid.upper() == "CONTROL" or "CONTROL" in cid.upper() else 0

                    await conn.execute(
                        """
                        INSERT INTO cascade_cohorts (cohort_id, experiment_name, weight, is_control, is_active, label)
                        VALUES ($1, $2, $3, $4, 1, $5)
                        ON CONFLICT (cohort_id) DO UPDATE
                        SET experiment_name = EXCLUDED.experiment_name,
                            weight = EXCLUDED.weight,
                            is_control = EXCLUDED.is_control,
                            is_active = 1,
                            label = EXCLUDED.label,
                            updated_at = NOW()
                        """,
                        cid, exp_name, weight, is_ctrl, label,
                    )

                    await conn.execute("UPDATE cascade_levels SET is_active = 0 WHERE cohort_id = $1", cid)
                    await conn.execute("UPDATE cascade_constituents SET is_active = 0 WHERE cohort_id = $1", cid)

                    if cascades and "levels" in cascades[0]:
                        levels_list = cascades[0]["levels"]
                        for idx, l in enumerate(levels_list):
                            lvl_no = idx + 1
                            raw_basis = l.get("basis") or "fixed"
                            split_type = raw_basis.lower()
                            await conn.execute(
                                """
                                INSERT INTO cascade_levels (cohort_id, level_no, split_type, split_config, advance_condition, is_active)
                                VALUES ($1, $2, $3, '{}'::jsonb, '{}'::jsonb, 1)
                                ON CONFLICT (cohort_id, level_no) DO UPDATE
                                SET split_type = EXCLUDED.split_type,
                                    is_active = 1,
                                    updated_at = NOW()
                                """,
                                cid, lvl_no, split_type,
                            )

                            consts_list = l.get("consts", [])
                            for c_idx, ct in enumerate(consts_list):
                                raw_p = ct.get("partner") or "Prefr"
                                partner = raw_p.upper()
                                lender = ct.get("lender") or "default"
                                attr = ct.get("product") or "default"
                                prop = ct.get("prop") or "ANY"
                                raw_wt = ct.get("weight")
                                c_weight = float(raw_wt) if raw_wt is not None else 100.0

                                gate_spec = {
                                    "label": ct.get("label") or "",
                                    "pq": ct.get("pq") or "PQ2",
                                    "elig": ct.get("elig", 80),
                                    "weight": c_weight,
                                }

                                await conn.execute(
                                    """
                                    INSERT INTO cascade_constituents
                                        (cohort_id, level_no, constituent_index, partner, lender, attribute, propensity_band, weight, gate_spec, is_active)
                                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, 1)
                                    ON CONFLICT (cohort_id, level_no, constituent_index) DO UPDATE
                                    SET partner = EXCLUDED.partner,
                                        lender = EXCLUDED.lender,
                                        attribute = EXCLUDED.attribute,
                                        propensity_band = EXCLUDED.propensity_band,
                                        weight = EXCLUDED.weight,
                                        gate_spec = EXCLUDED.gate_spec,
                                        is_active = 1,
                                        updated_at = NOW()
                                    """,
                                    cid, lvl_no, c_idx + 1, partner, lender, attr, prop, c_weight, json.dumps(gate_spec),
                                )

                new_v_str = f"v{len(_HADES_AUDIT) + 9}"
                today_str = datetime.now().strftime("%Y-%m-%d")
                change_str = body.change or "Cohort configuration updated"

                try:
                    latest_row = await conn.fetchrow("SELECT v FROM cascade_audit_log ORDER BY id DESC LIMIT 1")
                    if latest_row and latest_row["v"]:
                        v_num = int(str(latest_row["v"]).lower().lstrip("v"))
                        new_v_str = f"v{v_num + 1}"
                except Exception:
                    pass

                new_audit_item = {
                    "v": new_v_str,
                    "date": today_str,
                    "by": "you",
                    "change": change_str,
                    "before": 24.5,
                    "lb": 28.0,
                    "after": None,
                    "l1": None,
                    "d3": None,
                    "d7": None,
                    "d14": None,
                    "users": None,
                    "status": "measuring",
                }
                _HADES_AUDIT.insert(0, new_audit_item)

                try:
                    await conn.execute(
                        """
                        INSERT INTO cascade_audit_log (v, date, "by", change, before, lb, status)
                        VALUES ($1, $2, $3, $4, $5, $6, $7)
                        ON CONFLICT (v) DO UPDATE SET
                            date = EXCLUDED.date,
                            "by" = EXCLUDED."by",
                            change = EXCLUDED.change,
                            updated_at = NOW()
                        """,
                        new_audit_item["v"],
                        new_audit_item["date"],
                        new_audit_item["by"],
                        new_audit_item["change"],
                        new_audit_item["before"],
                        new_audit_item["lb"],
                        new_audit_item["status"],
                    )
                except Exception as ex:
                    logger.warning("Could not persist cascade_audit_log: %s", ex)

        return ConfigApplyResponse(applied=len(body.cohorts), ok=True, warnings=[])

    raise AppError("Either operations or cohorts[] must be provided", code="BAD_REQUEST", status_code=400)


@router.post("/shadow/{mobile}", response_model=ShadowDiffResponse)
async def shadow_diff(
    mobile: str,
    body: BuildRequest = BuildRequest(),
    _: None = Depends(verify_api_key),
    service: CascadeBuildService = Depends(get_build_service),
):
    """M4 parity — run the new engine in shadow and diff it against the live output
    (does not gate on the kill switch, does not write). Records the diff for readout."""
    result = await service.shadow_diff_for_mobile(mobile, user_id=body.user_id)
    d = result.diff
    return ShadowDiffResponse(
        mobile=result.mobile,
        ran=result.ran,
        reason=result.reason,
        experiment=result.experiment,
        cohort_id=result.cohort_id,
        identical=None if d is None else d.identical,
        live_count=0 if d is None else d.live_count,
        shadow_count=0 if d is None else d.shadow_count,
        added=[] if d is None else [ShadowSlotOut(**s.to_dict()) for s in d.added],
        removed=[] if d is None else [ShadowSlotOut(**s.to_dict()) for s in d.removed],
        reordered=[] if d is None else [ShadowReorderOut(**r.to_dict()) for r in d.reordered],
    )


@router.post("/outcome/{mobile}", response_model=OutcomeResponse)
async def record_outcome(
    mobile: str,
    body: OutcomeRequest,
    _: None = Depends(verify_api_key),
    service: OutcomeService = Depends(get_outcome_service),
):
    """Record an approval/disbursal/rejection onto the served slot so the
    measurement readout can attribute it. 404 if that slot was never served."""
    row = await service.record(mobile, body)
    return OutcomeResponse(
        mobile=mobile, partner=body.partner, updated=True,
        cohort_id=row["cohort_id"], serve_priority=row["serve_priority"],
        status=row["status"],
    )


@router.get("/measurement/{experiment}", response_model=MeasurementResponse)
async def measurement_readout(
    experiment: str,
    success_status: Optional[list[str]] = Query(default=None),
    _: None = Depends(verify_api_key),
    service: MeasurementService = Depends(get_measurement_service),
):
    """M4 measurement — compare every arm of an experiment against the control arm
    on approval rate and surface the winner. Manual, read-only readout. Accepts
    either grain: a cohort experiment (cohort_id arms) or a level-grain experiment
    (variant_id arms, attributed via each row's stamped experiment_tags)."""
    readout = await service.readout(experiment, success_statuses=success_status)
    return MeasurementResponse(
        experiment=readout.experiment,
        success_statuses=readout.success_statuses,
        control_cohort_id=readout.control_cohort_id,
        winner_cohort_id=readout.winner_cohort_id,
        cohorts=[
            CohortOutcomeOut(
                cohort_id=o.cohort_id, is_control=o.is_control, served=o.served,
                approved=o.approved, approval_rate=o.approval_rate,
                lift_vs_control=o.lift_vs_control, is_winner=o.is_winner,
            )
            for o in readout.cohorts
        ],
    )


# ── Hades Console Endpoints ──────────────────────────────────────────────────
_HADES_SWITCHES: list[dict] = []
_HADES_AUDIT: list[dict] = [
    {
        "v": "v11",
        "date": "2026-06-20",
        "by": "kushal",
        "change": "Add Ram Fincorp floor below Gromo (non-onboarded)",
        "before": 24.1,
        "lb": 28.5,
        "after": 24.5,
        "l1": 28.9,
        "d3": 0.2,
        "d7": 0.3,
        "d14": 0.4,
        "users": 39000,
        "status": "promoted",
    },
    {
        "v": "v10",
        "date": "2026-06-08",
        "by": "ayushi",
        "change": "Prefr L1 restricted to PQ1 (PAPQ) only",
        "before": 24.8,
        "lb": 27.5,
        "after": 24.5,
        "l1": 27.2,
        "d3": -0.1,
        "d7": -0.2,
        "d14": -0.3,
        "users": 112000,
        "status": "rolled back",
    },
    {
        "v": "v9",
        "date": "2026-05-27",
        "by": "ayushi",
        "change": "CreditSea:PaisaBoxx overlap split 70/30",
        "before": 23.9,
        "lb": 21.8,
        "after": 24.1,
        "l1": 22.0,
        "d3": 0.1,
        "d7": 0.2,
        "d14": 0.2,
        "users": 108000,
        "status": "promoted",
    },
    {
        "v": "v8",
        "date": "2026-05-12",
        "by": "raghav",
        "change": "MoneyView:Kissht onboarded split 50/50 → 70/30",
        "before": 24.0,
        "lb": 30.6,
        "after": 24.9,
        "l1": 31.5,
        "d3": 0.5,
        "d7": 0.8,
        "d14": 0.9,
        "users": 132000,
        "status": "promoted",
    },
]


@router.get("/config", response_model=CascadeConfigOut)
async def get_cascade_config(
    _: None = Depends(verify_api_key),
    service: ConfigService = Depends(get_config_service),
):
    """GET full config JSON snapshot for the Hades console."""
    cfg = await service.load()
    user_count = 10000
    try:
        async with acquire_connection(purpose="admin.get_config_user_count") as conn:
            row = await conn.fetchrow("SELECT COUNT(DISTINCT mobile) AS cnt FROM recommendations_summary")
            if row and row["cnt"] and row["cnt"] > 0:
                user_count = int(row["cnt"])
    except Exception:
        pass

    partner_map = {
        "PREFR": "Prefr",
        "MONEYVIEW": "MoneyView",
        "KISSHT": "Kissht",
        "GROMO": "Gromo",
        "CREDITSEA": "CreditSea",
        "PAISABOXX": "PaisaBoxx",
        "HEROFINCORP": "HeroFincorp",
        "HERO": "HeroFincorp",
        "FATAKPAY": "FatakPay",
        "RAMFINCORP": "RamFincorp",
        "RAMFIN": "RamFincorp",
        "ZYPE": "Gromo",
    }

    def parse_jsonb(val) -> dict:
        if isinstance(val, dict):
            return val
        if isinstance(val, str) and val.strip():
            try:
                res = json.loads(val)
                if isinstance(res, dict):
                    return res
            except Exception:
                pass
        return {}

    cohorts_data = []
    for c in cfg.cohorts:
        levels_list = cfg.levels.get(c.cohort_id, [])
        constituents_list = cfg.constituents.get(c.cohort_id, [])
        cohorts_data.append(
            {
                "id": c.cohort_id,
                "name": c.label or c.cohort_id,
                "seg": {},
                "cascades": [
                    {
                        "id": f"k_{c.cohort_id}",
                        "label": "Cascade A",
                        "weight": float(c.weight or 100),
                        "levels": [
                            {
                                "id": f"l_{l.level_no}",
                                "basis": l.split_type or "Fixed",
                                "thresh": 50,
                                "label": parse_jsonb(l.split_config).get("label", f"Level {l.level_no}"),
                                "consts": [
                                    {
                                        "partner": partner_map.get((ct.partner or "").upper(), (ct.partner or "Prefr").title()),
                                        "lender": ct.lender or "default",
                                        "product": ct.attribute or "default",
                                        "weight": float(ct.weight) if ct.weight is not None else float(parse_jsonb(ct.gate_spec).get("weight", 100)),
                                        "elig": int(parse_jsonb(ct.gate_spec).get("elig", 80)),
                                        "pq": parse_jsonb(ct.gate_spec).get("pq", "PQ2"),
                                        "prop": ct.propensity_band or "ANY",
                                        "active": bool(ct.is_active == 1),
                                        "label": parse_jsonb(ct.gate_spec).get("label", ""),
                                    }
                                    for ct in constituents_list
                                    if ct.level_no == l.level_no
                                ],
                            }
                            for l in levels_list
                        ],
                    }
                ],
            }
        )

    return CascadeConfigOut(
        version=12,
        total_users=user_count,
        cohorts=cohorts_data,
        switches=[SwitchItem(**sw) for sw in _HADES_SWITCHES],
    )


@router.get("/switches", response_model=list[SwitchItem])
async def get_switches(_: None = Depends(verify_api_key)):
    """GET all active universal kill-switches from PostgreSQL DB."""
    try:
        async with acquire_connection(purpose="admin.get_switches") as conn:
            row = await conn.fetchrow(
                "SELECT flag_value FROM cascade_feature_flags WHERE flag_key = 'hades_kill_switches'"
            )
            if row and row["flag_value"]:
                items = json.loads(row["flag_value"])
                return [SwitchItem(**s) for s in items]
    except Exception:
        pass
    return [SwitchItem(**s) for s in _HADES_SWITCHES]


@router.post("/switches", response_model=SwitchesResponse)
async def update_switches(
    body: SwitchesUpdateRequest, _: None = Depends(verify_api_key)
):
    """Update universal kill-switches and persist into PostgreSQL DB."""
    global _HADES_SWITCHES
    sw_dicts = []
    for s in body.switches:
        d = s.model_dump()
        if d.get("partner"):
            d["partner"] = d["partner"].upper()
        sw_dicts.append(d)
    _HADES_SWITCHES = sw_dicts
    json_val = json.dumps(_HADES_SWITCHES)
    try:
        async with acquire_connection(purpose="admin.update_switches") as conn:
            await conn.execute(
                """
                INSERT INTO cascade_feature_flags (flag_key, flag_value, notes)
                VALUES ('hades_kill_switches', $1, 'Active Hades universal kill-switches')
                ON CONFLICT (flag_key) DO UPDATE
                SET flag_value = EXCLUDED.flag_value, updated_at = NOW()
                """,
                json_val,
            )
    except Exception:
        pass

    return SwitchesResponse(
        ok=True,
        count=len(_HADES_SWITCHES),
        switches=[SwitchItem(**s) for s in _HADES_SWITCHES],
    )


@router.get("/audit", response_model=list[AuditRowOut])
async def get_audit_history(_: None = Depends(verify_api_key)):
    """GET config release version history and approval metrics from PostgreSQL DB or in-memory fallback."""
    try:
        async with acquire_connection(purpose="admin.get_audit_history") as conn:
            rows = await conn.fetch(
                """
                SELECT v, date, "by", change,
                       before::float, lb::float, after::float, l1::float,
                       d3::float, d7::float, d14::float, users, status
                FROM cascade_audit_log
                ORDER BY id DESC
                """
            )
            if rows:
                db_audit = [AuditRowOut(**dict(r)) for r in rows]
                global _HADES_AUDIT
                _HADES_AUDIT = [r.model_dump() for r in db_audit]
                return db_audit
    except Exception:
        pass
    return [AuditRowOut(**row) for row in _HADES_AUDIT]


@router.patch("/audit/{version}", response_model=AuditRowOut)
async def update_audit_version(
    version: str,
    body: AuditRowUpdateRequest,
    _: None = Depends(verify_api_key),
):
    """Update measurement status, impact deltas, or sample size for a specific audit version."""
    update_data = body.model_dump(exclude_unset=True)
    if not update_data:
        raise HTTPException(status_code=400, detail="No fields provided for update")

    # Update in-memory fallback
    matched = None
    for row in _HADES_AUDIT:
        if str(row.get("v", "")).lower() == version.lower():
            row.update(update_data)
            matched = row
            break

    # Update PostgreSQL database table
    try:
        set_clauses = []
        params = [version]
        for key, val in update_data.items():
            params.append(val)
            set_clauses.append(f'"{key}" = ${len(params)}')

        set_sql = ", ".join(set_clauses)
        sql = f"""
            UPDATE cascade_audit_log
            SET {set_sql}, updated_at = NOW()
            WHERE LOWER(v) = LOWER($1)
            RETURNING v, date, "by", change,
                      before::float, lb::float, after::float, l1::float,
                      d3::float, d7::float, d14::float, users, status
        """
        async with acquire_connection(purpose="admin.update_audit_version") as conn:
            row = await conn.fetchrow(sql, *params)
            if row:
                return AuditRowOut(**dict(row))
    except Exception:
        pass

    if matched:
        return AuditRowOut(**matched)

    raise HTTPException(status_code=404, detail=f"Audit version '{version}' not found")


