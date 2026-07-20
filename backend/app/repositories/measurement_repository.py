"""Data access for the measurement readout — per-cohort approval counts. SQL only.

Reads recommendations_summary, which stamps ``cohort_id`` on every served row, so
per-arm outcomes need no join to experiment_allotments. Grain is per-user: served =
distinct mobiles in the cohort; approved = distinct mobiles with a success-status slot.
"""

from __future__ import annotations

from app.repositories.base import BaseRepository


class MeasurementRepository(BaseRepository):
    async def approval_by_cohort(
        self, cohort_ids: list[str], success_statuses: list[str]
    ) -> dict[str, tuple[int, int]]:
        """Return {cohort_id: (served, approved)} for the given cohorts.

        Cohorts with no served rows are simply absent from the map; callers default
        them to (0, 0).
        """
        if not cohort_ids:
            return {}
        rows = await self._fetch(
            """
            SELECT
                cohort_id,
                COUNT(DISTINCT mobile) AS served,
                COUNT(DISTINCT mobile) FILTER (WHERE status = ANY($2)) AS approved
            FROM recommendations_summary
            WHERE cohort_id = ANY($1)
            GROUP BY cohort_id
            """,
            cohort_ids,
            success_statuses,
            purpose="measurement.approval_by_cohort",
        )
        return {r["cohort_id"]: (r["served"], r["approved"]) for r in rows}

    async def approval_by_level_variant(
        self, experiment_name: str, success_statuses: list[str]
    ) -> dict[str, tuple[int, int]]:
        """Return {variant_id: (served, approved)} for a level-grain experiment.

        Reads the ``experiment_tags`` JSONB stamped on every served row —
        experiment_tags ->> experiment_name is the user's variant. Only rows tagged
        with this experiment participate (experiment_tags ? experiment_name). Grain
        is per-user, mirroring approval_by_cohort; the GIN index backs both operators.
        """
        rows = await self._fetch(
            """
            SELECT
                experiment_tags ->> $1 AS variant_id,
                COUNT(DISTINCT mobile) AS served,
                COUNT(DISTINCT mobile) FILTER (WHERE status = ANY($2)) AS approved
            FROM recommendations_summary
            WHERE experiment_tags ? $1
            GROUP BY experiment_tags ->> $1
            """,
            experiment_name,
            success_statuses,
            purpose="measurement.approval_by_level_variant",
        )
        return {r["variant_id"]: (r["served"], r["approved"]) for r in rows}
