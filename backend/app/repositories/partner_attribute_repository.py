"""Data access for partner_attributes (§6.4). SQL only — no business rules."""

from __future__ import annotations

from app.models.partner_attribute import PartnerAttribute
from app.repositories.base import BaseRepository

_COLUMNS = "partner, attribute, config, label, is_active, created_at"


class PartnerAttributeRepository(BaseRepository):
    async def list_active(self) -> list[PartnerAttribute]:
        rows = await self._fetch(
            f"""
            SELECT {_COLUMNS}
            FROM partner_attributes
            WHERE is_active = 1
            ORDER BY partner, attribute
            """,
            purpose="partner_attributes.list_active",
        )
        return [PartnerAttribute(**dict(row)) for row in rows]

    async def get(self, partner: str, attribute: str) -> PartnerAttribute | None:
        row = await self._fetchrow(
            f"""
            SELECT {_COLUMNS}
            FROM partner_attributes
            WHERE partner = $1 AND attribute = $2
            """,
            partner,
            attribute,
            purpose="partner_attributes.get",
        )
        return PartnerAttribute(**dict(row)) if row else None
