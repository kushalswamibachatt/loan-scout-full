"""Phase 0 — model construction and repository row->model mapping.

Repositories build domain records with ``Model(**dict(row))``, so these lock in
that the SELECT column lists match the dataclass fields exactly. asyncpg rows are
simulated with plain dicts (the JSONB codec is set at the connection layer).
"""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.models import Cohort, Constituent, CascadeLevel, RecommendationRow
from app.repositories.cohort_repository import CohortRepository
from app.repositories.constituent_repository import ConstituentRepository
from app.repositories.level_repository import LevelRepository
from app.repositories.recommendation_repository import RecommendationRepository

NOW = datetime.now(timezone.utc)


def _cohort_row(**over):
    row = {
        "cohort_id": "COHORT_1",
        "experiment_name": "cascade_cohort_v1",
        "weight": Decimal("30.00"),
        "is_control": 0,
        "is_active": 1,
        "label": "Arm 1",
        "notes": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    row.update(over)
    return row


def _level_row(**over):
    row = {
        "cohort_id": "COHORT_1",
        "level_no": 2,
        "split_type": "random",
        "split_config": {"seed": 7},
        "advance_condition": {"on": "reject_or_no_offer"},
        "max_constituents": 2,
        "is_active": 1,
        "created_at": NOW,
        "updated_at": NOW,
    }
    row.update(over)
    return row


def _constituent_row(**over):
    row = {
        "cohort_id": "COHORT_1",
        "level_no": 3,
        "constituent_index": 1,
        "partner": "GROMO",
        "lender": "ZYPE",
        "attribute": None,
        "propensity_band": None,
        "weight": Decimal("50.00"),
        "gate_spec": {"lender": "zype"},
        "is_active": 1,
        "created_at": NOW,
        "updated_at": NOW,
    }
    row.update(over)
    return row


def _reco_row(**over):
    row = {
        "mobile": "9999999999",
        "partner": "PREFR",
        "lender": None,
        "attribute": "P1",
        "serve_priority": 1,
        "cohort_id": "COHORT_1",
        "level_no": 1,
        "constituent_index": 1,
        "status": None,
        "offer_amount": None,
        "meta": {},
        "created_at": NOW,
        "updated_at": NOW,
    }
    row.update(over)
    return row


def test_models_construct_from_rows():
    assert Cohort(**_cohort_row()).experiment_name == "cascade_cohort_v1"
    assert CascadeLevel(**_level_row()).split_type == "random"
    c = Constituent(**_constituent_row())
    assert (c.partner, c.lender) == ("GROMO", "ZYPE")
    assert RecommendationRow(**_reco_row()).attribute == "P1"


@pytest.mark.asyncio
async def test_cohort_repository_maps_rows():
    conn = AsyncMock()
    conn.fetch.return_value = [_cohort_row(), _cohort_row(cohort_id="CONTROL", is_control=1)]
    cohorts = await CohortRepository(conn).list_active_by_experiment("cascade_cohort_v1")
    assert [c.cohort_id for c in cohorts] == ["COHORT_1", "CONTROL"]
    assert isinstance(cohorts[0], Cohort)


@pytest.mark.asyncio
async def test_level_and_constituent_repositories_map_rows():
    conn = AsyncMock()
    conn.fetch.return_value = [_level_row()]
    levels = await LevelRepository(conn).list_by_cohort("COHORT_1")
    assert levels[0].max_constituents == 2

    conn.fetch.return_value = [_constituent_row(), _constituent_row(constituent_index=2, lender="RAMFIN")]
    cons = await ConstituentRepository(conn).list_by_cohort("COHORT_1")
    assert [c.constituent_index for c in cons] == [1, 2]
    assert cons[1].lender == "RAMFIN"


@pytest.mark.asyncio
async def test_recommendation_repository_get_by_mobile_maps_rows():
    conn = AsyncMock()
    conn.fetch.return_value = [_reco_row(), _reco_row(partner="MONEYVIEW", serve_priority=2)]
    rows = await RecommendationRepository(conn).get_by_mobile("9999999999")
    assert [r.partner for r in rows] == ["PREFR", "MONEYVIEW"]
