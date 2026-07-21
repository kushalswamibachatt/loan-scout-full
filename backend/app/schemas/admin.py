"""Pydantic DTOs for the admin API (build trigger + config report)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel

from app.schemas.recommendation import RecommendationSlot


class BuildRequest(BaseModel):
    user_id: Optional[str] = None       # hash entity; falls back to mobile when absent


class BuildResponse(BaseModel):
    mobile: str
    built: bool
    reason: Optional[str] = None
    experiment: Optional[str] = None
    cohort_id: Optional[str] = None
    bucket: Optional[int] = None
    slots: list[RecommendationSlot] = []


class RecommendRequest(BaseModel):
    inserted_at: str                              # bureau dump date, e.g. 2026-07-14
    bureau_type: str                              # soft_pull | scrub
    partner_filter: Optional[str] = None          # run only this partner (optional)
    wait: bool = False                            # true = run inline and return the result


class RecommendResponse(BaseModel):
    job_id: str
    batch_run_id: Optional[str] = None            # tags the eligibility_input rows this run wrote
    status: str                                   # accepted (background) | completed (wait=true)
    inserted_at: str
    bureau_type: str
    customers: Optional[int] = None               # populated when wait=true
    eligibility_rows: Optional[int] = None
    built: Optional[int] = None


class IngestRequest(BaseModel):
    """Bulk eligibility upload from a file → eligibility_input (+ optional cascade rebuild).

    mode=migration reads a partner_recommendations_v2-format TXT (tab-delimited); mode=papq
    reads a pre-approved-offer CSV/TXT. Provide exactly one of gcs_path / local_path.
    """
    mode: Optional[str] = None                    # migration | papq (path param wins; body value ignored)
    partner: Optional[str] = None                 # required for migration; optional for papq (else per-row)
    source: Optional[str] = None                  # eligibility_input.source tag; defaults to the mode
    gcs_path: Optional[str] = None                # 'bucket/folder/file.txt' or gs://...
    local_path: Optional[str] = None              # absolute path to a local CSV/TXT
    sep: Optional[str] = None                     # delimiter override (default: \t migration, , papq)
    build: bool = True                            # rebuild cascades for eligible mobiles after ingest
    wait: bool = False                            # true = run inline and return counts


class IngestResponse(BaseModel):
    job_id: str
    batch_run_id: Optional[str] = None            # tags the eligibility_input rows this run wrote
    status: str                                   # accepted (background) | completed (wait=true)
    mode: str
    partner: Optional[str] = None
    source: str
    eligibility_rows: Optional[int] = None        # populated when wait=true
    mobiles: Optional[int] = None
    built: Optional[int] = None


class JobStatusResponse(BaseModel):
    job_id: str
    job_type: str
    batch_run_id: Optional[str] = None
    inserted_at: Optional[str] = None
    status: str                                   # running | completed | failed
    progress_pct: int = 0
    current_step: Optional[str] = None
    detail: dict = {}                             # counts (customers / eligibility_rows / mobiles / built)
    error: Optional[str] = None                   # set when status=failed
    started_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class JobAcceptedResponse(BaseModel):
    """202 body for a background job (backfills, triggered jobs). Poll GET /admin/jobs/{job_id}."""
    job_id: str
    status: str = "accepted"


class JobCancelResponse(BaseModel):
    job_id: str
    status: str                                   # cancelling


class TriggerJobRequest(BaseModel):
    job_type: str                                 # stale_expiry


class UserIdBackfillRequest(BaseModel):
    mode: str                                     # mobile-fetch | backfill
    blob_path: Optional[str] = None               # CSV path (defaults per mode)
    page_size: Optional[int] = None


class PincodeBackfillRequest(BaseModel):
    partner: str
    sources: list[str]                            # soft_pull | scrub | papq
    pincode_inserted_at: Optional[str] = None     # RPT_ADDRESS date, required for scrub/papq


class SummaryMigrationRequest(BaseModel):
    batch_size: Optional[int] = None
    skip_existing: bool = True                    # skip mobiles already in recommendations_summary


class TriggerUserRequest(BaseModel):
    """Trigger soft_pull recommendation for one user from their latest raw_report (Flow 4).
    ``mobile`` is the authoritative identifier the cascade is keyed by; ``user_id`` locates the
    report in raw_report."""
    user_id: str
    mobile: str
    inserted_at: Optional[str] = None             # defaults to today (UTC)
    bureau_type: str = "soft_pull"                # trigger-user supports soft_pull only


class TriggerUserResponse(BaseModel):
    user_id: str
    mobile: str
    inserted_at: str
    eligibility_rows: int
    built: int
    status: str = "built"                         # built | skipped


class OnboardUserRequest(BaseModel):
    """Onboard one no-bureau user onto the no-source stack (Flow B)."""
    mobile: str
    user_id: Optional[str] = None


class OnboardUserResponse(BaseModel):
    mobile: str
    user_id: Optional[str] = None
    status: str                                   # onboarded | skipped_existing


class ConfigIssueOut(BaseModel):
    severity: str
    message: str


class ConfigReportResponse(BaseModel):
    cohorts: int
    experiments: list[str]
    issues: list[ConfigIssueOut]
    ok: bool                            # no ERROR-level issues


# ── M4 shadow-diff (parity before cutover) ───────────────────────────────────
class ShadowSlotOut(BaseModel):
    partner: str
    lender: Optional[str] = None
    attribute: Optional[str] = None
    serve_priority: int


class ShadowReorderOut(BaseModel):
    partner: str
    lender: Optional[str] = None
    attribute: Optional[str] = None
    live_priority: int
    shadow_priority: int


class ShadowDiffResponse(BaseModel):
    mobile: str
    ran: bool
    reason: Optional[str] = None
    experiment: Optional[str] = None
    cohort_id: Optional[str] = None
    identical: Optional[bool] = None    # None when ran is False
    live_count: int = 0
    shadow_count: int = 0
    added: list[ShadowSlotOut] = []     # new engine has, live lacks
    removed: list[ShadowSlotOut] = []   # live has, new engine lacks
    reordered: list[ShadowReorderOut] = []


# ── M4 measurement readout (approval-rate vs control) ────────────────────────
class CohortOutcomeOut(BaseModel):
    cohort_id: str
    is_control: bool
    served: int
    approved: int
    approval_rate: float
    lift_vs_control: Optional[float] = None
    is_winner: bool


class MeasurementResponse(BaseModel):
    experiment: str
    success_statuses: list[str]
    control_cohort_id: Optional[str] = None
    winner_cohort_id: Optional[str] = None
    cohorts: list[CohortOutcomeOut]


# ── Hades Console API Contracts ─────────────────────────────────────────────
class SwitchItem(BaseModel):
    id: str
    partner: str
    lender: Optional[str] = None
    product: Optional[str] = None
    prop: Optional[str] = None
    on: bool = True


class SwitchesUpdateRequest(BaseModel):
    switches: list[SwitchItem]


class SwitchesResponse(BaseModel):
    ok: bool = True
    count: int
    switches: list[SwitchItem] = []


class AuditRowOut(BaseModel):
    v: str
    date: str
    by: str
    change: str
    before: Optional[float] = None
    lb: Optional[float] = None
    after: Optional[float] = None
    l1: Optional[float] = None
    d3: Optional[float] = None
    d7: Optional[float] = None
    d14: Optional[float] = None
    users: Optional[int] = None
    status: str                         # measuring | promoted | rolled back


class AuditRowUpdateRequest(BaseModel):
    status: Optional[str] = None       # measuring | promoted | rolled back
    after: Optional[float] = None
    l1: Optional[float] = None
    d3: Optional[float] = None
    d7: Optional[float] = None
    d14: Optional[float] = None
    users: Optional[int] = None


class CascadeConfigOut(BaseModel):
    version: int = 12
    total_users: int = 10000
    cohorts: list[dict] = []
    switches: list[SwitchItem] = []


