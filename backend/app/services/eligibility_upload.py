"""Eligibility upload — bulk-load pre-computed eligibility into ``eligibility_input``.

Two file shapes, mirroring partner-recommender's two ingest routes:

  * **migration** — a ``partner_recommendations_v2``-format TXT (tab-delimited). Bulk-onboard
    a partner from an existing v2 dump. Carries ``eligible``/``status``/``ineligible_reasons``/
    ``lenders``/``score`` per row (latest logic ported from
    ``abhinav/migration-ineligible-reasons``).
  * **papq** — a pre-approved-offer CSV/TXT (``mobile, partner, partner_active, amounts,
    offer_expiry_dates, offer_count, lenders, ...``). Pre-approved rows are eligible by
    definition; offer details ride along in the payload.

Both normalize mobiles (strip 91/+91/0 prefixes, keep 10-digit), map each row to an
``eligibility_input`` payload and insert it. The distinct ELIGIBLE mobiles are then
(optionally) rebuilt through ``CascadeBuildService`` so ``recommendations_summary`` reflects
the new eligibility — the same precompute + read model as the bureau pipeline
(``recommend_pipeline``). Only ELIGIBLE rows drive a rebuild; INELIGIBLE rows are still
persisted (with their reasons) for audit but never gate a partner in.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass

import pandas as pd

from app.clients import gcs
from app.clients.database import acquire_connection
from app.config import get_settings
from app.repositories.eligibility_repository import EligibilityRepository
from app.services.recommend_pipeline import _build_service

logger = logging.getLogger(__name__)

VALID_MODES = {"migration", "papq"}

# Partner files name the phone column inconsistently; map any of these to "mobile" so a
# differently-named header doesn't silently yield zero ingested rows.
_MOBILE_ALIASES = (
    "mobile", "mobile_number", "mobile_no", "mobilenumber", "mobno",
    "phone", "phone_number", "phone_no", "phonenumber",
    "msisdn", "contact", "contact_number", "customer_mobile",
)


def _ensure_mobile_column(chunk: pd.DataFrame) -> bool:
    """If the chunk has no 'mobile' column, rename the first recognized alias to 'mobile'.
    Returns True if a mobile column is now present."""
    if "mobile" in chunk.columns:
        return True
    for alias in _MOBILE_ALIASES:
        if alias in chunk.columns:
            chunk.rename(columns={alias: "mobile"}, inplace=True)
            return True
    return False

# papq columns that are mapped explicitly; anything else is packed into payload["misc"].
_PAPQ_STANDARD_COLS = {
    "mobile", "partner", "partner_active", "amounts", "offer_expiry_dates",
    "offer_count", "user_id", "status", "ineligible_reasons", "lenders",
    "lender_ids", "lender_id",
}


@dataclass(frozen=True)
class UploadResult:
    mode: str
    partner: str | None
    source: str
    rows_read: int          # valid (mobile-parsed) rows in the file
    skipped: int            # rows dropped for an unparseable mobile
    eligibility_rows: int   # eligibility_input rows written
    mobiles: int            # distinct ELIGIBLE mobiles (build targets)
    built: int              # cascades written to recommendations_summary
    batch_run_id: str | None = None


# ── shared cleaning helpers ──────────────────────────────────────────────────
def _clean_mobiles(series: pd.Series) -> pd.Series:
    """Normalize a mobile column: strip quotes/non-digits, drop 91/+91/0 prefixes,
    keep only 10-digit numbers (others → NaN so the caller can drop them)."""
    s = series.astype(str).str.strip().str.lstrip("'")
    digits = s.str.replace(r"\D", "", regex=True)
    mask_91 = (digits.str.len() == 12) & digits.str.startswith("91")
    digits = digits.where(~mask_91, digits.str[2:])
    mask_0 = (digits.str.len() == 11) & digits.str.startswith("0")
    digits = digits.where(~mask_0, digits.str[1:])
    return digits.where(digits.str.len() == 10)


def _clean_num(value) -> float | None:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _parse_lenders_field(v) -> list[str] | None:
    """Parse a lenders cell → list of canonical lender codes. Accepts a JSON dict
    ({"emi_3m": 1, "emi_6m": 0} → keep value==1), a JSON list, a Postgres array
    literal ``{a,b}``, or a pipe/comma-separated string. Empty/missing → None."""
    s = ("" if v is None else str(v)).strip()
    if not s or s.lower() in {"nan", "none"}:
        return None
    try:
        obj = json.loads(s)
    except (ValueError, TypeError):
        obj = None
    if isinstance(obj, dict):
        out = [str(k).strip().lower().replace(" ", "_")
               for k, val in obj.items() if val in (1, "1", True, 1.0)]
    elif isinstance(obj, list):
        out = [str(x).strip().lower().replace(" ", "_") for x in obj if str(x).strip()]
    else:
        out = [p.strip().strip("'\"").lower().replace(" ", "_")
               for p in s.strip("{}[]").replace("|", ",").split(",")]
    out = [p for p in out if p]
    return out or None


def _parse_pipe_amounts(val) -> list[int]:
    """'50000|75000|100000' → [50000, 75000, 100000]. Empty/null → []."""
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return []
    return [int(x) for x in str(val).split("|") if x.strip().lstrip("-").isdigit()]


def _parse_pipe_dates(val) -> list[str]:
    """'2026-06-30|2026-07-15' → ['2026-06-30', '2026-07-15'] (ISO strings). Empty/null → []."""
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return []
    out: list[str] = []
    for x in str(val).split("|"):
        x = x.strip()
        try:
            out.append(pd.Timestamp(x).date().isoformat())
        except (ValueError, TypeError):
            pass
    return out


# ── per-mode row → (mobile, payload, eligible) mapping ───────────────────────
@dataclass(frozen=True)
class _Row:
    mobile: str
    payload: dict
    eligible: bool


def parse_migration_chunk(chunk: pd.DataFrame, partner: str, source: str) -> list[_Row]:
    """Map one partner_recommendations_v2-format chunk → eligibility_input rows.

    Only the columns the cascade cares about are carried: partner (forced to the request
    partner), eligible/status, propensity (from ``propensity`` else ``score``), lenders and
    ineligible_reasons. INELIGIBLE rows keep the file's reason; ACTIVE rows drop it.
    """
    chunk = chunk.copy()
    chunk.columns = chunk.columns.str.lower().str.strip()
    if not _ensure_mobile_column(chunk):
        return []
    chunk["mobile"] = _clean_mobiles(chunk["mobile"])
    valid = chunk.dropna(subset=["mobile"])
    if valid.empty:
        return []

    part = partner.strip().upper()
    has_lenders = "lenders" in valid.columns
    rows: list[_Row] = []
    for r in valid.to_dict("records"):
        eligible = int(_clean_num(r.get("eligible")) or 0) if r.get("eligible") is not None else 1
        status = str(r.get("status", "ACTIVE")).strip().upper()
        if status not in {"ACTIVE", "INELIGIBLE"}:
            status = "ACTIVE"
        is_eligible = eligible == 1 and status == "ACTIVE"

        payload: dict = {"partner": part, "eligible": is_eligible, "status": status,
                         "source": source}
        prop = _clean_num(r.get("propensity"))
        if prop is None:
            prop = _clean_num(r.get("score"))
        if prop is not None:
            payload["propensity"] = prop
        if has_lenders:
            lenders = _parse_lenders_field(r.get("lenders"))
            if lenders:
                payload["lenders"] = lenders
        if not is_eligible:
            reason = r.get("ineligible_reasons")
            reason = None if reason is None else str(reason).strip()
            if reason and reason.lower() not in {"nan", "none"}:
                payload["ineligible_reasons"] = reason
        rows.append(_Row(mobile=str(r["mobile"]), payload=payload, eligible=is_eligible))
    return rows


def parse_papq_chunk(chunk: pd.DataFrame, partner: str | None, source: str) -> list[_Row]:
    """Map one papq CSV/TXT chunk → eligibility_input rows. Pre-approved offers are eligible
    by definition; offer amounts / expiry dates / count are stored on the payload.

    ``partner`` may be None to take the partner per-row from the file (a mixed-partner file);
    otherwise every row is forced to the request partner.
    """
    chunk = chunk.copy()
    chunk.columns = chunk.columns.str.lower().str.strip()
    if not _ensure_mobile_column(chunk):
        return []
    chunk["mobile"] = _clean_mobiles(chunk["mobile"])
    valid = chunk.dropna(subset=["mobile"])
    if valid.empty:
        return []

    forced = partner.strip().upper() if partner else None
    extra_cols = [c for c in valid.columns if c not in _PAPQ_STANDARD_COLS]
    rows: list[_Row] = []
    for r in valid.to_dict("records"):
        part = forced or str(r.get("partner", "")).strip().upper()
        if not part:
            continue
        active = r.get("partner_active")
        is_active = True if active is None else str(active).strip() not in {"0", "0.0", "false", "False", ""}
        status = str(r.get("status", "ACTIVE")).strip().upper() if r.get("status") is not None else "ACTIVE"
        is_eligible = is_active and status != "INELIGIBLE"

        payload: dict = {"partner": part, "eligible": is_eligible, "status": status,
                         "source": source}
        amounts = _parse_pipe_amounts(r.get("amounts"))
        if amounts:
            payload["offer_amounts"] = amounts
        expiry = _parse_pipe_dates(r.get("offer_expiry_dates"))
        if expiry:
            payload["offer_expiry_dates"] = expiry
        offer_count = _clean_num(r.get("offer_count"))
        if offer_count is not None:
            payload["offer_count"] = int(offer_count)
        lenders = _parse_lenders_field(r.get("lenders"))
        if lenders:
            payload["lenders"] = lenders
        misc = {c: r[c] for c in extra_cols
                if r.get(c) is not None and not (isinstance(r.get(c), float) and math.isnan(r[c]))}
        if misc:
            payload["misc"] = {k: (str(v) if not isinstance(v, (int, float, bool)) else v)
                               for k, v in misc.items()}
        if not is_eligible:
            reason = r.get("ineligible_reasons")
            reason = None if reason is None else str(reason).strip()
            if reason and reason.lower() not in {"nan", "none"}:
                payload["ineligible_reasons"] = reason
        rows.append(_Row(mobile=str(r["mobile"]), payload=payload, eligible=is_eligible))
    return rows


# ── file streaming ───────────────────────────────────────────────────────────
def _parse_gcs_path(gcs_path: str) -> tuple[str, str]:
    """'bucket/folder/file.txt' or 'gs://bucket/folder/file.txt' → (bucket, blob_path)."""
    path = gcs_path.strip()
    if path.startswith("gs://"):
        path = path[len("gs://"):]
    bucket, _, blob = path.partition("/")
    if not bucket or not blob:
        raise ValueError(f"gcs_path must be 'bucket/blob': got {gcs_path!r}")
    return bucket, blob


_REMOTE_SCHEMES = ("gs://", "gcs://")


def _is_remote_url(path: str | None) -> bool:
    return bool(path) and path.strip().lower().startswith(_REMOTE_SCHEMES)


def _route_gcs_url(local_path: str | None, gcs_path: str | None) -> tuple[str | None, str | None]:
    """A gs://gcs:// URL must be read through the authenticated GCS client (blob.open),
    never handed to pandas as a path (that needs the optional fsspec/gcsfs deps + separate
    ADC auth that isn't configured — GCS creds are the inline service-account JSON, not ADC).
    If such a URL arrives in local_path, move it to gcs_path."""
    if _is_remote_url(local_path):
        return None, local_path
    return local_path, gcs_path


def _stream_chunks(*, local_path: str | None, gcs_path: str | None, sep: str, chunk_size: int):
    # Hard guard: a remote URL must NEVER reach the local pandas reader (that path calls
    # pd.read_csv(url), which fails with "Missing optional dependency 'fsspec'"). _route_gcs_url
    # should have moved it already; this makes a leak a clear error instead of an opaque one.
    if _is_remote_url(local_path):
        raise ValueError(
            f"remote URL {local_path!r} must be read via gcs_path (authenticated GCS client), "
            "not local_path")
    if local_path:
        yield from gcs.stream_txt_chunks_from_disk(local_path, chunk_size=chunk_size, sep=sep)
    elif gcs_path:
        bucket, blob = _parse_gcs_path(gcs_path)
        yield from gcs.stream_txt_chunks(blob, chunk_size=chunk_size, bucket_name=bucket, sep=sep)
    else:
        raise ValueError("provide either local_path or gcs_path")


# ── orchestrator ─────────────────────────────────────────────────────────────
async def upload(
    *,
    mode: str,
    partner: str | None,
    source: str,
    local_path: str | None = None,
    gcs_path: str | None = None,
    sep: str | None = None,
    build: bool = True,
    batch_run_id: str | None = None,
    progress_cb=None,
) -> UploadResult:
    """Stream the file, insert eligibility_input rows, then (optionally) rebuild the cascade
    for every distinct ELIGIBLE mobile. Runs the whole file in ONE connection/txn scope."""
    if mode not in VALID_MODES:
        raise ValueError(f"mode must be one of {sorted(VALID_MODES)}")
    if mode == "migration" and not partner:
        raise ValueError("migration upload requires a partner")
    # Tolerate a GCS URL passed in local_path (see _route_gcs_url).
    local_path, gcs_path = _route_gcs_url(local_path, gcs_path)
    resolved_sep = sep if sep is not None else ("\t" if mode == "migration" else ",")
    chunk_size = get_settings().chunk_size

    logger.info("eligibility_upload: start",
                extra={"mode": mode, "partner": partner, "source": source,
                       "local_path": local_path, "gcs_path": gcs_path, "build": build})

    rows_read = 0
    written = 0
    chunks_seen = 0
    total_source_rows = 0
    first_columns: list[str] | None = None
    eligible_mobiles: set[str] = set()
    built = 0

    async with acquire_connection(purpose="eligibility_upload") as conn:
        repo = EligibilityRepository(conn)
        for chunk in _stream_chunks(local_path=local_path, gcs_path=gcs_path,
                                    sep=resolved_sep, chunk_size=chunk_size):
            chunk_len = len(chunk)
            chunks_seen += 1
            total_source_rows += chunk_len
            if first_columns is None:
                first_columns = [str(c).strip().lower() for c in chunk.columns]
                # Surface the file's actual header so a "0 ingested" run is diagnosable:
                # the parser needs a 'mobile' column (and papq offer columns) to produce rows.
                logger.info("eligibility_upload: file columns",
                            extra={"mode": mode, "columns": first_columns,
                                   "has_mobile": "mobile" in first_columns})
            parsed = (parse_migration_chunk(chunk, partner, source) if mode == "migration"
                      else parse_papq_chunk(chunk, partner, source))
            rows_read += len(parsed)
            for row in parsed:
                await repo.insert(mobile=row.mobile, source=source, payload=row.payload,
                                  batch_run_id=batch_run_id)
                written += 1
                if row.eligible:
                    eligible_mobiles.add(row.mobile)
            logger.info("eligibility_upload: chunk done",
                        extra={"mode": mode, "rows_in_chunk": chunk_len,
                               "parsed": len(parsed), "written_so_far": written})

        if written == 0:
            # Nothing ingested — say WHY (empty file, wrong delimiter, or no 'mobile' column)
            # so it isn't a silent no-op.
            has_mobile_col = bool(first_columns) and any(c in _MOBILE_ALIASES for c in first_columns)
            reason = ("no rows read from the file (empty or unreadable)" if total_source_rows == 0
                      else (f"file has no mobile column (looked for {list(_MOBILE_ALIASES)}) — "
                            f"got columns {first_columns}" if not has_mobile_col
                            else "rows present but every mobile was invalid/blank"))
            logger.warning("eligibility_upload: nothing ingested",
                           extra={"mode": mode, "source": source, "chunks": chunks_seen,
                                  "source_rows": total_source_rows, "reason": reason,
                                  "sep": repr(resolved_sep)})

        if progress_cb:
            await progress_cb(50, f"ingested {written} eligibility rows")

        if build and eligible_mobiles:
            build_service = _build_service(conn)
            for mobile in sorted(eligible_mobiles):
                outcome = await build_service.build_for_mobile(mobile)
                if outcome.built:
                    built += 1
        if progress_cb:
            await progress_cb(95, f"built {built} cascades")

    # skipped = rows we couldn't parse a mobile for (streamed count is not retained per-chunk;
    # rows_read counts parsed rows, so skipped is derived only when meaningful).
    result = UploadResult(
        mode=mode, partner=(partner.strip().upper() if partner else None), source=source,
        rows_read=rows_read, skipped=0, eligibility_rows=written,
        mobiles=len(eligible_mobiles), built=built, batch_run_id=batch_run_id,
    )
    logger.info("eligibility_upload: done", extra={
        "mode": mode, "partner": result.partner, "source": source,
        "eligibility_rows": written, "mobiles": result.mobiles, "built": built})
    return result
