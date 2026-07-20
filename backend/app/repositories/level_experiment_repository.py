"""Data access for cascade_level_experiments — level-grain experiment variants. SQL only."""

from __future__ import annotations

from app.models.level_experiment import LevelExperimentVariant
from app.repositories.base import BaseRepository

_COLUMNS = """
    cohort_id, level_no, variant_id, experiment_name, weight, is_control,
    split_type, split_config, is_active, created_at, updated_at
"""


class LevelExperimentRepository(BaseRepository):
    async def list_by_cohort(
        self, cohort_id: str, *, active_only: bool = True
    ) -> list[LevelExperimentVariant]:
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM cascade_level_experiments
            WHERE cohort_id = $1 AND (is_active = 1 OR $2)
            ORDER BY level_no, variant_id
            """,
            cohort_id,
            not active_only,
            purpose="level_experiments.list_by_cohort",
        )
        return [LevelExperimentVariant(**dict(row)) for row in rows]

    # ── writes (admin config API) ─────────────────────────────────────────────
    async def upsert(
        self, *, cohort_id, level_no, variant_id, experiment_name, weight,
        is_control, split_type, split_config,
    ) -> None:
        await self._execute(
            """
            INSERT INTO cascade_level_experiments
                (cohort_id, level_no, variant_id, experiment_name, weight,
                 is_control, split_type, split_config, is_active)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 1)
            ON CONFLICT (cohort_id, level_no, variant_id) DO UPDATE SET
                experiment_name = EXCLUDED.experiment_name, weight = EXCLUDED.weight,
                is_control = EXCLUDED.is_control, split_type = EXCLUDED.split_type,
                split_config = EXCLUDED.split_config, is_active = 1, updated_at = NOW()
            """,
            cohort_id, level_no, variant_id, experiment_name, weight,
            is_control, split_type, split_config or {},
            purpose="level_experiments.upsert",
        )

    async def deactivate_level(self, cohort_id: str, level_no: int) -> None:
        """Retire all variants at a (cohort, level) — used before replacing the set."""
        await self._execute(
            "UPDATE cascade_level_experiments SET is_active = 0, updated_at = NOW() "
            "WHERE cohort_id = $1 AND level_no = $2",
            cohort_id, level_no, purpose="level_experiments.deactivate_level",
        )
