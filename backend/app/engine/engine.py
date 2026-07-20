"""Cascade engine (§7.6) — the 2-D builder.

For one user in one cohort:

    for each active level (L1 → Ln):
        constituents = active slots at that level
        1. GATE   — drop slots whose gate_spec fails eligibility (gate.passes)
        2. SPLIT  — order/select survivors per the level's split_type (split.resolve)
        3. EMIT   — append in order
    flatten → compact serve_priority 1..N, KEEPING the configured level_no
              (stable label for measurement even when a level collapses)

Advance behaviour is NOT executed here — the engine emits the ordered list; the
advance rule (confirmed: rejection or offer-disabled moves the user to the next
slot) is applied downstream by the system that talks to lenders (A12).

Dedupe (confirmed): a constituent identity — (partner, lender, attribute,
propensity_band), partner mandatory, rest optional — never repeats across the
cascade. Config validation flags duplicates as ERROR; the engine also skips any
repeat defensively at build time.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from app.engine import gate, level_experiment, split
from app.engine.cascade_config import CascadeConfig
from app.engine.context import EligibilityContext

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedSlot:
    serve_priority: int
    cohort_id: str
    level_no: int
    constituent_index: int
    partner: str
    lender: str | None
    attribute: str | None


def identity(partner: str, lender: str | None, attribute: str | None,
             propensity_band: str | None) -> tuple:
    """Constituent identity — partner mandatory, the rest optional (normalised)."""
    return (
        partner.upper(),
        (lender or "").upper(),
        (attribute or "").upper(),
        (propensity_band or "").upper(),
    )


def build(
    cohort_id: str,
    config: CascadeConfig,
    ctx: EligibilityContext,
    entity_id: int | str,
) -> list[ResolvedSlot]:
    """Build the ordered, tagged cascade for ``entity_id`` in ``cohort_id``."""
    levels = config.levels_for(cohort_id)
    if not levels:
        logger.warning("engine: cohort has no active levels", extra={"cohort_id": cohort_id})
        return []

    slots: list[ResolvedSlot] = []
    seen: set[tuple] = set()
    priority = 0
    for level in levels:
        # level-grain experiment: if this level runs its own experiment, the user's
        # variant overrides the level's split for this build (overlapping experiments).
        effective = level
        variants = config.level_variants(cohort_id, level.level_no)
        if variants:
            chosen, _ = level_experiment.resolve_variant(entity_id, variants)
            if chosen is not None:
                effective = replace(level, split_type=chosen.split_type,
                                    split_config=chosen.split_config or {})

        candidates = config.constituents_for(cohort_id, level.level_no)
        eligible = [c for c in candidates if gate.passes(c.gate_spec, c.partner, ctx)]
        ordered = split.resolve(effective, eligible, entity_id, ctx=ctx)

        if candidates and not ordered:
            logger.info(
                "engine: level emptied by gate/split — descending",
                extra={"cohort_id": cohort_id, "level_no": level.level_no,
                       "candidates": len(candidates)},
            )
        for con in ordered:
            ident = identity(con.partner, con.lender, con.attribute, con.propensity_band)
            if ident in seen:
                logger.warning(
                    "engine: duplicate constituent identity — skipped (no repeats across levels)",
                    extra={"cohort_id": cohort_id, "level_no": level.level_no,
                           "identity": "/".join(x for x in ident if x)},
                )
                continue
            seen.add(ident)
            priority += 1
            slots.append(ResolvedSlot(
                serve_priority=priority,
                cohort_id=cohort_id,
                level_no=level.level_no,           # configured level, NOT the compacted order
                constituent_index=con.constituent_index,
                partner=con.partner,
                lender=con.lender,
                attribute=con.attribute,
            ))

    if not slots:
        logger.info("engine: cascade is empty for user", extra={"cohort_id": cohort_id})
    return slots
