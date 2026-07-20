"""No-source (non-onboarded) fallback (Track 2) — mirrors partner-recommender.

A user with no bureau data can't be scored. partner-recommender handles this with a written set
and an injected set:

  • WRITTEN / persisted:  ``[MONEYVIEW, KISSHT, PAISABOXX]`` (NO_SOURCE_PARTNER_ENABLED flag==1).
    Written to recommendations_summary so the user is marked onboarded and MONEYVIEW carries an
    outcome-attributable row. KISSHT and PAISABOXX are written but **dropped at serve**.
  • SERVED / injected:    ``[RAM_FINCORP, CREDITSEA, GROMO]`` are injected **response-only** at
    serve time, joined with MONEYVIEW, and the four are ordered by three experiments.

Ordering (``order_no_source``) reproduces partner-recommender's three no_source experiments, but
the arm is decided by loan-scout's own deterministic SHA-256 hasher (``assigner.bucket``) instead
of an external user_service — so the *landing order* matches partner-recommender while the cohort
*mechanism* stays loan-scout-local:

  • MV↔RAM_FINCORP  (30% RAM-first)
  • RAM_FINCORP↔CREDITSEA (0% arm — kept for parity, effectively never fires)
  • CREDITSEA↔GROMO (30% swap of the tail)

Default / no arm → ``[MONEYVIEW, RAM_FINCORP, CREDITSEA, GROMO]``.
"""

from __future__ import annotations

from dataclasses import dataclass

from app import serve_status
from app.engine import assigner
from app.repositories.recommendation_repository import RecommendationRepository

NO_SOURCE_COHORT = "NO_SOURCE"

# Persisted no-source set (partner-recommender NO_SOURCE_PARTNER_ENABLED). flag==1 → written.
NO_SOURCE_PARTNER_ENABLED = {
    "MONEYVIEW": 1,
    "KISSHT": 1,        # written for the non-onboarded, but dropped at serve
    "PAISABOXX": 1,     # written, but never served (dropped for everyone)
    "GROMO": 0,
    "CREDITSEA": 0,
    "RAM_FINCORP": 0,
    "PREFR": 0,
    "HERO_FINCORP": 0,
    "FATAK_PAY": 0,
}

# At serve, a no-source-only user gets these dropped from the written set and the trio injected.
SERVE_DROPPED = frozenset({"KISSHT", "PAISABOXX"})
INJECTED = ("RAM_FINCORP", "CREDITSEA", "GROMO")

# Three no_source experiments (local hash; percentages mirror partner-recommender).
MV_RAM_SALT = "no_source_mv_ramfincorp"
MV_RAM_RAMFIRST_PCT = 30            # bucket < 30 → RAM_FINCORP served before MONEYVIEW
RAM_CS_SALT = "no_source_ramfincorp_creditsea"
RAM_CS_CSFIRST_PCT = 0             # 0% arm — kept for parity with partner-recommender (never fires)
CS_GROMO_SALT = "no_source_creditsea_gromo"
CS_GROMO_SWAP_PCT = 30             # bucket < 30 → GROMO served before CREDITSEA

DROPPED = SERVE_DROPPED           # back-compat alias (KISSHT / PAISABOXX never served)


@dataclass(frozen=True)
class NoSourceSlot:
    partner: str
    serve_priority: int
    variant: str            # RAM_FIRST | MV_FIRST | CS_SECOND — the ordering arm


def written_partners() -> list[str]:
    """The persisted no-source partner set (flag==1): [MONEYVIEW, KISSHT, PAISABOXX]."""
    return [p for p, on in NO_SOURCE_PARTNER_ENABLED.items() if on]


def _cs_gromo_tail(entity_id: int | str) -> list[str]:
    if assigner.bucket(entity_id, CS_GROMO_SALT) < CS_GROMO_SWAP_PCT:
        return ["GROMO", "CREDITSEA"]
    return ["CREDITSEA", "GROMO"]


def order_no_source(entity_id: int | str) -> tuple[list[str], str]:
    """Ordered served set [MONEYVIEW, RAM_FINCORP, CREDITSEA, GROMO] via the three experiments
    (mirrors partner-recommender's _order_no_source decision tree)."""
    if assigner.bucket(entity_id, MV_RAM_SALT) < MV_RAM_RAMFIRST_PCT:
        return ["RAM_FINCORP", "MONEYVIEW"] + _cs_gromo_tail(entity_id), "RAM_FIRST"
    if assigner.bucket(entity_id, RAM_CS_SALT) < RAM_CS_CSFIRST_PCT:   # 0% → never taken
        return ["MONEYVIEW", "CREDITSEA", "RAM_FINCORP", "GROMO"], "CS_SECOND"
    return ["MONEYVIEW", "RAM_FINCORP"] + _cs_gromo_tail(entity_id), "MV_FIRST"


