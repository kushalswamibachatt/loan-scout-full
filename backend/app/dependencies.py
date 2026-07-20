"""
FastAPI dependency injection — replaces Spring @Autowired.

Improvement over partner-recommender: routes receive services via Depends()
instead of importing module-level DB/client singletons directly.
"""

from collections.abc import AsyncGenerator

from fastapi import Depends, Header

from app import config
from app.clients import database
from app.clients.database import acquire_connection
from app.exceptions import ServiceUnavailableError, UnauthorizedError
from app.repositories.cohort_repository import CohortRepository
from app.repositories.constituent_repository import ConstituentRepository
from app.repositories.eligibility_repository import EligibilityRepository
from app.repositories.experiment_repository import ExperimentRepository
from app.repositories.feature_flag_repository import FeatureFlagRepository
from app.repositories.level_experiment_repository import LevelExperimentRepository
from app.repositories.level_repository import LevelRepository
from app.repositories.measurement_repository import MeasurementRepository
from app.repositories.partner_attribute_repository import PartnerAttributeRepository
from app.repositories.priority_rule_repository import PriorityRuleRepository
from app.repositories.propensity_config_repository import PropensityConfigRepository
from app.repositories.recommendation_repository import RecommendationRepository
from app.repositories.shadow_diff_repository import ShadowDiffRepository
from app.services.cascade_build_service import CascadeBuildService
from app.services.config_admin_service import ConfigAdminService
from app.services.config_service import ConfigService
from app.services.measurement_service import MeasurementService
from app.services.outcome_service import OutcomeService
from app.services.recommendation_service import RecommendationService


def _config_service(conn) -> ConfigService:
    return ConfigService(
        CohortRepository(conn),
        LevelRepository(conn),
        ConstituentRepository(conn),
        PartnerAttributeRepository(conn),
        LevelExperimentRepository(conn),
    )


async def get_recommendation_service() -> AsyncGenerator[RecommendationService, None]:
    async with acquire_connection(purpose="http_request") as conn:
        yield RecommendationService(
            RecommendationRepository(conn), pi_pool=database.get_pi_pool())


async def get_config_service() -> AsyncGenerator[ConfigService, None]:
    async with acquire_connection(purpose="http_request") as conn:
        yield _config_service(conn)


async def get_build_service() -> AsyncGenerator[CascadeBuildService, None]:
    async with acquire_connection(purpose="http_request") as conn:
        yield CascadeBuildService(
            flag_repo=FeatureFlagRepository(conn),
            config_service=_config_service(conn),
            eligibility_repo=EligibilityRepository(conn),
            experiment_repo=ExperimentRepository(conn),
            recommendation_repo=RecommendationRepository(conn),
            propensity_repo=PropensityConfigRepository(conn),
            shadow_diff_repo=ShadowDiffRepository(conn),
            priority_rule_repo=PriorityRuleRepository(conn),
        )


async def get_measurement_service() -> AsyncGenerator[MeasurementService, None]:
    async with acquire_connection(purpose="http_request") as conn:
        yield MeasurementService(_config_service(conn), MeasurementRepository(conn))


async def get_outcome_service() -> AsyncGenerator[OutcomeService, None]:
    async with acquire_connection(purpose="http_request") as conn:
        yield OutcomeService(RecommendationRepository(conn))


async def get_config_admin_service() -> AsyncGenerator[ConfigAdminService, None]:
    async with acquire_connection(purpose="http_request") as conn:
        yield ConfigAdminService(
            conn,
            _config_service(conn),
            CohortRepository(conn),
            LevelRepository(conn),
            ConstituentRepository(conn),
            LevelExperimentRepository(conn),
        )


async def verify_api_key(x_api_key: str = Header(...)) -> None:
    settings = config.get_settings()
    expected = settings.api_key.get_secret_value()
    if not expected:
        raise ServiceUnavailableError("Service not configured — API_KEY env var is missing")
    if x_api_key != expected:
        raise UnauthorizedError("Invalid API key")
