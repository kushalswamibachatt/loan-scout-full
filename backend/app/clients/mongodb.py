"""
MongoDB client — pymongo connection using URI injected as env var.

Pattern: infra fetches from Secrets Manager → injects MONGODB_URI as env var → os.getenv()
This is consistent with all other secrets in this service (DB_PASSWORD, GCP_SERVICE_ACCOUNT_JSON, etc.)

TLS (for DocumentDB / TLS-enabled clusters):
    Set MONGODB_TLS_CA_FILE to the path of the CA bundle (e.g. /app/global-bundle.pem).
    TLS is enforced when MONGODB_TLS_CA_FILE is set.
    Leave empty for plain MongoDB instances (local dev only).
"""

import logging
import os

import pymongo
from pymongo import MongoClient
from pymongo.database import Database

from app.config import get_settings

logger = logging.getLogger(__name__)

_client: MongoClient | None = None
_db: Database | None = None


def init_mongo_client() -> None:
    global _client, _db

    uri = get_settings().mongodb_uri
    if not uri:
        raise RuntimeError("MONGODB_URI env var is not set")

    kwargs: dict = {"retryWrites": False}

    if get_settings().mongodb_tls_ca_file:
        ca_path = get_settings().mongodb_tls_ca_file
        if os.path.isdir(ca_path):
            # Kubernetes mounts secrets as directories — find the PEM file inside
            pem_files = [f for f in os.listdir(ca_path)
                         if not f.startswith("..") and not f.endswith(".jks")]
            if pem_files:
                ca_path = os.path.join(ca_path, pem_files[0])
                logger.info("Resolved CA bundle from directory", extra={"ca_file": ca_path})
            else:
                logger.warning("Only JKS files found in CA directory — using system CA store", extra={"ca_dir": ca_path})
                ca_path = None
        elif ca_path.endswith(".jks"):
            logger.warning("JKS CA file not supported by Python ssl — using system CA store", extra={"ca_file": ca_path})
            ca_path = None
        kwargs["tls"] = True
        if ca_path:
            kwargs["tlsCAFile"] = ca_path

    _client = MongoClient(uri, **kwargs)
    _db = _client[get_settings().mongodb_db_name]

    ## _ensure_indexes(_db)
    logger.info("MongoDB client initialized", extra={"db": get_settings().mongodb_db_name})


def _ensure_indexes(db: Database) -> None:
    """Create indexes on scrub collections if they don't exist."""
    try:
        # created_at — used by master builder batch queries ({"created_at": inserted_at})
        for col in ("user_scrub_details", "user_scrub_tradelines", "user_scrub_inquiries"):
            db[col].create_index(
                [("created_at", pymongo.DESCENDING)],
                background=True,
            )
        # phone + created_at compound — used for per-customer lookups on details collection
        db["user_scrub_details"].create_index(
            [("phone", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)],
            background=True,
        )
        # phone + created_at compound — used by master builder user-id pagination.
#         db["user_scrub_tradelines"].create_index(
#             [("phone", pymongo.ASCENDING), ("created_at", pymongo.DESCENDING)],
#             background=True,
#         )
        logger.info("MongoDB indexes ensured")
    except Exception as e:
        logger.warning("MongoDB index creation failed (non-fatal)", extra={"error": str(e)})


def close_mongo_client() -> None:
    global _client, _db
    if _client is not None:
        _client.close()
        _client = None
        _db = None
        logger.info("MongoDB client closed")


def get_db() -> Database:
    if _db is None:
        raise RuntimeError("MongoDB client not initialized — call init_mongo_client() first")
    return _db


def check_health() -> dict:
    """Readiness probe payload — ``{status, healthy, details}``. Skipped when unconfigured."""
    if _db is None:
        return {"status": "skipped", "healthy": True, "details": "MongoDB not initialized"}
    try:
        _db.command("ping")
        return {"status": "ok", "healthy": True, "details": get_settings().mongodb_db_name}
    except Exception as e:
        return {"status": "error", "healthy": False, "details": str(e)}
