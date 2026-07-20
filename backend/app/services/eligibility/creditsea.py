"""
CreditSea — Eligibility Checks

Bureau-driven credit policy. CreditSea runs two programs (Salaried / Self-Employed)
that differ ONLY in the Experian score cut. Salaried (> 450) is the looser gate and a
strict superset of Self-Employed (> 600), so the Salaried cut is the union of both
programs — we expose CreditSea to everyone who passes Salaried.

Gates (policy order, from the scrub funnel):
  1. Experian score > 450 (Salaried cut; NTC has no score -> fails here)
  2. Not NTC
  3. No settle / write-off / suit in last 24 months (recency proxy: a negative
     tradeline that is still active OR was closed within 24m)
  4. No 30+ DPD in last 6 months
  5. Age 20-55
  6. Pincode in CreditSea serviceable whitelist

Criteria not implementable from bureau data (applied later in CreditSea's own
journey, NOT here): income / FOIR / banking / address verification.

(Ported verbatim from partner-recommender/api/partners/creditsea.py — logic unchanged, imports rewired.)
"""

import pandas as pd

from app.services.propensity_config import PARTNER_PROPENSITY_PROFILE
from app.services.propensity import compute_vectorised

PARTNER_NAME = 'CREDITSEA'

# Salaried program score cut (the union of both programs — see module docstring)
SCORE_CUT = 450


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

    def _col(name, default=0):
        """Return column if present, else a Series of default."""
        if name in df.columns:
            return df[name].fillna(default)
        return pd.Series(default, index=df.index)

    # --- Eligibility checks ---
    # No-score users must NOT fail on the score basis (NTC handling left as-is for now).
    df['check_score']        = (df['score_v3'].isna() | (df['score_v3'] > SCORE_CUT)).astype(int)
    df['check_not_ntc']      = (df['is_ntc'] == 0).astype(int)
    df['check_no_recent_neg'] = (_col('num_recent_neg') == 0).astype(int)
    df['check_no_dpd30_6m']  = (_col('num_dpd_30_6m') == 0).astype(int)
    df['check_age']          = ((df['age'] >= 20) & (df['age'] <= 55)).fillna(False).astype(int)
    df['check_pincode']      = df['pincodes'].apply(lambda x: check_pincode_fn(x, PARTNER_NAME))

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
