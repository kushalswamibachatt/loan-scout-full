"""
Soft pull master table builder.

Reads raw XML rows from the bureau_sb PostgreSQL table, parses each
Experian CPU2CPU response, and produces the same master customer
DataFrame that master_info_builder produces from scrub CSVs.

Output columns are identical so all partner modules (moneyview.py,
prefr.py, hero_fincorp.py) and the propensity scorer work unchanged.
"""

import asyncio
import gc
import html
import logging
import re
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd

from app.services.eligibility.bureau_constants_softpull import (
    PL_BL_CL_CODES, PL_CODES, CC_CODES,
    AL_CODES, HL_LAP_CODES, MFI_CODES, THIN_BUREAU_CODES, AGRI_CODES,
    NEG_SUIT_WD_WO_SAFE, NEG_SUIT_WD_SAFE, NEG_WO_SETTLED_SAFE,
    PHP_NON_DATA_CHARS,
    PHP_THRESH_15, PHP_THRESH_30, PHP_THRESH_60, PHP_THRESH_90,
    PHP_WINDOW_3M, PHP_WINDOW_12M, PHP_WINDOW_24M, PHP_WINDOW_36M,
    SECURED_CODES, PL_NON_MFI_CODES, GUARANTOR_ACCOUNT_HOLDER_CODES,
)

# Borrower-filtered count features (soft-pull). Same column names as the
# scrub builder so api/partners/ram_fincorp.py reads them identically across bureau types.
_BORROWER_COUNT_FEATS = [
    'num_tradelines_borrower', 'num_unsecured_borrower',
    'num_dpd_gt30_6m_borrower', 'num_dpd_ge30_6m_borrower', 'num_active_dpd_ge30_3m_borrower',
    'num_pl_closed_borrower', 'num_pl_lt25k_borrower', 'num_pl_closed_lt25k_borrower', 'num_pl_closed_5k25k_borrower',
]


def _apply_borrower_features(master: 'pd.DataFrame', inserted_at_dt: 'pd.Timestamp') -> None:
    """Finalise RAM_FINCORP columns on a soft-pull master, in place. Counts → int, amount
    sums → float(0), and days/months-since-first derived from oldest_open_borrower. Leaves
    min_pl_amount_borrower / latest_pl_amount_borrower as float (run_checks applies its own -1 default)."""
    for c in _BORROWER_COUNT_FEATS:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)
    for c in ('sum_active_balance_borrower', 'sum_pl_sanctioned_borrower'):
        if c in master.columns:
            master[c] = master[c].fillna(0.0)
    if 'oldest_open_borrower' in master.columns:
        _days = (inserted_at_dt - master['oldest_open_borrower']).dt.days
        master['days_since_first_tl_borrower'] = _days
        master['months_since_first_tl_borrower'] = _days / 30.0
from app.services.propensity_config import (
    PROPENSITY_TICKET_BANDS,
    PROPENSITY_WINDOWS_M,
    PROPENSITY_STALENESS_BUFFER_DAYS,
)

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------ #
# Public entry point
# ------------------------------------------------------------------ #

async def build(inserted_at: str, db_pool, user_pool=None) -> pd.DataFrame:
    """Build master customer table from bureau_sb. Non-blocking.

    raw_report is keyed by user_id, but the master (and everything downstream —
    eligibility_input, the cascade, the serve path) must be keyed by MOBILE. When
    ``user_pool`` is provided we resolve user_id → mobile from the authoritative users
    table; otherwise we fall back to the XML-parsed mobile in each report.
    """
    # Fetch rows on the main event loop (db_pool belongs to it).
    # Pass raw dicts to the thread so no asyncpg objects cross loop boundaries.
    rows = await _fetch_rows(inserted_at, db_pool)
    logger.info('Fetched soft pull rows', extra={'count': len(rows), 'inserted_at': inserted_at})

    user_ids = [row['user_id'] for row in rows if row.get('user_id') is not None]
    uid_to_mobile = await fetch_mobile_by_user_ids(user_pool, user_ids)
    logger.info('Resolved user_id → mobile from user DB',
                extra={'requested': len(user_ids), 'resolved': len(uid_to_mobile),
                       'source': 'user_db' if uid_to_mobile else 'xml_fallback'})
    return await asyncio.to_thread(_build_sync, rows, inserted_at, uid_to_mobile)


async def fetch_mobile_by_user_ids(user_pool, user_ids: list) -> dict[int, str]:
    """Authoritative user_id → mobile mapping from the users table (read-only user DB).

    Returns an empty dict when ``user_pool`` is None (USER_DB unset → XML-mobile fallback)
    or when there are no user_ids. Raises if the user DB is configured but the lookup fails,
    so a misconfigured/unreachable user DB fails the run loudly instead of silently writing
    XML-mobile rows (mirrors partner-recommender)."""
    if not user_pool or not user_ids:
        return {}
    lookup_ids = [int(uid) for uid in user_ids if uid is not None]
    try:
        async with user_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT user_id, mobile FROM users WHERE user_id = ANY($1::bigint[])",
                lookup_ids,
            )
        return {int(r['user_id']): str(r['mobile']) for r in rows if r['mobile']}
    except Exception as exc:  # noqa: BLE001 — configured-but-broken user DB must fail the run
        logger.error(
            "User DB mobile lookup failed — aborting soft_pull (USER_DB configured but "
            "unreachable/unauthorised); fix USER_DB_* or unset USER_DB_NAME to use XML fallback",
            extra={"user_ids": len(lookup_ids), "error": str(exc)},
        )
        raise


