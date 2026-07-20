"""Retroactive pincode re-check — port of partner-recommender's POST /backfill/pincode.

For a partner and one or more sources, re-run the pincode gate against the users who are
currently ELIGIBLE for that partner and drop the ones that now fail. Each failing user gets:

  1. an ``{eligible: false, ineligible_reason: 'pincode - historic'}`` eligibility_input row
     for the partner (newest row wins in the context builder → excluded on any future build),
  2. an immediate ``INELIGIBLE`` retraction of the partner's served row in
     recommendations_summary (partner-recommender marks the summary row INELIGIBLE) — this
     takes effect at once, independent of the cascade kill switch / rollout, and
  3. a best-effort ``build_for_mobile`` to recompact serve_priority when the cascade is live
     for that user (a no-op under the kill switch; step 2 has already retracted the slot).

Pincode source per bureau source:
  soft_pull : parse the latest raw_report XML for the user's user_id (softpull_builder.build_for_user)
  scrub/papq: read RPT_ADDRESS.txt for pincode_inserted_at (pincode.load_rpt_address_pincodes)
"""

from __future__ import annotations

import asyncio
import logging

from app.clients import database
from app.clients.database import acquire_connection
from app.repositories.eligibility_repository import EligibilityRepository
from app.repositories.recommendation_repository import RecommendationRepository
from app.services.eligibility import pincode as pincode_svc
from app.services.features import softpull_builder
from app.services.recommend_pipeline import _build_service

logger = logging.getLogger(__name__)

VALID_SOURCES = {"soft_pull", "scrub", "papq"}


async def _soft_pull_pincodes(mobiles: list[str]) -> dict[str, set]:
    """mobile → {pincode} for soft_pull users, via their stamped user_id + raw_report XML.

    Needs user_id (from eligibility_input.payload — run the user-id backfill first if
    missing). Mobiles without a user_id yield no pincodes and are counted as no_pincode_data.
    """
    # raw_report is in the bureau DB (separate database) → read via the bureau pool.
    pool = database.get_bureau_pool()
    out: dict[str, set] = {}
    async with acquire_connection(purpose="pincode_backfill.userid") as conn:
        elig_repo = EligibilityRepository(conn)
        pairs = [(m, await elig_repo.latest_user_id(m)) for m in mobiles]
    for mobile, user_id in pairs:
        if not user_id:
            continue
        try:
            master = await softpull_builder.build_for_user(user_id, pool)
        except Exception as exc:  # noqa: BLE001 — one bad report must not stop the sweep
            logger.warning("pincode_backfill: build_for_user failed",
                           extra={"mobile": mobile, "user_id": user_id, "error": str(exc)})
            continue
        if master is not None and not master.empty and "pincodes" in master.columns:
            pins = master.iloc[0]["pincodes"]
            if isinstance(pins, set) and pins:
                out[mobile] = pins
    return out


async def run(
    job_id: str, *, partner: str, sources: list[str],
    pincode_inserted_at: str | None = None, progress_cb=None,
) -> dict:
    partner = partner.strip().upper()
    bad = [s for s in sources if s not in VALID_SOURCES]
    if bad:
        raise ValueError(f"invalid sources {bad}; allowed: {sorted(VALID_SOURCES)}")

    logger.info("pincode_backfill: start",
                extra={"job_id": job_id, "partner": partner, "sources": sources,
                       "pincode_inserted_at": pincode_inserted_at})
    if progress_cb:
        await progress_cb(5, "loading pincode config")

    try:
        checker = pincode_svc.make_pincode_checker(pincode_svc.build_pincode_config())
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"pincode config unavailable: {exc}") from exc

    stats = {"checked": 0, "no_pincode_data": 0, "failed_pincode": 0,
             "retracted": 0, "rebuilt": 0}

    for i, source in enumerate(sources):
        if progress_cb:
            await progress_cb(min(90, 10 + i * 25), f"source={source}")

        async with acquire_connection(purpose="pincode_backfill.mobiles") as conn:
            mobiles = await EligibilityRepository(conn).eligible_mobiles_for_partner(
                partner, [source])
        if not mobiles:
            logger.info("pincode_backfill: no eligible mobiles",
                        extra={"job_id": job_id, "partner": partner, "source": source})
            continue

        if source == "soft_pull":
            mobile_pins = await _soft_pull_pincodes(mobiles)
        else:
            if not pincode_inserted_at:
                raise ValueError(f"source={source} needs pincode_inserted_at (RPT_ADDRESS date)")
            rpt = await asyncio.to_thread(
                pincode_svc.load_rpt_address_pincodes, pincode_inserted_at, set(mobiles))
            mobile_pins = {m: rpt.get(m, set()) for m in mobiles}

        failing = []
        for mobile in mobiles:
            stats["checked"] += 1
            pins = mobile_pins.get(mobile) or set()
            if not pins:
                stats["no_pincode_data"] += 1
                continue
            if checker(pins, partner) == 0:
                failing.append(mobile)
                stats["failed_pincode"] += 1

        # Drop failing users: (1) append an ineligible eligibility row for future builds,
        # (2) retract the served slot immediately (kill-switch-independent), (3) best-effort
        # rebuild to recompact serve_priority when the cascade is live for the user.
        for mobile in failing:
            async with acquire_connection(purpose="pincode_backfill.drop") as conn:
                await EligibilityRepository(conn).insert(
                    mobile=mobile, source=source,
                    payload={"partner": partner, "eligible": False,
                             "ineligible_reason": "pincode - historic"})
                retracted = await RecommendationRepository(conn).mark_partner_ineligible(
                    mobile=mobile, partner=partner, reason="pincode - historic")
                stats["retracted"] += retracted
                outcome = await _build_service(conn).build_for_mobile(mobile)
            if outcome.built:
                stats["rebuilt"] += 1

        logger.info("pincode_backfill: source done",
                    extra={"job_id": job_id, "source": source, **stats})

    logger.info("pincode_backfill: done", extra={"job_id": job_id, "partner": partner, **stats})
    return {"partner": partner, **stats}
