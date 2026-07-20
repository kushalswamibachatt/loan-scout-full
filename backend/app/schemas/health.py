"""Health check response schemas — consistent probe-friendly wire format."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class CheckStatus(str, Enum):
    OK = "ok"
    ERROR = "error"
    SKIPPED = "skipped"


class DependencyCheck(BaseModel):
    """Result for a single dependency (DB, BQ, Kafka, etc.)."""

    status: CheckStatus
    required: bool
    healthy: bool
    details: dict[str, Any] = Field(default_factory=dict)


class LivenessResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ReadinessResponse(BaseModel):
    status: Literal["ok", "degraded"]
    ready: bool
    service: str
    environment: str
    checks: dict[str, DependencyCheck]
