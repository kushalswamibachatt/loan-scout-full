"""Redis serve-response cache — best-effort caching of the resolved serve list.

The cache functions are monkeypatched (no live Redis / no redis package needed). Covers: hit
skips the DB, miss resolves + writes through, corrupt entry falls back, and the module no-ops
gracefully when no client is connected.
"""

import json
from unittest.mock import AsyncMock

import pytest

from app.clients import redis_cache
from app.schemas.recommendation import RecommendationSlot
from app.services import recommendation_service as rs
from app.services.recommendation_service import RecommendationService


def _row(partner, prio, cohort="COHORT_1"):
    return {
        "mobile": "9990001002", "partner": partner, "lender": None, "attribute": None,
        "serve_priority": prio, "cohort_id": cohort, "level_no": 1, "constituent_index": 0,
        "status": "SERVED", "offer_amount": None, "meta": {},
    }


# ── module-level no-op behavior (no client) ───────────────────────────────────
@pytest.mark.asyncio
async def test_cache_noops_without_client():
    redis_cache._client = None
    assert redis_cache.is_enabled() is False
    assert await redis_cache.cache_get("k") is None
    await redis_cache.cache_set("k", "v", 60)          # must not raise
    assert await redis_cache.ping_redis() == "skipped"


# ── serve cache: hit / miss / corrupt ─────────────────────────────────────────
@pytest.mark.asyncio
async def test_cache_hit_skips_db(monkeypatch):
    # a cached serialized list → return it WITHOUT touching the repo
    slot = RecommendationSlot(partner="MONEYVIEW", serve_priority=1, cohort_id="COHORT_1",
                              level_no=1, constituent_index=0, status="SERVED")
    cached = json.dumps([slot.model_dump(mode="json")])

    async def fake_get(key): return cached
    set_calls = []
    async def fake_set(key, val, ttl): set_calls.append((key, val, ttl))
    monkeypatch.setattr(rs.redis_cache, "cache_get", fake_get)
    monkeypatch.setattr(rs.redis_cache, "cache_set", fake_set)

    repo = AsyncMock()
    resp = await RecommendationService(repo).get_recommendations("9990001002", user_id="1")
    assert [s.partner for s in resp.slots] == ["MONEYVIEW"]
    repo.get_by_mobile.assert_not_awaited()   # served from cache, DB untouched
    assert set_calls == []                     # no write on a hit


@pytest.mark.asyncio
async def test_cache_miss_resolves_and_writes_through(monkeypatch):
    async def fake_get(key): return None
    set_calls = []
    async def fake_set(key, val, ttl): set_calls.append((key, val, ttl))
    monkeypatch.setattr(rs.redis_cache, "cache_get", fake_get)
    monkeypatch.setattr(rs.redis_cache, "cache_set", fake_set)

    repo = AsyncMock()
    repo.get_by_mobile.return_value = [_row("KISSHT", 1)]
    resp = await RecommendationService(repo).get_recommendations("9990001002", user_id="1")

    assert [s.partner for s in resp.slots] == ["KISSHT"]
    repo.get_by_mobile.assert_awaited_once()
    # wrote the resolved list to cache with the configured TTL, round-trips back
    assert len(set_calls) == 1
    key, val, ttl = set_calls[0]
    assert key == "recommenderServe::9990001002:1" and ttl == 600
    assert json.loads(val)[0]["partner"] == "KISSHT"


@pytest.mark.asyncio
async def test_cache_corrupt_entry_falls_back_to_db(monkeypatch):
    async def fake_get(key): return "{ this is not valid json"
    async def fake_set(key, val, ttl): pass
    monkeypatch.setattr(rs.redis_cache, "cache_get", fake_get)
    monkeypatch.setattr(rs.redis_cache, "cache_set", fake_set)

    repo = AsyncMock()
    repo.get_by_mobile.return_value = [_row("MONEYVIEW", 1)]
    resp = await RecommendationService(repo).get_recommendations("9990001002", user_id="1")
    assert [s.partner for s in resp.slots] == ["MONEYVIEW"]   # resolved fresh, no crash
    repo.get_by_mobile.assert_awaited_once()
