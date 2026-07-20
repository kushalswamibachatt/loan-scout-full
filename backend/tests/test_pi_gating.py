"""Phase 2 — PI serve-time rejection gating + mapping fallback.

pi_gating queries the partner-integrations DB; here the PI pool is faked. Also covers the
RecommendationService serve flow: gated bureau rows → mapping fallback → no-source.
"""

from unittest.mock import AsyncMock

import pytest

from app.services import no_source_service as ns
from app.services import pi_gating
from app.services.recommendation_service import PI_MAPPING_COHORT, RecommendationService


# ── fake PI pool ──────────────────────────────────────────────────────────────
class _FakeConn:
    def __init__(self, fetch_rows, fetchval_result):
        self._fetch_rows = fetch_rows
        self._fetchval_result = fetchval_result

    async def fetch(self, sql, *params):
        return self._fetch_rows

    async def fetchval(self, sql, *params):
        return self._fetchval_result


class _FakePIPool:
    def __init__(self, fetch_rows=None, fetchval_result=None):
        self._conn = _FakeConn(fetch_rows or [], fetchval_result)

    def acquire(self):
        conn = self._conn

        class _Acquire:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False

        return _Acquire()


def _row(partner, prio, cohort="COHORT_1"):
    return {
        "mobile": "9990001002", "partner": partner, "lender": None, "attribute": None,
        "serve_priority": prio, "cohort_id": cohort, "level_no": 1, "constituent_index": 0,
        "status": "SERVED", "offer_amount": None, "meta": {},
    }


# ── pi_gating unit tests ──────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_rejected_partners_only_rejection_statuses():
    pool = _FakePIPool(fetch_rows=[
        {"partner": "KISSHT", "loan_status": "REJECTED_DUE_TO_INELIGIBLITY"},
        {"partner": "MONEYVIEW", "loan_status": "APPROVED"},
    ])
    out = await pi_gating.rejected_partners(pool, "123", ["KISSHT", "MONEYVIEW"])
    assert out == {"KISSHT"}


@pytest.mark.asyncio
async def test_rejected_partners_noops_without_pool_or_userid():
    assert await pi_gating.rejected_partners(None, "123", ["KISSHT"]) == set()
    assert await pi_gating.rejected_partners(_FakePIPool(), None, ["KISSHT"]) == set()
    assert await pi_gating.rejected_partners(_FakePIPool(), "abc", ["KISSHT"]) == set()  # non-numeric
    assert await pi_gating.rejected_partners(_FakePIPool(), "123", []) == set()


@pytest.mark.asyncio
async def test_prefr_stuck_and_mapping():
    assert await pi_gating.has_prefr_stuck_application(_FakePIPool(fetchval_result=1), "123") is True
    assert await pi_gating.has_prefr_stuck_application(_FakePIPool(fetchval_result=None), "123") is False
    assert await pi_gating.has_prefr_stuck_application(None, "123") is False
    assert await pi_gating.current_best_partner_mapping(_FakePIPool(fetchval_result="GROMO"), "1") == "GROMO"
    assert await pi_gating.current_best_partner_mapping(None, "1") is None


@pytest.mark.asyncio
async def test_apply_gating_combines_rejection_and_prefr_stuck():
    # no explicit rejections, but PREFR is stuck → PREFR dropped
    pool = _FakePIPool(fetch_rows=[], fetchval_result=1)
    drop = await pi_gating.apply_gating(pool, "123", ["PREFR", "MONEYVIEW"])
    assert drop == {"PREFR"}


# ── serve flow ────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_serve_drops_rejected_partner():
    repo = AsyncMock()
    repo.get_by_mobile.return_value = [_row("KISSHT", 1), _row("MONEYVIEW", 2)]
    pool = _FakePIPool(fetch_rows=[{"partner": "KISSHT", "loan_status": "REJECTED_DUE_TO_APPLICATION_FAILURE"}])

    resp = await RecommendationService(repo, pi_pool=pool).get_recommendations("9990001002", user_id="123")
    assert [s.partner for s in resp.slots] == ["MONEYVIEW"]   # KISSHT gated out


@pytest.mark.asyncio
async def test_serve_all_gated_falls_back_to_mapping():
    repo = AsyncMock()
    repo.get_by_mobile.return_value = [_row("KISSHT", 1)]
    pool = _FakePIPool(
        fetch_rows=[{"partner": "KISSHT", "loan_status": "REJECTED_DUE_TO_INELIGIBLITY"}],
        fetchval_result="GROMO",   # mapping fallback partner
    )
    resp = await RecommendationService(repo, pi_pool=pool).get_recommendations("9990001002", user_id="123")
    assert [s.partner for s in resp.slots] == ["GROMO"]
    assert resp.slots[0].cohort_id == PI_MAPPING_COHORT


@pytest.mark.asyncio
async def test_serve_all_gated_no_mapping_falls_back_to_no_source():
    repo = AsyncMock()
    repo.get_by_mobile.return_value = [_row("KISSHT", 1)]
    pool = _FakePIPool(
        fetch_rows=[{"partner": "KISSHT", "loan_status": "REJECTED_DUE_TO_INELIGIBLITY"}],
        fetchval_result=None,      # no mapping
    )
    resp = await RecommendationService(repo, pi_pool=pool).get_recommendations("9990001002", user_id="123")
    assert [s.partner for s in resp.slots] == [s.partner for s in ns.resolve("9990001002", "123")]
    assert all(s.cohort_id == ns.NO_SOURCE_COHORT for s in resp.slots)


@pytest.mark.asyncio
async def test_current_best_skips_rejected_top():
    repo = AsyncMock()
    repo.get_by_mobile.return_value = [_row("KISSHT", 1), _row("MONEYVIEW", 2)]
    pool = _FakePIPool(fetch_rows=[{"partner": "KISSHT", "loan_status": "REJECTED_DUE_TO_INELIGIBLITY"}])

    slot = await RecommendationService(repo, pi_pool=pool).get_current_best("9990001002", user_id="123")
    assert slot is not None and slot.partner == "MONEYVIEW"   # top KISSHT gated → next survivor
