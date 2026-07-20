"""DTOs for outcome write-back (POST /admin/outcome/{mobile}).

Records the result of a served slot (approved / disbursed / rejected) back onto
recommendations_summary so the measurement readout can attribute it to a cohort.
In production this is fed by the downstream lender-integration outcome events;
the HTTP endpoint is the manual/testable entry (mirrors the build trigger).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

from pydantic import BaseModel


class OutcomeRequest(BaseModel):
    partner: str
    lender: Optional[str] = None          # required only to disambiguate multi-lender partners
    attribute: Optional[str] = None       # required only to disambiguate multi-variant partners
    status: str                           # e.g. APPROVED / DISBURSED / REJECTED (APPROVED = default success)
    offer_amount: Optional[Decimal] = None
    meta: Optional[dict] = None           # shallow-merged into the slot's meta


class OutcomeResponse(BaseModel):
    mobile: str
    partner: str
    updated: bool
    cohort_id: Optional[str] = None       # attribution for the readout
    serve_priority: Optional[int] = None
    status: Optional[str] = None
