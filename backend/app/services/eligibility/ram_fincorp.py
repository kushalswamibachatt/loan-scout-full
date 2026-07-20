"""
RAM FINCORP (direct partner) — product-wise eligibility checks.

3 products carried in the `lenders` JSON: payday, emi_3m, emi_6m.
A user is eligible if they pass ANY product's credit gates AND the pincode gate;
`lenders` = the set of products that pass.

Gating definitions are LOCKED from novScrubBRE_RG.ipynb (canonical BRE notebook) and
reproduced by the borrower-filtered bureau features in master_info_builder:
  - borrower filter = responsibility_cd NOT in {4,19,20} (guarantors excluded)
  - unsecured = acct_type NOT in SECURED_CODES | PL = {123,187,245,242}
  - is_active = closed_dt null | vintage = scrub_date - earliest borrower OPEN_DT
  - DPD = max over months 1–6 (or active, months 1–3) of DAYS_PAST_DUE_xx, -1→0

Score: RAM requires a bureau score to be PRESENT (no-score users fail the score gate),
matching the offline funnel (sc_ok = score_v3 not null). This is intentionally stricter
than the "no-score passes" convention used by the other partners.

Pincode (KISSHT convention): pass if ANY bureau pincode is in the RAM_FINCORP whitelist;
users with NO pincode on file pass. The whitelist is loaded from pincodes_dump.csv on GCS —
until the RAM_FINCORP rows are uploaded there, check_pincode_fn passes everyone through.

Bureau score used: Experian (score_v3).

(Ported verbatim from partner-recommender/api/partners/ram_fincorp.py — logic unchanged, imports rewired.)
"""

import pandas as pd

from app.services.propensity_config import PARTNER_PROPENSITY_PROFILE
from app.services.propensity import compute_vectorised

PARTNER_NAME = 'RAM_FINCORP'

_PRODUCTS = ['payday', 'emi_3m', 'emi_6m']
_PRODUCT_COLS = [f'_pd_{p}' for p in _PRODUCTS]


