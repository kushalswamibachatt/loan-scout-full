"""CONTROL parity — ported PriorityResolver ordering over active partners."""

from datetime import datetime, timezone

from app.engine.legacy_parity import LegacyParityResolver, rows_from_eligibility
from app.models.eligibility import EligibilityInput
from app.models.priority_rule import PriorityRule

NOW = datetime.now(timezone.utc)


def _rule(name, order, condition, ordering):
    return PriorityRule(id=order, name=name, eval_order=order, condition=condition,
                        ordering=ordering, valid_from=None, valid_until=None,
                        is_active=1, misc_info={}, created_at=NOW, updated_at=NOW)


def _elig(mobile, *payloads):
    # newest-first, as list_by_mobile returns
    return [EligibilityInput(id=i, mobile=mobile, source="t", payload=p, created_at=NOW)
            for i, p in enumerate(payloads)]


def _default_rule():
    return _rule("default", 100, {}, [
        {"partner": "PREFR", "priority": 1}, {"partner": "MONEYVIEW", "priority": 2},
        {"partner": "KISSHT", "priority": 3}, {"partner": "GROMO", "priority": 4}])


def _order(rows):
    return [r["partner"] for r in rows]


def test_rows_from_eligibility_latest_per_partner():
    rows = _elig("9", {"partner": "MONEYVIEW", "pq": "PQ1"},
                 {"partner": "MONEYVIEW", "pq": "PQ2"},   # older dup — ignored
                 {"partner": "kissht", "pq": "PQ2"})
    out = rows_from_eligibility(rows)
    assert _order(out) == ["MONEYVIEW", "KISSHT"]         # upper-cased, deduped
    assert out[0]["pq"] == "PQ1"                          # newest wins


def test_default_order_applies_to_all():
    rows = rows_from_eligibility(_elig("9", {"partner": "GROMO"}, {"partner": "PREFR"},
                                       {"partner": "KISSHT"}))
    out = LegacyParityResolver([_default_rule()]).resolve(rows, "9")
    assert _order(out) == ["PREFR", "KISSHT", "GROMO"]    # by default priorities
    assert [r["effective_priority"] for r in out] == [1, 2, 3]


def test_cohort_split_reorders_by_mobile_hash():
    # first rule (eval_order 10) puts MV before KISSHT only for hash bucket 0
    split = _rule("mv_ks", 10, {"type": "cohort_split", "hash_mod": 2, "cohort_value": 0},
                  [{"partner": "MONEYVIEW", "priority": 1}, {"partner": "KISSHT", "priority": 2}])
    resolver = LegacyParityResolver([split, _default_rule()])
    import hashlib
    orders = set()
    for m in ("100", "101", "102", "103", "104", "105"):
        rows = rows_from_eligibility(_elig(m, {"partner": "MONEYVIEW"}, {"partner": "KISSHT"}))
        out = _order(resolver.resolve(rows, m))
        bucket = int(hashlib.md5(m.encode()).hexdigest(), 16) % 2
        if bucket == 0:
            assert out == ["MONEYVIEW", "KISSHT"]         # split rule fired
        orders.add(tuple(out))
    assert ("MONEYVIEW", "KISSHT") in orders              # at least one bucket-0 mobile


def test_attribute_condition_matches_row_field():
    # boost $self to priority 1 only when pq == PQ1. KISSHT (PQ1) is boosted above
    # MONEYVIEW, which would otherwise precede it by default order (MV 2, KISSHT 3).
    rule = _rule("pq1_boost", 10,
                 {"type": "attribute", "source": "rec_field", "field": "pq",
                  "operator": "eq", "value": "PQ1"},
                 [{"partner": "$self", "priority": 1}])          # per-partner ($self) mode
    resolver = LegacyParityResolver([rule, _default_rule()])
    rows = rows_from_eligibility(_elig("9", {"partner": "KISSHT", "pq": "PQ1"},
                                       {"partner": "MONEYVIEW", "pq": "PQ2"}))
    out = _order(resolver.resolve(rows, "9"))
    assert out == ["KISSHT", "MONEYVIEW"]                  # PQ1 boost beats MV's default


def test_unmatched_partner_sinks_last():
    rule = _rule("only_gromo", 10, {}, [{"partner": "GROMO", "priority": 1}])
    rows = rows_from_eligibility(_elig("9", {"partner": "GROMO"}, {"partner": "KISSHT"}))
    out = _order(LegacyParityResolver([rule]).resolve(rows, "9"))
    assert out == ["GROMO", "KISSHT"]                      # KISSHT matched no rule -> last


def test_experiment_condition_is_false_without_user_service():
    rule = _rule("exp", 10, {"type": "experiment", "experiment_name": "X", "cohort": "C0"},
                 [{"partner": "KISSHT", "priority": 1}])
    rows = rows_from_eligibility(_elig("9", {"partner": "PREFR"}, {"partner": "KISSHT"}))
    out = _order(LegacyParityResolver([rule, _default_rule()]).resolve(rows, "9", user_id=42))
    assert out == ["PREFR", "KISSHT"]                      # experiment ignored -> default order
