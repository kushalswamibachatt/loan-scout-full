"""Measurement readout (§M4) — manual approval-rate comparison across an experiment.

Triggered on demand: given an experiment, group its cohorts, compute each arm's
per-user approval rate from recommendations_summary, compare every arm against the
control (baseline) arm, and surface the winner (highest approval rate). The engine
never runs here — this reads already-served, already-attributed output.
"""

from __future__ import annotations

from app import serve_status
from app.exceptions import NotFoundError
from app.models.measurement import CohortOutcome, MeasurementReadout
from app.repositories.measurement_repository import MeasurementRepository
from app.services.config_service import ConfigService

# What counts as a "success" for approval rate. Overridable per call via the
# endpoint's success_status query param (e.g. ["APPROVED", "DISBURSED"]).
DEFAULT_SUCCESS_STATUSES = serve_status.DEFAULT_SUCCESS


def _rate(approved: int, served: int) -> float:
    return round(approved / served, 4) if served else 0.0


class MeasurementService:
    def __init__(self, config_service: ConfigService, repo: MeasurementRepository) -> None:
        self._config = config_service
        self._repo = repo

    async def readout(
        self, experiment: str, success_statuses: list[str] | None = None
    ) -> MeasurementReadout:
        """Readout for either grain. A cohort experiment (arms in cascade_cohorts)
        and a level-grain experiment (variants in cascade_level_experiments) share
        the same shape — arms compared to a control on approval rate — so one
        endpoint serves both. Cohort arms group by ``cohort_id``; level variants
        group by the ``experiment_tags`` stamped on each served row.
        """
        statuses = success_statuses or DEFAULT_SUCCESS_STATUSES
        config = await self._config.load()

        arms = config.experiments().get(experiment)
        if arms:
            control_id = next((a.cohort_id for a in arms if a.is_control == 1), None)
            counts = await self._repo.approval_by_cohort([a.cohort_id for a in arms], statuses)
            return self._assemble(experiment, statuses, [a.cohort_id for a in arms],
                                  control_id, counts)

        variants = _level_variants_for(config, experiment)
        if variants:
            control_id = next((v.variant_id for v in variants if v.is_control == 1), None)
            counts = await self._repo.approval_by_level_variant(experiment, statuses)
            return self._assemble(experiment, statuses, [v.variant_id for v in variants],
                                  control_id, counts)

        raise NotFoundError(f"No active experiment '{experiment}'")

    @staticmethod
    def _assemble(
        experiment: str, statuses: list[str], arm_ids: list[str],
        control_id: str | None, counts: dict[str, tuple[int, int]],
    ) -> MeasurementReadout:
        """Compare every arm against the control on approval rate; pick the winner.
        Arm ids are cohort_ids (cohort grain) or variant_ids (level grain) — the math
        is identical, so both grains reuse this. ``counts`` = {arm_id: (served, approved)}.
        """
        control_served, control_approved = counts.get(control_id, (0, 0)) if control_id else (0, 0)
        control_rate = _rate(control_approved, control_served)

        # winner = highest approval rate among arms that actually served users,
        # tie-broken by larger sample (more served) for stability.
        winner_id: str | None = None
        winner_key = (-1.0, -1)
        outcomes: list[CohortOutcome] = []
        for arm_id in arm_ids:
            served, approved = counts.get(arm_id, (0, 0))
            rate = _rate(approved, served)
            is_control = arm_id == control_id
            lift = None if (is_control or control_id is None) else round(rate - control_rate, 4)
            outcomes.append(CohortOutcome(
                cohort_id=arm_id, is_control=is_control,
                served=served, approved=approved, approval_rate=rate, lift_vs_control=lift,
            ))
            if served > 0 and (rate, served) > winner_key:
                winner_key = (rate, served)
                winner_id = arm_id

        outcomes = [
            CohortOutcome(
                cohort_id=o.cohort_id, is_control=o.is_control, served=o.served,
                approved=o.approved, approval_rate=o.approval_rate,
                lift_vs_control=o.lift_vs_control, is_winner=(o.cohort_id == winner_id),
            )
            for o in outcomes
        ]
        outcomes.sort(key=lambda o: (-o.approval_rate, o.cohort_id))

        return MeasurementReadout(
            experiment=experiment,
            success_statuses=statuses,
            control_cohort_id=control_id,
            winner_cohort_id=winner_id,
            cohorts=outcomes,
        )


def _level_variants_for(config, experiment: str) -> list:
    """Active variants of the level-grain experiment named ``experiment``, across all
    cohorts/levels (deduped by variant_id). Empty when no such level experiment exists.
    """
    found: dict[str, object] = {}
    for variants in config.level_experiments.values():
        for v in variants:
            if v.experiment_name == experiment and v.is_active == 1:
                found.setdefault(v.variant_id, v)
    return list(found.values())
