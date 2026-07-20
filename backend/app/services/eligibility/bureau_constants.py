"""
Experian bureau constants — account-type / DPD / negative-status code sets and BQ schemas.

Ported VERBATIM (values + explanatory comments) from partner-recommender:
  - config/experian_scrub_config.py     (CAIS batch CSV; int Account_Type codes)
  - config/experian_softpull_config.py  (real-time XML via bureau_sb; 2-char string codes)

NOTE ON DUPLICATE NAMES: both source files define several of the same names
(PL_CODES, BL_CODES/_BL_CODES, CL_CODES/_CL_CODES, PL_BL_CL_CODES, CC_CODES, AL_CODES,
HL_LAP_CODES, MFI_CODES, THIN_BUREAU_CODES, AGRI_CODES, SECURED_CODES, DATA_SOURCE)
with DIFFERENT values — the scrub file uses integer codes, the soft-pull file uses
zero-padded 2-char strings. Both are kept here under SCRUB_* / SOFTPULL_* explanatory
sections so no value is lost. Where a name is unambiguous within a section it keeps its
original name; where names collide across the two sources the collision is called out
in a comment and both variants are preserved (scrub name kept as-is; soft-pull variant
suffixed where it would otherwise shadow the scrub one).
"""

from __future__ import annotations

import os

# ============================================================================
# ============================================================================
# SCRUB config (from config/experian_scrub_config.py)
# CAIS batch CSV. Account_Type codes are integers (ACCT_TYPE_CD is numeric).
# ============================================================================
# ============================================================================

# "mongodb" when MONGODB_URI is configured (prod/qa); falls back to "gcs" so existing
# GCS-based scrub flows continue working without a MongoDB setup.
DATA_SOURCE = os.getenv("SCRUB_DATA_SOURCE", "gcs")

GCS_RAW_PATH_TEMPLATE = "{inserted_at}"  # e.g. "2026-03-26" — prefix within the GCS bucket

# ============================================================
# FILE NAMES — raw RPT_*.txt files consumed by master_info_builder
# Override in a different bureau config if source uses different names
# ============================================================
TRADELINE_FILE = 'RPT_AR.txt'
SCORE_FILE     = 'RPT_SCOREV3.txt'
NAME_DOB_FILE  = 'RPT_NAME_DOB.txt'
ADDRESS_FILE   = 'RPT_ADDRESS.txt'
ENQUIRY_FILE   = 'RPT_ENQ.txt'

# ============================================================
# CANONICAL COLUMN NAMES — used by master_info_builder after lowercasing
# Override if source bureau uses different column names for the same concepts
# ============================================================
SCORE_COLUMN   = 'score_v3'
DOB_COLUMN     = 'dob'
PINCODE_COLUMN = 'pincode'

# ------------------------------------------------------------------ #
# Account_Type codes (int, verified from novScrubBRE_RG.ipynb)
# ------------------------------------------------------------------ #

# Personal Loan family
PL_CODES = {
    123,   # Loan, Personal Cash
    187,   # Loan to Professional
    245,   # P2P Personal Loan
    242,   # Short Term Personal Loan [Unsecured]
}

# Business Loan family
_BL_CODES = {
    176,   # Business Loan - General
    177,   # Business Loan - Priority Sector - Small Business
    178,   # Business Loan - Priority Sector - Agriculture
    175,   # Business Loan Against Bank Deposits
    228,   # Business Loan - Unsecured
}

# Consumer Loan family
_CL_CODES = {
    189,   # Loan, Consumer
}

# PL + BL + CL combined — used for eligibility checks and propensity features
PL_BL_CL_CODES = PL_CODES | _BL_CODES | _CL_CODES

# Credit Card / revolving credit — used for utilisation and overdue checks
CC_CODES = {
    5,     # Credit Card
    214,   # Credit Card, Fleet
    213,   # Corporate Credit Card
    220,   # Secured Credit Card
}

# Auto Loan — used for Kissht product holding check (criteria 19)
AL_CODES = {
    47,    # Instalment Loan, Automobile
    221,   # Used Car Loan
    246,   # P2P Auto Loan
}

# Home Loan / Loan Against Property — Kissht criteria 19
HL_LAP_CODES = {
    58,    # Instalment Loan, Mortgage
    195,   # Loan, Property
    185,   # Loan Against Shares/Securities
    240,   # Pradhan Mantri Awas Yojna
}

