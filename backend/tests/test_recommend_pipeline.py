"""recommend_pipeline pure-logic: partner_filter + pincode fallback.

The full run() (master build → DB build) is exercised live in end-to-end verification;
here we cover the branch logic that doesn't need a DB.
"""

import types

import pandas as pd
import pytest

from app.services import recommend_pipeline


def _fake_module(name):
    mod = types.SimpleNamespace(PARTNER_NAME=name)
    def run_checks(master, check_pincode_fn, inserted_at):
        return pd.DataFrame({"customer_id": master["customer_id"], "partner": name,
                             "eligible": 1})
    mod.run_checks = run_checks
    return mod


def test_run_eligibility_runs_all_partners(monkeypatch):
    monkeypatch.setattr(recommend_pipeline, "PARTNER_MODULES",
                        [_fake_module("A"), _fake_module("B")])
    master = pd.DataFrame({"customer_id": ["9990001002"]})
    out = recommend_pipeline._run_eligibility(master, lambda *a: 1, "2026-07-14", None)
    assert set(out["partner"]) == {"A", "B"}


def test_run_eligibility_partner_filter(monkeypatch):
    monkeypatch.setattr(recommend_pipeline, "PARTNER_MODULES",
                        [_fake_module("A"), _fake_module("B")])
    master = pd.DataFrame({"customer_id": ["9990001002"]})
    out = recommend_pipeline._run_eligibility(master, lambda *a: 1, "2026-07-14", "b")
    assert set(out["partner"]) == {"B"}


def test_run_eligibility_unknown_partner_filter_raises(monkeypatch):
    monkeypatch.setattr(recommend_pipeline, "PARTNER_MODULES", [_fake_module("A")])
    master = pd.DataFrame({"customer_id": ["x"]})
    with pytest.raises(ValueError, match="unknown or inactive partner_filter"):
        recommend_pipeline._run_eligibility(master, lambda *a: 1, "2026-07-14", "ZZZ")


def test_pincode_checker_falls_back_to_pass_all(monkeypatch):
    # GCS/pincode load fails (local/dev) → checker passes every pincode through
    def _boom():
        raise RuntimeError("no GCS")
    monkeypatch.setattr(recommend_pipeline.pincode_svc, "build_pincode_config", _boom)
    checker = recommend_pipeline._pincode_checker()
    assert checker({"110001"}, "MONEYVIEW") == 1


@pytest.mark.asyncio
async def test_run_rejects_bad_bureau_type():
    with pytest.raises(ValueError, match="bureau_type"):
        await recommend_pipeline.run("2026-07-14", "nonsense")


@pytest.mark.asyncio
async def test_build_master_soft_pull_uses_bureau_pool(monkeypatch):
    # raw_report lives in the bureau DB → soft_pull must read via the bureau pool, not the
    # main pool (Postgres can't cross databases on one connection).
    sentinel = object()
    user_sentinel = object()
    used = {}
    monkeypatch.setattr(recommend_pipeline.database, "get_bureau_pool", lambda: sentinel)
    monkeypatch.setattr(recommend_pipeline.database, "get_user_pool", lambda: user_sentinel)
    monkeypatch.setattr(recommend_pipeline.database, "get_pool",
                        lambda: (_ for _ in ()).throw(AssertionError("main pool must not be used")))

    async def _fake_build(inserted_at, pool, user_pool=None):
        used["pool"] = pool
        used["user_pool"] = user_pool
        return pd.DataFrame()
    monkeypatch.setattr(recommend_pipeline.softpull_builder, "build", _fake_build)

    await recommend_pipeline._build_master("2026-07-14", "soft_pull")
    assert used["pool"] is sentinel
    assert used["user_pool"] is user_sentinel
