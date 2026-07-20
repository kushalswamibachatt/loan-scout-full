"""Unit tests for the ported jobs/backfill suite (no live DB):

- current-best serve logic (bureau top slot vs no-source fallback)
- task_registry register/cancel/deregister
- stale_expiry batch loop
- summary_migration bulk-rebuild loop (skip_existing)
- user_id_backfill / pincode_backfill input validation
- _affected command-tag parsing
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime

import pytest

from app.models.recommendation import RecommendationRow
from app.services import no_source_service


def _row(partner: str, priority: int, status: str = "SERVED") -> RecommendationRow:
    now = datetime.now()
    return RecommendationRow(
        mobile="9990001111", partner=partner, lender=None, attribute=None,
        serve_priority=priority, cohort_id="C1", level_no=1, constituent_index=1,
        status=status, offer_amount=None, meta={}, created_at=now, updated_at=now,
    )


# ── current-best ─────────────────────────────────────────────────────────────
class _FakeRecoRepo:
    def __init__(self, top):
        self._top = top

    async def get_by_mobile(self, mobile):
        return []

    async def top_slot_for_mobile(self, mobile):
        return self._top


@pytest.mark.asyncio
async def test_current_best_returns_top_bureau_slot():
    from app.services.recommendation_service import RecommendationService
    svc = RecommendationService(_FakeRecoRepo(_row("MONEYVIEW", 1)))
    slot = await svc.get_current_best("9990001111")
    assert slot is not None and slot.partner == "MONEYVIEW"


@pytest.mark.asyncio
async def test_current_best_falls_back_to_no_source_when_no_bureau_rows():
    from app.services.recommendation_service import RecommendationService
    svc = RecommendationService(_FakeRecoRepo(None))
    slot = await svc.get_current_best("9990009999", user_id="42")
    expected_first = no_source_service.resolve("9990009999", "42")[0].partner
    assert slot is not None
    assert slot.partner == expected_first
    assert slot.cohort_id == no_source_service.NO_SOURCE_COHORT


# ── task_registry ────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_task_registry_cancel_lifecycle():
    from app.services.jobs import task_registry

    async def _sleep():
        await asyncio.sleep(60)

    task = asyncio.create_task(_sleep())
    task_registry.register("job_x", task)
    assert task_registry.is_running("job_x") is True
    assert task_registry.cancel("job_x") is True
    with pytest.raises(asyncio.CancelledError):
        await task
    task_registry.deregister("job_x")
    assert task_registry.cancel("job_x") is False   # gone → no-op


# ── stale_expiry loop ────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_stale_expiry_loops_until_zero(monkeypatch):
    from app.services.jobs import stale_expiry

    batches = iter([1000, 1000, 250, 0])

    class _FakeReco:
        def __init__(self, conn):
            pass

        async def expire_stale_batch(self, *, ttl_days, limit):
            return next(batches)

    @asynccontextmanager
    async def _fake_conn(*a, **k):
        yield None

    monkeypatch.setattr(stale_expiry, "RecommendationRepository", _FakeReco)
    monkeypatch.setattr(stale_expiry, "acquire_connection", _fake_conn)

    result = await stale_expiry.run("job_stale")
    assert result == {"expired": 2250, "batches": 3}


# ── summary_migration loop ───────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_summary_migration_skips_existing(monkeypatch):
    from app.services.backfill import summary_migration

    pages = iter([["100", "200"], ["300"], []])

    class _FakeElig:
        def __init__(self, conn):
            pass

        async def distinct_mobiles_page(self, last, limit):
            return next(pages)

    class _FakeReco:
        def __init__(self, conn):
            pass

        async def get_by_mobile(self, mobile):
            return ["existing"] if mobile == "200" else []   # 200 already built → skip

    class _Outcome:
        built = True

    class _FakeBuild:
        async def build_for_mobile(self, mobile):
            return _Outcome()

    @asynccontextmanager
    async def _fake_conn(*a, **k):
        yield None

    monkeypatch.setattr(summary_migration, "EligibilityRepository", _FakeElig)
    monkeypatch.setattr(summary_migration, "RecommendationRepository", _FakeReco)
    monkeypatch.setattr(summary_migration, "acquire_connection", _fake_conn)
    monkeypatch.setattr(summary_migration, "_build_service", lambda conn: _FakeBuild())

    result = await summary_migration.run("job_mig", batch_size=2)
    assert result == {"scanned": 3, "built": 2, "skipped": 1}


# ── input validation ─────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_user_id_backfill_rejects_unknown_mode():
    from app.services.backfill import user_id_backfill
    with pytest.raises(ValueError):
        await user_id_backfill.run("j", mode="bogus")


@pytest.mark.asyncio
async def test_pincode_backfill_rejects_unknown_source(monkeypatch):
    from app.services.backfill import pincode_backfill
    # build_pincode_config would hit GCS; validation must fire before that.
    with pytest.raises(ValueError):
        await pincode_backfill.run("j", partner="KISSHT", sources=["bogus"])


@pytest.mark.asyncio
async def test_pincode_backfill_retracts_even_when_rebuild_noops(monkeypatch):
    """A failing user is retracted (INELIGIBLE) immediately even when build_for_mobile
    no-ops under the kill switch — the drop must not depend on the rebuild succeeding."""
    from app.services.backfill import pincode_backfill

    calls = {"insert": 0, "retract": 0}

    class _FakeElig:
        def __init__(self, conn):
            pass

        async def eligible_mobiles_for_partner(self, partner, sources):
            return ["100"]

        async def insert(self, **kw):
            calls["insert"] += 1

    class _FakeReco:
        def __init__(self, conn):
            pass

        async def mark_partner_ineligible(self, *, mobile, partner, reason):
            calls["retract"] += 1
            return 1

    class _Outcome:
        built = False   # kill switch → rebuild does nothing

    class _FakeBuild:
        async def build_for_mobile(self, mobile):
            return _Outcome()

    @asynccontextmanager
    async def _fake_conn(*a, **k):
        yield None

    monkeypatch.setattr(pincode_backfill, "EligibilityRepository", _FakeElig)
    monkeypatch.setattr(pincode_backfill, "RecommendationRepository", _FakeReco)
    monkeypatch.setattr(pincode_backfill, "acquire_connection", _fake_conn)
    monkeypatch.setattr(pincode_backfill, "_build_service", lambda conn: _FakeBuild())
    monkeypatch.setattr(pincode_backfill.pincode_svc, "build_pincode_config", lambda: {})
    monkeypatch.setattr(pincode_backfill.pincode_svc, "make_pincode_checker",
                        lambda cfg: (lambda pins, partner, lender=None: 0))  # always fail
    monkeypatch.setattr(pincode_backfill.pincode_svc, "load_rpt_address_pincodes",
                        lambda inserted_at, mobiles: {"100": {560001}})

    result = await pincode_backfill.run(
        "j", partner="KISSHT", sources=["scrub"], pincode_inserted_at="2026-05-07")
    assert result["failed_pincode"] == 1
    assert result["retracted"] == 1        # retracted despite rebuilt == 0
    assert result["rebuilt"] == 0
    assert calls == {"insert": 1, "retract": 1}


def test_ineligible_is_hidden_from_serve():
    from app import serve_status
    assert serve_status.INELIGIBLE in serve_status.HIDDEN_FROM_SERVE


# ── _affected parsing ────────────────────────────────────────────────────────
def test_affected_parses_command_tag():
    from app.repositories.recommendation_repository import _affected
    assert _affected("UPDATE 5") == 5
    assert _affected("UPDATE 0") == 0
    assert _affected("") == 0
    assert _affected(None) == 0


# ── offer-expiry propagation (build → meta) ──────────────────────────────────
class _Row:
    def __init__(self, payload):
        self.payload = payload


def test_offer_expiry_by_partner_takes_newest_row_and_max_date():
    from app.services.cascade_build_service import _offer_expiry_by_partner
    rows = [  # newest-first
        _Row({"partner": "KISSHT", "offer_expiry_dates": ["2026-01-01", "2026-06-30"]}),
        _Row({"partner": "MONEYVIEW", "eligible": True}),          # bureau → no expiry
        _Row({"partner": "KISSHT", "offer_expiry_dates": ["2099-12-31"]}),  # older → ignored
    ]
    out = _offer_expiry_by_partner(rows)
    assert out == {"KISSHT": "2026-06-30"}     # max of newest KISSHT row; MONEYVIEW absent


def test_offer_expiry_newest_ineligible_row_clears_expiry():
    # pincode-backfill appends a newer {eligible:false} row with no dates → newest-wins means
    # the partner carries no expiry (it is being dropped anyway).
    from app.services.cascade_build_service import _offer_expiry_by_partner
    rows = [
        _Row({"partner": "KISSHT", "eligible": False}),
        _Row({"partner": "KISSHT", "offer_expiry_dates": ["2026-06-30"]}),
    ]
    assert _offer_expiry_by_partner(rows) == {}


def test_offer_expiry_accepts_scalar_field():
    from app.services.cascade_build_service import _offer_expiry_by_partner
    rows = [_Row({"partner": "prefr", "max_offer_expiry_date": "2026-05-01"})]
    assert _offer_expiry_by_partner(rows) == {"PREFR": "2026-05-01"}
