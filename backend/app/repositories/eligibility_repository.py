"""Data access for eligibility_input (§6.6). SQL only — no business rules."""

from __future__ import annotations

from app.models.eligibility import EligibilityInput
from app.repositories.base import BaseRepository

_COLUMNS = "id, mobile, source, payload, created_at"


def _affected(command_tag: str) -> int:
    """Rows touched, parsed from asyncpg's command tag (e.g. 'UPDATE 5' → 5)."""
    try:
        return int(command_tag.rsplit(" ", 1)[-1])
    except (ValueError, AttributeError):
        return 0


class EligibilityRepository(BaseRepository):
    async def list_by_mobile(self, mobile: str, *, limit: int = 200) -> list[EligibilityInput]:
        """Newest-first history for one mobile (context builder takes latest-per-partner)."""
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM eligibility_input
            WHERE mobile = $1
            ORDER BY created_at DESC, id DESC
            LIMIT $2
            """,
            mobile,
            limit,
            purpose="eligibility.list_by_mobile",
        )
        return [EligibilityInput(**dict(row)) for row in rows]

    async def distinct_mobiles_page(
        self, last_mobile: str | None, limit: int
    ) -> list[str]:
        """Cursor-paged distinct mobiles present in eligibility_input (keyset on mobile).
        Powers the summary-migration bulk rebuild."""
        rows = await self._fetch(
            """
            SELECT DISTINCT mobile FROM eligibility_input
            WHERE ($1::text IS NULL OR mobile > $1)
            ORDER BY mobile
            LIMIT $2
            """,
            last_mobile,
            limit,
            purpose="eligibility.distinct_mobiles_page",
        )
        return [r["mobile"] for r in rows]

    async def eligible_mobiles_for_partner(
        self, partner: str, sources: list[str]
    ) -> list[str]:
        """Distinct mobiles that have an ELIGIBLE eligibility_input row for ``partner``
        within any of ``sources``. Used by pincode backfill to find rebuild candidates."""
        rows = await self._fetch(
            """
            SELECT DISTINCT mobile FROM eligibility_input
            WHERE source = ANY($2::text[])
              AND upper(payload->>'partner') = upper($1)
              AND COALESCE((payload->>'eligible')::boolean, false) = true
            ORDER BY mobile
            """,
            partner,
            sources,
            purpose="eligibility.eligible_mobiles_for_partner",
        )
        return [r["mobile"] for r in rows]

    async def latest_user_id(self, mobile: str) -> str | None:
        """Most recent user_id stamped in any eligibility_input payload for a mobile
        (soft_pull backfill needs user_id to read raw_report). None if never stamped."""
        row = await self._fetchrow(
            """
            SELECT payload->>'user_id' AS user_id FROM eligibility_input
            WHERE mobile = $1 AND payload->>'user_id' IS NOT NULL
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            mobile,
            purpose="eligibility.latest_user_id",
        )
        return row["user_id"] if row and row["user_id"] else None

    async def set_user_id_for_mobiles(
        self, mobiles: list[str], user_ids: list[str]
    ) -> int:
        """Merge user_id into the payload of every eligibility_input row for the given
        mobiles (user-id backfill). Additive — leaves eligibility flags untouched."""
        if not mobiles:
            return 0
        result = await self._execute(
            """
            UPDATE eligibility_input t
            SET payload = t.payload || jsonb_build_object('user_id', v.user_id),
                updated_at = NOW()
            FROM unnest($1::text[], $2::text[]) AS v(mobile, user_id)
            WHERE t.mobile = v.mobile
            """,
            mobiles,
            user_ids,
            purpose="eligibility.set_user_id_for_mobiles",
        )
        return _affected(result)

    async def insert(
        self, *, mobile: str, source: str | None, payload: dict,
        batch_run_id: str | None = None,
    ) -> EligibilityInput:
        # Stamp the run id into the payload (no schema change needed) so a run's rows are
        # traceable: SELECT ... WHERE payload->>'batch_run_id' = '<id>'.
        if batch_run_id is not None:
            payload = {**payload, "batch_run_id": batch_run_id}
        row = await self._fetchrow(
            f"""
            INSERT INTO eligibility_input (mobile, source, payload)
            VALUES ($1, $2, $3)
            RETURNING {_COLUMNS}
            """,
            mobile,
            source,
            payload,
            purpose="eligibility.insert",
        )
        return EligibilityInput(**dict(row))
