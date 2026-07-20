"""Shadow-diff (§M4 parity) — compare a fresh engine build against the live output.

Before flipping the ``cascade_model`` kill switch to ``cohort_level``, we run the
new engine in *shadow*: compute what it WOULD serve, but diff it against the rows
currently in ``recommendations_summary`` (the legacy/flat output) instead of
overwriting them. This module is the pure diff — no IO, fully testable.

Slot identity = (partner, lender, attribute), matching the serve grain (the
recommendations_summary unique key). A diff classifies each identity as:

    added     — in the new (shadow) build, absent from live
    removed    — in live, absent from the new build
    reordered  — present in both, but at a different serve_priority

``identical`` is true only when all three are empty (same slots, same order).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SlotRef:
    partner: str
    lender: str | None
    attribute: str | None
    serve_priority: int

    def to_dict(self) -> dict:
        return {
            "partner": self.partner,
            "lender": self.lender,
            "attribute": self.attribute,
            "serve_priority": self.serve_priority,
        }


@dataclass(frozen=True)
class Reorder:
    partner: str
    lender: str | None
    attribute: str | None
    live_priority: int
    shadow_priority: int

    def to_dict(self) -> dict:
        return {
            "partner": self.partner,
            "lender": self.lender,
            "attribute": self.attribute,
            "live_priority": self.live_priority,
            "shadow_priority": self.shadow_priority,
        }


@dataclass(frozen=True)
class ShadowDiff:
    identical: bool
    live_count: int
    shadow_count: int
    added: list[SlotRef]        # shadow has, live lacks
    removed: list[SlotRef]      # live has, shadow lacks
    reordered: list[Reorder]    # both have, different serve_priority


def _identity(partner: str, lender: str | None, attribute: str | None) -> tuple:
    return (partner.upper(), (lender or "").upper(), (attribute or "").upper())


def diff(live_rows, shadow_slots) -> ShadowDiff:
    """Diff live recommendations_summary rows against fresh engine ResolvedSlots.

    ``live_rows`` and ``shadow_slots`` each need ``partner``, ``lender``,
    ``attribute`` and ``serve_priority`` attributes (RecommendationRow / ResolvedSlot).
    """
    live = {_identity(r.partner, r.lender, r.attribute): r for r in live_rows}
    shadow = {_identity(s.partner, s.lender, s.attribute): s for s in shadow_slots}

    added = [
        SlotRef(s.partner, s.lender, s.attribute, s.serve_priority)
        for ident, s in shadow.items() if ident not in live
    ]
    removed = [
        SlotRef(r.partner, r.lender, r.attribute, r.serve_priority)
        for ident, r in live.items() if ident not in shadow
    ]
    reordered = [
        Reorder(s.partner, s.lender, s.attribute,
                live[ident].serve_priority, s.serve_priority)
        for ident, s in shadow.items()
        if ident in live and live[ident].serve_priority != s.serve_priority
    ]

    added.sort(key=lambda x: x.serve_priority)
    removed.sort(key=lambda x: x.serve_priority)
    reordered.sort(key=lambda x: x.shadow_priority)

    return ShadowDiff(
        identical=not (added or removed or reordered),
        live_count=len(live_rows),
        shadow_count=len(shadow_slots),
        added=added,
        removed=removed,
        reordered=reordered,
    )
