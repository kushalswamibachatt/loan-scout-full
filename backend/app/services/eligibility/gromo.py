"""
GROMO — Lender-wise eligibility checks.

Lenders from 'Lender wise gating criteria.xlsx':
  incred, fatakpay, lpl (Lendingplate), ram_pl (Ram Fincorp), tez,
  brightloans (Brightloans), mmb_salaried + mmb_self_employed (My Money Bazaar).
  (Zype retired for GROMO; InCred/MoneyView intentionally not added to the new batch.)

Bypassed checks (data not in bureau):
  - Profession Type        → bypass (assume all users are salaried/accepted)
  - Mode of Salary         → bypass (assume bank account)
  - Min Net Monthly Income → bypass (income not in bureau data)
  - Max Loan Amount        → bypass (product attribute, not customer gate)
  - FOIR                   → bypass (income not in bureau data)
  - Min Account Bureau → N/A (None for all current lenders)
  - Credit Card limits → N/A (None for all current lenders)

Commented out:
  - Pincode check → no GROMO pincodes in pincodes_dump.csv yet

Bureau score used: Experian (score_v3). Lender criteria file specifies Equifax — confirm with
GROMO before tightening score thresholds; using Experian for now.

Enquiry counts (num_enq_30d): from RPT_ENQ.txt (scrub) or CAPS/CAPS_Summary/CAPSLast30Days (soft pull).

(Ported verbatim from partner-recommender/api/partners/gromo.py — logic unchanged, imports rewired.)
"""

import pandas as pd

from app.services.propensity_config import PARTNER_PROPENSITY_PROFILE
from app.services.propensity import compute_vectorised

PARTNER_NAME = 'GROMO'

_LENDER_CODES = ['incred', 'fatakpay', 'lpl', 'ram_pl', 'tez',
                 'brightloans', 'mmb_salaried', 'mmb_self_employed']
_LENDER_COLS  = [f'_ld_{c}' for c in _LENDER_CODES]


