"""Domain record for cascade_cohorts (§6.1) — one experiment arm."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class Cohort:
    cohort_id: str
    experiment_name: str
    weight: Decimal
    is_control: int
    is_active: int
    label: str | None
    notes: str | None
    created_at: datetime
    updated_at: datetime