def resolve(mobile: str, user_id: str | None = None) -> list[NoSourceSlot]:
    """Ordered SERVED no-source slots (response-only) for a non-onboarded user: MONEYVIEW plus the
    injected RAM_FINCORP / CREDITSEA / GROMO, ordered by the three experiments. KISSHT and PAISABOXX
    are never served. Entity for hashing = user_id when present else mobile (sticky either way)."""
    entity_id = user_id or mobile
    order, variant = order_no_source(entity_id)
    return [
        NoSourceSlot(partner=partner, serve_priority=i, variant=variant)
        for i, partner in enumerate(order, start=1)
    ]


# ── persist path (Track 2 write) ─────────────────────────────────────────────────
def _written_slot_dicts(mobile: str, user_id: str | None) -> list[dict]:
    """recommendations_summary rows for the WRITTEN no-source set [MONEYVIEW, KISSHT, PAISABOXX],
    shaped like the ones CascadeBuildService writes so the same reader/outcome path works. The
    ordering arm is stamped for the readout; KISSHT/PAISABOXX are written but dropped at serve."""
    _, variant = order_no_source(user_id or mobile)
    tags = {MV_RAM_SALT: variant}
    return [
        {
            "partner": partner,
            "lender": None,
            "attribute": None,
            "serve_priority": i,
            "cohort_id": NO_SOURCE_COHORT,
            "level_no": 0,
            "constituent_index": i,
            "experiment_tags": tags,
            "status": serve_status.SERVED,
        }
        for i, partner in enumerate(written_partners(), start=1)
    ]


async def onboard(
    repo: RecommendationRepository, mobile: str, user_id: str | None = None
) -> str:
    """Persist the WRITTEN no-source set for a non-onboarded user (Flow B).

    Idempotent and safe: skips anyone who already has rows, so it never clobbers a bureau cascade
    (or a prior no-source write). Returns ``"onboarded"`` or ``"skipped_existing"``. If a bureau
    dump later arrives, the recommend pipeline's atomic replace overwrites these rows."""
    if await repo.get_by_mobile(mobile):
        return "skipped_existing"
    await repo.replace_for_mobile(mobile, _written_slot_dicts(mobile, user_id))
    return "onboarded"


async def onboard_batch(
    repo: RecommendationRepository, pairs: list[tuple[str, str | None]]
) -> dict:
    """Onboard many (mobile, user_id) pairs; returns {onboarded, skipped} counts."""
    onboarded = skipped = 0
    for mobile, user_id in pairs:
        if await onboard(repo, mobile, user_id) == "onboarded":
            onboarded += 1
        else:
            skipped += 1
    return {"onboarded": onboarded, "skipped": skipped}


async def fetch_user_mobile_pairs(
    user_pool, last_user_id: int | None, batch_size: int
) -> list[tuple[str, str]]:
    """Cursor-paginated (mobile, user_id) from the users table (user DB slave). Empty when the
    user pool is unavailable. Mirrors partner-recommender's no_source_backfill._fetch_users_batch."""
    if user_pool is None:
        return []
    params: list = []
    where = ""
    if last_user_id is not None:
        params.append(last_user_id)
        where = f"WHERE user_id > ${len(params)}"
    params.append(batch_size)
    sql = f"""
        SELECT user_id, mobile
        FROM users
        {where}
        ORDER BY user_id
        LIMIT ${len(params)}
    """
    async with user_pool.acquire() as conn:
        rows = await conn.fetch(sql, *params)
    return [(str(r["mobile"]), str(r["user_id"]))
            for r in rows if r["user_id"] is not None and r["mobile"]]


async def onboard_from_user_db(
    repo: RecommendationRepository, user_pool, batch_size: int = 500
) -> dict:
    """Persist the no-source set for every user in the user DB (partner-recommender's no_source
    backfill). Pages the users table by user_id and onboards each (mobile, user_id) — idempotent,
    so users who already have a bureau or prior no-source cascade are skipped. Returns
    {onboarded, skipped, users}. No-op (zeros) when the user pool is unavailable."""
    onboarded = skipped = users = 0
    last_user_id: int | None = None
    while True:
        pairs = await fetch_user_mobile_pairs(user_pool, last_user_id, batch_size)
        if not pairs:
            break
        counts = await onboard_batch(repo, pairs)
        onboarded += counts["onboarded"]
        skipped += counts["skipped"]
        users += len(pairs)
        last_user_id = int(pairs[-1][1])   # advance cursor by the last user_id
    return {"onboarded": onboarded, "skipped": skipped, "users": users}
