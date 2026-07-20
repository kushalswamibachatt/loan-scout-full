"""
Hero Fincorp — Eligibility Checks

Criteria (from hero_fincorp.ipynb full funnel):
  1. Bureau score >= 725 (skipped if no score but has tradelines)
  2. Age 21–45
  3. Pincode in Hero Fincorp serviceable list
  4. Not NTC (thick bureau)
  5. Bureau vintage >= 1 year
  6. Has PL/BL/CL tradeline 50K–5L
  7. No DPD >= 30 in last 12 months
  8. No negative status (suit/WO/wilful default)
  9. Active PL/BL/CL <= 5

(Ported verbatim from partner-recommender/api/partners/hero_fincorp.py — logic unchanged, imports rewired.)
"""

import pandas as pd

from app.services.propensity_config import PARTNER_PROPENSITY_PROFILE
from app.services.propensity import compute_vectorised

PARTNER_NAME = 'HERO_FINCORP'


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

    df['check_score']           = (
        (df['score_v3'].notna() & (df['score_v3'] >= 725)) |
        (df['score_v3'].isna() & (df['is_ntc'] == 0))
    ).astype(int)
    df['check_age']             = ((df['age'] >= 21) & (df['age'] <= 45)).fillna(False).astype(int)
    df['check_pincode']         = df['pincodes'].apply(lambda x: check_pincode_fn(x, PARTNER_NAME))
    df['check_not_ntc']         = (df['is_ntc'] == 0).astype(int)
    df['check_vintage']         = (df['bureau_vintage_yrs'].fillna(0) >= 1).astype(int)
    df['check_has_pl_bl_cl']    = (df['num_pl_bl_cl_50k_to_5L'] > 0).astype(int)
    df['check_no_dpd30_12m']    = (df['num_dpd_30_12m'] == 0).astype(int)
    df['check_no_negative']     = (df['negative_status_count'] == 0).astype(int)
    df['check_active_pl_bl_cl'] = (df['num_active_pl_bl_cl'] <= 5).astype(int)

    check_cols = [c for c in df.columns if c.startswith('check_')]
    df['eligible'] = df[check_cols].all(axis=1).astype(int)
    # Vectorized: build reason strings from failed checks without row-wise apply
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
