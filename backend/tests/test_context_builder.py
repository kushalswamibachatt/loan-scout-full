"""Context builder — eligibility_input rows → EligibilityContext."""

from datetime import datetime, timedelta, timezone

from app.engine import context_builder
from app.models.eligibility import EligibilityInput

NOW = datetime.now(timezone.utc)


def _row(rid, payload, minutes_ago=0):
    return EligibilityInput(
        id=rid,
        mobile="9990001002",
        source="seed",
        payload=payload,
        created_at=NOW - timedelta(minutes=minutes_ago),
    )


def test_builds_walkthrough_context():
    rows = [
        _row(4, {"partner": "GROMO", "lenders": {"ZYPE": 1, "RAMFIN": 0},
                 "lender_bands": {"ZYPE": "HIGH"}}),
        _row(3, {"partner": "KISSHT", "pq": "PQ2", "propensity_band": "LOW"}),
        _row(2, {"partner": "MONEYVIEW", "pq": "PQ1"}),
        _row(1, {"partner": "PREFR", "pq": "PQ1", "propensity_band": "HIGH"}),
    ]
    ctx = context_builder.build(rows)
    assert ctx.pq("MONEYVIEW") == "PQ1"
    assert ctx.pq("KISSHT") == "PQ2"
    assert ctx.lenders("GROMO") == frozenset({"ZYPE"})      # RAMFIN=0 excluded
    assert ctx.is_eligible("GROMO") is True
    assert ctx.is_eligible("HERO_FINCORP") is False


def test_eligible_flag_makes_partner_eligible_without_pq_or_lenders():
    # computed-eligibility payload (run_checks): eligible=true, no PQ, no lenders.
    # MONEYVIEW has no sub-lenders, so only the explicit flag can make it eligible.
    rows = [_row(1, {"partner": "MONEYVIEW", "eligible": True, "propensity": 72})]
    ctx = context_builder.build(rows)
    assert ctx.is_eligible("MONEYVIEW") is True
    assert ctx.pq("MONEYVIEW") is None
    assert ctx.lenders("MONEYVIEW") == frozenset()


def test_no_eligible_flag_and_no_pq_or_lenders_is_ineligible():
    rows = [_row(1, {"partner": "MONEYVIEW", "propensity": 72})]
    ctx = context_builder.build(rows)
    assert ctx.is_eligible("MONEYVIEW") is False


def test_bands_are_per_partner_not_just_prefr():
    # propensity is calculated for all partners/lenders — Prefr was only an example
    rows = [
        _row(2, {"partner": "KISSHT", "pq": "PQ2", "propensity_band": "low"}),
        _row(1, {"partner": "PREFR", "pq": "PQ1", "propensity_band": "HIGH"}),
    ]
    ctx = context_builder.build(rows)
    assert ctx.band_for("PREFR") == "HIGH"
    assert ctx.band_for("KISSHT") == "LOW"                  # normalised upper
    assert ctx.band_for("MONEYVIEW") is None


def test_lender_grain_band_wins_over_partner_grain():
    rows = [_row(1, {"partner": "GROMO", "lenders": ["ZYPE", "RAMFIN"],
                     "propensity_band": "LOW", "lender_bands": {"ZYPE": "HIGH"}})]
    ctx = context_builder.build(rows)
    assert ctx.band_for("GROMO", "ZYPE") == "HIGH"          # lender grain
    assert ctx.band_for("GROMO", "RAMFIN") == "LOW"         # falls back to partner grain
    assert ctx.band_for("GROMO") == "LOW"


# ── band derived from the numeric score (new propensity service) ──────────────
def test_band_derived_from_numeric_score_default_cutoff():
    rows = [_row(1, {"partner": "PREFR", "pq": "PQ1", "propensity": 72})]
    assert context_builder.build(rows).band_for("PREFR") == "HIGH"   # >= 60
    low = [_row(1, {"partner": "KISSHT", "propensity": 40})]
    assert context_builder.build(low).band_for("KISSHT") == "LOW"


def test_explicit_band_wins_over_numeric_score():
    # an already-classified band from upstream is authoritative
    rows = [_row(1, {"partner": "PREFR", "propensity": 10, "propensity_band": "HIGH"})]
    assert context_builder.build(rows).band_for("PREFR") == "HIGH"


def test_config_thresholds_change_the_derived_band():
    rows = [_row(1, {"partner": "KISSHT", "propensity": 65})]
    assert context_builder.build(rows).band_for("KISSHT") == "HIGH"              # default 60
    assert context_builder.build(rows, {"high_min": 70}).band_for("KISSHT") == "LOW"


def test_no_score_and_no_band_leaves_partner_unbanded():
    rows = [_row(1, {"partner": "MONEYVIEW", "pq": "PQ1"})]
    assert context_builder.build(rows).band_for("MONEYVIEW") is None


def test_lender_band_derived_from_lender_propensity_scores():
    rows = [_row(1, {"partner": "GROMO", "lenders": ["ZYPE", "RAMFIN"],
                     "lender_propensity": {"ZYPE": 80, "RAMFIN": 30}})]
    ctx = context_builder.build(rows)
    assert ctx.band_for("GROMO", "ZYPE") == "HIGH"
    assert ctx.band_for("GROMO", "RAMFIN") == "LOW"


def test_latest_row_per_partner_wins():
    rows = [  # newest-first, as the repository returns them
        _row(2, {"partner": "MONEYVIEW", "pq": "PQ2"}, minutes_ago=0),
        _row(1, {"partner": "MONEYVIEW", "pq": "PQ1"}, minutes_ago=60),
    ]
    assert context_builder.build(rows).pq("MONEYVIEW") == "PQ2"


def test_lenders_list_form_and_case():
    ctx = context_builder.build([_row(1, {"partner": "gromo", "lenders": ["zype", "RAMFIN"]})])
    assert ctx.lenders("GROMO") == frozenset({"ZYPE", "RAMFIN"})


def test_rows_without_partner_are_skipped():
    ctx = context_builder.build([_row(1, {"pq": "PQ1"}), _row(2, {})])
    assert ctx.partner_pq == {}
    assert ctx.partner_bands == {}


def test_empty_history_gives_empty_context():
    ctx = context_builder.build([])
    assert ctx.partner_pq == {} and ctx.partner_bands == {}
