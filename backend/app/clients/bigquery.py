"""BigQuery client — sync SDK wrapped for async callers."""

from __future__ import annotations

import asyncio
import json
import logging

from google.cloud import bigquery as gcp_bigquery
from google.oauth2 import service_account

from app.config import get_settings

logger = logging.getLogger(__name__)

_client: gcp_bigquery.Client | None = None


def init_bq_client() -> None:
    global _client
    settings = get_settings()
    creds_json = settings.gcp_credentials_json.get_secret_value()
    if creds_json:
        creds_info = json.loads(creds_json)
        credentials = service_account.Credentials.from_service_account_info(creds_info)
        _client = gcp_bigquery.Client(project=settings.gcp_project_id, credentials=credentials)
    elif settings.gcp_project_id:
        _client = gcp_bigquery.Client(project=settings.gcp_project_id)
    else:
        logger.warning("BigQuery client skipped — GCP_PROJECT_ID not set")
        return
    logger.info("BigQuery client initialised", extra={"project": settings.gcp_project_id})


def close_bq_client() -> None:
    global _client
    _client = None


def _get_client() -> gcp_bigquery.Client:
    if _client is None:
        raise RuntimeError("BigQuery client not initialised")
    return _client


async def run_query(sql: str) -> list[dict]:
    """Run a read query and return rows as dicts."""

    def _execute() -> list[dict]:
        client = _get_client()
        job = client.query(sql)
        return [dict(row) for row in job.result(timeout=get_settings().bq_timeout_secs)]

    return await asyncio.to_thread(_execute)


async def check_health() -> dict[str, object]:
    """Return ok / error / skipped for readiness probes."""
    settings = get_settings()
    if _client is None:
        if not settings.bq_enabled:
            return {
                "status": "skipped",
                "healthy": True,
                "reason": "GCP_PROJECT_ID not set",
            }
        return {
            "status": "error",
            "healthy": False,
            "reason": "client_not_initialised",
        }

    try:
        await run_query("SELECT 1 AS ok")
        return {
            "status": "ok",
            "healthy": True,
            "project": settings.gcp_project_id,
        }
    except Exception as exc:
        logger.exception("BigQuery health check failed")
        return {
            "status": "error",
            "healthy": False,
            "project": settings.gcp_project_id,
            "error": type(exc).__name__,
        }


async def ping() -> bool:
    result = await check_health()
    return result.get("status") == "ok"
