"""CONTROL parity (§12 / §15.1) — reproduce partner-recommender's legacy serve order.

Production today ranks a user's ACTIVE partners with an ordered priority_rules table
(the PriorityResolver): rules are evaluated in eval_order ASC, the first assignment
per partner wins, partners matched by no rule sink to last, then rows are sorted and
compressed to 1..N. Porting it here lets the CONTROL cohort serve exactly what
production serves today, so the new cohorts A/B against a faithful baseline instead
of a hand-built stand-in.

Ported faithfully from api/services/priority_resolver.py. One intentional divergence:
`experiment`-type conditions require the upstream user-service and evaluate False here
(exactly as the legacy resolver does when user_id / user-service is unavailable). Real
parity for experiment rules needs that integration; every other condition type
(attribute / cohort_split / partner_active / all / any) is reproduced exactly.

Rows are built from the user's eligibility payloads (latest per partner) — the
loan-scout equivalent of the legacy summary_v2 rows the resolver reads.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import date
from typing import Any

from app.models.eligibility import EligibilityInput
from app.models.priority_rule import PriorityRule

logger = logging.getLogger(__name__)


def rows_from_eligibility(rows: list[EligibilityInput]) -> list[dict]:
    """Build one partner row per active partner from eligibility payloads.

    `rows` are newest-first (eligibility_input is append-only); the latest payload
    per partner wins — the same rule the context builder uses.
    """
    seen: set[str] = set()
    out: list[dict] = []
    for r in rows:
        payload = r.payload or {}
        partner = payload.get("partner")
        if not partner:
            continue
        partner = str(partner).upper()
        if partner in seen:
            continue
        seen.add(partner)
        row = dict(payload)
        row["partner"] = partner
        out.append(row)
    return out


class LegacyParityResolver:
    """Faithful port of PriorityResolver — priority assignment over active partners."""

    def __init__(self, rules: list[PriorityRule]):
        self._rules = sorted(rules, key=lambda r: r.eval_order)
        # DEFAULT priority map from the unconditional fallback rule — secondary sort key.
        self._default_priority: dict[str, int] = {}
        for rule in rules:
            if not (rule.condition or {}):
                for entry in rule.ordering or []:
                    p = entry.get("partner")
                    if p and p != "$self":
                        self._default_priority.setdefault(p, entry["priority"])

    def resolve(self, rows: list[dict], mobile: str, user_id: int | None = None) -> list[dict]:
        """Assign effective_priority to each partner row, sort, and compress to 1..N."""
        assigned: dict[str, int] = {}
        active_partners = {r["partner"] for r in rows}
        rows_by_partner = {r["partner"]: r for r in rows}

        # experiment-type conditions need the user-service; without it they are False
        # (legacy behaviour). We never call out here — parity for experiment rules is
        # the documented gap.
        experiment_cohorts: dict[str, str | None] = {}

        for rule in self._rules:
            ordering = rule.ordering or []
            if any(e.get("partner") == "$self" for e in ordering):
                # per-partner mode
                self_priority = next(e["priority"] for e in ordering if e.get("partner") == "$self")
                for partner, row in rows_by_partner.items():
                    if partner not in assigned and self._eval_condition(
                        rule.condition or {}, row, mobile, experiment_cohorts, rows_by_partner
                    ):
                        assigned[partner] = self_priority
            else:
                # global mode
                if self._eval_condition(
                    rule.condition or {}, None, mobile, experiment_cohorts, rows_by_partner
                ):
                    for entry in ordering:
                        p = entry.get("partner")
                        if p and p in active_partners and p not in assigned:
                            assigned[p] = entry["priority"]

        # partners matched by no rule sink to last
        max_key = max(assigned.values(), default=0)
        for partner in active_partners:
            assigned.setdefault(partner, max_key + 1)

        rows.sort(key=lambda r: (assigned[r["partner"]], self._default_priority.get(r["partner"], 999)))
        for i, row in enumerate(rows, 1):
            row["effective_priority"] = i
        return rows

    # ── condition evaluation (ported) ─────────────────────────────────────────
    def _eval_condition(self, condition, row, mobile, experiment_cohorts, rows_by_partner):
        if not condition:
            return True
        if "all" in condition:
            return all(self._eval_single(c, row, mobile, experiment_cohorts, rows_by_partner)
                       for c in condition["all"])
        if "any" in condition:
            return any(self._eval_single(c, row, mobile, experiment_cohorts, rows_by_partner)
                       for c in condition["any"])
        return self._eval_single(condition, row, mobile, experiment_cohorts, rows_by_partner)

    def _eval_single(self, cond, row, mobile, experiment_cohorts, rows_by_partner):
        t = cond.get("type", "attribute")
        if t == "experiment":
            return False        # no user-service here — documented parity gap
        if t == "partner_active":
            partner = cond.get("partner", "")
            want = cond.get("active", True)
            is_active = bool(rows_by_partner) and partner in rows_by_partner
            return is_active if want else not is_active
        if t == "attribute":
            return self._check_attribute(cond, row, rows_by_partner)
        if t == "cohort_split":
            bucket = int(hashlib.md5(mobile.encode()).hexdigest(), 16) % cond["hash_mod"]
            return bucket == cond["cohort_value"]
        logger.warning("legacy_parity: unknown condition type", extra={"type": t})
        return False

    def _check_attribute(self, cond, row, rows_by_partner):
        src = cond.get("source", "rec_field")
        field = cond.get("field", "")
        op = cond.get("operator", "eq")
        expected = cond.get("value")

        if src == "rec_field":
            actual: Any = row.get(field) if row else None
        elif src == "lenders":
            actual = (row.get("lenders") or {}).get(field, 0) if row else None
        elif src == "partner_lenders":
            target = (rows_by_partner or {}).get(cond.get("partner", ""))
            actual = (target.get("lenders") or {}).get(field, 0) if target else 0
        elif src == "runtime":
            actual = {"day_of_week": date.today().isoweekday()}.get(field)
        else:
            return False

        if actual is None:
            return False
        ops = {
            "eq": lambda a, b: a == b, "neq": lambda a, b: a != b,
            "gte": lambda a, b: a >= b, "lte": lambda a, b: a <= b,
            "gt": lambda a, b: a > b, "lt": lambda a, b: a < b,
            "in": lambda a, b: a in b, "exists": lambda a, b: True,
        }
        fn = ops.get(op)
        return fn(actual, expected) if fn else False
