"""Config write service (Milestone A — manager self-service).

The whole point of the cascade architecture is to take the SDE out of the loop: a
manager edits config (cohorts, levels, constituents, splits, experiments, control
baseline) instead of asking for a code change. This service is the safe write path.

Safety guarantee — validate-before-commit:
    open transaction
      apply every operation
      reload the full config snapshot
      run CascadeConfig.validate()
      any ERROR  -> raise ConfigValidationError -> transaction ROLLS BACK
      no ERROR   -> commit; return WARN-level issues
So a manager can never push a config that would break serving (bad weight sums,
missing attributes, duplicate identities, >1 active experiment, etc.). Coupled
changes (add a cohort AND rebalance weights) go in one batch and are judged as a
whole — which granular per-row endpoints could not do atomically.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.engine.cascade_config import ConfigIssue
from app.exceptions import AppError, ConfigValidationError
from app.repositories.cohort_repository import CohortRepository
from app.repositories.constituent_repository import ConstituentRepository
from app.repositories.level_experiment_repository import LevelExperimentRepository
from app.repositories.level_repository import LevelRepository
from app.services.config_service import ConfigService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ApplyResult:
    applied: int
    warnings: list[ConfigIssue] = field(default_factory=list)


def _flag(value: bool | None) -> int | None:
    return None if value is None else (1 if value else 0)


class ConfigAdminService:
    def __init__(
        self,
        conn,
        config_service: ConfigService,
        cohort_repo: CohortRepository,
        level_repo: LevelRepository,
        constituent_repo: ConstituentRepository,
        level_experiment_repo: LevelExperimentRepository,
    ) -> None:
        self._conn = conn
        self._config = config_service
        self._cohorts = cohort_repo
        self._levels = level_repo
        self._constituents = constituent_repo
        self._level_experiments = level_experiment_repo

    async def apply(self, operations) -> ApplyResult:
        async with self._conn.transaction():
            for op in operations:
                await self._dispatch(op)

            config = await self._config.load()
            issues = config.validate()
            errors = [i for i in issues if i.severity == "ERROR"]
            if errors:
                # raising inside the transaction rolls every mutation back
                logger.info(
                    "config.apply rejected — would be invalid",
                    extra={"ops": len(operations), "errors": [i.message for i in errors]},
                )
                raise ConfigValidationError(errors)

            warnings = [i for i in issues if i.severity == "WARN"]

        logger.info(
            "config.apply committed",
            extra={"ops": len(operations), "warnings": len(warnings)},
        )
        return ApplyResult(applied=len(operations), warnings=warnings)

    # ── dispatch ──────────────────────────────────────────────────────────────
    async def _dispatch(self, op) -> None:
        handler = getattr(self, f"_op_{op.op}", None)
        if handler is None:
            raise AppError(
                f"unknown config op '{op.op}'", code="BAD_REQUEST", status_code=400
            )
        await handler(op)

    @staticmethod
    def _require(op, *names) -> None:
        missing = [n for n in names if getattr(op, n) is None]
        if missing:
            raise AppError(
                f"op '{op.op}' requires: {', '.join(missing)}",
                code="BAD_REQUEST", status_code=400,
            )

    # ── cohorts ───────────────────────────────────────────────────────────────
    async def _op_create_cohort(self, op) -> None:
        self._require(op, "cohort_id", "experiment_name", "weight")
        await self._cohorts.insert(
            cohort_id=op.cohort_id, experiment_name=op.experiment_name,
            weight=op.weight, is_control=_flag(op.is_control) or 0,
            label=op.label, notes=op.notes,
        )

    async def _op_update_cohort(self, op) -> None:
        self._require(op, "cohort_id")
        fields: dict = {}
        if op.weight is not None:
            fields["weight"] = op.weight
        if op.label is not None:
            fields["label"] = op.label
        if op.notes is not None:
            fields["notes"] = op.notes
        if op.is_control is not None:
            fields["is_control"] = _flag(op.is_control)
        if op.is_active is not None:
            fields["is_active"] = _flag(op.is_active)
        await self._cohorts.update(op.cohort_id, fields)

    async def _op_retire_cohort(self, op) -> None:
        self._require(op, "cohort_id")
        await self._cohorts.update(op.cohort_id, {"is_active": 0})

    async def _op_set_control(self, op) -> None:
        """Move the baseline: clear is_control on the experiment, set it on one arm."""
        self._require(op, "experiment_name", "cohort_id")
        await self._cohorts.clear_control(op.experiment_name)
        await self._cohorts.update(op.cohort_id, {"is_control": 1})

    # ── levels ────────────────────────────────────────────────────────────────
    async def _op_add_level(self, op) -> None:
        self._require(op, "cohort_id", "level_no", "split_type")
        await self._levels.insert(
            cohort_id=op.cohort_id, level_no=op.level_no, split_type=op.split_type,
            split_config=op.split_config or {}, advance_condition=op.advance_condition or {},
            max_constituents=op.max_constituents,
        )

    async def _op_update_level(self, op) -> None:
        self._require(op, "cohort_id", "level_no")
        fields: dict = {}
        if op.split_type is not None:
            fields["split_type"] = op.split_type
        if op.split_config is not None:
            fields["split_config"] = op.split_config
        if op.advance_condition is not None:
            fields["advance_condition"] = op.advance_condition
        if op.max_constituents is not None:
            fields["max_constituents"] = op.max_constituents
        if op.is_active is not None:
            fields["is_active"] = _flag(op.is_active)
        await self._levels.update(op.cohort_id, op.level_no, fields)

    async def _op_remove_level(self, op) -> None:
        self._require(op, "cohort_id", "level_no")
        await self._levels.update(op.cohort_id, op.level_no, {"is_active": 0})

    # ── constituents ──────────────────────────────────────────────────────────
    async def _op_add_constituent(self, op) -> None:
        self._require(op, "cohort_id", "level_no", "partner")
        index = op.constituent_index
        if index is None:
            index = await self._constituents.max_index(op.cohort_id, op.level_no) + 1
        await self._constituents.insert(
            cohort_id=op.cohort_id, level_no=op.level_no, constituent_index=index,
            partner=op.partner, lender=op.lender, attribute=op.attribute,
            propensity_band=op.propensity_band, weight=op.weight, gate_spec=op.gate_spec or {},
        )

    async def _op_update_constituent(self, op) -> None:
        self._require(op, "cohort_id", "level_no", "constituent_index")
        fields: dict = {}
        for col in ("partner", "lender", "attribute", "propensity_band", "weight", "gate_spec"):
            val = getattr(op, col)
            if val is not None:
                fields[col] = val
        if op.is_active is not None:
            fields["is_active"] = _flag(op.is_active)
        await self._constituents.update(
            op.cohort_id, op.level_no, op.constituent_index, fields
        )

    async def _op_remove_constituent(self, op) -> None:
        self._require(op, "cohort_id", "level_no", "constituent_index")
        await self._constituents.update(
            op.cohort_id, op.level_no, op.constituent_index, {"is_active": 0}
        )

    async def _op_move_constituent(self, op) -> None:
        """Move a partner slot to another level (e.g. L3 -> L2), appended at the end."""
        self._require(op, "cohort_id", "level_no", "constituent_index", "to_level")
        new_index = await self._constituents.max_index(op.cohort_id, op.to_level) + 1
        await self._constituents.update(
            op.cohort_id, op.level_no, op.constituent_index,
            {"level_no": op.to_level, "constituent_index": new_index},
        )

    # ── level experiments ─────────────────────────────────────────────────────
    async def _op_set_level_experiment(self, op) -> None:
        """Replace the variant set at a (cohort, level): retire old, upsert new."""
        self._require(op, "cohort_id", "level_no", "variants")
        await self._level_experiments.deactivate_level(op.cohort_id, op.level_no)
        for v in op.variants:
            await self._level_experiments.upsert(
                cohort_id=op.cohort_id, level_no=op.level_no, variant_id=v.variant_id,
                experiment_name=v.experiment_name, weight=v.weight,
                is_control=_flag(v.is_control) or 0, split_type=v.split_type,
                split_config=v.split_config or {},
            )

    async def _op_remove_level_experiment(self, op) -> None:
        self._require(op, "cohort_id", "level_no")
        await self._level_experiments.deactivate_level(op.cohort_id, op.level_no)
