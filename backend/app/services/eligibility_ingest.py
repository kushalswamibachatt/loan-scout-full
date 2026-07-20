"""Map run_checks results → eligibility_input rows (eligibility ingestion).

Each partner's ``run_checks()`` returns a customer-level DataFrame with at least
``customer_id, partner, eligible, propensity`` (plus ``lenders`` for the partners that
carry sub-lenders). This turns the ELIGIBLE rows into the ``eligibility_input`` payload
the cascade's context builder reads:

    {"partner": ..., "eligible": true, "propensity": <0-100|null>, "lenders": [...]?}

``customer_id`` is the user's mobile (the master builders set it from the bureau
report). We only ingest eligible rows — an ineligible partner simply gets no
eligibility_input row, so the cascade never considers it.
"""

from __future__ import annotations

import logging
import math

import pandas as pd

from app.repositories.eligibility_repository import EligibilityRepository

logger = logging.getLogger(__name__)


def _clean_num(value) -> float | None:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _clean_lenders(value) -> list[str] | None:
    if isinstance(value, (list, tuple, set)):
        cleaned = [str(x) for x in value if x is not None and str(x) != ""]
        return cleaned or None
    return None


def results_to_payloads(results: pd.DataFrame) -> dict[str, list[dict]]:
    """Group ELIGIBLE result rows by mobile → list of eligibility_input payloads."""
    out: dict[str, list[dict]] = {}
    if results is None or results.empty:
        return out
    has_lenders = "lenders" in results.columns
    for _, row in results.iterrows():
        try:
            eligible = int(row.get("eligible", 0) or 0)
        except (TypeError, ValueError):
            eligible = 0
        if eligible != 1:
            continue
        mobile = row.get("customer_id")
        if mobile is None or (isinstance(mobile, float) and math.isnan(mobile)):
            continue
        mobile = str(mobile)
        payload: dict = {"partner": str(row["partner"]).upper(), "eligible": True}
        prop = _clean_num(row.get("propensity"))
        if prop is not None:
            payload["propensity"] = prop
        if has_lenders:
            lenders = _clean_lenders(row.get("lenders"))
            if lenders:
                payload["lenders"] = lenders
        out.setdefault(mobile, []).append(payload)
    return out


async def ingest_results(
    repo: EligibilityRepository, results: pd.DataFrame, *, source: str,
    batch_run_id: str | None = None,
) -> int:
    """Insert an eligibility_input row for every eligible (mobile, partner). Returns the
    number of rows written. eligibility_input is append-only; the context builder reads
    newest-per-partner, so re-running a dump layers fresh rows over stale ones. batch_run_id
    (when given) is stamped on each row's payload for run traceability."""
    payloads = results_to_payloads(results)
    written = 0
    for mobile, items in payloads.items():
        for payload in items:
            await repo.insert(mobile=mobile, source=source, payload=payload,
                              batch_run_id=batch_run_id)
            written += 1
    logger.info(
        "eligibility_ingest: rows written",
        extra={"source": source, "mobiles": len(payloads), "rows": written},
    )
    return written


def eligible_mobiles(results: pd.DataFrame) -> list[str]:
    """Distinct mobiles that have at least one eligible partner (build targets)."""
    return sorted(results_to_payloads(results).keys())
