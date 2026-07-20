"""Cohort assigner — deterministic SHA-256 bucketing and arm selection.

Includes byte-parity vectors: the bucket values are hard-coded so any drift in the
key format / encoding / modulus (which would break parity with partner-recommender)
is caught immediately.
"""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.engine import assigner
from app.models.cohort import Cohort
from app.repositories.cohort_repository import CohortRepository
from app.services.cohort_assignment_service import CohortAssignmentService

NOW = datetime.now(timezone.utc)
EXP = "cascade_cohort_v1"

# Independently-computed SHA-256 buckets for "{id}:cascade_cohort_v1" — the parity contract.
PARITY_VECTORS = {1001: 12, 1002: 73, 1003: 8, 1004: 15, 1005: 83, 2007: 84}


def _cohort(cohort_id, weight, *, is_control=0, is_active=1, experiment=EXP):
    return Cohort(
        cohort_id=cohort_id,
        experiment_name=experiment,
        weight=Decimal(str(weight)),
        is_control=is_control,
        is_active=is_active,
        label=None,
        notes=None,
        created_at=NOW,
        updated_at=NOW,
    )


def _arms():
    # sorted-by-cohort_id order => COHORT_1[0-29], COHORT_2[30-49], CONTROL[50-99]
    return [
        _cohort("CONTROL", 50, is_control=1),
        _cohort("COHORT_1", 30),
        _cohort("COHORT_2", 20),
    ]


# ── bucket() ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("entity_id,expected", PARITY_VECTORS.items())
def test_bucket_parity_vectors(entity_id, expected):
    assert assigner.bucket(entity_id, EXP) == expected


def test_bucket_in_range():
    for i in range(500):
        assert 0 <= assigner.bucket(i, EXP) <= 99


def test_bucket_is_deterministic():
    assert assigner.bucket(1002, EXP) == assigner.bucket(1002, EXP) == 73


def test_bucket_differs_by_experiment():
    # same entity, different experiment salt -> independent bucket
    assert assigner.bucket(1002, EXP) != assigner.bucket(1002, "other_experiment")


def test_bucket_int_and_str_entity_match():
    assert assigner.bucket(1002, EXP) == assigner.bucket("1002", EXP)


# ── assign() ────────────────────────────────────────────────────────────────
def test_assign_maps_bucket_to_cohort():
    a = assigner.assign(1001, EXP, _arms())      # bucket 12 -> COHORT_1 (0-29)
    assert a is not None
    assert (a.cohort_id, a.bucket) == ("COHORT_1", 12)

    b = assigner.assign(1002, EXP, _arms())      # bucket 73 -> CONTROL (50-99)
    assert (b.cohort_id, b.bucket) == ("CONTROL", 73)


def test_assign_is_sticky():
    first = assigner.assign(2007, EXP, _arms())
    again = assigner.assign(2007, EXP, _arms())
    assert first == again
    assert first.cohort_id == "CONTROL"


def test_assign_order_independent_of_input_order():
    # shuffled input must not change the mapping (arms are sorted internally)
    arms = _arms()
    reversed_arms = list(reversed(arms))
    assert assigner.assign(1001, EXP, arms).cohort_id == assigner.assign(1001, EXP, reversed_arms).cohort_id


def test_assign_distribution_matches_weights():
    counts = {"CONTROL": 0, "COHORT_1": 0, "COHORT_2": 0}
    n = 5000
    for i in range(n):
        counts[assigner.assign(i, EXP, _arms()).cohort_id] += 1
    assert abs(counts["CONTROL"] / n - 0.50) < 0.03
    assert abs(counts["COHORT_1"] / n - 0.30) < 0.03
    assert abs(counts["COHORT_2"] / n - 0.20) < 0.03


def test_assign_skips_inactive_arms():
    arms = _arms() + [_cohort("COHORT_1", 30, is_active=0)]  # a duplicate, disabled
    a = assigner.assign(1001, EXP, arms)
    assert a.cohort_id == "COHORT_1"  # still the active one


def test_assign_returns_none_when_no_active_arms():
    assert assigner.assign(1001, EXP, [_cohort("X", 100, is_active=0)]) is None
    assert assigner.assign(1001, EXP, []) is None


def test_assign_falls_back_to_last_arm_when_weights_under_100():
    # weights sum to 40; buckets >= 40 fall past all ranges -> last arm (by id)
    arms = [_cohort("A", 20), _cohort("B", 20)]
    a = assigner.assign(1002, EXP, arms)   # bucket 73 > 40
    assert a.cohort_id == "B"


# ── service ─────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_service_loads_arms_and_assigns():
    conn = AsyncMock()
    conn.fetch.return_value = [
        {
            "cohort_id": c.cohort_id, "experiment_name": c.experiment_name,
            "weight": c.weight, "is_control": c.is_control, "is_active": c.is_active,
            "label": None, "notes": None, "created_at": NOW, "updated_at": NOW,
        }
        for c in _arms()
    ]
    service = CohortAssignmentService(CohortRepository(conn))
    result = await service.assign(1001, EXP)
    assert result.cohort_id == "COHORT_1"
    conn.fetch.assert_awaited_once()
