"""HTTP-level coverage for the manager config write-API (POST /admin/config/apply).

The service dispatch/validate logic is unit-tested in test_config_admin.py; these tests
pin the router contract end to end: schema parsing of the add/reorder/move operations, the
200 shape (applied + warnings), the 409 on a validate-before-commit rejection, and auth.
"""

from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.dependencies import get_config_admin_service
from app.engine.cascade_config import ConfigIssue
from app.exceptions import ConfigValidationError
from app.main import app
from app.services.config_admin_service import ApplyResult

APPLY = "/loan-scout/api/v1/admin/config/apply"
KEY = "dev-key-change-me"
AUTH = {"X-Api-Key": KEY}

# A realistic manager "Save": add a partner, reorder within a level, move a partner to
# another level, and rebalance a cohort — the exact operations this endpoint exists for.
MANAGER_BATCH = {
    "operations": [
        {"op": "add_constituent", "cohort_id": "COHORT_1", "level_no": 2, "partner": "KISSHT",
         "gate_spec": {"eligible": True}},
        {"op": "update_constituent", "cohort_id": "COHORT_1", "level_no": 2,
         "constituent_index": 1, "partner": "MONEYVIEW"},
        {"op": "move_constituent", "cohort_id": "COHORT_1", "level_no": 3,
         "constituent_index": 2, "to_level": 2},
        {"op": "update_cohort", "cohort_id": "CONTROL", "weight": "50"},
    ]
}


def _patch_settings(monkeypatch):
    from app.config import get_settings as gs
    gs.cache_clear()
    monkeypatch.setattr("app.config.get_settings",
                        lambda: Settings(api_key=SecretStr(KEY)))


@pytest.mark.asyncio
async def test_config_apply_happy_path(client, monkeypatch):
    _patch_settings(monkeypatch)

    async def override():
        svc = AsyncMock()
        svc.apply = AsyncMock(return_value=ApplyResult(
            applied=4, warnings=[ConfigIssue("WARN", "L2 has no control variant")]))
        yield svc

    app.dependency_overrides[get_config_admin_service] = override
    try:
        r = await client.post(APPLY, headers=AUTH, json=MANAGER_BATCH)
    finally:
        app.dependency_overrides.clear()

    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["applied"] == 4
    assert body["warnings"][0]["severity"] == "WARN"


@pytest.mark.asyncio
async def test_config_apply_rejected_is_409(client, monkeypatch):
    _patch_settings(monkeypatch)

    async def override():
        svc = AsyncMock()
        svc.apply = AsyncMock(side_effect=ConfigValidationError(
            [ConfigIssue("ERROR", "experiment 'cascade_cohort_v1': arm weights sum to 110")]))
        yield svc

    app.dependency_overrides[get_config_admin_service] = override
    try:
        r = await client.post(APPLY, headers=AUTH, json={
            "operations": [{"op": "create_cohort", "cohort_id": "X",
                            "experiment_name": "cascade_cohort_v1", "weight": "60"}]})
    finally:
        app.dependency_overrides.clear()

    assert r.status_code == 409
    assert "110" in str(r.json())


@pytest.mark.asyncio
async def test_config_apply_requires_api_key(client, monkeypatch):
    _patch_settings(monkeypatch)
    r = await client.post(APPLY, headers={"X-Api-Key": "wrong"}, json=MANAGER_BATCH)
    assert r.status_code == 401
