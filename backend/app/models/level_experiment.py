"""Domain record for cascade_level_experiments — a level-grain experiment variant.

A level may carry its OWN experiment (its own experiment_name = its own hash salt),
independent of the cohort experiment, so two experiments overlap on the same user
at different grains. One row = one variant (arm) of that level experiment; the
chosen variant overrides the level's split_type/split_config for that user.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class LevelExperimentVariant:
    cohort_id: str
    level_no: int
    variant_id: str
    experiment_name: str          # own salt — distinct from the cohort experiment
    weight: Decimal               # arms of one level experiment sum to 100
    is_control: int
    split_type: str               # what this variant does at the level
    split_config: dict
    is_active: int
    created_at: datetime
    updated_at: datetime
