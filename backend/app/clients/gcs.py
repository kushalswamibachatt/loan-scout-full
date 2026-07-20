"""
GCS client — all GCS reads and writes, with local filesystem fallback.

When DATA_SOURCE=local, reads/writes use LOCAL_BASE_DIR with identical sub-paths.
When DATA_SOURCE=gcs, uses GCS bucket via google-cloud-storage SDK.
Callers are unaware of which mode is active.

Bucket usage:
- Experian scrub pipeline (stream_csv_chunks, download_csv, list_blobs, write_csv_streaming):
  always uses GCS_BUCKET_NAME from config.
- External partner recs ingest (stream_txt_chunks): bucket is passed explicitly by the caller,
  parsed from the first segment of the gcs_path (e.g. "my-bucket/folder/file.txt").
"""

import io
import json
import logging
from pathlib import Path
from typing import Iterator

import pandas as pd
from google.cloud import storage
from google.oauth2 import service_account

from app.config import get_settings

logger = logging.getLogger(__name__)

_storage_client: storage.Client | None = None


def init_gcs_client() -> None:
    global _storage_client
    if get_settings().data_source == "local":
        logger.info("GCS client: local mode (reads use local FS)",
                    extra={"base": get_settings().local_base_dir})
        return
    try:
        creds_json = get_settings().gcp_credentials_json.get_secret_value()
        if creds_json:
            creds_info = json.loads(creds_json)
            credentials = service_account.Credentials.from_service_account_info(creds_info)
            _storage_client = storage.Client(
                project=get_settings().gcp_project_id, credentials=credentials
            )
        else:
            _storage_client = storage.Client(project=get_settings().gcp_project_id)
        logger.info("GCS client: gcs mode",
                    extra={"bucket": get_settings().gcs_bucket_name})
    except Exception as exc:
        logger.warning("GCS client skipped — credentials unavailable or unconfigured",
                       extra={"error": str(exc)})


def _is_local() -> bool:
    return get_settings().data_source == "local"


def _local_path(blob_path: str) -> Path:
    return Path(get_settings().local_base_dir) / blob_path


def _get_bucket(bucket_name: str) -> storage.Bucket:
    """Return a Bucket handle for any bucket using the shared authenticated client."""
    return _storage_client.bucket(bucket_name)


# ============================================================
# READ OPERATIONS
# ============================================================
def stream_txt_chunks(blob_path: str, chunk_size: int,
                      bucket_name: str,
                      sep: str = "|",
                      usecols=None,
                      timeout: int = 120) -> Iterator[pd.DataFrame]:
    """Stream large pipe-delimited TXT in chunks.

    bucket_name is explicit — callers parse it from the first segment of gcs_path.
    timeout applies to the GCS blob open call (seconds).
    Used by external partner recs ingestion pipeline.
    """
    if _is_local():
        path = _local_path(blob_path)
        for chunk in pd.read_csv(path, sep=sep, low_memory=False, chunksize=chunk_size,
                                 usecols=usecols):
            yield chunk
    else:
        blob = _get_bucket(bucket_name).blob(blob_path)
        with blob.open("r", timeout=timeout) as f:
            for chunk in pd.read_csv(f, sep=sep, low_memory=False, chunksize=chunk_size,
                                     usecols=usecols):
                yield chunk


def stream_csv_chunks(blob_path: str, chunk_size: int,
                      usecols: list | None = None) -> Iterator[pd.DataFrame]:
    """Stream large CSV in chunks from the Experian scrub bucket."""
    if _is_local():
        path = _local_path(blob_path)
        for chunk in pd.read_csv(path, low_memory=False, chunksize=chunk_size,
                                 usecols=usecols):
            yield chunk
    else:
        blob = _get_bucket(get_settings().gcs_bucket_name).blob(blob_path)
        with blob.open("r") as f:
            for chunk in pd.read_csv(f, low_memory=False, chunksize=chunk_size,
                                     usecols=usecols):
                yield chunk


def download_csv(blob_path: str, **read_csv_kwargs) -> pd.DataFrame:
    """Download full CSV into DataFrame from the Experian scrub bucket."""
    if _is_local():
        path = _local_path(blob_path)
        return pd.read_csv(path, **read_csv_kwargs)
    else:
        blob = _get_bucket(get_settings().gcs_bucket_name).blob(blob_path)
        content = blob.download_as_bytes()
        return pd.read_csv(io.BytesIO(content), **read_csv_kwargs)


