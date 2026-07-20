"""
Bureau config resolver — maps bureau_type → config module.

Usage:
    cfg = get_bureau_config("scrub")
    cfg = get_bureau_config("soft_pull")
    cfg.PL_BL_CL_CODES, cfg.DATA_SOURCE, etc.
"""
from app.services.eligibility import bureau_constants as experian_scrub_config
from app.services.eligibility import bureau_constants_softpull as experian_softpull_config

_REGISTRY = {
    'scrub':      experian_scrub_config,
    'soft_pull':  experian_softpull_config,
}


def get_bureau_config(bureau_type: str):
    cfg = _REGISTRY.get(str(bureau_type))
    if cfg is None:
        raise ValueError(
            f"Unknown bureau_type '{bureau_type}'. "
            f"Valid values: {list(_REGISTRY.keys())}"
        )
    return cfg
