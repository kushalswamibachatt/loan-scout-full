"""Data access for cascade_cohorts (§6.1). SQL only — no business rules."""

from __future__ import annotations

from app.models.cohort import Cohort
from app.repositories.base import BaseRepository

_COLUMNS = """
    cohort_id, experiment_name, weight, is_control, is_active,
    label, notes, created_at, updated_at
"""


class CohortRepository(BaseRepository):
    async def list_active_by_experiment(self, experiment_name: str) -> list[Cohort]:
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM cascade_cohorts
            WHERE experiment_name = $1 AND is_active = 1
            ORDER BY cohort_id
            """,
            experiment_name,
            purpose="cohorts.list_active_by_experiment",
        )
        return [Cohort(**dict(row)) for row in rows]

    async def list_all_active(self) -> list[Cohort]:
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM cascade_cohorts
            WHERE is_active = 1
            ORDER BY experiment_name, cohort_id
            """,
            purpose="cohorts.list_all_active",
        )
        return [Cohort(**dict(row)) for row in rows]

    async def get(self, cohort_id: str) -> Cohort | None:
        row = await self._fetchrow(
            f"""
            SELECT {_COLUMNS}
            FROM cascade_cohorts
            WHERE cohort_id = $1
            """,
            cohort_id,
            purpose="cohorts.get",
        )
        return Cohort(**dict(row)) if row else None

    # ── writes (admin config API) ─────────────────────────────────────────────
    async def insert(
        self, *, cohort_id, experiment_name, weight, is_control, label=None, notes=None
    ) -> None:
        await self._execute(
            """
            INSERT INTO cascade_cohorts
                (cohort_id, experiment_name, weight, is_control, label, notes)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            cohort_id, experiment_name, weight, is_control, label, notes,
            purpose="cohorts.insert",
        )

    async def update(self, cohort_id: str, fields: dict) -> None:
        await self._update_row(
            "cascade_cohorts", pk={"cohort_id": cohort_id}, fields=fields,
            purpose="cohorts.update",
        )

    async def clear_control(self, experiment_name: str) -> None:
        """Unset is_control on every arm of an experiment (before naming a new one)."""
        await self._execute(
            "UPDATE cascade_cohorts SET is_control = 0, updated_at = NOW() "
            "WHERE experiment_name = $1",
            experiment_name,
            purpose="cohorts.clear_control",
        )
