"""
Propensity scoring — pure function, no side effects.

Computes a per-partner propensity score (0–100) from bureau-derived features
built by master_info_builder.  Three sub-scores:

  1. Volume & Recency   (40%)  — in-band PL/BL/CL counts across time windows
  2. Borrowing Capacity  (35%)  — delta-based: freed vs loaded, per customer's own cycle
  3. Cyclicality & Phase (25%)  — cycle_strength × cycle_phase

All thresholds are per-customer (derived from their own history), not static.
"""

import json
import logging

import numpy as np
import pandas as pd

from app.services.propensity_config import (
    PROPENSITY_WEIGHTS,
    PROPENSITY_WINDOWS_M,
    PROPENSITY_LOGIC_MATRIX,
    PROPENSITY_TICKET_BANDS
)

logger = logging.getLogger(__name__)

# Weights — v0 heuristic, calibrate with disbursal data in ~90 days
W_VOLUME = PROPENSITY_WEIGHTS['volume']
W_CAPACITY = PROPENSITY_WEIGHTS['capacity']
W_CYCLICALITY = PROPENSITY_WEIGHTS['cyclicality']


def compute_vectorised(df: pd.DataFrame, partner_profile: dict) -> pd.DataFrame:
    """
    Compute propensity for all rows in df against a partner profile.

    Args:
        df: Customer-level DataFrame (one row per customer) from master table.
            Must contain prop_vol_*, prop_* columns from master_info_builder.
        partner_profile: dict with 'ticket_bands' list
            e.g. {'ticket_bands': ['50k_1L', '1L_2L', '2L_5L']}

    Returns:
        DataFrame with columns: customer_id, propensity, propensity_components
    """
    n = len(df)
    bands = partner_profile['ticket_bands']
    L_VOL = PROPENSITY_LOGIC_MATRIX['volume']
    L_CAP = PROPENSITY_LOGIC_MATRIX['capacity']
    L_CYC = PROPENSITY_LOGIC_MATRIX['cyclicality']

    # ================================================================
    # SUB-SCORE 1: Volume & Recency (0–100)
    # ================================================================
    # Sum cube features for this partner's ticket bands per time window
    in_band = {}
    for wm in PROPENSITY_WINDOWS_M:
        cols = [f'prop_vol_{b}_{wm}m' for b in bands]
        present = [c for c in cols if c in df.columns]
        in_band[wm] = df[present].sum(axis=1).fillna(0) if present else pd.Series(0, index=df.index)

    volume_score = (
        60 * np.minimum(1, in_band[3])
        + 25 * np.minimum(1, in_band[6] / 2)
        + 15 * np.minimum(1, in_band[12] / 3)
    )

    # Bonus: latest loan in partner's band AND within recent bonus months
    if 'prop_latest_ticket' in df.columns and 'prop_months_since_last' in df.columns:
        latest_amt = df['prop_latest_ticket'].fillna(0)
        latest_in_band = pd.Series(False, index=df.index)
        for b in bands:
            lo, hi = PROPENSITY_TICKET_BANDS.get(b, (0, 0))
            latest_in_band = latest_in_band | ((latest_amt > lo) & (latest_amt <= hi))
        bonus = (latest_in_band & (df['prop_months_since_last'].fillna(9999) <= L_VOL['recent_bonus_months'])).astype(int) * L_VOL['recent_bonus_score']
        volume_score = np.minimum(100, volume_score + bonus)

    volume_score = np.clip(volume_score, 0, 100)

    # ================================================================
    # SUB-SCORE 2: Borrowing Capacity (0–100)
    # delta-based: freed up vs loaded up, relative to customer's cycle
    # ================================================================
    estimated_active = df.get('prop_estimated_active', pd.Series(0, index=df.index)).fillna(0)
    mean_gap = df.get('prop_mean_gap_days', pd.Series(np.nan, index=df.index))
    max_concurrent = df.get('prop_max_concurrent', pd.Series(1, index=df.index)).fillna(1)
    num_total = df.get('prop_num_pl_bl_cl_total', pd.Series(0, index=df.index)).fillna(0)

    # Pick opened/closed counts from window closest to customer's cycle
    all_band_names = list(PROPENSITY_TICKET_BANDS.keys())

    def _sum_all_bands(wm):
        cols = [f'prop_vol_{b}_{wm}m' for b in all_band_names]
        present = [c for c in cols if c in df.columns]
        return df[present].sum(axis=1).fillna(0) if present else pd.Series(0, index=df.index)

    opened_3m = _sum_all_bands(3)
    opened_6m = _sum_all_bands(6)
    opened_12m = _sum_all_bands(12)
    closed_3m = df.get('prop_num_closed_3m', pd.Series(0, index=df.index)).fillna(0)
    closed_6m = df.get('prop_num_closed_6m', pd.Series(0, index=df.index)).fillna(0)
    closed_12m = df.get('prop_num_closed_12m', pd.Series(0, index=df.index)).fillna(0)

    # Select window closest to customer's cycle
    gap_days = mean_gap.fillna(180)  # default 6m for unknown cycle
    opened_cycle = np.where(gap_days <= 120, opened_3m,
                   np.where(gap_days <= 270, opened_6m, opened_12m))
    closed_cycle = np.where(gap_days <= 120, closed_3m,
                   np.where(gap_days <= 270, closed_6m, closed_12m))

    # delta = opened - closed in the cycle window
    # delta > 0 → net loaded up. delta < 0 → net freed up.
    delta = opened_cycle - closed_cycle

    # Capacity relative to customer's own max
    active_ratio = np.where(max_concurrent > 0,
                            estimated_active / max_concurrent,
                            np.where(estimated_active > 0, 1.0, 0.0))

    capacity_score = pd.Series(50.0, index=df.index)  # default: neutral

    # Freed capacity (closed more than opened) → highest
    freed = delta < 0
    capacity_score = np.where(
        freed & (estimated_active == 0), L_CAP['freed_empty_score'],
        np.where(freed, L_CAP['freed_active_score'], capacity_score)
    )
    # Steady, low load
    steady_low = (delta == 0) & (active_ratio <= L_CAP['steady_active_ratio_max'])
    capacity_score = np.where(steady_low, L_CAP['steady_score'], capacity_score)
    # Recently loaded up
    loaded = delta > 0
    capacity_score = np.where(loaded, L_CAP['loaded_score'], capacity_score)
    # Saturated (high active relative to own max)
    saturated = (active_ratio >= L_CAP['saturated_active_ratio_min']) & (estimated_active >= L_CAP['saturated_estimated_min']) & (~freed)
    capacity_score = np.where(saturated, L_CAP['saturated_score'], capacity_score)
    # Dormant (0 active, no recent closures)
    dormant = (estimated_active == 0) & (closed_3m == 0) & (num_total > 0) & (~freed)
    capacity_score = np.where(dormant, L_CAP['dormant_score'], capacity_score)

    # Bonus: closed a loan in last 3 months → freed FOIR
    closure_bonus = (closed_3m > 0).astype(int) * L_CAP['closure_bonus_score']
    capacity_score = np.clip(capacity_score + closure_bonus, 0, 100)

    # ================================================================
    # SUB-SCORE 3: Cyclicality & Phase (0–100)
    # cyclicality_score = cycle_strength × cycle_phase
    # ================================================================
    gap_std = df.get('prop_gap_days_std', pd.Series(np.nan, index=df.index))
    months_since_last = df.get('prop_months_since_last', pd.Series(np.nan, index=df.index))
    num_btb = df.get('prop_num_back_to_back', pd.Series(0, index=df.index)).fillna(0)

    # --- Cycle Strength (0–1) ---
    strength = pd.Series(0.0, index=df.index)
    mg = mean_gap.fillna(9999)
    gs = gap_std.fillna(9999)

    # Stacking
    strength = np.where(mg <= 0, 1.0, strength)
    # Tight + consistent
    strength = np.where((mg > 0) & (mg <= L_CYC['gap_short']) & (gs <= L_CYC['std_tight']), L_CYC['strength_tight_consistent'], strength)
    # Tight + erratic
    strength = np.where((mg > 0) & (mg <= L_CYC['gap_short']) & (gs > L_CYC['std_tight']), L_CYC['strength_tight_erratic'], strength)
    # Moderate + consistent
    strength = np.where((mg > L_CYC['gap_short']) & (mg <= L_CYC['gap_moderate']) & (gs <= L_CYC['std_tight']), L_CYC['strength_moderate_consistent'], strength)
    # Moderate + erratic
    strength = np.where((mg > L_CYC['gap_short']) & (mg <= L_CYC['gap_moderate']) & (gs > L_CYC['std_tight']), L_CYC['strength_moderate_erratic'], strength)
    # Long gaps
    strength = np.where((mg > L_CYC['gap_moderate']) & (mg <= L_CYC['gap_long']), L_CYC['strength_long'], strength)
    # Very long
    strength = np.where(mg > L_CYC['gap_long'], L_CYC['strength_very_long'], strength)
    # Only 1 prior loan
    only_one = (num_total == 1)
    strength = np.where(only_one, L_CYC['strength_only_one'], strength)
    # Only 2 loans
    only_two = (num_total == 2) & (mean_gap.notna())
    strength = np.where(only_two & (mg <= L_CYC['gap_short']), L_CYC['strength_only_two_tight'], np.where(only_two, L_CYC['strength_only_two_loose'], strength))
    # No PL/BL/CL
    strength = np.where(num_total == 0, 0.0, strength)

    # --- Cycle Phase (0–100) ---
    expected_cycle_m = mg / 30.44
    msl = months_since_last.fillna(9999)
    phase_ratio = np.where(expected_cycle_m > 0, msl / expected_cycle_m, 0)

    phase = pd.Series(0.0, index=df.index)
    phase = np.where(phase_ratio >= L_CYC['phase_overdue_ratio'], L_CYC['phase_overdue_score'], phase)
    phase = np.where((phase_ratio >= L_CYC['phase_approaching_ratio']) & (phase_ratio < L_CYC['phase_overdue_ratio']), L_CYC['phase_approaching_score'], phase)
    phase = np.where((phase_ratio >= L_CYC['phase_mid_ratio']) & (phase_ratio < L_CYC['phase_approaching_ratio']), L_CYC['phase_mid_score'], phase)
    phase = np.where((phase_ratio >= L_CYC['phase_early_ratio']) & (phase_ratio < L_CYC['phase_mid_ratio']), L_CYC['phase_early_score'], phase)
    phase = np.where(phase_ratio < L_CYC['phase_early_ratio'], L_CYC['phase_just_borrowed_score'], phase)
    # No data
    phase = np.where(num_total <= 1, 50, phase)
    phase = np.where(num_total == 0, 0, phase)

    # Combined cyclicality
    cyclicality_score = 100 * strength * (phase / 100)

    # Back-to-back bonus
    cyclicality_score = np.where(num_btb >= L_CYC['btb_bonus_min_count'], np.minimum(100, cyclicality_score + L_CYC['btb_bonus_score']), cyclicality_score)
    cyclicality_score = np.clip(cyclicality_score, 0, 100)

    # ================================================================
    # FINAL PROPENSITY
    # ================================================================
    propensity = np.round(
        W_VOLUME * volume_score
        + W_CAPACITY * capacity_score
        + W_CYCLICALITY * cyclicality_score
    ).astype(float)

    # NULL if no PL/BL/CL history
    propensity = np.where(num_total == 0, np.nan, propensity)

    # Build components JSON
    components = _build_components(
        volume_score, capacity_score, cyclicality_score,
        strength, phase, delta, estimated_active, num_total,
    )

    result = pd.DataFrame({
        'customer_id': df['customer_id'].values,
        'propensity': propensity,
        'propensity_components': components,
    })
    result['propensity'] = result['propensity'].where(result['propensity'].notna(), other=None)

    return result


def _build_components(volume, capacity, cyclicality,
                      strength, phase, delta, estimated_active, num_total):
    """Build JSON components column for diagnostics."""
    volume = np.asarray(volume)
    capacity = np.asarray(capacity)
    cyclicality = np.asarray(cyclicality)
    strength = np.asarray(strength)
    phase = np.asarray(phase)
    delta = np.asarray(delta)
    estimated_active = np.asarray(estimated_active)
    num_total = np.asarray(num_total)

    components = []
    for i in range(len(volume)):
        if num_total[i] == 0:
            components.append(None)
            continue

        v = float(volume[i]) if not np.isnan(volume[i]) else None
        c = float(capacity[i]) if not np.isnan(capacity[i]) else None
        cy = float(cyclicality[i]) if not np.isnan(cyclicality[i]) else None

        components.append(json.dumps({
            'volume': round(v) if v is not None else None,
            'capacity': round(c) if c is not None else None,
            'cyclicality': round(cy) if cy is not None else None,
            'cycle_strength': round(float(strength[i]), 2),
            'cycle_phase': round(float(phase[i])),
            'delta_active': int(delta[i]),
            'estimated_active': int(estimated_active[i]),
            'version': 'v0_equal',
        }))
    return components
