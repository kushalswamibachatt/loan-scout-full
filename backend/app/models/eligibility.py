"""Domain record for eligibility_input (§6.6) — append-only eligibility history.

Shape is carried from partner-recommender and reconciled exactly during the
eligibility-ingestion port; this is the Phase 0 placeholder.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class EligibilityInput:
    id: int
    mobile: str
    source: str | None
    payload: dict
    created_at: datetime
