"""Data access for experiment_allotments (§6.6). SQL only — no business rules.

Assignment is recompute-sticky (the hash alone guarantees it), so the persisted row
is an audit/readout record: the FIRST write wins and later recomputes never move a
user. Idempotency is enforced in the query (INSERT ... WHERE NOT EXISTS), NOT by a DB
unique constraint — the cascade tables carry no constraints, so the write must not
depend on one (an ON CONFLICT would fail with "no unique or exclusion constraint
matching" on a constraint-free table).
"""

from __future__ import annotations

from app.models.experiment import ExperimentAllotment
from app.repositories.base import BaseRepository

_COLUMNS = "user_id, experiment_name, cohort_id, bucket, created_at"


class ExperimentRepository(BaseRepository):
    async def record(
        self, *, user_id: str, experiment_name: str, cohort_id: str, bucket: int | None
    ) -> None:
        # First-write-wins without a unique constraint: insert only if no row exists
        # for (user_id, experiment_name). A concurrent double-insert can at worst leave
        # a duplicate audit row with the SAME (deterministic) cohort_id — harmless, and
        # get() reads a single row regardless.
        await self._execute(
            """
            INSERT INTO experiment_allotments (user_id, experiment_name, cohort_id, bucket)
            SELECT $1::text, $2::text, $3::text, $4::int
            WHERE NOT EXISTS (
                SELECT 1 FROM experiment_allotments
                WHERE user_id = $1 AND experiment_name = $2
            )
            """,
            user_id,
            experiment_name,
            cohort_id,
            bucket,
            purpose="allotments.record",
        )

    async def get(self, user_id: str, experiment_name: str) -> ExperimentAllotment | None:
        row = await self._fetchrow(
            f"""
            SELECT {_COLUMNS}
            FROM experiment_allotments
            WHERE user_id = $1 AND experiment_name = $2
            """,
            user_id,
            experiment_name,
            purpose="allotments.get",
        )
        return ExperimentAllotment(**dict(row)) if row else None
