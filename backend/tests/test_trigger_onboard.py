"""Single-user endpoints — trigger-user (soft_pull) + onboard-user (no-source).

Mirrors partner-recommender's POST /recommendations/trigger-user and /onboard-user. trigger-user
builds one user's cascade from raw_report, keyed by the caller-supplied mobile (authoritative).
"""

import contextlib

import pandas as pd
import pytest

from app.routers.v1 import admin
from app.schemas.admin import OnboardUserRequest, TriggerUserRequest
from app.services import recommend_pipeline as rp


# ── run_for_user (service logic) ──────────────────────────────────────────────
@pytest.mark.asyncio
async def test_run_for_user_overrides_customer_id_with_request_mobile(monkeypatch):
    captured = {}

    async def fake_build_for_user(user_id, pool, inserted_at=None):
        # master comes back keyed by the XML mobile (deliberately DIFFERENT from the request mobile)
        return pd.DataFrame({"customer_id": ["8000000001"], "num_total_tradelines": [0]})

    async def fake_process(master, inserted_at, source, fn, pf, brid, conn):
        captured["customer_id"] = list(master["customer_id"])
        captured["source"] = source
        return 3, 1   # eligibility_rows, built

    @contextlib.asynccontextmanager
    async def fake_conn(*a, **k):
        yield object()

    monkeypatch.setattr(rp.database, "get_bureau_pool", lambda: object())
    monkeypatch.setattr(rp.softpull_builder, "build_for_user", fake_build_for_user)
    monkeypatch.setattr(rp, "_pincode_checker", lambda: (lambda *a, **k: 1))
    monkeypatch.setattr(rp, "_process_master", fake_process)
    monkeypatch.setattr(rp, "acquire_connection", fake_conn)

    result = await rp.run_for_user(user_id="42", mobile="9990001111", inserted_at="2026-07-16")
    assert result is not None
    assert result.eligibility_rows == 3 and result.built == 1
    # the caller's mobile overrides the XML customer_id (partner-recommender behavior)
    assert captured["customer_id"] == ["9990001111"]
    assert captured["source"] == "soft_pull"


@pytest.mark.asyncio
async def test_run_for_user_returns_none_when_no_report(monkeypatch):
    async def empty_build(user_id, pool, inserted_at=None):
        return pd.DataFrame(columns=["customer_id"])
    monkeypatch.setattr(rp.database, "get_bureau_pool", lambda: object())
    monkeypatch.setattr(rp.softpull_builder, "build_for_user", empty_build)
    assert await rp.run_for_user(user_id="42", mobile="9990001111") is None


@pytest.mark.asyncio
async def test_run_for_user_rejects_non_softpull():
    with pytest.raises(ValueError, match="soft_pull only"):
        await rp.run_for_user(user_id="42", mobile="9990001111", bureau_type="scrub")


# ── trigger-user endpoint ─────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_trigger_user_endpoint_returns_counts(monkeypatch):
    async def fake_run_for_user(*, user_id, mobile, inserted_at, bureau_type):
        return rp.RecommendResult("2026-07-16", "soft_pull", 1, 3, 1)
    monkeypatch.setattr(admin.recommend_pipeline, "run_for_user", fake_run_for_user)

    resp = await admin.trigger_user(TriggerUserRequest(user_id="42", mobile="9990001111"), _=None)
    assert resp.mobile == "9990001111" and resp.built == 1 and resp.status == "built"
    assert resp.eligibility_rows == 3


@pytest.mark.asyncio
async def test_trigger_user_endpoint_404_when_no_report(monkeypatch):
    from fastapi import HTTPException
    async def none_run(**k):
        return None
    monkeypatch.setattr(admin.recommend_pipeline, "run_for_user", none_run)
    with pytest.raises(HTTPException) as ei:
        await admin.trigger_user(TriggerUserRequest(user_id="42", mobile="9990001111"), _=None)
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_trigger_user_endpoint_rejects_non_softpull():
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as ei:
        await admin.trigger_user(
            TriggerUserRequest(user_id="42", mobile="9990001111", bureau_type="scrub"), _=None)
    assert ei.value.status_code == 400


# ── onboard-user endpoint ─────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_onboard_user_endpoint(monkeypatch):
    @contextlib.asynccontextmanager
    async def fake_conn(*a, **k):
        yield object()
    async def fake_onboard(repo, mobile, user_id=None):
        return "onboarded"
    monkeypatch.setattr(admin, "acquire_connection", fake_conn)
    monkeypatch.setattr(admin.no_source_service, "onboard", fake_onboard)

    resp = await admin.onboard_user(OnboardUserRequest(mobile="9990001111", user_id="42"), _=None)
    assert resp.mobile == "9990001111" and resp.user_id == "42" and resp.status == "onboarded"