async def build_for_user(user_id: str, db_pool, inserted_at: str | None = None) -> pd.DataFrame:
    """Build master customer table for a single user from the latest raw_report row."""
    try:
        lookup_user_id = int(str(user_id).strip())
    except (TypeError, ValueError):
        return pd.DataFrame(columns=_master_columns())

    row = await _fetch_latest_row_for_user(lookup_user_id, db_pool)
    if not row:
        return pd.DataFrame(columns=_master_columns())

    xml_str = (row.get('report') or '').strip()
    if not xml_str:
        return pd.DataFrame(columns=_master_columns())

    report_dt = pd.to_datetime(row.get('report_date'), errors='coerce')
    ref_dt = pd.to_datetime(inserted_at, errors='coerce') if inserted_at else pd.NaT
    if pd.notna(ref_dt):
        inserted_at_dt = ref_dt
    elif pd.notna(report_dt):
        inserted_at_dt = report_dt
    else:
        inserted_at_dt = pd.Timestamp.utcnow().normalize()

    parsed = _parse_xml(xml_str, inserted_at_dt)
    if parsed is None:
        return pd.DataFrame(columns=_master_columns())
    mobile = parsed.get('mobile')
    if not mobile:
        return pd.DataFrame(columns=_master_columns())

    master = pd.DataFrame([{
        'customer_id': mobile,
        'report_date': report_dt if pd.notna(report_dt) else pd.NaT,
        'report_created_at': row.get('created_at'),
        **parsed['feats'],
        'score_v3': parsed.get('score_v3'),
        'age': parsed.get('age'),
        'pincodes': {parsed['pincode']} if parsed.get('pincode') else set(),
    }])
    if master['report_date'].notna().any():
        master['report_date'] = pd.to_datetime(master['report_date'], errors='coerce').dt.normalize()

    feat_names = [
        'num_total_tradelines',
        'num_pl_bl_cl_50k_to_5L', 'num_active_pl_bl_cl', 'num_active_pl', 'num_pl_total',
        'negative_status_count', 'num_dpd_15_3m', 'num_dpd_30_12m', 'num_dpd_60_24m',
        'num_dpd_90_12m', 'num_dpd_90_36m', 'num_cc_overdue_gt_10k',
        'num_other_overdue_gt_5k', 'num_cc_util_gt80',
        # GROMO features
        'num_dpd_0_1m', 'num_dpd_30_3m', 'num_dpd_60_12m', 'num_dpd_40_12m', 'num_dpd_90_24m',
        'num_enq_30d', 'num_enq_90d',
        'num_recent_neg',
        'num_pl_opened_12m', 'num_pl_closed_12m',
        'num_overdue_gt10k_active',
        'num_overdue_gt2k',
    ]
    for c in feat_names:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)
    _apply_borrower_features(master, inserted_at_dt)

    master['is_ntc'] = (master.get('num_total_tradelines', 0) == 0).astype(int)
    if 'oldest_open_dt' in master.columns:
        master['bureau_vintage_yrs'] = (
            (inserted_at_dt - master['oldest_open_dt']).dt.days / 365.25
        ).round(1)
    else:
        master['bureau_vintage_yrs'] = np.nan

    prop_df = _compute_propensity_features({mobile: parsed.get('prop_tradelines', [])}, inserted_at_dt)
    if not prop_df.empty:
        master = master.merge(prop_df, on='customer_id', how='left')

    cube_feat_names = [
        f'prop_vol_{bname}_{wm}m'
        for bname in PROPENSITY_TICKET_BANDS
        for wm in PROPENSITY_WINDOWS_M
    ]
    for c in cube_feat_names:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)

    prop_int_cols = [
        'prop_num_pl_bl_cl_total', 'prop_num_active_raw', 'prop_estimated_active',
        'prop_latest_is_active', 'prop_num_back_to_back',
        'prop_num_closed_3m', 'prop_num_closed_6m', 'prop_num_closed_12m',
    ]
    for c in prop_int_cols:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)

    # ---- Derived Kissht features ----
    master['has_product_holding'] = (
        (master.get('has_pl_bl_ge_1L', 0) > 0) |
        (master.get('has_cc_ge_50k', 0) > 0) |
        (master.get('has_al_ge_5L', 0) > 0) |
        (master.get('has_hl_lap_ge_8L', 0) > 0)
    ).astype(int)
    master['live_loan_change_6m'] = (
        master.get('num_opened_6m', pd.Series(0, index=master.index)) -
        master.get('num_closed_6m', pd.Series(0, index=master.index))
    ).clip(lower=0)
    total_col = master.get('num_total_tradelines', pd.Series(1, index=master.index))
    master['not_only_agri'] = (
        (master['is_ntc'] == 1) |
        (master.get('num_agri_tradelines', 0) < total_col)
    ).astype(int)
    master['not_thin_bureau'] = (
        (master['is_ntc'] == 1) |
        (master.get('num_thin_tradelines', 0) < total_col)
    ).astype(int)
    master['has_mobile_in_bureau'] = (master['is_ntc'] == 0).astype(int)
    return master


# ------------------------------------------------------------------ #
# Sync worker (runs in thread)
# ------------------------------------------------------------------ #

