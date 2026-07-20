"""
Bureau reads — soft-pull raw Experian CPU2CPU XML rows from Postgres.

Feeds ``app/services/features/softpull_builder.py``. SQL only, no business rules
(layer rule §7). Ported from partner-recommender's soft-pull ``raw_report`` reads
(``api/helper_utils/softpull_master_builder.py::_fetch_rows``).
"""

from __future__ import annotations

from typing import List

import asyncpg

from app.repositories.base import BaseRepository


class BureauRepository(BaseRepository):
    async def fetch_softpull_raw(self, inserted_at: str) -> List[asyncpg.Record]:
        """Fetch the latest raw_report row per user (``bureau_sb`` / ``raw_report`` table).

        ``inserted_at`` is part of the interface but intentionally NOT bound into the SQL —
        the read returns the latest row per user across all dates (faithful to the source
        ``softpull_master_builder._fetch_rows``); any date scoping happens downstream.
        """
        return await self._fetch(
            """
            SELECT user_id, report, report_date
            FROM (
                SELECT rr.user_id,
                       rr.report,
                       rr.report_date,
                       ROW_NUMBER() OVER (
                           PARTITION BY rr.user_id
                           ORDER BY rr.report_date DESC NULLS LAST, rr.ctid DESC
                       ) AS rn
                FROM raw_report rr
                WHERE rr.user_id IS NOT NULL
            ) sub
            WHERE rn = 1
            """,
            purpose="fetch_softpull_raw",
        )
