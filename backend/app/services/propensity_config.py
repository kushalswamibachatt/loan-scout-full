"""
Propensity configuration — weights, time windows, ticket bands, logic matrix, and the
per-partner ticket-band profiles.

These are domain constants (not env config), so they live beside the scorer rather than in
``app/config.py``. Under the self-serve cascade goal these become DB-editable later — keep
them here as constants for the migration.

Ported VERBATIM (propensity-only constants) from partner-recommender
``config/partner_config.py``. Ranking constants (PARTNER_PRIORITY, PARTNER_COOL_OFF_DAYS,
PARTNER_ACTIVE, NO_SOURCE_PARTNER_ENABLED, DEFAULT_FRESHNESS_DAYS, PARTNER_FRESHNESS_DAYS)
are intentionally NOT ported — they belong to the ranking engine.
"""

from __future__ import annotations

# Propensity scoring — ticket bands and typical tenure per partner.
# These are INDEPENDENT of eligibility cutoffs (e.g. eligibility may check 50K–5L,
# but propensity may score a wider or narrower range).
PARTNER_PROPENSITY_PROFILE = {
    'MONEYVIEW': {
        'ticket_bands': ['lte_50k', '50k_1L'],
    },
    'PREFR': {
        'ticket_bands': ['50k_1L', '1L_2L', '2L_5L'],
    },
    # Prefr tier 2 (new-gating incremental base) — same ticket bands as MoneyView.
    'PREFR_T2': {
        'ticket_bands': ['lte_50k', '50k_1L'],
    },
    'HERO_FINCORP': {
        'ticket_bands': ['50k_1L', '1L_2L', '2L_5L'],
    },
    'KISSHT': {
        'ticket_bands': ['lte_50k', '50k_1L'],
    },
    'GROMO': {
        'ticket_bands': ['lte_50k'],
    },
    'CREDITSEA': {
        'ticket_bands': ['lte_50k'],
    },
    'PAISABOXX': {
        'ticket_bands': ['lte_50k'],
    },
    # RAM FINCORP — small-ticket (payday / short EMI). Intended band is "smaller than
    # lte_50k"; using lte_50k until a sub-50k PROPENSITY_TICKET_BANDS entry is added.
    'RAM_FINCORP': {
        'ticket_bands': ['lte_50k'],
    },
    # FatakPay — small-ticket PL; scored on the lte_50k band like the other bottom-tier partners.
    'FATAK_PAY': {
        'ticket_bands': ['lte_50k'],
    },
}

# Propensity definitions and model parameters
PROPENSITY_WEIGHTS = {
    'volume': 0.40,
    'capacity': 0.35,
    'cyclicality': 0.25
}

PROPENSITY_TICKET_BANDS = {
    'lte_50k': (0, 50_000),
    '50k_1L':  (50_000, 100_000),
    '1L_2L':   (100_000, 200_000),
    '2L_5L':   (200_000, 500_000),
    '5L_10L':  (500_000, 1_000_000),
    'gt_10L':  (1_000_000, float('inf'))
}

PROPENSITY_WINDOWS_M = [3, 6, 12, 24, 36]

# Bureau reporting lag (30-45d); note the 90 day PARTNER_COOL_OFF_DAYS handles the lifetime cache!
PROPENSITY_STALENESS_BUFFER_DAYS = 45

# The complex threshold logical matrices governing cyclical phase and capacity scores
PROPENSITY_LOGIC_MATRIX = {
    'volume': {
        'recent_bonus_months': 6,
        'recent_bonus_score': 10
    },
    'capacity': {
        'freed_empty_score': 100,
        'freed_active_score': 85,
        'steady_score': 60,
        'steady_active_ratio_max': 0.5,
        'loaded_score': 40,
        'saturated_score': 20,
        'saturated_active_ratio_min': 0.8,
        'saturated_estimated_min': 3,
        'dormant_score': 15,
        'closure_bonus_score': 10
    },
    'cyclicality': {
        'gap_short': 90,
        'gap_moderate': 180,
        'gap_long': 365,
        'std_tight': 30,
        'strength_tight_consistent': 1.0,
        'strength_tight_erratic': 0.7,
        'strength_moderate_consistent': 0.6,
        'strength_moderate_erratic': 0.4,
        'strength_long': 0.3,
        'strength_very_long': 0.2,
        'strength_only_one': 0.3,
        'strength_only_two_tight': 0.7,
        'strength_only_two_loose': 0.4,
        'phase_overdue_ratio': 1.0,
        'phase_overdue_score': 100,
        'phase_approaching_ratio': 0.8,
        'phase_approaching_score': 90,
        'phase_mid_ratio': 0.5,
        'phase_mid_score': 60,
        'phase_early_ratio': 0.25,
        'phase_early_score': 35,
        'phase_just_borrowed_score': 15,
        'btb_bonus_score': 10,
        'btb_bonus_min_count': 2
    }
}
