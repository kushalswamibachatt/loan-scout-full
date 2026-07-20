"""
MongoDB-backed master customer table builder.

Replaces master_info_builder for the scrub bureau_type.
Reads raw tradeline rows from `user_scrub_tradelines` and customer profiles
from `user_scrub_details` (both filtered by created_at = inserted_at),
then applies the same feature engineering as master_info_builder.

Collection contract:
  user_scrub_tradelines  — one doc per tradeline row; all rpt_ar columns (lowercase)
                           + phone (= customer_id), bureau, created_at
  user_scrub_details     — one doc per customer; score_v3, dob, gender,
                           addresses: [{pincode, ...}], ...
"""

import asyncio
import gc
import logging
from datetime import datetime

import numpy as np
import pandas as pd

from app.services.features.gcs_builder import _malloc_trim

from app.clients.mongodb import get_db
from app.services.features.gcs_builder import _compute_propensity_features
from app.services.features.bureau_registry import get_bureau_config
from app.config import get_settings
from app.services.propensity_config import (
    PROPENSITY_TICKET_BANDS,
    PROPENSITY_WINDOWS_M,
    PROPENSITY_STALENESS_BUFFER_DAYS,
)

logger = logging.getLogger(__name__)

_MONGO_BATCH_SIZE = 50_000  # documents fetched per MongoDB cursor round-trip


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def build(inserted_at: str, bureau_type: str) -> pd.DataFrame:
    """Build master customer table from MongoDB collections. Non-blocking."""
    if bureau_type == "soft_pull":
        raise ValueError(
            "scrub_builder handles scrub bureau_type only; use softpull_builder for soft_pull"
        )
    return await asyncio.to_thread(_build_sync, inserted_at, bureau_type)


def _normalize_customer_id(series: pd.Series) -> pd.Series:
    """Normalize a customer_id series to a clean string representation, so merges never hit a
    float64-vs-object key mismatch. Numeric ids (incl. floats like 9.99e9 and trailing '.0') are
    rendered as plain integer strings; genuinely non-numeric ids keep their trimmed original
    string (never blanked); null-ish tokens become ''."""
    if series is None or len(series) == 0:
        return pd.Series(dtype=object)
    original = series.astype(str).str.strip()
    numeric = pd.to_numeric(series, errors="coerce")
    numeric_str = numeric.round().astype("Int64").astype(str)
    # integer rendering only where genuinely numeric; else keep the trimmed original id
    out = original.where(numeric.isna(), numeric_str)
    out = out.replace({"<NA>": "", "nan": "", "NaN": "", "None": ""})
    return out


def _clean_cid(val) -> str:
    """Normalize a scalar customer_id/phone value to a clean string."""
    if val is None:
        return ""
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return str(val)
    s = str(val).strip()
    if s.endswith(".0"):
        return s[:-2]
    return s


# ---------------------------------------------------------------------------
# Sync implementation
# ---------------------------------------------------------------------------

