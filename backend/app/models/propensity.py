"""Domain record for propensity_config (§6.6) — active formula + thresholds/bands."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class PropensityConfig:
    config_id: str
    formula: dict
    thresholds: dict
    bands: dict
    is_active: int
    created_at: datetime
    updated_at: datetime
