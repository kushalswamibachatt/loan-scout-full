"""Measurement readout — per-cohort approval rate vs the control arm."""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.engine.cascade_config import CascadeConfig
from app.exceptions import NotFoundError
from app.models.cohort import Cohort
from app.models.level_experiment import LevelExperimentVariant
from app.services.measurement_service import MeasurementService

NOW = datetime.now(timezone.utc)


def _cohort(cid, *, control=0, weight="50", experiment="cascade_cohort_v1"):
    return Cohort(cohort_id=cid, experiment_name=experiment, weight=Decimal(weight),
                  is_control=control, is_active=1, label=None, notes=None,
                  created_at=NOW, updated_at=NOW)


def _variant(vid, *, experiment, control=0, cohort="COHORT_1", level=2):
    return LevelExperimentVariant(
        cohort_id=cohort, level_no=level, variant_id=vid, experiment_name=experiment,
        weight=Decimal("50"), is_control=control, split_type="fixed", split_config={},
        is_active=1, created_at=NOW, updated_at=NOW)


def _service(cohorts, counts):
    config_service = AsyncMock()
    config_service.load.return_value = CascadeConfig(cohorts=cohorts)
    repo = AsyncMock()
    repo.approval_by_cohort.return_value = counts
    return MeasurementService(config_service, repo), repo


def _level_service(variants, counts, *, cohorts=None):
    config_service = AsyncMock()
    config_service.load.return_value = CascadeConfig(
        cohorts=cohorts or [],
        level_experiments={variants[0].cohort_id: variants},
    )
    repo = AsyncMock()
    repo.approval_by_level_variant.return_value = counts
    return MeasurementService(config_service, repo), repo


@pytest.mark.asyncio
async def test_unknown_experiment_raises():
    svc, _ = _service([_cohort("CONTROL", control=1)], {})
    with pytest.raises(NotFoundError):
        await svc.readout("does_not_exist")


@pytest.mark.asyncio
async def test_rates_lift_and_winner():
    cohorts = [_cohort("CONTROL", control=1), _cohort("COHORT_1")]
    counts = {"CONTROL": (100, 40), "COHORT_1": (100, 55)}   # 40% vs 55%
    svc, repo = _service(cohorts, counts)

    out = await svc.readout("cascade_cohort_v1")

    assert out.control_cohort_id == "CONTROL"
    assert out.winner_cohort_id == "COHORT_1"                 # higher approval rate
    by_id = {c.cohort_id: c for c in out.cohorts}
    assert by_id["CONTROL"].approval_rate == 0.40
    assert by_id["CONTROL"].lift_vs_control is None           # control has no self-lift
    assert by_id["COHORT_1"].approval_rate == 0.55
    assert round(by_id["COHORT_1"].lift_vs_control, 4) == 0.15
    assert by_id["COHORT_1"].is_winner is True
    # default success statuses passed through to the repo
    assert repo.approval_by_cohort.await_args.args[1] == ["APPROVED"]


@pytest.mark.asyncio
async def test_zero_served_cohort_never_wins_and_rate_is_zero():
    cohorts = [_cohort("CONTROL", control=1), _cohort("COHORT_1")]
    counts = {"CONTROL": (10, 3)}                             # COHORT_1 served nobody
    svc, _ = _service(cohorts, counts)
    out = await svc.readout("cascade_cohort_v1")
    by_id = {c.cohort_id: c for c in out.cohorts}
    assert by_id["COHORT_1"].served == 0
    assert by_id["COHORT_1"].approval_rate == 0.0
    assert out.winner_cohort_id == "CONTROL"                 # only cohort with traffic


@pytest.mark.asyncio
async def test_custom_success_statuses_forwarded():
    svc, repo = _service([_cohort("CONTROL", control=1)], {"CONTROL": (5, 5)})
    await svc.readout("cascade_cohort_v1", success_statuses=["APPROVED", "DISBURSED"])
    assert repo.approval_by_cohort.await_args.args[1] == ["APPROVED", "DISBURSED"]


# ── level-grain experiment readout (stamped experiment_tags) ─────────────────

@pytest.mark.asyncio
async def test_level_experiment_readout_rates_and_winner():
    variants = [_variant("MV_FIRST", experiment="l2_order_v1", control=1),
                _variant("KISSHT_FIRST", experiment="l2_order_v1")]
    counts = {"MV_FIRST": (80, 20), "KISSHT_FIRST": (80, 36)}   # 25% vs 45%
    svc, repo = _level_service(variants, counts)

    out = await svc.readout("l2_order_v1")

    assert out.experiment == "l2_order_v1"
    assert out.control_cohort_id == "MV_FIRST"                  # arm id holds variant id
    assert out.winner_cohort_id == "KISSHT_FIRST"
    by_id = {c.cohort_id: c for c in out.cohorts}
    assert by_id["MV_FIRST"].approval_rate == 0.25
    assert by_id["MV_FIRST"].lift_vs_control is None
    assert by_id["KISSHT_FIRST"].approval_rate == 0.45
    assert round(by_id["KISSHT_FIRST"].lift_vs_control, 4) == 0.20
    assert by_id["KISSHT_FIRST"].is_winner is True
    # routed to the level-variant query with the experiment name + default statuses
    assert repo.approval_by_level_variant.await_args.args[0] == "l2_order_v1"
    assert repo.approval_by_level_variant.await_args.args[1] == ["APPROVED"]
    repo.approval_by_cohort.assert_not_called()


@pytest.mark.asyncio
async def test_level_experiment_falls_through_when_not_a_cohort_experiment():
    # a cohort experiment and a level experiment coexist; the level name resolves
    # via the level path, not the cohort path.
    cohorts = [_cohort("CONTROL", control=1), _cohort("COHORT_1")]
    variants = [_variant("MV_FIRST", experiment="l2_order_v1", control=1),
                _variant("KISSHT_FIRST", experiment="l2_order_v1")]
    config_service = AsyncMock()
    config_service.load.return_value = CascadeConfig(
        cohorts=cohorts, level_experiments={"COHORT_1": variants})
    repo = AsyncMock()
    repo.approval_by_level_variant.return_value = {"MV_FIRST": (10, 1), "KISSHT_FIRST": (10, 2)}
    svc = MeasurementService(config_service, repo)

    out = await svc.readout("l2_order_v1")
    assert {c.cohort_id for c in out.cohorts} == {"MV_FIRST", "KISSHT_FIRST"}
    repo.approval_by_cohort.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_experiment_with_level_experiments_present_still_raises():
    variants = [_variant("MV_FIRST", experiment="l2_order_v1", control=1)]
    svc, _ = _level_service(variants, {})
    with pytest.raises(NotFoundError):
        await svc.readout("nope_v9")
