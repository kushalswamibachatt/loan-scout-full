"""Split resolvers (§7 / §9 core component) — order a level's eligible constituents.

A level's ``split_type`` decides the order in which its (already eligibility-gated)
constituents are presented. All eligible constituents are shown; the split decides
the sequence — this matches partner-recommender's behaviour, where the L2 split chose
which of MV/Kissht came first and the other filled the next slot.

    fixed       → configured order (by constituent_index). No variation.
    random      → deterministic, sticky per-user shuffle (all shown, order varies).
    weighted    → deterministic per-user order; first-position probability ∝ weight
                  (Efraimidis–Spirakis weighted ordering). random == equal weights.
    propensity  → SELECTS by the user's propensity band (assumption A10): keep
                  constituents whose ``propensity_band`` is NULL (applies to all) or
                  matches the user's band, in configured order. One mechanism covers
                  both uses — gating a single banded slot (L1 Prefr HIGH) and picking
                  a band→variant row (P1/HIGH vs P2/LOW).

The result is capped to the level's ``max_constituents``.

ASSUMPTIONS (pending doubt #2 — split semantics):
  • fixed/random/weighted ORDER all eligible constituents; they do not drop any
    (eligibility already did that).
  • propensity is the one selector: banded rows are kept only on a band match.
Confirm both before relying on them for a live experiment readout.
"""

from __future__ import annotations

import hashlib
import logging

from app.engine.context import EligibilityContext
from app.models.constituent import Constituent
from app.models.level import CascadeLevel

logger = logging.getLogger(__name__)

_TWO_256 = 1 << 256


def _hash_int(*parts: object) -> int:
    key = ":".join(str(p) for p in parts).encode("utf-8")
    return int.from_bytes(hashlib.sha256(key).digest(), "big")


def _hash_unit(*parts: object) -> float:
    """Deterministic value in (0, 1)."""
    return (_hash_int(*parts) + 1) / (_TWO_256 + 1)


def _fixed(cons: list[Constituent], order: list | None = None) -> list[Constituent]:
    """Configured order. Default is by constituent_index; an explicit split_config
    ``order`` (list of constituent_index) overrides it — this is how a level
    experiment reorders the SAME constituents (e.g. MV-first vs Kissht-first).
    Indices not named in ``order`` keep their natural position after the named ones.
    """
    if order:
        rank = {int(idx): pos for pos, idx in enumerate(order)}
        tail = len(rank)
        return sorted(cons, key=lambda c: (rank.get(c.constituent_index, tail), c.constituent_index))
    return sorted(cons, key=lambda c: c.constituent_index)


def _random(cons: list[Constituent], entity_id: int | str, level: CascadeLevel, seed) -> list[Constituent]:
    return sorted(
        cons,
        key=lambda c: _hash_int(entity_id, level.cohort_id, level.level_no, c.constituent_index, "random", seed),
    )


def _weighted(cons: list[Constituent], entity_id: int | str, level: CascadeLevel, seed) -> list[Constituent]:
    if any(c.weight is None for c in cons):
        logger.warning(
            "split: 'weighted' level has constituents with no weight — falling back to random",
            extra={"cohort_id": level.cohort_id, "level_no": level.level_no},
        )
        return _random(cons, entity_id, level, seed)

    def rank_key(c: Constituent) -> float:
        w = float(c.weight)
        if w <= 0:
            return -1.0                                   # zero/negative weight → last
        u = _hash_unit(entity_id, level.cohort_id, level.level_no, c.constituent_index, "weighted", seed)
        return u ** (1.0 / w)                             # Efraimidis–Spirakis key

    return sorted(cons, key=rank_key, reverse=True)


def _propensity(
    cons: list[Constituent], level: CascadeLevel, ctx: EligibilityContext | None
) -> list[Constituent]:
    # Propensity is per partner/lender (manager feedback — Prefr was only an example):
    # each banded constituent is matched against the user's band FOR THAT partner/lender.
    kept = []
    for c in cons:
        if c.propensity_band is None:
            kept.append(c)
            continue
        band = ctx.band_for(c.partner, c.lender) if ctx else None
        if band is not None and band.upper() == c.propensity_band.upper():
            kept.append(c)
    if not kept and cons:
        logger.info(
            "split: propensity level emptied — no constituent matches the user's bands",
            extra={"cohort_id": level.cohort_id, "level_no": level.level_no},
        )
    return _fixed(kept)


def resolve(
    level: CascadeLevel,
    constituents: list[Constituent],
    entity_id: int | str,
    ctx: EligibilityContext | None = None,
) -> list[Constituent]:
    """Order ``constituents`` (already gate-filtered) per the level's split, capped to n."""
    if not constituents:
        return []

    seed = (level.split_config or {}).get("seed")
    stype = level.split_type

    if stype == "fixed":
        ordered = _fixed(constituents, (level.split_config or {}).get("order"))
    elif stype == "random":
        ordered = _random(constituents, entity_id, level, seed)
    elif stype == "weighted":
        ordered = _weighted(constituents, entity_id, level, seed)
    elif stype == "propensity":
        ordered = _propensity(constituents, level, ctx)
    else:
        logger.warning(
            "split: unknown split_type — falling back to fixed order",
            extra={"cohort_id": level.cohort_id, "level_no": level.level_no, "split_type": stype},
        )
        ordered = _fixed(constituents)

    if level.max_constituents is not None:
        ordered = ordered[: level.max_constituents]
    return ordered
