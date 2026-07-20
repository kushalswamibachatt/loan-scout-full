"""Config write-API — validate-before-commit and per-op dispatch."""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.engine.cascade_config import CascadeConfig
from app.exceptions import AppError, ConfigValidationError
from app.models.cohort import Cohort
from app.schemas.config_admin import ConfigOperation, LevelVariantIn
from app.services.config_admin_service import ConfigAdminService

NOW = datetime.now(timezone.utc)


class _Tx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False        # never swallow — let exceptions propagate (rollback)


class _Conn:
    def transaction(self):
        return _Tx()


def _cohort(cid, *, control=0, weight="100"):
    return Cohort(cohort_id=cid, experiment_name="cascade_cohort_v1", weight=Decimal(weight),
                  is_control=control, is_active=1, label=None, notes=None,
                  created_at=NOW, updated_at=NOW)


def _valid_config():
    # single experiment, weights sum to 100, one control -> no ERROR issues
    return CascadeConfig(cohorts=[_cohort("CONTROL", control=1, weight="60"),
                                  _cohort("COHORT_1", weight="40")])


def _invalid_config():
    # weights sum to 110 -> ERROR
    return CascadeConfig(cohorts=[_cohort("CONTROL", control=1, weight="60"),
                                  _cohort("COHORT_1", weight="50")])


def _service(config):
    conn = _Conn()
    config_service = AsyncMock()
    config_service.load.return_value = config
    cohorts = AsyncMock(); levels = AsyncMock()
    constituents = AsyncMock(); level_exp = AsyncMock()
    constituents.max_index.return_value = 2
    svc = ConfigAdminService(conn, config_service, cohorts, levels, constituents, level_exp)
    return svc, cohorts, levels, constituents, level_exp


@pytest.mark.asyncio
async def test_valid_batch_commits_and_returns_applied():
    svc, cohorts, *_ = _service(_valid_config())
    ops = [
        ConfigOperation(op="create_cohort", cohort_id="COHORT_1",
                        experiment_name="cascade_cohort_v1", weight=Decimal("40")),
        ConfigOperation(op="update_cohort", cohort_id="CONTROL", weight=Decimal("60")),
    ]
    result = await svc.apply(ops)
    assert result.applied == 2
    cohorts.insert.assert_awaited_once()
    cohorts.update.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_result_raises_and_rolls_back():
    svc, cohorts, *_ = _service(_invalid_config())
    ops = [ConfigOperation(op="create_cohort", cohort_id="COHORT_1",
                           experiment_name="cascade_cohort_v1", weight=Decimal("50"))]
    with pytest.raises(ConfigValidationError) as ei:
        await svc.apply(ops)
    # the mutation was attempted, but the error carries the blocking issue
    cohorts.insert.assert_awaited_once()
    assert any("sum to 110" in d["message"] for d in ei.value.details)


@pytest.mark.asyncio
async def test_unknown_op_is_400():
    svc, *_ = _service(_valid_config())
    with pytest.raises(AppError) as ei:
        await svc.apply([ConfigOperation(op="frobnicate")])
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_missing_required_field_is_400():
    svc, *_ = _service(_valid_config())
    # create_cohort without weight
    with pytest.raises(AppError) as ei:
        await svc.apply([ConfigOperation(op="create_cohort", cohort_id="X",
                                         experiment_name="e")])
    assert ei.value.status_code == 400 and "weight" in ei.value.message


@pytest.mark.asyncio
async def test_set_control_clears_then_sets():
    svc, cohorts, *_ = _service(_valid_config())
    await svc.apply([ConfigOperation(op="set_control",
                                     experiment_name="cascade_cohort_v1", cohort_id="COHORT_1")])
    cohorts.clear_control.assert_awaited_once_with("cascade_cohort_v1")
    cohorts.update.assert_awaited_once_with("COHORT_1", {"is_control": 1})


@pytest.mark.asyncio
async def test_move_constituent_appends_at_target_level():
    svc, _, _, constituents, _ = _service(_valid_config())
    await svc.apply([ConfigOperation(op="move_constituent", cohort_id="COHORT_1",
                                     level_no=3, constituent_index=2, to_level=2)])
    # max_index at target (2) + 1 => new index 3, level moved to 2
    constituents.update.assert_awaited_once_with(
        "COHORT_1", 3, 2, {"level_no": 2, "constituent_index": 3})


@pytest.mark.asyncio
async def test_add_constituent_auto_indexes():
    svc, _, _, constituents, _ = _service(_valid_config())
    await svc.apply([ConfigOperation(op="add_constituent", cohort_id="COHORT_1",
                                     level_no=2, partner="KISSHT", gate_spec={"pq": "any"})])
    # no explicit index -> max_index(2)+1 = 3
    kwargs = constituents.insert.await_args.kwargs
    assert kwargs["constituent_index"] == 3 and kwargs["partner"] == "KISSHT"


@pytest.mark.asyncio
async def test_set_level_experiment_replaces_then_upserts():
    svc, _, _, _, level_exp = _service(_valid_config())
    await svc.apply([ConfigOperation(
        op="set_level_experiment", cohort_id="COHORT_1", level_no=2,
        variants=[
            LevelVariantIn(variant_id="MV_FIRST", experiment_name="l2_order_v1",
                           weight=Decimal("50"), is_control=True, split_type="fixed",
                           split_config={"order": [1, 2]}),
            LevelVariantIn(variant_id="KISSHT_FIRST", experiment_name="l2_order_v1",
                           weight=Decimal("50"), split_type="fixed",
                           split_config={"order": [2, 1]}),
        ])])
    level_exp.deactivate_level.assert_awaited_once_with("COHORT_1", 2)
    assert level_exp.upsert.await_count == 2