# MFI tradelines — Kissht criteria 23 (no MFI loans allowed)
MFI_CODES = {
    167,   # Microfinance, Business
    168,   # Microfinance, Housing
    169,   # Microfinance, Personal
    170,   # Microfinance, Other
}

# Thin bureau — Kissht criteria 22 (only KCC/gold/two-wheeler EVER = thin)
THIN_BUREAU_CODES = {
    173,   # Instalment Loan, Two-Wheeler
    191,   # Loan, Gold
    224,   # Kisan Credit Card
    243,   # Priority Sector Gold Loan [Secured]
}

# Agriculture tradelines — Kissht criteria 6 (not allowed if ONLY agri)
AGRI_CODES = {
    178,   # Business Loan - Priority Sector - Agriculture
    223,   # Tractor Loan
    224,   # Kisan Credit Card
}

# ------------------------------------------------------------------ #
# Generic taxonomy sets — reusable by any partner (power the borrower-filtered loan-mix
# features in master_info_builder). Verified from the Experian scrub dictionary.
# ------------------------------------------------------------------ #

# "Secured" account-type codes. Unsecured = ACCT_TYPE_CD NOT IN this set.
# Broad definition: includes everything non-secured, NOT just PL/BL/CL.
SECURED_CODES = {
    58, 195, 184, 185, 47, 221, 172, 173, 222, 240, 220, 248, 241, 243, 223, 226,
}

# Guarantor / non-primary responsibility codes (Maker-Guarantor / Authorized-User /
# Deceased) — excluded by borrower-filtered features. Blank responsibility_cd is KEPT.
GUARANTOR_RESPONSIBILITY_CODES = {4, 19, 20}

# ------------------------------------------------------------------ #
# Negative status codes
# Verified from actual RPT_AR.txt values + novScrubBRE_RG.ipynb
# ------------------------------------------------------------------ #

# ASSET_CLASS_CD — values observed in data: S (Standard), B, D, L, M, l
# Negative = anything that is not Standard
NEG_ASSET_CLASS = {
    "B",   # Substandard
    "D",   # Doubtful
    "L",   # Loss
    "M",   # Special Mention / NPA (observed in data)
    "l",   # lowercase Loss (data quality variant observed)
}

# SUIT_FILED_WILLFUL_DFLT — values observed: 0.0, 1.0, 2.0, 3.0, 200+
# 0 = No suit (clean); 1 = Suit Filed; 2 = Willful Default; 3 = Both
# Including both int-string and float-string representations
NEG_SUIT_WILFUL = {
    "1", "2", "3",
    "1.0", "2.0", "3.0",
}

# WRITTEN_OFF_AND_SETTLED_STATUS — values observed in data: 0–16, 99
# From novScrubBRE_RG.ipynb writeoff_codes = ['2.0','3.0','6.0','8.0']
# Broader set covers all write-off/settled statuses (0 and 99 are clean)
#   1: Written Off and Settled    2: Written Off
#   3: Settled                    4: Post Write Off Settled
#   5: Waived Off                 6: Suit Filed + Written Off (WD)
#   7: Suit Filed WD + Written Off WD    8: Suit Filed
# Including both int-string and float-string representations
NEG_WO_SETTLED = {
    "1", "2", "3", "4", "5", "6", "7", "8",
    "1.0", "2.0", "3.0", "4.0", "5.0", "6.0", "7.0", "8.0",
}

# ------------------------------------------------------------------ #
# DPD column names (from RPT_AR.txt header, lowercased in MongoDB)
# 36 months of payment history; index 01 = most recent month
# ------------------------------------------------------------------ #
_DPD_ALL = [f"days_past_due_{str(i).zfill(2)}" for i in range(1, 37)]

DPD_12 = _DPD_ALL[:12]   # last 12 months
DPD_24 = _DPD_ALL[:24]   # last 24 months
DPD_36 = _DPD_ALL        # last 36 months

