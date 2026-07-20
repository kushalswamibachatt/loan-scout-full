"""Config loader (§7.3) — builds the CascadeConfig snapshot from the config tables.

Config tables are tiny (tens of rows), so a per-build load is cheap and always
fresh — weight/config changes take effect on the next build with no cache to
invalidate. If build volume ever makes this hot, add a TTL cache here without
touching callers.
"""

from __future__ import annotations

from app.engine.cascade_config import CascadeConfig
from app.repositories.cohort_repository import CohortRepository
from app.repositories.constituent_repository import ConstituentRepository
from app.repositories.level_experiment_repository import LevelExperimentRepository
from app.repositories.level_repository import LevelRepository
from app.repositories.partner_attribute_repository import PartnerAttributeRepository


class ConfigService:
    def __init__(
        self,
        cohort_repo: CohortRepository,
        level_repo: LevelRepository,
        constituent_repo: ConstituentRepository,
        attribute_repo: PartnerAttributeRepository,
        level_experiment_repo: LevelExperimentRepository,
    ) -> None:
        self._cohorts = cohort_repo
        self._levels = level_repo
        self._constituents = constituent_repo
        self._attributes = attribute_repo
        self._level_experiments = level_experiment_repo

    async def load(self) -> CascadeConfig:
        cohorts = await self._cohorts.list_all_active()
        levels = {}
        constituents = {}
        level_experiments = {}
        for cohort in cohorts:
            levels[cohort.cohort_id] = await self._levels.list_by_cohort(cohort.cohort_id)
            constituents[cohort.cohort_id] = await self._constituents.list_by_cohort(cohort.cohort_id)
            level_experiments[cohort.cohort_id] = await self._level_experiments.list_by_cohort(cohort.cohort_id)
        attributes = await self._attributes.list_active()
        return CascadeConfig(
            cohorts=cohorts,
            levels=levels,
            constituents=constituents,
            attributes=attributes,
            level_experiments=level_experiments,
        )
