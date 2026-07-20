"""Domain record for cascade_feature_flags (§6.6) — global toggle / kill switch."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class FeatureFlag:
    flag_key: str
    flag_value: str
    notes: str | None
    updated_at: datetime