def _build_sync(rows: list[dict], inserted_at: str,
                uid_to_mobile: dict[int, str] | None = None) -> pd.DataFrame:
    logger.info("Building soft pull master table in thread", extra={"count": len(rows)})

    if not rows:
        return pd.DataFrame(columns=_master_columns())

    inserted_at_dt = pd.Timestamp(inserted_at)

    # Everything is keyed by MOBILE (not user_id): the master and all downstream artifacts
    # (eligibility_input, cascade, serve path) key on mobile. Mobile is resolved from the
    # authoritative user DB (uid_to_mobile) with the XML-parsed mobile as fallback.
    user_feats: dict[str, dict] = {}
    # Per-mobile propensity tradeline lists (PL/BL/CL rows only)
    prop_tl: dict[str, list] = {}
    skipped_no_mobile = 0

    for row in rows:
        raw_uid = row.get('user_id')
        xml_str = row.get('report') or ''
        if not xml_str.strip():
            continue

        parsed = _parse_xml(xml_str, inserted_at_dt)
        if parsed is None:
            continue

        # User DB is authoritative; XML-parsed mobile is the fallback.
        mobile: str | None = None
        if uid_to_mobile and raw_uid is not None:
            try:
                mobile = uid_to_mobile.get(int(raw_uid))
            except (TypeError, ValueError):
                mobile = None
        if not mobile:
            mobile = parsed.get('mobile')
        if not mobile:
            skipped_no_mobile += 1
            continue
        mobile = str(mobile)

        user_feats[mobile] = _merge_user_feats(
            user_feats.get(mobile), parsed['feats']
        )
        if parsed['prop_tradelines']:
            prop_tl.setdefault(mobile, []).extend(parsed['prop_tradelines'])

        # Score: keep highest seen across multiple reports for same mobile
        existing = user_feats[mobile]
        s = parsed.get('score_v3')
        if s is not None and (existing.get('score_v3') is None or s > existing['score_v3']):
            existing['score_v3'] = s

        existing.setdefault('age',      parsed.get('age'))
        existing.setdefault('pincodes', set())
        if parsed.get('pincode'):
            existing['pincodes'].add(parsed['pincode'])

    if skipped_no_mobile:
        logger.warning("soft_pull: skipped rows with no resolvable mobile",
                       extra={"skipped_no_mobile": skipped_no_mobile})

    if not user_feats:
        return pd.DataFrame(columns=_master_columns())

    # ---- Build master DataFrame ----
    feat_names = [
        'num_total_tradelines',
        'num_pl_bl_cl_50k_to_5L', 'num_active_pl_bl_cl', 'num_active_pl', 'num_pl_total',
        'negative_status_count',
        'num_dpd_15_3m', 'num_dpd_30_12m', 'num_dpd_60_24m',
        'num_dpd_90_12m', 'num_dpd_90_36m',
        'num_cc_overdue_gt_10k', 'num_other_overdue_gt_5k',
        'num_cc_util_gt80',
        # GROMO features
        'num_dpd_0_1m', 'num_dpd_30_3m', 'num_dpd_60_12m', 'num_dpd_40_12m', 'num_dpd_90_24m',
        'num_enq_30d', 'num_enq_90d',
    ]

    records = []
    for mobile, feats in user_feats.items():
        r = {'customer_id': mobile}
        r.update(feats)
        records.append(r)

    master = pd.DataFrame(records)

    for c in feat_names:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)
    _apply_borrower_features(master, inserted_at_dt)

    # is_ntc: user with no tradelines at all (active or closed)
    # num_active_pl_bl_cl only counts currently open accounts — someone with
    # 5 closed PLs and 0 active is NOT NTC.  Use total tradeline count instead.
    if 'num_total_tradelines' in master.columns:
        master['is_ntc'] = (master['num_total_tradelines'] == 0).astype(int)
    else:
        # Fallback: if user has ANY feature counts > 0, they have tradelines
        tl_indicators = ['num_pl_bl_cl_50k_to_5L', 'num_active_pl_bl_cl', 'negative_status_count',
                         'num_dpd_15_3m', 'num_dpd_30_12m', 'num_dpd_60_24m',
                         'num_dpd_90_12m', 'num_dpd_90_36m',
                         'num_cc_overdue_gt_10k', 'num_other_overdue_gt_5k', 'num_cc_util_gt80']
        present = [c for c in tl_indicators if c in master.columns]
        has_any_tradeline = master[present].sum(axis=1) > 0 if present else False
        has_oldest = master['oldest_open_dt'].notna() if 'oldest_open_dt' in master.columns else False
        master['is_ntc'] = (~(has_any_tradeline | has_oldest)).astype(int)

    # Bureau vintage
    if 'oldest_open_dt' in master.columns:
        master['bureau_vintage_yrs'] = (
            (inserted_at_dt - master['oldest_open_dt']).dt.days / 365.25
        ).round(1)
    else:
        master['bureau_vintage_yrs'] = np.nan

    # ---- Propensity features ----
    cube_feat_names = [
        f'prop_vol_{bname}_{wm}m'
        for bname in PROPENSITY_TICKET_BANDS
        for wm in PROPENSITY_WINDOWS_M
    ]
    prop_df = _compute_propensity_features(prop_tl, inserted_at_dt)
    if not prop_df.empty:
        master = master.merge(prop_df, on='customer_id', how='left')

    for c in cube_feat_names:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)

    prop_int_cols = [
        'prop_num_pl_bl_cl_total', 'prop_num_active_raw', 'prop_estimated_active',
        'prop_latest_is_active', 'prop_num_back_to_back',
        'prop_num_closed_3m', 'prop_num_closed_6m', 'prop_num_closed_12m',
    ]
    for c in prop_int_cols:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)

    # ---- Derived Kissht features ----
    master['has_product_holding'] = (
        (master.get('has_pl_bl_ge_1L', 0) > 0) |
        (master.get('has_cc_ge_50k', 0) > 0) |
        (master.get('has_al_ge_5L', 0) > 0) |
        (master.get('has_hl_lap_ge_8L', 0) > 0)
    ).astype(int)
    master['live_loan_change_6m'] = (
        master.get('num_opened_6m', pd.Series(0, index=master.index)) -
        master.get('num_closed_6m', pd.Series(0, index=master.index))
    ).clip(lower=0)
    # not_only_agri / not_thin_bureau: use num_total_tradelines as denominator
    total_col = master.get('num_total_tradelines', pd.Series(1, index=master.index))
    master['not_only_agri'] = (
        (master['is_ntc'] == 1) |
        (master.get('num_agri_tradelines', 0) < total_col)
    ).astype(int)
    master['not_thin_bureau'] = (
        (master['is_ntc'] == 1) |
        (master.get('num_thin_tradelines', 0) < total_col)
    ).astype(int)
    # Soft pull: has_mobile_in_bureau = 1 if customer has tradelines (non-NTC = mobile was matched)
    master['has_mobile_in_bureau'] = (master['is_ntc'] == 0).astype(int)

    logger.info("Soft pull master table built", extra={
        "total_customers":  len(master),
        "ntc":              int(master['is_ntc'].sum()),
        "has_score":        int(master['score_v3'].notna().sum()) if 'score_v3' in master.columns else 0,
        "has_pincode":      int(master['pincodes'].notna().sum()) if 'pincodes' in master.columns else 0,
        "has_age":          int(master['age'].notna().sum()) if 'age' in master.columns else 0,
    })
    return master


# ------------------------------------------------------------------ #
# DB fetch
# ------------------------------------------------------------------ #

async def _fetch_rows(inserted_at: str, db_pool) -> list[dict]:
    """Fetch the latest raw_report row per user."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT user_id, report, report_date
            FROM (
                SELECT rr.user_id,
                       rr.report,
                       rr.report_date,
                       ROW_NUMBER() OVER (
                           PARTITION BY rr.user_id
                           ORDER BY rr.report_date DESC NULLS LAST, rr.ctid DESC
                       ) AS rn
                FROM raw_report rr
                WHERE rr.user_id IS NOT NULL
            ) sub
            WHERE rn = 1
            """,
        )
    return [dict(r) for r in rows]


