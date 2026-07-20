"""DTOs for the manager config write-API (POST /admin/config/apply).

One request carries a batch of operations. They apply in a single transaction and
the whole config is re-validated once — commit only if valid, else 409 with the
issues. This is the shape a config-editor frontend posts on "Save".
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

from pydantic import BaseModel

from app.schemas.admin import ConfigIssueOut


class LevelVariantIn(BaseModel):
    variant_id: str
    experiment_name: str
    weight: Decimal
    is_control: bool = False
    split_type: str
    split_config: dict = {}


class ConfigOperation(BaseModel):
    """A single config change. Which fields matter depends on `op`; the service
    enforces the required ones and rejects unknown ops.

    Ops:
      create_cohort / update_cohort / retire_cohort / set_control
      add_level / update_level / remove_level
      add_constituent / update_constituent / remove_constituent / move_constituent
      set_level_experiment / remove_level_experiment
    """

    op: str

    # cohort
    cohort_id: Optional[str] = None
    experiment_name: Optional[str] = None
    weight: Optional[Decimal] = None
    is_control: Optional[bool] = None
    is_active: Optional[bool] = None
    label: Optional[str] = None
    notes: Optional[str] = None

    # level
    level_no: Optional[int] = None
    split_type: Optional[str] = None
    split_config: Optional[dict] = None
    advance_condition: Optional[dict] = None
    max_constituents: Optional[int] = None

    # constituent
    constituent_index: Optional[int] = None
    partner: Optional[str] = None
    lender: Optional[str] = None
    attribute: Optional[str] = None
    propensity_band: Optional[str] = None
    gate_spec: Optional[dict] = None
    to_level: Optional[int] = None            # move_constituent target level

    # level experiment
    variants: Optional[list[LevelVariantIn]] = None


class ConfigApplyRequest(BaseModel):
    operations: Optional[list[ConfigOperation]] = None
    grain: Optional[str] = None
    cohorts: Optional[list[dict]] = None
    change: Optional[str] = None


class ConfigApplyResponse(BaseModel):
    applied: int                              # operations committed
    ok: bool                                  # always true on 2xx (errors -> 409)
    warnings: list[ConfigIssueOut] = []       # WARN-level issues in the new config
