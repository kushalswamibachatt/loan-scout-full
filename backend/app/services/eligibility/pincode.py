"""
Pincode coverage loading + processing.
Equivalent to prototype step4_load_pincode_config() + make_pincode_checker().

CSV format (pincodes_dump_new.csv):
  partner, lender, pincode, mandatory_check

  lender column is optional (backward compat if absent → NULL for all rows):
    - NULL / empty → partner-level pincode check (applies to all lenders for that partner)
    - 'brightloans' → GROMO-Brightloans specific check
    - any other string → future per-lender additions

  Config key: (PARTNER_NAME, lender_or_None)
    ('KISSHT', None)          → KISSHT partner-level check
    ('GROMO', 'brightloans')  → Brightloans check within GROMO
"""

import logging

import pandas as pd

from app.clients import gcs as gcs_client
from app.services.eligibility import PARTNER_MODULES

logger = logging.getLogger(__name__)


def build_pincode_config() -> dict:
    """
    Load pincodes_dump_new.csv from GCS and build per-(partner, lender) whitelist/blacklist.

    Returns:
        { (PARTNER_NAME, lender_or_None): {'whitelist': set|None, 'blacklist': set|None} }

    Lender is None for partner-level checks; a lowercase string for per-lender checks
    (e.g. 'brightloans' for GROMO-Brightloans).
    """
    logger.info("Loading pincode config from GCS")

    pincode_df = gcs_client.download_csv("pincodes_dump_new.csv", encoding='utf-8-sig')
    pincode_df.columns = pincode_df.columns.str.strip().str.lower()
    pincode_df['pincode'] = pd.to_numeric(pincode_df['pincode'], errors='coerce')
    pincode_df = pincode_df.dropna(subset=['pincode'])
    pincode_df['pincode'] = pincode_df['pincode'].astype(int)
    pincode_df['partner'] = pincode_df['partner'].str.strip().str.upper()
    pincode_df['mandatory_check'] = (
        pincode_df['mandatory_check'].astype(str).str.strip().str.upper() == 'TRUE'
    )

    # lender column: present in new format, absent in old format (backward compat)
    if 'lender' in pincode_df.columns:
        pincode_df['lender'] = (
            pincode_df['lender']
            .fillna('')
            .astype(str)
            .str.strip()
            .str.lower()
        )
        # Treat empty string as None (partner-level)
        pincode_df['lender'] = pincode_df['lender'].apply(lambda x: x if x else None)
    else:
        pincode_df['lender'] = None   # old format — all rows are partner-level

    config = {}
    for (partner_name, lender), grp in pincode_df.groupby(['partner', 'lender'], dropna=False):
        true_pins  = set(grp[grp['mandatory_check'] == True]['pincode'])
        false_pins = set(grp[grp['mandatory_check'] == False]['pincode'])
        key = (partner_name, None if pd.isna(lender) else lender)
        config[key] = {
            'whitelist': true_pins  if true_pins  else None,
            'blacklist': false_pins if false_pins else None,
        }
        logger.info("Pincode config loaded",
                    extra={"partner": partner_name, "lender": lender,
                           "whitelisted": len(true_pins), "blacklisted": len(false_pins)})

    # Warn only if partner has NO config at all (neither partner-level nor any lender-specific).
    # GROMO intentionally has no partner-level row — only lender-specific (brightloans etc.).
    for module in PARTNER_MODULES:
        partner = module.PARTNER_NAME
        has_any_config = any(k[0] == partner for k in config)
        if not has_any_config:
            logger.warning(
                f"No pincode config at all for {partner} — pincode check will be skipped."
            )

    logger.info("Pincode config complete",
                extra={"rows": len(pincode_df),
                       "keys": len(config),
                       "partners": pincode_df['partner'].nunique()})
    return config


def make_pincode_checker(config: dict):
    """Returns a function: check_pincode(customer_pincodes, partner_name, lender=None) -> 0 or 1

    lender: sub-lender string (e.g. 'brightloans') or None for partner-level check.
    Lookup order:
      1. (partner, lender) exact match — per-lender config if present
      2. (partner, None)  — fall back to partner-level config
      3. No config → pass everyone through (return 1)
    """

    def check_pincode_for_partner(customer_pincodes, partner_name: str,
                                   lender: str | None = None):
        if not isinstance(customer_pincodes, set) or len(customer_pincodes) == 0:
            return 1

        # Try exact (partner, lender) key first; fall back to partner-level
        key = (partner_name, lender)
        partner_cfg = config.get(key) or config.get((partner_name, None))
        if partner_cfg is None:
            return 1  # no config → skip check

        whitelist = partner_cfg['whitelist']
        blacklist = partner_cfg['blacklist']

        if whitelist is not None:
            return 1 if len(customer_pincodes & whitelist) > 0 else 0
        if blacklist is not None:
            return 0 if len(customer_pincodes & blacklist) > 0 else 1
        return 1

    return check_pincode_for_partner


def load_rpt_address_pincodes(inserted_at: str,
                              filter_mobiles: set[str] | None = None) -> dict[str, set]:
    """Stream RPT_ADDRESS.txt for the given date, return {mobile: {pincode, ...}}.

    filter_mobiles: if provided, only retain rows for those mobiles — keeps memory
    proportional to the working set rather than the full 300MB+ file.
    inserted_at: bureau data date, e.g. '2026-05-07'.
    """
    from app.config import get_settings
    blob_path = f"{inserted_at}/RPT_ADDRESS.txt"
    mobile_pincodes: dict[str, set] = {}
    try:
        for chunk in gcs_client.stream_txt_chunks(
            blob_path,
            chunk_size=get_settings().chunk_size,
            bucket_name=get_settings().gcs_bucket_name,
            sep="|",
        ):
            chunk.columns = [c.lower() for c in chunk.columns]
            if 'customer_id' not in chunk.columns or 'pincode' not in chunk.columns:
                break
            chunk = chunk.copy()
            chunk['customer_id'] = chunk['customer_id'].astype(str).str.strip()
            if filter_mobiles is not None:
                chunk = chunk[chunk['customer_id'].isin(filter_mobiles)].copy()
                if chunk.empty:
                    continue
            chunk['pincode'] = pd.to_numeric(chunk['pincode'], errors='coerce')
            chunk = chunk.dropna(subset=['customer_id', 'pincode']).copy()
            chunk['pincode'] = chunk['pincode'].astype(int)
            for row in chunk[['customer_id', 'pincode']].itertuples(index=False):
                mobile_pincodes.setdefault(row.customer_id, set()).add(row.pincode)
    except Exception as e:
        logger.warning("RPT_ADDRESS load failed — no pincodes for this date",
                       extra={"inserted_at": inserted_at, "error": str(e)})
    logger.info("RPT_ADDRESS loaded",
                extra={"inserted_at": inserted_at,
                       "filter_size": len(filter_mobiles) if filter_mobiles is not None else "all",
                       "matched_mobiles": len(mobile_pincodes)})
    return mobile_pincodes
