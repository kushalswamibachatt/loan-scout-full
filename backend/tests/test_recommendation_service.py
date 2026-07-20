"""Serve-path integration — RecommendationService.get_recommendations.

The landing read has two branches:
  • bureau user  → has recommendations_summary rows → return them as-is.
  • no-source    → no rows → response-only no-source fallback (never a bare 404).
This is the behaviour a non-onboarded ("no_source") user actually hits at serve time.
"""

from unittest.mock import AsyncMock

import pytest

from app.services import no_source_service as ns
from app.services.recommendation_service import RecommendationService


@pytest.mark.asyncio
async def test_no_source_user_gets_fallback_when_no_rows():
    # repo returns NO rows → user is treated as no-source
    repo = AsyncMock()
    repo.get_by_mobile.return_value = []

    resp = await RecommendationService(repo).get_recommendations("9990001002", user_id="1002")

    partners = [s.partner for s in resp.slots]
    assert partners, "no-source user must still get an ordered partner list, never empty"
    # served set matches the no-source resolver exactly (MONEYVIEW/RAM_FINCORP/CREDITSEA/GROMO)
    assert partners == [s.partner for s in ns.resolve("9990001002", user_id="1002")]
    # KISSHT / PAISABOXX are never served to no-source users
    assert not (ns.DROPPED & set(partners))
    # every slot is tagged as the NO_SOURCE cohort (response-only, level 0)
    assert all(s.cohort_id == ns.NO_SOURCE_COHORT and s.level_no == 0 for s in resp.slots)
    # priorities are compact 1..N
    assert [s.serve_priority for s in resp.slots] == list(range(1, len(resp.slots) + 1))


@pytest.mark.asyncio
async def test_bureau_user_gets_persisted_rows_not_fallback():
    # repo returns real cascade rows → serve them, do NOT fall back to no-source
    row = {
        "mobile": "9990001002", "partner": "KISSHT", "lender": None, "attribute": None,
        "serve_priority": 1, "cohort_id": "COHORT_1", "level_no": 1, "constituent_index": 0,
        "status": "SERVED", "offer_amount": None, "meta": {},
    }
    repo = AsyncMock()
    repo.get_by_mobile.return_value = [row]

    resp = await RecommendationService(repo).get_recommendations("9990001002")

    assert [s.partner for s in resp.slots] == ["KISSHT"]      # KISSHT allowed for bureau users
    assert resp.slots[0].cohort_id == "COHORT_1"             # real cohort, not NO_SOURCE


def _ns_row(partner, prio, cohort="NO_SOURCE"):
    return {
        "mobile": "9990001002", "partner": partner, "lender": None, "attribute": None,
        "serve_priority": prio, "cohort_id": cohort, "level_no": 0, "constituent_index": prio,
        "status": "SERVED", "offer_amount": None, "meta": {},
    }


@pytest.mark.asyncio
async def test_persisted_no_source_rows_serve_computed_set_not_kissht_paisaboxx():
    # the WRITTEN set [MV, KISSHT, PAISABOXX] is persisted, but serve computes the SERVED set:
    # MONEYVIEW + injected RAM/CS/GROMO — KISSHT/PAISABOXX are dropped at serve.
    repo = AsyncMock()
    repo.get_by_mobile.return_value = [
        _ns_row("MONEYVIEW", 1), _ns_row("KISSHT", 2), _ns_row("PAISABOXX", 3),
    ]
    resp = await RecommendationService(repo).get_recommendations("9990001002", user_id="1002")
    partners = [s.partner for s in resp.slots]
    assert "KISSHT" not in partners and "PAISABOXX" not in partners
    assert set(partners) == {"MONEYVIEW", "RAM_FINCORP", "CREDITSEA", "GROMO"}
    assert all(s.cohort_id == ns.NO_SOURCE_COHORT for s in resp.slots)


@pytest.mark.asyncio
async def test_bureau_supersedes_persisted_no_source_rows():
    # both a bureau row and leftover no-source rows exist → bureau wins (self-clearing).
    repo = AsyncMock()
    repo.get_by_mobile.return_value = [
        _ns_row("KISSHT", 1, cohort="COHORT_1"),   # bureau
        _ns_row("MONEYVIEW", 1),                    # no_source leftover
    ]
    resp = await RecommendationService(repo).get_recommendations("9990001002")
    assert [s.partner for s in resp.slots] == ["KISSHT"]
    assert resp.slots[0].cohort_id == "COHORT_1"


@pytest.mark.asyncio
async def test_no_source_current_best_is_first_fallback_slot():
    repo = AsyncMock()
    repo.top_slot_for_mobile.return_value = None             # no persisted top slot → no-source
    repo.get_by_mobile.return_value = []

    slot = await RecommendationService(repo).get_current_best("9990001002", user_id="1002")

    assert slot is not None
    assert slot.cohort_id == ns.NO_SOURCE_COHORT
    assert slot.partner == ns.resolve("9990001002", user_id="1002")[0].partner
