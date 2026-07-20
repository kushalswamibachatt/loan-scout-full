"""run_checks results → eligibility_input payload mapping."""

from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

from app.services import eligibility_ingest


def _results():
    # mixed partners: one with lenders (prefr-style), some without; one ineligible row.
    return pd.DataFrame([
        {"customer_id": "9990001002", "partner": "MONEYVIEW", "eligible": 1,
         "propensity": 72.0, "lenders": np.nan},
        {"customer_id": "9990001002", "partner": "PREFR", "eligible": 1,
         "propensity": np.nan, "lenders": ["prefr_t1"]},
        {"customer_id": "9990001002", "partner": "KISSHT", "eligible": 0,
         "propensity": np.nan, "lenders": np.nan},          # ineligible → skipped
        {"customer_id": "9990009999", "partner": "GROMO", "eligible": 1,
         "propensity": 55.0, "lenders": ["zype"]},
    ])


def test_results_to_payloads_groups_eligible_by_mobile():
    payloads = eligibility_ingest.results_to_payloads(_results())
    assert set(payloads) == {"9990001002", "9990009999"}

    mv = next(p for p in payloads["9990001002"] if p["partner"] == "MONEYVIEW")
    assert mv == {"partner": "MONEYVIEW", "eligible": True, "propensity": 72.0}   # no lenders key

    prefr = next(p for p in payloads["9990001002"] if p["partner"] == "PREFR")
    assert prefr == {"partner": "PREFR", "eligible": True, "lenders": ["prefr_t1"]}  # NaN propensity dropped

    # KISSHT was ineligible → no payload
    assert all(p["partner"] != "KISSHT" for p in payloads["9990001002"])

    gromo = payloads["9990009999"][0]
    assert gromo["lenders"] == ["zype"] and gromo["propensity"] == 55.0


def test_eligible_mobiles():
    assert eligibility_ingest.eligible_mobiles(_results()) == ["9990001002", "9990009999"]


def test_empty_results():
    assert eligibility_ingest.results_to_payloads(pd.DataFrame()) == {}
    assert eligibility_ingest.eligible_mobiles(pd.DataFrame()) == []


@pytest.mark.asyncio
async def test_ingest_results_inserts_one_row_per_eligible_pair():
    repo = AsyncMock()
    written = await eligibility_ingest.ingest_results(repo, _results(), source="soft_pull")
    assert written == 3                                   # MONEYVIEW, PREFR, GROMO (KISSHT skipped)
    assert repo.insert.await_count == 3
    # every insert carries source + an eligible payload
    for call in repo.insert.await_args_list:
        assert call.kwargs["source"] == "soft_pull"
        assert call.kwargs["payload"]["eligible"] is True
