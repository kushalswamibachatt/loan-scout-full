"""Data access for cascade_feature_flags (§6.6) — the kill switch. SQL only."""

from __future__ import annotations

from app.models.feature_flag import FeatureFlag
from app.repositories.base import BaseRepository

_COLUMNS = "flag_key, flag_value, notes, updated_at"


class FeatureFlagRepository(BaseRepository):
    async def get(self, flag_key: str) -> FeatureFlag | None:
        row = await self._fetchrow(
            f"""
            SELECT {_COLUMNS}
            FROM cascade_feature_flags
            WHERE flag_key = $1
            """,
            flag_key,
            purpose="feature_flags.get",
        )
        return FeatureFlag(**dict(row)) if row else None

    async def list_all(self) -> list[FeatureFlag]:
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM cascade_feature_flags
            ORDER BY flag_key
            """,
            purpose="feature_flags.list_all",
        )
        return [FeatureFlag(**dict(row)) for row in rows]
