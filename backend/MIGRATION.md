# Migration — partner-recommender compute layer → loan-scout

Scaffold for porting the **compute layer** (bureau feature building + per-partner gating +
propensity) from `partner-recommender` into loan-scout's layering. This PR lands the
**structure and signatures only** — bodies are `raise NotImplementedError` with
`TODO(migration)` pointers to the source files, for the owner to fill.

> **Scope:** gating checks (scrub + soft-pull) and propensity calculations **only**.
> The ranking engine (`priority_resolver` / `priority_rules`) is **not** migrated — it is
> replaced by the new cascade (cohorts → levels → constituents), built separately on top.

## What landed

| loan-scout path | ported from (partner-recommender) | layer |
|---|---|---|
| `app/clients/mongodb.py` | `api/clients/mongodb.py` | client (scrub source) |
| `app/clients/gcs.py` | `api/clients/gcs.py` | client (pincode + legacy scrub) |
| `app/repositories/bureau_repository.py` | soft-pull `raw_report` reads | repository (SQL only) |
| `app/services/features/softpull_builder.py` | `api/helper_utils/softpull_master_builder.py` | service (calc) |
| `app/services/features/scrub_builder.py` | `api/helper_utils/mongo_master_builder.py` | service (calc) |
| `app/services/features/gcs_builder.py` | `api/helper_utils/master_info_builder.py` | service (calc) |
| `app/services/propensity.py` | `api/helper_utils/propensity.py` | service (calc) |
| `app/services/propensity_config.py` | `config/partner_config.py` (propensity consts) | domain config |
| `app/services/eligibility/<partner>.py` ×9 | `api/partners/<partner>.py` | service (gating) |
| `app/services/eligibility/pincode.py` | `api/helper_utils/pincode_processor.py` | service |
| `app/services/eligibility/bureau_constants.py` | `config/experian_scrub_config.py` + `experian_softpull_config.py` | domain config |

Partners: moneyview, kissht, gromo, prefr, creditsea, paisaboxx, hero_fincorp, fatakpay, ram_fincorp.

## Layer separation done in the move
In partner-recommender, data-fetch and calculation were tangled inside `helper_utils`. Here
they follow loan-scout's §7 layer rules:
- **data access** (Mongo/GCS/Postgres reads) → `clients/` + `repositories/`
- **calculations** (feature build, propensity, gating) → `services/`

## Contract (every `app/services/eligibility/<partner>.py`)
```
PARTNER_NAME: str
run_checks(master: pd.DataFrame, check_pincode_fn, inserted_at: str) -> pd.DataFrame
# returns: customer_id, partner, eligible, ineligible_reasons, score,
#          propensity, propensity_components, propensity_source, lenders
```
All three feature builders emit an **identical** column set, so gating is bureau-agnostic.

## To fill (owner: Kushal)
1. Port each `TODO(migration)` body from the referenced source file.
2. Copy the real constant sets into `bureau_constants.py` and `propensity_config.py`.
3. Add `pymongo`, `google-cloud-storage`, `pandas`, `numpy` to `requirements.txt`.
4. Wire `mongodb.init_*` / `gcs.init_*` into `app/main.py` lifespan + add readiness checks
   in `app/services/health_service.py` (mirror bq/kafka).
5. Add unit tests under `tests/` per partner (`run_checks` on a small fixture master).

## Not in scope (later)
- Ranking / cascade engine (cohorts · levels · constituents · split basis · coverage guardrail).
- `user_service` client (needed by the cascade, not by pure compute).
- Making gating thresholds DB-editable (self-serve) — they stay code constants for now.
