import asyncio
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.dependencies import get_recommendation_service
from app.exceptions import NotFoundError
from app.http_errors import build_error_response
from app.main import app
from app.services.recommendation_service import RecommendationService


def _test_settings(**overrides) -> Settings:
    defaults = {"api_key": SecretStr("dev-key-change-me")}
    defaults.update(overrides)
    return Settings(**defaults)


def _patch_test_settings(monkeypatch, **overrides) -> Settings:
    from app.config import get_settings as config_get_settings

    settings = _test_settings(**overrides)
    config_get_settings.cache_clear()
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    return settings


def test_build_error_response_shape():
    payload = build_error_response(
        code="NOT_FOUND",
        message="No recommendations found for user",
        status=404,
        request_id="req-1",
    )
    assert payload == {
        "error": {"code": "NOT_FOUND", "message": "No recommendations found for user", "status": 404},
        "request_id": "req-1",
    }


@pytest.mark.asyncio
async def test_not_found_error_response(client, monkeypatch):
    _patch_test_settings(monkeypatch)

    async def override_service():
        service = AsyncMock(spec=RecommendationService)
        service.get_recommendations = AsyncMock(
            side_effect=NotFoundError("No recommendations found for user")
        )
        yield service

    app.dependency_overrides[get_recommendation_service] = override_service
    try:
        response = await client.get(
            "/loan-scout/api/v1/recommendations/9999999999",
            headers={"X-Api-Key": "dev-key-change-me", "X-Request-Id": "req-404"},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["request_id"] == "req-404"


@pytest.mark.asyncio
async def test_unauthorized_error_response(client, monkeypatch):
    _patch_test_settings(monkeypatch)

    response = await client.get(
        "/loan-scout/api/v1/recommendations/9999999999",
        headers={"X-Api-Key": "wrong-key", "X-Request-Id": "req-401"},
    )

    assert response.status_code == 401
    body = response.json()
    assert body["error"]["code"] == "UNAUTHORIZED"
    assert body["request_id"] == "req-401"


@pytest.mark.asyncio
async def test_request_timeout_response(monkeypatch):
    from starlette.requests import Request

    from app.middleware.request_timeout import RequestTimeoutMiddleware

    async def slow_next(request):
        await asyncio.sleep(0.05)
        from starlette.responses import Response

        return Response(status_code=200)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/recommendations/9999999999",
        "headers": [],
        "query_string": b"",
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
        "scheme": "http",
        "root_path": "",
    }
    request = Request(scope)

    timeout_settings = type(
        "TimeoutSettings",
        (),
        {
            "http_request_timeout_secs": 0.01,
            "log_http_exclude_paths_set": frozenset(),
            "request_id_header": "X-Request-Id",
        },
    )()
    monkeypatch.setattr("app.middleware.request_timeout.get_settings", lambda: timeout_settings)
    monkeypatch.setattr("app.middleware.request_timeout.get_request_id", lambda: "req-timeout")

    middleware = RequestTimeoutMiddleware(app=None)
    response = await middleware.dispatch(request, slow_next)

    assert response.status_code == 504
    import json

    body = json.loads(response.body.decode())
    assert body["error"]["code"] == "REQUEST_TIMEOUT"
    assert body["request_id"] == "req-timeout"


@pytest.mark.asyncio
async def test_recommendation_service_falls_back_to_no_source_when_empty():
    # No bureau rows → no-source (non-onboarded) fallback, not a 404.
    from app.repositories.recommendation_repository import RecommendationRepository

    repo = AsyncMock(spec=RecommendationRepository)
    repo.get_by_mobile.return_value = []
    service = RecommendationService(repo)

    resp = await service.get_recommendations("9999999999")
    partners = [s.partner for s in resp.slots]
    assert "RAM_FINCORP" in partners and "CREDITSEA" in partners and "GROMO" in partners
    assert "KISSHT" not in partners and "PAISABOXX" not in partners
    assert all(s.cohort_id == "NO_SOURCE" for s in resp.slots)
