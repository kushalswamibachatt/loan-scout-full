"""jobs_audit row model — batch/job run status (shared with partner-recommender).

jobs_audit has no dedicated batch_run_id/error columns; loan-scout stores those (plus the
run counts) inside the free-text ``detail`` field as a JSON string, which the repository
parses into ``detail`` (a dict) on read.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Job:
    job_id: str
    job_type: str
    inserted_at: str | None
    bureau_type: str | None
    status: str                 # started | running | completed | failed
    progress_pct: int
    current_step: str | None
    detail: dict                # parsed from the detail TEXT: counts + batch_run_id + error
    started_at: datetime
    updated_at: datetime | None
    completed_at: datetime | None
