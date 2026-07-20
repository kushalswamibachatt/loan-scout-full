"""Domain record for priority_rules (CONTROL parity) — one legacy ordering rule."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class PriorityRule:
    id: int
    name: str
    eval_order: int
    condition: dict
    ordering: list
    valid_from: date | None
    valid_until: date | None
    is_active: int
    misc_info: dict
    created_at: datetime
    updated_at: datetime
