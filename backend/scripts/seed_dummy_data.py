"""Dummy-data generator for local M4 testing (run against the loan_scout DB).

Populates a realistic slice so the measurement readout and shadow-diff have data:

  1. flips cascade_model -> cohort_level (so the engine writes)
  2. inserts eligibility_input for ~60 synthetic users
  3. runs the REAL build path per user (assign -> engine -> recommendations_summary,
     records experiment_allotments) — exactly what the admin build endpoint does
  4. stamps a per-cohort approval spread on recommendations_summary so approval
     rates differ (CONTROL ~40%, COHORT_1 ~58%, COHORT_2 ~48%) -> a real winner
  5. mutates a couple of users' live rows so shadow-diff shows added/reordered

Idempotent-ish: safe to re-run (builds replace rows; eligibility is append-only so
re-runs add duplicate eligibility rows — drop/recreate the DB for a clean slate).

    cd loan-scout && /path/to/venv/bin/python -m scripts.seed_dummy_data
"""

from __future__ import annotations

import asyncio
import hashlib

from app.clients.database import acquire_connection, close_pool, init_pool
from app.dependencies import _config_service
from app.repositories.eligibility_repository import EligibilityRepository
from app.repositories.experiment_repository import ExperimentRepository
from app.repositories.feature_flag_repository import FeatureFlagRepository
from app.repositories.propensity_config_repository import PropensityConfigRepository
from app.repositories.recommendation_repository import RecommendationRepository
from app.repositories.shadow_diff_repository import ShadowDiffRepository
from app.services.cascade_build_service import CascadeBuildService

N_USERS = 60
# Target approval rate per cohort (deterministic per-user coin below).
APPROVAL_RATE = {"CONTROL": 0.40, "COHORT_1": 0.58, "COHORT_2": 0.48}


def _bucket(key: str) -> int:
    return int(hashlib.sha256(key.encode()).hexdigest(), 16) % 100


def _users() -> list[tuple[str, str]]:
    # (user_id, mobile)
    return [(f"20{n:03d}", f"99900030{n:02d}") for n in range(1, N_USERS + 1)]


def _eligibility_rows(mobile: str) -> list[dict]:
    # Everyone is eligible across the stack; propensity varies so HIGH/LOW bands
    # (and thus L1 Prefr gating) differ across users.
    prop = 40 + _bucket(f"prop:{mobile}") % 55            # 40..94
    return [
        {"partner": "PREFR", "pq": "PQ1", "propensity": prop},
        {"partner": "MONEYVIEW", "pq": "PQ1"},
        {"partner": "KISSHT", "pq": "PQ2"},
        {"partner": "GROMO", "lenders": {"ZYPE": 1, "RAMFIN": 0},
         "lender_propensity": {"ZYPE": 80}},
    ]


def _service(conn) -> CascadeBuildService:
    return CascadeBuildService(
        flag_repo=FeatureFlagRepository(conn),
        config_service=_config_service(conn),
        eligibility_repo=EligibilityRepository(conn),
        experiment_repo=ExperimentRepository(conn),
        recommendation_repo=RecommendationRepository(conn),
        propensity_repo=PropensityConfigRepository(conn),
        shadow_diff_repo=ShadowDiffRepository(conn),
    )


async def main() -> None:
    await init_pool()
    users = _users()
    try:
        async with acquire_connection(purpose="seed") as conn:
            # 1. activate the new engine
            await conn.execute(
                "UPDATE cascade_feature_flags SET flag_value='cohort_level' "
                "WHERE flag_key='cascade_model'"
            )

            # 2. eligibility for each synthetic user
            for _, mobile in users:
                for payload in _eligibility_rows(mobile):
                    await conn.execute(
                        "INSERT INTO eligibility_input (mobile, source, payload) "
                        "VALUES ($1, 'dummy', $2)",
                        mobile, payload,
                    )

            # 3. real build per user
            svc = _service(conn)
            cohort_of: dict[str, str] = {}
            for user_id, mobile in users:
                res = await svc.build_for_mobile(mobile, user_id=user_id)
                if res.built:
                    cohort_of[mobile] = res.cohort_id

            # 4. stamp a per-cohort approval spread
            approved = 0
            for mobile, cohort in cohort_of.items():
                is_appr = _bucket(f"approve:{mobile}") < int(APPROVAL_RATE[cohort] * 100)
                await conn.execute(
                    "UPDATE recommendations_summary SET status=$2 WHERE mobile=$1",
                    mobile, "APPROVED" if is_appr else "REJECTED",
                )
                approved += 1 if is_appr else 0

            # 5. shadow-divergence demo: mutate two users' LIVE rows so a fresh
            #    engine build (shadow) differs from what's stored.
            demo = [m for _, m in users][:2]
            if demo:
                # user A: drop the last live slot -> shadow will show it as 'added'
                await conn.execute(
                    "DELETE FROM recommendations_summary WHERE mobile=$1 AND "
                    "serve_priority = (SELECT MAX(serve_priority) FROM "
                    "recommendations_summary WHERE mobile=$1)",
                    demo[0],
                )
            if len(demo) > 1:
                # user B: reverse serve_priority of the top two -> shadow 'reordered'
                await conn.execute(
                    """
                    WITH top2 AS (
                        SELECT ctid, serve_priority,
                               ROW_NUMBER() OVER (ORDER BY serve_priority) AS rn,
                               COUNT(*) OVER () AS n
                        FROM recommendations_summary WHERE mobile=$1
                    )
                    UPDATE recommendations_summary r
                    SET serve_priority = CASE WHEN t.rn = 1 THEN 2 ELSE 1 END
                    FROM top2 t
                    WHERE r.ctid = t.ctid AND t.n >= 2 AND t.rn <= 2
                    """,
                    demo[1],
                )

            # summary
            reco = await conn.fetchval("SELECT COUNT(*) FROM recommendations_summary")
            served_users = await conn.fetchval(
                "SELECT COUNT(DISTINCT mobile) FROM recommendations_summary"
            )
            dist = await conn.fetch(
                "SELECT cohort_id, COUNT(DISTINCT mobile) AS users, COUNT(*) AS rows "
                "FROM recommendations_summary GROUP BY cohort_id ORDER BY cohort_id"
            )
            print(f"built users:        {len(cohort_of)}")
            print(f"served users:       {served_users}")
            print(f"recommendation rows:{reco}")
            print(f"approved (stamped): {approved}")
            print("per-cohort distribution:")
            for row in dist:
                print(f"  {row['cohort_id']:<10} users={row['users']:<4} rows={row['rows']}")
            print(f"shadow-demo users:  {demo}")
    finally:
        await close_pool()


if __name__ == "__main__":
    asyncio.run(main())