# ------------------------------------------------------------------ #
# Tradeline columns to read from GCS (not used in MongoDB path)
# Kept here so master_info_builder remains compatible if DATA_SOURCE
# is switched back to 'gcs'.
# ------------------------------------------------------------------ #
TRD_COLS = [
    "customer_id", "acct_type_cd", "open_dt", "closed_dt",
    "orig_loan_am", "balance_am", "past_due_am", "credit_limit_am",
    "asset_class_cd", "suit_filed_willful_dflt", "written_off_and_settled_status",
    "write_off_status_dt", "charge_off_am",
    "responsibility_cd",   # borrower filter for borrower-filtered features (guarantor exclusion)
] + _DPD_ALL

# ============================================================
# FILE-LEVEL COLUMN RENAMES (applied after lowercasing)
# Some Experian files use non-standard column names that must be
# normalised to match BQ_TABLE_SCHEMAS and downstream processing.
# ============================================================
FILE_COLUMN_RENAMES = {
    'rpt_scorev3': {'cust_id': 'customer_id'},
}

# ============================================================
# DATE COLUMNS TO REFORMAT (DD/MM/YYYY → YYYY-MM-DD during ingestion)
# ============================================================
DATE_REFORMAT_COLS = [
    'open_dt', 'closed_dt', 'balance_dt', 'dflt_status_dt',
    'last_payment_dt', 'write_off_status_dt', 'date_reported', 'dob',
]

# ============================================================
# BQ TABLE SCHEMAS — hardcoded to avoid pandas type inference mismatches
# ============================================================
BQ_TABLE_SCHEMAS = {
    'rpt_address': [
        ('customer_id',   'INTEGER'),
        ('address',       'STRING'),
        ('pincode',       'INTEGER'),
        ('date_reported', 'DATE'),
        ('inserted_at',   'DATE'),
    ],
    'rpt_name_dob': [
        ('customer_id', 'INTEGER'),
        ('full_name',   'STRING'),
        ('dob',         'DATE'),
        ('gender',      'INTEGER'),
        ('inserted_at', 'DATE'),
    ],
    'rpt_scorev3': [
        ('customer_id', 'INTEGER'),
        ('score_v3',    'INTEGER'),
        ('inserted_at', 'DATE'),
    ],
    'rpt_email': [
        ('customer_id',   'INTEGER'),
        ('email',         'STRING'),
        ('date_reported', 'DATE'),
        ('inserted_at',   'DATE'),
    ],
    'rpt_enq': [
        ('customer_id',  'INTEGER'),
        ('inq_purp_cd',  'STRING'),
        ('inq_date',     'DATE'),
        ('m_sub_id',     'STRING'),
        ('amount',       'STRING'),
        ('inserted_at',  'DATE'),
    ],
    'rpt_id': [
        ('customer_id',    'INTEGER'),
        ('pan',            'STRING'),
        ('passport',       'STRING'),
        ('voter_id',       'STRING'),
        ('uid',            'STRING'),
        ('ration_card',    'STRING'),
        ('driving_license','STRING'),
        ('inserted_at',    'DATE'),
    ],
    'rpt_phone': [
        ('customer_id',   'INTEGER'),
        ('phone',         'STRING'),
        ('date_reported', 'DATE'),
        ('inserted_at',   'DATE'),
    ],
    'rpt_ar': (
        [
            ('customer_id',                    'INTEGER'),
            ('acct_key',                       'STRING'),
            ('account_nb',                     'STRING'),
            ('m_sub_id',                       'STRING'),
            ('acct_type_cd',                   'STRING'),
            ('open_dt',                        'DATE'),
            ('actual_payment_am',              'STRING'),
            ('asset_class_cd',                 'STRING'),
            ('balance_am',                     'STRING'),
            ('balance_dt',                     'DATE'),
            ('charge_off_am',                  'STRING'),
            ('closed_dt',                      'DATE'),
            ('credit_limit_am',                'STRING'),
            ('days_past_due',                  'STRING'),
            ('dflt_status_dt',                 'DATETIME'),
            ('last_payment_dt',                'DATE'),
            ('orig_loan_am',                   'STRING'),
            ('past_due_am',                    'STRING'),
            ('payment_history_grid',           'STRING'),
            ('suit_filed_willful_dflt',        'STRING'),
            ('written_off_and_settled_status', 'STRING'),
            ('write_off_status_dt',            'DATETIME'),
            ('responsibility_cd',              'STRING'),
            ('portfolio_rating_type_cd',       'STRING'),
        ]
        + [(f'actual_payment_am_{i:02d}', 'STRING') for i in range(1, 37)]
        + [(f'balance_am_{i:02d}',        'STRING') for i in range(1, 37)]
        + [(f'credit_limit_am_{i:02d}',   'STRING') for i in range(1, 37)]
        + [(f'past_due_am_{i:02d}',       'STRING') for i in range(1, 37)]
        + [(f'payment_rating_cd_{i:02d}', 'STRING') for i in range(1, 37)]
        + [(f'days_past_due_{i:02d}',     'STRING') for i in range(1, 37)]
        + [('inserted_at', 'DATE')]
    ),
}


