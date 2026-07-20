"""Propensity band classification — numeric score → HIGH/LOW via config thresholds."""

from decimal import Decimal

from app.engine.propensity import DEFAULT_HIGH_MIN, classify_band, high_min


# ── default cutoff (60) ───────────────────────────────────────────────────────
def test_default_cutoff_splits_high_low():
    assert classify_band(60) == "HIGH"          # boundary is inclusive
    assert classify_band(59.9) == "LOW"
    assert classify_band(100) == "HIGH"
    assert classify_band(0) == "LOW"


def test_missing_score_gives_no_band():
    # no PL/BL/CL history upstream → None, never forced HIGH/LOW
    assert classify_band(None) is None


# ── config-driven cutoff (tunable without redeploy) ──────────────────────────
def test_custom_threshold_from_config():
    th = {"high_min": 75}
    assert classify_band(74.99, th) == "LOW"
    assert classify_band(75, th) == "HIGH"


def test_high_min_resolves_and_defaults():
    assert high_min(None) == DEFAULT_HIGH_MIN
    assert high_min({}) == DEFAULT_HIGH_MIN
    assert high_min({"high_min": 40}) == 40.0
    assert high_min({"HIGH_MIN": 55}) == 55.0     # case-tolerant key
    assert high_min({"high_min": "nan?"}) == DEFAULT_HIGH_MIN  # junk → default


# ── score coercion & bad inputs ──────────────────────────────────────────────
def test_score_types_are_coerced():
    assert classify_band(Decimal("80")) == "HIGH"
    assert classify_band("55") == "LOW"
    assert classify_band("90") == "HIGH"


def test_invalid_scores_give_no_band():
    assert classify_band("not-a-number") is None
    assert classify_band(True) is None            # bool guarded (int subclass)
    assert classify_band([70]) is None
