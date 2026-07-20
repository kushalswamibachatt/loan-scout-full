"""Consistent API error response schema — all HTTP errors use this shape."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str
    message: str
    status: int
    details: Optional[Any] = Field(default=None, description="Optional structured detail (e.g. validation fields)")


class ErrorResponse(BaseModel):
    error: ErrorDetail
    request_id: Optional[str] = None
