"""Partner-integrations (PI) serve-time gating — ported from partner-recommender.

Three read-only lookups against the PI DB, applied at serve time so a partner that already
rejected the user (or a stuck PREFR application) is never surfaced:

  • ``rejected_partners``          — loan_details: latest loan_status per partner is a rejection.
  • ``has_prefr_stuck_application``— loan_onboarding_details: PREFR stuck in eligibility-processed.
  • ``current_best_partner_mapping``— recommended_partner_mapping: mapping fallback when nothing
                                       else survives.

All functions no-op safely when ``pi_pool`` is None (PI_DB unset / unreachable): gating returns
"nothing rejected", the fallback returns None. The user_id is required — gating is keyed on it —
so callers pass None (skip) when they don't have one.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# Canonical PI rejection statuses (the INELIGIBLITY typo is canonical in the PI codebase).
LOAN_REJECTION_STATUSES = frozenset({
    "REJECTED_DUE_TO_INELIGIBLITY",
    "REJECTED_DUE_TO_APPLICATION_FAILURE",
})


def _as_int(user_id) -> int | None:
    try:
        return int(str(user_id).strip())
    except (TypeError, ValueError):
        return None


async def rejected_partners(pi_pool, user_id, partners: list[str]) -> set[str]:
    """Partners whose latest loan application for this user is a rejection. Empty set when the PI
    pool is unavailable, user_id is missing/non-numeric, or there are no partners to check."""
    uid = _as_int(user_id)
    if pi_pool is None or uid is None or not partners:
        return set()
    try:
        async with pi_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT DISTINCT ON (partner) partner, loan_status
                FROM loan_details
                WHERE user_id = $1
                  AND partner = ANY($2::text[])
                ORDER BY partner, created_at DESC
                """,
                uid, partners,
            )
        return {r["partner"] for r in rows if r["loan_status"] in LOAN_REJECTION_STATUSES}
    except Exception as exc:  # noqa: BLE001 — gating must never break serving
        logger.error("pi_gating.rejected_partners failed — serving ungated",
                     extra={"user_id": uid, "error": str(exc)})
        return set()


async def has_prefr_stuck_application(pi_pool, user_id) -> bool:
    """True if the user has a PREFR application stuck in an eligibility-processed state
    (TENTATIVE_APPROVED > 3 days, or ELIGIBLE/TENTATIVE_TO_ELIGIBLE > 14 days)."""
    uid = _as_int(user_id)
    if pi_pool is None or uid is None:
        return False
    try:
        async with pi_pool.acquire() as conn:
            result = await conn.fetchval(
                """
                SELECT 1
                FROM loan_onboarding_details
                WHERE user_id = $1
                  AND partner = 'PREFR'
                  AND internal_status = 'ELIGIBILITY_PROCESSED'
                  AND (
                    (
                      check_eligibility_status = 'ELIGIBILITY_CHECK_COMPLETED_AND_TENTATIVE_APPROVED'
                      AND COALESCE(check_eligibility_succeeded_at, updated_at)
                          < NOW() - INTERVAL '3 days'
                    )
                    OR
                    (
                      check_eligibility_status IN (
                        'ELIGIBILITY_CHECK_COMPLETED_AND_ELIGIBLE',
                        'ELIGIBILITY_CHECK_COMPLETED_AND_TENTATIVE_TO_ELIGIBLE'
                      )
                      AND COALESCE(check_eligibility_succeeded_at, updated_at)
                          < NOW() - INTERVAL '14 days'
                    )
                  )
                LIMIT 1
                """,
                uid,
            )
        return result is not None
    except Exception as exc:  # noqa: BLE001
        logger.error("pi_gating.has_prefr_stuck_application failed — not suppressing PREFR",
                     extra={"user_id": uid, "error": str(exc)})
        return False


async def current_best_partner_mapping(pi_pool, user_id) -> str | None:
    """The PI-mapped current_best_partner for a user (mapping fallback), or None."""
    uid = _as_int(user_id)
    if pi_pool is None or uid is None:
        return None
    try:
        async with pi_pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT current_best_partner FROM recommended_partner_mapping WHERE user_id = $1",
                uid,
            )
    except Exception as exc:  # noqa: BLE001
        logger.error("pi_gating.current_best_partner_mapping failed",
                     extra={"user_id": uid, "error": str(exc)})
        return None


async def apply_gating(pi_pool, user_id, partners: list[str]) -> set[str]:
    """Return the set of partners to DROP for this user: rejections + PREFR-when-stuck. Applied to
    the partner names of the serveable rows. Empty when PI is unavailable / no user_id."""
    drop = await rejected_partners(pi_pool, user_id, partners)
    if "PREFR" in partners and "PREFR" not in drop:
        if await has_prefr_stuck_application(pi_pool, user_id):
            drop = drop | {"PREFR"}
    return drop
