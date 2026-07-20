"""scrub_builder customer_id normalization — guards the float64-vs-object merge crash.

The bug: chunk/detail DataFrames carried customer_id as float64 (phone read as a number) while
others carried it as object (string), so `master.merge(..., on="customer_id")` raised
"You are trying to merge on float64 and object columns for key 'customer_id'". Every id is now
normalized to a clean string before any merge.
"""

import numpy as np
import pandas as pd

from app.services.features.scrub_builder import _normalize_customer_id, _clean_cid


def test_normalize_renders_numeric_ids_as_plain_integer_strings():
    out = list(_normalize_customer_id(pd.Series([
        9.990001101e9,   # scientific-notation float
        9990001102,      # int
        "9990001103.0",  # string with trailing .0
        "9990001104",    # plain string
    ])))
    assert out == ["9990001101", "9990001102", "9990001103", "9990001104"]


def test_normalize_preserves_non_numeric_ids_and_blanks_nulls():
    # a genuinely non-numeric id must NOT be blanked; null-ish tokens become ''
    out = list(_normalize_customer_id(pd.Series(["ABC12", None, float("nan"), "  9990001105 "])))
    assert out == ["ABC12", "", "", "9990001105"]


def test_normalize_empty_series_is_safe():
    assert list(_normalize_customer_id(pd.Series([], dtype=object))) == []
    assert list(_normalize_customer_id(pd.Series(dtype="float64"))) == []


def test_float_and_object_customer_id_merge_after_normalize():
    # the exact failure: one side float64, other object. Normalizing both makes the key object,
    # the merge succeeds, and rows line up by value.
    left = pd.DataFrame({"customer_id": [9990001101.0, 9990001102.0], "a": [1, 2]})
    right = pd.DataFrame({"customer_id": ["9990001101", "9990001102"], "b": [3, 4]})
    left["customer_id"] = _normalize_customer_id(left["customer_id"])
    right["customer_id"] = _normalize_customer_id(right["customer_id"])
    assert left["customer_id"].dtype == object and right["customer_id"].dtype == object
    merged = left.merge(right, on="customer_id", how="left")
    assert merged.loc[merged["customer_id"] == "9990001101", "b"].iloc[0] == 3
    assert merged["b"].notna().all()   # no NaN → keys matched despite the original dtype gap


def test_clean_cid_scalar_variants():
    assert _clean_cid(9990001101.0) == "9990001101"   # integral float → no .0
    assert _clean_cid("9990001102.0") == "9990001102"
    assert _clean_cid(9990001103) == "9990001103"
    assert _clean_cid(None) == ""
    assert _clean_cid("  9990001104 ") == "9990001104"
