"""Pydantic DTOs for the serve API (reads recommendations_summary, §6.5)."""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

from pydantic import BaseModel


class RecommendationSlot(BaseModel):
    partner: str
    lender: Optional[str] = None
    attribute: Optional[str] = None
    serve_priority: int
    cohort_id: str
    level_no: int
    constituent_index: int
    status: Optional[str] = None
    offer_amount: Optional[Decimal] = None

    model_config = {"from_attributes": True}


class RecommendationsResponse(BaseModel):
    mobile: str
    slots: list[RecommendationSlot]


class CurrentBestPartnerResponse(BaseModel):
    """Flow 6.2 — single best partner for a mobile (NbfcPartnerClassifier)."""
    mobile: str
    partner: Optional[str] = None            # None only if even the no-source fallback is empty
    slot: Optional[RecommendationSlot] = None


class StatusPatchResponse(BaseModel):
    """Deprecated no-op compatibility response for PATCH status endpoints."""
    updated: int = 0
    deprecated: bool = True
    message: str = (
        "status patch is a no-op in the cascade read model; served-slot status is "
        "driven by POST /admin/outcome/{mobile} and the stale-expiry sweep."
    )
