"""Data access for cascade_constituents (§6.3). SQL only — no business rules."""

from __future__ import annotations

from app.models.constituent import Constituent
from app.repositories.base import BaseRepository

_COLUMNS = """
    cohort_id, level_no, constituent_index, partner, lender, attribute,
    propensity_band, weight, gate_spec, is_active, created_at, updated_at
"""


class ConstituentRepository(BaseRepository):
    async def list_by_cohort(self, cohort_id: str, *, active_only: bool = True) -> list[Constituent]:
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM cascade_constituents
            WHERE cohort_id = $1 AND (is_active = 1 OR $2)
            ORDER BY level_no, constituent_index
            """,
            cohort_id,
            not active_only,
            purpose="constituents.list_by_cohort",
        )
        return [Constituent(**dict(row)) for row in rows]

    async def list_by_level(
        self, cohort_id: str, level_no: int, *, active_only: bool = True
    ) -> list[Constituent]:
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM cascade_constituents
            WHERE cohort_id = $1 AND level_no = $2 AND (is_active = 1 OR $3)
            ORDER BY constituent_index
            """,
            cohort_id,
            level_no,
            not active_only,
            purpose="constituents.list_by_level",
        )
        return [Constituent(**dict(row)) for row in rows]

    # ── writes (admin config API) ─────────────────────────────────────────────
    async def insert(
        self, *, cohort_id, level_no, constituent_index, partner, lender=None,
        attribute=None, propensity_band=None, weight=None, gate_spec=None,
    ) -> None:
        await self._execute(
            """
            INSERT INTO cascade_constituents
                (cohort_id, level_no, constituent_index, partner, lender, attribute,
                 propensity_band, weight, gate_spec)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            cohort_id, level_no, constituent_index, partner, lender, attribute,
            propensity_band, weight, gate_spec or {},
            purpose="constituents.insert",
        )

    async def update(
        self, cohort_id: str, level_no: int, constituent_index: int, fields: dict
    ) -> None:
        await self._update_row(
            "cascade_constituents",
            pk={"cohort_id": cohort_id, "level_no": level_no,
                "constituent_index": constituent_index},
            fields=fields, purpose="constituents.update",
        )

    async def max_index(self, cohort_id: str, level_no: int) -> int:
        """Highest constituent_index at a level (0 if none) — for appends/moves."""
        row = await self._fetchrow(
            "SELECT COALESCE(MAX(constituent_index), 0) AS m "
            "FROM cascade_constituents WHERE cohort_id = $1 AND level_no = $2",
            cohort_id, level_no, purpose="constituents.max_index",
        )
        return row["m"]
