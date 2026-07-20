"""
Tradeline aggregation + master customer table builder.
Equivalent to prototype step5_build_master().

Reads raw RPT_*.(txt/csv) files directly from GCS (no cleaned CSV
intermediates). Column names are lowercased after read, matching the same
normalisation that the ingest pipeline applies before BQ load.

Runs in asyncio.to_thread() to avoid blocking the event loop during heavy pandas work.
"""

import asyncio
import ctypes
import gc
import logging
import os
import sqlite3
import tempfile
from datetime import datetime

import numpy as np
import pandas as pd

# Force glibc to return freed pages to the OS after each chunk.
# gc.collect() returns memory to Python's allocator pool but not to the OS;
# over hundreds of chunk iterations the process RSS grows monotonically.
# malloc_trim(0) is Linux-only — silently a no-op on other platforms.
try:
    _libc = ctypes.CDLL('libc.so.6')
except OSError:
    _libc = None

def _malloc_trim() -> None:
    if _libc is not None:
        try:
            _libc.malloc_trim(0)
        except Exception:
            pass

from app.clients import gcs as gcs_client
from app.services.features.bureau_registry import get_bureau_config
from app.config import get_settings
from app.services.propensity_config import (
    PROPENSITY_TICKET_BANDS,
    PROPENSITY_WINDOWS_M,
    PROPENSITY_STALENESS_BUFFER_DAYS
)

logger = logging.getLogger(__name__)


def _resolve_raw_file(raw_prefix: str, expected_name: str) -> tuple[str, str]:
    """Resolve file in GCS by name, allowing .txt/.csv interchange."""
    expected_path = f"{raw_prefix}/{expected_name}"
    blobs = set(gcs_client.list_blobs(expected_path))
    if expected_path in blobs:
        sep = ',' if expected_name.lower().endswith('.csv') else '|'
        return expected_path, sep

    stem = expected_name.rsplit('.', 1)[0]
    for ext, sep in (('.txt', '|'), ('.csv', ',')):
        candidate = f"{raw_prefix}/{stem}{ext}"
        if candidate in blobs:
            return candidate, sep

    raise FileNotFoundError(
        f"Missing expected raw file in GCS: {expected_name} (.txt/.csv) under {raw_prefix}"
    )


async def build_v2(inserted_at: str, bureau_type: str, job_id: str | None = None) -> dict:
    """Build component DataFrames from raw RPT_*.txt files on GCS. Non-blocking.
    Returns a components dict — never merges into a full master to keep peak RAM bounded.
    Use build_mini_master() to materialise a mini-master for a customer batch.
    Replaces build() — see commented original at the bottom of this file.
    """
    if bureau_type == "soft_pull":
        raise ValueError(
            "gcs_builder handles scrub bureau_type only; use softpull_builder for soft_pull"
        )
    return await asyncio.to_thread(_build_sync_v2, inserted_at, bureau_type, job_id)


def build_mini_master(components: dict, batch_cids) -> pd.DataFrame:
    """
    Merge component DataFrames for a batch of customer_ids into a mini-master.
    components must be the dict returned by build().  batch_cids is a numpy array or list.
    Each component DF is already indexed by customer_id — reindex is O(k) not O(n).
    """
    idx = pd.Index(batch_cids, name='customer_id')

    master = pd.DataFrame({'customer_id': batch_cids})
    master['is_ntc'] = (~master['customer_id'].isin(components['agg_df'].index)).astype(int)

    for key in ('agg_df', 'score_df', 'age_df', 'pin_df'):
        df = components[key]
        if not df.empty:
            master = master.merge(df.reindex(idx).reset_index(), on='customer_id', how='left')

    if 'enq_df' in components and not components['enq_df'].empty:
        enq = components['enq_df']
        master = master.merge(enq.reindex(idx).reset_index(), on='customer_id', how='left')
        master['num_enq_30d'] = master['num_enq_30d'].fillna(0).astype(int)
        master['num_enq_90d'] = master['num_enq_90d'].fillna(0).astype(int)
    else:
        master['num_enq_30d'] = 0
        master['num_enq_90d'] = 0

    vdf = components['vintage_df']
    if not vdf.empty:
        master = master.merge(
            vdf[['bureau_vintage_yrs']].reindex(idx).reset_index(),
            on='customer_id', how='left',
        )
    if 'bureau_vintage_yrs' not in master.columns:
        master['bureau_vintage_yrs'] = np.nan

    for key in ('cube_df', 'prop_df'):
        df = components[key]
        if not df.empty and len(df.columns) > 0:
            master = master.merge(df.reindex(idx).reset_index(), on='customer_id', how='left')

    # Borrower-filtered amount/min/latest features (left NaN where absent; ram_fincorp.py
    # applies its own defaults — sums treated as 0, min/latest/vintage as -1).
    borrower_df = components.get('borrower_df')
    if borrower_df is not None and not borrower_df.empty and len(borrower_df.columns) > 0:
        master = master.merge(borrower_df.reindex(idx).reset_index(), on='customer_id', how='left')
        for c in ('sum_active_balance_borrower', 'sum_pl_sanctioned_borrower'):
            if c in master.columns:
                master[c] = master[c].fillna(0)

    _apply_mini_master_features(master, components['feat_names'], components['cube_feat_names'])
    return master


def _apply_mini_master_features(master: pd.DataFrame, feat_names: list, cube_feat_names: list) -> None:
    """Apply fillna defaults and all derived features to a mini-master chunk. Modifies in-place."""
    for c in feat_names:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)
    for c in cube_feat_names:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)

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
    master['not_only_agri'] = (
        (master['is_ntc'] == 1) |
        (master.get('num_agri_tradelines', 0) < master.get('num_all_tradelines', pd.Series(1, index=master.index)))
    ).astype(int)
    master['not_thin_bureau'] = (
        (master['is_ntc'] == 1) |
        (master.get('num_thin_tradelines', 0) < master.get('num_all_tradelines', pd.Series(1, index=master.index)))
    ).astype(int)
    master['has_mobile_in_bureau'] = 1

    prop_int_cols = [
        'prop_num_pl_bl_cl_total', 'prop_num_active_raw', 'prop_estimated_active',
        'prop_latest_is_active', 'prop_num_back_to_back',
        'prop_num_closed_3m', 'prop_num_closed_6m', 'prop_num_closed_12m',
    ]
    for c in prop_int_cols:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)