# ============================================================================
# ============================================================================
# SOFT-PULL config (from config/experian_softpull_config.py)
# Real-time XML via bureau_sb table. Field names map to CAIS_Account_DETAILS
# XML tags (Experian CPU2CPU Client Facing Specification V3.5).
# Account_Type codes are 2-char strings (zero-padded) as returned by the API.
# DPD is derived from Payment_History_Profile (36-char string, index 0 = most
# recent month).
#
# COLLISION NOTE: the names below duplicate scrub names above with DIFFERENT
# values (string codes vs int codes). To preserve BOTH without one shadowing
# the other, the soft-pull variants are namespaced with a SOFTPULL_ prefix.
# The original scrub-named symbols above remain the int-code versions.
# ============================================================================
# ============================================================================

# COLLISION: scrub DATA_SOURCE is env-driven ("gcs"/"mongodb"); soft-pull is 'database'.
SOFTPULL_DATA_SOURCE = 'database'

# ------------------------------------------------------------------ #
# Account_Type codes (string, from Experian spec Appendix G)
# ------------------------------------------------------------------ #

# Personal Loan family
SOFTPULL_PL_CODES = {'05', '09', '41', '45', '69'}
#   05 = Personal Loan
#   09 = Loan to Professional
#   41 = Microfinance – Personal Loan
#   45 = P2P Personal Loan
#   69 = Short Term Personal Loan [Unsecured]

# Business Loan family
# (scrub source used a private name _BL_CODES; soft-pull uses public BL_CODES)
SOFTPULL_BL_CODES = {'39', '40', '51', '52', '53', '54', '61'}
#   39 = Mudra Loans
#   40 = Microfinance – Business Loan
#   51 = Business Loan – General
#   52 = Business Loan – Priority Sector – Small Business
#   53 = Business Loan – Priority Sector – Agriculture
#   54 = Business Loan – Priority Sector – Other
#   61 = Business Loan – Unsecured

# Consumer Loan family
SOFTPULL_CL_CODES = {'06'}
#   06 = Consumer Loan

# Combined (used for num_pl_bl_cl_50k_to_5L, num_active_pl_bl_cl)
SOFTPULL_PL_BL_CL_CODES = SOFTPULL_PL_CODES | SOFTPULL_BL_CODES | SOFTPULL_CL_CODES

# Credit Card (utilization + overdue checks)
SOFTPULL_CC_CODES = {'10', '31', '35'}
#   10 = Credit Card
#   31 = Secured Credit Card
#   35 = Corporate Credit Card

# Auto Loan — Kissht criteria 19
SOFTPULL_AL_CODES = {'01', '32', '46'}
#   01 = Auto Loan
#   32 = Used Car Loan
#   46 = P2P Auto Loan

# Home Loan / Loan Against Property — Kissht criteria 19
SOFTPULL_HL_LAP_CODES = {'02', '03', '04', '44'}
#   02 = Housing Loan
#   03 = Property Loan
#   04 = Loan Against Shares/Securities
#   44 = Pradhan Mantri Awas Yojana CLSS

# MFI tradelines — Kissht criteria 23 (no MFI loans allowed)
SOFTPULL_MFI_CODES = {'40', '41', '42', '43'}
#   40 = Microfinance – Business Loan
#   41 = Microfinance – Personal Loan
#   42 = Microfinance – Housing Loan
#   43 = Microfinance – Others

# Thin bureau — Kissht criteria 22 (only KCC/gold/two-wheeler EVER = thin)
SOFTPULL_THIN_BUREAU_CODES = {'13', '07', '36', '70'}
#   13 = Two-Wheeler Loan
#   07 = Gold Loan
#   36 = Kisan Credit Card
#   70 = Priority Sector Gold Loan [Secured]