def _build_sync(inserted_at: str, bureau_type: str) -> pd.DataFrame:
    cfg = get_bureau_config(bureau_type)
    PL_BL_CL_CODES  = cfg.PL_BL_CL_CODES
    PL_CODES         = cfg.PL_CODES
    CC_CODES         = cfg.CC_CODES
    NEG_ASSET_CLASS  = cfg.NEG_ASSET_CLASS
    NEG_SUIT_WILFUL  = cfg.NEG_SUIT_WILFUL
    NEG_WO_SETTLED   = cfg.NEG_WO_SETTLED
    DPD_12           = cfg.DPD_12
    DPD_24           = cfg.DPD_24
    DPD_36           = cfg.DPD_36
    # Borrower-filtered code sets (numeric scrub taxonomy; empty if cfg lacks them)
    SECURED_CODES = getattr(cfg, 'SECURED_CODES', set())
    GUARANTOR_RESP     = getattr(cfg, 'GUARANTOR_RESPONSIBILITY_CODES', set())
    AL_CODES         = getattr(cfg, 'AL_CODES', set())
    HL_LAP_CODES     = getattr(cfg, 'HL_LAP_CODES', set())
    MFI_CODES        = getattr(cfg, 'MFI_CODES', set())
    THIN_BUREAU_CODES = getattr(cfg, 'THIN_BUREAU_CODES', set())
    AGRI_CODES       = getattr(cfg, 'AGRI_CODES', set())

    inserted_at_dt = pd.Timestamp(inserted_at)
    db = get_db()

    feat_names = [
        'num_pl_bl_cl_50k_to_5L', 'num_active_pl_bl_cl', 'num_active_pl',
        'negative_status_count',
        'num_dpd_15_3m', 'num_dpd_30_12m', 'num_dpd_60_24m',
        'num_dpd_90_12m', 'num_dpd_90_36m',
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
        # CreditSea feature
        'num_recent_neg',
        # PaisaBoxx features — personal-loan recency (open/close within 12m)
        'num_pl_opened_12m', 'num_pl_closed_12m',
        # Prefr (new gating) feature — overdue >Rs.10k on any active tradeline
        'num_overdue_gt10k_active',
        # Kissht (proposed gating) feature — any tradeline overdue >Rs.2k
        'num_overdue_gt2k',
        # Borrower-filtered counts + amount sums (mongo/scrub-numeric).
        # Same column names as the scrub/soft-pull builders so ram_fincorp.py reads them
        # identically. Amount sums ride int feat_arr (per-customer rupee sums << int32 max).
        'num_tradelines_borrower', 'num_unsecured_borrower',
        'num_dpd_gt30_6m_borrower', 'num_dpd_ge30_6m_borrower', 'num_active_dpd_ge30_3m_borrower',
        'num_pl_closed_borrower', 'num_pl_lt25k_borrower', 'num_pl_closed_lt25k_borrower', 'num_pl_closed_5k25k_borrower',
        # Generic total personal-loan account count (all PL, active+closed; NOT borrower-filtered)
        'num_pl_total',
        'sum_active_balance_borrower', 'sum_pl_sanctioned_borrower',
    ]
    cube_feat_names = [
        f'prop_vol_{bname}_{wm}m'
        for bname in PROPENSITY_TICKET_BANDS
        for wm in PROPENSITY_WINDOWS_M
    ]

    agg_chunks           = []
    cube_chunks          = []
    propensity_tl_chunks = []
    vintage_chunks       = []
    # Borrower-filtered non-additive accumulators (borrower-filtered)
    minopen_chunks_borrower   = []   # Series customer_id -> min borrower OPEN_DT
    pl_chunks_borrower        = []   # rows (customer_id, open_dt, orig) for borrower PL orig>0
    all_trd_customers    = set()
    total_rows           = 0
    t0                   = datetime.now()

    # ------------------------------------------------------------------
    # Tradelines — process complete customer-id pages.
    # ------------------------------------------------------------------
    logger.info("Reading tradelines from MongoDB by customer-id page",
                extra={"page_size": get_settings().mongo_master_page_size})
    trd_col = db["user_scrub_tradelines"]
    processed_pages = 0
    for page_ids in _iter_customer_id_pages(db, inserted_at, get_settings().mongo_master_page_size):
        docs = list(trd_col.find(
            {"created_at": inserted_at, "phone": {"$in": page_ids}},
            {"_id": 0},
            batch_size=_MONGO_BATCH_SIZE,
        ))
        if not docs:
            processed_pages += 1
            continue
        chunk = pd.DataFrame(docs)
        if "customer_id" not in chunk.columns and "phone" in chunk.columns:
            chunk["customer_id"] = chunk["phone"]
        _process_trd_chunk(
            chunk, inserted_at_dt,
            PL_BL_CL_CODES, PL_CODES, CC_CODES,
            AL_CODES, HL_LAP_CODES, MFI_CODES, THIN_BUREAU_CODES, AGRI_CODES,
            NEG_ASSET_CLASS, NEG_SUIT_WILFUL, NEG_WO_SETTLED,
            DPD_12, DPD_24, DPD_36,
            feat_names, cube_feat_names,
            agg_chunks, cube_chunks, propensity_tl_chunks, vintage_chunks,
            all_trd_customers,
            SECURED_CODES, GUARANTOR_RESP, minopen_chunks_borrower, pl_chunks_borrower,
        )
        total_rows += len(chunk)
        processed_pages += 1
        elapsed = (datetime.now() - t0).seconds
        logger.info("Tradeline customer page processed",
                    extra={"page": processed_pages, "page_customers": len(page_ids),
                           "page_rows": len(chunk), "total_rows": total_rows,
                           "elapsed_s": elapsed})
        del docs, chunk
        gc.collect()
        _malloc_trim()

    logger.info("Tradelines done",
                extra={"total_rows": total_rows, "customers": len(all_trd_customers)})

    # Merge chunk aggregations
    if agg_chunks:
        agg_df = (
            pd.concat(agg_chunks)
            .groupby("customer_id", sort=False)[feat_names].sum()
            .reset_index()
        )
    else:
        agg_df = pd.DataFrame(columns=["customer_id"] + feat_names)
    agg_df["customer_id"] = _normalize_customer_id(agg_df["customer_id"])
    del agg_chunks; gc.collect()

    if vintage_chunks:
        # vintage_chunks holds Series objects (index=customer_id, values=open_dt).
        # groupby(level=0) groups by the index level — avoids subscripting SeriesGroupBy.
        vintage_df = (
            pd.concat(vintage_chunks)
            .groupby(level=0).min()
            .reset_index()
        )
        vintage_df.columns = ["customer_id", "oldest_open_dt"]
        vintage_df["bureau_vintage_yrs"] = (
            (inserted_at_dt - vintage_df["oldest_open_dt"]).dt.days / 365.25
        ).round(1)
    else:
        vintage_df = pd.DataFrame(columns=["customer_id", "oldest_open_dt", "bureau_vintage_yrs"])
    vintage_df["customer_id"] = _normalize_customer_id(vintage_df["customer_id"])
    del vintage_chunks; gc.collect()

    # Borrower-filtered: borrower-filtered vintage + min/latest PL → days/months/min/latest cols
    BORROWER_EXTRA_COLS = ["days_since_first_tl_borrower", "months_since_first_tl_borrower",
                      "min_pl_amount_borrower", "latest_pl_amount_borrower"]
    if minopen_chunks_borrower:
        borrower_extra_df = pd.concat(minopen_chunks_borrower).groupby(level=0).min().reset_index()
        borrower_extra_df.columns = ["customer_id", "_min_open_borrower"]
        _days = (inserted_at_dt - borrower_extra_df["_min_open_borrower"]).dt.days
        borrower_extra_df["days_since_first_tl_borrower"] = _days
        borrower_extra_df["months_since_first_tl_borrower"] = _days / 30.0
    else:
        borrower_extra_df = pd.DataFrame(columns=["customer_id", "days_since_first_tl_borrower", "months_since_first_tl_borrower"])
    
    borrower_extra_df["customer_id"] = _normalize_customer_id(borrower_extra_df["customer_id"])

    if pl_chunks_borrower:
        _pl_borrower = pd.concat(pl_chunks_borrower, ignore_index=True)
        _min_pl = _pl_borrower.groupby("customer_id")["orig"].min().reset_index(name="min_pl_amount_borrower")
        _latest_idx = _pl_borrower.groupby("customer_id")["open_dt"].idxmax()
        _latest = _pl_borrower.loc[_latest_idx, ["customer_id", "orig"]].rename(columns={"orig": "latest_pl_amount_borrower"})
        
        _min_pl["customer_id"] = _normalize_customer_id(_min_pl["customer_id"])
        _latest["customer_id"] = _normalize_customer_id(_latest["customer_id"])
        
        borrower_extra_df = borrower_extra_df.merge(_min_pl, on="customer_id", how="outer").merge(_latest, on="customer_id", how="outer")

    for _c in BORROWER_EXTRA_COLS:
        if _c not in borrower_extra_df.columns:
            borrower_extra_df[_c] = np.nan
    borrower_extra_df = borrower_extra_df[["customer_id"] + BORROWER_EXTRA_COLS]
    borrower_extra_df["customer_id"] = _normalize_customer_id(borrower_extra_df["customer_id"])
    del minopen_chunks_borrower, pl_chunks_borrower; gc.collect()

    if cube_chunks:
        cube_df = (
            pd.concat(cube_chunks)
            .groupby("customer_id", sort=False)[cube_feat_names].sum()
            .reset_index()
        )
    else:
        cube_df = pd.DataFrame(columns=["customer_id"] + cube_feat_names)
    cube_df["customer_id"] = _normalize_customer_id(cube_df["customer_id"])
    del cube_chunks; gc.collect()

    prop_df = _compute_propensity_features(propensity_tl_chunks, inserted_at_dt)
    prop_df["customer_id"] = _normalize_customer_id(prop_df["customer_id"])
    del propensity_tl_chunks; gc.collect()

    # ------------------------------------------------------------------
    # Scores, DOB/age, pincodes — from user_scrub_details
    # ------------------------------------------------------------------
    logger.info("Reading customer profiles from MongoDB (user_scrub_details)")
    det_col = db["user_scrub_details"]
    det_cursor = det_col.find(
        {"created_at": inserted_at},
        {"phone": 1, "score_v3": 1, "dob": 1, "addresses": 1, "phones": 1, "_id": 0},
        batch_size=_MONGO_BATCH_SIZE,
    )

    score_rows  = []
    age_rows    = []
    pin_rows    = []
    mobile_rows = []

    for doc in det_cursor:
        cid = _clean_cid(doc.get("phone"))
        if not cid:
            continue

        # score
        sv3 = doc.get("score_v3")
        if sv3 is not None:
            score_rows.append({"customer_id": cid, "score_v3": sv3})

        # age
        dob_raw = doc.get("dob")
        if dob_raw:
            age_rows.append({"customer_id": cid, "dob": dob_raw})

        # pincodes (from addresses array)
        addrs = doc.get("addresses") or []
        pins  = {a["pincode"] for a in addrs if a.get("pincode") is not None}
        if pins:
            pin_rows.append({"customer_id": cid, "pincodes": pins})

        # mobile in bureau (phones array from RPT_PHONE.txt)
        phones = doc.get("phones") or []
        mobile_rows.append({"customer_id": cid, "has_mobile_in_bureau": int(len(phones) > 0)})

    mobile_df = pd.DataFrame(mobile_rows) if mobile_rows else pd.DataFrame(columns=["customer_id", "has_mobile_in_bureau"])
    if not mobile_df.empty:
        mobile_df = mobile_df.groupby("customer_id")["has_mobile_in_bureau"].max().reset_index()
    mobile_df["customer_id"] = _normalize_customer_id(mobile_df["customer_id"])

    score_df = pd.DataFrame(score_rows) if score_rows else pd.DataFrame(columns=["customer_id", "score_v3"])
    if not score_df.empty:
        score_df["score_v3"] = pd.to_numeric(score_df["score_v3"], errors="coerce")
        score_df = score_df.groupby("customer_id")["score_v3"].max().reset_index()
    score_df["customer_id"] = _normalize_customer_id(score_df["customer_id"])

    if age_rows:
        age_df = pd.DataFrame(age_rows)
        age_df["dob_dt"] = pd.to_datetime(age_df["dob"], dayfirst=True, errors="coerce")
        age_df["age"]    = (inserted_at_dt - age_df["dob_dt"]).dt.days // 365
        age_df = age_df.groupby("customer_id")["age"].first().reset_index()
    else:
        age_df = pd.DataFrame(columns=["customer_id", "age"])
    age_df["customer_id"] = _normalize_customer_id(age_df["customer_id"])

    pin_df = pd.DataFrame(pin_rows) if pin_rows else pd.DataFrame(columns=["customer_id", "pincodes"])
    if not pin_df.empty:
        pin_df = pin_df.groupby("customer_id")["pincodes"].apply(
            lambda sets: set().union(*sets)
        ).reset_index()
    pin_df["customer_id"] = _normalize_customer_id(pin_df["customer_id"])

    logger.info("Profiles loaded",
                extra={"scored": len(score_df), "aged": len(age_df), "pinned": len(pin_df)})

    # ------------------------------------------------------------------
    # Merge all into master
    # ------------------------------------------------------------------
    all_cids = (
        set(agg_df["customer_id"])
        | set(score_df["customer_id"])
        | set(age_df["customer_id"])
    )
    master = pd.DataFrame({"customer_id": list(all_cids)})
    master["customer_id"] = _normalize_customer_id(master["customer_id"])
    master["is_ntc"] = (~master["customer_id"].isin(all_trd_customers)).astype(int)

    master = master.merge(agg_df,    on="customer_id", how="left")
    master = master.merge(score_df,  on="customer_id", how="left")
    master = master.merge(age_df,    on="customer_id", how="left")
    master = master.merge(pin_df,    on="customer_id", how="left")

    if not vintage_df.empty:
        master = master.merge(
            vintage_df[["customer_id", "bureau_vintage_yrs"]],
            on="customer_id", how="left",
        )
    else:
        master["bureau_vintage_yrs"] = np.nan

    master = master.merge(cube_df, on="customer_id", how="left")
    master = master.merge(prop_df, on="customer_id", how="left")
    # Borrower-filtered amount/min/latest cols (left NaN where absent; ram_fincorp.py defaults them)
    master = master.merge(borrower_extra_df, on="customer_id", how="left")
    if not mobile_df.empty:
        master = master.merge(mobile_df, on="customer_id", how="left")
    if "has_mobile_in_bureau" not in master.columns:
        master["has_mobile_in_bureau"] = 1  # default pass if data unavailable

    for c in feat_names:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)
    for c in cube_feat_names:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)

    prop_int_cols = [
        "prop_num_pl_bl_cl_total", "prop_num_active_raw", "prop_estimated_active",
        "prop_latest_is_active", "prop_num_back_to_back",
        "prop_num_closed_3m", "prop_num_closed_6m", "prop_num_closed_12m",
    ]
    for c in prop_int_cols:
        if c in master.columns:
            master[c] = master[c].fillna(0).astype(int)

    # ---- Derived Kissht features (computed after per-tradeline sums are merged) ----
    master["has_product_holding"] = (
        (master.get("has_pl_bl_ge_1L", 0) > 0) |
        (master.get("has_cc_ge_50k", 0) > 0) |
        (master.get("has_al_ge_5L", 0) > 0) |
        (master.get("has_hl_lap_ge_8L", 0) > 0)
    ).astype(int)
    master["live_loan_change_6m"] = (
        master.get("num_opened_6m", pd.Series(0, index=master.index)) -
        master.get("num_closed_6m", pd.Series(0, index=master.index))
    ).clip(lower=0)
    # not_only_agri: pass if NTC (no tradelines) or has at least one non-agri tradeline
    master["not_only_agri"] = (
        (master["is_ntc"] == 1) |
        (master.get("num_agri_tradelines", 0) < master.get("num_all_tradelines", pd.Series(1, index=master.index)))
    ).astype(int)
    # not_thin_bureau: pass if NTC or has at least one non-thin tradeline
    master["not_thin_bureau"] = (
        (master["is_ntc"] == 1) |
        (master.get("num_thin_tradelines", 0) < master.get("num_all_tradelines", pd.Series(1, index=master.index)))
    ).astype(int)
    master["has_mobile_in_bureau"] = master["has_mobile_in_bureau"].fillna(1).astype(int)

    logger.info("Master table built from MongoDB", extra={
        "total_customers":  len(master),
        "ntc":              int(master["is_ntc"].sum()),
        "has_score":        int(master["score_v3"].notna().sum()),
        "has_pincode":      int(master["pincodes"].notna().sum()),
        "has_age":          int(master["age"].notna().sum()),
    })
    return master


