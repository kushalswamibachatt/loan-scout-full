"""Domain record for recommendations_summary (§6.5) — one served, attributable slot."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class RecommendationRow:
    mobile: str
    partner: str
    lender: str | None
    attribute: str | None
    serve_priority: int
    cohort_id: str
    level_no: int
    constituent_index: int
    status: str | None
    offer_amount: Decimal | None
    meta: dict
    created_at: datetime
    updated_at: datetime
