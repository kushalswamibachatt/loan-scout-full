"""Level-grain experiment resolution — an independent, overlapping experiment."""

from datetime import datetime, timezone
from decimal import Decimal

from app.engine import assigner
from app.engine.cascade_config import CascadeConfig
from app.engine.level_experiment import allotments_for, resolve_variant
from app.models.cohort import Cohort
from app.models.level import CascadeLevel
from app.models.level_experiment import LevelExperimentVariant

NOW = datetime.now(timezone.utc)


def _variant(vid, weight, *, control=0, split="fixed", config=None, level_no=2, exp="l2_order_v1"):
    return LevelExperimentVariant(
        cohort_id="COHORT_1", level_no=level_no, variant_id=vid, experiment_name=exp,
        weight=Decimal(str(weight)), is_control=control, split_type=split,
        split_config=config or {}, is_active=1, created_at=NOW, updated_at=NOW,
    )


def _two():
    return [_variant("MV_FIRST", 50, control=1), _variant("KISSHT_FIRST", 50)]


# ── resolve_variant ───────────────────────────────────────────────────────────
def test_no_variants_returns_none():
    assert resolve_variant(1002, []) == (None, None)


def test_variant_is_sticky():
    a, _ = resolve_variant(1002, _two())
    b, _ = resolve_variant(1002, _two())
    assert a.variant_id == b.variant_id


def test_split_matches_weights():
    arms = [_variant("A", 70, control=1), _variant("B", 30)]
    a = sum(1 for i in range(4000) if resolve_variant(i, arms)[0].variant_id == "A")
    assert abs(a / 4000 - 0.70) < 0.03


def test_uses_its_own_salt_not_the_cohort_salt():
    # the level experiment buckets on ITS experiment_name — that's what makes it
    # independent (orthogonal) from the cohort experiment.
    vs_x = [_variant("A", 50, control=1, exp="expX"), _variant("B", 50, exp="expX")]
    vs_y = [_variant("A", 50, control=1, exp="expY"), _variant("B", 50, exp="expY")]
    assert resolve_variant(1002, vs_x)[1] == assigner.bucket(1002, "expX")
    assert resolve_variant(1002, vs_y)[1] == assigner.bucket(1002, "expY")


# ── allotments_for ────────────────────────────────────────────────────────────
def _config_with_experiment():
    cohort = Cohort(cohort_id="COHORT_1", experiment_name="cascade_cohort_v1",
                    weight=Decimal("100"), is_control=0, is_active=1, label=None,
                    notes=None, created_at=NOW, updated_at=NOW)
    level = CascadeLevel(cohort_id="COHORT_1", level_no=2, split_type="random",
                         split_config={}, advance_condition={}, max_constituents=None,
                         is_active=1, created_at=NOW, updated_at=NOW)
    return CascadeConfig(
        cohorts=[cohort], levels={"COHORT_1": [level]},
        level_experiments={"COHORT_1": _two()},
    )


def test_allotments_for_lists_level_experiment():
    allots = allotments_for(_config_with_experiment(), "COHORT_1", 1002)
    assert len(allots) == 1
    assert allots[0].experiment_name == "l2_order_v1"
    assert allots[0].variant_id in {"MV_FIRST", "KISSHT_FIRST"}
    assert allots[0].level_no == 2


def test_allotments_empty_when_no_level_experiments():
    cohort = Cohort(cohort_id="X", experiment_name="e", weight=Decimal("100"),
                    is_control=1, is_active=1, label=None, notes=None,
                    created_at=NOW, updated_at=NOW)
    level = CascadeLevel(cohort_id="X", level_no=1, split_type="fixed", split_config={},
                         advance_condition={}, max_constituents=None, is_active=1,
                         created_at=NOW, updated_at=NOW)
    cfg = CascadeConfig(cohorts=[cohort], levels={"X": [level]})
    assert allotments_for(cfg, "X", 1) == []
