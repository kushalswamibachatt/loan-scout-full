"""Cascade engine + config validation — the §10 walkthrough end-to-end (in-memory)."""

from datetime import datetime, timezone
from decimal import Decimal

from app.engine import engine
from app.engine.cascade_config import CascadeConfig
from app.engine.context import EligibilityContext
from app.models.cohort import Cohort
from app.models.constituent import Constituent
from app.models.level import CascadeLevel
from app.models.partner_attribute import PartnerAttribute

NOW = datetime.now(timezone.utc)


def _cohort(cid, weight, control=0):
    return Cohort(cohort_id=cid, experiment_name="cascade_cohort_v1",
                  weight=Decimal(str(weight)), is_control=control, is_active=1,
                  label=None, notes=None, created_at=NOW, updated_at=NOW)


def _level(cid, no, split, max_n):
    return CascadeLevel(cohort_id=cid, level_no=no, split_type=split, split_config={},
                        advance_condition={"on": "reject_or_no_offer"},
                        max_constituents=max_n, is_active=1, created_at=NOW, updated_at=NOW)


def _con(cid, no, idx, partner, lender=None, attribute=None, band=None, weight=None, gate=None):
    return Constituent(cohort_id=cid, level_no=no, constituent_index=idx, partner=partner,
                       lender=lender, attribute=attribute, propensity_band=band,
                       weight=None if weight is None else Decimal(str(weight)),
                       gate_spec=gate or {}, is_active=1, created_at=NOW, updated_at=NOW)


def _attr(partner, attribute):
    return PartnerAttribute(partner=partner, attribute=attribute, config={},
                            label=None, is_active=1, created_at=NOW)


def _cohort1_config():
    """COHORT_1 from the seed: L1 propensity Prefr | L2 random MV,Kissht | L3 fixed."""
    cons = [
        _con("COHORT_1", 1, 1, "PREFR", attribute="P1", band="HIGH", gate={"pq_in": ["PQ1"]}),
        _con("COHORT_1", 2, 1, "MONEYVIEW", weight=50, gate={"pq": "any"}),
        _con("COHORT_1", 2, 2, "KISSHT", weight=50, gate={"pq": "any"}),
        _con("COHORT_1", 3, 1, "GROMO", lender="ZYPE", gate={"lender": "zype"}),
        _con("COHORT_1", 3, 2, "PREFR", attribute="P2", gate={"pq_in": ["PQ1", "PQ2"]}),
        _con("COHORT_1", 3, 3, "GROMO", lender="RAMFIN", gate={"lender": "ramfin"}),
    ]
    return CascadeConfig(
        cohorts=[_cohort("CONTROL", 50, control=1), _cohort("COHORT_1", 30), _cohort("COHORT_2", 20)],
        levels={"COHORT_1": [_level("COHORT_1", 1, "propensity", 1),
                             _level("COHORT_1", 2, "random", 2),
                             _level("COHORT_1", 3, "fixed", 3)]},
        constituents={"COHORT_1": cons},
        attributes=[_attr("PREFR", "P1"), _attr("PREFR", "P2")],
    )


def _walkthrough_ctx():
    return EligibilityContext(
        partner_pq={"PREFR": "PQ1", "MONEYVIEW": "PQ1", "KISSHT": "PQ2"},
        partner_lenders={"GROMO": frozenset({"ZYPE"})},
        partner_bands={"PREFR": "HIGH"},
    )


# ── the §10 walkthrough ──────────────────────────────────────────────────────
def test_walkthrough_user_1002():
    slots = engine.build("COHORT_1", _cohort1_config(), _walkthrough_ctx(), entity_id=1002)

    assert [s.serve_priority for s in slots] == [1, 2, 3, 4, 5]        # compact 1..N
    assert (slots[0].partner, slots[0].attribute, slots[0].level_no) == ("PREFR", "P1", 1)
    assert {slots[1].partner, slots[2].partner} == {"MONEYVIEW", "KISSHT"}   # L2, random order
    assert slots[1].level_no == slots[2].level_no == 2
    # L3 fixed: Gromo|Zype then Prefr|P2; Gromo|RamFin gated out (ineligible)
    assert (slots[3].partner, slots[3].lender, slots[3].level_no) == ("GROMO", "ZYPE", 3)
    assert (slots[4].partner, slots[4].attribute) == ("PREFR", "P2")
    assert all(s.cohort_id == "COHORT_1" for s in slots)


def test_build_is_sticky():
    cfg, ctx = _cohort1_config(), _walkthrough_ctx()
    a = engine.build("COHORT_1", cfg, ctx, entity_id=1002)
    b = engine.build("COHORT_1", cfg, ctx, entity_id=1002)
    assert a == b


