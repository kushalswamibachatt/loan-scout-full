"""user_id backfill — port of partner-recommender's POST /backfill/user-id-backfill.

Cascade has no user_id column: user_id is a request-time hash entity and, where known, is
carried inside eligibility_input.payload / recommendations_summary.meta. This utility fills
it in from an offline mobile→user_id mapping, so served rows and eligibility rows can be
attributed to a user_id after the fact (e.g. for soft_pull raw_report lookups).

Modes:
  mobile-fetch : page distinct mobiles from recommendations_summary → write a CSV to
                 GCS/local (default backfill/mobiles_backfill.csv) for the mapping team.
  backfill     : stream a mobile,user_id CSV (default backfill/mobile_userid_mapping_backfill.csv)
                 and merge user_id into eligibility_input.payload AND recommendations_summary.meta
                 for matching mobiles.
"""

from __future__ import annotations

import asyncio
import logging

import pandas as pd

from app.clients import gcs as gcs_client
from app.clients.database import acquire_connection
from app.config import get_settings
from app.repositories.eligibility_repository import EligibilityRepository
from app.repositories.recommendation_repository import RecommendationRepository

logger = logging.getLogger(__name__)

VALID_MODES = {"mobile-fetch", "backfill"}
_DEFAULT_FETCH_BLOB = "backfill/mobiles_backfill.csv"
_DEFAULT_MAPPING_BLOB = "backfill/mobile_userid_mapping_backfill.csv"


async def run(
    job_id: str, *, mode: str, blob_path: str | None = None,
    page_size: int | None = None, progress_cb=None,
) -> dict:
    if mode not in VALID_MODES:
        raise ValueError(f"mode must be one of {sorted(VALID_MODES)}")
    page_size = page_size or get_settings().chunk_size
    if mode == "mobile-fetch":
        return await _mobile_fetch(job_id, blob_path or _DEFAULT_FETCH_BLOB, page_size,
                                   progress_cb)
    return await _backfill(job_id, blob_path or _DEFAULT_MAPPING_BLOB, page_size, progress_cb)


async def _mobile_fetch(job_id: str, blob_path: str, page_size: int, progress_cb) -> dict:
    """Dump distinct mobiles from recommendations_summary to a CSV."""
    logger.info("uid_backfill mobile-fetch: start",
                extra={"job_id": job_id, "blob": blob_path})
    if progress_cb:
        await progress_cb(5, "paging distinct mobiles")

    pages: list[list[str]] = []
    last_mobile: str | None = None
    total = 0
    while True:
        async with acquire_connection(purpose="uid_backfill.fetch") as conn:
            mobiles = await RecommendationRepository(conn).distinct_mobiles_page(
                last_mobile, page_size)
        if not mobiles:
            break
        pages.append(mobiles)
        total += len(mobiles)
        last_mobile = mobiles[-1]

    def _write() -> int:
        return gcs_client.write_csv_streaming(
            blob_path, (pd.DataFrame({"mobile": p}) for p in pages))

    written = await asyncio.to_thread(_write)
    result = {"mode": "mobile-fetch", "mobiles": total, "blob": blob_path, "rows_written": written}
    logger.info("uid_backfill mobile-fetch: done", extra={"job_id": job_id, **result})
    return result


async def _backfill(job_id: str, blob_path: str, page_size: int, progress_cb) -> dict:
    """Stream a mobile,user_id CSV → merge user_id into eligibility + summary."""
    logger.info("uid_backfill backfill: start",
                extra={"job_id": job_id, "blob": blob_path})
    if progress_cb:
        await progress_cb(5, "reading mapping CSV")

    def _read_chunks():
        return list(gcs_client.stream_csv_chunks(
            blob_path, chunk_size=page_size, usecols=["mobile", "user_id"]))

    chunks = await asyncio.to_thread(_read_chunks)

    rows_in_mapping = elig_updated = summary_updated = 0
    for idx, chunk in enumerate(chunks, start=1):
        chunk = chunk.copy()
        chunk["mobile"] = chunk["mobile"].astype(str).str.strip()
        chunk["user_id"] = chunk["user_id"].astype(str).str.strip()
        chunk = chunk[(chunk["mobile"] != "") & (chunk["user_id"] != "") &
                      (chunk["user_id"].str.lower() != "nan")]
        if chunk.empty:
            continue
        mobiles = chunk["mobile"].tolist()
        user_ids = chunk["user_id"].tolist()
        rows_in_mapping += len(mobiles)
        async with acquire_connection(purpose="uid_backfill.update") as conn:
            elig_updated += await EligibilityRepository(conn).set_user_id_for_mobiles(
                mobiles, user_ids)
            summary_updated += await RecommendationRepository(conn).set_user_id_for_mobiles(
                mobiles, user_ids)
        if progress_cb and idx % 5 == 0:
            await progress_cb(min(90, 5 + idx * 5),
                              f"mapped {rows_in_mapping} mobiles")

    result = {"mode": "backfill", "rows_in_mapping": rows_in_mapping,
              "eligibility_updated": elig_updated, "summary_updated": summary_updated}
    logger.info("uid_backfill backfill: done", extra={"job_id": job_id, **result})
    return result
