"""Propensity band classification (§6.6 / §7 propensity service).

The heavy 0–100 propensity SCORE is computed upstream (partner-recommender's
bureau pipeline, `helper_utils/propensity.compute_vectorised`); this service only
turns a score into the HIGH/LOW BAND that `propensity` splits route on.

Bands do NOT exist upstream — partner-recommender stores only the numeric score
(§11: "extend with bands"). They are defined HERE, as a single global cutoff that
is tunable via propensity_config.thresholds without a redeploy:

    score >= high_min  → HIGH
    score <  high_min  → LOW
    score is None      → None   (no PL/BL/CL history upstream; a banded slot is
                                  then simply not matched, never forced HIGH/LOW)
"""

from __future__ import annotations

from typing import Mapping

DEFAULT_HIGH_MIN = 60.0
HIGH = "HIGH"
LOW = "LOW"


def _coerce(score) -> float | None:
    """Best-effort numeric coercion; bad/None/bool inputs become None (no band)."""
    if score is None or isinstance(score, bool):  # bool is an int subclass — guard it
        return None
    try:
        return float(score)
    except (TypeError, ValueError):
        return None


def high_min(thresholds: Mapping | None) -> float:
    """Resolve the HIGH cutoff from config thresholds, defaulting to 60."""
    if thresholds:
        raw = thresholds.get("high_min", thresholds.get("HIGH_MIN"))
        val = _coerce(raw)
        if val is not None:
            return val
    return DEFAULT_HIGH_MIN


def classify_band(score, thresholds: Mapping | None = None) -> str | None:
    """Numeric propensity score → HIGH/LOW band. A missing/invalid score → None."""
    val = _coerce(score)
    if val is None:
        return None
    return HIGH if val >= high_min(thresholds) else LOW
