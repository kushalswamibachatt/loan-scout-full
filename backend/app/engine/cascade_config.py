"""In-memory cascade config snapshot + validation (§7.3 config loader contract).

A ``CascadeConfig`` is an immutable snapshot of the four config tables, indexed for
the engine's access pattern (levels/constituents by cohort). ``validate()`` returns
human-readable issues; ERROR-level issues mean the config must not serve traffic.

Checks:
  • per experiment: active arm weights sum to 100 (ERROR); exactly one control (WARN)
  • exactly one active experiment overall — A1: one at a time (ERROR if several)
  • every constituent with an attribute references an active partner_attributes row (ERROR)
  • weighted levels where a constituent has no weight (WARN — split falls back to random)
  • a level whose constituent count exceeds max_constituents (WARN — split will cap)
  • levels with no active constituents (WARN)

Value/domain rules moved here from DB CHECK constraints (enforced at load, not the DB):
  • cohort arm weight in [0, 100] (ERROR)
  • level split_type in {fixed, random, weighted, propensity} (ERROR)
  • level max_constituents NULL or >= 1 (ERROR)
  • constituent_index >= 1 (ERROR)
  • level-experiment variant split_type valid (ERROR)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.models.cohort import Cohort
from app.models.constituent import Constituent
from app.models.level import CascadeLevel
from app.models.level_experiment import LevelExperimentVariant
from app.models.partner_attribute import PartnerAttribute

_HUNDRED = Decimal("100")
_VALID_SPLITS = {"fixed", "random", "weighted", "propensity"}


@dataclass(frozen=True)
class ConfigIssue:
    severity: str      # ERROR | WARN
    message: str


@dataclass(frozen=True)
class CascadeConfig:
    cohorts: list[Cohort] = field(default_factory=list)
    levels: dict[str, list[CascadeLevel]] = field(default_factory=dict)          # cohort_id -> sorted levels
    constituents: dict[str, list[Constituent]] = field(default_factory=dict)     # cohort_id -> sorted constituents
    attributes: list[PartnerAttribute] = field(default_factory=list)
    level_experiments: dict[str, list[LevelExperimentVariant]] = field(default_factory=dict)  # cohort_id -> variants

    # ── lookups ──────────────────────────────────────────────────────────────
    def experiments(self) -> dict[str, list[Cohort]]:
        """Active arms grouped by experiment_name."""
        out: dict[str, list[Cohort]] = {}
        for c in self.cohorts:
            if c.is_active == 1:
                out.setdefault(c.experiment_name, []).append(c)
        return out

    def single_experiment(self) -> tuple[str, list[Cohort]] | None:
        """The one active experiment (A1), or None if zero/several."""
        exps = self.experiments()
        if len(exps) != 1:
            return None
        name, arms = next(iter(exps.items()))
        return name, arms

    def levels_for(self, cohort_id: str) -> list[CascadeLevel]:
        return [l for l in self.levels.get(cohort_id, []) if l.is_active == 1]

    def constituents_for(self, cohort_id: str, level_no: int) -> list[Constituent]:
        return [
            c for c in self.constituents.get(cohort_id, [])
            if c.level_no == level_no and c.is_active == 1
        ]

    def level_variants(self, cohort_id: str, level_no: int) -> list[LevelExperimentVariant]:
        """Active level-experiment variants at (cohort_id, level_no); [] if none."""
        return [
            v for v in self.level_experiments.get(cohort_id, [])
            if v.level_no == level_no and v.is_active == 1
        ]

    def attribute_exists(self, partner: str, attribute: str) -> bool:
        return any(
            a.partner == partner and a.attribute == attribute and a.is_active == 1
            for a in self.attributes
        )

    # ── validation ───────────────────────────────────────────────────────────
    def validate(self) -> list[ConfigIssue]:
        issues: list[ConfigIssue] = []
        exps = self.experiments()

        if not exps:
            issues.append(ConfigIssue("ERROR", "no active experiment configured"))
        elif len(exps) > 1:
            issues.append(ConfigIssue(
                "ERROR",
                f"multiple active experiments ({sorted(exps)}) — A1 assumes one at a time",
            ))

        for name, arms in exps.items():
            total = sum((a.weight for a in arms), Decimal("0"))
            if total != _HUNDRED:
                issues.append(ConfigIssue(
                    "ERROR", f"experiment '{name}': arm weights sum to {total}, expected 100",
                ))
            controls = [a for a in arms if a.is_control == 1]
            if len(controls) != 1:
                issues.append(ConfigIssue(
                    "WARN", f"experiment '{name}': {len(controls)} control arms, expected exactly 1",
                ))
            # value rule (was DB CHECK ck_cohorts_weight_range): weight in [0, 100]
            for a in arms:
                if not (Decimal("0") <= a.weight <= _HUNDRED):
                    issues.append(ConfigIssue(
                        "ERROR",
                        f"experiment '{name}': arm '{a.cohort_id}' weight {a.weight} out of range [0, 100]",
                    ))

        for cohort_id, levels in self.levels.items():
            for level in levels:
                if level.is_active != 1:
                    continue
                # value rules (were DB CHECKs ck_levels_split_type / ck_levels_max_constituents)
                if level.split_type not in _VALID_SPLITS:
                    issues.append(ConfigIssue(
                        "ERROR",
                        f"{cohort_id} L{level.level_no}: invalid split_type '{level.split_type}' "
                        f"(expected one of {sorted(_VALID_SPLITS)})",
                    ))
                if level.max_constituents is not None and level.max_constituents < 1:
                    issues.append(ConfigIssue(
                        "ERROR",
                        f"{cohort_id} L{level.level_no}: max_constituents={level.max_constituents} must be >= 1",
                    ))
                cons = self.constituents_for(cohort_id, level.level_no)
                if not cons:
                    issues.append(ConfigIssue(
                        "WARN", f"{cohort_id} L{level.level_no}: no active constituents",
                    ))
                if level.max_constituents is not None and len(cons) > level.max_constituents:
                    issues.append(ConfigIssue(
                        "WARN",
                        f"{cohort_id} L{level.level_no}: {len(cons)} constituents exceed "
                        f"max_constituents={level.max_constituents} (split will cap)",
                    ))
                if level.split_type == "weighted" and any(c.weight is None for c in cons):
                    issues.append(ConfigIssue(
                        "WARN",
                        f"{cohort_id} L{level.level_no}: weighted split but a constituent "
                        "has no weight (falls back to random)",
                    ))

        for cohort_id, cons in self.constituents.items():
            seen: dict[tuple, str] = {}
            for c in cons:
                if c.is_active != 1:
                    continue
                # value rule (was DB CHECK ck_constituents_index): index >= 1
                if c.constituent_index < 1:
                    issues.append(ConfigIssue(
                        "ERROR",
                        f"{cohort_id} L{c.level_no}: constituent_index {c.constituent_index} must be >= 1",
                    ))
                if c.attribute is not None and not self.attribute_exists(c.partner, c.attribute):
                    issues.append(ConfigIssue(
                        "ERROR",
                        f"{cohort_id} L{c.level_no} #{c.constituent_index}: attribute "
                        f"{c.partner}/{c.attribute} not in partner_attributes",
                    ))
                # Confirmed rule: a constituent identity never repeats across the cascade.
                ident = (c.partner.upper(), (c.lender or "").upper(),
                         (c.attribute or "").upper(), (c.propensity_band or "").upper())
                where = f"L{c.level_no} #{c.constituent_index}"
                if ident in seen:
                    issues.append(ConfigIssue(
                        "ERROR",
                        f"{cohort_id}: duplicate constituent identity "
                        f"{'/'.join(x for x in ident if x)} at {seen[ident]} and {where}",
                    ))
                else:
                    seen[ident] = where

        # level-grain experiments (overlapping): each is an independent experiment
        # with its OWN salt; its variants must sum to 100 and share one name.
        cohort_exp = {c.cohort_id: c.experiment_name for c in self.cohorts}
        for cohort_id, variants in self.level_experiments.items():
            by_level: dict[int, list[LevelExperimentVariant]] = {}
            for v in variants:
                if v.is_active == 1:
                    by_level.setdefault(v.level_no, []).append(v)
            for level_no, arms in by_level.items():
                loc = f"{cohort_id} L{level_no} experiment"
                total = sum((a.weight for a in arms), Decimal("0"))
                if total != _HUNDRED:
                    issues.append(ConfigIssue(
                        "ERROR", f"{loc}: variant weights sum to {total}, expected 100"))
                names = {a.experiment_name for a in arms}
                if len(names) > 1:
                    issues.append(ConfigIssue(
                        "ERROR", f"{loc}: variants must share one experiment_name, found {sorted(names)}"))
                elif next(iter(names)) == cohort_exp.get(cohort_id):
                    issues.append(ConfigIssue(
                        "WARN",
                        f"{loc}: experiment_name '{next(iter(names))}' equals the cohort "
                        "experiment — salts must differ for independent (orthogonal) results"))
                controls = [a for a in arms if a.is_control == 1]
                if len(controls) != 1:
                    issues.append(ConfigIssue(
                        "WARN", f"{loc}: {len(controls)} control variants, expected exactly 1"))
                for a in arms:
                    if a.split_type not in _VALID_SPLITS:
                        issues.append(ConfigIssue(
                            "ERROR", f"{loc}: variant '{a.variant_id}' invalid split_type '{a.split_type}'"))
        return issues

    def has_errors(self) -> bool:
        return any(i.severity == "ERROR" for i in self.validate())
