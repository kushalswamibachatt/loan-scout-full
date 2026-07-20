"""
MONEYVIEW — Eligibility Checks

(Ported verbatim from partner-recommender/api/partners/moneyview.py — logic unchanged, imports rewired.)

Criteria (from MV_Gating_Criteria PDF):
  1. Experian score >= 650 (score_v3); no NTC score-exemption — NTC blocked separately
  2. Age >= 21 and < 57
  3. Not NTC (New to Credit users not allowed)
  4. No negative status (writeoff / suit / wilful default)
  5. No 15+ DPD in last 3 months (active accounts)
  6. No 90+ DPD in last 12 months (active accounts)

Criteria not implementable from bureau data (skipped):
  - Monthly in-hand salary >= 13500 (no income data in bureau)
  - Income not in cash / cheque (no income-type data in bureau)
  - Unsecured PL enquiry in last 3 months <= 10 (no enquiry file ingested)
"""

import pandas as pd

from app.services.propensity_config import PARTNER_PROPENSITY_PROFILE
from app.services.propensity import compute_vectorised

PARTNER_NAME = 'MONEYVIEW'


def run_checks(master: pd.DataFrame, check_pincode_fn, inserted_at: str) -> pd.DataFrame:
    """
    Args:
        master: Customer-level DataFrame with all bureau features.
        check_pincode_fn: function(pincodes_set, partner_name) -> 0 or 1
        inserted_at: Date string for this run.

    Returns:
        DataFrame with: customer_id, partner, eligible, ineligible_reasons, score
    """
    df = master.copy()

    # No-score users must NOT fail on the score basis (NTC handling left as-is for now).
    df['check_score']        = (df['score_v3'].isna() | (df['score_v3'] >= 650)).astype(int)
    df['check_age']          = ((df['age'] >= 21) & (df['age'] < 57)).fillna(False).astype(int)
    df['check_not_ntc']      = (df['is_ntc'] == 0).astype(int)
    df['check_no_negative']  = (df['negative_status_count'] == 0).astype(int)
    df['check_no_dpd15_3m']  = (df['num_dpd_15_3m'] == 0).astype(int)
    df['check_no_dpd90_12m'] = (df['num_dpd_90_12m'] == 0).astype(int)

    check_cols = [c for c in df.columns if c.startswith('check_')]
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
    if eligible_mask.any():
        prop_df = compute_vectorised(
            df[eligible_mask],
            PARTNER_PROPENSITY_PROFILE[PARTNER_NAME]
        )
        df.loc[eligible_mask, 'propensity'] = prop_df['propensity'].values
        df.loc[eligible_mask, 'propensity_components'] = prop_df['propensity_components'].values
        df.loc[eligible_mask, 'propensity_source'] = 'eligibility'

    return df[[
        'customer_id', 'partner', 'eligible', 'ineligible_reasons', 'score_v3',
        'propensity', 'propensity_components', 'propensity_source'
    ]].rename(
        columns={'score_v3': 'score'}
    )
