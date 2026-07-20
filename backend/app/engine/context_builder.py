"""Context builder (§7.2) — eligibility_input history → EligibilityContext.

eligibility_input is append-only; the LATEST row per partner wins (rows are read
newest-first). Payload contract — carried from partner-recommender's derivation and
to be reconciled exactly during the eligibility-ingestion port:

    {
      "partner": "MONEYVIEW",            -- required; upper-cased partner code
      "eligible": true,                  -- computed-eligibility flag (run_checks); makes
                                         --   is_eligible() true even with no PQ/lenders
      "pq": "PQ1" | "PQ2" | null,        -- PQ tier, if the partner has one
      "lenders": ["ZYPE"]                -- eligible sub-lenders; list OR
                | {"ZYPE": 1, "RAMFIN": 0}    {code: 0|1} map (0 = ineligible)
      "propensity": 72,                  -- numeric 0–100 score (computed upstream);
                                         --   classified into a band here
      "propensity_band": "HIGH" | "LOW", -- OR an already-classified partner band
      "lender_bands": {"ZYPE": "HIGH"},  -- optional already-classified lender bands
      "lender_propensity": {"ZYPE": 80}  -- OR numeric lender scores to classify
    }

Propensity is calculated for ALL partners/lenders (manager feedback — Prefr was
only an example), so every partner's band is kept; there is no user-level band.
An explicit `propensity_band` (already classified upstream) always wins; otherwise
the numeric `propensity` score is classified via propensity_config thresholds
(§6.6). Rows with no partner are skipped with a warning.
"""

from __future__ import annotations

import logging
from typing import Mapping

from app.engine.context import EligibilityContext
from app.engine.propensity import classify_band
from app.models.eligibility import EligibilityInput

logger = logging.getLogger(__name__)


def _eligible_lenders(raw) -> frozenset[str]:
    if isinstance(raw, dict):
        return frozenset(str(k).upper() for k, v in raw.items() if v)
    if isinstance(raw, (list, tuple, set)):
        return frozenset(str(x).upper() for x in raw)
    return frozenset()


def build(
    rows: list[EligibilityInput],
    thresholds: Mapping | None = None,
) -> EligibilityContext:
    """Build the per-user context from eligibility rows ordered newest-first.

    `thresholds` is propensity_config.thresholds (e.g. {"high_min": 60}); it drives
    score→band classification. None falls back to the default cutoff.
    """
    partner_pq: dict[str, str | None] = {}
    partner_lenders: dict[str, frozenset[str]] = {}
    partner_bands: dict[str, str] = {}
    lender_bands: dict[str, dict[str, str]] = {}
    eligible_partners: set[str] = set()

    for row in rows:
        payload = row.payload or {}
        partner = payload.get("partner")
        if not partner:
            logger.warning(
                "context_builder: eligibility row without partner — skipped",
                extra={"eligibility_id": row.id, "mobile": row.mobile, "source": row.source},
            )
            continue
        partner = str(partner).upper()
        if partner in partner_pq:
            continue  # newest-first: an earlier (newer) row already covered this partner

        if payload.get("eligible"):
            eligible_partners.add(partner)
        partner_pq[partner] = payload.get("pq")
        lenders = _eligible_lenders(payload.get("lenders"))
        if lenders:
            partner_lenders[partner] = lenders
        # partner-grain band: an explicit band wins; else classify the numeric score
        band = payload.get("propensity_band")
        if band:
            partner_bands[partner] = str(band).upper()
        else:
            derived = classify_band(payload.get("propensity"), thresholds)
            if derived:
                partner_bands[partner] = derived

        # lender-grain bands: explicit lender_bands win; else classify lender_propensity
        lb: dict[str, str] = {}
        raw_lb = payload.get("lender_bands")
        if isinstance(raw_lb, dict) and raw_lb:
            lb = {str(k).upper(): str(v).upper() for k, v in raw_lb.items() if v}
        raw_lp = payload.get("lender_propensity")
        if isinstance(raw_lp, dict) and raw_lp:
            for k, v in raw_lp.items():
                key = str(k).upper()
                if key not in lb:  # explicit band already set for this lender wins
                    d = classify_band(v, thresholds)
                    if d:
                        lb[key] = d
        if lb:
            lender_bands[partner] = lb

    return EligibilityContext(
        partner_pq=partner_pq,
        partner_lenders=partner_lenders,
        partner_bands=partner_bands,
        lender_bands=lender_bands,
        eligible_partners=frozenset(eligible_partners),
    )
