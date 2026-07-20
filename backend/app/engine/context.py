"""Runtime eligibility context consumed by the gate evaluator and split resolvers.

This is the in-flight, per-user view of eligibility — distinct from the persisted
``EligibilityInput`` rows it is derived from. The context builder turns
eligibility_input history into one of these; the gate/split code and their tests
construct it directly.

Propensity is calculated for ALL partners/lenders (manager feedback 2026-07-03 —
Prefr was only an example), so bands live per partner with an optional per-lender
grain; ``band_for()`` resolves lender-grain first, then partner-grain.

Lender codes are stored upper-cased; ``pq`` is "PQ1" / "PQ2" / None per partner.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class EligibilityContext:
    partner_pq: Mapping[str, str | None] = field(default_factory=dict)
    partner_lenders: Mapping[str, frozenset[str]] = field(default_factory=dict)
    partner_bands: Mapping[str, str] = field(default_factory=dict)            # partner -> band
    lender_bands: Mapping[str, Mapping[str, str]] = field(default_factory=dict)  # partner -> {lender: band}
    eligible_partners: frozenset[str] = field(default_factory=frozenset)      # explicitly flagged eligible

    def pq(self, partner: str) -> str | None:
        return self.partner_pq.get(partner)

    def lenders(self, partner: str) -> frozenset[str]:
        return frozenset(self.partner_lenders.get(partner, frozenset()))

    def band_for(self, partner: str, lender: str | None = None) -> str | None:
        """The user's propensity band for a constituent — lender grain wins over partner grain."""
        if lender:
            band = (self.lender_bands.get(partner) or {}).get(str(lender).upper())
            if band:
                return band
        return self.partner_bands.get(partner)

    def is_eligible(self, partner: str) -> bool:
        """A partner is eligible if it was explicitly flagged eligible, OR has a PQ
        tier, OR ≥1 eligible sub-lender. The explicit flag covers computed-eligibility
        payloads (run_checks emits `eligible` with no PQ), including no-lender partners
        like MONEYVIEW that would otherwise look ineligible here."""
        return (
            partner in self.eligible_partners
            or self.pq(partner) is not None
            or bool(self.lenders(partner))
        )
