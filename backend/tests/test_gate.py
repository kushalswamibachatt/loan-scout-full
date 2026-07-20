"""Constituent eligibility gate — gate_spec evaluation against EligibilityContext."""

import pytest

from app.engine import gate
from app.engine.context import EligibilityContext


def _ctx():
    # The Cohort-1 walkthrough user: PQ1 for MV/Prefr, PQ2 Kissht, Gromo eligible for Zype only.
    return EligibilityContext(
        partner_pq={"MONEYVIEW": "PQ1", "KISSHT": "PQ2", "PREFR": "PQ1"},
        partner_lenders={"GROMO": frozenset({"ZYPE"})},
        partner_bands={"PREFR": "HIGH"},
    )


def test_empty_gate_always_passes():
    assert gate.passes(None, "MONEYVIEW", _ctx()) is True
    assert gate.passes({}, "GROMO", _ctx()) is True


def test_pq_any():
    assert gate.passes({"pq": "any"}, "MONEYVIEW", _ctx()) is True
    assert gate.passes({"pq": "any"}, "GROMO", _ctx()) is False   # Gromo has no PQ, only lenders


def test_pq_in():
    assert gate.passes({"pq_in": ["PQ1"]}, "MONEYVIEW", _ctx()) is True
    assert gate.passes({"pq_in": ["PQ1"]}, "KISSHT", _ctx()) is False        # Kissht is PQ2
    assert gate.passes({"pq_in": ["PQ1", "PQ2"]}, "KISSHT", _ctx()) is True


def test_pq_eq():
    assert gate.passes({"pq_eq": "PQ1"}, "PREFR", _ctx()) is True
    assert gate.passes({"pq_eq": "PQ1"}, "KISSHT", _ctx()) is False


def test_lender_case_insensitive():
    assert gate.passes({"lender": "zype"}, "GROMO", _ctx()) is True      # spec 'zype' vs eligible 'ZYPE'
    assert gate.passes({"lender": "RAMFIN"}, "GROMO", _ctx()) is False


def test_eligible_flag():
    assert gate.passes({"eligible": True}, "GROMO", _ctx()) is True
    assert gate.passes({"eligible": True}, "HERO_FINCORP", _ctx()) is False  # not in ctx at all
    assert gate.passes({"eligible": False}, "HERO_FINCORP", _ctx()) is True


def test_multiple_keys_are_anded():
    assert gate.passes({"pq_in": ["PQ1"], "eligible": True}, "MONEYVIEW", _ctx()) is True
    assert gate.passes({"pq_in": ["PQ2"], "eligible": True}, "MONEYVIEW", _ctx()) is False  # pq fails


def test_unknown_key_fails_closed():
    assert gate.passes({"and_propensity": "HIGH"}, "PREFR", _ctx()) is False
    assert gate.passes({"pq_in": ["PQ1"], "typo": 1}, "MONEYVIEW", _ctx()) is False


def test_cohort1_walkthrough_gates():
    """The §10 walkthrough: with this user, only Gromo|RamFin should be gated out."""
    ctx = _ctx()
    checks = [
        ("PREFR", {"pq_in": ["PQ1"]}, True),                 # L1
        ("MONEYVIEW", {"pq": "any"}, True),                  # L2
        ("KISSHT", {"pq": "any"}, True),                     # L2
        ("GROMO", {"lender": "zype"}, True),                 # L3 #1
        ("PREFR", {"pq_in": ["PQ1", "PQ2"]}, True),          # L3 #2
        ("GROMO", {"lender": "ramfin"}, False),              # L3 #3 -> dropped
    ]
    for partner, spec, expected in checks:
        assert gate.passes(spec, partner, ctx) is expected


def test_context_is_eligible_helper():
    ctx = _ctx()
    assert ctx.is_eligible("MONEYVIEW") is True     # has PQ
    assert ctx.is_eligible("GROMO") is True         # has a lender
    assert ctx.is_eligible("HERO_FINCORP") is False # neither
