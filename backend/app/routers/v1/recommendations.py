"""Serve REST endpoints — thin controllers, delegate to RecommendationService.

- GET   /recommendations/{mobile}            — full ordered cascade (bureau or no-source).
- GET   /current-best-partner/{mobile}       — Flow 6.2: single best partner.
- PATCH /recommendations/status              — deprecated no-op (compatibility).
- PATCH /recommendations/bulk-status         — deprecated no-op (compatibility).

``current-best-partner`` is mounted on its own router (no ``/recommendations`` prefix) so it
stays at ``/api/v1/current-best-partner/{mobile}`` exactly as in partner-recommender.
"""

from fastapi import APIRouter, Depends, HTTPException

from app.dependencies import get_recommendation_service, verify_api_key
from app.schemas.recommendation import (
    CurrentBestPartnerResponse,
    RecommendationsResponse,
    StatusPatchResponse,
)
from app.services.recommendation_service import RecommendationService

router = APIRouter(prefix="/recommendations", tags=["recommendations"])
best_router = APIRouter(tags=["recommendations"])


@router.get("/{mobile}", response_model=RecommendationsResponse)
async def get_recommendations(
    mobile: str,
    user_id: str | None = None,     # hash entity for no-source A/B; falls back to mobile
    _: None = Depends(verify_api_key),
    service: RecommendationService = Depends(get_recommendation_service),
):
    return await service.get_recommendations(mobile, user_id=user_id)


@router.patch("/status", response_model=StatusPatchResponse)
async def patch_status(_: None = Depends(verify_api_key)):
    """Deprecated no-op (kept for caller compatibility with partner-recommender)."""
    return StatusPatchResponse()


@router.patch("/bulk-status", response_model=StatusPatchResponse)
async def patch_bulk_status(_: None = Depends(verify_api_key)):
    """Deprecated no-op (kept for caller compatibility with partner-recommender)."""
    return StatusPatchResponse()


@best_router.get("/current-best-partner/{mobile}", response_model=CurrentBestPartnerResponse)
async def get_current_best_partner(
    mobile: str,
    user_id: str | None = None,
    _: None = Depends(verify_api_key),
    service: RecommendationService = Depends(get_recommendation_service),
):
    slot = await service.get_current_best(mobile, user_id=user_id)
    if slot is None:
        raise HTTPException(status_code=404, detail=f"no partner available for {mobile}")
    return CurrentBestPartnerResponse(mobile=mobile, partner=slot.partner, slot=slot)
