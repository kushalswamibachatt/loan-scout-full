"""Build orchestrator (§8 flow, steps 0–7) — flag → assign → context → engine → write.

One call = one user's cascade rebuilt:

    0. GATE      cascade_model flag != 'cohort_level' → dormant, skip (M6 kill switch)
    0b. ROLLOUT  even when ON, only a rolling % of users are served (M5/M6 ramp)
    1. CONFIG    load + validate snapshot; ERROR issues abort the build
    2. ASSIGN    hash entity into the single active experiment's cohort (A1);
                 record the allotment (first write wins)
    3. CONTEXT   eligibility_input history → EligibilityContext
    4. ENGINE    gate → split → emit → compact serve_priority
    5. WRITE     atomically replace recommendations_summary rows for the mobile

Entity id for hashing: user_id when present, else mobile (documented assumption —
the no-user_id case is open question §15; mobile keeps assignment sticky for
pre-signup users).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app import serve_status
from app.engine import (
    assigner,
    context_builder,
    engine,
    legacy_parity,
    level_experiment,
    shadow_diff,
)
from app.repositories.eligibility_repository import EligibilityRepository
from app.repositories.experiment_repository import ExperimentRepository
from app.repositories.feature_flag_repository import FeatureFlagRepository
from app.repositories.priority_rule_repository import PriorityRuleRepository
from app.repositories.propensity_config_repository import PropensityConfigRepository
from app.repositories.recommendation_repository import RecommendationRepository
from app.repositories.shadow_diff_repository import ShadowDiffRepository
from app.services.config_service import ConfigService

logger = logging.getLogger(__name__)

CASCADE_MODEL_FLAG = "cascade_model"
MODEL_ACTIVE = "cohort_level"
# When set, the named cohort serves via the legacy PriorityResolver (CONTROL parity)
# instead of the cohort/level/constituent engine. Empty/absent = off.
LEGACY_PARITY_FLAG = "legacy_parity_cohort"
# Gradual rollout (M5/M6): % of users the active model actually serves. Its OWN salt
# makes the rollout bucket independent of cohort assignment, and because inclusion is
# "bucket < pct", raising the % only ADDS users — nobody already live is dropped.
# Missing/blank flag = 100 (full rollout) so turning the model on without setting a
# percentage keeps the pre-rollout all-or-nothing behaviour.
ROLLOUT_PCT_FLAG = "cascade_rollout_pct"
ROLLOUT_SALT = "cascade_rollout"


def _offer_expiry_by_partner(rows) -> dict[str, str]:
    """Newest-per-partner max offer-expiry date (ISO) from eligibility payloads.

    Only papq offers carry expiry (``offer_expiry_dates``: list of ISO dates, or a scalar
    ``max_offer_expiry_date``); bureau rows have none. Stamped into each served slot's
    ``meta.max_offer_expiry_date`` so the stale-expiry sweep can retire the slot once its
    last offer lapses — the cascade analogue of partner-recommender's offer expiry. Uses the
    newest row per partner (rows are newest-first) so it honours eligibility newest-wins."""
    out: dict[str, str] = {}
    seen: set[str] = set()
    for row in rows:
        payload = getattr(row, "payload", None) or {}
        partner = payload.get("partner")
        if not partner:
            continue
        partner = str(partner).upper()
        if partner in seen:
            continue
        seen.add(partner)  # newest row governs this partner's expiry
        dates = payload.get("offer_expiry_dates")
        cand: str | None = None
        if isinstance(dates, (list, tuple)):
            iso = [str(d) for d in dates if d]
            cand = max(iso) if iso else None
        elif isinstance(dates, str) and dates.strip():
            cand = dates.strip()
        if not cand and payload.get("max_offer_expiry_date"):
            cand = str(payload["max_offer_expiry_date"]).strip()
        if cand:
            out[partner] = cand
    return out


@dataclass(frozen=True)
class BuildResult:
    mobile: str
    built: bool
    reason: str | None = None            # set when built is False
    experiment: str | None = None
    cohort_id: str | None = None
    bucket: int | None = None
    slots: list[engine.ResolvedSlot] = field(default_factory=list)


@dataclass(frozen=True)
class ShadowResult:
    mobile: str
    ran: bool
    reason: str | None = None            # set when ran is False
    experiment: str | None = None
    cohort_id: str | None = None
    diff: shadow_diff.ShadowDiff | None = None


class CascadeBuildService:
    def __init__(
        self,
        flag_repo: FeatureFlagRepository,
        config_service: ConfigService,
        eligibility_repo: EligibilityRepository,
        experiment_repo: ExperimentRepository,
        recommendation_repo: RecommendationRepository,
        propensity_repo: PropensityConfigRepository,
        shadow_diff_repo: ShadowDiffRepository | None = None,
        priority_rule_repo: PriorityRuleRepository | None = None,
    ) -> None:
        self._flags = flag_repo
        self._config = config_service
        self._eligibility = eligibility_repo
        self._experiments = experiment_repo
        self._recommendations = recommendation_repo
        self._propensity = propensity_repo
        self._shadow_diffs = shadow_diff_repo
        self._priority_rules = priority_rule_repo

    async def build_for_mobile(self, mobile: str, user_id: str | None = None) -> BuildResult:
        # 0. kill switch — dormant unless explicitly flipped to the new model
        flag = await self._flags.get(CASCADE_MODEL_FLAG)
        model = flag.flag_value if flag else "flat"
        if model != MODEL_ACTIVE:
            return BuildResult(mobile=mobile, built=False, reason=f"dormant (cascade_model={model})")

        # 0b. gradual rollout (M5/M6) — even with the model ON, only a rolling % of
        # users are served by the new service; the rest are left to the legacy system
        # (we simply don't build for them). The rollout bucket uses its own salt so it
        # is independent of cohort assignment, and raising the % never drops a user.
        entity_id = user_id or mobile
        rollout_pct = await self._rollout_pct()
        if assigner.bucket(entity_id, ROLLOUT_SALT) >= rollout_pct:
            return BuildResult(mobile=mobile, built=False,
                               reason=f"not in rollout (cascade_rollout_pct={rollout_pct})")

        # 1. config snapshot — refuse to build on ERROR-level issues
        config = await self._config.load()
        errors = [i for i in config.validate() if i.severity == "ERROR"]
        if errors:
            logger.error(
                "build: config has ERROR issues — aborting",
                extra={"mobile": mobile, "issues": [i.message for i in errors]},
            )
            return BuildResult(mobile=mobile, built=False,
                               reason=f"config errors: {'; '.join(i.message for i in errors)}")

        # 2. cohort assignment (single active experiment per A1 — guaranteed above)
        experiment_name, arms = config.single_experiment()
        assignment = assigner.assign(entity_id, experiment_name, arms)
        if assignment is None:
            return BuildResult(mobile=mobile, built=False, reason="no active cohorts to assign")
        await self._experiments.record(
            user_id=str(entity_id),
            experiment_name=experiment_name,
            cohort_id=assignment.cohort_id,
            bucket=assignment.bucket,
        )

        # 2b. level-grain experiment allotments (overlapping experiments) — each
        # level experiment logs under its OWN name/salt for independent readout.
        level_allotments = level_experiment.allotments_for(config, assignment.cohort_id, entity_id)
        for a in level_allotments:
            await self._experiments.record(
                user_id=str(entity_id),
                experiment_name=a.experiment_name,
                cohort_id=a.variant_id,
                bucket=a.bucket,
            )
        # Stamp the user's level-experiment memberships onto every served row so the
        # readout can group by variant with no allotment↔outcome join — the same
        # attribution trick cohort_id uses. {experiment_name: variant_id}; {} if none.
        experiment_tags = {a.experiment_name: a.variant_id for a in level_allotments}

        # 3. eligibility context — propensity_config drives score→band classification
        rows = await self._eligibility.list_by_mobile(mobile)
        prop_config = await self._propensity.get_active()
        thresholds = prop_config.thresholds if prop_config else None
        ctx = context_builder.build(rows, thresholds)

        # 4. build the cascade — CONTROL parity cohort serves via the legacy
        #    PriorityResolver so it mirrors production; all others use the engine.
        parity_slots = await self._maybe_parity(assignment.cohort_id, rows, mobile, user_id)
        if parity_slots is not None:
            slots = parity_slots
        else:
            slots = engine.build(assignment.cohort_id, config, ctx, entity_id)

        # 5. persist (atomic replace — empty build clears stale rows too).
        #    Carry each partner's offer-expiry (papq) into meta so the stale-expiry sweep
        #    can retire the slot when its last offer lapses.
        expiry_by_partner = _offer_expiry_by_partner(rows)
        await self._recommendations.replace_for_mobile(
            mobile,
            [
                {
                    "partner": s.partner,
                    "lender": s.lender,
                    "attribute": s.attribute,
                    "serve_priority": s.serve_priority,
                    "cohort_id": s.cohort_id,
                    "level_no": s.level_no,
                    "constituent_index": s.constituent_index,
                    "experiment_tags": experiment_tags,
                    "status": serve_status.SERVED,   # initial state; downstream outcome events advance it
                    "meta": ({"max_offer_expiry_date": expiry_by_partner[s.partner.upper()]}
                             if s.partner and s.partner.upper() in expiry_by_partner else {}),
                }
                for s in slots
            ],
        )
        logger.info(
            "build: cascade written",
            extra={"mobile": mobile, "cohort_id": assignment.cohort_id,
                   "experiment": experiment_name, "slots": len(slots)},
        )
        return BuildResult(
            mobile=mobile,
            built=True,
            experiment=experiment_name,
            cohort_id=assignment.cohort_id,
            bucket=assignment.bucket,
            slots=slots,
        )

    async def _rollout_pct(self) -> int:
        """Gradual-rollout percentage in [0, 100] for the active model. Missing, blank
        or non-numeric flag → 100 (full rollout), so enabling the model without setting
        a percentage preserves the pre-rollout behaviour. pct=0 serves nobody."""
        flag = await self._flags.get(ROLLOUT_PCT_FLAG)
        if not flag or not flag.flag_value:
            return 100
        try:
            return max(0, min(100, int(flag.flag_value)))
        except ValueError:
            return 100

    async def _maybe_parity(
        self, cohort_id: str, rows, mobile: str, user_id: str | None
    ) -> list[engine.ResolvedSlot] | None:
        """If cohort_id is the configured legacy-parity cohort, order the user's
        active partners with the ported PriorityResolver and return flat slots
        (level_no=0). Returns None when parity is off / not this cohort — the caller
        then uses the normal engine. Backward compatible: no flag => always None."""
        if self._priority_rules is None:
            return None
        flag = await self._flags.get(LEGACY_PARITY_FLAG)
        parity_cohort = flag.flag_value if flag and flag.flag_value else None
        if not parity_cohort or parity_cohort != cohort_id:
            return None

        rules = await self._priority_rules.list_active()
        partner_rows = legacy_parity.rows_from_eligibility(rows)
        uid = int(user_id) if (user_id and str(user_id).isdigit()) else None
        ordered = legacy_parity.LegacyParityResolver(rules).resolve(partner_rows, mobile, uid)
        logger.info(
            "build: served via legacy parity (CONTROL)",
            extra={"mobile": mobile, "cohort_id": cohort_id, "partners": len(ordered)},
        )
        return [
            engine.ResolvedSlot(
                serve_priority=r["effective_priority"],
                cohort_id=cohort_id,
                level_no=0,                     # flat — no configured level in parity mode
                constituent_index=r["effective_priority"],
                partner=r["partner"],
                lender=None,
                attribute=None,
            )
            for r in ordered
        ]

    async def shadow_diff_for_mobile(
        self, mobile: str, user_id: str | None = None
    ) -> ShadowResult:
        """M4 parity — compute what the new engine WOULD serve and diff it against
        the live recommendations_summary rows, without gating on the kill switch and
        without writing. The whole point is to compare *before* flipping to
        cohort_level, so this deliberately ignores the cascade_model flag and never
        records an allotment (shadow assignment must not pollute the audit table).
        """
        config = await self._config.load()
        errors = [i for i in config.validate() if i.severity == "ERROR"]
        if errors:
            return ShadowResult(mobile=mobile, ran=False,
                                reason=f"config errors: {'; '.join(i.message for i in errors)}")

        experiment_name, arms = config.single_experiment()   # non-None: validate passed
        entity_id = user_id or mobile
        assignment = assigner.assign(entity_id, experiment_name, arms)
        if assignment is None:
            return ShadowResult(mobile=mobile, ran=False, reason="no active cohorts to assign")

        rows = await self._eligibility.list_by_mobile(mobile)
        prop_config = await self._propensity.get_active()
        thresholds = prop_config.thresholds if prop_config else None
        ctx = context_builder.build(rows, thresholds)
        shadow_slots = engine.build(assignment.cohort_id, config, ctx, entity_id)

        live_rows = await self._recommendations.get_by_mobile(mobile)
        d = shadow_diff.diff(live_rows, shadow_slots)

        if self._shadow_diffs is not None:
            await self._shadow_diffs.record(
                mobile=mobile, experiment=experiment_name,
                cohort_id=assignment.cohort_id, diff=d,
            )
        logger.info(
            "shadow: diff computed",
            extra={"mobile": mobile, "cohort_id": assignment.cohort_id,
                   "identical": d.identical, "added": len(d.added),
                   "removed": len(d.removed), "reordered": len(d.reordered)},
        )
        return ShadowResult(
            mobile=mobile, ran=True, experiment=experiment_name,
            cohort_id=assignment.cohort_id, diff=d,
        )
