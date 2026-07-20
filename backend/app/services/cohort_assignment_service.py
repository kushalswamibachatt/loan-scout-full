"""Cohort assignment business logic — loads arms, applies the deterministic assigner.

Thin orchestration over CohortRepository + engine.assigner. Assignment is
recompute-sticky (the hash alone guarantees stability), so persisting to
experiment_allotments is an audit concern handled by the writer (later milestone),
not here.
"""

from __future__ import annotations

from app.engine import assigner
from app.engine.assigner import CohortAssignment
from app.repositories.cohort_repository import CohortRepository


class CohortAssignmentService:
    def __init__(self, cohort_repo: CohortRepository) -> None:
        self._repo = cohort_repo

    async def assign(
        self,
        entity_id: int | str,
        experiment_name: str,
    ) -> CohortAssignment | None:
        """Return the cohort for ``entity_id`` in ``experiment_name``, or None."""
        cohorts = await self._repo.list_active_by_experiment(experiment_name)
        return assigner.assign(entity_id, experiment_name, cohorts)
