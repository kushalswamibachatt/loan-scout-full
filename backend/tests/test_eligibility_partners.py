"""Per-partner ``run_checks`` contract tests.

Every module in ``app.services.eligibility`` exposes
``run_checks(master, check_pincode_fn, inserted_at) -> pd.DataFrame`` and must return
the documented contract columns. We feed each partner a tiny fixture master and assert:

  * the output shape / contract columns (plus ``lenders`` for the two-tier partners),
  * a bureau-clean customer clears every partner's gates,
  * a clearly-bad customer (below-threshold score, underage, failing pincode) is rejected.

``check_pincode_fn`` is stubbed (pass-all / fail-all) so the tests need no GCS/Mongo.
Propensity runs for eligible rows but tolerates a feature-less master (all ``prop_*``
columns default), so no bureau cube is required here.
"""

from __future__ import annotations

import pandas as pd
import pytest

from app.services.eligibility import PARTNER_MODULES

INSERTED_AT = "2026-07-14"


# GROMO passes an extra per-lender arg, so accept *extra.
def _pass_pincode(pincodes, partner, *extra):   # serviceable everywhere
    return 1


def _fail_pincode(pincodes, partner, *extra):   # serviceable nowhere
    return 0


# Contract columns returned by every partner (post score_v3 -> score rename).
BASE_COLS = [
    "customer_id", "partner", "eligible", "ineligible_reasons", "score",
    "propensity", "propensity_components", "propensity_source",
]
# Partners that additionally emit a per-lender / per-tier list.
LENDERS_PARTNERS = {"PREFR", "RAM_FINCORP", "GROMO"}


def _good_row(cid="C_GOOD"):
    """A customer that clears every partner's bureau gates."""
    return {
        "customer_id": cid,
        "score_v3": 760.0,             # >= the strictest cut (HERO 725, PREFR-T1 720)
        "age": 30,                     # inside every partner's age window
        "pincodes": {"110001"},
        "is_ntc": 0,
        "bureau_vintage_yrs": 5.0,     # >= 1yr (HERO) and >= 0.25 (KISSHT)
        "negative_status_count": 0,
        "num_dpd_15_3m": 0,
        "num_dpd_30_12m": 0,
        "num_dpd_90_12m": 0,
        "num_cc_util_gt80": 0,
        "num_pl_bl_cl_50k_to_5L": 1,   # HERO / PREFR-T1 require a 50k-5L tradeline
        "num_active_pl_bl_cl": 1,      # HERO requires <= 5 active
        # PAISABOXX requires PL activity in the last 12 months.
        "num_pl_closed_12m": 1,
        "num_pl_opened_12m": 1,
        # RAM_FINCORP: satisfy the emi_6m product (its lightest tier: no score/age gate).
        "latest_pl_amount_borrower": 50000.0,
        "months_since_first_tl_borrower": 100,
        "min_pl_amount_borrower": 30000.0,
    }


def _bad_row(cid="C_BAD"):
    """A customer that fails on score AND age everywhere (score present-but-low so the
    no-score exemption doesn't apply; underage below every minimum)."""
    row = _good_row(cid)
    row.update({
        "score_v3": 500.0,
        "age": 17,
        "is_ntc": 1,
        "num_pl_bl_cl_50k_to_5L": 0,
    })
    return row


@pytest.mark.parametrize("module", PARTNER_MODULES, ids=lambda m: m.PARTNER_NAME)
def test_run_checks_contract(module):
    master = pd.DataFrame([_good_row(), _bad_row()])
    out = module.run_checks(master, _pass_pincode, INSERTED_AT)

    assert isinstance(out, pd.DataFrame)
    assert len(out) == 2                                       # one row per input customer
    expected = BASE_COLS + (["lenders"] if module.PARTNER_NAME in LENDERS_PARTNERS else [])
    assert list(out.columns) == expected
    assert (out["partner"] == module.PARTNER_NAME).all()
    assert set(out["eligible"].unique()) <= {0, 1}

    # eligible rows carry an 'eligibility' propensity source; rejected rows stay None
    indexed = out.set_index("customer_id")
    for cid, elig in indexed["eligible"].items():
        if elig == 1:
            assert indexed.loc[cid, "propensity_source"] == "eligibility"
        else:
            assert indexed.loc[cid, "propensity_source"] is None


@pytest.mark.parametrize("module", PARTNER_MODULES, ids=lambda m: m.PARTNER_NAME)
def test_good_customer_is_eligible(module):
    out = module.run_checks(pd.DataFrame([_good_row()]), _pass_pincode, INSERTED_AT)
    row = out.iloc[0]
    assert row["eligible"] == 1, (
        f"{module.PARTNER_NAME} rejected a clean customer: {row['ineligible_reasons']}"
    )
    assert row["ineligible_reasons"] is None


@pytest.mark.parametrize("module", PARTNER_MODULES, ids=lambda m: m.PARTNER_NAME)
def test_bad_customer_is_ineligible(module):
    # below-threshold score + underage + failing pincode → rejected by every partner
    out = module.run_checks(pd.DataFrame([_bad_row()]), _fail_pincode, INSERTED_AT)
    row = out.iloc[0]
    assert row["eligible"] == 0
    assert row["ineligible_reasons"]                          # non-empty reason string