def test_low_band_user_skips_l1_but_level_no_stays_stable():
    ctx = EligibilityContext(
        partner_pq={"PREFR": "PQ1", "MONEYVIEW": "PQ1", "KISSHT": "PQ2"},
        partner_lenders={"GROMO": frozenset({"ZYPE"})},
        partner_bands={"PREFR": "LOW"},
    )
    slots = engine.build("COHORT_1", _cohort1_config(), ctx, entity_id=1002)
    assert slots[0].serve_priority == 1
    assert slots[0].level_no == 2                      # L1 collapsed; label preserved
    assert slots[0].partner in {"MONEYVIEW", "KISSHT"}


def test_ineligible_everything_gives_empty_cascade():
    slots = engine.build("COHORT_1", _cohort1_config(), EligibilityContext(), entity_id=1)
    assert slots == []


def test_unknown_cohort_gives_empty_cascade():
    assert engine.build("NOPE", _cohort1_config(), _walkthrough_ctx(), 1) == []


# ── config validation ────────────────────────────────────────────────────────
def test_valid_config_has_no_errors():
    issues = _cohort1_config().validate()
    assert not [i for i in issues if i.severity == "ERROR"]


def test_weights_must_sum_to_100():
    cfg = CascadeConfig(cohorts=[_cohort("A", 60, control=1), _cohort("B", 30)])
    assert any("sum to 90" in i.message for i in cfg.validate() if i.severity == "ERROR")


def test_multiple_experiments_is_an_error():
    b = Cohort(cohort_id="B", experiment_name="other_exp", weight=Decimal("100"),
               is_control=0, is_active=1, label=None, notes=None, created_at=NOW, updated_at=NOW)
    cfg = CascadeConfig(cohorts=[_cohort("A", 100, control=1), b])
    assert any("multiple active experiments" in i.message for i in cfg.validate())
    assert cfg.single_experiment() is None


def test_unknown_attribute_reference_is_an_error():
    cfg = CascadeConfig(
        cohorts=[_cohort("A", 100, control=1)],
        levels={"A": [_level("A", 1, "fixed", None)]},
        constituents={"A": [_con("A", 1, 1, "PREFR", attribute="P9")]},
        attributes=[_attr("PREFR", "P1")],
    )
    assert any("PREFR/P9" in i.message for i in cfg.validate() if i.severity == "ERROR")


def test_missing_control_is_a_warning():
    cfg = CascadeConfig(cohorts=[_cohort("A", 100)])
    assert any(i.severity == "WARN" and "control" in i.message for i in cfg.validate())


# ── value rules moved from DB CHECK constraints → enforced in validate() ──────
def test_cohort_weight_out_of_range_is_an_error():
    # arms still sum to 100, but the individual weights fall outside [0, 100]
    cfg = CascadeConfig(cohorts=[_cohort("A", 120, control=1), _cohort("B", -20)])
    assert any("out of range" in i.message for i in cfg.validate() if i.severity == "ERROR")


def test_invalid_level_split_type_is_an_error():
    cfg = CascadeConfig(
        cohorts=[_cohort("A", 100, control=1)],
        levels={"A": [_level("A", 1, "bogus", None)]},
        constituents={"A": [_con("A", 1, 1, "MONEYVIEW")]},
    )
    assert any("invalid split_type" in i.message for i in cfg.validate() if i.severity == "ERROR")


def test_level_max_constituents_below_one_is_an_error():
    cfg = CascadeConfig(
        cohorts=[_cohort("A", 100, control=1)],
        levels={"A": [_level("A", 1, "fixed", 0)]},
        constituents={"A": [_con("A", 1, 1, "MONEYVIEW")]},
    )
    assert any("max_constituents=0 must be >= 1" in i.message
               for i in cfg.validate() if i.severity == "ERROR")


def test_constituent_index_below_one_is_an_error():
    cfg = CascadeConfig(
        cohorts=[_cohort("A", 100, control=1)],
        levels={"A": [_level("A", 1, "fixed", None)]},
        constituents={"A": [_con("A", 1, 0, "MONEYVIEW")]},
    )
    assert any("constituent_index 0 must be >= 1" in i.message
               for i in cfg.validate() if i.severity == "ERROR")


# ── dedupe: a constituent identity never repeats across levels (confirmed) ───
def _dup_config():
    """MONEYVIEW (same identity) configured at both L1 and L2."""
    return CascadeConfig(
        cohorts=[_cohort("A", 100, control=1)],
        levels={"A": [_level("A", 1, "fixed", None), _level("A", 2, "fixed", None)]},
        constituents={"A": [
            _con("A", 1, 1, "MONEYVIEW", gate={"pq": "any"}),
            _con("A", 2, 1, "MONEYVIEW", gate={"pq": "any"}),
            _con("A", 2, 2, "KISSHT", gate={"pq": "any"}),
        ]},
    )


def test_duplicate_identity_is_a_config_error():
    issues = _dup_config().validate()
    assert any(i.severity == "ERROR" and "duplicate constituent identity" in i.message
               for i in issues)


