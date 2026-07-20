"""
PREFR — Two-tier Eligibility Checks

Prefr is served in two tiers, emitted via the `lenders` field:

  prefr_t1  (TIER 1 = OLD gating):
    1. Pincode in Prefr serviceable list
    2. Age 23-56
    3. Bureau score >= 720 (no-score does not fail — NTC handling left as-is)
    4. Not NTC
    5. No negative status (suit / WO / wilful / settled)
    6. No DPD >= 30 in last 12m
    7. No DPD >= 60 in last 24m
    8. No DPD >= 90 in last 36m
    9. Has PL/BL/CL tradeline 50K-5L
    10. No CC overdue > 10K
    11. No non-CC overdue > 5K

  prefr_t2  (TIER 2 = NEW gating MINUS old): the incremental base the looser
  May-2026 program note unlocks that the old gating did not. A user is tier 2
  iff they pass the NEW gating AND do NOT already qualify for tier 1.
    1. Pincode in Prefr serviceable list
    2. Age 21-56
    3. Experian score >= 650 (no-score does not fail)
    4. No negative status
    5. No DPD >= 30 in last 12m
    6. No DPD >= 90 in last 36m
    7. No DPD >= 60 in last 24m
    8. No overdue > Rs.10,000 on ANY active tradeline

Routing: pass_old -> prefr_t1; else pass_new -> prefr_t2; else ineligible.
eligible = pass_old OR pass_new.

(Ported verbatim from partner-recommender/api/partners/prefr.py — logic unchanged, imports rewired.)
"""

import pandas as pd

from app.services.propensity_config import PARTNER_PROPENSITY_PROFILE
from app.services.propensity import compute_vectorised

PARTNER_NAME = 'PREFR'

LENDER_T1 = 'prefr_t1'
LENDER_T2 = 'prefr_t2'


def run_checks(master: pd.DataFrame, check_pincode_fn, inserted_at: str) -> pd.DataFrame:
    """
    Args:
        master: Customer-level DataFrame with all bureau features.
        check_pincode_fn: function(pincodes_set, partner_name) -> 0 or 1
        inserted_at: Date string for this run.

    Returns:
        DataFrame with: customer_id, partner, eligible, ineligible_reasons, score, lenders
    """
    df = master.copy()

    def _col(name, default=0):
        return df[name].fillna(default) if name in df.columns else pd.Series(default, index=df.index)

    pincode_ok = df['pincodes'].apply(lambda x: check_pincode_fn(x, PARTNER_NAME)).astype(bool)
    # No-score users must NOT fail on the score basis (NTC handling left as-is for now).
    score_ge_720 = df['score_v3'].isna() | (df['score_v3'] >= 720)
    score_ge_650 = df['score_v3'].isna() | (df['score_v3'] >= 650)

    # ── Tier 1 (OLD gating) ────────────────────────────────────────────────────
    t1 = {
        'pincode':       pincode_ok,
        'age_23_56':     ((df['age'] >= 23) & (df['age'] <= 56)).fillna(False),
        'score_720':     score_ge_720,
        'not_ntc':       _col('is_ntc') == 0,
        'no_negative':   _col('negative_status_count') == 0,
        'no_dpd30_12m':  _col('num_dpd_30_12m') == 0,
        'no_dpd60_24m':  _col('num_dpd_60_24m') == 0,
        'no_dpd90_36m':  _col('num_dpd_90_36m') == 0,
        'has_pl_bl_cl':  _col('num_pl_bl_cl_50k_to_5L') > 0,
        'cc_overdue':    _col('num_cc_overdue_gt_10k') == 0,
        'other_overdue': _col('num_other_overdue_gt_5k') == 0,
    }

    # ── Tier 2 (NEW gating) ────────────────────────────────────────────────────
    t2 = {
        'pincode':         pincode_ok,
        'age_21_56':       ((df['age'] >= 21) & (df['age'] <= 56)).fillna(False),
        'score_650':       score_ge_650,
        'no_negative':     _col('negative_status_count') == 0,
        'no_dpd30_12m':    _col('num_dpd_30_12m') == 0,
        'no_dpd90_36m':    _col('num_dpd_90_36m') == 0,
        'no_dpd60_24m':    _col('num_dpd_60_24m') == 0,
        'no_overdue_10k':  _col('num_overdue_gt10k_active') == 0,
    }

    pass_old = pd.concat(t1.values(), axis=1).all(axis=1)
    pass_new = pd.concat(t2.values(), axis=1).all(axis=1)

    df['eligible'] = (pass_old | pass_new).astype(int)

    # lender: old-qualifiers take tier 1; the rest of new-qualifiers are tier 2.
    tier = pd.Series(pd.NA, index=df.index, dtype=object)
    tier[pass_new] = LENDER_T2
    tier[pass_old] = LENDER_T1
    df['lenders'] = tier.apply(lambda t: [t] if pd.notna(t) else [])

    # Ineligible users fail the NEW gating (failing eligibility implies failing new);
    # report the new-gating checks that failed.
    ineligible = ~(pass_old | pass_new)
    df['ineligible_reasons'] = None
    if ineligible.any():
        failed = pd.DataFrame({name: ~ok for name, ok in t2.items()})
        reasons = failed.apply(
            lambda row: '|'.join(n for n, f in row.items() if f) or None, axis=1,
        )
        df.loc[ineligible, 'ineligible_reasons'] = reasons[ineligible].values

    df['partner'] = PARTNER_NAME

    # ── Propensity — per tier (tier 2 uses MoneyView's ticket bands) ───────────
    df['propensity'] = None
    df['propensity_components'] = None
    df['propensity_source'] = None

    for mask, profile_key in ((pass_old, 'PREFR'), (pass_new & ~pass_old, 'PREFR_T2')):
        if mask.any() and profile_key in PARTNER_PROPENSITY_PROFILE:
            prop_df = compute_vectorised(df[mask], PARTNER_PROPENSITY_PROFILE[profile_key])
            df.loc[mask, 'propensity'] = prop_df['propensity'].values
            df.loc[mask, 'propensity_components'] = prop_df['propensity_components'].values
            df.loc[mask, 'propensity_source'] = 'eligibility'

    return df[[
        'customer_id', 'partner', 'eligible', 'ineligible_reasons', 'score_v3',
        'propensity', 'propensity_components', 'propensity_source', 'lenders',
    ]].rename(
        columns={'score_v3': 'score'}
    )
