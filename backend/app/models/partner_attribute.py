"""Domain record for partner_attributes (§6.4) — one variant of one partner."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class PartnerAttribute:
    partner: str
    attribute: str
    config: dict
    label: str | None
    is_active: int
    created_at: datetime
