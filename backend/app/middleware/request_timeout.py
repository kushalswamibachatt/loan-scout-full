"""Request-level timeout — prevents hung handlers from holding connections indefinitely."""

from __future__ import annotations

import asyncio
import logging

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.config import get_settings
from app.http_errors import error_json_response
from app.logging_context import get_request_id

logger = logging.getLogger(__name__)


class RequestTimeoutMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        settings = get_settings()
        timeout_secs = settings.http_request_timeout_secs

        if timeout_secs <= 0 or request.url.path in settings.log_http_exclude_paths_set:
            return await call_next(request)

        try:
            return await asyncio.wait_for(call_next(request), timeout=timeout_secs)
        except asyncio.TimeoutError:
            logger.warning(
                "HTTP request timed out",
                extra={
                    "event": "http.request.timeout",
                    "method": request.method,
                    "path": request.url.path,
                    "timeout_secs": timeout_secs,
                },
            )
            return error_json_response(
                status_code=504,
                code="REQUEST_TIMEOUT",
                message=f"Request timed out after {timeout_secs}s",
                request_id=get_request_id() or request.headers.get(settings.request_id_header),
            )
