"""Domain record for cascade_levels (§6.2) — one stage inside one cohort."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class CascadeLevel:
    cohort_id: str
    level_no: int
    split_type: str  # fixed | random | weighted | propensity
    split_config: dict
    advance_condition: dict
    max_constituents: int | None
    is_active: int
    created_at: datetime
    updated_at: datetime
