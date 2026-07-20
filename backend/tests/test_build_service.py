"""Build orchestrator — flag gate, config-error abort, and the full happy path."""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.engine import assigner
from app.engine.cascade_config import CascadeConfig
from app.models.cohort import Cohort
from app.models.constituent import Constituent
from app.models.eligibility import EligibilityInput
from app.models.feature_flag import FeatureFlag
from app.models.level import CascadeLevel
from app.services.cascade_build_service import CascadeBuildService

NOW = datetime.now(timezone.utc)
MOBILE = "9990001002"


def _flag(value):
    return FeatureFlag(flag_key="cascade_model", flag_value=value, notes=None, updated_at=NOW)


def _rollout_flag(value):
    if value is None:
        return None
    return FeatureFlag(flag_key="cascade_rollout_pct", flag_value=value, notes=None, updated_at=NOW)


def _config():
    cohorts = [
        Cohort(cohort_id=c, experiment_name="cascade_cohort_v1", weight=Decimal(w),
               is_control=1 if c == "CONTROL" else 0, is_active=1, label=None,
               notes=None, created_at=NOW, updated_at=NOW)
        for c, w in [("CONTROL", "50"), ("COHORT_1", "30"), ("COHORT_2", "20")]
    ]
    levels, constituents = {}, {}
    for cid in ("CONTROL", "COHORT_1", "COHORT_2"):
        levels[cid] = [CascadeLevel(cohort_id=cid, level_no=1, split_type="fixed",
                                    split_config={}, advance_condition={}, max_constituents=None,
                                    is_active=1, created_at=NOW, updated_at=NOW)]
        constituents[cid] = [Constituent(cohort_id=cid, level_no=1, constituent_index=1,
                                         partner="MONEYVIEW", lender=None, attribute=None,
                                         propensity_band=None, weight=None,
                                         gate_spec={"pq": "any"}, is_active=1,
                                         created_at=NOW, updated_at=NOW)]
    return CascadeConfig(cohorts=cohorts, levels=levels, constituents=constituents)


def _service(*, flag="cohort_level", rollout="100", config=None, eligibility=None,
             propensity_config=None):
    flags = AsyncMock()

    def _get(key):
        return _rollout_flag(rollout) if key == "cascade_rollout_pct" else _flag(flag)

    flags.get.side_effect = _get
    config_service = AsyncMock()
    config_service.load.return_value = config or _config()
    eligibility_repo = AsyncMock()
    eligibility_repo.list_by_mobile.return_value = eligibility if eligibility is not None else [
        EligibilityInput(id=1, mobile=MOBILE, source="seed",
                         payload={"partner": "MONEYVIEW", "pq": "PQ1"}, created_at=NOW),
    ]
    experiments = AsyncMock()
    recommendations = AsyncMock()
    propensity = AsyncMock()
    propensity.get_active.return_value = propensity_config      # None → default cutoff
    svc = CascadeBuildService(
        flag_repo=flags, config_service=config_service,
        eligibility_repo=eligibility_repo, experiment_repo=experiments,
        recommendation_repo=recommendations, propensity_repo=propensity,
    )
    return svc, experiments, recommendations, propensity


@pytest.mark.asyncio
async def test_dormant_flag_skips_build():
    svc, experiments, recommendations, _ = _service(flag="flat")
    result = await svc.build_for_mobile(MOBILE, user_id="1002")
    assert result.built is False and "dormant" in result.reason
    experiments.record.assert_not_awaited()
    recommendations.replace_for_mobile.assert_not_awaited()


# ── gradual rollout (M5/M6) ──────────────────────────────────────────────────
from app.services.cascade_build_service import ROLLOUT_SALT


@pytest.mark.asyncio
async def test_rollout_excludes_user_at_or_above_percentage():
    # a user whose rollout bucket == pct is NOT served (inclusion is bucket < pct)
    uid = "1002"
    b = assigner.bucket(uid, ROLLOUT_SALT)
    svc, experiments, recommendations, _ = _service(rollout=str(b))
    result = await svc.build_for_mobile(MOBILE, user_id=uid)
    assert result.built is False and "not in rollout" in result.reason
    experiments.record.assert_not_awaited()
    recommendations.replace_for_mobile.assert_not_awaited()


@pytest.mark.asyncio
async def test_rollout_includes_user_below_percentage():
    # bumping the percentage by one past the user's bucket lets them in (monotonic ramp)
    uid = "1002"
    b = assigner.bucket(uid, ROLLOUT_SALT)
    svc, _, recommendations, _ = _service(rollout=str(b + 1))
    result = await svc.build_for_mobile(MOBILE, user_id=uid)
    assert result.built is True
    recommendations.replace_for_mobile.assert_awaited_once()


@pytest.mark.asyncio
async def test_rollout_zero_serves_nobody():
    svc, _, recommendations, _ = _service(rollout="0")
    result = await svc.build_for_mobile(MOBILE, user_id="1002")
    assert result.built is False and "not in rollout" in result.reason
    recommendations.replace_for_mobile.assert_not_awaited()


@pytest.mark.asyncio
async def test_rollout_missing_flag_defaults_to_full():
    # no cascade_rollout_pct flag → treated as 100% (backward compatible)
    svc, _, recommendations, _ = _service(rollout=None)
    result = await svc.build_for_mobile(MOBILE, user_id="1002")
    assert result.built is True
    recommendations.replace_for_mobile.assert_awaited_once()


