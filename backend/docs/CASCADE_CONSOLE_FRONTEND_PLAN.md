# Cascade Console ("Hades") — Frontend Implementation Plan

Frontend for the **loan-scout** cascade engine. Design source: the manager's PRD prototype
**"Hades — Cascade Console"** (Ayushi Gupta), artifact
`https://claude.ai/public/artifacts/4eeb44f2-7035-49b1-a5b1-2ae115dc4a25`.

> **This revision** is written against **all five real screens** (overview, 01 cohorts, switches,
> 02 editor, 03 compare, 04 audit) — no longer reconstructed. The prototype is authoritative; we
> follow it. Audience is **managers only**.

---

## 0. Locked decisions (from review)

| # | Decision | Consequence |
|---|---|---|
| 1 | **Cohorts are deterministic segments** (by Acquisition / Credit profile / Activity) | Target model. **Backend is NOT changed now** — flag it; today it still assigns by hash+weight. |
| 2 | **Funnel/eligibility numbers** = user counts per cohort & level | Will come from a **new GET distribution API** later. **Not built now** — flag it; BFF stubs it. |
| 3 | **Audit impact** (before/after approval, Δ 3/7/14d) | Reuse existing measurement; add a version registry **later**. BFF logs versions now. |
| 4 | **Universal switches** | Real enforcement = 1 filter in `engine.build` **later**. **UI-only now** via BFF store. |

**Overarching rule:** the backend stays frozen for this phase. The **BFF (backend-for-frontend) is
the seam** — it proxies the endpoints that exist and *fills every gap with derived or stubbed data,
each clearly flagged*. The frontend is built in full now; the flagged backend milestones (§6) drop
in later with **no frontend change**.

---

## 1. What loan-scout has today (ground truth)

Read from the code, so the plan is honest about the seam:

- **Config tables:** `cascade_cohorts` (arm: `weight, is_control, experiment_name` — *no segment
  rule*), `cascade_levels` (`split_type ∈ fixed|random|weighted|propensity`, `split_config`,
  `advance_condition`, `max_constituents`), `cascade_constituents` (`partner, lender, attribute,
  propensity_band, weight, gate_spec, is_active`), `cascade_level_experiments` (per-level A/B),
  `partner_attributes`, `propensity_config`, `priority_rules`.
- **Assignment** (`engine/assigner.py`): deterministic **SHA-256 hash of `entity_id:experiment` →
  bucket 0–99 → weighted arm**. Stable/sticky, but distribution is by weight, **not by
  characteristics**.
- **Engine** (`engine/engine.py`): per level → **gate** (`gate.passes(gate_spec, partner, ctx)`) →
  **split** (order by `split_type`) → emit → dedupe. *This gate line is the exact hook for universal
  switches.*
- **Outcomes:** `recommendations_summary.status` (SERVED→APPROVED/DISBURSED/…), with `cohort_id,
  level_no, experiment_tags, offer_amount, created_at`. `MeasurementService` computes
  served/approved/rate/lift/winner per arm.
- **Write path:** `POST /admin/config/apply` — batch ops in one transaction, revalidate, commit-or-409.
- **No** full-config GET, **no** config-version registry, **no** user-distribution counts, **no**
  universal-switch model.

Base path `/{API_ROOT_PATH}/api/v1` (default `/loan-scout/api/v1`); auth header `X-Api-Key`; probes
at root.

---

## 2. Screen specs (from the real PRD) + how the BFF serves each now

### Overview
GATE / ORDER / SPILL explainer + config health. **Now:** `GET /admin/config/report`, `/readinessProbe`.

### 01 · Cohorts
Cohorts = deterministic segments over **Acquisition · Credit profile · Activity**, MECE, versioned
("v13"). Donut of the base split + `N cohorts · M segments`. Coverage guardrail (overlap / no-cohort
/ covered). **"Implement cohort changes"** = apply *definitions only*, all cohorts at once; changed
cohorts keep their last/default cascade until edited in §02.
- **Now (BFF):** cohort list + segment predicates + population % served from a **BFF store**
  (segments are a BFF concept until the backend adds them); MECE computed client-side.
- **Later:** segment model + population counts (§6.1, §6.2).

### Switches — "Universal switches"
Turn off a **partner [· lender · product · propensity]** everywhere at once; partner required, rest
"any"; matches shown struck-through in §02.
- **Now (BFF):** switches stored in the BFF; editor cross-references to strike matches through.
  *Does not stop serving yet* — display only.
- **Later:** `universal_switches` table + one filter in `engine.build` (§6.4).

### 02 · Editor — "Cascade editor"
Per-cohort full-width sections. Each: a **waterfall** (`Enters 450K → served per level/constituent →
out`, `served X · +N vs baseline`); **levels** with split `Fixed | Weighted | Propensity` (+ gate ≥N);
**constituents** (`partner · lender · offer · prop · weight`, on/off toggle, per-row **`elig ~%`**);
`+ constituent`, `+ Level`, `+ Cascade variant (split cohort x/y)`. Right: **Coverage guardrail**
(`validate()` → BLOCKING = overlap/dead-end, NOTICES = uncovered/warnings) + **"Implement cascade
config"** (cascades only, versioned to Audit).
- **Now:** structure loads via a BFF `GET /config` (proxying `ConfigService.load()` once §6 lands, or
  BFF-composed from the arm/level/constituent reads); **waterfall + `elig ~%` are stubbed** and clearly
  labelled "sample"; save posts `config/apply`; validation via `config/report`.
