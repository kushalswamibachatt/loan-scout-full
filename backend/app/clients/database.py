"""
asyncpg connection pool — production lifecycle, observability, and acquire tracking.

Structured log fields use a consistent ``event`` key so log platforms can alert on:
  - db_pool.initialized
  - db_pool.acquire_timeout
  - db_pool.acquire_error
  - db_pool.saturated
  - db_pool.stats (periodic)
  - db_pool.ping_failed
  - db_pool.closed
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from typing import Any, AsyncIterator

import asyncpg

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Per-connection setup: pin the search_path and install the JSON/JSONB codec.

    search_path: all cascade tables live in the configured schema (DB_SCHEMA,
    default 'public'). Setting a dedicated schema (e.g. 'cascade') lets the service
    share a database with another service without table-name collisions — the code
    keeps using unqualified table names, which resolve to this schema.

    BUREAU_SCHEMA is appended AFTER db_schema so the bureau pipelines' unqualified
    reads of shared SOURCE tables (e.g. ``raw_report`` for soft_pull) resolve even
    when the cascade lives in its own schema. First-match-wins means cascade tables
    still resolve to db_schema; ``raw_report`` (only in the bureau schema) resolves
    there. Writes/DDL land in db_schema (the first entry).

    JSONB codec: split_config, advance_condition, gate_spec, experiment_tags, etc.
    are JSONB. Without the codec asyncpg returns raw strings; with it, repositories
    read and write plain Python dicts.
    """
    settings = get_settings()
    # De-dupe while preserving order: db_schema first (cascade tables + writes),
    # then bureau_schema (shared source tables like raw_report).
    schemas: list[str] = []
    for s in (settings.db_schema, settings.bureau_schema):
        s = s.strip()
        if s and s not in schemas:
            schemas.append(s)
    search_path = ", ".join(schemas)
    # set_config is the parameter-safe way to set a GUC (SET can't be parameterised).
    await conn.execute("SELECT set_config('search_path', $1, false)", search_path)

    for type_name in ("json", "jsonb"):
        await conn.set_type_codec(
            type_name,
            encoder=json.dumps,
            decoder=json.loads,
            schema="pg_catalog",
        )

_pool: asyncpg.Pool | None = None
_monitor_task: asyncio.Task | None = None
_was_saturated: bool = False

_acquire_total: int = 0
_acquire_timeout_total: int = 0
_acquire_error_total: int = 0
_ping_failure_total: int = 0


@dataclass(frozen=True)
class PoolStats:
    """Snapshot of pool state — exposed via health endpoints and structured logs."""

    min_size: int
    max_size: int
    size: int
    idle: int
    in_use: int
    utilization_pct: float
    saturated: bool
    saturation_warn_pct: int
    acquire_total: int
    acquire_timeout_total: int
    acquire_error_total: int
    ping_failure_total: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def healthy(self) -> bool:
        return not self.saturated


def _pool_log_extra(**fields: Any) -> dict[str, Any]:
    return {"event": fields.pop("event"), **fields}


def _read_pool_stats(pool: asyncpg.Pool, settings: Settings) -> PoolStats:
    size = pool.get_size()
    idle = pool.get_idle_size()
    in_use = max(size - idle, 0)
    max_size = pool.get_max_size()
    utilization_pct = round((in_use / max_size) * 100, 1) if max_size else 0.0

    return PoolStats(
        min_size=pool.get_min_size(),
        max_size=max_size,
        size=size,
        idle=idle,
        in_use=in_use,
        utilization_pct=utilization_pct,
        saturated=in_use >= max_size,
        saturation_warn_pct=settings.db_pool_saturation_warn_pct,
        acquire_total=_acquire_total,
        acquire_timeout_total=_acquire_timeout_total,
        acquire_error_total=_acquire_error_total,
        ping_failure_total=_ping_failure_total,
    )


def get_pool_stats() -> PoolStats:
    pool = get_pool()
    return _read_pool_stats(pool, get_settings())