def _build_sync_v2(inserted_at: str, bureau_type: str, job_id: str | None = None) -> dict:
    """Synchronous master table build — called via asyncio.to_thread() from build_v2().
    Returns components dict; never merges into a full master.
    Replaces _build_sync() — see commented original at the bottom of this file.
    """
    cfg = get_bureau_config(bureau_type)
    PL_BL_CL_CODES = cfg.PL_BL_CL_CODES
    PL_CODES = cfg.PL_CODES
    CC_CODES = cfg.CC_CODES
    NEG_ASSET_CLASS = cfg.NEG_ASSET_CLASS
    NEG_SUIT_WILFUL = cfg.NEG_SUIT_WILFUL
    NEG_WO_SETTLED = cfg.NEG_WO_SETTLED
    DPD_12 = cfg.DPD_12
    DPD_24 = cfg.DPD_24
    DPD_36 = cfg.DPD_36
    TRD_COLS = cfg.TRD_COLS
    AL_CODES = getattr(cfg, 'AL_CODES', set())
    HL_LAP_CODES = getattr(cfg, 'HL_LAP_CODES', set())
    MFI_CODES = getattr(cfg, 'MFI_CODES', set())
    THIN_BUREAU_CODES = getattr(cfg, 'THIN_BUREAU_CODES', set())
    AGRI_CODES = getattr(cfg, 'AGRI_CODES', set())

    inserted_at_dt = pd.Timestamp(inserted_at)
    raw_prefix = cfg.GCS_RAW_PATH_TEMPLATE.format(inserted_at=inserted_at)
    bucket = get_settings().gcs_bucket_name

    # --- Tradelines — chunked ---
    logger.info("Processing tradelines", extra={"file": cfg.TRADELINE_FILE})
    trd_path, trd_sep = _resolve_raw_file(raw_prefix, cfg.TRADELINE_FILE)

    feat_names = [
        'num_pl_bl_cl_50k_to_5L', 'num_active_pl_bl_cl', 'num_active_pl',
        'negative_status_count',
        'num_dpd_15_3m', 'num_dpd_30_12m', 'num_dpd_60_24m', 'num_dpd_90_12m', 'num_dpd_90_36m',
        'num_cc_overdue_gt_10k', 'num_other_overdue_gt_5k',
        'num_cc_util_gt80',
        # Kissht-specific features
        'num_all_tradelines',
        'num_dpd_0_2m', 'num_dpd_30_6m',
        'num_active_non_cc', 'num_active_total', 'num_active_pl_lte_50k',
        'num_mfi_tradelines', 'num_agri_tradelines', 'num_thin_tradelines',
        'num_writeoff_24m', 'num_any_overdue', 'num_any_chargeoff',
        'has_pl_bl_ge_1L', 'has_cc_ge_50k', 'has_al_ge_5L', 'has_hl_lap_ge_8L',
        'num_opened_6m', 'num_closed_6m',
        # GROMO features
        'num_dpd_0_1m', 'num_dpd_30_3m', 'num_dpd_60_12m', 'num_dpd_40_12m', 'num_dpd_90_24m',
        # CreditSea feature
        'num_recent_neg',
        # PaisaBoxx features — personal-loan recency (open/close within 12m)
        'num_pl_opened_12m', 'num_pl_closed_12m',
        # Prefr (new gating) feature — overdue >Rs.10k on any active tradeline
        'num_overdue_gt10k_active',
        # Kissht (proposed gating) feature — any tradeline overdue >Rs.2k
        'num_overdue_gt2k',
        # Generic borrower-filtered loan-mix features — (responsibility_cd not in {4,19,20}).
        # Counts only; amount/min/latest aggregations are returned separately as borrower_df.
        'num_tradelines_borrower', 'num_unsecured_borrower',
        'num_dpd_gt30_6m_borrower', 'num_dpd_ge30_6m_borrower', 'num_active_dpd_ge30_3m_borrower',
        'num_pl_closed_borrower', 'num_pl_lt25k_borrower', 'num_pl_closed_lt25k_borrower', 'num_pl_closed_5k25k_borrower',
        # Generic total personal-loan account count (all PL, active+closed; NOT borrower-filtered)
        'num_pl_total',
    ]

    # Propensity: cube feature names (band × window)
    cube_feat_names = [
        f'prop_vol_{bname}_{wm}m'
        for bname in PROPENSITY_TICKET_BANDS
        for wm in PROPENSITY_WINDOWS_M
    ]

    agg_df = pd.DataFrame()     # running customer-level sum — replaces agg_chunks list
    cube_df = pd.DataFrame()    # running cube sum — replaces cube_chunks list
    vintage_series = pd.Series(dtype='datetime64[ns]')  # running min — replaces vintage_chunks list

    # --- Borrower-filtered code sets (scrub bureau only; empty elsewhere) ---
    secured_codes_set = getattr(cfg, 'SECURED_CODES', set())
    GUARANTOR_RESP = getattr(cfg, 'GUARANTOR_RESPONSIBILITY_CODES', set())
    borrower_enabled = bool(secured_codes_set)   # only the scrub config defines these
    amt_df_borrower = pd.DataFrame()        # running sum of ram amount features (float)
    min_open_borrower = pd.Series(dtype='datetime64[ns]')   # running min OPEN_DT over borrower TLs
    min_pl_borrower = pd.Series(dtype='float64')            # running min PL orig (>0) over borrower TLs
    latest_pl_borrower = pd.DataFrame()        # running (open_dt, orig) of latest-opened borrower PL
    db_fd, db_path = tempfile.mkstemp(suffix='.db')
    os.close(db_fd)
    prop_conn = sqlite3.connect(db_path)
    prop_conn.execute("PRAGMA journal_mode=WAL")
    prop_conn.execute("PRAGMA synchronous=NORMAL")
    prop_conn.execute("PRAGMA cache_size = -131072")  # 128 MB page cache — speeds up B-tree reads during paging
    prop_conn.execute(
        "CREATE TABLE propensity_tl "
        "(customer_id TEXT, open_dt TEXT, closed_dt TEXT, orig_loan_am REAL)"
    )
    prop_conn.commit()
    logger.info("Propensity SQLite temp file created",
                extra={"db_path": db_path, "job_id": job_id})
    t0 = datetime.now()
    total_rows = 0

    for chunk in gcs_client.stream_txt_chunks(
        trd_path, chunk_size=get_settings().chunk_size,
        bucket_name=bucket, sep=trd_sep, usecols=lambda c: c.strip().lower() in set(TRD_COLS),
    ):
        chunk.columns = chunk.columns.str.lower().str.strip()
        n = len(chunk)
        total_rows += n

        chunk['orig_loan_am']    = pd.to_numeric(chunk['orig_loan_am'], errors='coerce').fillna(0)
        chunk['balance_am']      = pd.to_numeric(chunk['balance_am'], errors='coerce').fillna(0)
        chunk['past_due_am']     = pd.to_numeric(chunk['past_due_am'], errors='coerce').fillna(0)
        chunk['credit_limit_am'] = pd.to_numeric(chunk['credit_limit_am'], errors='coerce').fillna(0)
        chunk['charge_off_am']   = pd.to_numeric(chunk.get('charge_off_am', 0), errors='coerce').fillna(0)
        chunk['acct_type_cd']    = pd.to_numeric(chunk['acct_type_cd'], errors='coerce').fillna(-1).astype(int)
        chunk['open_dt']         = pd.to_datetime(chunk['open_dt'], dayfirst=True, errors='coerce')
        chunk['closed_dt_dt']    = pd.to_datetime(chunk.get('closed_dt'), dayfirst=True, errors='coerce')
        chunk['write_off_dt']    = pd.to_datetime(chunk.get('write_off_status_dt'), dayfirst=True, errors='coerce')

        dpd_present = [c for c in DPD_36 if c in chunk.columns]
        chunk[dpd_present] = chunk[dpd_present].apply(pd.to_numeric, errors='coerce').fillna(0)

        is_pl_bl_cl = chunk['acct_type_cd'].isin(PL_BL_CL_CODES)
        is_pl       = chunk['acct_type_cd'].isin(PL_CODES)
        is_cc       = chunk['acct_type_cd'].isin(CC_CODES)
        is_al       = chunk['acct_type_cd'].isin(AL_CODES)
        is_hl_lap   = chunk['acct_type_cd'].isin(HL_LAP_CODES)
        is_mfi      = chunk['acct_type_cd'].isin(MFI_CODES)
        is_thin     = chunk['acct_type_cd'].isin(THIN_BUREAU_CODES)
        is_agri     = chunk['acct_type_cd'].isin(AGRI_CODES)
        is_active   = chunk['closed_dt'].isna() | (chunk['closed_dt'].astype(str).str.strip() == '')

        _asset = chunk['asset_class_cd'].astype(str).str.strip()
        _suit  = chunk['suit_filed_willful_dflt'].astype(str).str.strip()
        _wo    = chunk['written_off_and_settled_status'].astype(str).str.strip()
        is_neg = _asset.isin(NEG_ASSET_CLASS) | _suit.isin(NEG_SUIT_WILFUL) | _wo.isin(NEG_WO_SETTLED)

        d1  = [c for c in DPD_12[:1] if c in chunk.columns]
        d2  = [c for c in DPD_12[:2] if c in chunk.columns]
        d3  = [c for c in DPD_12[:3] if c in chunk.columns]
        d6  = [c for c in DPD_12[:6] if c in chunk.columns]
        d12 = [c for c in DPD_12 if c in chunk.columns]
        d24 = [c for c in DPD_24 if c in chunk.columns]
        d36 = [c for c in DPD_36 if c in chunk.columns]

        has_dpd0_1   = (chunk[d1].values > 0).any(axis=1) if d1 else np.zeros(n, dtype=bool)
        has_dpd0_2   = (chunk[d2].values > 0).any(axis=1) if d2 else np.zeros(n, dtype=bool)
        has_dpd15_3  = (chunk[d3].values >= 15).any(axis=1) if d3 else np.zeros(n, dtype=bool)
        has_dpd30_3  = (chunk[d3].values >= 30).any(axis=1) if d3 else np.zeros(n, dtype=bool)
        has_dpd30_6  = (chunk[d6].values >= 30).any(axis=1) if d6 else np.zeros(n, dtype=bool)
        has_dpd30_12 = (chunk[d12].values >= 30).any(axis=1) if d12 else np.zeros(n, dtype=bool)
        has_dpd40_12 = (chunk[d12].values >= 40).any(axis=1) if d12 else np.zeros(n, dtype=bool)
        has_dpd60_12 = (chunk[d12].values >= 60).any(axis=1) if d12 else np.zeros(n, dtype=bool)
        has_dpd60_24 = (chunk[d24].values >= 60).any(axis=1) if d24 else np.zeros(n, dtype=bool)
        has_dpd90_12 = (chunk[d12].values >= 90).any(axis=1) if d12 else np.zeros(n, dtype=bool)
        has_dpd90_24 = (chunk[d24].values >= 90).any(axis=1) if d24 else np.zeros(n, dtype=bool)
        has_dpd90_36 = (chunk[d36].values >= 90).any(axis=1) if d36 else np.zeros(n, dtype=bool)

        cutoff_24m = inserted_at_dt - pd.DateOffset(months=24)
        cutoff_6m  = inserted_at_dt - pd.DateOffset(months=6)
        has_wo_24m = is_neg & chunk['write_off_dt'].notna() & (chunk['write_off_dt'] >= cutoff_24m)
        opened_6m  = chunk['open_dt'].notna() & (chunk['open_dt'] >= cutoff_6m)
        closed_6m  = chunk['closed_dt_dt'].notna() & (chunk['closed_dt_dt'] >= cutoff_6m)
        # CreditSea: negative tradeline still active OR closed within last 24 months
        recent_neg = is_neg & (
            is_active | (chunk['closed_dt_dt'].notna() & (chunk['closed_dt_dt'] >= cutoff_24m))
        )
        # PaisaBoxx: personal-loan tradelines opened / closed within the last 12 months
        cutoff_12m = inserted_at_dt - pd.DateOffset(months=12)
        pl_opened_12m = is_pl & chunk['open_dt'].notna() & (chunk['open_dt'] >= cutoff_12m)
        pl_closed_12m = is_pl & chunk['closed_dt_dt'].notna() & (chunk['closed_dt_dt'] >= cutoff_12m)
        # Prefr (new gating): overdue > Rs.10k on any ACTIVE tradeline (any account type)
        overdue_gt10k_active = is_active & (chunk['past_due_am'] > 10000)
        # Kissht (proposed gating): any tradeline (active or closed) overdue > Rs.2,000
        overdue_gt2k = chunk['past_due_am'] > 2000

        # Borrower-filtered tradeline features (defs locked from
        # novScrubBRE_RG.ipynb). borrower = responsibility_cd NOT in {4,19,20}; blanks kept.
        # Unsecured = acct_type NOT in secured_codes_set. PL = PL_CODES (already {123,187,245,242}).
        _resp = pd.to_numeric(chunk.get('responsibility_cd'), errors='coerce')
        is_borrower = (~_resp.isin(GUARANTOR_RESP)).values                 # True = primary borrower
        unsec_mask = (~chunk['acct_type_cd'].isin(secured_codes_set)).values
        act_arr = is_active.values
        pl_mask = is_pl.values
        orig_arr = chunk['orig_loan_am'].values                     # numeric, fillna 0 above
        # DPD: max over months 1–6 (>30 and ≥30) and active max over months 1–3 (≥30)
        dpd_gt30_6m_mask = (chunk[d6].values > 30).any(axis=1) if d6 else np.zeros(n, dtype=bool)
        pl_lt25k_mask        = pl_mask & (orig_arr > 0) & (orig_arr < 25000)
        pl_lt25k_mask_closed = pl_mask & (~act_arr) & (orig_arr > 0) & (orig_arr < 25000)
        pl_mask_5k25k_closed = pl_mask & (~act_arr) & (orig_arr >= 5000) & (orig_arr <= 25000)

        feat_arr = np.column_stack([
            (is_pl_bl_cl & (chunk['orig_loan_am'] > 50000) & (chunk['orig_loan_am'] <= 500000)).values,
            (is_pl_bl_cl & is_active).values,
            (is_pl & is_active).values,
            is_neg.values,
            has_dpd15_3,
            has_dpd30_12,
            has_dpd60_24,
            has_dpd90_12,
            has_dpd90_36,
            (is_cc & (chunk['past_due_am'] > 10000)).values,
            (~is_cc & (chunk['past_due_am'] > 5000)).values,
            (is_cc & is_active & (chunk['credit_limit_am'] > 0) &
             ((chunk['balance_am'] / chunk['credit_limit_am'].replace(0, np.nan)) > 0.80).fillna(False)).values,
            # Kissht features
            np.ones(n, dtype=np.int32),
            has_dpd0_2.astype(np.int32),
            has_dpd30_6.astype(np.int32),
            (~is_cc & is_active).values.astype(np.int32),
            is_active.values.astype(np.int32),
            (is_pl & is_active & (chunk['orig_loan_am'] <= 50000)).values.astype(np.int32),
            is_mfi.values.astype(np.int32),
            is_agri.values.astype(np.int32),
            is_thin.values.astype(np.int32),
            has_wo_24m.values.astype(np.int32),
            (chunk['past_due_am'] > 0).values.astype(np.int32),
            (chunk['charge_off_am'] > 0).values.astype(np.int32),
            (is_pl_bl_cl & (chunk['orig_loan_am'] >= 100000)).values.astype(np.int32),
            (is_cc & (chunk['credit_limit_am'] >= 50000)).values.astype(np.int32),
            (is_al & (chunk['orig_loan_am'] >= 500000)).values.astype(np.int32),
            (is_hl_lap & (chunk['orig_loan_am'] >= 800000)).values.astype(np.int32),
            opened_6m.values.astype(np.int32),
            closed_6m.values.astype(np.int32),
            # GROMO features
            has_dpd0_1.astype(np.int32),
            has_dpd30_3.astype(np.int32),
            has_dpd60_12.astype(np.int32),
            has_dpd40_12.astype(np.int32),
            has_dpd90_24.astype(np.int32),
            recent_neg.values.astype(np.int32),                        # num_recent_neg
            pl_opened_12m.values.astype(np.int32),                     # num_pl_opened_12m
            pl_closed_12m.values.astype(np.int32),                     # num_pl_closed_12m
            overdue_gt10k_active.values.astype(np.int32),              # num_overdue_gt10k_active
            overdue_gt2k.values.astype(np.int32),                      # num_overdue_gt2k
            # Borrower-filtered counts (all borrower-filtered) — order matches feat_names
            is_borrower.astype(np.int32),                                    # num_tradelines_borrower
            (is_borrower & unsec_mask).astype(np.int32),                      # num_unsecured_borrower
            (is_borrower & dpd_gt30_6m_mask).astype(np.int32),                  # num_dpd_gt30_6m_borrower
            (is_borrower & has_dpd30_6).astype(np.int32),                    # num_dpd_ge30_6m_borrower
            (is_borrower & act_arr & has_dpd30_3).astype(np.int32),          # num_active_dpd_ge30_3m_borrower
            (is_borrower & pl_mask & (~act_arr)).astype(np.int32),            # num_pl_closed_borrower
            (is_borrower & pl_lt25k_mask).astype(np.int32),                   # num_pl_lt25k_borrower
            (is_borrower & pl_lt25k_mask_closed).astype(np.int32),            # num_pl_closed_lt25k_borrower
            (is_borrower & pl_mask_5k25k_closed).astype(np.int32),            # num_pl_closed_5k25k_borrower
            is_pl.values.astype(np.int32),                             # num_pl_total (all PL)
        ]).astype(np.int32)

        # Vectorized per-chunk aggregation (replaces per-row Python loop)
        chunk_feat = pd.DataFrame(feat_arr, columns=feat_names)
        chunk_feat['customer_id'] = chunk['customer_id'].values
        chunk_agg = chunk_feat.groupby('customer_id', sort=False)[feat_names].sum()
        agg_df = chunk_agg if agg_df.empty else agg_df.add(chunk_agg, fill_value=0)
        del chunk_agg

        # --- Borrower-filtered amount/min/latest aggregations (parallel to feat_arr counts) ---
        if borrower_enabled:
            _cid = chunk['customer_id'].values
            # running sum of amounts: active balance (any type) and PL original
            amt_chunk_borrower = pd.DataFrame({
                'customer_id': _cid,
                'sum_active_balance_borrower': np.where(is_borrower & act_arr, chunk['balance_am'].values, 0.0),
                'sum_pl_sanctioned_borrower':    np.where(is_borrower & pl_mask, orig_arr, 0.0),
            }).groupby('customer_id', sort=False)[['sum_active_balance_borrower', 'sum_pl_sanctioned_borrower']].sum()
            amt_df_borrower = amt_chunk_borrower if amt_df_borrower.empty else amt_df_borrower.add(amt_chunk_borrower, fill_value=0)

            # running min OPEN_DT over borrower tradelines (vintage — days/months since 1st)
            _mo_mask = is_borrower & chunk['open_dt'].notna().values
            if _mo_mask.any():
                _cmo = pd.DataFrame({'customer_id': _cid[_mo_mask],
                                     'open_dt': chunk['open_dt'].values[_mo_mask]}
                                    ).groupby('customer_id')['open_dt'].min()
                min_open_borrower = _cmo if min_open_borrower.empty else pd.concat([min_open_borrower, _cmo]).groupby(level=0).min()

            # running min PL original (orig > 0) over borrower PL tradelines
            _pl_amt_mask = is_borrower & pl_mask & (orig_arr > 0)
            if _pl_amt_mask.any():
                _cmin = pd.DataFrame({'customer_id': _cid[_pl_amt_mask],
                                      'orig': orig_arr[_pl_amt_mask]}
                                     ).groupby('customer_id')['orig'].min()
                min_pl_borrower = _cmin if min_pl_borrower.empty else pd.concat([min_pl_borrower, _cmin]).groupby(level=0).min()

            # running latest-opened borrower PL (orig of the TL with max OPEN_DT)
            _pl_dt_mask = _pl_amt_mask & chunk['open_dt'].notna().values
            if _pl_dt_mask.any():
                _pv = pd.DataFrame({'customer_id': _cid[_pl_dt_mask],
                                    'open_dt': chunk['open_dt'].values[_pl_dt_mask],
                                    'orig': orig_arr[_pl_dt_mask]})
                _idx = _pv.groupby('customer_id')['open_dt'].idxmax()
                _cl = _pv.loc[_idx, ['customer_id', 'open_dt', 'orig']]
                latest_pl_borrower = _cl if latest_pl_borrower.empty else pd.concat([latest_pl_borrower, _cl], ignore_index=True)
                _li = latest_pl_borrower.groupby('customer_id')['open_dt'].idxmax()
                latest_pl_borrower = latest_pl_borrower.loc[_li, ['customer_id', 'open_dt', 'orig']].reset_index(drop=True)

        # Vectorized oldest open date per customer
        valid_dates = chunk[chunk['open_dt'].notna()][['customer_id', 'open_dt']]
        if not valid_dates.empty:
            chunk_vintage = valid_dates.groupby('customer_id')['open_dt'].min()
            if vintage_series.empty:
                vintage_series = chunk_vintage
            else:
                vintage_series = pd.concat([vintage_series, chunk_vintage]).groupby(level=0).min()

        # ---- PROPENSITY: ticket × time cube (additive per chunk) ----
        plblcl = chunk[is_pl_bl_cl].copy()
        if not plblcl.empty:
            amt = plblcl['orig_loan_am']
            months_since_open = (
                (inserted_at_dt - plblcl['open_dt']).dt.days / 30.44
            ).fillna(9999)

            cube_data = {'customer_id': plblcl['customer_id'].values}
            for bname, (lo, hi) in PROPENSITY_TICKET_BANDS.items():
                band_mask = (amt > lo) & (amt <= hi) if lo > 0 else (amt <= hi)
                for wm in PROPENSITY_WINDOWS_M:
                    col = f'prop_vol_{bname}_{wm}m'
                    cube_data[col] = (band_mask & (months_since_open <= wm)).astype(int).values

            cube_chunk = pd.DataFrame(cube_data)
            chunk_cube = cube_chunk.groupby('customer_id', sort=False)[cube_feat_names].sum()
            cube_df = chunk_cube if cube_df.empty else cube_df.add(chunk_cube, fill_value=0)

            plblcl[['customer_id', 'open_dt', 'closed_dt', 'orig_loan_am']].to_sql(
                'propensity_tl', prop_conn, if_exists='append', index=False
            )

        elapsed = (datetime.now() - t0).seconds
        logger.info("Tradeline chunk processed",
                    extra={"total_rows": total_rows, "elapsed_s": elapsed})
        del chunk, chunk_feat
        gc.collect()
        _malloc_trim()  # return freed pages to OS — prevents RSS growth over many iterations

    # agg_df already holds the running customer-level sum — just reset index
    if not agg_df.empty:
        agg_df = agg_df.reset_index()
    else:
        agg_df = pd.DataFrame(columns=['customer_id'] + feat_names)
    gc.collect()

    # Bureau vintage — running min already in vintage_series
    if not vintage_series.empty:
        vintage_df = vintage_series.reset_index()
        vintage_df.columns = ['customer_id', 'oldest_open_dt']
        vintage_df['bureau_vintage_yrs'] = (
            (inserted_at_dt - vintage_df['oldest_open_dt']).dt.days / 365.25
        ).round(1)
    else:
        vintage_df = pd.DataFrame(columns=['customer_id', 'oldest_open_dt', 'bureau_vintage_yrs'])
    del vintage_series; gc.collect()

    # --- Borrower-filtered amount/min/latest component (borrower-filtered) ---
    # Columns consumed by api/partners/ram_fincorp.py. days/months since first borrower
    # tradeline; min & latest-opened PL original; summed active balance & PL sanctioned.
    BORROWER_AMT_COLS = ['sum_active_balance_borrower', 'sum_pl_sanctioned_borrower',
                    'days_since_first_tl_borrower', 'months_since_first_tl_borrower',
                    'min_pl_amount_borrower', 'latest_pl_amount_borrower']
    if borrower_enabled and not amt_df_borrower.empty:
        borrower_df = amt_df_borrower.reset_index()
        _mo = min_open_borrower.reset_index()
        _mo.columns = ['customer_id', '_min_open_borrower']
        borrower_df = borrower_df.merge(_mo, on='customer_id', how='left')
        borrower_df['days_since_first_tl_borrower']   = (inserted_at_dt - borrower_df['_min_open_borrower']).dt.days
        borrower_df['months_since_first_tl_borrower'] = (inserted_at_dt - borrower_df['_min_open_borrower']).dt.days / 30.0
        _mp = min_pl_borrower.reset_index()
        _mp.columns = ['customer_id', 'min_pl_amount_borrower']
        borrower_df = borrower_df.merge(_mp, on='customer_id', how='left')
        if not latest_pl_borrower.empty:
            borrower_df = borrower_df.merge(
                latest_pl_borrower[['customer_id', 'orig']].rename(columns={'orig': 'latest_pl_amount_borrower'}),
                on='customer_id', how='left')
        else:
            borrower_df['latest_pl_amount_borrower'] = np.nan
        borrower_df = borrower_df[['customer_id'] + BORROWER_AMT_COLS]
    else:
        borrower_df = pd.DataFrame(columns=['customer_id'] + BORROWER_AMT_COLS)
    del amt_df_borrower, min_open_borrower, min_pl_borrower, latest_pl_borrower; gc.collect()

    # cube_df already holds the running cube sum — just reset index
    if not cube_df.empty:
        cube_df = cube_df.reset_index()
    else:
        cube_df = pd.DataFrame(columns=['customer_id'] + cube_feat_names)
    gc.collect()

    # Propensity: page through SQLite to compute features without loading all rows into RAM
    prop_row_count = prop_conn.execute("SELECT COUNT(*) FROM propensity_tl").fetchone()[0]
    logger.info("Propensity tradelines written to SQLite",
                extra={"prop_rows": prop_row_count, "job_id": job_id})
    prop_conn.execute("CREATE INDEX idx_prop_cid ON propensity_tl(customer_id)")
    prop_conn.execute("CREATE TEMP TABLE _page_cids (customer_id TEXT PRIMARY KEY)")
    prop_conn.commit()
    cids = [r[0] for r in prop_conn.execute("SELECT DISTINCT customer_id FROM propensity_tl").fetchall()]
    total_pages = (len(cids) + get_settings().prop_tl_page_size - 1) // get_settings().prop_tl_page_size if cids else 0
    logger.info("Propensity paging started",
                extra={"distinct_cids": len(cids), "pages": total_pages,
                       "page_size": get_settings().prop_tl_page_size, "job_id": job_id})
    prop_pages = []
    try:
        for i in range(0, len(cids), get_settings().prop_tl_page_size):
            page_cids = cids[i:i + get_settings().prop_tl_page_size]
            prop_conn.execute("DELETE FROM _page_cids")
            prop_conn.executemany("INSERT INTO _page_cids VALUES (?)", [(c,) for c in page_cids])
            prop_conn.commit()
            page_df = pd.read_sql(
                "SELECT t.customer_id, t.open_dt, t.closed_dt, t.orig_loan_am "
                "FROM propensity_tl t INNER JOIN _page_cids p ON t.customer_id = p.customer_id",
                prop_conn,
            )
            page_df['customer_id'] = pd.to_numeric(page_df['customer_id'], errors='coerce')
            page_df['open_dt'] = pd.to_datetime(page_df['open_dt'], errors='coerce')
            prop_pages.append(_compute_propensity_features([page_df], inserted_at_dt))
            del page_df; gc.collect()
            page_num = i // get_settings().prop_tl_page_size + 1
            if page_num % 10 == 0 or page_num == total_pages:
                logger.info("Propensity paging progress",
                            extra={"page": page_num, "of": total_pages,
                                   "cids_done": min(i + get_settings().prop_tl_page_size, len(cids)),
                                   "job_id": job_id})
    except Exception:
        logger.error("Propensity SQLite paging failed",
                     extra={"db_path": db_path, "pages_done": len(prop_pages),
                            "of": total_pages, "job_id": job_id},
                     exc_info=True)
        raise
    finally:
        prop_conn.close()
        try:
            os.unlink(db_path)
            logger.info("Propensity SQLite temp file deleted", extra={"db_path": db_path, "job_id": job_id})
        except OSError as e:
            logger.warning("Could not delete propensity SQLite temp file",
                           extra={"db_path": db_path, "error": str(e), "job_id": job_id})
    prop_df = pd.concat(prop_pages, ignore_index=True) if prop_pages else pd.DataFrame(columns=['customer_id'])
    logger.info("Propensity features computed",
                extra={"result_rows": len(prop_df), "job_id": job_id})
    del prop_pages, cids; gc.collect()

    logger.info(
        "Tradelines done",
        extra={"total_rows": total_rows, "customers": len(agg_df)},
    )

    # --- Score ---
    score_stem = cfg.SCORE_FILE.rsplit('.', 1)[0].lower()
    logger.info("Processing scores", extra={"file": cfg.SCORE_FILE})
    score_path, score_sep = _resolve_raw_file(raw_prefix, cfg.SCORE_FILE)
    score_df = _load_score_df_streaming(score_path, score_sep, score_stem, cfg)
    logger.info("Scores loaded", extra={"customers": len(score_df)})

    # --- Age from DOB ---
    logger.info("Processing DOB", extra={"file": cfg.NAME_DOB_FILE})
    dob_path, dob_sep = _resolve_raw_file(raw_prefix, cfg.NAME_DOB_FILE)
    age_df = _load_age_df_streaming(dob_path, dob_sep, cfg, inserted_at_dt)
    logger.info("DOB loaded", extra={"customers": len(age_df)})

    # --- Pincode ---
    logger.info("Processing addresses", extra={"file": cfg.ADDRESS_FILE})
    addr_path, addr_sep = _resolve_raw_file(raw_prefix, cfg.ADDRESS_FILE)
    pin_df = _load_pincode_df_streaming(addr_path, addr_sep, cfg)
    logger.info("Addresses loaded", extra={"customers": len(pin_df)})

    # --- Enquiry counts (RPT_ENQ.txt) — GROMO features ---
    enq_df = pd.DataFrame(columns=['customer_id', 'num_enq_30d', 'num_enq_90d'])
    if hasattr(cfg, 'ENQUIRY_FILE'):
        try:
            enq_path, enq_sep = _resolve_raw_file(raw_prefix, cfg.ENQUIRY_FILE)
            logger.info("Processing enquiries", extra={"file": cfg.ENQUIRY_FILE})
            enq_df = _load_enquiry_df_streaming(enq_path, enq_sep, inserted_at_dt)
            logger.info("Enquiries loaded", extra={"customers": len(enq_df)})
        except FileNotFoundError:
            logger.warning("Enquiry file not found — num_enq_30d/90d will be 0",
                           extra={"file": cfg.ENQUIRY_FILE})

    # --- Return components indexed by customer_id — no full merge ---
    # pipeline.py calls build_mini_master() per CHUNK_SIZE customer batch.
    # All component DFs are set_index(customer_id) so batch reindex is O(k) not O(n).
    all_cids = pd.concat([
        agg_df[['customer_id']],
        score_df[['customer_id']],
        age_df[['customer_id']],
    ], ignore_index=True).drop_duplicates('customer_id')['customer_id'].values

    logger.info("All source tables loaded",
                extra={"total_customers": len(all_cids), "job_id": job_id})

    return {
        'all_cids':      all_cids,
        'agg_df':        agg_df.set_index('customer_id'),
        'score_df':      score_df.set_index('customer_id'),
        'age_df':        age_df.set_index('customer_id'),
        'pin_df':        pin_df.set_index('customer_id'),
        'enq_df':        enq_df.set_index('customer_id') if not enq_df.empty else enq_df,
        'vintage_df':    vintage_df.set_index('customer_id') if not vintage_df.empty else vintage_df,
        'cube_df':       cube_df.set_index('customer_id'),
        'prop_df':       prop_df.set_index('customer_id') if not prop_df.empty and 'customer_id' in prop_df.columns else prop_df,
        'borrower_df':        borrower_df.set_index('customer_id') if not borrower_df.empty else borrower_df,
        'amt_cols_borrower':  BORROWER_AMT_COLS,
        'feat_names':    feat_names,
        'cube_feat_names': cube_feat_names,
    }