async def _fetch_latest_row_for_user(user_id: int, db_pool) -> dict | None:
    """Fetch the latest raw_report row for one user, including created_at for activated_at stamping."""
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT user_id, report, report_date, created_at
            FROM raw_report
            WHERE user_id = $1
            ORDER BY report_date DESC NULLS LAST, created_at DESC NULLS LAST, ctid DESC
            LIMIT 1
            """,
            user_id,
        )
    return dict(row) if row else None


# ------------------------------------------------------------------ #
# Batched fetch (mirrors partner-recommender's softpull_backfill)
# ------------------------------------------------------------------ #

def parse_ts(val: str):
    """Parse a configured created_at bound. Empty/invalid → None (unbounded)."""
    if not val or not str(val).strip():
        return None
    ts = pd.to_datetime(str(val).strip(), errors="coerce")
    return None if pd.isna(ts) else ts.to_pydatetime()


async def fetch_user_ids_batch(bureau_pool, last_user_id, batch_size, from_ts, to_ts) -> list[int]:
    """Cursor-paginated user_ids from raw_report within the created_at window.

    A user with ANY report newer than ``to_ts`` is excluded via ``HAVING MAX(created_at) <= to_ts``
    so we never process a user whose bureau data was partially updated after the cutoff. Ordered by
    user_id so ``last_user_id`` (the last id of the previous page) advances the cursor."""
    conditions = ["user_id IS NOT NULL"]
    params: list = []
    if last_user_id is not None:
        params.append(last_user_id)
        conditions.append(f"user_id > ${len(params)}")
    if from_ts is not None:
        params.append(from_ts)
        conditions.append(f"created_at >= ${len(params)}")
    having = ""
    if to_ts is not None:
        params.append(to_ts)
        having = f"HAVING MAX(created_at) <= ${len(params)}"
    params.append(batch_size)
    where_str = " AND ".join(conditions)
    sql = f"""
        SELECT user_id
        FROM raw_report
        WHERE {where_str}
        GROUP BY user_id
        {having}
        ORDER BY user_id
        LIMIT ${len(params)}
    """
    async with bureau_pool.acquire() as conn:
        rows = await conn.fetch(sql, *params)
    return [int(r["user_id"]) for r in rows]


async def fetch_latest_rows_for_user_ids(bureau_pool, user_ids, from_ts, to_ts) -> list[dict]:
    """Latest in-window raw_report row per user_id (ROW_NUMBER=1 by report_date/created_at)."""
    if not user_ids:
        return []
    params: list = [user_ids]
    range_clauses = []
    if from_ts is not None:
        params.append(from_ts)
        range_clauses.append(f"rr.created_at >= ${len(params)}")
    if to_ts is not None:
        params.append(to_ts)
        range_clauses.append(f"rr.created_at <= ${len(params)}")
    range_where = ("AND " + " AND ".join(range_clauses)) if range_clauses else ""
    sql = f"""
        SELECT user_id, report, report_date, created_at
        FROM (
            SELECT rr.user_id, rr.report, rr.report_date, rr.created_at,
                   ROW_NUMBER() OVER (
                       PARTITION BY rr.user_id
                       ORDER BY rr.report_date DESC NULLS LAST,
                                rr.created_at DESC NULLS LAST,
                                rr.ctid DESC
                   ) AS rn
            FROM raw_report rr
            WHERE rr.user_id = ANY($1::bigint[])
              {range_where}
        ) sub
        WHERE rn = 1
    """
    async with bureau_pool.acquire() as conn:
        rows = await conn.fetch(sql, *params)
    return [dict(r) for r in rows]


def build_master_from_rows(rows, inserted_at, uid_to_mobile=None):
    """Build the soft_pull master (keyed by mobile) from a list of raw_report rows. Public alias
    over _build_sync for the batched pipeline; run under asyncio.to_thread by the caller."""
    return _build_sync(rows, inserted_at, uid_to_mobile)


# ------------------------------------------------------------------ #
# XML parsing
# ------------------------------------------------------------------ #

def _parse_xml(xml_str: str, inserted_at_dt: pd.Timestamp) -> dict | None:
    """
    Parse a single Experian CPU2CPU XML response.

    Returns a dict with:
        feats          — aggregated feature dict (sum across all tradelines)
        prop_tradelines — list of {open_dt, closed_dt, orig_loan_am} for PL/BL/CL
        score_v3       — bureau score (int or None)
        age            — int or None
        pincode        — int or None
    """
    try:
        decoded = html.unescape(xml_str.strip())
        root = ET.fromstring(decoded)
    except ET.ParseError:
        return None

    # ---- Score ----
    score_v3 = None
    score_el = root.find('.//BureauScore')
    if score_el is not None and score_el.text:
        try:
            val = int(score_el.text.strip().lstrip('0') or '0')
            if val > 0:   # 0 / '000' means no score — keep None
                score_v3 = val
        except ValueError:
            pass

    # ---- Age from DOB ----
    age = None
    dob = pd.NaT
    for path in (
        './/Date_Of_Birth_Applicant',
        './/CAIS_Holder_Details/Date_of_birth',
        './/CAIS_Holder_ID_Details/Date_of_birth',
    ):
        dob_el = root.find(path)
        if dob_el is None or not dob_el.text or not dob_el.text.strip():
            continue
        try:
            dob_val = _safe_date(dob_el.text.strip())
            if pd.notna(dob_val):
                dob = dob_val
                break
        except Exception:
            continue
    if pd.notna(dob):
        age = int((inserted_at_dt - dob).days // 365)

    # ---- Pincode ----
    # NOTE: ElementTree elements are falsy when they have no child elements (regardless of text),
    # so `or` chaining does not work here. Must use explicit is-not-None + text checks.
    pincode = None
    for _pin_path in (
        './/Current_Applicant_Address_Details/PINCode',
        './/PINCode',
        './/ZIP_Postal_Code_non_normalized',
        './/ZIP_Postal_Code',
    ):
        _el = root.find(_pin_path)
        if _el is not None and _el.text and _el.text.strip().isdigit():
            try:
                pincode = int(_el.text.strip())
            except ValueError:
                pass
            break

    mobile = None
    for path in (
        './/MobileNo',
        './/Mobile_No',
        './/Mobile_Number',
        './/MobilePhoneNumber',
        './/Applicant_Mobile_Telephone_Number',
        './/Telephone_Number_Mobile',
        './/Current_Applicant_Details/MobileNo',
    ):
        mobile_el = root.find(path)
        if mobile_el is not None and mobile_el.text:
            mobile = _safe_mobile(mobile_el.text)
            if mobile:
                break

    # ---- Tradeline aggregation ----
    feats = {k: 0 for k in [
        'num_total_tradelines',
        'num_pl_bl_cl_50k_to_5L', 'num_active_pl_bl_cl', 'num_active_pl', 'num_pl_total',
        'negative_status_count',
        'num_dpd_15_3m', 'num_dpd_30_12m', 'num_dpd_60_24m',
        'num_dpd_90_12m', 'num_dpd_90_36m',
        'num_cc_overdue_gt_10k', 'num_other_overdue_gt_5k',
        'num_cc_util_gt80',
        # Kissht features
        'num_dpd_0_2m', 'num_dpd_30_6m',
        'num_active_non_cc', 'num_active_total', 'num_active_pl_lte_50k',
        'num_mfi_tradelines', 'num_agri_tradelines', 'num_thin_tradelines',
        'num_writeoff_24m', 'num_any_overdue', 'num_any_chargeoff',
        'has_pl_bl_ge_1L', 'has_cc_ge_50k', 'has_al_ge_5L', 'has_hl_lap_ge_8L',
        'num_opened_6m', 'num_closed_6m',
        # GROMO features
        'num_dpd_0_1m', 'num_dpd_30_3m', 'num_dpd_60_12m',
        'num_dpd_40_12m',   # conservative: PHP bin '2'=30-59 cannot distinguish ≤40 from ≤59
        'num_dpd_90_24m',
        # Enquiry counts — defaulted to 0; XML CAPS tag names unverified from sample
        # TODO: parse from XML CAPS section once tag names confirmed
        'num_enq_30d', 'num_enq_90d',
        # CreditSea feature
        'num_recent_neg',
        # PaisaBoxx features — personal-loan recency (open/close within 12m)
        'num_pl_opened_12m', 'num_pl_closed_12m',
        # Prefr (new gating) feature — overdue >Rs.10k on any active tradeline
        'num_overdue_gt10k_active',
        # Kissht (proposed gating) feature — any tradeline overdue >Rs.2k
        'num_overdue_gt2k',
        # Borrower-filtered counts + amount sums (soft-pull)
        *_BORROWER_COUNT_FEATS,
        'sum_active_balance_borrower', 'sum_pl_sanctioned_borrower',
    ]}
    oldest_open_dt = None
    # Borrower-filtered non-additive aggregates (handled like oldest_open_dt, NOT summed)
    oldest_open_borrower = None     # min OPEN_DT over borrower tradelines
    min_pl_amount_borrower = None        # min orig (>0) over borrower PL tradelines
    latest_pl_amount_borrower = None     # orig of latest-opened borrower PL
    latest_pl_open_borrower = None     # open_dt of that latest borrower PL
    prop_tradelines = []

    for acc in root.findall('.//CAIS_Account_DETAILS'):

        def _txt(tag: str) -> str:
            el = acc.find(tag)
            return (el.text or '').strip() if el is not None else ''

        acct_type     = _txt('Account_Type')
        orig_loan_am  = _safe_num(_txt('Highest_Credit_or_Original_Loan_Amount'))
        balance_am    = _safe_num(_txt('Current_Balance'))
        past_due_am   = _safe_num(_txt('Amount_Past_Due'))
        credit_lim_am = _safe_num(_txt('Credit_Limit_Amount'))
        charge_off_am = _safe_num(_txt('Original_Charge_Off_Amount'))
        open_dt       = _safe_date(_txt('Open_Date'))
        closed_dt     = _safe_date(_txt('Date_Closed'))
        wo_date       = _safe_date(_txt('WriteOffStatusDate'))
        php           = _txt('Payment_History_Profile')
        acct_holder   = _txt('AccountHoldertypeCode')   # RAM borrower filter (Appendix I)

        suit_wd_wo    = _txt('SuitFiledWillfulDefaultWrittenOffStatus')
        suit_wd       = _txt('SuitFiled_WilfulDefault')
        wo_settled    = _txt('Written_off_Settled_Status')

        is_pl_bl_cl = acct_type in PL_BL_CL_CODES
        is_pl       = acct_type in PL_CODES
        is_cc       = acct_type in CC_CODES
        is_al       = acct_type in AL_CODES
        is_hl_lap   = acct_type in HL_LAP_CODES
        is_mfi      = acct_type in MFI_CODES
        is_thin     = acct_type in THIN_BUREAU_CODES
        is_agri     = acct_type in AGRI_CODES
        is_active   = (closed_dt is None or pd.isna(closed_dt))

        is_neg = (
            suit_wd_wo not in NEG_SUIT_WD_WO_SAFE
            or suit_wd not in NEG_SUIT_WD_SAFE
            or wo_settled not in NEG_WO_SETTLED_SAFE
        )

        cutoff_24m = inserted_at_dt - pd.DateOffset(months=24)
        cutoff_12m = inserted_at_dt - pd.DateOffset(months=12)
        cutoff_6m  = inserted_at_dt - pd.DateOffset(months=6)

        feats['num_total_tradelines'] += 1

        # Eligibility features
        if is_pl_bl_cl and 50_000 < orig_loan_am <= 500_000:
            feats['num_pl_bl_cl_50k_to_5L'] += 1
        if is_pl_bl_cl and is_active:
            feats['num_active_pl_bl_cl'] += 1
        if is_pl and is_active:
            feats['num_active_pl'] += 1
        if is_pl:
            feats['num_pl_total'] += 1
        if is_neg:
            feats['negative_status_count'] += 1

        # DPD from Payment_History_Profile
        if php:
            if _php_hit(php, 1,              '1'):            feats['num_dpd_0_1m']   += 1
            if _php_hit(php, 2,              '1'):            feats['num_dpd_0_2m']   += 1
            if _php_hit(php, PHP_WINDOW_3M,  PHP_THRESH_15):  feats['num_dpd_15_3m']  += 1
            if _php_hit(php, PHP_WINDOW_3M,  PHP_THRESH_30):  feats['num_dpd_30_3m']  += 1
            if _php_hit(php, 6,              PHP_THRESH_30):  feats['num_dpd_30_6m']  += 1
            if _php_hit(php, PHP_WINDOW_12M, PHP_THRESH_30):  feats['num_dpd_30_12m'] += 1
            if _php_hit(php, PHP_WINDOW_12M, PHP_THRESH_30):  feats['num_dpd_40_12m'] += 1  # conservative: PHP bin '2'=30-59; ≤40 indistinguishable from ≤59
            if _php_hit(php, PHP_WINDOW_12M, PHP_THRESH_60):  feats['num_dpd_60_12m'] += 1
            if _php_hit(php, PHP_WINDOW_24M, PHP_THRESH_60):  feats['num_dpd_60_24m'] += 1
            if _php_hit(php, PHP_WINDOW_12M, PHP_THRESH_90):  feats['num_dpd_90_12m'] += 1
            if _php_hit(php, PHP_WINDOW_24M, PHP_THRESH_90):  feats['num_dpd_90_24m'] += 1
            if _php_hit(php, PHP_WINDOW_36M, PHP_THRESH_90):  feats['num_dpd_90_36m'] += 1

        # Overdue checks
        if is_cc and past_due_am > 10_000:
            feats['num_cc_overdue_gt_10k'] += 1
        if not is_cc and past_due_am > 5_000:
            feats['num_other_overdue_gt_5k'] += 1
        if past_due_am > 0:
            feats['num_any_overdue'] += 1
        if charge_off_am > 0:
            feats['num_any_chargeoff'] += 1

        # CC utilization
        if is_cc and is_active and credit_lim_am > 0:
            if (balance_am / credit_lim_am) > 0.80:
                feats['num_cc_util_gt80'] += 1

        # Kissht features
        if not is_cc and is_active:
            feats['num_active_non_cc'] += 1
        if is_active:
            feats['num_active_total'] += 1
        if is_pl and is_active and orig_loan_am <= 50_000:
            feats['num_active_pl_lte_50k'] += 1
        if is_mfi:
            feats['num_mfi_tradelines'] += 1
        if is_agri:
            feats['num_agri_tradelines'] += 1
        if is_thin:
            feats['num_thin_tradelines'] += 1
        if is_neg and wo_date is not None and pd.notna(wo_date) and wo_date >= cutoff_24m:
            feats['num_writeoff_24m'] += 1
        # CreditSea: negative tradeline still active OR closed within last 24 months
        if is_neg and (
            is_active or (closed_dt is not None and pd.notna(closed_dt) and closed_dt >= cutoff_24m)
        ):
            feats['num_recent_neg'] += 1
        if is_pl_bl_cl and orig_loan_am >= 100_000:
            feats['has_pl_bl_ge_1L'] += 1
        if is_cc and credit_lim_am >= 50_000:
            feats['has_cc_ge_50k'] += 1
        if is_al and orig_loan_am >= 500_000:
            feats['has_al_ge_5L'] += 1
        if is_hl_lap and orig_loan_am >= 800_000:
            feats['has_hl_lap_ge_8L'] += 1
        if open_dt is not None and pd.notna(open_dt) and open_dt >= cutoff_6m:
            feats['num_opened_6m'] += 1
        if closed_dt is not None and pd.notna(closed_dt) and closed_dt >= cutoff_6m:
            feats['num_closed_6m'] += 1
        # PaisaBoxx: personal-loan tradelines opened / closed within last 12 months
        if is_pl and open_dt is not None and pd.notna(open_dt) and open_dt >= cutoff_12m:
            feats['num_pl_opened_12m'] += 1
        if is_pl and closed_dt is not None and pd.notna(closed_dt) and closed_dt >= cutoff_12m:
            feats['num_pl_closed_12m'] += 1
        # Prefr (new gating): overdue > Rs.10k on any ACTIVE tradeline (any account type)
        if is_active and past_due_am > 10000:
            feats['num_overdue_gt10k_active'] += 1
        # Kissht (proposed gating): any tradeline (active or closed) overdue > Rs.2,000
        if past_due_am > 2000:
            feats['num_overdue_gt2k'] += 1

        # ---- Borrower-filtered tradeline features (soft-pull) ----
        # borrower = AccountHoldertypeCode NOT in {Authorized User, Guarantor, Deceased}.
        # unsecured = acct_type NOT in SECURED_CODES. PL = PL_NON_MFI_CODES (PL-only).
        # PHP DPD: thresh '2' = 30-59; >30 and >=30 are indistinguishable in PHP bins, so
        # num_dpd_gt30_6m_borrower is computed conservatively the same as >=30 (matches the existing
        # num_dpd_40_12m convention). closed_dt parse may not match all Account_Status codes.
        is_borrower = acct_holder not in GUARANTOR_ACCOUNT_HOLDER_CODES
        if is_borrower:
            is_pl_borrower  = acct_type in PL_NON_MFI_CODES
            unsec_mask  = acct_type not in SECURED_CODES
            feats['num_tradelines_borrower'] += 1
            if unsec_mask:
                feats['num_unsecured_borrower'] += 1
            if php and _php_hit(php, 6, PHP_THRESH_30):
                feats['num_dpd_gt30_6m_borrower'] += 1
                feats['num_dpd_ge30_6m_borrower'] += 1
            if is_active and php and _php_hit(php, PHP_WINDOW_3M, PHP_THRESH_30):
                feats['num_active_dpd_ge30_3m_borrower'] += 1
            if is_pl_borrower and not is_active:
                feats['num_pl_closed_borrower'] += 1
            if is_pl_borrower and 0 < orig_loan_am < 25_000:
                feats['num_pl_lt25k_borrower'] += 1
                if not is_active:
                    feats['num_pl_closed_lt25k_borrower'] += 1
            if is_pl_borrower and not is_active and 5_000 <= orig_loan_am <= 25_000:
                feats['num_pl_closed_5k25k_borrower'] += 1
            if is_active:
                feats['sum_active_balance_borrower'] += balance_am
            if is_pl_borrower:
                feats['sum_pl_sanctioned_borrower'] += orig_loan_am
            if open_dt is not None and pd.notna(open_dt):
                if oldest_open_borrower is None or open_dt < oldest_open_borrower:
                    oldest_open_borrower = open_dt
            if is_pl_borrower and orig_loan_am > 0:
                if min_pl_amount_borrower is None or orig_loan_am < min_pl_amount_borrower:
                    min_pl_amount_borrower = orig_loan_am
                if open_dt is not None and pd.notna(open_dt):
                    if latest_pl_open_borrower is None or open_dt > latest_pl_open_borrower:
                        latest_pl_open_borrower = open_dt
                        latest_pl_amount_borrower = orig_loan_am

        # Bureau vintage
        if open_dt is not None and pd.notna(open_dt):
            if oldest_open_dt is None or open_dt < oldest_open_dt:
                oldest_open_dt = open_dt

        # Propensity: collect PL/BL/CL rows
        if is_pl_bl_cl:
            prop_tradelines.append({
                'open_dt':      open_dt,
                'closed_dt':    closed_dt,
                'orig_loan_am': orig_loan_am,
            })

    if oldest_open_dt is not None:
        feats['oldest_open_dt'] = oldest_open_dt
    # Borrower-filtered non-additive aggregates (only set when present; merged via min/latest rules)
    if oldest_open_borrower is not None:
        feats['oldest_open_borrower'] = oldest_open_borrower
    if min_pl_amount_borrower is not None:
        feats['min_pl_amount_borrower'] = min_pl_amount_borrower
    if latest_pl_amount_borrower is not None:
        feats['latest_pl_amount_borrower'] = latest_pl_amount_borrower
        feats['latest_pl_open_borrower'] = latest_pl_open_borrower

    # ---- Enquiry counts from CAPS_Summary ----
    # TotalCAPS_Summary is a direct child of root — pre-aggregated by Experian.
    # CAPSLast30Days / CAPSLast90Days count credit enquiries; Total* includes non-credit.
    # Using credit-only (CAPS_Summary inside the CAPS root element) for InCred gating.
    caps_summary = root.find('CAPS/CAPS_Summary')
    if caps_summary is not None:
        def _int_el(el_name: str) -> int:
            el = caps_summary.find(el_name)
            try:
                return int(el.text or '0') if el is not None else 0
            except (ValueError, TypeError):
                return 0
        feats['num_enq_30d'] = _int_el('CAPSLast30Days')
        feats['num_enq_90d'] = _int_el('CAPSLast90Days')

    return {
        'feats':           feats,
        'prop_tradelines': prop_tradelines,
        'score_v3':        score_v3,
        'age':             age,
        'pincode':         pincode,
        'mobile':          mobile,
    }


# ------------------------------------------------------------------ #
# Propensity feature computation (mirrors master_info_builder logic)
# ------------------------------------------------------------------ #

def _compute_propensity_features(
    prop_tl: dict[str, list],
    inserted_at_dt: pd.Timestamp,
) -> pd.DataFrame:
    """
    Compute tenure, cyclicality, cube, and latest-loan features
    from collected PL/BL/CL tradelines per user.
    """
    if not prop_tl:
        return pd.DataFrame(columns=['customer_id'])

    rows = []
    for uid, tls in prop_tl.items():
        for tl in tls:
            rows.append({'customer_id': uid, **tl})

    # No PL/BL/CL tradelines for any user (thin-file / no-loan) → no columns to compute.
    # Without this, pd.DataFrame([]) has no 'open_dt' column and the next line KeyErrors.
    # (prop_tl can be a non-empty dict whose lists are all empty — e.g. single-user path.)
    if not rows:
        return pd.DataFrame(columns=['customer_id'])

    pl = pd.DataFrame(rows)
    pl['open_dt']   = pd.to_datetime(pl['open_dt'],   errors='coerce')
    pl['closed_dt'] = pd.to_datetime(pl['closed_dt'], errors='coerce')

    result_frames = []

    # Total PL/BL/CL count
    total_count = pl.groupby('customer_id').size().reset_index(name='prop_num_pl_bl_cl_total')
    result_frames.append(total_count)

    # Ticket × time cube (vectorised per user)
    cube_feat_names = [
        f'prop_vol_{bname}_{wm}m'
        for bname in PROPENSITY_TICKET_BANDS
        for wm in PROPENSITY_WINDOWS_M
    ]
    months_since_open = (
        (inserted_at_dt - pl['open_dt']).dt.days / 30.44
    ).fillna(9999)
    cube_data = {'customer_id': pl['customer_id'].values}
    for bname, (lo, hi) in PROPENSITY_TICKET_BANDS.items():
        band_mask = (
            (pl['orig_loan_am'] > lo) & (pl['orig_loan_am'] <= hi)
            if lo > 0
            else (pl['orig_loan_am'] <= hi)
        )
        for wm in PROPENSITY_WINDOWS_M:
            col = f'prop_vol_{bname}_{wm}m'
            cube_data[col] = (band_mask & (months_since_open <= wm)).astype(int).values
    cube_df = pd.DataFrame(cube_data)
    result_frames.append(
        cube_df.groupby('customer_id', sort=False)[cube_feat_names].sum().reset_index()
    )

    # Tenure (closed loans)
    closed = pl[pl['closed_dt'].notna()].copy()
    if not closed.empty:
        closed['tenure_m'] = (closed['closed_dt'] - closed['open_dt']).dt.days / 30.44
        tenure_df = closed.groupby('customer_id').agg(
            prop_avg_tenure_m_closed=('tenure_m', 'mean'),
        ).reset_index()
        result_frames.append(tenure_df)

        # Closure velocity
        closed['months_since_closed'] = (inserted_at_dt - closed['closed_dt']).dt.days / 30.44
        for window, col_name in [
            (3,  'prop_num_closed_3m'),
            (6,  'prop_num_closed_6m'),
            (12, 'prop_num_closed_12m'),
        ]:
            cl_w = (
                closed[closed['months_since_closed'] <= window]
                .groupby('customer_id').size()
                .reset_index(name=col_name)
            )
            result_frames.append(cl_w)

    # Active count (raw)
    active = pl[pl['closed_dt'].isna()].copy()
    active_count = active.groupby('customer_id').size().reset_index(name='prop_num_active_raw')
    result_frames.append(active_count)

    # Estimated active (tenure-projected with staleness buffer)
    if not active.empty:
        if not closed.empty:
            avg_tenure = closed.groupby('customer_id')['tenure_m'].mean().reset_index(
                name='_avg_tenure_m'
            )
            active_proj = active.merge(avg_tenure, on='customer_id', how='left')
            has_tenure = active_proj['_avg_tenure_m'].notna()
            active_proj['_expected_close'] = pd.NaT
            active_proj.loc[has_tenure, '_expected_close'] = (
                active_proj.loc[has_tenure, 'open_dt']
                + pd.to_timedelta(
                    active_proj.loc[has_tenure, '_avg_tenure_m'] * 30.44, unit='D'
                )
            )
            active_proj['_likely_active'] = (
                active_proj['_expected_close'].isna()
                | (
                    active_proj['_expected_close']
                    > (inserted_at_dt - pd.Timedelta(days=PROPENSITY_STALENESS_BUFFER_DAYS))
                )
            ).astype(int)
            est_df = (
                active_proj.groupby('customer_id')['_likely_active']
                .sum()
                .reset_index(name='prop_estimated_active')
            )
        else:
            est_df = active_count.rename(
                columns={'prop_num_active_raw': 'prop_estimated_active'}
            )
        result_frames.append(est_df)

    # Latest loan snapshot
    latest = (
        pl.sort_values('open_dt', ascending=False)
        .drop_duplicates('customer_id', keep='first')
        .copy()
    )
    latest['prop_months_since_last'] = (
        (inserted_at_dt - latest['open_dt']).dt.days / 30.44
    )
    latest['prop_latest_is_active'] = latest['closed_dt'].isna().astype(int)
    latest_df = latest[
        ['customer_id', 'orig_loan_am', 'prop_months_since_last', 'prop_latest_is_active']
    ].rename(columns={'orig_loan_am': 'prop_latest_ticket'})
    result_frames.append(latest_df)

    # Cyclicality: gap between consecutive PL/BL/CL opens
    pl_sorted = pl.sort_values(['customer_id', 'open_dt'])
    pl_sorted['_prev_closed_dt'] = pl_sorted.groupby('customer_id')['closed_dt'].shift(1)
    pl_sorted['_gap_days'] = (
        pl_sorted['open_dt'] - pl_sorted['_prev_closed_dt']
    ).dt.days

    valid_gaps = pl_sorted[pl_sorted['_gap_days'].notna()].copy()
    if not valid_gaps.empty:
        valid_gaps['_gap_rank'] = valid_gaps.groupby('customer_id')['open_dt'].rank(
            method='first', ascending=False
        )
        last_3 = valid_gaps[valid_gaps['_gap_rank'] <= 3]
        gap_stats = last_3.groupby('customer_id').agg(
            prop_mean_gap_days=('_gap_days', 'mean'),
            prop_gap_days_std=('_gap_days', 'std'),
        ).reset_index()
        gap_stats['prop_gap_days_std'] = gap_stats['prop_gap_days_std'].fillna(0)
        result_frames.append(gap_stats)

        btb = (
            valid_gaps[valid_gaps['_gap_days'] <= 30]
            .groupby('customer_id').size()
            .reset_index(name='prop_num_back_to_back')
        )
        result_frames.append(btb)

    # Max concurrent PL/BL/CL (sweep-line)
    opens  = pl[['customer_id', 'open_dt']].rename(columns={'open_dt': '_dt'}).copy()
    opens['_delta'] = 1
    closes = pl[pl['closed_dt'].notna()][['customer_id', 'closed_dt']].rename(
        columns={'closed_dt': '_dt'}
    ).copy()
    closes['_delta'] = -1
    events = pd.concat([opens, closes], ignore_index=True).dropna(subset=['_dt'])
    if not events.empty:
        events = events.sort_values(['customer_id', '_dt'])
        events['_running'] = events.groupby('customer_id')['_delta'].cumsum()
        max_conc = (
            events.groupby('customer_id')['_running']
            .max()
            .reset_index(name='prop_max_concurrent')
        )
        result_frames.append(max_conc)

    out = result_frames[0]
    for df in result_frames[1:]:
        out = out.merge(df, on='customer_id', how='left')

    del pl, pl_sorted; gc.collect()
    return out


# ------------------------------------------------------------------ #
# Helpers
# ------------------------------------------------------------------ #

def _safe_num(val: str) -> float:
    """Parse a numeric string, stripping leading zeros. Returns 0.0 on failure."""
    v = (val or '').strip().lstrip('0') or '0'
    try:
        return float(v)
    except ValueError:
        return 0.0


def _safe_mobile(val: str) -> str | None:
    """Extract a 10-digit mobile number when present."""
    digits = re.sub(r"\D", "", (val or "").strip())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def _safe_date(val: str):
    """Parse a date string (DD/MM/YYYY or YYYYMMDD). Returns pd.Timestamp or None."""
    v = (val or '').strip()
    if not v or v in ('0', '00000000'):
        return None
    try:
        if len(v) == 8 and v.isdigit():
            return pd.to_datetime(v, format='%Y%m%d', errors='coerce')
        return pd.to_datetime(v, dayfirst=True, errors='coerce')
    except Exception:
        return None


def _php_hit(php: str, window: int, threshold: str) -> bool:
    """
    Returns True if any char in php[:window] represents DPD >= threshold.

    DPD codes are strictly numeric digits:
      '0' = 0 DPD, '1' = 1-29, '2' = 30-59, '3' = 60-89,
      '4' = 90-119, '5' = 120-149, '6' = 180+
    Asset classification letters (S, B, D, M, L) are NOT DPD codes and must
    be ignored — plain char comparison (ch >= threshold) would incorrectly
    match them because uppercase letters are > digits in ASCII.
    """
    DPD_DIGITS = {'0', '1', '2', '3', '4', '5', '6'}
    for ch in (php or '')[:window]:
        if ch in DPD_DIGITS and ch >= threshold:
            return True
    return False


def _merge_user_feats(existing: dict | None, new_feats: dict) -> dict:
    """
    Merge two feature dicts for the same user (sum numeric, keep earliest oldest_open_dt).
    Called when a user has multiple reports in bureau_sb for the same date.
    """
    if existing is None:
        return dict(new_feats)

    int_keys = [
        'num_total_tradelines',
        'num_pl_bl_cl_50k_to_5L', 'num_active_pl_bl_cl', 'num_active_pl', 'num_pl_total',
        'negative_status_count',
        'num_dpd_15_3m', 'num_dpd_30_12m', 'num_dpd_60_24m',
        'num_dpd_90_12m', 'num_dpd_90_36m',
        'num_cc_overdue_gt_10k', 'num_other_overdue_gt_5k',
        'num_cc_util_gt80',
        # Kissht features
        'num_dpd_0_2m', 'num_dpd_30_6m',
        'num_active_non_cc', 'num_active_total', 'num_active_pl_lte_50k',
        'num_mfi_tradelines', 'num_agri_tradelines', 'num_thin_tradelines',
        'num_writeoff_24m', 'num_any_overdue', 'num_any_chargeoff',
        'has_pl_bl_ge_1L', 'has_cc_ge_50k', 'has_al_ge_5L', 'has_hl_lap_ge_8L',
        'num_opened_6m', 'num_closed_6m',
        # GROMO features
        'num_dpd_0_1m', 'num_dpd_30_3m', 'num_dpd_60_12m', 'num_dpd_40_12m', 'num_dpd_90_24m',
        'num_enq_30d', 'num_enq_90d',
        # CreditSea feature
        'num_recent_neg',
        # PaisaBoxx features
        'num_pl_opened_12m', 'num_pl_closed_12m',
        # Prefr (new gating) feature
        'num_overdue_gt10k_active',
        # Kissht (proposed gating) feature
        'num_overdue_gt2k',
    ]
    for k in int_keys:
        existing[k] = existing.get(k, 0) + new_feats.get(k, 0)

    # Borrower-filtered additive keys (counts + amount sums)
    for k in _BORROWER_COUNT_FEATS + ['sum_active_balance_borrower', 'sum_pl_sanctioned_borrower']:
        existing[k] = existing.get(k, 0) + new_feats.get(k, 0)

    # Keep earliest open date
    e_dt = existing.get('oldest_open_dt')
    n_dt = new_feats.get('oldest_open_dt')
    if n_dt is not None:
        existing['oldest_open_dt'] = n_dt if e_dt is None else min(e_dt, n_dt)

    # Borrower-filtered non-additive: earliest borrower open, min PL orig, latest-opened PL orig
    re_dt, rn_dt = existing.get('oldest_open_borrower'), new_feats.get('oldest_open_borrower')
    if rn_dt is not None:
        existing['oldest_open_borrower'] = rn_dt if re_dt is None else min(re_dt, rn_dt)
    re_mp, rn_mp = existing.get('min_pl_amount_borrower'), new_feats.get('min_pl_amount_borrower')
    if rn_mp is not None:
        existing['min_pl_amount_borrower'] = rn_mp if re_mp is None else min(re_mp, rn_mp)
    re_lo, rn_lo = existing.get('latest_pl_open_borrower'), new_feats.get('latest_pl_open_borrower')
    if rn_lo is not None and (re_lo is None or rn_lo > re_lo):
        existing['latest_pl_open_borrower'] = rn_lo
        existing['latest_pl_amount_borrower'] = new_feats.get('latest_pl_amount_borrower')

    return existing


def _master_columns() -> list[str]:
    return [
        'customer_id', 'is_ntc', 'num_total_tradelines',
        'num_pl_bl_cl_50k_to_5L', 'num_active_pl_bl_cl', 'num_active_pl', 'num_pl_total',
        'negative_status_count',
        'num_dpd_15_3m', 'num_dpd_30_12m', 'num_dpd_60_24m',
        'num_dpd_90_12m', 'num_dpd_90_36m',
        'num_cc_overdue_gt_10k', 'num_other_overdue_gt_5k',
        'num_cc_util_gt80',
        # GROMO features
        'num_dpd_0_1m', 'num_dpd_30_3m', 'num_dpd_60_12m', 'num_dpd_40_12m', 'num_dpd_90_24m',
        'num_enq_30d', 'num_enq_90d',
        # CreditSea feature
        'num_recent_neg',
        # PaisaBoxx features
        'num_pl_opened_12m', 'num_pl_closed_12m',
        # Prefr (new gating) feature
        'num_overdue_gt10k_active',
        # Kissht (proposed gating) feature
        'num_overdue_gt2k',
        'score_v3', 'age', 'pincodes', 'bureau_vintage_yrs',
    ]
