"""Shadow-diff (M4 parity) — pure new-engine-vs-live comparison."""

from app.engine.shadow_diff import diff


class _Row:
    """Minimal stand-in for RecommendationRow / ResolvedSlot (only the fields diff reads)."""

    def __init__(self, partner, serve_priority, lender=None, attribute=None):
        self.partner = partner
        self.lender = lender
        self.attribute = attribute
        self.serve_priority = serve_priority


def test_identical_when_same_slots_same_order():
    live = [_Row("MONEYVIEW", 1), _Row("KISSHT", 2)]
    shadow = [_Row("MONEYVIEW", 1), _Row("KISSHT", 2)]
    d = diff(live, shadow)
    assert d.identical is True
    assert d.added == [] and d.removed == [] and d.reordered == []
    assert d.live_count == 2 and d.shadow_count == 2


def test_added_and_removed_detected():
    live = [_Row("MONEYVIEW", 1), _Row("GROMO", 2)]     # GROMO only in live
    shadow = [_Row("MONEYVIEW", 1), _Row("KISSHT", 2)]  # KISSHT only in shadow
    d = diff(live, shadow)
    assert d.identical is False
    assert [s.partner for s in d.added] == ["KISSHT"]
    assert [s.partner for s in d.removed] == ["GROMO"]
    assert d.reordered == []


def test_reordered_detected():
    live = [_Row("MONEYVIEW", 1), _Row("KISSHT", 2)]
    shadow = [_Row("KISSHT", 1), _Row("MONEYVIEW", 2)]   # swapped
    d = diff(live, shadow)
    assert d.identical is False
    assert d.added == [] and d.removed == []
    moved = {r.partner: (r.live_priority, r.shadow_priority) for r in d.reordered}
    assert moved == {"MONEYVIEW": (1, 2), "KISSHT": (2, 1)}


def test_identity_includes_lender_and_attribute():
    # same partner, different attribute → distinct slots (one added, one removed)
    live = [_Row("PREFR", 1, attribute="P1")]
    shadow = [_Row("PREFR", 1, attribute="P2")]
    d = diff(live, shadow)
    assert [s.attribute for s in d.added] == ["P2"]
    assert [s.attribute for s in d.removed] == ["P1"]


def test_empty_live_makes_everything_added():
    d = diff([], [_Row("MONEYVIEW", 1)])
    assert d.live_count == 0 and d.shadow_count == 1
    assert [s.partner for s in d.added] == ["MONEYVIEW"]
    assert d.identical is False
