"""Data access for recommendations_summary (§6.5) — the served output. SQL only."""

from __future__ import annotations

from decimal import Decimal

from app import serve_status
from app.models.recommendation import RecommendationRow
from app.repositories.base import BaseRepository

_COLUMNS = """
    mobile, partner, lender, attribute, serve_priority, cohort_id, level_no,
    constituent_index, status, offer_amount, meta, created_at, updated_at
"""


def _affected(command_tag: str) -> int:
    """Rows touched, parsed from asyncpg's command tag (e.g. 'UPDATE 5' → 5)."""
    try:
        return int(command_tag.rsplit(" ", 1)[-1])
    except (ValueError, AttributeError):
        return 0


class RecommendationRepository(BaseRepository):
    async def replace_for_mobile(self, mobile: str, slots: list[dict]) -> int:
        """Atomically replace the user's cascade with a fresh build (§7.7 writer).

        Delete-then-insert inside one transaction: a rebuild may legitimately drop
        slots (eligibility changed), which an upsert alone would leave behind.
        Each slot dict carries: partner, lender, attribute, serve_priority,
        cohort_id, level_no, constituent_index, and optional status/offer_amount/
        meta/experiment_tags. experiment_tags stamps level-grain membership
        ({level_experiment_name: variant_id}) for the measurement readout.
        """
        async with self._conn.transaction():
            await self._execute(
                "DELETE FROM recommendations_summary WHERE mobile = $1",
                mobile,
                purpose="recommendations.replace.delete",
            )
            for s in slots:
                await self._execute(
                    """
                    INSERT INTO recommendations_summary
                        (mobile, partner, lender, attribute, serve_priority, cohort_id,
                         level_no, constituent_index, status, offer_amount, meta,
                         experiment_tags)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                    """,
                    mobile,
                    s["partner"],
                    s.get("lender"),
                    s.get("attribute"),
                    s["serve_priority"],
                    s["cohort_id"],
                    s["level_no"],
                    s["constituent_index"],
                    s.get("status"),
                    s.get("offer_amount"),
                    s.get("meta") or {},
                    s.get("experiment_tags") or {},
                    purpose="recommendations.replace.insert",
                )
        return len(slots)

    async def record_outcome(
        self, *, mobile: str, partner: str, lender: str | None, attribute: str | None,
        status: str, offer_amount: Decimal | None = None, meta: dict | None = None,
    ) -> dict | None:
        """Stamp an approval/disbursal onto the served slot (M4 outcome write-back).

        Targets the exact serve grain (mobile, partner, lender, attribute) — the same
        key as uq_reco_summary_slot, so at most one row matches. offer_amount is only
        overwritten when provided; meta is shallow-merged. Returns the updated row's
        attribution (cohort_id, serve_priority, status), or None if nothing matched
        (the user was never served that slot).
        """
        row = await self._fetchrow(
            """
            UPDATE recommendations_summary
            SET status = $5,
                offer_amount = COALESCE($6, offer_amount),
                meta = CASE WHEN $7::jsonb IS NULL THEN meta ELSE meta || $7::jsonb END,
                updated_at = NOW()
            WHERE mobile = $1 AND partner = $2
              AND COALESCE(lender, '') = COALESCE($3, '')
              AND COALESCE(attribute, '') = COALESCE($4, '')
            RETURNING cohort_id, serve_priority, status
            """,
            mobile, partner, lender, attribute, status, offer_amount, meta,
            purpose="recommendations.record_outcome",
        )
        return dict(row) if row else None

    async def top_slot_for_mobile(self, mobile: str) -> RecommendationRow | None:
        """The single best serveable partner for a mobile (lowest serve_priority).

        Powers GET /current-best-partner — the NbfcPartnerClassifier's single-pick read.
        Uses the same serveable filter as get_by_mobile, so "current best" always agrees
        with the head of the served list (a REJECTED/EXPIRED slot is skipped)."""
        row = await self._fetchrow(
            f"""
            SELECT {_COLUMNS}
            FROM recommendations_summary
            WHERE mobile = $1 AND NOT (status = ANY($2::text[]))
            ORDER BY serve_priority
            LIMIT 1
            """,
            mobile,
            serve_status.HIDDEN_FROM_SERVE,
            purpose="recommendations.top_slot_for_mobile",
        )
        return RecommendationRow(**dict(row)) if row else None

    async def distinct_mobiles_page(
        self, last_mobile: str | None, limit: int
    ) -> list[str]:
        """Cursor-paged distinct mobiles present in recommendations_summary (keyset on
        mobile). ``last_mobile`` is the last mobile from the previous page (None to start)."""
        rows = await self._fetch(
            """
            SELECT DISTINCT mobile FROM recommendations_summary
            WHERE ($1::text IS NULL OR mobile > $1)
            ORDER BY mobile
            LIMIT $2
            """,
            last_mobile,
            limit,
            purpose="recommendations.distinct_mobiles_page",
        )
        return [r["mobile"] for r in rows]

    async def set_user_id_for_mobiles(
        self, mobiles: list[str], user_ids: list[str]
    ) -> int:
        """Stamp user_id into meta for a batch of served rows (user-id backfill).

        Merged into ``meta`` (JSONB) — recommendations_summary has no user_id column.
        Only overwrites the user_id key; other meta is preserved."""
        if not mobiles:
            return 0
        result = await self._execute(
            """
            UPDATE recommendations_summary t
            SET meta = t.meta || jsonb_build_object('user_id', v.user_id),
                updated_at = NOW()
            FROM unnest($1::text[], $2::text[]) AS v(mobile, user_id)
            WHERE t.mobile = v.mobile
            """,
            mobiles,
            user_ids,
            purpose="recommendations.set_user_id_for_mobiles",
        )
        return _affected(result)

    async def expire_stale_batch(self, *, ttl_days: int, limit: int) -> int:
        """Mark up to ``limit`` stale SERVED rows EXPIRED. Constraint-free, idempotent.

        A row is stale when its stored offer-expiry date has passed
        (``meta->>'max_offer_expiry_date' < today``) OR, when ``ttl_days > 0``, when it
        was served longer than ttl_days ago. Returns rows expired this batch; callers
        loop until it returns 0."""
        result = await self._execute(
            r"""
            UPDATE recommendations_summary
            SET status = 'EXPIRED',
                meta = meta || '{"expired_reason": "stale"}'::jsonb,
                updated_at = NOW()
            WHERE id IN (
                SELECT id FROM recommendations_summary
                WHERE status = 'SERVED'
                  AND (
                    -- offer-expiry date passed. CASE guards the ::date cast so a malformed
                    -- meta value can never abort the whole sweep (meta is free-form JSON).
                    CASE
                      WHEN meta->>'max_offer_expiry_date' ~ '^\d{4}-\d{2}-\d{2}$'
                      THEN (meta->>'max_offer_expiry_date')::date < CURRENT_DATE
                      ELSE false
                    END
                    OR (
                      $1::int > 0
                      AND created_at < NOW() - make_interval(days => $1::int)
                    )
                  )
                ORDER BY id
                LIMIT $2
            )
            """,
            ttl_days,
            limit,
            purpose="recommendations.expire_stale_batch",
        )
        return _affected(result)

    async def mark_partner_ineligible(
        self, *, mobile: str, partner: str, reason: str
    ) -> int:
        """Retract a partner's served slot(s) for a mobile — set status=INELIGIBLE and record
        the reason in meta. Takes effect immediately at serve time (INELIGIBLE is hidden),
        independent of the cascade kill switch/rollout. Idempotent: already-hidden rows are
        left as-is. Case-insensitive on partner. Returns rows retracted."""
        result = await self._execute(
            """
            UPDATE recommendations_summary
            SET status = 'INELIGIBLE',
                meta = meta || jsonb_build_object('ineligible_reason', $3::text),
                updated_at = NOW()
            WHERE mobile = $1 AND upper(partner) = upper($2)
              AND NOT (status = ANY($4::text[]))
            """,
            mobile,
            partner,
            reason,
            serve_status.HIDDEN_FROM_SERVE,
            purpose="recommendations.mark_partner_ineligible",
        )
        return _affected(result)

    async def get_by_mobile(self, mobile: str) -> list[RecommendationRow]:
        """Serveable rows for a mobile, in display order. Dead slots (REJECTED / EXPIRED)
        are excluded so the serve path mirrors partner-recommender's ACTIVE-only serving —
        when every bureau row is dead the caller falls back to the no-source set."""
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM recommendations_summary
            WHERE mobile = $1 AND NOT (status = ANY($2::text[]))
            ORDER BY serve_priority
            """,
            mobile,
            serve_status.HIDDEN_FROM_SERVE,
            purpose="recommendations.get_by_mobile",
        )
        return [RecommendationRow(**dict(row)) for row in rows]

    async def upsert(
        self,
        *,
        mobile: str,
        partner: str,
        lender: str | None,
        attribute: str | None,
        serve_priority: int,
        cohort_id: str,
        level_no: int,
        constituent_index: int,
        status: str | None = None,
        offer_amount: Decimal | None = None,
        meta: dict | None = None,
    ) -> RecommendationRow:
        row = await self._fetchrow(
            f"""
            INSERT INTO recommendations_summary
                (mobile, partner, lender, attribute, serve_priority, cohort_id,
                 level_no, constituent_index, status, offer_amount, meta, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, NOW())
            ON CONFLICT (mobile, partner, COALESCE(lender, ''), COALESCE(attribute, ''))
            DO UPDATE SET
                serve_priority = EXCLUDED.serve_priority,
                cohort_id = EXCLUDED.cohort_id,
                level_no = EXCLUDED.level_no,
                constituent_index = EXCLUDED.constituent_index,
                status = EXCLUDED.status,
                offer_amount = EXCLUDED.offer_amount,
                meta = EXCLUDED.meta,
                updated_at = NOW()
            RETURNING {_COLUMNS}
            """,
            mobile,
            partner,
            lender,
            attribute,
            serve_priority,
            cohort_id,
            level_no,
            constituent_index,
            status,
            offer_amount,
            meta or {},
            purpose="recommendations.upsert",
        )
        return RecommendationRow(**dict(row))
