"""Deterministic cohort assignment — SHA-256 bucketing (§7 core component).

Ported byte-for-byte from partner-recommender ``api/experiments/assigner.py`` so a
user is placed in the SAME cohort by both systems. The hash is the contract; do not
change the key format, encoding, byte order, or modulus.

Algorithm
─────────
    key    = "{entity_id}:{experiment_name}"          (UTF-8 bytes)
    digest = SHA-256(key)                             (32 bytes / 256 bits)
    bucket = int.from_bytes(digest, "big") % 100      ∈ [0, 99]
    cohort = the arm whose cumulative-weight range covers ``bucket``

Properties
──────────
  • Deterministic + sticky — same (entity_id, experiment_name) always yields the
    same bucket, so a user never drifts between cohorts. No state is stored.
  • Uniform — SHA-256 spreads entities evenly over 0–99; a weight of W receives
    ≈ W% of users (mod-bias is ~10⁻⁷⁶, negligible).

Arm ordering
────────────
  cascade_cohorts has no explicit arm-index column, so arms are ordered by
  ``cohort_id`` to give the cumulative-weight walk a stable, reproducible order.
  The bucket→cohort mapping is therefore fixed for a given set of arms + weights.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from decimal import Decimal

from app.models.cohort import Cohort

logger = logging.getLogger(__name__)

_HUNDRED = Decimal("100")


@dataclass(frozen=True)
class CohortAssignment:
    """In-flight assignment result (persisted form is ExperimentAllotment)."""

    entity_id: str
    experiment_name: str
    cohort_id: str
    bucket: int


def bucket(entity_id: int | str, experiment_name: str) -> int:
    """Return the deterministic bucket in [0, 99] for this entity + experiment."""
    key = f"{entity_id}:{experiment_name}".encode("utf-8")
    digest = hashlib.sha256(key).digest()
    return int.from_bytes(digest, "big") % 100


def weights_sum(cohorts: list[Cohort]) -> Decimal:
    return sum((c.weight for c in cohorts), Decimal("0"))


def assign(
    entity_id: int | str,
    experiment_name: str,
    cohorts: list[Cohort],
) -> CohortAssignment | None:
    """Assign ``entity_id`` to one cohort of ``experiment_name``.

    ``cohorts`` are the arms of a single experiment (as returned by
    CohortRepository.list_active_by_experiment). Returns ``None`` when there are
    no active arms. Logs — but does not raise — on a misconfigured weight sum.
    """
    active = [c for c in cohorts if c.is_active == 1]
    if not active:
        logger.warning(
            "CohortAssigner: no active cohorts — cannot assign",
            extra={"experiment": experiment_name, "entity_id": str(entity_id)},
        )
        return None

    ordered = sorted(active, key=lambda c: c.cohort_id)

    total = weights_sum(ordered)
    if total != _HUNDRED:
        logger.warning(
            "CohortAssigner: arm weights do not sum to 100 — assignment may be skewed",
            extra={"experiment": experiment_name, "weight_sum": str(total)},
        )

    bkt = bucket(entity_id, experiment_name)
    cumulative = Decimal("0")
    for cohort in ordered:
        cumulative += cohort.weight
        if bkt < cumulative:
            return CohortAssignment(
                entity_id=str(entity_id),
                experiment_name=experiment_name,
                cohort_id=cohort.cohort_id,
                bucket=bkt,
            )

    # Reached only when weights sum to < 100 and the bucket falls past the last
    # arm's range — fall back to the last arm (deterministic, never raises).
    last = ordered[-1]
    return CohortAssignment(
        entity_id=str(entity_id),
        experiment_name=experiment_name,
        cohort_id=last.cohort_id,
        bucket=bkt,
    )