- **Later:** distribution/eligibility API (§6.2) for real numbers; grain-scoped versioned apply (§6.3).

### 03 · Comparison
Read-only **side-by-side of 2–3 cohorts** (waterfalls, splits, where users land), edits sync with the
editor. **Not** the per-mobile shadow diff. Reuses config + the same (stubbed-now) waterfall.

### 04 · Audit & impact
Versioned config log (v8…v13: author, date, change, scope) with **post-go-live approval** (@start vs
after, overall + 1st-partner, Δ 3/7/14d, sample size, status `measuring | promoted | rolled back`).
- **Now:** BFF **version log** (written on each Implement); approval columns `measuring…/N/A`.
- **Later:** `config_versions` + windowed approval reusing `MeasurementService` (§6.3).

---

## 3. Gap register (what to build, and where)

| Need | Now — frontend / BFF | Later — backend milestone |
|---|---|---|
| Load current config | BFF `GET /config` (compose from arm/level/constituent reads) | expose `ConfigService.load()` as `GET /admin/config` |
| Cohort **segments** (characteristics → membership) | BFF stores predicates; assignment is display-only | `segment_spec` on cohort + attribute-based assignment (replaces hash+weight) |
| Cohort **population %** / donut | stubbed "sample" counts | **GET distribution API** (counts per segment/cohort) |
| Editor **waterfall + `elig ~%`** | stubbed "sample", labelled | distribution + eligibility-rate API |
| **Universal switches** | BFF store, editor strike-through (display only) | `universal_switches` table + filter in `engine.build` |
| **Config versioning** (2 grains) | BFF version log | `config_versions` + grain-scoped, versioned apply |
| **Audit impact** (Δ 3/7/14d) | `measuring…/N/A` placeholders | windowed before/after approval reusing `MeasurementService` |
| **Validation** (overlap / dead-end / coverage) | client-side MECE + `config/report` | add the specific checks + block/notice classes |
| `X-Api-Key` off the browser | BFF injects it; manager SSO/session | — |

**Already fits ✓** — the editor's core (cohorts/levels/constituents, weights, gates, split types) and
the `config/apply` op vocabulary line up with the schema; outcome recording + measurement exist. The
*shape* is right; the gaps are segmentation, the projected/measured **numbers**, versioning, switches.

---

## 4. Backend milestones (flagged — do NOT build now)

Small and additive when the time comes:
1. **`GET /admin/config`** — serialize `ConfigService.load()`.
2. **`GET /admin/distribution`** — user counts per cohort/segment/level (+ per-constituent eligibility).
3. **Segments** — `cascade_cohorts.segment_spec JSONB` + assignment that evaluates it against user
   attributes (source of Acquisition/Credit profile/Activity to be confirmed).
4. **`universal_switches`** table + one skip filter at the `engine.build` gate line + CRUD.
5. **`config_versions`** table + grain-scoped versioned apply + windowed impact (reuse
   `MeasurementService`) + promote/rollback.

---

## 5. Tech stack — deferred
Decided later (per direction). The one hard requirement regardless: a **server-side BFF** so the
browser never holds `X-Api-Key` and so the gaps above can be stubbed/derived behind stable frontend
endpoints. Everything else (framework, styling) is open.

---

## 6. Roadmap (frontend-first, backend frozen)

| Phase | Scope |
|---|---|
| 0 · Foundation | app shell, Hades design tokens (light/dark), header + nav + theme, **BFF skeleton** (proxy + `X-Api-Key`), typed API layer, mock/stub data |
| 1 · Cohorts + Overview | segment cards + chips, donut (stub counts), MECE guardrail, "Implement cohort changes" (BFF version log) |
| 2 · Editor | per-cohort levels/constituents, split types, weights, on/off, `+variant`; waterfall + `elig%` (stubbed, labelled); validate + "Implement cascade config" |
| 3 · Compare + Switches | side-by-side cohort compare; universal-switch UI + editor strike-through |
| 4 · Audit | version log table + status; approval columns as `measuring…/N/A` |
| 5 · Polish | a11y, dark-mode QA, empty/error states, e2e |

As each backend milestone (§4) lands, the BFF swaps a stub for the real call — no frontend rewrite.

---

## 7. Open questions
1. Source of the 3 user attributes (Acquisition / Credit profile / Activity) for the eventual segment
   model — a user table, bureau, BigQuery?
2. Confirm the "cascade variant — split cohort x/y" maps to `cascade_level_experiments` (or a new
   cohort-level split).
3. Is the frontend exactly these 5 screens? (The batch/ops endpoints — recommend/ingest/backfills —
   are treated as **out of scope**.)
4. Sign-off on the audit & switches "now vs later" split above.