def run_checks(master: pd.DataFrame, check_pincode_fn, inserted_at: str) -> pd.DataFrame:
    """
    Args:
        master: Customer-level DataFrame with all bureau features.
        check_pincode_fn: function(pincodes_set, partner_name) -> 0 or 1
        inserted_at: Date string for this run.

    Returns:
        DataFrame with: customer_id, partner, eligible, ineligible_reasons, score,
        propensity*, lenders.
    """
    df = master.copy()

    def _col(name, default=0):
        return df[name].fillna(default) if name in df.columns else pd.Series(default, index=df.index)

    # ── bureau features — generic, borrower-filtered, computed once upstream ──
    score = _col('score_v3')
    score_present = df['score_v3'].notna() if 'score_v3' in df.columns else pd.Series(False, index=df.index)

    n_unsec            = _col('num_unsecured_borrower')
    n_dpd6_gt30        = _col('num_dpd_gt30_6m_borrower')
    n_dpd6_ge30        = _col('num_dpd_ge30_6m_borrower')
    n_active_dpd3_ge30 = _col('num_active_dpd_ge30_3m_borrower')
    n_all_tl           = _col('num_tradelines_borrower')
    n_pl_closed        = _col('num_pl_closed_borrower')
    n_pl_lt25k         = _col('num_pl_lt25k_borrower')
    n_pl_lt25k_closed  = _col('num_pl_closed_lt25k_borrower')
    n_pl_5k25k_closed  = _col('num_pl_closed_5k25k_borrower')
    sum_bal_active     = _col('sum_active_balance_borrower')
    sum_pl_orig        = _col('sum_pl_sanctioned_borrower')
    days_since_first   = _col('days_since_first_tl_borrower', -1)
    months_since_first = _col('months_since_first_tl_borrower', -1)
    min_pl_orig        = _col('min_pl_amount_borrower', -1)
    latest_pl_orig     = _col('latest_pl_amount_borrower', -1)

    # ── pincode gate (KISSHT convention; pass-all until RAM list lands on GCS) ──
    ok_pincode = df['pincodes'].apply(lambda x: check_pincode_fn(x, PARTNER_NAME)) == 1

    # ── per-product credit checks (named for ineligible_reasons) ───────────────
    _PRODUCT_CHECK_SERIES = {
        'payday': {
            'score_gt_500':        score_present & (score > 500),
            'unsec_ever_ge_7':     n_unsec >= 7,
            'dpd_gt30_6m_le_1':    n_dpd6_gt30 <= 1,
            'vintage_ge_1000d':    days_since_first >= 1000,
            'active_dpd30_3m_0':   n_active_dpd3_ge30 == 0,
            'pl_lt25k_gt_4':       n_pl_lt25k > 4,
            'pl_lt25k_closed_gt_1': n_pl_lt25k_closed > 1,
        },
        'emi_3m': {
            'loans_opened_ge_15':  n_all_tl >= 15,
            'pl_closed_ge_10':     n_pl_closed >= 10,
            'pl_5k25k_closed_ge_7': n_pl_5k25k_closed >= 7,
            'outstanding_gt_300k': sum_bal_active > 300000,
            'no_dpd30_6m':         n_dpd6_ge30 == 0,
            'pl_sanctioned_gt_300k': sum_pl_orig > 300000,
            'score_ge_650':        score_present & (score >= 650),
        },
        'emi_6m': {
            'latest_pl_ge_40k':    latest_pl_orig >= 40000,
            'vintage_ge_80m':      months_since_first >= 80,
            'min_pl_ge_25k':       min_pl_orig >= 25000,
        },
    }

    # ── per-product eligibility = all credit gates AND pincode ──────────────────
    for product, checks in _PRODUCT_CHECK_SERIES.items():
        credit_ok = pd.Series(True, index=df.index)
        for series in checks.values():
            credit_ok &= series
        df[f'_pd_{product}'] = (credit_ok & ok_pincode).fillna(False).astype(int)

    # ── overall eligibility + lenders (= passing products) ─────────────────────
    df['eligible'] = df[_PRODUCT_COLS].any(axis=1).astype(int)
    df['lenders'] = df[_PRODUCT_COLS].apply(
        lambda row: [p for col, p in zip(_PRODUCT_COLS, _PRODUCTS) if row[col] == 1],
        axis=1,
    )

    # ── ineligible reasons — per-product, per-check (only failed checks listed) ─
    df['ineligible_reasons'] = None
    failed_mask = df['eligible'] == 0
    if failed_mask.any():
        failed_idx = df.index[failed_mask]
        parts = []
        # pincode is a shared gate — surface it once when it is the blocker
        pin_failed = (~ok_pincode).loc[failed_idx]
        for product, checks in _PRODUCT_CHECK_SERIES.items():
            failed_checks = pd.DataFrame(
                {name: ~series.loc[failed_idx].astype(bool) for name, series in checks.items()}
            )
            product_reasons = failed_checks.apply(
                lambda row: f"{product}:{('|'.join(n for n, f in row.items() if f))}"
                if row.any() else None,
                axis=1,
            )
            parts.append(product_reasons)
        parts.append(pin_failed.map(lambda f: 'pincode' if f else None).rename('pincode'))

        reasons_df = pd.concat(parts, axis=1)
        df.loc[failed_mask, 'ineligible_reasons'] = reasons_df.apply(
            lambda row: ', '.join(v for v in row if v is not None) or 'no_eligible_product',
            axis=1,
        ).values

    df['partner'] = PARTNER_NAME
    df = df.drop(columns=_PRODUCT_COLS, errors='ignore')

    # ── propensity ──────────────────────────────────────────────────────────────
    df['propensity'] = None
    df['propensity_components'] = None
    df['propensity_source'] = None

    eligible_mask = df['eligible'] == 1
    if eligible_mask.any() and PARTNER_NAME in PARTNER_PROPENSITY_PROFILE:
        prop_df = compute_vectorised(df[eligible_mask], PARTNER_PROPENSITY_PROFILE[PARTNER_NAME])
        df.loc[eligible_mask, 'propensity'] = prop_df['propensity'].values
        df.loc[eligible_mask, 'propensity_components'] = prop_df['propensity_components'].values
        df.loc[eligible_mask, 'propensity_source'] = 'eligibility'

    return df[[
        'customer_id', 'partner', 'eligible', 'ineligible_reasons', 'score_v3',
        'propensity', 'propensity_components', 'propensity_source', 'lenders',
    ]].rename(columns={'score_v3': 'score'})
