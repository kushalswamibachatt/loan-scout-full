"""Constituent eligibility gate (§7 core component).

Evaluates a constituent's ``gate_spec`` against the user's EligibilityContext and
returns whether the slot is eligible to be shown. This runs FIRST at every level,
before any split ordering/selection.

Scope: this gate covers eligibility only — PQ tier and lender eligibility. Propensity
is handled separately (a constituent's ``propensity_band`` column + the propensity
split resolver), not here.

Supported gate_spec keys (all present keys are AND-ed):
    {}                        → always passes (no gate)
    {"pq": "any"}             → the user has any PQ for this partner
    {"pq_in": ["PQ1","PQ2"]}  → the user's PQ for this partner is in the set
    {"pq_eq": "PQ1"}          → the user's PQ for this partner equals the value
    {"lender": "zype"}        → the user is eligible for this lender (case-insensitive)
    {"eligible": true}        → the partner is eligible at all (PQ or ≥1 lender)

An unrecognised key fails closed (returns False + logs) — for an eligibility gate,
dropping a slot is safer than showing an offer the user does not qualify for.
"""

from __future__ import annotations

import logging

from app.engine.context import EligibilityContext

logger = logging.getLogger(__name__)

_SUPPORTED = {"pq", "pq_in", "pq_eq", "lender", "eligible"}


def passes(
    gate_spec: dict | None,
    partner: str,
    ctx: EligibilityContext,
    switches: list[dict] | None = None,
    lender: str | None = None,
    product: str | None = None,
    prop: str | None = None,
) -> bool:
    """True if ``partner``'s constituent is eligible under ``gate_spec`` and no active kill switch applies."""
    if switches:
        partner_upper = (partner or "").upper()
        for s in switches:
            sw_partner = (s.get("partner") or "").upper()
            if s.get("on", True) and sw_partner == partner_upper:
                s_lender = (s.get("lender") or "").upper() if s.get("lender") else None
                s_product = (s.get("product") or "").upper() if s.get("product") else None
                s_prop = (s.get("prop") or "").upper() if s.get("prop") else None
                cur_lender = (lender or "").upper() if lender else None
                cur_product = (product or "").upper() if product else None
                cur_prop = (prop or "").upper() if prop else None
                if (not s_lender or s_lender == cur_lender) and \
                   (not s_product or s_product == cur_product) and \
                   (not s_prop or s_prop == cur_prop):
                    return False

    if not gate_spec:
        return True

    unknown = set(gate_spec) - _SUPPORTED
    if unknown:
        logger.warning(
            "gate: unsupported gate_spec key(s) — failing closed",
            extra={"partner": partner, "unsupported": sorted(unknown)},
        )
        return False

    if "pq" in gate_spec:
        if str(gate_spec["pq"]).lower() == "any":
            if ctx.pq(partner) is None:
                return False
        elif ctx.pq(partner) != gate_spec["pq"]:
            return False

    if "pq_in" in gate_spec:
        if ctx.pq(partner) not in set(gate_spec["pq_in"]):
            return False

    if "pq_eq" in gate_spec:
        if ctx.pq(partner) != gate_spec["pq_eq"]:
            return False

    if "lender" in gate_spec:
        wanted = str(gate_spec["lender"]).upper()
        eligible = {code.upper() for code in ctx.lenders(partner)}
        if wanted not in eligible:
            return False

    if "eligible" in gate_spec:
        if bool(gate_spec["eligible"]) is not ctx.is_eligible(partner):
            return False

    return True
