"""
Partner eligibility (gating) — one module per partner.

CONTRACT — every module in this package exposes:

    PARTNER_NAME: str
    run_checks(master: pd.DataFrame, check_pincode_fn, inserted_at: str) -> pd.DataFrame

``run_checks`` returns a DataFrame with columns:
    customer_id, partner, eligible, ineligible_reasons, score,
    propensity, propensity_components, propensity_source, lenders

``check_pincode_fn(pincodes_set, partner_name) -> 0 | 1`` comes from
``app/services/eligibility/pincode.py``.

Ported from partner-recommender ``api/partners/``. This layer is bureau-agnostic — it reads
the feature master produced by ``app/services/features/*`` regardless of scrub vs soft-pull.
"""

from __future__ import annotations

from app.services.eligibility import (
    creditsea,
    fatakpay,
    gromo,
    hero_fincorp,
    kissht,
    moneyview,
    paisaboxx,
    prefr,
    ram_fincorp,
)

# Evaluation order is a RANKING concern (the new cascade), not an eligibility concern —
# this list is just the set of partner modules to run, not their priority.
PARTNER_MODULES = [
    prefr,
    moneyview,
    kissht,
    creditsea,
    paisaboxx,
    ram_fincorp,
    hero_fincorp,
    gromo,
    fatakpay,
]

# Per-partner active gate (mirrors partner-recommender's config.partner_config.PARTNER_ACTIVE).
# A partner flagged 0 here is skipped at eligibility time — its module never runs, so it never
# produces eligibility_input rows or cascade slots. Default: everyone active. Flip a flag to 0 to
# retire a partner without deleting its module.
PARTNER_ACTIVE = {
    "PREFR": 1,
    "HERO_FINCORP": 1,
    "MONEYVIEW": 1,
    "KISSHT": 1,
    "GROMO": 1,
    "CREDITSEA": 1,
    "PAISABOXX": 1,
    "RAM_FINCORP": 1,
    "FATAK_PAY": 1,
}
