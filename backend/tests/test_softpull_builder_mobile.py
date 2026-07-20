"""soft_pull master must be keyed by MOBILE, not user_id.

raw_report is keyed by user_id, but eligibility_input and the serve path key on mobile. The
batch builder used to set ``customer_id = user_id`` (so every soft_pull user landed in the DB
under their user_id and the serve-by-mobile read missed them, silently falling back to
no-source). These tests pin the fix: customer_id is the mobile, resolved from the authoritative
user DB (uid_to_mobile) with the XML-parsed mobile as fallback.
"""

import pandas as pd
import pytest

from app.services.features import softpull_builder as spb


def _report(mobile=None):
    """A minimal well-formed soft_pull XML that _parse_xml accepts (feats default to 0)."""
    inner = f"<MobileNo>{mobile}</MobileNo>" if mobile else ""
    return f"<root>{inner}</root>"


def test_build_sync_keys_by_user_db_mobile():
    # user DB is authoritative: customer_id is the mapped mobile, NOT the user_id and NOT the
    # (different) XML mobile.
    rows = [{"user_id": 42, "report": _report("8000000001"), "report_date": None}]
    master = spb._build_sync(rows, "2026-07-16", uid_to_mobile={42: "9990001111"})
    assert list(master["customer_id"]) == ["9990001111"]


def test_build_sync_falls_back_to_xml_mobile():
    # no user DB mapping → use the XML-parsed mobile (never the user_id).
    rows = [{"user_id": 42, "report": _report("9990002222"), "report_date": None}]
    master = spb._build_sync(rows, "2026-07-16", uid_to_mobile=None)
    assert list(master["customer_id"]) == ["9990002222"]


def test_build_sync_skips_rows_with_no_mobile():
    # no mapping and no XML mobile → unservable, drop the row (don't fall back to user_id).
    rows = [{"user_id": 42, "report": _report(None), "report_date": None}]
    master = spb._build_sync(rows, "2026-07-16", uid_to_mobile={})
    assert master.empty


@pytest.mark.asyncio
async def test_fetch_mobile_by_user_ids_maps_and_drops_nulls():
    class _FakeConn:
        async def fetch(self, sql, ids):
            assert set(ids) == {1, 2, 3}
            return [
                {"user_id": 1, "mobile": "9990001111"},
                {"user_id": 2, "mobile": None},          # dropped
                {"user_id": 3, "mobile": "9990003333"},
            ]

    class _FakeAcquire:
        async def __aenter__(self): return _FakeConn()
        async def __aexit__(self, *a): return False

    class _FakePool:
        def acquire(self): return _FakeAcquire()

    out = await spb.fetch_mobile_by_user_ids(_FakePool(), [1, 2, 3])
    assert out == {1: "9990001111", 3: "9990003333"}


@pytest.mark.asyncio
async def test_fetch_mobile_by_user_ids_no_pool_returns_empty():
    # USER_DB unset → None pool → empty mapping (caller falls back to XML mobile).
    assert await spb.fetch_mobile_by_user_ids(None, [1, 2, 3]) == {}
