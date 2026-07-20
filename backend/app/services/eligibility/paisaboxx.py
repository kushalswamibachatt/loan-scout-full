"""
PaisaBoxx (Sawalsha) — Eligibility Checks

Short-tenure small-ticket (₹5K–35K, 15–45 day) payday-style loans, delivered as a
UTM web-redirect (not a full API). PaisaBoxx serves salaried borrowers only; the
salaried / income / location filters are applied later in PaisaBoxx's own web
journey, not here. Only the bureau-derivable gates run in the recommender.

Gates (policy order, from the scrub funnel):
  1. Age >= 21
  2. Age <= 58
  3. Experian score >= 600 (NTC / no-score -> fails)
  4. No 30+ DPD in last 12 months (all tradelines)
  5. >= 1 personal-loan tradeline closed within last 12 months
  6. >= 1 personal-loan tradeline opened within last 12 months
  7. Pincode in PaisaBoxx serviceable whitelist

Criteria not implementable from bureau data (applied in PaisaBoxx's own journey,
NOT here): profession blacklist, is_salaried, location lat/long, reverse-geocode
pincode, pincode-aadhaar, salary source, salary thresholds.

(Ported verbatim from partner-recommender/api/partners/paisaboxx.py — logic unchanged, imports rewired.)
"""

import pandas as pd

from app.services.propensity_config import PARTNER_PROPENSITY_PROFILE
from app.services.propensity import compute_vectorised

PARTNER_NAME = 'PAISABOXX'

SCORE_CUT = 600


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
    df['check_age']           = ((df['age'] >= 21) & (df['age'] <= 58)).fillna(False).astype(int)
    # No-score users must NOT fail on the score basis (NTC handling left as-is for now).
    df['check_score']         = (df['score_v3'].isna() | (df['score_v3'] >= SCORE_CUT)).astype(int)
    df['check_no_dpd30_12m']  = (_col('num_dpd_30_12m') == 0).astype(int)
    df['check_pl_closed_12m'] = (_col('num_pl_closed_12m') > 0).astype(int)
    df['check_pl_opened_12m'] = (_col('num_pl_opened_12m') > 0).astype(int)
    df['check_pincode']       = df['pincodes'].apply(lambda x: check_pincode_fn(x, PARTNER_NAME))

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