def _normalise_raw_chunk(chunk: pd.DataFrame, renames: dict | None = None) -> pd.DataFrame:
    """Apply the same column normalization as ingest without holding a full file."""
    chunk.columns = chunk.columns.str.lower().str.strip()
    if renames:
        chunk.rename(columns=renames, inplace=True)
    return chunk


def _load_score_df_streaming(score_path: str, score_sep: str,
                             score_stem: str, cfg) -> pd.DataFrame:
    """Stream score rows and keep only max score per customer."""
    score_parts: list[pd.DataFrame] = []
    renames = cfg.FILE_COLUMN_RENAMES.get(score_stem, {})
    for chunk in gcs_client.stream_txt_chunks(
        score_path, get_settings().chunk_size, get_settings().gcs_bucket_name, sep=score_sep,
    ):
        chunk = _normalise_raw_chunk(chunk, renames)
        if 'customer_id' not in chunk.columns or cfg.SCORE_COLUMN not in chunk.columns:
            continue
        chunk[cfg.SCORE_COLUMN] = pd.to_numeric(chunk[cfg.SCORE_COLUMN], errors='coerce')
        score_parts.append(
            chunk.groupby('customer_id', sort=False)[cfg.SCORE_COLUMN].max()
        )
        del chunk; gc.collect()

    if not score_parts:
        return pd.DataFrame(columns=['customer_id', 'score_v3'])
    score_df = (
        pd.concat(score_parts)
        .groupby(level=0).max()
        .reset_index()
        .rename(columns={cfg.SCORE_COLUMN: 'score_v3'})
    )
    del score_parts; gc.collect()
    return score_df