@pytest.mark.asyncio
async def test_config_errors_abort_build():
    bad = CascadeConfig(cohorts=[Cohort(cohort_id="A", experiment_name="e",
                                        weight=Decimal("60"), is_control=1, is_active=1,
                                        label=None, notes=None, created_at=NOW, updated_at=NOW)])
    svc, _, recommendations, _ = _service(config=bad)
    result = await svc.build_for_mobile(MOBILE, user_id="1002")
    assert result.built is False and "config errors" in result.reason
    recommendations.replace_for_mobile.assert_not_awaited()


@pytest.mark.asyncio
async def test_happy_path_assigns_records_and_writes():
    svc, experiments, recommendations, propensity = _service()
    result = await svc.build_for_mobile(MOBILE, user_id="1002")

    assert result.built is True
    propensity.get_active.assert_awaited_once()               # thresholds loaded for the build
    assert result.experiment == "cascade_cohort_v1"
    assert result.cohort_id == "CONTROL"                      # bucket("1002:...") = 73 → 50-99
    assert result.bucket == 73
    assert [s.partner for s in result.slots] == ["MONEYVIEW"]

    experiments.record.assert_awaited_once()
    kwargs = experiments.record.await_args.kwargs
    assert (kwargs["user_id"], kwargs["cohort_id"], kwargs["bucket"]) == ("1002", "CONTROL", 73)

    recommendations.replace_for_mobile.assert_awaited_once()
    mobile_arg, slot_dicts = recommendations.replace_for_mobile.await_args.args
    assert mobile_arg == MOBILE
    assert slot_dicts[0]["partner"] == "MONEYVIEW" and slot_dicts[0]["serve_priority"] == 1


@pytest.mark.asyncio
async def test_entity_falls_back_to_mobile_when_no_user_id():
    svc, experiments, _, _ = _service()
    result = await svc.build_for_mobile(MOBILE, user_id=None)
    assert result.built is True
    assert experiments.record.await_args.kwargs["user_id"] == MOBILE


@pytest.mark.asyncio
async def test_no_eligibility_writes_empty_cascade():
    svc, _, recommendations, _ = _service(eligibility=[])
    result = await svc.build_for_mobile(MOBILE, user_id="1002")
    assert result.built is True and result.slots == []
    _, slot_dicts = recommendations.replace_for_mobile.await_args.args
    assert slot_dicts == []                                    # stale rows still cleared


@pytest.mark.asyncio
async def test_shadow_diff_computes_without_writing():
    # shadow ignores the kill switch (flag=flat), diffs new engine vs live rows,
    # records the diff, and never writes recommendations or allotments.
    flags = AsyncMock()
    flags.get.return_value = _flag("flat")               # dormant — shadow runs anyway
    config_service = AsyncMock()
    config_service.load.return_value = _config()
    eligibility_repo = AsyncMock()
    eligibility_repo.list_by_mobile.return_value = [
        EligibilityInput(id=1, mobile=MOBILE, source="seed",
                         payload={"partner": "MONEYVIEW", "pq": "PQ1"}, created_at=NOW),
    ]
    experiments = AsyncMock()
    recommendations = AsyncMock()
    recommendations.get_by_mobile.return_value = []      # nothing live yet → all added
    propensity = AsyncMock()
    propensity.get_active.return_value = None
    shadow_diffs = AsyncMock()
    svc = CascadeBuildService(
        flag_repo=flags, config_service=config_service,
        eligibility_repo=eligibility_repo, experiment_repo=experiments,
        recommendation_repo=recommendations, propensity_repo=propensity,
        shadow_diff_repo=shadow_diffs,
    )

    result = await svc.shadow_diff_for_mobile(MOBILE, user_id="1002")

    assert result.ran is True
    assert result.cohort_id == "CONTROL"                 # same assignment as the live build
    assert result.diff.identical is False
    assert [s.partner for s in result.diff.added] == ["MONEYVIEW"]
    shadow_diffs.record.assert_awaited_once()
    # shadow must not mutate live state
    recommendations.replace_for_mobile.assert_not_awaited()
    experiments.record.assert_not_awaited()


@pytest.mark.asyncio
async def test_shadow_diff_aborts_on_config_errors():
    bad = CascadeConfig(cohorts=[Cohort(cohort_id="A", experiment_name="e",
                                        weight=Decimal("60"), is_control=1, is_active=1,
                                        label=None, notes=None, created_at=NOW, updated_at=NOW)])
    svc, _, _, _ = _service(config=bad)
    result = await svc.shadow_diff_for_mobile(MOBILE, user_id="1002")
    assert result.ran is False and "config errors" in result.reason


@pytest.mark.asyncio
async def test_level_experiment_allotment_is_recorded():
    # a level experiment logs its OWN allotment (own name) alongside the cohort's
    from dataclasses import replace
    from app.models.level_experiment import LevelExperimentVariant
    variant = LevelExperimentVariant(
        cohort_id="CONTROL", level_no=1, variant_id="V1", experiment_name="l1_exp",
        weight=Decimal("100"), is_control=1, split_type="fixed", split_config={},
        is_active=1, created_at=NOW, updated_at=NOW)
    cfg = replace(_config(), level_experiments={"CONTROL": [variant]})
    svc, experiments, _, _ = _service(config=cfg)                # user 1002 → CONTROL
    await svc.build_for_mobile(MOBILE, user_id="1002")
    names = [c.kwargs["experiment_name"] for c in experiments.record.await_args_list]
    assert "cascade_cohort_v1" in names          # cohort allotment
    assert "l1_exp" in names                      # level-experiment allotment
