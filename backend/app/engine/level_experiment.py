"""Level-grain experiment resolution — overlapping experiments (§10).

A level may run its OWN experiment: its own experiment_name (salt), its own variant
arms + weights. Because the salt differs from the cohort experiment, the two
assignments are INDEPENDENT — a user can be in COHORT_1 (cohort experiment) AND in
the KISSHT_FIRST arm (this level's experiment) at once, uncorrelated. That is what
"two experiments at different grains, on the same user" means.

Reuses the cohort assigner's SHA-256 bucketing verbatim (same math, different salt).
The chosen variant overrides the level's split_type/split_config for that user; the
allotment is recorded under the level experiment's own name for independent readout.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.engine import assigner
from app.engine.cascade_config import CascadeConfig
from app.models.level_experiment import LevelExperimentVariant


@dataclass(frozen=True)
class LevelAllotment:
    cohort_id: str
    level_no: int
    experiment_name: str
    variant_id: str
    bucket: int


def resolve_variant(
    entity_id: int | str,
    variants: list[LevelExperimentVariant],
) -> tuple[LevelExperimentVariant | None, int | None]:
    """Pick one variant for this user via the level experiment's own salt.

    Variants of one level experiment share an experiment_name; arms are walked in
    variant_id order by cumulative weight. Returns (None, None) when there are no
    active variants — the level then keeps its own configured split.
    """
    active = [v for v in variants if v.is_active == 1]
    if not active:
        return None, None
    experiment_name = active[0].experiment_name
    ordered = sorted(active, key=lambda v: v.variant_id)
    bkt = assigner.bucket(entity_id, experiment_name)
    cumulative = Decimal("0")
    for v in ordered:
        cumulative += v.weight
        if bkt < cumulative:
            return v, bkt
    return ordered[-1], bkt          # weights sum < 100 → last arm (deterministic)


def allotments_for(
    config: CascadeConfig,
    cohort_id: str,
    entity_id: int | str,
) -> list[LevelAllotment]:
    """Every level-experiment arm this user landed in — for allotment recording."""
    out: list[LevelAllotment] = []
    for level in config.levels_for(cohort_id):
        variants = config.level_variants(cohort_id, level.level_no)
        if not variants:
            continue
        chosen, bkt = resolve_variant(entity_id, variants)
        if chosen is not None:
            out.append(LevelAllotment(
                cohort_id=cohort_id,
                level_no=level.level_no,
                experiment_name=chosen.experiment_name,
                variant_id=chosen.variant_id,
                bucket=bkt,
            ))
    return out
