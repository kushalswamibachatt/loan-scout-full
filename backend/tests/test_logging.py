import json
import logging

import pytest

from app.logging_context import bind_context, get_request_id, reset_context
from app.logging_sanitize import sanitize_headers, sanitize_mapping, sanitize_text
from app.config import Settings


def test_sanitize_headers_masks_api_key():
    sanitized = sanitize_headers(
        {"X-Api-Key": "super-secret", "Content-Type": "application/json"}
    )
    assert sanitized["X-Api-Key"] == "***"
    assert sanitized["Content-Type"] == "application/json"


def test_sanitize_mapping_masks_nested_secrets():
    sanitized = sanitize_mapping(
        {
            "user": "alice",
            "headers": {"Authorization": "Bearer token"},
            "db_password": "pw",
        }
    )
    assert sanitized["user"] == "alice"
    assert sanitized["headers"]["Authorization"] == "***"
    assert sanitized["db_password"] == "***"


def test_sanitize_text_redacts_inline_secrets():
    text = "authorization=Bearer abc123 and x-api-key=dev-key"
    redacted = sanitize_text(text)
    assert "abc123" not in redacted
    assert "dev-key" not in redacted
    assert "authorization=***" in redacted


def test_contextvars_bind_and_reset():
    tokens = bind_context(request_id="req-123", correlation_source="http")
    assert get_request_id() == "req-123"
    reset_context(tokens)
    assert get_request_id() is None


def test_json_formatter_includes_request_id():
    import io

    from app.logging_config import ContextInjectingFilter, JsonFormatter

    logger = logging.getLogger("test.json.formatter")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)

    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(JsonFormatter(service_name="loan-scout", environment="qa"))
    handler.addFilter(ContextInjectingFilter())
    logger.addHandler(handler)

    tokens = bind_context(request_id="req-999", correlation_source="http")
    try:
        logger.info("hello", extra={"event": "test.event"})
        payload = json.loads(buffer.getvalue().strip())
    finally:
        reset_context(tokens)

    assert payload["request_id"] == "req-999"
    assert payload["correlation_source"] == "http"
    assert payload["event"] == "test.event"
    assert payload["logger"] == "test.json.formatter"


def test_log_level_overrides_parsed_from_json_string():
    settings = Settings(log_level_overrides='{"uvicorn.access":"WARNING"}')
    assert settings.log_level_overrides["uvicorn.access"] == "WARNING"


@pytest.mark.asyncio
async def test_request_id_header_echoed(client):
    response = await client.get("/livenessProbe", headers={"X-Request-Id": "trace-abc"})
    assert response.status_code == 200
    assert response.headers.get("X-Request-Id") == "trace-abc"


@pytest.mark.asyncio
async def test_request_id_generated_when_missing(client):
    response = await client.get("/livenessProbe")
    assert response.status_code == 200
    assert response.headers.get("X-Request-Id")
