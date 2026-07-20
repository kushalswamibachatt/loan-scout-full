"""Serve-path business logic — the user-landing read.

Resolution order (mirrors partner-recommender's _resolve_best_partners):
  1. Bureau rows from recommendations_summary (cohort != NO_SOURCE), minus PI-gated partners
     (rejected loan / stuck PREFR). Bureau rows SUPERSEDE any persisted no-source rows for the same
     mobile (self-clearing) — so once a real cascade exists, the no-source placeholders are ignored.
  2. If nothing survives, the no-source served set: MONEYVIEW + injected RAM_FINCORP/CREDITSEA/GROMO
     ordered by the three no_source experiments (KISSHT/PAISABOXX are never served), also gated.
  3. If everything is gated, the PI mapping fallback (recommended_partner_mapping).
A landing user always gets an ordered partner list, never a bare 404.

Gating and the mapping fallback are no-ops when PI_DB is unset or no user_id is supplied.
"""

from __future__ import annotations

import json
import logging

from app import serve_status
from app.clients import redis_cache
from app.config import get_settings
from app.repositories.recommendation_repository import RecommendationRepository
from app.schemas.recommendation import RecommendationSlot, RecommendationsResponse
from app.services import no_source_service, pi_gating

logger = logging.getLogger(__name__)

PI_MAPPING_COHORT = "PI_MAPPING"
_SERVE_CACHE_PREFIX = "recommenderServe"


def _cache_key(mobile: str, user_id: str | None) -> str:
    return f"{_SERVE_CACHE_PREFIX}::{mobile}:{user_id}"


class RecommendationService:
    def __init__(self, repo: RecommendationRepository, pi_pool=None) -> None:
        self._repo = repo
        self._pi_pool = pi_pool

    async def _gate(
        self, slots: list[RecommendationSlot], user_id: str | None
    ) -> list[RecommendationSlot]:
        """Drop PI-gated partners (rejections / stuck PREFR) from a slot list."""
        if not slots:
            return []
        drop = await pi_gating.apply_gating(
            self._pi_pool, user_id, [s.partner for s in slots])
        return [s for s in slots if s.partner not in drop] if drop else slots

    def _mapping_slot(self, partner: str) -> RecommendationSlot:
        return RecommendationSlot(
            partner=partner, serve_priority=1, cohort_id=PI_MAPPING_COHORT,
            level_no=0, constituent_index=1, status=serve_status.SERVED)

    def _no_source_slots(self, mobile: str, user_id: str | None) -> list[RecommendationSlot]:
        """The response-only no-source served set (MONEYVIEW + injected RAM/CS/GROMO, ordered)."""
        return [
            RecommendationSlot(
                partner=s.partner, serve_priority=s.serve_priority,
                cohort_id=no_source_service.NO_SOURCE_COHORT, level_no=0,
                constituent_index=s.serve_priority, status=serve_status.SERVED)
            for s in no_source_service.resolve(mobile, user_id)
        ]

    async def _mapping_fallback(self, user_id: str | None) -> list[RecommendationSlot]:
        mapping = await pi_gating.current_best_partner_mapping(self._pi_pool, user_id)
        return [self._mapping_slot(mapping)] if mapping else []

    async def _resolve_slots(
        self, mobile: str, user_id: str | None
    ) -> list[RecommendationSlot]:
        """The final ordered served list for a mobile, best-effort cached in Redis per
        (mobile, user_id). On a hit the DB read + gating + no-source resolution are skipped."""
        key = _cache_key(mobile, user_id)
        cached = await redis_cache.cache_get(key)
        if cached is not None:
            try:
                return [RecommendationSlot.model_validate(d) for d in json.loads(cached)]
            except Exception as exc:  # noqa: BLE001 — corrupt entry → resolve fresh
                logger.warning("serve cache corrupt — resolving fresh",
                               extra={"mobile": mobile, "error": str(exc)})
        slots = await self._resolve_slots_uncached(mobile, user_id)
        if slots:
            await redis_cache.cache_set(
                key, json.dumps([s.model_dump(mode="json") for s in slots]),
                get_settings().serve_response_cache_ttl_secs)
        return slots

    async def _resolve_slots_uncached(
        self, mobile: str, user_id: str | None
    ) -> list[RecommendationSlot]:
        """Resolve the served list from the DB (bureau → gating → mapping → no-source)."""
        rows = await self._repo.get_by_mobile(mobile)
        all_slots = [RecommendationSlot.model_validate(r) for r in rows]
        # Bureau rows supersede persisted no-source placeholders (self-clearing).
        bureau = [s for s in all_slots if s.cohort_id != no_source_service.NO_SOURCE_COHORT]

        if bureau:
            gated = await self._gate(bureau, user_id)
            if gated:
                return gated
            fallback = await self._mapping_fallback(user_id)
            if fallback:
                return fallback
            # bureau all gated, no mapping → fall through to the no-source served set

        # No-source served set (computed fresh; persisted KISSHT/PAISABOXX are not served).
        ns = self._no_source_slots(mobile, user_id)
        gated_ns = await self._gate(ns, user_id)
        if gated_ns:
            return gated_ns
        fallback = await self._mapping_fallback(user_id)
        if fallback:
            return fallback
        return ns   # ungated last resort — the no-source set is never empty

    async def get_recommendations(
        self, mobile: str, user_id: str | None = None
    ) -> RecommendationsResponse:
        slots = await self._resolve_slots(mobile, user_id)
        return RecommendationsResponse(mobile=mobile, slots=slots)

    async def get_current_best(
        self, mobile: str, user_id: str | None = None
    ) -> RecommendationSlot | None:
        """The single best partner for a mobile (Flow 6.2 — NbfcPartnerClassifier). Returns None
        only when even the no-source fallback is empty (misconfigured no-source cohort)."""
        slots = await self._resolve_slots(mobile, user_id)
        return slots[0] if slots else None
