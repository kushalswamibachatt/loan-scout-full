"""Split resolvers — deterministic ordering of a level's eligible constituents."""

from datetime import datetime, timezone
from decimal import Decimal

from app.engine import split
from app.models.constituent import Constituent
from app.models.level import CascadeLevel

NOW = datetime.now(timezone.utc)


def _level(split_type, *, max_constituents=None, split_config=None):
    return CascadeLevel(
        cohort_id="COHORT_1",
        level_no=2,
        split_type=split_type,
        split_config=split_config or {},
        advance_condition={"on": "reject_or_no_offer"},
        max_constituents=max_constituents,
        is_active=1,
        created_at=NOW,
        updated_at=NOW,
    )


def _con(index, partner, *, weight=None, band=None, attribute=None):
    return Constituent(
        cohort_id="COHORT_1",
        level_no=2,
        constituent_index=index,
        partner=partner,
        lender=None,
        attribute=attribute,
        propensity_band=band,
        weight=None if weight is None else Decimal(str(weight)),
        gate_spec={},
        is_active=1,
        created_at=NOW,
        updated_at=NOW,
    )


def _mv_kissht(weight_mv=None, weight_ks=None):
    return [_con(1, "MONEYVIEW", weight=weight_mv), _con(2, "KISSHT", weight=weight_ks)]


def _partners(ordered):
    return [c.partner for c in ordered]


# ── fixed ────────────────────────────────────────────────────────────────────
def test_fixed_returns_index_order_regardless_of_input():
    cons = list(reversed(_mv_kissht()))          # input Kissht, MV
    out = split.resolve(_level("fixed"), cons, entity_id=1001)
    assert _partners(out) == ["MONEYVIEW", "KISSHT"]   # index order restored


def test_empty_input_returns_empty():
    assert split.resolve(_level("fixed"), [], entity_id=1) == []


# ── random ───────────────────────────────────────────────────────────────────
def test_random_is_a_permutation_and_sticky():
    cons = _mv_kissht()
    first = split.resolve(_level("random"), cons, entity_id=1001)
    again = split.resolve(_level("random"), cons, entity_id=1001)
    assert _partners(first) == _partners(again)                     # sticky
    assert set(_partners(first)) == {"MONEYVIEW", "KISSHT"}         # nothing dropped


def test_random_order_independent_of_input_order():
    a = split.resolve(_level("random"), _mv_kissht(), entity_id=1001)
    b = split.resolve(_level("random"), list(reversed(_mv_kissht())), entity_id=1001)
    assert _partners(a) == _partners(b)


def test_random_is_roughly_uniform():
    mv_first = 0
    n = 4000
    for i in range(n):
        out = split.resolve(_level("random"), _mv_kissht(), entity_id=i)
        if out[0].partner == "MONEYVIEW":
            mv_first += 1
    assert abs(mv_first / n - 0.50) < 0.03


# ── weighted ─────────────────────────────────────────────────────────────────
def test_weighted_first_position_matches_weights():
    mv_first = 0
    n = 4000
    for i in range(n):
        out = split.resolve(_level("weighted"), _mv_kissht(weight_mv=70, weight_ks=30), entity_id=i)
        if out[0].partner == "MONEYVIEW":
            mv_first += 1
    assert abs(mv_first / n - 0.70) < 0.03            # Efraimidis: P(first) = w/Σw


def test_weighted_is_sticky():
    cons = _mv_kissht(weight_mv=70, weight_ks=30)
    a = split.resolve(_level("weighted"), cons, entity_id=2007)
    b = split.resolve(_level("weighted"), cons, entity_id=2007)
    assert _partners(a) == _partners(b)


def test_weighted_missing_weight_falls_back_to_random():
    # one weight missing -> random (still a valid permutation, sticky)
    cons = _mv_kissht(weight_mv=70, weight_ks=None)
    out = split.resolve(_level("weighted"), cons, entity_id=1001)
    assert set(_partners(out)) == {"MONEYVIEW", "KISSHT"}


# ── propensity (selects by band, A10) + caps + unknown ───────────────────────
def _banded(index, partner, band, attribute=None):
    return _con(index, partner, band=band, attribute=attribute)


def _ctx(band, partner="PREFR"):
    from app.engine.context import EligibilityContext
    return EligibilityContext(partner_bands={partner: str(band).upper()} if band else {})


def test_propensity_gates_single_banded_slot():
    # L1-style: one Prefr slot requiring HIGH
    prefr = [_banded(1, "PREFR", "HIGH", attribute="P1")]
    assert _partners(split.resolve(_level("propensity"), prefr, 1001, ctx=_ctx("HIGH"))) == ["PREFR"]
    assert split.resolve(_level("propensity"), prefr, 1001, ctx=_ctx("LOW")) == []
    assert split.resolve(_level("propensity"), prefr, 1001, ctx=None) == []       # no band -> banded slot dropped


def test_propensity_selects_band_variant():
    # band -> attribute selection: P1 for HIGH users, P2 for LOW users
    variants = [_banded(1, "PREFR", "HIGH", "P1"), _banded(2, "PREFR", "LOW", "P2")]
    high = split.resolve(_level("propensity"), variants, 1001, ctx=_ctx("HIGH"))
    low = split.resolve(_level("propensity"), variants, 1001, ctx=_ctx("low"))    # case-insensitive
    assert [c.attribute for c in high] == ["P1"]
    assert [c.attribute for c in low] == ["P2"]


def test_propensity_null_band_applies_to_all():
    cons = [_banded(1, "PREFR", "HIGH"), _con(2, "MONEYVIEW")]                    # MV unbanded
    out = split.resolve(_level("propensity"), cons, 1001, ctx=_ctx("LOW"))
    assert _partners(out) == ["MONEYVIEW"]


def test_max_constituents_caps_result():
    three = [_con(1, "GROMO"), _con(2, "PREFR"), _con(3, "HERO")]
    out = split.resolve(_level("fixed", max_constituents=2), three, entity_id=1)
    assert _partners(out) == ["GROMO", "PREFR"]


def test_unknown_split_type_falls_back_to_fixed():
    out = split.resolve(_level("mystery"), list(reversed(_mv_kissht())), entity_id=1)
    assert _partners(out) == ["MONEYVIEW", "KISSHT"]


def test_fixed_honours_explicit_order():
    # split_config order overrides constituent_index — how a level experiment
    # reorders the same constituents (MV-first vs Kissht-first).
    lvl = _level("fixed", split_config={"order": [2, 1]})
    out = split.resolve(lvl, _mv_kissht(), entity_id=1)
    assert _partners(out) == ["KISSHT", "MONEYVIEW"]
