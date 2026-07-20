"""Data access for propensity_config (§6.6) — active formula + thresholds/bands. SQL only."""

from __future__ import annotations

from app.models.propensity import PropensityConfig
from app.repositories.base import BaseRepository

_COLUMNS = "config_id, formula, thresholds, bands, is_active, created_at, updated_at"


class PropensityConfigRepository(BaseRepository):
    async def get_active(self) -> PropensityConfig | None:
        """The most-recently-updated active config row (None when unconfigured)."""
        row = await self._fetchrow(
            f"""
            SELECT {_COLUMNS}
            FROM propensity_config
            WHERE is_active = 1
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            purpose="propensity_config.get_active",
        )
        return PropensityConfig(**dict(row)) if row else None