async def init_pool() -> None:
    global _pool, _was_saturated
    global _acquire_total, _acquire_timeout_total, _acquire_error_total, _ping_failure_total

    settings = get_settings()
    _pool = await asyncpg.create_pool(
        settings.db_dsn,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        command_timeout=settings.db_command_timeout_secs,
        timeout=settings.db_pool_acquire_timeout_secs,
        init=_init_connection,
    )

    _acquire_total = 0
    _acquire_timeout_total = 0
    _acquire_error_total = 0
    _ping_failure_total = 0
    _was_saturated = False

    stats = _read_pool_stats(_pool, settings)
    logger.info(
        "Database pool initialised",
        extra=_pool_log_extra(
            event="db_pool.initialized",
            host=settings.db_host,
            db=settings.db_name,
            **stats.to_dict(),
        ),
    )

    await start_pool_monitor()


async def close_pool() -> None:
    global _pool, _was_saturated

    await stop_pool_monitor()

    if _pool is not None:
        settings = get_settings()
        stats = _read_pool_stats(_pool, settings)
        await _pool.close()
        _pool = None
        _was_saturated = False
        logger.info(
            "Database pool closed",
            extra=_pool_log_extra(event="db_pool.closed", **stats.to_dict()),
        )


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool not initialised — call init_pool() in lifespan")
    return _pool


# --- Bureau DB (second pool) -------------------------------------------------------------
# soft_pull's raw_report lives in a different database than the cascade read model, and
# Postgres can't cross databases on one connection. This SECOND pool reads raw_report from
# the bureau DB. Optional and non-fatal at startup: if it can't init, the serve path and every
# other job keep working — only soft_pull fails, with a clear error, at call time.

_bureau_pool: asyncpg.Pool | None = None


async def _init_bureau_connection(conn: asyncpg.Connection) -> None:
    """Per-connection setup for the bureau pool: pin the bureau schema (if configured) so the
    unqualified ``raw_report`` reads resolve, and install the JSON/JSONB codec for consistency."""
    settings = get_settings()
    if settings.bureau_db_schema.strip():
        await conn.execute(
            "SELECT set_config('search_path', $1, false)", settings.bureau_db_schema.strip()
        )
    for type_name in ("json", "jsonb"):
        await conn.set_type_codec(
            type_name, encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
        )


