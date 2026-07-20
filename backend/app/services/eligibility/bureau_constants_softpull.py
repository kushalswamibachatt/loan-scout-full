"""
Soft-pull bureau constants — the ``experian_softpull_config`` equivalent.

partner-recommender kept scrub and soft-pull code sets in TWO separate config files because
they define the SAME names with DIFFERENT values (scrub = int codes; soft-pull = zero-padded
strings). Those files were merged into ``bureau_constants.py`` with the soft-pull collisions
namespaced ``SOFTPULL_*``. This module re-exposes the soft-pull set under the ORIGINAL plain
names, so ``softpull_builder`` and ``bureau_registry('soft_pull')`` read soft-pull values —
byte-faithful to partner-recommender ``config/experian_softpull_config.py``.

Do NOT import scrub-valued names here; ``bureau_constants`` (plain names) is the scrub config.
"""

from __future__ import annotations

from app.services.eligibility.bureau_constants import (
    # collisions → soft-pull values restored under their original plain names
    SOFTPULL_DATA_SOURCE as DATA_SOURCE,
    SOFTPULL_PL_CODES as PL_CODES,
    SOFTPULL_BL_CODES as BL_CODES,
    SOFTPULL_CL_CODES as CL_CODES,
    SOFTPULL_PL_BL_CL_CODES as PL_BL_CL_CODES,
    SOFTPULL_CC_CODES as CC_CODES,
    SOFTPULL_AL_CODES as AL_CODES,
    SOFTPULL_HL_LAP_CODES as HL_LAP_CODES,
    SOFTPULL_MFI_CODES as MFI_CODES,
    SOFTPULL_THIN_BUREAU_CODES as THIN_BUREAU_CODES,
    SOFTPULL_AGRI_CODES as AGRI_CODES,
    SOFTPULL_SECURED_CODES as SECURED_CODES,
    # soft-pull-only names (no collision — already plain in bureau_constants)
    PL_NON_MFI_CODES,
    GUARANTOR_ACCOUNT_HOLDER_CODES,
    NEG_SUIT_WD_WO_SAFE,
    NEG_SUIT_WD_SAFE,
    NEG_WO_SETTLED_SAFE,
    PHP_NON_DATA_CHARS,
    PHP_THRESH_15,
    PHP_THRESH_30,
    PHP_THRESH_60,
    PHP_THRESH_90,
    PHP_WINDOW_3M,
    PHP_WINDOW_12M,
    PHP_WINDOW_24M,
    PHP_WINDOW_36M,
)
