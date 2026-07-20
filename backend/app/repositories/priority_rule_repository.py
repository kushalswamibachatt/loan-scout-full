"""Data access for priority_rules (CONTROL parity). SQL only — mirrors the legacy
partner-recommender query: active rules within their date window, in eval_order."""

from __future__ import annotations

from app.models.priority_rule import PriorityRule
from app.repositories.base import BaseRepository

_COLUMNS = """
    id, name, eval_order, condition, ordering, valid_from, valid_until,
    is_active, misc_info, created_at, updated_at
"""


class PriorityRuleRepository(BaseRepository):
    async def list_active(self) -> list[PriorityRule]:
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM priority_rules
            WHERE is_active = 1
              AND (valid_from  IS NULL OR valid_from  <= CURRENT_DATE)
              AND (valid_until IS NULL OR valid_until >= CURRENT_DATE)
            ORDER BY eval_order
            """,
            purpose="priority_rules.list_active",
        )
        return [PriorityRule(**dict(row)) for row in rows]
