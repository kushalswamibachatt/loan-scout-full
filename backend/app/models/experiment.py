"""Domain record for experiment_allotments (§6.6) — sticky (user, experiment) -> cohort."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ExperimentAllotment:
    user_id: str
    experiment_name: str
    cohort_id: str
    bucket: int | None
    created_at: datetime
