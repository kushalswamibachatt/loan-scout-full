"""Redact secrets before they reach log output."""

from __future__ import annotations

import re
from typing import Any

_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "x-api-key",
        "api_key",
        "api-key",
        "password",
        "secret",
        "token",
        "cookie",
        "set-cookie",
        "gcp_credentials_json",
        "db_password",
    }
)

_REDACTED = "***"


def _is_sensitive_key(key: str) -> bool:
    normalized = key.lower().replace("_", "-")
    return normalized in _SENSITIVE_KEYS or any(
        marker in normalized for marker in ("password", "secret", "token", "api-key")
    )


def sanitize_value(value: Any) -> Any:
    if isinstance(value, dict):
        return sanitize_mapping(value)
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_value(item) for item in value)
    return value


def sanitize_mapping(mapping: dict[str, Any]) -> dict[str, Any]:
    sanitized: dict[str, Any] = {}
    for key, value in mapping.items():
        if _is_sensitive_key(str(key)):
            sanitized[key] = _REDACTED
        else:
            sanitized[key] = sanitize_value(value)
    return sanitized


def sanitize_headers(headers: dict[str, str]) -> dict[str, str]:
    return {key: _REDACTED if _is_sensitive_key(key) else value for key, value in headers.items()}


def sanitize_text(text: str) -> str:
    """Best-effort redaction for free-form log messages."""
    patterns = (
        r"(?i)(authorization\s*[:=]\s*)(Bearer\s+\S+|\S+)",
        r"(?i)(x-api-key\s*[:=]\s*)([^\s,]+)",
        r"(?i)(password\s*[:=]\s*)([^\s,]+)",
        r"(?i)(api_key\s*[:=]\s*)([^\s,]+)",
    )
    redacted = text
    for pattern in patterns:
        redacted = re.sub(pattern, r"\1***", redacted)
    return redacted
