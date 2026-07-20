"""Data access for cascade_levels (§6.2). SQL only — no business rules."""

from __future__ import annotations

from app.models.level import CascadeLevel
from app.repositories.base import BaseRepository

_COLUMNS = """
    cohort_id, level_no, split_type, split_config, advance_condition,
    max_constituents, is_active, created_at, updated_at
"""


class LevelRepository(BaseRepository):
    async def list_by_cohort(self, cohort_id: str, *, active_only: bool = True) -> list[CascadeLevel]:
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM cascade_levels
            WHERE cohort_id = $1 AND (is_active = 1 OR $2)
            ORDER BY level_no
            """,
            cohort_id,
            not active_only,
            purpose="levels.list_by_cohort",
        )
        return [CascadeLevel(**dict(row)) for row in rows]

    # ── writes (admin config API) ─────────────────────────────────────────────
    async def insert(
        self, *, cohort_id, level_no, split_type, split_config,
        advance_condition, max_constituents,
    ) -> None:
        await self._execute(
            """
            INSERT INTO cascade_levels
                (cohort_id, level_no, split_type, split_config, advance_condition, max_constituents)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            cohort_id, level_no, split_type, split_config, advance_condition, max_constituents,
            purpose="levels.insert",
        )

    async def update(self, cohort_id: str, level_no: int, fields: dict) -> None:
        await self._update_row(
            "cascade_levels", pk={"cohort_id": cohort_id, "level_no": level_no},
            fields=fields, purpose="levels.update",
        )