async def init_bureau_pool() -> None:
    """Create the bureau pool. Skipped when BUREAU_DB_NAME is unset. Non-fatal: a failure logs
    and leaves the pool None (soft_pull then raises a clear error; nothing else is affected)."""
    global _bureau_pool
    settings = get_settings()
    if not settings.bureau_db_enabled:
        logger.info(
            "Bureau DB pool skipped (BUREAU_DB_NAME unset) — soft_pull unavailable until set",
            extra=_pool_log_extra(event="bureau_pool.skipped"),
        )
        return
    try:
        _bureau_pool = await asyncpg.create_pool(
            settings.bureau_db_dsn,
            min_size=settings.bureau_db_pool_min_size,
            max_size=settings.bureau_db_pool_max_size,
            command_timeout=(settings.bureau_db_command_timeout_secs or None),
            timeout=settings.db_pool_acquire_timeout_secs,
            init=_init_bureau_connection,
        )
        logger.info(
            "Bureau database pool initialised",
            extra=_pool_log_extra(
                event="bureau_pool.initialized",
                host=settings.bureau_db_host,
                db=settings.bureau_db_name,
                schema=settings.bureau_db_schema or "(default)",
                pool_min=settings.bureau_db_pool_min_size,
                pool_max=settings.bureau_db_pool_max_size,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — non-fatal; serve path must still start
        _bureau_pool = None
        logger.error(
            "Bureau DB pool init failed — soft_pull will error until this is fixed; "
            "serve path and other jobs are unaffected",
            extra=_pool_log_extra(
                event="bureau_pool.init_failed",
                host=settings.bureau_db_host,
                db=settings.bureau_db_name,
                error=str(exc),
            ),
        )


async def close_bureau_pool() -> None:
    global _bureau_pool
    if _bureau_pool is not None:
        await _bureau_pool.close()
        _bureau_pool = None
        logger.info("Bureau database pool closed", extra=_pool_log_extra(event="bureau_pool.closed"))


def get_bureau_pool() -> asyncpg.Pool:
    if _bureau_pool is None:
        raise RuntimeError(
            "Bureau DB pool not initialised — set BUREAU_DB_NAME and BUREAU_DB_* credentials so "
            "soft_pull can read raw_report from the bureau database (see app/config.py)."
        )
    return _bureau_pool


async def ping_bureau_db() -> str:
    """Return 'ok', 'error', or 'skipped' (no bureau pool — BUREAU_DB_NAME unset)."""
    if _bureau_pool is None:
        return "skipped"
    try:
        async with _bureau_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return "ok"
    except Exception:
        return "error"


# ── User DB pool (read-only) — authoritative user_id → mobile lookup for soft_pull ──────────
# raw_report is keyed by user_id, but eligibility_input / the serve path must be keyed by MOBILE.
# This read-only pool reads the users(user_id, mobile) table from the user-service DB slave to
# resolve mobile. Optional and non-fatal: if it can't init, soft_pull falls back to XML-parsed
# mobile automatically (get_user_pool returns None). Mirrors partner-recommender's user pool.

_user_pool: asyncpg.Pool | None = None


async def init_user_pool() -> None:
    """Create the read-only user pool. Skipped when USER_DB_NAME is unset. Non-fatal: a failure
    logs and leaves the pool None (soft_pull falls back to XML-parsed mobile)."""
    global _user_pool
    settings = get_settings()
    if not settings.user_db_enabled:
        logger.info(
            "User DB pool skipped (USER_DB_NAME unset) — soft_pull falls back to XML-parsed mobile",
            extra=_pool_log_extra(event="user_pool.skipped"),
        )
        return
    try:
        _user_pool = await asyncpg.create_pool(
            settings.user_db_dsn,
            min_size=settings.user_db_pool_min_size,
            max_size=settings.user_db_pool_max_size,
            command_timeout=(settings.user_db_command_timeout_secs or None),
            timeout=settings.db_pool_acquire_timeout_secs,
            server_settings={"default_transaction_read_only": "on"},
        )
        logger.info(
            "User database pool initialised (read-only)",
            extra=_pool_log_extra(
                event="user_pool.initialized",
                host=settings.user_db_host,
                db=settings.user_db_name,
                pool_min=settings.user_db_pool_min_size,
                pool_max=settings.user_db_pool_max_size,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — non-fatal; soft_pull falls back to XML mobile
        _user_pool = None
        logger.error(
            "User DB pool init failed — soft_pull will fall back to XML-parsed mobile; "
            "serve path and other jobs are unaffected",
            extra=_pool_log_extra(
                event="user_pool.init_failed",
                host=settings.user_db_host,
                db=settings.user_db_name,
                error=str(exc),
            ),
        )


async def close_user_pool() -> None:
    global _user_pool
    if _user_pool is not None:
        await _user_pool.close()
        _user_pool = None
        logger.info("User database pool closed", extra=_pool_log_extra(event="user_pool.closed"))


def get_user_pool() -> asyncpg.Pool | None:
    """The read-only user pool, or None when USER_DB_NAME is unset / init failed. Callers must
    treat None as 'fall back to XML-parsed mobile' — it is not an error."""
    return _user_pool


async def user_db_healthcheck() -> dict:
    """Dedicated /health/user-db check (NOT on the readiness path). Reads the users table so a
    misconfigured grant is caught, mirroring partner-recommender. Never raises."""
    if _user_pool is None:
        return {"status": "not_configured", "detail": "USER_DB_NAME not set — pool not initialised"}
    try:
        async with _user_pool.acquire() as conn:
            await conn.fetchval("SELECT user_id FROM users LIMIT 1")
        return {"status": "ok"}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": str(exc)}


# ── PI DB pool (read-only) — partner-integrations serve-time gating ─────────────────────────
# Reads loan_details / loan_onboarding_details / recommended_partner_mapping for rejection gating,
# PREFR stuck-application suppression, and the mapping fallback. Optional and non-fatal: if it
# can't init, gating/fallback become no-ops (get_pi_pool returns None). Mirrors partner-recommender.

_pi_pool: asyncpg.Pool | None = None


async def init_pi_pool() -> None:
    """Create the read-only PI pool. Skipped when PI_DB_NAME is unset. Non-fatal: a failure logs
    and leaves the pool None (serve-time gating/fallback are simply skipped)."""
    global _pi_pool
    settings = get_settings()
    if not settings.pi_db_enabled:
        logger.info(
            "PI DB pool skipped (PI_DB_NAME unset) — rejection gating / mapping fallback disabled",
            extra=_pool_log_extra(event="pi_pool.skipped"),
        )
        return
    try:
        _pi_pool = await asyncpg.create_pool(
            settings.pi_db_dsn,
            min_size=settings.pi_db_pool_min_size,
            max_size=settings.pi_db_pool_max_size,
            command_timeout=(settings.pi_db_command_timeout_secs or None),
            timeout=settings.db_pool_acquire_timeout_secs,
            server_settings={"default_transaction_read_only": "on"},
        )
        logger.info(
            "PI database pool initialised (read-only)",
            extra=_pool_log_extra(
                event="pi_pool.initialized",
                host=settings.pi_db_host,
                db=settings.pi_db_name,
                pool_min=settings.pi_db_pool_min_size,
                pool_max=settings.pi_db_pool_max_size,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — non-fatal; serve path must still start
        _pi_pool = None
        logger.error(
            "PI DB pool init failed — rejection gating / mapping fallback disabled; "
            "serve path and other jobs are unaffected",
            extra=_pool_log_extra(
                event="pi_pool.init_failed",
                host=settings.pi_db_host,
                db=settings.pi_db_name,
                error=str(exc),
            ),
        )


async def close_pi_pool() -> None:
    global _pi_pool
    if _pi_pool is not None:
        await _pi_pool.close()
        _pi_pool = None
        logger.info("PI database pool closed", extra=_pool_log_extra(event="pi_pool.closed"))


def get_pi_pool() -> asyncpg.Pool | None:
    """The read-only PI pool, or None when PI_DB_NAME is unset / init failed. Callers must treat
    None as 'skip gating/fallback' — it is not an error."""
    return _pi_pool


async def pi_db_healthcheck() -> dict:
    """Dedicated /health/pi-db check (NOT on the readiness path). Never raises."""
    if _pi_pool is None:
        return {"status": "not_configured", "detail": "PI_DB_NAME not set — pool not initialised"}
    try:
        async with _pi_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "ok"}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": str(exc)}


def _maybe_log_saturation(stats: PoolStats) -> None:
    global _was_saturated

    warn_threshold = stats.max_size * stats.saturation_warn_pct / 100
    high_utilization = stats.in_use >= warn_threshold

    if stats.saturated and not _was_saturated:
        logger.warning(
            "Database pool saturated — all connections in use",
            extra=_pool_log_extra(event="db_pool.saturated", **stats.to_dict()),
        )
    elif high_utilization and not stats.saturated:
        logger.warning(
            "Database pool high utilization",
            extra=_pool_log_extra(event="db_pool.high_utilization", **stats.to_dict()),
        )

    _was_saturated = stats.saturated


@asynccontextmanager
async def acquire_connection(*, purpose: str = "unknown") -> AsyncIterator[asyncpg.Connection]:
    """
    Acquire a connection with timeout tracking, slow-acquire warnings, and saturation logs.

    All HTTP and worker DB access should go through this helper (or Depends that uses it).
    """
    global _acquire_total, _acquire_timeout_total, _acquire_error_total

    pool = get_pool()
    settings = get_settings()
    stats_before = _read_pool_stats(pool, settings)
    started = time.monotonic()

    try:
        async with pool.acquire(timeout=settings.db_pool_acquire_timeout_secs) as conn:
            wait_ms = round((time.monotonic() - started) * 1000, 1)
            _acquire_total += 1

            if wait_ms >= settings.db_pool_slow_acquire_ms:
                logger.warning(
                    "Slow database connection acquire",
                    extra=_pool_log_extra(
                        event="db_pool.slow_acquire",
                        purpose=purpose,
                        wait_ms=wait_ms,
                        **_read_pool_stats(pool, settings).to_dict(),
                    ),
                )

            _maybe_log_saturation(_read_pool_stats(pool, settings))
            yield conn
    except asyncio.TimeoutError:
        _acquire_timeout_total += 1
        logger.error(
            "Database pool acquire timeout",
            extra=_pool_log_extra(
                event="db_pool.acquire_timeout",
                purpose=purpose,
                acquire_timeout_secs=settings.db_pool_acquire_timeout_secs,
                **stats_before.to_dict(),
            ),
        )
        raise
    except Exception:
        _acquire_error_total += 1
        logger.exception(
            "Database pool acquire error",
            extra=_pool_log_extra(
                event="db_pool.acquire_error",
                purpose=purpose,
                **stats_before.to_dict(),
            ),
        )
        raise


async def ping() -> bool:
    """Return True if a connection can be acquired and SELECT 1 succeeds."""
    global _ping_failure_total

    try:
        async with acquire_connection(purpose="health_ping") as conn:
            await conn.fetchval("SELECT 1")
        return True
    except Exception:
        _ping_failure_total += 1
        stats = get_pool_stats() if _pool is not None else None
        logger.exception(
            "Database ping failed",
            extra=_pool_log_extra(
                event="db_pool.ping_failed",
                **(stats.to_dict() if stats else {}),
            ),
        )
        return False


async def check_readiness() -> dict[str, Any]:
    """Detailed DB readiness for probes and alerting dashboards."""
    settings = get_settings()

    if _pool is None:
        return {
            "status": "error",
            "healthy": False,
            "error": "pool_not_initialised",
            "host": settings.db_host,
            "db": settings.db_name,
        }

    stats = get_pool_stats()
    try:
        async with acquire_connection(purpose="readiness_check") as conn:
            await conn.fetchval("SELECT 1")
        return {
            "status": "ok",
            "healthy": True,
            "host": settings.db_host,
            "db": settings.db_name,
            "pool": stats.to_dict(),
        }
    except Exception as exc:
        return {
            "status": "error",
            "healthy": False,
            "error": type(exc).__name__,
            "host": settings.db_host,
            "db": settings.db_name,
            "pool": stats.to_dict(),
        }


async def _pool_monitor_loop(interval_secs: int) -> None:
    while True:
        await asyncio.sleep(interval_secs)
        if _pool is None:
            continue
        stats = get_pool_stats()
        logger.info(
            "Database pool stats",
            extra=_pool_log_extra(event="db_pool.stats", **stats.to_dict()),
        )
        _maybe_log_saturation(stats)


async def start_pool_monitor() -> None:
    global _monitor_task

    interval = get_settings().db_pool_stats_log_interval_secs
    if interval <= 0:
        logger.info(
            "Database pool monitor disabled",
            extra=_pool_log_extra(event="db_pool.monitor_disabled"),
        )
        return

    if _monitor_task is not None and not _monitor_task.done():
        return

    _monitor_task = asyncio.create_task(_pool_monitor_loop(interval))
    logger.info(
        "Database pool monitor started",
        extra=_pool_log_extra(
            event="db_pool.monitor_started",
            interval_secs=interval,
        ),
    )


async def stop_pool_monitor() -> None:
    global _monitor_task

    if _monitor_task is None:
        return

    _monitor_task.cancel()
    try:
        await _monitor_task
    except asyncio.CancelledError:
        pass
    _monitor_task = None
