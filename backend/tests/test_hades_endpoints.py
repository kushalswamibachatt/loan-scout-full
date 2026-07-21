from unittest.mock import AsyncMock
import pytest
from httpx import ASGITransport, AsyncClient

from app.dependencies import get_config_service
from app.main import app, settings


@pytest.mark.asyncio
async def test_hades_endpoints():
    prefix = "/" + settings.api_root_path.strip("/") if settings.api_root_path.strip("/") else ""
    base_path = f"{prefix}/api/v1"

    async def mock_config_service():
        svc = AsyncMock()
        mock_cfg = AsyncMock()
        mock_cfg.cohorts = []
        mock_cfg.levels = {}
        mock_cfg.constituents = {}
        svc.load = AsyncMock(return_value=mock_cfg)
        yield svc

    app.dependency_overrides[get_config_service] = mock_config_service

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"X-Api-Key": settings.api_key.get_secret_value()}

            # Test GET /admin/config
            res = await client.get(f"{base_path}/admin/config", headers=headers)
            assert res.status_code == 200
            data = res.json()
            assert "cohorts" in data
            assert "switches" in data
            assert "version" in data

            # Test GET /admin/switches
            res = await client.get(f"{base_path}/admin/switches", headers=headers)
            assert res.status_code == 200
            switches = res.json()
            assert isinstance(switches, list)

            # Test POST /admin/switches
            payload = {
                "switches": [
                    {
                        "id": "sw1",
                        "partner": "Prefr",
                        "lender": "prefr",
                        "product": "default",
                        "prop": "ANY",
                        "on": True,
                    }
                ]
            }
            res = await client.post(f"{base_path}/admin/switches", json=payload, headers=headers)
            assert res.status_code == 200
            body = res.json()
            assert body["ok"] is True
            assert body["count"] == 1

            # Re-verify GET /admin/switches returns updated switch
            res = await client.get(f"{base_path}/admin/switches", headers=headers)
            assert res.status_code == 200
            switches = res.json()
            assert len(switches) == 1
            assert switches[0]["partner"] == "PREFR"

            # Test GET /admin/audit
            res = await client.get(f"{base_path}/admin/audit", headers=headers)
            assert res.status_code == 200
            audit = res.json()
            assert isinstance(audit, list)
            assert len(audit) > 0
            assert audit[0]["v"] == "v11"

            # Test PATCH /admin/audit/v11
            patch_payload = {
                "status": "promoted",
                "d3": 0.5,
                "d7": 0.8,
                "d14": 1.2,
                "users": 42000
            }
            res = await client.patch(f"{base_path}/admin/audit/v11", json=patch_payload, headers=headers)
            assert res.status_code == 200
            updated_audit = res.json()
            assert updated_audit["v"] == "v11"
            assert updated_audit["status"] == "promoted"
            assert updated_audit["d3"] == 0.5
            assert updated_audit["users"] == 42000
    finally:
        app.dependency_overrides.clear()

