"""Redis client — best-effort serve-response cache (ported from partner-recommender).

Caches the resolved serve list per (mobile, user_id). Every operation degrades gracefully: if
Redis is unconfigured / unreachable, init logs and disables the cache, and get/set become no-ops.
This module never raises into the hot GET path.

The ``redis`` package is imported lazily inside ``init_redis_client`` so the app (and the test
suite) load fine without it installed — the dependency is only needed when REDIS_HOST is set.
"""

from __future__ import annotations

import logging

from app.config import get_settings

logger = logging.getLogger(__name__)

_client = None   # redis.asyncio.Redis | None


async def init_redis_client() -> None:
    """Connect the module-level Redis client. No-op if REDIS_HOST is unset; never raises."""
    global _client
    settings = get_settings()
    if not settings.redis_host.strip():
        logger.info("Redis serve cache disabled (REDIS_HOST unset)")
        return
    try:
        import redis.asyncio as aioredis  # lazy — only needed when Redis is configured
        _client = aioredis.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            ssl=settings.redis_ssl_enabled,
            socket_connect_timeout=settings.redis_connect_timeout_secs,
            socket_timeout=settings.redis_socket_timeout_secs,
            decode_responses=True,
            health_check_interval=30,
        )
        await _client.ping()
        logger.info("Redis serve cache initialised",
                    extra={"host": settings.redis_host, "port": settings.redis_port,
                           "ssl": settings.redis_ssl_enabled})
    except Exception as exc:  # noqa: BLE001 — non-fatal; serving continues without the cache
        logger.warning("Redis init failed — serve cache disabled (serving continues normally)",
                       extra={"host": settings.redis_host, "error": str(exc)})
        _client = None


async def close_redis_client() -> None:
    global _client
    if _client is not None:
        try:
            await _client.aclose()
        except Exception:  # noqa: BLE001
            pass
        _client = None


def is_enabled() -> bool:
    """True when the cache should be consulted: client connected AND the opt-out flag is on."""
    return _client is not None and get_settings().serve_response_cache_enabled


async def cache_get(key: str) -> "str | None":
    """Cached value, or None on miss / disabled / error. Never raises."""
    if not is_enabled():
        return None
    try:
        return await _client.get(key)
    except Exception as exc:  # noqa: BLE001
        logger.debug("redis get failed", extra={"key": key, "error": str(exc)})
        return None


async def cache_set(key: str, value: str, ttl_secs: int) -> None:
    """Best-effort SET with TTL. Never raises."""
    if not is_enabled():
        return
    try:
        await _client.set(key, value, ex=ttl_secs)
    except Exception as exc:  # noqa: BLE001
        logger.debug("redis set failed", extra={"key": key, "error": str(exc)})


async def ping_redis() -> str:
    """Return 'ok', 'error', or 'skipped' (no client — REDIS_HOST unset / init failed)."""
    if _client is None:
        return "skipped"
    try:
        return "ok" if await _client.ping() else "error"
    except Exception:  # noqa: BLE001
        return "error"


async def healthcheck() -> dict:
    """Dedicated /health/redis snapshot (NOT on the readiness path). Never raises."""
    settings = get_settings()
    if not settings.redis_host.strip():
        return {"status": "not_configured", "detail": "REDIS_HOST not set"}
    if _client is None:
        return {"status": "not_connected", "detail": "init failed — serve cache off"}
    try:
        pong = await _client.ping()
        return {"status": "ok" if pong else "error", "host": settings.redis_host,
                "port": settings.redis_port, "ssl": settings.redis_ssl_enabled,
                "serve_cache_enabled": settings.serve_response_cache_enabled}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": str(exc), "host": settings.redis_host}
