"""Outcome write-back service — stamps a served slot or 404s if none matched."""

from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.exceptions import NotFoundError
from app.schemas.outcome import OutcomeRequest
from app.services.outcome_service import OutcomeService


@pytest.mark.asyncio
async def test_records_outcome_and_returns_attribution():
    repo = AsyncMock()
    repo.record_outcome.return_value = {"cohort_id": "COHORT_1", "serve_priority": 2,
                                        "status": "APPROVED"}
    svc = OutcomeService(repo)
    row = await svc.record("9990003011", OutcomeRequest(
        partner="KISSHT", status="APPROVED", offer_amount=Decimal("50000")))
    assert row["cohort_id"] == "COHORT_1"
    kwargs = repo.record_outcome.await_args.kwargs
    assert kwargs["mobile"] == "9990003011"
    assert kwargs["partner"] == "KISSHT"
    assert kwargs["status"] == "APPROVED"
    assert kwargs["offer_amount"] == Decimal("50000")


@pytest.mark.asyncio
async def test_unserved_slot_raises_not_found():
    repo = AsyncMock()
    repo.record_outcome.return_value = None            # nothing matched
    svc = OutcomeService(repo)
    with pytest.raises(NotFoundError):
        await svc.record("9990003011", OutcomeRequest(partner="NOPE", status="APPROVED"))