def _iter_customer_id_pages(db, inserted_at: str, page_size: int):
    """Yield complete customer-id pages from tradelines plus details-only customers."""
    seen: set[str] = set()
    page: list[str] = []

    def emit_if_full():
        nonlocal page
        if len(page) >= page_size:
            out = page
            page = []
            return out
        return None

    pipeline = [
        {"$match": {"created_at": inserted_at, "phone": {"$ne": None}}},
        {"$group": {"_id": "$phone"}},
        {"$sort": {"_id": 1}},
    ]
    for row in db["user_scrub_tradelines"].aggregate(
        pipeline, allowDiskUse=True, batchSize=page_size,
    ):
        cid = str(row.get("_id") or "")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        page.append(cid)
        full_page = emit_if_full()
        if full_page is not None:
            yield full_page

    for row in db["user_scrub_details"].find(
        {"created_at": inserted_at, "phone": {"$ne": None}},
        {"phone": 1, "_id": 0},
        batch_size=_MONGO_BATCH_SIZE,
    ).sort("phone", 1):
        cid = str(row.get("phone") or "")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        page.append(cid)
        full_page = emit_if_full()
        if full_page is not None:
            yield full_page

    if page:
        yield page


# ---------------------------------------------------------------------------
# Per-chunk tradeline feature engineering (same logic as master_info_builder)
# ---------------------------------------------------------------------------

