"""Phase 1 — soft_pull batched pipeline parity with partner-recommender.

Covers the mechanical pieces the batched path relies on: created_at window + cursor SQL,
per-report report_date grouping, and the PARTNER_ACTIVE gate.
"""

import types

import pandas as pd
import pytest

from app.services import recommend_pipeline
from app.services.features import softpull_builder as spb


def _fake_module(name):
    mod = types.SimpleNamespace(PARTNER_NAME=name)

    def run_checks(master, check_pincode_fn, inserted_at):
        return pd.DataFrame({"customer_id": master["customer_id"], "partner": name, "eligible": 1})

    mod.run_checks = run_checks
    return mod


# ── parse_ts ────────────────────────────────────────────────────────────────
def test_parse_ts_empty_or_invalid_is_none():
    assert spb.parse_ts("") is None
    assert spb.parse_ts("   ") is None
    assert spb.parse_ts("not-a-timestamp") is None


def test_parse_ts_valid():
    ts = spb.parse_ts("2026-06-05 17:00:00")
    assert ts is not None and ts.year == 2026 and ts.month == 6 and ts.hour == 17


# ── _row_inserted_at ─────────────────────────────────────────────────────────
def test_row_inserted_at_uses_report_date():
    assert recommend_pipeline._row_inserted_at(
        {"report_date": "2026-03-14"}, "2026-07-16") == "2026-03-14"


def test_row_inserted_at_falls_back_when_no_report_date():
    assert recommend_pipeline._row_inserted_at({"report_date": None}, "2026-07-16") == "2026-07-16"
    assert recommend_pipeline._row_inserted_at({}, "2026-07-16") == "2026-07-16"


# ── PARTNER_ACTIVE gate ──────────────────────────────────────────────────────
def test_run_eligibility_skips_inactive_partner(monkeypatch):
    monkeypatch.setattr(recommend_pipeline, "PARTNER_MODULES",
                        [_fake_module("A"), _fake_module("B")])
    monkeypatch.setattr(recommend_pipeline, "PARTNER_ACTIVE", {"A": 1, "B": 0})
    master = pd.DataFrame({"customer_id": ["9990001002"]})
    out = recommend_pipeline._run_eligibility(master, lambda *a: 1, "2026-07-16", None)
    assert set(out["partner"]) == {"A"}   # B is inactive → never runs


# ── fetch_user_ids_batch SQL (window + cursor + HAVING) ──────────────────────
class _FakeConn:
    def __init__(self, rows, capture):
        self._rows = rows
        self._capture = capture

    async def fetch(self, sql, *params):
        self._capture["sql"] = sql
        self._capture["params"] = list(params)
        return self._rows


class _FakePool:
    def __init__(self, rows, capture):
        self._rows = rows
        self._capture = capture

    def acquire(self):
        conn = _FakeConn(self._rows, self._capture)

        class _Acquire:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False

        return _Acquire()


@pytest.mark.asyncio
async def test_fetch_user_ids_batch_window_and_cursor_params():
    capture: dict = {}
    pool = _FakePool([{"user_id": 10}, {"user_id": 11}], capture)
    from_ts = spb.parse_ts("2026-01-01 00:00:00")
    to_ts = spb.parse_ts("2026-06-05 17:00:00")

    out = await spb.fetch_user_ids_batch(pool, last_user_id=5, batch_size=500,
                                         from_ts=from_ts, to_ts=to_ts)
    assert out == [10, 11]
    sql = capture["sql"]
    assert "user_id > $1" in sql
    assert "created_at >= $2" in sql
    assert "HAVING MAX(created_at) <= $3" in sql
    assert "LIMIT $4" in sql
    # params in positional order: last_user_id, from_ts, to_ts, batch_size
    assert capture["params"][0] == 5
    assert capture["params"][-1] == 500


@pytest.mark.asyncio
async def test_fetch_user_ids_batch_no_window_no_cursor():
    capture: dict = {}
    pool = _FakePool([], capture)
    out = await spb.fetch_user_ids_batch(pool, last_user_id=None, batch_size=100,
                                         from_ts=None, to_ts=None)
    assert out == []
    sql = capture["sql"]
    assert "user_id > $" not in sql
    assert "created_at >=" not in sql
    assert "HAVING" not in sql
    assert "LIMIT $1" in sql
    assert capture["params"] == [100]


@pytest.mark.asyncio
async def test_fetch_latest_rows_empty_userids_short_circuits():
    capture: dict = {}
    pool = _FakePool([], capture)
    out = await spb.fetch_latest_rows_for_user_ids(pool, [], None, None)
    assert out == []
    assert capture == {}   # no query issued for an empty id list
