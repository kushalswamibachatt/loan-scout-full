"""No-source fallback ordering (Track 2)."""

from unittest.mock import AsyncMock

import pytest

from app.engine import assigner
from app.services import no_source_service as ns


def _expected_cs_gromo_tail(entity_id):
    bucket = assigner.bucket(entity_id, ns.CS_GROMO_SALT)
    return ["GROMO", "CREDITSEA"] if bucket < ns.CS_GROMO_SWAP_PCT else ["CREDITSEA", "GROMO"]


def test_default_order_and_dropped_partners():
    slots = ns.resolve("9990001002")
    partners = [s.partner for s in slots]
    # served set is exactly MONEYVIEW + injected RAM_FINCORP/CREDITSEA/GROMO
    assert set(partners) == {"MONEYVIEW", "RAM_FINCORP", "CREDITSEA", "GROMO"}
    # KISSHT / PAISABOXX are never served
    assert not (ns.DROPPED & set(partners))
    # serve_priority is a gap-free 1..N
    assert [s.serve_priority for s in slots] == list(range(1, len(slots) + 1))


def test_ab_swaps_creditsea_and_gromo_tail():
    # the CREDITSEA/GROMO tail order follows the CS↔GROMO experiment bucket
    slots = ns.resolve("9990001002")
    tail = [s.partner for s in slots if s.partner in ("CREDITSEA", "GROMO")]
    assert tail == _expected_cs_gromo_tail("9990001002")


def test_resolution_is_deterministic_and_sticky():
    a = ns.resolve("9990001002")
    b = ns.resolve("9990001002")
    assert [(s.partner, s.serve_priority) for s in a] == [(s.partner, s.serve_priority) for s in b]


def test_user_id_is_the_hash_entity_when_present():
    # ordering is decided by user_id, not mobile, when user_id is given
    slots = ns.resolve("9990001002", user_id="1002")
    order_for_user, _ = ns.order_no_source("1002")
    assert [s.partner for s in slots] == order_for_user


def test_all_ordering_arms_reachable():
    # local-hash equivalents of partner-recommender's MV↔RAM (30%) and MV-first (70%) arms.
    # The RAM↔CS arm is 0% (parity only), so it never appears.
    variants = {ns.resolve(str(9990000000 + i))[0].variant for i in range(300)}
    assert variants == {"RAM_FIRST", "MV_FIRST"}


def test_written_set_is_mv_kissht_paisaboxx():
    # persisted set (partner-recommender NO_SOURCE_PARTNER_ENABLED flag==1)
    assert ns.written_partners() == ["MONEYVIEW", "KISSHT", "PAISABOXX"]


# ── persist path (onboard) ────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_onboard_writes_when_user_has_no_rows():
    repo = AsyncMock()
    repo.get_by_mobile.return_value = []
    result = await ns.onboard(repo, "9990001002", user_id="1002")
    assert result == "onboarded"
    repo.replace_for_mobile.assert_awaited_once()
    mobile_arg, slot_dicts = repo.replace_for_mobile.await_args.args
    assert mobile_arg == "9990001002"
    assert [s["partner"] for s in slot_dicts]  # non-empty
    assert all(s["cohort_id"] == "NO_SOURCE" and s["status"] == "SERVED" for s in slot_dicts)


@pytest.mark.asyncio
async def test_onboard_skips_when_user_already_has_rows():
    # never clobber an existing (bureau or prior no-source) cascade
    repo = AsyncMock()
    repo.get_by_mobile.return_value = [object()]
    result = await ns.onboard(repo, "9990001002", user_id="1002")
    assert result == "skipped_existing"
    repo.replace_for_mobile.assert_not_awaited()


@pytest.mark.asyncio
async def test_onboard_batch_counts():
    repo = AsyncMock()
    repo.get_by_mobile.side_effect = [[], [object()], []]   # 1st new, 2nd existing, 3rd new
    counts = await ns.onboard_batch(repo, [("m1", "1"), ("m2", "2"), ("m3", None)])
    assert counts == {"onboarded": 2, "skipped": 1}


# ── persist path from user DB pairs (no-source backfill) ──────────────────────
class _FakeUserConn:
    def __init__(self, pages):
        self._pages = pages

    async def fetch(self, sql, *params):
        # params = [last_user_id, batch_size] when a WHERE cursor is present, else [batch_size]
        last_uid = params[0] if len(params) == 2 else None
        return self._pages.get(last_uid, [])


class _FakeUserPool:
    def __init__(self, pages):
        self._pages = pages

    def acquire(self):
        conn = _FakeUserConn(self._pages)

        class _Acquire:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False

        return _Acquire()


@pytest.mark.asyncio
async def test_fetch_user_mobile_pairs_maps_and_drops_nulls():
    pool = _FakeUserPool({None: [
        {"user_id": 10, "mobile": "9990001111"},
        {"user_id": 11, "mobile": None},          # dropped
        {"user_id": 12, "mobile": "9990003333"},
    ]})
    pairs = await ns.fetch_user_mobile_pairs(pool, None, 500)
    assert pairs == [("9990001111", "10"), ("9990003333", "12")]


@pytest.mark.asyncio
async def test_fetch_user_mobile_pairs_no_pool_is_empty():
    assert await ns.fetch_user_mobile_pairs(None, None, 500) == []


@pytest.mark.asyncio
async def test_onboard_from_user_db_pages_and_onboards():
    pool = _FakeUserPool({
        None: [{"user_id": 10, "mobile": "9990001111"}, {"user_id": 11, "mobile": "9990002222"}],
        11: [],   # second page empty → loop ends
    })
    repo = AsyncMock()
    repo.get_by_mobile.return_value = []   # nobody has rows → both onboarded
    counts = await ns.onboard_from_user_db(repo, pool, batch_size=500)
    assert counts == {"onboarded": 2, "skipped": 0, "users": 2}


@pytest.mark.asyncio
async def test_onboard_from_user_db_no_pool_is_noop():
    repo = AsyncMock()
    counts = await ns.onboard_from_user_db(repo, None)
    assert counts == {"onboarded": 0, "skipped": 0, "users": 0}
    repo.replace_for_mobile.assert_not_awaited()