def test_engine_skips_duplicate_identity_defensively():
    ctx = EligibilityContext(partner_pq={"MONEYVIEW": "PQ1", "KISSHT": "PQ2"})
    slots = engine.build("A", _dup_config(), ctx, entity_id=1)
    assert [(s.partner, s.serve_priority) for s in slots] == [("MONEYVIEW", 1), ("KISSHT", 2)]


def test_same_partner_different_attribute_is_not_a_duplicate():
    # Prefr P1 @ L1 and Prefr P2 @ L3 are DIFFERENT identities — both must survive
    slots = engine.build("COHORT_1", _cohort1_config(), _walkthrough_ctx(), entity_id=1002)
    prefr = [(s.attribute, s.level_no) for s in slots if s.partner == "PREFR"]
    assert prefr == [("P1", 1), ("P2", 3)]


def test_engine_band_lookup_is_per_partner():
    # KISSHT banded HIGH at L2 must match KISSHT's band, not PREFR's
    cfg = CascadeConfig(
        cohorts=[_cohort("A", 100, control=1)],
        levels={"A": [_level("A", 1, "propensity", None)]},
        constituents={"A": [_con("A", 1, 1, "KISSHT", band="HIGH", gate={"pq": "any"})]},
    )
    ctx_match = EligibilityContext(partner_pq={"KISSHT": "PQ2"},
                                   partner_bands={"KISSHT": "HIGH", "PREFR": "LOW"})
    ctx_miss = EligibilityContext(partner_pq={"KISSHT": "PQ2"},
                                  partner_bands={"PREFR": "HIGH"})
    assert [s.partner for s in engine.build("A", cfg, ctx_match, 1)] == ["KISSHT"]
    assert engine.build("A", cfg, ctx_miss, 1) == []


# ── level-grain experiments (overlapping) ─────────────────────────────────────
def _l2_variant(vid, order, control=0):
    from app.models.level_experiment import LevelExperimentVariant
    return LevelExperimentVariant(
        cohort_id="COHORT_1", level_no=2, variant_id=vid, experiment_name="l2_order_v1",
        weight=Decimal("50"), is_control=control, split_type="fixed",
        split_config={"order": order}, is_active=1, created_at=NOW, updated_at=NOW)


def _cohort1_with_l2_experiment():
    from dataclasses import replace
    return replace(_cohort1_config(), level_experiments={"COHORT_1": [
        _l2_variant("MV_FIRST", [1, 2], control=1),
        _l2_variant("KISSHT_FIRST", [2, 1]),
    ]})


def test_level_experiment_overrides_l2_order():
    from app.engine import level_experiment
    cfg, ctx = _cohort1_with_l2_experiment(), _walkthrough_ctx()
    chosen, _ = level_experiment.resolve_variant(1002, cfg.level_experiments["COHORT_1"])
    l2 = [s.partner for s in engine.build("COHORT_1", cfg, ctx, entity_id=1002) if s.level_no == 2]
    assert l2 == (["MONEYVIEW", "KISSHT"] if chosen.variant_id == "MV_FIRST"
                  else ["KISSHT", "MONEYVIEW"])


def test_level_experiment_both_orders_reachable():
    cfg, ctx = _cohort1_with_l2_experiment(), _walkthrough_ctx()
    seen = set()
    for e in range(60):
        l2 = tuple(s.partner for s in engine.build("COHORT_1", cfg, ctx, entity_id=e)
                   if s.level_no == 2)
        seen.add(l2)
    assert ("MONEYVIEW", "KISSHT") in seen and ("KISSHT", "MONEYVIEW") in seen


def test_level_experiment_is_sticky():
    cfg, ctx = _cohort1_with_l2_experiment(), _walkthrough_ctx()
    assert engine.build("COHORT_1", cfg, ctx, 1002) == engine.build("COHORT_1", cfg, ctx, 1002)


def test_level_experiment_weights_must_sum_to_100():
    from dataclasses import replace
    bad = replace(_cohort1_config(),
                  level_experiments={"COHORT_1": [_l2_variant("A", [1, 2], control=1)]})  # 50 only
    assert any("sum to 50" in i.message for i in bad.validate() if i.severity == "ERROR")


def test_level_experiment_sharing_cohort_salt_warns():
    from dataclasses import replace
    from app.models.level_experiment import LevelExperimentVariant
    v = LevelExperimentVariant(
        cohort_id="COHORT_1", level_no=2, variant_id="A", experiment_name="cascade_cohort_v1",
        weight=Decimal("100"), is_control=1, split_type="fixed", split_config={},
        is_active=1, created_at=NOW, updated_at=NOW)
    cfg = replace(_cohort1_config(), level_experiments={"COHORT_1": [v]})
    assert any(i.severity == "WARN" and "salts must differ" in i.message for i in cfg.validate())
