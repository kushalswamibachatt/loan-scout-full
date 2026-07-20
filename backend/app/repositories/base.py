"""Shared repository helpers — timed SQL execution with slow-query logging."""

from __future__ import annotations

import logging
import re
import time
from typing import Any, List, Optional

import asyncpg

from app.config import get_settings

logger = logging.getLogger(__name__)


def _sql_preview(query: str, max_len: int = 200) -> str:
    compact = re.sub(r"\s+", " ", query.strip())
    if len(compact) <= max_len:
        return compact
    return f"{compact[: max_len - 3]}..."


class BaseRepository:
    def __init__(self, conn: asyncpg.Connection) -> None:
        self._conn = conn

    async def _fetch(self, query: str, *args: Any, purpose: str = "fetch") -> List[asyncpg.Record]:
        return await self._run_query(query, purpose, "fetch", *args)

    async def _fetchrow(
        self,
        query: str,
        *args: Any,
        purpose: str = "fetchrow",
    ) -> Optional[asyncpg.Record]:
        return await self._run_query(query, purpose, "fetchrow", *args)

    async def _execute(self, query: str, *args: Any, purpose: str = "execute") -> str:
        return await self._run_query(query, purpose, "execute", *args)

    async def _update_row(
        self,
        table: str,
        *,
        pk: dict[str, Any],
        fields: dict[str, Any],
        purpose: str = "update",
    ) -> None:
        """Partial UPDATE by primary key. Column names are code-controlled (never
        user input); values are always bound as parameters. No-op if fields is empty."""
        if not fields:
            return
        set_cols = list(fields.keys())
        pk_cols = list(pk.keys())
        set_clause = ", ".join(f"{c} = ${i + 1}" for i, c in enumerate(set_cols))
        where_clause = " AND ".join(
            f"{c} = ${len(set_cols) + i + 1}" for i, c in enumerate(pk_cols)
        )
        sql = (
            f"UPDATE {table} SET {set_clause}, updated_at = NOW() WHERE {where_clause}"
        )
        await self._execute(sql, *fields.values(), *pk.values(), purpose=purpose)

    async def _run_query(
        self,
        query: str,
        purpose: str,
        method: str,
        *args: Any,
    ) -> Any:
        settings = get_settings()
        started = time.monotonic()
        try:
            conn_method = getattr(self._conn, method)
            return await conn_method(query, *args)
        finally:
            duration_ms = round((time.monotonic() - started) * 1000, 1)
            if duration_ms >= settings.log_slow_query_ms:
                logger.warning(
                    "Slow database query",
                    extra={
                        "event": "db.query.slow",
                        "purpose": purpose,
                        "duration_ms": duration_ms,
                        "sql_preview": _sql_preview(query),
                        "method": method,
                    },
                )
