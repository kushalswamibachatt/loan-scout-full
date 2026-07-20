"""Outcome write-back service — records a served slot's result for measurement.

Thin: resolve the served slot by identity, stamp status/offer_amount/meta. Raises
NotFoundError when the (mobile, partner, lender, attribute) slot was never served —
you can't have an outcome for something the user was never shown.
"""

from __future__ import annotations

from app.exceptions import NotFoundError
from app.repositories.recommendation_repository import RecommendationRepository
from app.schemas.outcome import OutcomeRequest


class OutcomeService:
    def __init__(self, repo: RecommendationRepository) -> None:
        self._repo = repo

    async def record(self, mobile: str, req: OutcomeRequest) -> dict:
        row = await self._repo.record_outcome(
            mobile=mobile, partner=req.partner, lender=req.lender,
            attribute=req.attribute, status=req.status,
            offer_amount=req.offer_amount, meta=req.meta,
        )
        if row is None:
            raise NotFoundError(
                f"No served slot for mobile={mobile} partner={req.partner} "
                f"(lender={req.lender}, attribute={req.attribute})"
            )
        return row
