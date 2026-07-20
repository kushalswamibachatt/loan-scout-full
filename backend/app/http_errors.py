"""Build consistent error payloads and register global exception handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import get_settings
from app.exceptions import AppError
from app.logging_context import get_request_id
from app.schemas.errors import ErrorDetail, ErrorResponse

logger = logging.getLogger(__name__)


def _resolve_request_id(request: Request) -> str | None:
    return get_request_id() or request.headers.get(get_settings().request_id_header)


def build_error_response(
    *,
    code: str,
    message: str,
    status: int,
    request_id: str | None,
    details: Any = None,
) -> dict[str, Any]:
    payload = ErrorResponse(
        error=ErrorDetail(code=code, message=message, status=status, details=details),
        request_id=request_id,
    )
    return payload.model_dump(exclude_none=True)


def error_json_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request: Request | None = None,
    request_id: str | None = None,
    details: Any = None,
) -> JSONResponse:
    resolved_request_id = request_id or (_resolve_request_id(request) if request else None)
    content = build_error_response(
        code=code,
        message=message,
        status=status_code,
        request_id=resolved_request_id,
        details=details,
    )
    response = JSONResponse(status_code=status_code, content=content)
    if resolved_request_id:
        response.headers[get_settings().request_id_header] = resolved_request_id
    return response


def _http_status_to_code(status_code: int) -> str:
    mapping = {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        409: "CONFLICT",
        422: "VALIDATION_ERROR",
        429: "TOO_MANY_REQUESTS",
        500: "INTERNAL_ERROR",
        503: "SERVICE_UNAVAILABLE",
        504: "REQUEST_TIMEOUT",
    }
    return mapping.get(status_code, "HTTP_ERROR")


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        log_extra = {
            "event": "http.error.application",
            "error_code": exc.code,
            "status_code": exc.status_code,
        }
        if exc.status_code >= 500 and exc.code == "INTERNAL_ERROR":
            logger.exception("Application error", extra=log_extra)
        else:
            logger.info("Application error", extra={**log_extra, "error_message": exc.message})
        return error_json_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request=request,
            details=exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]} for err in exc.errors()]
        logger.info(
            "Request validation failed",
            extra={"event": "http.error.validation", "field_count": len(details)},
        )
        return error_json_response(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Request validation failed",
            request=request,
            details=details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict):
            message = str(detail.get("message", detail))
            details = detail
        elif isinstance(detail, list):
            message = "Request failed"
            details = detail
        else:
            message = str(detail)
            details = None

        return error_json_response(
            status_code=exc.status_code,
            code=_http_status_to_code(exc.status_code),
            message=message,
            request=request,
            details=details,
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            "Unhandled exception",
            extra={"event": "http.error.unhandled", "error_type": type(exc).__name__},
        )
        return error_json_response(
            status_code=500,
            code="INTERNAL_ERROR",
            message="Internal server error",
            request=request,
        )