def _load_age_df_streaming(dob_path: str, dob_sep: str,
                           cfg, inserted_at_dt: pd.Timestamp) -> pd.DataFrame:
    """Stream DOB rows and keep first age per customer, preserving file order."""
    age_parts: list[pd.DataFrame] = []
    for chunk in gcs_client.stream_txt_chunks(
        dob_path, get_settings().chunk_size, get_settings().gcs_bucket_name, sep=dob_sep,
    ):
        chunk = _normalise_raw_chunk(chunk)
        if 'customer_id' not in chunk.columns or cfg.DOB_COLUMN not in chunk.columns:
            continue
        chunk['dob_dt'] = pd.to_datetime(chunk[cfg.DOB_COLUMN], dayfirst=True, errors='coerce')
        chunk['age'] = (inserted_at_dt - chunk['dob_dt']).dt.days // 365
        age_parts.append(chunk.groupby('customer_id', sort=False)['age'].first())
        del chunk; gc.collect()

    if not age_parts:
        return pd.DataFrame(columns=['customer_id', 'age'])
    age_df = pd.concat(age_parts).groupby(level=0).first().reset_index()
    del age_parts; gc.collect()
    return age_df


def _load_pincode_df_streaming(addr_path: str, addr_sep: str, cfg) -> pd.DataFrame:
    """Stream address rows and union pincodes per customer."""
    pin_parts: list[pd.DataFrame] = []
    usecols = lambda c: c.strip().lower() in {'customer_id', cfg.PINCODE_COLUMN}
    for chunk in gcs_client.stream_txt_chunks(
        addr_path, get_settings().chunk_size, get_settings().gcs_bucket_name,
        sep=addr_sep, usecols=usecols,
    ):
        chunk = _normalise_raw_chunk(chunk)
        if 'customer_id' not in chunk.columns or cfg.PINCODE_COLUMN not in chunk.columns:
            continue
        chunk[cfg.PINCODE_COLUMN] = pd.to_numeric(chunk[cfg.PINCODE_COLUMN], errors='coerce')
        chunk = chunk.dropna(subset=[cfg.PINCODE_COLUMN]).copy()
        if chunk.empty:
            continue
        chunk[cfg.PINCODE_COLUMN] = chunk[cfg.PINCODE_COLUMN].astype(int)
        pin_parts.append(
            chunk.groupby('customer_id', sort=False)[cfg.PINCODE_COLUMN].apply(set)
        )
        del chunk; gc.collect()

    if not pin_parts:
        return pd.DataFrame(columns=['customer_id', 'pincodes'])
    pin_df = (
        pd.concat(pin_parts)
        .groupby(level=0)
        .apply(lambda sets: set().union(*sets))
        .reset_index()
    )
    pin_df.columns = ['customer_id', 'pincodes']
    del pin_parts; gc.collect()
    return pin_df


