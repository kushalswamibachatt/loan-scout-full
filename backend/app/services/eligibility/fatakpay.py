"""
FatakPay — Eligibility Checks

Flat bureau gating (no product/lender granularity). A user is eligible iff they pass
all three universal gates from the offline scrub funnel:

  1. Experian score (score_v3) present AND >= 650
       — no-score users FAIL (matches the offline funnel, which dropped NaN scores;
         intentionally stricter than the CreditSea "no-score passes" convention).
  2. Age between 21 and 65 inclusive.
  3. Pincode in the FatakPay serviceable whitelist (KISSHT convention: pass if ANY
     bureau pincode is whitelisted; no pincode on file passes). The whitelist is
     loaded from pincodes_dump.csv on GCS — until the FATAK_PAY rows are uploaded
     there, check_pincode_fn passes everyone through.

Bureau score used: Experian (score_v3).

Note: the partner name is FATAK_PAY (matching the existing DB-only enum + the interim
CreditSea⇄FATAK_PAY routing in api/routes/recommendations.py). This module is the
"own module" that interim routing was a placeholder for; the routing is left untouched.

(Ported verbatim from partner-recommender/api/partners/fatakpay.py — logic unchanged, imports rewired.)
"""

import pandas as pd

from app.services.propensity_config import PARTNER_PROPENSITY_PROFILE
from app.services.propensity import compute_vectorised

PARTNER_NAME = 'FATAK_PAY'

SCORE_CUT = 650
AGE_MIN = 21
AGE_MAX = 65


def run_checks(master: pd.DataFrame, check_pincode_fn, inserted_at: str) -> pd.DataFrame:
    """
    Args:
        master: Customer-level DataFrame with all bureau features.
        check_pincode_fn: function(pincodes_set, partner_name) -> 0 or 1
        inserted_at: Date string for this run.

    Returns:
        DataFrame with: customer_id, partner, eligible, ineligible_reasons, score,
        propensity, propensity_components, propensity_source.
    """
    df = master.copy()

    # --- Eligibility checks (3 universal gates) ---
    # score present AND >= 650 (no-score users fail, matching the offline funnel)
    df['check_score']   = (df['score_v3'].notna() & (df['score_v3'] >= SCORE_CUT)).astype(int)
    df['check_age']     = ((df['age'] >= AGE_MIN) & (df['age'] <= AGE_MAX)).fillna(False).astype(int)
    df['check_pincode'] = df['pincodes'].apply(lambda x: check_pincode_fn(x, PARTNER_NAME))

    check_cols = ['check_score', 'check_age', 'check_pincode']
    df['eligible'] = df[check_cols].all(axis=1).astype(int)
    failed = df[check_cols] == 0
    reason_names = [c.replace('check_', '') for c in check_cols]
    df['ineligible_reasons'] = failed.apply(
        lambda row: '|'.join(name for name, fail in zip(reason_names, row) if fail) or None,
        axis=1,
    )

    df['partner'] = PARTNER_NAME

    # Propensity Scoring
    df['propensity'] = None
    df['propensity_components'] = None
    df['propensity_source'] = None

    eligible_mask = df['eligible'] == 1
    if eligible_mask.any() and PARTNER_NAME in PARTNER_PROPENSITY_PROFILE:
        prop_df = compute_vectorised(
            df[eligible_mask],
            PARTNER_PROPENSITY_PROFILE[PARTNER_NAME],
        )
        df.loc[eligible_mask, 'propensity'] = prop_df['propensity'].values
        df.loc[eligible_mask, 'propensity_components'] = prop_df['propensity_components'].values
        df.loc[eligible_mask, 'propensity_source'] = 'eligibility'

    return df[[
        'customer_id', 'partner', 'eligible', 'ineligible_reasons', 'score_v3',
        'propensity', 'propensity_components', 'propensity_source',
    ]].rename(columns={'score_v3': 'score'})
