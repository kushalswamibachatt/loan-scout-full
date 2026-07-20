"""Domain records for the measurement readout (§M4 measurement).

A readout compares every cohort of one experiment against its control arm on
approval rate, using the attributable ``cohort_id`` already stamped on every
``recommendations_summary`` row. Grain is per-user (distinct mobile): a user is
"approved" if any of their served slots reached a success status.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CohortOutcome:
    cohort_id: str
    is_control: bool
    served: int                     # distinct mobiles served in this cohort
    approved: int                   # distinct mobiles with a success-status slot
    approval_rate: float            # approved / served, 0.0 when served == 0
    lift_vs_control: float | None   # approval_rate - control_rate (pp); None if no control/self
    is_winner: bool = False


@dataclass(frozen=True)
class MeasurementReadout:
    experiment: str
    success_statuses: list[str]
    control_cohort_id: str | None
    winner_cohort_id: str | None    # highest approval_rate among cohorts with served > 0
    cohorts: list[CohortOutcome]
