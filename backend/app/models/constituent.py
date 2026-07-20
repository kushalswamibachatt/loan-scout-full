"""Domain record for cascade_constituents (§6.3) — one (partner, lender, attribute) slot."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class Constituent:
    cohort_id: str
    level_no: int
    constituent_index: int
    partner: str
    lender: str | None
    attribute: str | None
    propensity_band: str | None
    weight: Decimal | None
    gate_spec: dict
    is_active: int
    created_at: datetime
    updated_at: datetime
