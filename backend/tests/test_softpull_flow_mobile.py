"""End-to-end proof that the soft_pull flow writes MOBILE (not user_id) into eligibility_input.

This is the exact bug the user reported: raw_report is keyed by user_id, and eligibility_input
was getting the user_id in its mobile column. With USER_DB configured (uid_to_mobile populated),
the real builder + real eligibility_ingest must key everything by the authoritative mobile.

Uses the REAL build_master_from_rows and REAL eligibility_ingest.ingest_results — only the DB
repo is faked (to capture what would be inserted).
"""

import pandas as pd
import pytest

from app.services import eligibility_ingest
from app.services.features import softpull_builder as spb


def _report(mobile):
    # a well-formed soft_pull XML whose XML mobile DIFFERS from the user-DB mobile, so the test
    # proves the user DB is authoritative (not the XML, and definitely not the user_id).
    return f"<root><MobileNo>{mobile}</MobileNo></root>"


class _CaptureRepo:
    """Fake EligibilityRepository capturing every insert (what would hit eligibility_input)."""
    def __init__(self):
        self.inserts = []

    async def insert(self, *, mobile, source, payload, batch_run_id=None):
        self.inserts.append({"mobile": mobile, "source": source, "partner": payload.get("partner")})


@pytest.mark.asyncio
async def test_softpull_flow_writes_mobile_from_user_db_into_eligibility_input():
    USER_ID = 101
    XML_MOBILE = "8000000001"       # what the report XML carries
    USER_DB_MOBILE = "9990001111"   # authoritative mobile from the users table

    # 1) raw_report row keyed by user_id (as in the bureau DB)
    rows = [{"user_id": USER_ID, "report": _report(XML_MOBILE), "report_date": "2026-03-01"}]

    # 2) USER_DB resolves user_id -> mobile (authoritative)
    uid_to_mobile = {USER_ID: USER_DB_MOBILE}

    # 3) REAL builder — master must be keyed by the user-DB mobile
    master = spb.build_master_from_rows(rows, "2026-03-01", uid_to_mobile)
    assert list(master["customer_id"]) == [USER_DB_MOBILE], "master must key by USER_DB mobile"

    # 4) simulate run_checks output (eligible), keyed by the master's customer_id
    results = pd.DataFrame({
        "customer_id": master["customer_id"],
        "partner": ["MONEYVIEW"],
        "eligible": [1],
    })

    # 5) REAL ingest — the eligibility_input row must carry the mobile, not the user_id
    repo = _CaptureRepo()
    written = await eligibility_ingest.ingest_results(repo, results, source="soft_pull")

    assert written == 1
    assert repo.inserts[0]["mobile"] == USER_DB_MOBILE          # ← the fix: mobile, not "101"
    assert repo.inserts[0]["mobile"] != str(USER_ID)
    assert repo.inserts[0]["mobile"] != XML_MOBILE              # USER_DB wins over XML too
    assert repo.inserts[0]["source"] == "soft_pull"


@pytest.mark.asyncio
async def test_softpull_flow_falls_back_to_xml_mobile_without_user_db():
    # No USER_DB mapping (uid_to_mobile empty) → XML mobile is used (still never the user_id).
    USER_ID = 202
    XML_MOBILE = "9990002222"
    rows = [{"user_id": USER_ID, "report": _report(XML_MOBILE), "report_date": "2026-03-01"}]

    master = spb.build_master_from_rows(rows, "2026-03-01", uid_to_mobile={})
    assert list(master["customer_id"]) == [XML_MOBILE]

    results = pd.DataFrame({"customer_id": master["customer_id"], "partner": ["MONEYVIEW"], "eligible": [1]})
    repo = _CaptureRepo()
    await eligibility_ingest.ingest_results(repo, results, source="soft_pull")
    assert repo.inserts[0]["mobile"] == XML_MOBILE
    assert repo.inserts[0]["mobile"] != str(USER_ID)
