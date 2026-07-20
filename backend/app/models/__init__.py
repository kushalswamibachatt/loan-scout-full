"""Domain / persistence records — one module per table (§6 of the plan)."""

from app.models.cohort import Cohort
from app.models.constituent import Constituent
from app.models.eligibility import EligibilityInput
from app.models.experiment import ExperimentAllotment
from app.models.feature_flag import FeatureFlag
from app.models.level import CascadeLevel
from app.models.level_experiment import LevelExperimentVariant
from app.models.partner_attribute import PartnerAttribute
from app.models.propensity import PropensityConfig
from app.models.recommendation import RecommendationRow

__all__ = [
    "Cohort",
    "CascadeLevel",
    "LevelExperimentVariant",
    "Constituent",
    "PartnerAttribute",
    "RecommendationRow",
    "ExperimentAllotment",
    "FeatureFlag",
    "PropensityConfig",
    "EligibilityInput",
]