def run_checks(master: pd.DataFrame, check_pincode_fn, inserted_at: str) -> pd.DataFrame:
    df = master.copy()

    def _col(name, default=0):
        return df[name].fillna(default) if name in df.columns else pd.Series(default, index=df.index)

    # ── bypassed checks (data not available from bureau) ─────────────────────
    # These are included as formal checks set to 1 so the intent is visible in code.
    # When income / profession data is wired in from another source, replace the 1 with a real check.
    _bypass_profession  = pd.Series(1, index=df.index)  # assume salaried / accepted
    _bypass_max_loan    = pd.Series(1, index=df.index)  # product attribute
    _bypass_foir        = pd.Series(1, index=df.index)  # income not in bureau

    # ── real bureau features ──────────────────────────────────────────────────
    age   = df['age'].fillna(-1)
    score = _col('score_v3', 0)

    no_dpd_1m    = (_col('num_dpd_0_1m')   == 0).astype(int)
    no_dpd_2m    = (_col('num_dpd_0_2m')   == 0).astype(int)
    ok_dpd_15_3m = (_col('num_dpd_15_3m')  == 0).astype(int)
    ok_dpd_30_3m = (_col('num_dpd_30_3m')  == 0).astype(int)
    ok_dpd_30_12m= (_col('num_dpd_30_12m') == 0).astype(int)
    ok_dpd_60_12m= (_col('num_dpd_60_12m') == 0).astype(int)
    ok_dpd_60_24m= (_col('num_dpd_60_24m') == 0).astype(int)
    ok_dpd_90_24m= (_col('num_dpd_90_24m') == 0).astype(int)
    not_ntc      = (_col('is_ntc') == 0).astype(int)
    enq_ok_30d   = (_col('num_enq_30d') <= 5).astype(int)
    # Brightloans / My Money Bazaar features
    ok_dpd_90_12m = (_col('num_dpd_90_12m') == 0).astype(int)   # dpd12monthsmax <= 90
    ok_dpd_30_3m_mmb = (_col('num_dpd_30_3m') == 0).astype(int)  # dpd3monthsmax <= 30
    pl_total     = _col('num_pl_total')                          # totalpersonalloanaccounts
    score_present = (df['score_v3'].notna() if 'score_v3' in df.columns
                     else pd.Series(False, index=df.index))       # creditscore > 0

    # ── pincode — commented out (no GROMO config in pincodes_dump.csv) ────────
    # ok_pincode = df['pincodes'].apply(lambda x: check_pincode_fn(x, PARTNER_NAME))

    # ── per-lender eligible columns ───────────────────────────────────────────

    # InCred: salaried, age 23–60, score ≥700, DPD 3m ≤30, DPD 12m ≤60, DPD 24m ≤90, enq_30d ≤5, FOIR ≤70% (bypassed)
    df['_ld_incred'] = (
        (_bypass_profession == 1) &
        ((age >= 23) & (age <= 60)) &
        (score >= 700) &
        (ok_dpd_30_3m == 1) &
        (ok_dpd_60_12m == 1) &
        (ok_dpd_90_24m == 1) &
        (enq_ok_30d == 1) &
        (_bypass_foir == 1)
    ).fillna(False).astype(int)

    # Brightloans (BRIGHT): salaried, age 25–50, serviceable pincode (per-lender whitelist
    # 'pincode_1'). income / mode-of-salary bypassed; no score/DPD gate in the BRE rule set.
    # check_pincode_fn is keyed by (partner, lender); passes-all if that key has no GCS config.
    ok_pincode_brightloans = df['pincodes'].apply(
        lambda x: check_pincode_fn(x, PARTNER_NAME, 'brightloans')) == 1
    df['_ld_brightloans'] = (
        (_bypass_profession == 1) &
        ((age >= 25) & (age <= 50)) &
        (ok_pincode_brightloans)
    ).fillna(False).astype(int)

    # My Money Bazaar (MMB): salaried & self-employed rule sets have IDENTICAL bureau gates
    # (employment/income/loan-amount are bypassed), so compute eligibility ONCE and share it.
    # age 21–55, score present & ≥600, DPD 12m ≤90, DPD 3m ≤30, total PL accounts ≥2. pincode_all.
    _mmb_eligible = (
        (_bypass_profession == 1) &
        ((age >= 21) & (age <= 55)) &
        (score_present) &
        (score >= 600) &
        (ok_dpd_90_12m == 1) &
        (ok_dpd_30_3m_mmb == 1) &
        (pl_total >= 2)
    ).fillna(False).astype(int)
    df['_ld_mmb_salaried']      = _mmb_eligible
    df['_ld_mmb_self_employed'] = _mmb_eligible

    # FatakPay: salaried OR self-employed (accepts both), age 18–60, score ≥700
    df['_ld_fatakpay'] = (
        ((age >= 18) & (age <= 60)) &
        (score >= 700)
    ).fillna(False).astype(int)

    # LPL (Lendingplate): salaried, age 21–60, score ≥600, DPD 1m = 0, DPD 2m = 0, DPD 3m ≤15, DPD 12m ≤60, no NTC
    # LPL criteria says ≤40 DPD in 12m, but PHP bin '2'=30–59 can't distinguish 35 from 55.
    # Using ≥60 threshold instead to avoid false negatives (30–59 range users pass through).
    df['_ld_lpl'] = (
        (_bypass_profession == 1) &
        ((age >= 21) & (age <= 60)) &
        (score >= 600) &
        (no_dpd_1m == 1) &
        (no_dpd_2m == 1) &
        (ok_dpd_15_3m == 1) &
        (ok_dpd_60_12m == 1) &
        (not_ntc == 1)
    ).fillna(False).astype(int)

    # Ram Fincorp: salaried, age 18–58, score ≥600; pincode check explicitly NOT required
    df['_ld_ram_pl'] = (
        (_bypass_profession == 1) &
        ((age >= 18) & (age <= 58)) &
        (score >= 600)
    ).fillna(False).astype(int)

    # TeZ: salaried, age 21–58, score ≥600, DPD 3m ≤30, no NTC
    df['_ld_tez'] = (
        (_bypass_profession == 1) &
        ((age >= 21) & (age <= 58)) &
        (score >= 600) &
        (ok_dpd_30_3m == 1) &
        (not_ntc == 1)
    ).fillna(False).astype(int)

    # ── overall eligibility ───────────────────────────────────────────────────
    df['eligible'] = df[_LENDER_COLS].any(axis=1).astype(int)

    df['lenders'] = df[_LENDER_COLS].apply(
        lambda row: [code for col, code in zip(_LENDER_COLS, _LENDER_CODES) if row[col] == 1],
        axis=1,
    )

    # ── ineligible reasons — per-lender, per-check ───────────────────────────
    # Format: "incred:age_23_60|score_700, ..."
    # Only checks that actually failed are listed. Only lenders where ≥1 check failed.
    _LENDER_CHECK_SERIES = {
        'incred': {
            'age_23_60':  (age >= 23) & (age <= 60),
            'score_700':  score >= 700,
            'dpd_30_3m':  ok_dpd_30_3m == 1,
            'dpd_60_12m': ok_dpd_60_12m == 1,
            'dpd_90_24m': ok_dpd_90_24m == 1,
            'enq_30d_5':  enq_ok_30d == 1,
        },
        'brightloans': {
            'age_25_50':  (age >= 25) & (age <= 50),
            'pincode':    ok_pincode_brightloans,
        },
        'mmb_salaried': {
            'age_21_55':    (age >= 21) & (age <= 55),
            'score_present': score_present,
            'score_600':    score >= 600,
            'dpd_90_12m':   ok_dpd_90_12m == 1,
            'dpd_30_3m':    ok_dpd_30_3m_mmb == 1,
            'pl_total_2':   pl_total >= 2,
        },
        'mmb_self_employed': {
            'age_21_55':    (age >= 21) & (age <= 55),
            'score_present': score_present,
            'score_600':    score >= 600,
            'dpd_90_12m':   ok_dpd_90_12m == 1,
            'dpd_30_3m':    ok_dpd_30_3m_mmb == 1,
            'pl_total_2':   pl_total >= 2,
        },
        'fatakpay': {
            'age_18_60': (age >= 18) & (age <= 60),
            'score_700': score >= 700,
        },
        'lpl': {
            'age_21_60':  (age >= 21) & (age <= 60),
            'score_600':  score >= 600,
            'dpd_1m':     no_dpd_1m == 1,
            'dpd_2m':     no_dpd_2m == 1,
            'dpd_15_3m':  ok_dpd_15_3m == 1,
            'dpd_60_12m': ok_dpd_60_12m == 1,
            'not_ntc':    not_ntc == 1,
        },
        'ram_pl': {
            'age_18_58': (age >= 18) & (age <= 58),
            'score_600': score >= 600,
        },
        'tez': {
            'age_21_58':  (age >= 21) & (age <= 58),
            'score_600':  score >= 600,
            'dpd_30_3m':  ok_dpd_30_3m == 1,
            'not_ntc':    not_ntc == 1,
        },
    }

    df['ineligible_reasons'] = None
    failed_mask = df['eligible'] == 0
    if failed_mask.any():
        failed_idx = df.index[failed_mask]
        parts = []
        for lender, checks in _LENDER_CHECK_SERIES.items():
            # Build a boolean DataFrame: True = check FAILED for this row
            failed_checks = pd.DataFrame(
                {name: ~series.loc[failed_idx].astype(bool) for name, series in checks.items()}
            )
            lender_reasons = failed_checks.apply(
                lambda row: f"{lender}:{('|'.join(n for n, f in row.items() if f))}"
                if row.any() else None,
                axis=1,
            )
            parts.append(lender_reasons)

        reasons_df = pd.concat(parts, axis=1)
        df.loc[failed_mask, 'ineligible_reasons'] = reasons_df.apply(
            lambda row: ', '.join(v for v in row if v is not None) or 'no_eligible_lender',
            axis=1,
        ).values

    df['partner'] = PARTNER_NAME
    df = df.drop(columns=_LENDER_COLS, errors='ignore')

    # ── propensity ────────────────────────────────────────────────────────────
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
