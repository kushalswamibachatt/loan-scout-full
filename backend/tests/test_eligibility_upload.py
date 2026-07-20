"""Unit tests for eligibility_upload parsing (migration + papq → eligibility_input payloads)."""

import pandas as pd

from app.services import eligibility_upload as eu


def _mig_df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, dtype=object)


def test_clean_mobiles_strips_prefixes_and_drops_invalid():
    s = pd.Series(["9990001101", "919990001102", "09990001103", "'9990001104", "bad", "12345"])
    out = eu._clean_mobiles(s)
    assert list(out.dropna()) == ["9990001101", "9990001102", "9990001103", "9990001104"]
    # 'bad' and short '12345' → NaN (dropped by caller)
    assert out.isna().sum() == 2


def test_migration_maps_eligible_and_ineligible_rows():
    df = _mig_df([
        {"mobile": "9990001101", "eligible": "1", "status": "ACTIVE",
         "score": "72.5", "lenders": "emi_3m|emi_6m", "ineligible_reasons": ""},
        {"mobile": "919990001102", "eligible": "0", "status": "INELIGIBLE",
         "score": "", "lenders": "", "ineligible_reasons": "pincode"},
    ])
    rows = eu.parse_migration_chunk(df, "creditsea", "scrub")
    assert len(rows) == 2

    active = rows[0]
    assert active.mobile == "9990001101" and active.eligible is True
    assert active.payload["partner"] == "CREDITSEA"
    assert active.payload["eligible"] is True
    assert active.payload["propensity"] == 72.5           # from score when propensity absent
    assert active.payload["lenders"] == ["emi_3m", "emi_6m"]
    assert "ineligible_reasons" not in active.payload      # ACTIVE drops the reason

    inelig = rows[1]
    assert inelig.mobile == "9990001102" and inelig.eligible is False   # 91-prefix stripped
    assert inelig.payload["eligible"] is False
    assert inelig.payload["ineligible_reasons"] == "pincode"
    assert "propensity" not in inelig.payload


def test_migration_prefers_propensity_over_score():
    df = _mig_df([{"mobile": "9990001101", "eligible": "1", "status": "ACTIVE",
                   "propensity": "88.0", "score": "10.0"}])
    rows = eu.parse_migration_chunk(df, "CREDITSEA", "scrub")
    assert rows[0].payload["propensity"] == 88.0


def test_migration_requires_mobile_column():
    df = _mig_df([{"partner": "X", "eligible": "1"}])
    assert eu.parse_migration_chunk(df, "CREDITSEA", "scrub") == []


def test_papq_parses_offers_and_partner_active():
    df = _mig_df([
        {"mobile": "9990002201", "partner": "PREFR", "partner_active": "1",
         "amounts": "50000|75000|100000", "offer_expiry_dates": "2026-08-31|2026-09-30",
         "offer_count": "3", "campaign": "summer"},
        {"mobile": "9990002203", "partner": "PREFR", "partner_active": "0",
         "amounts": "", "offer_expiry_dates": "", "offer_count": "0"},
    ])
    rows = eu.parse_papq_chunk(df, None, "papq")   # partner taken per-row
    assert len(rows) == 2

    r0 = rows[0]
    assert r0.eligible is True and r0.payload["partner"] == "PREFR"
    assert r0.payload["offer_amounts"] == [50000, 75000, 100000]
    assert r0.payload["offer_expiry_dates"] == ["2026-08-31", "2026-09-30"]
    assert r0.payload["offer_count"] == 3
    assert r0.payload["misc"] == {"campaign": "summer"}   # non-standard cols packed

    r1 = rows[1]
    assert r1.eligible is False                            # partner_active=0 → not eligible


def test_papq_forced_partner_overrides_file():
    df = _mig_df([{"mobile": "9990002201", "partner": "PREFR", "partner_active": "1"}])
    rows = eu.parse_papq_chunk(df, "creditsea", "papq")
    assert rows[0].payload["partner"] == "CREDITSEA"


def test_parse_gcs_path():
    assert eu._parse_gcs_path("bucket/folder/f.txt") == ("bucket", "folder/f.txt")
    assert eu._parse_gcs_path("gs://bucket/folder/f.txt") == ("bucket", "folder/f.txt")


def test_mobile_column_aliases_resolve():
    # a partner file that names the phone column differently still ingests
    for col in ("phone", "msisdn", "mobile_number", "Mobile_No"):
        df = _mig_df([{col: "9990002201", "partner": "PREFR", "partner_active": "1"}])
        rows = eu.parse_papq_chunk(df, None, "papq")
        assert len(rows) == 1 and rows[0].mobile == "9990002201", col
    # a file with no phone-like column yields nothing
    assert eu.parse_papq_chunk(_mig_df([{"foo": "x", "partner": "PREFR"}]), None, "papq") == []


def test_route_gcs_url_moves_gs_url_out_of_local_path():
    # a gs:// URL in local_path must be routed to gcs_path (read via the GCS client,
    # not handed to pandas as a path — which would need fsspec/gcsfs).
    assert eu._route_gcs_url("gs://bucket/f.csv", None) == (None, "gs://bucket/f.csv")
    assert eu._route_gcs_url("GCS://bucket/f.csv", None) == (None, "GCS://bucket/f.csv")
    # a real local path is left alone
    assert eu._route_gcs_url("/data/f.csv", None) == ("/data/f.csv", None)
    # an explicit gcs_path is untouched
    assert eu._route_gcs_url(None, "bucket/f.csv") == (None, "bucket/f.csv")


def test_stream_chunks_guards_against_remote_url_reaching_pandas():
    # Belt-and-suspenders: if a gs:// URL ever reaches the local reader it must raise a clear
    # error, NOT pandas' opaque "Missing optional dependency 'fsspec'". The generator only
    # runs on iteration, so force it.
    import pytest
    gen = eu._stream_chunks(local_path="gs://bucket/f.csv", gcs_path=None, sep=",", chunk_size=10)
    with pytest.raises(ValueError, match="remote URL"):
        next(gen)


def test_parse_lenders_field_variants():
    assert eu._parse_lenders_field('{"emi_3m": 1, "emi_6m": 0}') == ["emi_3m"]
    assert eu._parse_lenders_field("emi_3m|emi_6m") == ["emi_3m", "emi_6m"]
    assert eu._parse_lenders_field("{a,b}") == ["a", "b"]
    assert eu._parse_lenders_field("") is None
    assert eu._parse_lenders_field("nan") is None
