"""
Kissht (Ring) — Eligibility Checks

Criteria reflect the "New BRE - Web Aggregators" policy effective Jun 25, 2026
(New BRE-Web Aggregators-25-06-26.xlsx). Changes vs the earlier proposed gating are noted.
  1.  Mobile in bureau
  2.  Current overdue across all tradelines (CC + non-CC): no single tradeline > ₹2,000
      [per-tradeline interpretation, confirmed by Ayushi]
  3.  0+ DPD in last 2 months = 0
  4.  30+ DPD in last 6 months = 0
  5.  90+ DPD in last 12 months = 0
  6.  Not only agriculture tradelines
  7.  Bureau score >= 650 OR NTC (no-score passes)
  8.  Write-off in last 24 months = 0
  9.  Max write-off amount <= 0   [BRE keeps this; here ADD-BUT-NON-GATING per Ayushi —
      computed as check_no_chargeoff for visibility/sizing, NOT enforced in eligibility]
  10. Live non-CC tradelines <= 8
  11. Total live loans <= 8   [REMOVED in BRE]
  12. Live PL tradelines with sanction <= 50k count <= 5   [CHANGED from <=3 per Jun-25 BRE]
  13. Bureau vintage >= 3 months for non-NTC (NTC exempt)   [ADDED per Jun-25 BRE]
  14–16. Enquiries (unsec 30d<=8 / all 30d<=10 / unsec 90d<=15) — SKIPPED: unsecured-enquiry
      classification (INQ_PURP_CD) not in master; flagged gap (per Ayushi).
  17. No suit filed / wilful default / write-off / settled. NOTE: Restructured (RST) is in the
      BRE but NOT captured by the Experian scrub negative-status config — known gap.
  18. CC utilization <= 80%   [REMOVED in BRE; kept NON-GATING here for sizing]
  19. Product holding (PL/BL >= 1L OR CC >= 50k OR AL >= 5L OR HL/LAP >= 8L)  [REMOVED in BRE; NON-GATING]
  20. Change in live loan count last 6 months <= 4   [REMOVED in BRE]
  21. Age 21–59 years
  22. Thin bureau (only KCC/gold/two-wheeler ever)   [ALLOWED in BRE — not gated]
  23. MFI tradelines   [ALLOWED in BRE — not gated]

(Ported from partner-recommender/api/partners/kissht.py; gating updated to Jun-25 BRE, imports rewired.)
"""

import pandas as pd

from app.services.propensity_config import PARTNER_PROPENSITY_PROFILE
from app.services.propensity import compute_vectorised

PARTNER_NAME = 'KISSHT'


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
    df['check_mobile_in_bureau']   = _col('has_mobile_in_bureau', 1).astype(int)
    df['check_pincode']            = df['pincodes'].apply(lambda x: check_pincode_fn(x, PARTNER_NAME))
    df['check_no_overdue_gt2k']    = (_col('num_overdue_gt2k') == 0).astype(int)
    df['check_no_dpd0_2m']         = (_col('num_dpd_0_2m') == 0).astype(int)
    df['check_no_dpd30_6m']        = (_col('num_dpd_30_6m') == 0).astype(int)
    df['check_no_dpd90_12m']       = (df['num_dpd_90_12m'] == 0).astype(int)
    df['check_not_only_agri']      = _col('not_only_agri', 1).astype(int)
    # No-score users must NOT fail on the score basis (NTC handling left as-is for now).
    df['check_score']              = (df['score_v3'].isna() | (df['score_v3'] >= 650)).astype(int)
    df['check_no_writeoff_24m']    = (_col('num_writeoff_24m') == 0).astype(int)
    df['check_live_non_cc_lte_8']  = (_col('num_active_non_cc') <= 8).astype(int)
    # Gate 12 (Jun-25 BRE): live PL tradelines with sanction <=50k count <= 5 (was <=3).
    df['check_live_pl_lte50k_lte_5'] = (_col('num_active_pl_lte_50k') <= 5).astype(int)
    # PROPOSED gating (on top of the live NTC+thin change, which already removed the
    # vintage>=1yr and not-thin-bureau gates):
    #   gate 2 overdue -> "no single TL >₹2k" (num_overdue_gt2k); score ≥700 -> ≥650;
    #   live non-CC ≤6 -> ≤8; age 23 -> 21; REMOVED: chargeoff (max write-off amt),
    #   total-live-loans, Δ-live-loans-6m, MFI. cc_util stays NON-gating (dynamic; sizing only).
    df['check_no_negative']        = (df['negative_status_count'] == 0).astype(int)
    df['check_cc_util']            = (df['num_cc_util_gt80'] == 0).astype(int)
    df['check_product_holding']    = _col('has_product_holding', 1).astype(int)
    df['check_age']                = ((df['age'] >= 21) & (df['age'] <= 59)).fillna(False).astype(int)
    # Gate 13 (Jun-25 BRE): bureau vintage >= 3 months for non-NTC (NTC exempt via gate 7).
    # Guard column presence so soft_pull/mongo builders that omit vintage don't zero out
    # eligibility. bureau_vintage_yrs is rounded to 1dp upstream (effective cut ~3.6 months).
    if 'bureau_vintage_yrs' in df.columns:
        df['check_vintage'] = (
            (df['is_ntc'] == 1) | (df['bureau_vintage_yrs'].fillna(0) >= 0.25)
        ).astype(int)
    else:
        df['check_vintage'] = 1
    # Gate 9 (Jun-25 BRE): maximum write-off amount <= 0. Kept in the BRE but ADD-BUT-NON-GATING
    # here per Ayushi — computed for visibility/sizing, excluded from the eligibility AND below.
    df['check_no_chargeoff']       = (_col('num_any_chargeoff') == 0).astype(int)

    # `product_holding` is an ATS-tiering preference per the Ring "Web BRE Policy"
    # ("Preferred for high ATS offering above 1 Lac… not necessarily the minimum criteria"),
    # NOT a hard eligibility gate. Keep the signal computed above for ATS/propensity use,
    # but exclude it from the reject AND and from ineligible_reasons.
    NON_GATING_CHECKS = {'check_product_holding', 'check_cc_util', 'check_no_chargeoff'}
    gating_cols = [c for c in df.columns
                   if c.startswith('check_') and c not in NON_GATING_CHECKS]
    df['eligible'] = df[gating_cols].all(axis=1).astype(int)
    failed = df[gating_cols] == 0
    reason_names = [c.replace('check_', '') for c in gating_cols]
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
