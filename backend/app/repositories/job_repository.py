"""Data access for jobs_audit — batch/job run status. SQL only, no business rules.

Reuses partner-recommender's shared jobs_audit table (create → progress → finish, read by
job_id). jobs_audit has no batch_run_id/error columns, so loan-scout keeps those plus the
run counts in the free-text ``detail`` field as a JSON string (partner-recommender uses
``detail`` for free text too). Lookups are by job_id.
"""

from __future__ import annotations

import json

from app.models.job import Job
from app.repositories.base import BaseRepository

_COLUMNS = (
    "job_id, job_type, inserted_at, bureau_type, status, progress_pct, "
    "current_step, detail, started_at, updated_at, completed_at"
)


def _dumps(detail: dict | None) -> str | None:
    return None if detail is None else json.dumps(detail, default=str)


def _loads(detail) -> dict:
    if not detail:
        return {}
    if isinstance(detail, dict):          # already decoded (e.g. jsonb column)
        return detail
    try:
        parsed = json.loads(detail)
        return parsed if isinstance(parsed, dict) else {"detail": parsed}
    except (ValueError, TypeError):
        return {"detail": str(detail)}    # legacy free-text detail from partner-recommender


class JobRepository(BaseRepository):
    async def create(
        self, *, job_id: str, job_type: str, bureau_type: str | None = None,
        inserted_at: str | None = None, detail: dict | None = None,
    ) -> None:
        await self._execute(
            """
            INSERT INTO jobs_audit
                (job_id, job_type, inserted_at, bureau_type, status, progress_pct,
                 current_step, detail)
            VALUES ($1, $2, $3, $4, 'started', 0, 'accepted', $5)
            """,
            job_id, job_type, inserted_at, bureau_type, _dumps(detail),
            purpose="jobs.create",
        )

    async def update(
        self, *, job_id: str, status: str | None = None, progress_pct: int | None = None,
        current_step: str | None = None, detail: dict | None = None,
    ) -> None:
        """Patch a job. Only provided fields change; completed_at is stamped on a terminal
        status. ``detail`` (when given) replaces the stored JSON blob."""
        await self._execute(
            """
            UPDATE jobs_audit
            SET status       = COALESCE($2, status),
                progress_pct = COALESCE($3, progress_pct),
                current_step = COALESCE($4, current_step),
                detail       = COALESCE($5, detail),
                updated_at   = CURRENT_TIMESTAMP,
                completed_at = CASE WHEN $2 IN ('completed', 'failed', 'cancelled')
                                    THEN CURRENT_TIMESTAMP ELSE completed_at END
            WHERE job_id = $1
            """,
            job_id, status, progress_pct, current_step, _dumps(detail),
            purpose="jobs.update",
        )

    async def get(self, job_id: str) -> Job | None:
        row = await self._fetchrow(
            f"SELECT {_COLUMNS} FROM jobs_audit WHERE job_id = $1 LIMIT 1",
            job_id,
            purpose="jobs.get",
        )
        if not row:
            return None
        data = dict(row)
        data["detail"] = _loads(data.get("detail"))
        return Job(**data)

    async def running_for(self, job_type: str, inserted_at: str | None) -> Job | None:
        """A still-running job of the same type+target (duplicate-run guard)."""
        row = await self._fetchrow(
            f"""
            SELECT {_COLUMNS} FROM jobs_audit
            WHERE job_type = $1 AND status IN ('started', 'running')
              AND ($2::text IS NULL OR inserted_at = $2)
            ORDER BY started_at DESC LIMIT 1
            """,
            job_type, inserted_at,
            purpose="jobs.running_for",
        )
        if not row:
            return None
        data = dict(row)
        data["detail"] = _loads(data.get("detail"))
        return Job(**data)
