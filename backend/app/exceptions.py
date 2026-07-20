"""Application errors — raised from services; mapped to HTTP by exception handlers."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base application error with stable API error code and HTTP status."""

    code: str = "INTERNAL_ERROR"
    status_code: int = 500

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details = details


class NotFoundError(AppError):
    code = "NOT_FOUND"
    status_code = 404

    def __init__(self, message: str = "Resource not found", *, details: Any = None) -> None:
        super().__init__(message, details=details)


class UnauthorizedError(AppError):
    code = "UNAUTHORIZED"
    status_code = 401

    def __init__(self, message: str = "Unauthorized", *, details: Any = None) -> None:
        super().__init__(message, details=details)


class ConflictError(AppError):
    code = "CONFLICT"
    status_code = 409

    def __init__(self, message: str = "Conflict", *, details: Any = None) -> None:
        super().__init__(message, details=details)


class ConfigValidationError(AppError):
    """A config write was rejected because it would make the config invalid.

    Carries the ERROR-level issues so the caller (a manager's frontend) can show
    exactly what to fix. Raised inside the write transaction -> triggers rollback.
    """

    code = "CONFIG_INVALID"
    status_code = 409

    def __init__(self, issues: Any) -> None:
        details = [{"severity": i.severity, "message": i.message} for i in issues]
        super().__init__(
            "Config change rejected — it would make the live config invalid",
            details=details,
        )


class ServiceUnavailableError(AppError):
    code = "SERVICE_UNAVAILABLE"
    status_code = 503

    def __init__(self, message: str = "Service unavailable", *, details: Any = None) -> None:
        super().__init__(message, details=details)


class RequestTimeoutError(AppError):
    code = "REQUEST_TIMEOUT"
    status_code = 504

    def __init__(self, message: str = "Request timed out", *, details: Any = None) -> None:
        super().__init__(message, details=details)
