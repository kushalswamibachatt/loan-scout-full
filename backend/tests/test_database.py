import pytest
from pydantic import ValidationError
from unittest.mock import AsyncMock, MagicMock

from app.clients.database import PoolStats, get_pool_stats
from app.config import Settings


def test_settings_rejects_min_greater_than_max():
    with pytest.raises(ValidationError, match="DB_POOL_MIN_SIZE"):
        Settings(db_pool_min_size=20, db_pool_max_size=5)


def test_pool_stats_healthy_when_not_saturated():
    stats = PoolStats(
        min_size=2,
        max_size=10,
        size=4,
        idle=2,
        in_use=2,
        utilization_pct=20.0,
        saturated=False,
        saturation_warn_pct=80,
        acquire_total=10,
        acquire_timeout_total=0,
        acquire_error_total=0,
        ping_failure_total=0,
    )
    assert stats.healthy is True


def test_pool_stats_unhealthy_when_saturated():
    stats = PoolStats(
        min_size=2,
        max_size=10,
        size=10,
        idle=0,
        in_use=10,
        utilization_pct=100.0,
        saturated=True,
        saturation_warn_pct=80,
        acquire_total=100,
        acquire_timeout_total=3,
        acquire_error_total=1,
        ping_failure_total=2,
    )
    assert stats.healthy is False
    assert stats.to_dict()["acquire_timeout_total"] == 3


def test_bureau_db_enabled_and_dsn():
    off = Settings(bureau_db_name="")
    assert off.bureau_db_enabled is False
    on = Settings(bureau_db_name="bureau_db", bureau_db_host="h", bureau_db_port=5432,
                  bureau_db_user="u", bureau_db_password="p")
    assert on.bureau_db_enabled is True
    assert on.bureau_db_dsn == "postgresql://u:p@h:5432/bureau_db"


def test_get_bureau_pool_raises_when_not_initialised():
    import app.clients.database as db_module
    original = db_module._bureau_pool
    try:
        db_module._bureau_pool = None
        with pytest.raises(RuntimeError, match="Bureau DB pool not initialised"):
            db_module.get_bureau_pool()
    finally:
        db_module._bureau_pool = original


@pytest.mark.asyncio
async def test_init_bureau_pool_skips_when_name_unset(monkeypatch):
    import app.clients.database as db_module
    monkeypatch.setattr(db_module, "get_settings",
                        lambda: Settings(bureau_db_name=""))
    called = {"create": False}

    async def _boom(*a, **k):
        called["create"] = True
    monkeypatch.setattr(db_module.asyncpg, "create_pool", _boom)

    await db_module.init_bureau_pool()
    assert called["create"] is False        # never tried to connect
    assert db_module._bureau_pool is None


@pytest.mark.asyncio
async def test_ping_bureau_db_skipped_when_no_pool():
    import app.clients.database as db_module
    original = db_module._bureau_pool
    try:
        db_module._bureau_pool = None
        assert await db_module.ping_bureau_db() == "skipped"
    finally:
        db_module._bureau_pool = original


def test_get_pool_stats_reads_asyncpg_pool():
    mock_pool = MagicMock()
    mock_pool.get_min_size.return_value = 2
    mock_pool.get_max_size.return_value = 10
    mock_pool.get_size.return_value = 5
    mock_pool.get_idle_size.return_value = 3

    import app.clients.database as db_module

    original_pool = db_module._pool
    original_acquire_total = db_module._acquire_total
    try:
        db_module._pool = mock_pool
        db_module._acquire_total = 7
        stats = get_pool_stats()
    finally:
        db_module._pool = original_pool
        db_module._acquire_total = original_acquire_total

    assert stats.min_size == 2
    assert stats.max_size == 10
    assert stats.size == 5
    assert stats.idle == 3
    assert stats.in_use == 2
    assert stats.utilization_pct == 20.0
    assert stats.saturated is False
    assert stats.acquire_total == 7