def list_blobs(prefix: str) -> list[str]:
    """List blob names matching prefix in the Experian scrub bucket."""
    if _is_local():
        base = _local_path(prefix)
        local_root = Path(get_settings().local_base_dir)
        if base.is_dir():
            return [str(p.relative_to(local_root))
                    for p in base.rglob("*") if p.is_file()]
        parent = base.parent
        pattern = base.name + "*"
        if parent.exists():
            return [str(p.relative_to(local_root))
                    for p in parent.glob(pattern) if p.is_file()]
        return []
    else:
        blobs = _storage_client.list_blobs(get_settings().gcs_bucket_name, prefix=prefix)
        return [b.name for b in blobs]


def blob_exists(blob_path: str, bucket_name: str) -> bool:
    """Check whether a blob exists in the given bucket."""
    if _is_local():
        return _local_path(blob_path).exists()
    return _get_bucket(bucket_name).blob(blob_path).exists()


def download_blob_to_file(blob_path: str, local_path: str, bucket_name: str) -> None:
    """Download a single GCS blob to a local file path. Blocking — run inside a thread."""
    Path(local_path).parent.mkdir(parents=True, exist_ok=True)
    blob = _get_bucket(bucket_name).blob(blob_path)
    blob.download_to_filename(local_path)
    logger.info("Downloaded GCS blob to disk",
                extra={"gcs": f"gs://{bucket_name}/{blob_path}", "local": local_path})


def stream_txt_chunks_from_disk(local_path: str, chunk_size: int,
                                sep: str = "|") -> Iterator[pd.DataFrame]:
    """Stream a local pipe-delimited TXT file in chunks. Same interface as stream_txt_chunks."""
    for chunk in pd.read_csv(local_path, sep=sep, low_memory=False, chunksize=chunk_size):
        yield chunk


# ============================================================
# UPLOAD OPERATIONS
# ============================================================
def upload_local_file(local_path: str, gcs_blob_path: str, bucket_name: str) -> None:
    """Upload a local file to GCS. Used by ingest pipeline to back up raw txt files."""
    blob = _get_bucket(bucket_name).blob(gcs_blob_path)
    # SDK default per-chunk timeout is 60s; slow uplinks need a higher ceiling (see GCS_STREAM_TIMEOUT_SECS).
    blob.upload_from_filename(local_path, timeout=get_settings().gcs_stream_timeout_secs)
    logger.info("Uploaded local file to GCS",
                extra={"local": local_path,
                       "gcs": f"gs://{bucket_name}/{gcs_blob_path}"})


# ============================================================
# WRITE OPERATIONS
# ============================================================
def write_csv_streaming(blob_path: str,
                        chunks: Iterator[pd.DataFrame]) -> int:
    """Write an iterator of DataFrames as a single CSV to the Experian scrub bucket."""
    if _is_local():
        path = _local_path(blob_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        first = True
        count = 0
        with open(path, "w") as f:
            for chunk in chunks:
                chunk.to_csv(f, index=False, header=first)
                count += len(chunk)
                first = False
        return count
    else:
        blob = _get_bucket(get_settings().gcs_bucket_name).blob(blob_path)
        first = True
        count = 0
        with blob.open("w") as f:
            for chunk in chunks:
                chunk.to_csv(f, index=False, header=first)
                count += len(chunk)
                first = False
        return count


# ============================================================
# HEALTH CHECK
# ============================================================
def ping() -> bool:
    if _is_local():
        return Path(get_settings().local_base_dir).exists()
    try:
        next(iter(_storage_client.list_blobs(
            get_settings().gcs_bucket_name, max_results=1)), None)
        return True
    except Exception:
        return False


def check_health() -> dict:
    """Readiness probe payload — ``{status, healthy, details}`` (mirrors mongodb).

    Skipped (healthy) when in gcs mode but the client was never initialized, or no
    bucket is configured, so an unconfigured GCS never fails readiness (matches
    health_service._run_checks, which only marks this check required when both
    gcs mode and a bucket are set). In local mode, health = base dir exists.
    """
    if not _is_local() and (_storage_client is None or not get_settings().gcs_bucket_name):
        return {"status": "skipped", "healthy": True, "details": "GCS client not initialized"}
    target = get_settings().local_base_dir if _is_local() else get_settings().gcs_bucket_name
    if ping():
        return {"status": "ok", "healthy": True, "details": target}
    return {"status": "error", "healthy": False, "details": f"GCS ping failed ({target})"}