def _load_enquiry_df_streaming(
    enq_path: str, enq_sep: str, inserted_at_dt: pd.Timestamp
) -> pd.DataFrame:
    cutoff_30d = inserted_at_dt - pd.Timedelta(days=30)
    cutoff_90d = inserted_at_dt - pd.Timedelta(days=90)
    counts_30d: dict[str, int] = {}
    counts_90d: dict[str, int] = {}

    for chunk in gcs_client.stream_txt_chunks(enq_path, get_settings().chunk_size,
                                               get_settings().gcs_bucket_name):
        chunk.columns = [c.strip().lower() for c in chunk.columns]
        if 'customer_id' not in chunk.columns or 'inq_date' not in chunk.columns:
            continue
        chunk['customer_id'] = chunk['customer_id'].astype(str).str.strip()
        chunk['inq_date'] = pd.to_datetime(chunk['inq_date'], format='%d/%m/%Y', errors='coerce')
        chunk = chunk.dropna(subset=['inq_date'])
        if chunk.empty:
            continue
        for cid, cnt in chunk[chunk['inq_date'] >= cutoff_30d].groupby('customer_id').size().items():
            counts_30d[cid] = counts_30d.get(cid, 0) + cnt
        for cid, cnt in chunk[chunk['inq_date'] >= cutoff_90d].groupby('customer_id').size().items():
            counts_90d[cid] = counts_90d.get(cid, 0) + cnt

    if not counts_30d and not counts_90d:
        return pd.DataFrame(columns=['customer_id', 'num_enq_30d', 'num_enq_90d'])

    all_cids = sorted(set(counts_30d) | set(counts_90d))
    return pd.DataFrame({
        'customer_id': all_cids,
        'num_enq_30d': [counts_30d.get(c, 0) for c in all_cids],
        'num_enq_90d': [counts_90d.get(c, 0) for c in all_cids],
    })


