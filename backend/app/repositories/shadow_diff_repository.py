"""Data access for cascade_shadow_diffs (§M4 parity) — records one shadow diff.

Append-only audit of new-engine-vs-live divergence per user, so M4 can aggregate
how far the new cascade drifts from the current output before cutover.
"""

from __future__ import annotations

from app.engine.shadow_diff import ShadowDiff
from app.repositories.base import BaseRepository


class ShadowDiffRepository(BaseRepository):
    async def record(
        self, *, mobile: str, experiment: str | None, cohort_id: str | None, diff: ShadowDiff
    ) -> None:
        await self._execute(
            """
            INSERT INTO cascade_shadow_diffs
                (mobile, experiment, cohort_id, identical, live_count, shadow_count,
                 added, removed, reordered)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            """,
            mobile,
            experiment,
            cohort_id,
            1 if diff.identical else 0,
            diff.live_count,
            diff.shadow_count,
            [s.to_dict() for s in diff.added],
            [s.to_dict() for s in diff.removed],
            [r.to_dict() for r in diff.reordered],
            purpose="shadow_diff.record",
        )
