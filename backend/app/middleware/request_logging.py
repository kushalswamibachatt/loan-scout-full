"""HTTP middleware — correlation id, access logs, slow requests, probe suppression."""

from __future__ import annotations

import logging
import time
import uuid

from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.config import Settings, get_settings
from app.exceptions import AppError
from app.logging_context import bind_context, reset_context
from app.logging_sanitize import sanitize_headers

logger = logging.getLogger(__name__)


def _should_skip_request_logging(path: str, excluded_paths: frozenset[str]) -> bool:
    return path in excluded_paths


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        settings = get_settings()
        excluded_paths = settings.log_http_exclude_paths_set
        skip_logging = _should_skip_request_logging(request.url.path, excluded_paths)

        incoming_request_id = request.headers.get(settings.request_id_header)
        request_id = incoming_request_id or str(uuid.uuid4())
        tokens = bind_context(request_id=request_id, correlation_source="http")

        started = time.monotonic()
        status_code = 500
        response: Response | None = None

        try:
            if not skip_logging:
                logger.info(
                    "HTTP request started",
                    extra={
                        "event": "http.request.started",
                        "method": request.method,
                        "path": request.url.path,
                        "query": request.url.query or None,
                        "client_ip": request.client.host if request.client else None,
                        "headers": sanitize_headers(dict(request.headers)),
                    },
                )

            response = await call_next(request)
            status_code = response.status_code
            response.headers[settings.request_id_header] = request_id
            return response
        except (StarletteHTTPException, RequestValidationError, AppError):
            raise
        except Exception:
            duration_ms = round((time.monotonic() - started) * 1000, 1)
            logger.exception(
                "Unhandled HTTP exception",
                extra={
                    "event": "http.request.unhandled_exception",
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": duration_ms,
                },
            )
            raise
        finally:
            duration_ms = round((time.monotonic() - started) * 1000, 1)
            if not skip_logging:
                log_extra = {
                    "event": "http.request.completed",
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                }
                if duration_ms >= settings.log_slow_request_ms:
                    logger.warning(
                        "Slow HTTP request",
                        extra={**log_extra, "event": "http.request.slow"},
                    )
                elif status_code >= 500:
                    logger.error("HTTP request failed", extra=log_extra)
                else:
                    logger.info("HTTP request completed", extra=log_extra)
            reset_context(tokens)
