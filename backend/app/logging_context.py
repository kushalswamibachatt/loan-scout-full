"""Request-scoped logging context — Python equivalent of Spring MDC."""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
correlation_source_var: ContextVar[str | None] = ContextVar("correlation_source", default=None)


def bind_context(
    *,
    request_id: str,
    correlation_source: str,
) -> tuple[Token, Token]:
    """Set correlation fields for the current async context."""
    return (
        request_id_var.set(request_id),
        correlation_source_var.set(correlation_source),
    )


def reset_context(tokens: tuple[Token, Token]) -> None:
    request_id_var.reset(tokens[0])
    correlation_source_var.reset(tokens[1])


def get_request_id() -> str | None:
    return request_id_var.get()


def get_correlation_source() -> str | None:
    return correlation_source_var.get()


def context_as_dict() -> dict[str, Any]:
    ctx: dict[str, Any] = {}
    request_id = get_request_id()
    if request_id:
        ctx["request_id"] = request_id
    source = get_correlation_source()
    if source:
        ctx["correlation_source"] = source
    return ctx