def _compute_propensity_features(propensity_tl_chunks: list, inserted_at_dt: pd.Timestamp) -> pd.DataFrame:
    """
    Compute tenure, cyclicality, latest-loan, closure, and max-concurrent features
    from collected PL/BL/CL tradeline rows.

    Called once after all chunks are processed.
    """
    if not propensity_tl_chunks:
        return pd.DataFrame(columns=['customer_id'])

    pl = pd.concat(propensity_tl_chunks, ignore_index=True)
    # Free raw chunk list immediately — biggest single memory release in this function.
    propensity_tl_chunks.clear()
    gc.collect()

    pl['closed_dt'] = pd.to_datetime(pl['closed_dt'], dayfirst=True, errors='coerce')
    closed_mask = pl['closed_dt'].notna()

    result_frames = []

    # --- Total lifetime PL/BL/CL count ---
    result_frames.append(pl.groupby('customer_id').size().reset_index(name='prop_num_pl_bl_cl_total'))

    # --- Tenure + closure velocity (closed loans only) ---
    closed = pl[closed_mask].copy()
    if not closed.empty:
        closed['tenure_m'] = (closed['closed_dt'] - closed['open_dt']).dt.days / 30.44
        result_frames.append(
            closed.groupby('customer_id').agg(prop_avg_tenure_m_closed=('tenure_m', 'mean')).reset_index()
        )
        closed['months_since_closed'] = (inserted_at_dt - closed['closed_dt']).dt.days / 30.44
        for window, col_name in [(3, 'prop_num_closed_3m'), (6, 'prop_num_closed_6m'), (12, 'prop_num_closed_12m')]:
            result_frames.append(
                closed[closed['months_since_closed'] <= window]
                .groupby('customer_id').size().reset_index(name=col_name)
            )

    # --- Active count + estimated active ---
    active = pl[~closed_mask].copy()
    active_count = active.groupby('customer_id').size().reset_index(name='prop_num_active_raw')
    result_frames.append(active_count)

    if not active.empty:
        if not closed.empty:
            avg_tenure = closed.groupby('customer_id')['tenure_m'].mean().reset_index(name='_avg_tenure_m')
            active_proj = active.merge(avg_tenure, on='customer_id', how='left')
            del avg_tenure
            has_tenure = active_proj['_avg_tenure_m'].notna()
            active_proj['_expected_close'] = pd.NaT
            active_proj.loc[has_tenure, '_expected_close'] = (
                active_proj.loc[has_tenure, 'open_dt']
                + pd.to_timedelta(active_proj.loc[has_tenure, '_avg_tenure_m'] * 30.44, unit='D')
            )
            active_proj['_likely_active'] = (
                active_proj['_expected_close'].isna() |
                (active_proj['_expected_close'] > (inserted_at_dt - pd.Timedelta(days=PROPENSITY_STALENESS_BUFFER_DAYS)))
            ).astype(int)
            result_frames.append(
                active_proj.groupby('customer_id')['_likely_active'].sum().reset_index(name='prop_estimated_active')
            )
            del active_proj
        else:
            result_frames.append(active_count.rename(columns={'prop_num_active_raw': 'prop_estimated_active'}))

    del closed, active; gc.collect()

    # --- Latest loan snapshot ---
    latest = pl.sort_values('open_dt', ascending=False).drop_duplicates('customer_id', keep='first').copy()
    latest['prop_months_since_last'] = (inserted_at_dt - latest['open_dt']).dt.days / 30.44
    latest['prop_latest_is_active'] = latest['closed_dt'].isna().astype(int)
    result_frames.append(
        latest[['customer_id', 'orig_loan_am', 'prop_months_since_last', 'prop_latest_is_active']]
        .rename(columns={'orig_loan_am': 'prop_latest_ticket'})
    )
    del latest; gc.collect()

    # --- Cyclicality: gap days between consecutive PL/BL/CL ---
    pl_sorted = pl.sort_values(['customer_id', 'open_dt'])
    pl_sorted['_prev_closed_dt'] = pl_sorted.groupby('customer_id')['closed_dt'].shift(1)
    pl_sorted['_gap_days'] = (pl_sorted['open_dt'] - pl_sorted['_prev_closed_dt']).dt.days
    valid_gaps = pl_sorted[pl_sorted['_gap_days'].notna()].copy()
    del pl_sorted; gc.collect()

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
        result_frames.append(
            valid_gaps[valid_gaps['_gap_days'] <= 30].groupby('customer_id').size()
            .reset_index(name='prop_num_back_to_back')
        )
    del valid_gaps; gc.collect()

    # --- Max concurrent PL/BL/CL (sweep-line) ---
    opens = pl[['customer_id', 'open_dt']].rename(columns={'open_dt': '_dt'}).copy()
    opens['_delta'] = 1
    closes = pl[pl['closed_dt'].notna()][['customer_id', 'closed_dt']].rename(columns={'closed_dt': '_dt'}).copy()
    closes['_delta'] = -1
    del pl; gc.collect()  # pl fully consumed — free before building events

    events = pd.concat([opens, closes], ignore_index=True).dropna(subset=['_dt'])
    del opens, closes; gc.collect()

    if not events.empty:
        events = events.sort_values(['customer_id', '_dt'])
        events['_running'] = events.groupby('customer_id')['_delta'].cumsum()
        result_frames.append(
            events.groupby('customer_id')['_running'].max().reset_index(name='prop_max_concurrent')
        )
    del events; gc.collect()

    # --- Merge all propensity features ---
    out = result_frames[0]
    for df in result_frames[1:]:
        out = out.merge(df, on='customer_id', how='left')

    return out