# Agriculture tradelines — Kissht criteria 6 (not allowed if ONLY agri)
SOFTPULL_AGRI_CODES = {'53', '34', '36'}
#   53 = Business Loan – Priority Sector – Agriculture
#   34 = Tractor Loan
#   36 = Kisan Credit Card

# ------------------------------------------------------------------ #
# Borrower-filtered (direct partner) — generic taxonomy sets (reusable by any partner).
# Soft-pull equivalents of the scrub sets locked in novScrubBRE_RG.ipynb, mapped by
# PRODUCT MEANING using the Experian soft-pull dictionary (Appendix G Account_Type +
# Appendix I AccountHolderTypeCode). The scrub funnel is the source of truth; these mirror
# the SAME products so the RAM "unsecured-ever" / borrower features behave consistently
# across bureau types. Used by master_info_builder soft-pull features for RAM_FINCORP.
# ------------------------------------------------------------------ #

# Secured account types (unsecured = NOT in this set). Mirrors the scrub secured set's
# product meanings: auto/housing/property/LAP-shares/two-wheeler/bank-deposits/commercial-
# vehicle/GECL-secured/secured-CC/used-car/tractor/PMAY/business-secured/business-deposits/
# priority-gold. Regular Gold Loan ('07') is EXCLUDED to match scrub (which omits 191 Gold).
SOFTPULL_SECURED_CODES = {'01', '02', '03', '04', '13', '15', '17', '23',
                     '31', '32', '34', '44', '50', '59', '70'}

# Personal-loan family EXCLUDING microfinance (PL-only, matches scrub {123,187,245,242}): Personal Loan / Loan to
# Professional / P2P Personal / Short-Term PL. EXCLUDES Microfinance-Personal ('41').
PL_NON_MFI_CODES = {'05', '09', '45', '69'}

# Borrower filter — exclude non-primary AccountHoldertypeCode (Appendix I): Authorized User,
# Guarantor, Deceased. Keeps Individual ('1') + Joint ('2'), matching scrub's keep of {1,2}.
GUARANTOR_ACCOUNT_HOLDER_CODES = {'3', '7', 'Z'}

# ------------------------------------------------------------------ #
# Negative status detection
# ------------------------------------------------------------------ #
# For each field, these values are considered "clean" (not negative).
# Any value outside these sets → derogatory account.

# SuitFiledWillfulDefaultWrittenOffStatus — 2-char code per Experian spec
# '00' = No Suit Filed (clean). Everything else (01–09) is derogatory.
NEG_SUIT_WD_WO_SAFE = {'', '00', '0', '-', '_'}

# SuitFiled_WilfulDefault — 2-char code
# '00' = No Suit Filed (clean). '01'+ = Suit Filed / Wilful Default.
NEG_SUIT_WD_SAFE = {'', '00', '0', '000', '-', '_'}

# Written_off_Settled_Status — 2-char code
# '99' = Clear Existing Status (clean). Everything else is derogatory.
NEG_WO_SETTLED_SAFE = {'', '99', '0', '00', '000', '-', '_'}

# ------------------------------------------------------------------ #
# Payment_History_Profile (PHP) — DPD thresholds
# ------------------------------------------------------------------ #
# 36-char string; index 0 = most recent month.
# '0' = 0 DPD   '1' = 1-29 DPD   '2' = 30-59   '3' = 60-89
# '4' = 90-119  '5' = 120+       'X'/'-'/' ' = no data (treat as 0)

PHP_NON_DATA_CHARS = {'X', 'x', '-', ' ', ''}

# Threshold chars: a position counts as DPD-hit if char >= threshold (and data present)
PHP_THRESH_15  = '1'   # ≥ 1-29 DPD window  (covers 15 DPD)
PHP_THRESH_30  = '2'   # ≥ 30-59 DPD
PHP_THRESH_60  = '3'   # ≥ 60-89 DPD
PHP_THRESH_90  = '4'   # ≥ 90-119 DPD

# Windows (months back from today, = number of PHP chars to check)
PHP_WINDOW_3M  =  3
PHP_WINDOW_12M = 12
PHP_WINDOW_24M = 24
PHP_WINDOW_36M = 36