def _process_trd_chunk(
    chunk: pd.DataFrame,
    inserted_at_dt: pd.Timestamp,
    PL_BL_CL_CODES, PL_CODES, CC_CODES,
    AL_CODES, HL_LAP_CODES, MFI_CODES, THIN_BUREAU_CODES, AGRI_CODES,
    NEG_ASSET_CLASS, NEG_SUIT_WILFUL, NEG_WO_SETTLED,
    DPD_12, DPD_24, DPD_36,
    feat_names, cube_feat_names,
    agg_chunks, cube_chunks, propensity_tl_chunks, vintage_chunks,
    all_trd_customers: set,
    SECURED_CODES=frozenset(), GUARANTOR_RESP=frozenset(),
    minopen_chunks_borrower=None, pl_chunks_borrower=None,
) -> None:
    n = len(chunk)

    chunk["orig_loan_am"]    = pd.to_numeric(chunk.get("orig_loan_am"), errors="coerce").fillna(0)
    chunk["balance_am"]      = pd.to_numeric(chunk.get("balance_am"), errors="coerce").fillna(0)
    chunk["past_due_am"]     = pd.to_numeric(chunk.get("past_due_am"), errors="coerce").fillna(0)
    chunk["credit_limit_am"] = pd.to_numeric(chunk.get("credit_limit_am"), errors="coerce").fillna(0)
    chunk["charge_off_am"]   = pd.to_numeric(chunk.get("charge_off_am"), errors="coerce").fillna(0)
    chunk["acct_type_cd"]    = pd.to_numeric(chunk.get("acct_type_cd"), errors="coerce").fillna(-1).astype(int)
    chunk["open_dt"]         = pd.to_datetime(chunk.get("open_dt"), dayfirst=True, errors="coerce")
    chunk["closed_dt_dt"]    = pd.to_datetime(chunk.get("closed_dt"), dayfirst=True, errors="coerce")
    chunk["write_off_dt"]    = pd.to_datetime(chunk.get("write_off_status_dt"), dayfirst=True, errors="coerce")

    dpd_present = [c for c in DPD_36 if c in chunk.columns]
    if dpd_present:
        chunk[dpd_present] = chunk[dpd_present].apply(pd.to_numeric, errors="coerce").fillna(0)

    is_pl_bl_cl = chunk["acct_type_cd"].isin(PL_BL_CL_CODES)
    is_pl       = chunk["acct_type_cd"].isin(PL_CODES)
    is_cc       = chunk["acct_type_cd"].isin(CC_CODES)
    is_al       = chunk["acct_type_cd"].isin(AL_CODES)
    is_hl_lap   = chunk["acct_type_cd"].isin(HL_LAP_CODES)
    is_mfi      = chunk["acct_type_cd"].isin(MFI_CODES)
    is_thin     = chunk["acct_type_cd"].isin(THIN_BUREAU_CODES)
    is_agri     = chunk["acct_type_cd"].isin(AGRI_CODES)
    is_active   = chunk["closed_dt"].isna() | (chunk["closed_dt"].astype(str).str.strip() == "")

    _asset = chunk["asset_class_cd"].astype(str).str.strip()
    _suit  = chunk["suit_filed_willful_dflt"].astype(str).str.strip()
    _wo    = chunk["written_off_and_settled_status"].astype(str).str.strip()
    is_neg = _asset.isin(NEG_ASSET_CLASS) | _suit.isin(NEG_SUIT_WILFUL) | _wo.isin(NEG_WO_SETTLED)

    # DPD windows
    d2  = [c for c in DPD_12[:2] if c in chunk.columns]
    d3  = [c for c in DPD_12[:3] if c in chunk.columns]
    d6  = [c for c in DPD_12[:6] if c in chunk.columns]
    d12 = [c for c in DPD_12     if c in chunk.columns]
    d24 = [c for c in DPD_24     if c in chunk.columns]
    d36 = [c for c in DPD_36     if c in chunk.columns]

    has_dpd0_2   = (chunk[d2].values > 0).any(axis=1)  if d2  else np.zeros(n, dtype=bool)
    has_dpd15_3  = (chunk[d3].values >= 15).any(axis=1) if d3  else np.zeros(n, dtype=bool)
    has_dpd30_6  = (chunk[d6].values >= 30).any(axis=1) if d6  else np.zeros(n, dtype=bool)
    has_dpd30_12 = (chunk[d12].values >= 30).any(axis=1) if d12 else np.zeros(n, dtype=bool)
    has_dpd60_24 = (chunk[d24].values >= 60).any(axis=1) if d24 else np.zeros(n, dtype=bool)
    has_dpd90_12 = (chunk[d12].values >= 90).any(axis=1) if d12 else np.zeros(n, dtype=bool)
    has_dpd90_36 = (chunk[d36].values >= 90).any(axis=1) if d36 else np.zeros(n, dtype=bool)

    # Write-off in last 24 months (by date)
    cutoff_24m = inserted_at_dt - pd.DateOffset(months=24)
    cutoff_6m  = inserted_at_dt - pd.DateOffset(months=6)
    has_wo_24m = is_neg & chunk["write_off_dt"].notna() & (chunk["write_off_dt"] >= cutoff_24m)

    # Tradelines opened / closed in last 6 months
    opened_6m = chunk["open_dt"].notna() & (chunk["open_dt"] >= cutoff_6m)
    closed_6m = chunk["closed_dt_dt"].notna() & (chunk["closed_dt_dt"] >= cutoff_6m)

    # CreditSea: negative tradeline (settle/WO/suit) that is still active OR
    # was closed within the last 24 months (recency proxy — write-off dates are
    # unreliable in scrub, so an active or recently-closed negative counts).
    recent_neg = is_neg & (
        is_active | (chunk["closed_dt_dt"].notna() & (chunk["closed_dt_dt"] >= cutoff_24m))
    )

    # PaisaBoxx: personal-loan tradelines opened / closed within the last 12 months
    cutoff_12m = inserted_at_dt - pd.DateOffset(months=12)
    pl_opened_12m = is_pl & chunk["open_dt"].notna() & (chunk["open_dt"] >= cutoff_12m)
    pl_closed_12m = is_pl & chunk["closed_dt_dt"].notna() & (chunk["closed_dt_dt"] >= cutoff_12m)

    # Prefr (new gating): overdue > Rs.10k on any ACTIVE tradeline (any account type)
    overdue_gt10k_active = is_active & (chunk["past_due_am"] > 10000)

    # Kissht (proposed gating): any tradeline (active or closed) overdue > Rs.2,000
    overdue_gt2k = chunk["past_due_am"] > 2000

    # ---- Borrower-filtered features (defs locked from novScrubBRE_RG.ipynb) ----
    # borrower = responsibility_cd NOT in {4,19,20} (blanks kept). unsecured = NOT in secured_codes_set.
    # PL = PL_CODES (scrub numeric already = {123,187,245,242}).
    _resp = pd.to_numeric(chunk.get("responsibility_cd"), errors="coerce")
    is_borrower = (~_resp.isin(GUARANTOR_RESP)).values
    unsec_mask = (~chunk["acct_type_cd"].isin(SECURED_CODES)).values
    act_arr = is_active.values
    pl_mask = is_pl.values
    orig_arr = chunk["orig_loan_am"].values
    has_dpd30_3   = (chunk[d3].values >= 30).any(axis=1) if d3 else np.zeros(n, dtype=bool)
    dpd_gt30_6m_mask = (chunk[d6].values > 30).any(axis=1)  if d6 else np.zeros(n, dtype=bool)
    pl_lt25k_mask        = pl_mask & (orig_arr > 0) & (orig_arr < 25000)
    pl_lt25k_mask_closed = pl_mask & (~act_arr) & (orig_arr > 0) & (orig_arr < 25000)
    pl_mask_5k25k_closed = pl_mask & (~act_arr) & (orig_arr >= 5000) & (orig_arr <= 25000)

    feat_arr = np.column_stack([
        (is_pl_bl_cl & (chunk["orig_loan_am"] > 50000) & (chunk["orig_loan_am"] <= 500000)).values,
        (is_pl_bl_cl & is_active).values,
        (is_pl & is_active).values,
        is_neg.values,
        has_dpd15_3,
        has_dpd30_12,
        has_dpd60_24,
        has_dpd90_12,
        has_dpd90_36,
        (is_cc & (chunk["past_due_am"] > 10000)).values,
        (~is_cc & (chunk["past_due_am"] > 5000)).values,
        (
            is_cc & is_active
            & (chunk["credit_limit_am"] > 0)
            & (
                (chunk["balance_am"] / chunk["credit_limit_am"].replace(0, np.nan)) > 0.80
            ).fillna(False)
        ).values,
        # Kissht features
        np.ones(n, dtype=np.int32),                                    # num_all_tradelines
        has_dpd0_2.astype(np.int32),                                   # num_dpd_0_2m
        has_dpd30_6.astype(np.int32),                                  # num_dpd_30_6m
        (~is_cc & is_active).values.astype(np.int32),                  # num_active_non_cc
        is_active.values.astype(np.int32),                             # num_active_total
        (is_pl & is_active & (chunk["orig_loan_am"] <= 50000)).values.astype(np.int32),  # num_active_pl_lte_50k
        is_mfi.values.astype(np.int32),                                # num_mfi_tradelines
        is_agri.values.astype(np.int32),                               # num_agri_tradelines
        is_thin.values.astype(np.int32),                               # num_thin_tradelines
        has_wo_24m.values.astype(np.int32),                            # num_writeoff_24m
        (chunk["past_due_am"] > 0).values.astype(np.int32),            # num_any_overdue
        (chunk["charge_off_am"] > 0).values.astype(np.int32),          # num_any_chargeoff
        (is_pl_bl_cl & (chunk["orig_loan_am"] >= 100000)).values.astype(np.int32),    # has_pl_bl_ge_1L
        (is_cc & (chunk["credit_limit_am"] >= 50000)).values.astype(np.int32),        # has_cc_ge_50k
        (is_al & (chunk["orig_loan_am"] >= 500000)).values.astype(np.int32),          # has_al_ge_5L
        (is_hl_lap & (chunk["orig_loan_am"] >= 800000)).values.astype(np.int32),      # has_hl_lap_ge_8L
        opened_6m.values.astype(np.int32),                             # num_opened_6m
        closed_6m.values.astype(np.int32),                             # num_closed_6m
        recent_neg.values.astype(np.int32),                            # num_recent_neg
        pl_opened_12m.values.astype(np.int32),                         # num_pl_opened_12m
        pl_closed_12m.values.astype(np.int32),                         # num_pl_closed_12m
        overdue_gt10k_active.values.astype(np.int32),                  # num_overdue_gt10k_active
        overdue_gt2k.values.astype(np.int32),                          # num_overdue_gt2k
        # Borrower-filtered counts + amount sums (order matches feat_names)
        is_borrower.astype(np.int32),                                        # num_tradelines_borrower
        (is_borrower & unsec_mask).astype(np.int32),                          # num_unsecured_borrower
        (is_borrower & dpd_gt30_6m_mask).astype(np.int32),                      # num_dpd_gt30_6m_borrower
        (is_borrower & has_dpd30_6).astype(np.int32),                        # num_dpd_ge30_6m_borrower
        (is_borrower & act_arr & has_dpd30_3).astype(np.int32),              # num_active_dpd_ge30_3m_borrower
        (is_borrower & pl_mask & (~act_arr)).astype(np.int32),                # num_pl_closed_borrower
        (is_borrower & pl_lt25k_mask).astype(np.int32),                       # num_pl_lt25k_borrower
        (is_borrower & pl_lt25k_mask_closed).astype(np.int32),                # num_pl_closed_lt25k_borrower
        (is_borrower & pl_mask_5k25k_closed).astype(np.int32),                # num_pl_closed_5k25k_borrower
        is_pl.values.astype(np.int32),                                 # num_pl_total (all PL)
        np.where(is_borrower & act_arr, chunk["balance_am"].values, 0.0).astype(np.int32),  # sum_active_balance_borrower
        np.where(is_borrower & pl_mask, orig_arr, 0.0).astype(np.int32),                     # sum_pl_sanctioned_borrower
    ]).astype(np.int32)

    chunk_feat = pd.DataFrame(feat_arr, columns=feat_names)
    norm_cid = _normalize_customer_id(chunk["customer_id"]).values
    chunk_feat["customer_id"] = norm_cid
    agg_chunks.append(chunk_feat.groupby("customer_id", sort=False)[feat_names].sum())
    all_trd_customers.update(norm_cid)

    valid_dates = chunk[chunk["open_dt"].notna()][["customer_id", "open_dt"]].copy()
    if not valid_dates.empty:
        valid_dates["customer_id"] = _normalize_customer_id(valid_dates["customer_id"])
        vintage_chunks.append(valid_dates.groupby("customer_id")["open_dt"].min())

    # Borrower-filtered: borrower-filtered min OPEN_DT, and borrower-PL (orig>0) rows for min/latest
    if minopen_chunks_borrower is not None:
        _cid = norm_cid
        _borrower_open = pd.DataFrame({"customer_id": _cid, "open_dt": chunk["open_dt"].values})
        _borrower_open = _borrower_open[is_borrower & chunk["open_dt"].notna().values]
        if not _borrower_open.empty:
            minopen_chunks_borrower.append(_borrower_open.groupby("customer_id")["open_dt"].min())
        _pl_mask = is_borrower & pl_mask & (orig_arr > 0)
        if _pl_mask.any():
            pl_chunks_borrower.append(pd.DataFrame({
                "customer_id": _cid[_pl_mask],
                "open_dt": chunk["open_dt"].values[_pl_mask],
                "orig": orig_arr[_pl_mask],
            }))

    # Propensity: ticket × time cube
    plblcl = chunk[is_pl_bl_cl].copy()
    if not plblcl.empty:
        plblcl["customer_id"] = _normalize_customer_id(plblcl["customer_id"])
        amt = plblcl["orig_loan_am"]
        months_since_open = (
            (inserted_at_dt - plblcl["open_dt"]).dt.days / 30.44
        ).fillna(9999)

        cube_data = {"customer_id": plblcl["customer_id"].values}
        for bname, (lo, hi) in PROPENSITY_TICKET_BANDS.items():
            band_mask = (amt > lo) & (amt <= hi) if lo > 0 else (amt <= hi)
            for wm in PROPENSITY_WINDOWS_M:
                col = f"prop_vol_{bname}_{wm}m"
                cube_data[col] = (band_mask & (months_since_open <= wm)).astype(int).values

        cube_chunk = pd.DataFrame(cube_data)
        cube_chunks.append(
            cube_chunk.groupby("customer_id", sort=False)[cube_feat_names].sum()
        )
        propensity_tl_chunks.append(
            plblcl[["customer_id", "open_dt", "closed_dt", "orig_loan_am"]].copy()
        )