# =============================================================================
# ORIGINAL build() / _build_sync() — kept for comparison / rollback reference.
# Active versions are build_v2() / _build_sync_v2() above.
# =============================================================================

# async def build(inserted_at: str, bureau_type: str, job_id: str | None = None) -> pd.DataFrame:
#     """Build master customer table from raw RPT_*.txt files on GCS. Non-blocking."""
#     return await asyncio.to_thread(_build_sync, inserted_at, bureau_type, job_id)
#
#
# def _build_sync(inserted_at: str, bureau_type: str, job_id: str | None = None) -> pd.DataFrame:
#     """Synchronous master table build — called via asyncio.to_thread().
#     Builds all component DFs then merges them into a single 1.2M-row master DataFrame.
#     Replaced by _build_sync_v2() which returns components and lets pipeline batch-merge
#     per 50K customers to avoid the ~1.7 GB peak that caused OOM during master build.
#     """
#     # ... (identical to _build_sync_v2 above up to the score/DOB/address loading) ...
#     # The only difference is the final block below instead of the components return:
#
#     # --- Merge all into master ---
#     # logger.info("Building master table")
#     # all_cids = pd.concat([
#     #     agg_df[['customer_id']],
#     #     score_df[['customer_id']],
#     #     age_df[['customer_id']],
#     # ], ignore_index=True).drop_duplicates('customer_id')
#     # master = pd.DataFrame({'customer_id': all_cids['customer_id'].values})
#     # del all_cids; gc.collect()
#     # master['is_ntc'] = (~master['customer_id'].isin(agg_df['customer_id'])).astype(int)
#     # master = master.merge(agg_df, on='customer_id', how='left'); del agg_df; gc.collect()
#     # master = master.merge(score_df, on='customer_id', how='left'); del score_df; gc.collect()
#     # master = master.merge(age_df, on='customer_id', how='left'); del age_df; gc.collect()
#     # master = master.merge(pin_df, on='customer_id', how='left'); del pin_df; gc.collect()
#     # if not vintage_df.empty:
#     #     master = master.merge(vintage_df[['customer_id', 'bureau_vintage_yrs']], on='customer_id', how='left')
#     # del vintage_df; gc.collect()
#     # if 'bureau_vintage_yrs' not in master.columns:
#     #     master['bureau_vintage_yrs'] = np.nan
#     # master = master.merge(cube_df, on='customer_id', how='left'); del cube_df; gc.collect()
#     # master = master.merge(prop_df, on='customer_id', how='left'); del prop_df; gc.collect()
#     # for c in feat_names:
#     #     if c in master.columns: master[c] = master[c].fillna(0).astype(int)
#     # for c in cube_feat_names:
#     #     if c in master.columns: master[c] = master[c].fillna(0).astype(int)
#     # master['has_product_holding'] = (...)
#     # master['live_loan_change_6m'] = (...)
#     # master['not_only_agri'] = (...)
#     # master['not_thin_bureau'] = (...)
#     # master['has_mobile_in_bureau'] = 1
#     # ... prop_int_cols fillna ...
#     # logger.info("Master table built", extra={...})
#     # return master
