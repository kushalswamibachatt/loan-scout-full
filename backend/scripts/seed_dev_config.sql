-- ============================================================================
-- Dev / M4-M5 seed — one experiment (cascade_cohort_v1), three arms:
--   CONTROL  50%  is_control  — simple fixed cascade (parity stand-in*)
--   COHORT_1 30%              — the whiteboard example (L1 Prefr | L2 MV,Kissht | L3 Gromo|Zype, Prefr|P2, Gromo|RamFin)
--   COHORT_2 20%              — COHORT_1 with L2 order swapped (ordering experiment)
--
-- * Parity note (§12 Phase 1): true CONTROL parity must reproduce partner-
--   recommender's case-based cascade; that mapping is pending the cohort-vs-case
--   decision (§15.1). This CONTROL is a plain fixed cascade for dev/testing.
--
-- Bucket ranges (arms walked in cohort_id order): COHORT_1 0-29, COHORT_2 30-49,
-- CONTROL 50-99.
--
-- Idempotent. Does NOT flip the cascade_model flag — activate explicitly with:
--   UPDATE cascade_feature_flags SET flag_value='cohort_level' WHERE flag_key='cascade_model';
-- ============================================================================

BEGIN;

-- ── partner_attributes ───────────────────────────────────────────────────────
INSERT INTO partner_attributes (partner, attribute, config, label) VALUES
    ('PREFR', 'P1', '{"product": "PL-v1"}', 'Prefr variant 1'),
    ('PREFR', 'P2', '{"product": "PL-v2"}', 'Prefr variant 2')
ON CONFLICT (partner, attribute) DO UPDATE SET
    config = EXCLUDED.config, label = EXCLUDED.label, is_active = 1;

-- ── cohorts (weights sum to 100; exactly one control) ────────────────────────
INSERT INTO cascade_cohorts (cohort_id, experiment_name, weight, is_control, label) VALUES
    ('CONTROL',  'cascade_cohort_v1', 50.00, 1, 'Baseline — fixed cascade'),
    ('COHORT_1', 'cascade_cohort_v1', 30.00, 0, 'Whiteboard example'),
    ('COHORT_2', 'cascade_cohort_v1', 20.00, 0, 'COHORT_1 with L2 order swapped')
ON CONFLICT (cohort_id) DO UPDATE SET
    experiment_name = EXCLUDED.experiment_name, weight = EXCLUDED.weight,
    is_control = EXCLUDED.is_control, label = EXCLUDED.label,
    is_active = 1, updated_at = NOW();

-- ── levels ───────────────────────────────────────────────────────────────────
INSERT INTO cascade_levels
    (cohort_id, level_no, split_type, split_config, advance_condition, max_constituents) VALUES
    -- CONTROL: one flat fixed level (parity stand-in)
    ('CONTROL',  1, 'fixed',      '{}', '{"on": "rejection_or_offer_disabled"}', NULL),
    -- COHORT_1: the whiteboard stack
    ('COHORT_1', 1, 'propensity', '{}', '{"on": "rejection_or_offer_disabled"}', 1),
    ('COHORT_1', 2, 'random',     '{}', '{"on": "rejection_or_offer_disabled"}', 2),
    ('COHORT_1', 3, 'fixed',      '{}', '{"on": "rejection_or_offer_disabled"}', 3),
    -- COHORT_2: same stack, L2 fixed in swapped order (ordering experiment)
    ('COHORT_2', 1, 'propensity', '{}', '{"on": "rejection_or_offer_disabled"}', 1),
    ('COHORT_2', 2, 'fixed',      '{}', '{"on": "rejection_or_offer_disabled"}', 2),
    ('COHORT_2', 3, 'fixed',      '{}', '{"on": "rejection_or_offer_disabled"}', 3)
ON CONFLICT (cohort_id, level_no) DO UPDATE SET
    split_type = EXCLUDED.split_type, split_config = EXCLUDED.split_config,
    advance_condition = EXCLUDED.advance_condition,
    max_constituents = EXCLUDED.max_constituents, is_active = 1, updated_at = NOW();

-- ── constituents ─────────────────────────────────────────────────────────────
INSERT INTO cascade_constituents
    (cohort_id, level_no, constituent_index, partner, lender, attribute,
     propensity_band, weight, gate_spec) VALUES
    -- CONTROL — flat fixed order, eligibility-gated
    ('CONTROL', 1, 1, 'MONEYVIEW',    NULL,     NULL, NULL, NULL, '{"eligible": true}'),
    ('CONTROL', 1, 2, 'KISSHT',       NULL,     NULL, NULL, NULL, '{"eligible": true}'),
    ('CONTROL', 1, 3, 'GROMO',        'ZYPE',   NULL, NULL, NULL, '{"lender": "zype"}'),
    ('CONTROL', 1, 4, 'PREFR',        NULL,     'P1', NULL, NULL, '{"eligible": true}'),
    ('CONTROL', 1, 5, 'GROMO',        'RAMFIN', NULL, NULL, NULL, '{"lender": "ramfin"}'),

    -- COHORT_1 — whiteboard: L1 Prefr(P1, HIGH) | L2 MV,Kissht random | L3 fixed
    ('COHORT_1', 1, 1, 'PREFR',       NULL,     'P1', 'HIGH', NULL, '{"eligible": true}'),
    ('COHORT_1', 2, 1, 'MONEYVIEW',   NULL,     NULL, NULL, 50.00, '{"eligible": true}'),
    ('COHORT_1', 2, 2, 'KISSHT',      NULL,     NULL, NULL, 50.00, '{"eligible": true}'),
    ('COHORT_1', 3, 1, 'GROMO',       'ZYPE',   NULL, NULL, NULL, '{"lender": "zype"}'),
    ('COHORT_1', 3, 2, 'PREFR',       NULL,     'P2', NULL, NULL, '{"eligible": true}'),
    ('COHORT_1', 3, 3, 'GROMO',       'RAMFIN', NULL, NULL, NULL, '{"lender": "ramfin"}'),

    -- COHORT_2 — ordering experiment: L2 Kissht before MV, fixed
    ('COHORT_2', 1, 1, 'PREFR',       NULL,     'P1', 'HIGH', NULL, '{"eligible": true}'),
    ('COHORT_2', 2, 1, 'KISSHT',      NULL,     NULL, NULL, NULL, '{"eligible": true}'),
    ('COHORT_2', 2, 2, 'MONEYVIEW',   NULL,     NULL, NULL, NULL, '{"eligible": true}'),
    ('COHORT_2', 3, 1, 'GROMO',       'ZYPE',   NULL, NULL, NULL, '{"lender": "zype"}'),
    ('COHORT_2', 3, 2, 'PREFR',       NULL,     'P2', NULL, NULL, '{"eligible": true}'),
    ('COHORT_2', 3, 3, 'GROMO',       'RAMFIN', NULL, NULL, NULL, '{"lender": "ramfin"}')
ON CONFLICT (cohort_id, level_no, constituent_index) DO UPDATE SET
    partner = EXCLUDED.partner, lender = EXCLUDED.lender,
    attribute = EXCLUDED.attribute, propensity_band = EXCLUDED.propensity_band,
    weight = EXCLUDED.weight, gate_spec = EXCLUDED.gate_spec,
    is_active = 1, updated_at = NOW();

-- ── level experiments (overlapping, own salt) ────────────────────────────────
-- COHORT_1 L2 runs its OWN experiment (l2_order_v1), independent of the cohort
-- experiment (different salt), testing partner order 50/50:
--   MV_FIRST     → MoneyView then Kissht   (control)
--   KISSHT_FIRST → Kissht then MoneyView
-- The chosen variant overrides L2's base 'random' split for that user.
INSERT INTO cascade_level_experiments
    (cohort_id, level_no, variant_id, experiment_name, weight, is_control, split_type, split_config) VALUES
    ('COHORT_1', 2, 'MV_FIRST',     'l2_order_v1', 50.00, 1, 'fixed', '{"order": [1, 2]}'),
    ('COHORT_1', 2, 'KISSHT_FIRST', 'l2_order_v1', 50.00, 0, 'fixed', '{"order": [2, 1]}')
ON CONFLICT (cohort_id, level_no, variant_id) DO UPDATE SET
    experiment_name = EXCLUDED.experiment_name, weight = EXCLUDED.weight,
    is_control = EXCLUDED.is_control, split_type = EXCLUDED.split_type,
    split_config = EXCLUDED.split_config, is_active = 1, updated_at = NOW();

-- ── propensity_config (single global HIGH/LOW cutoff; tunable without redeploy) ──
-- The 0–100 score is computed upstream; the band service classifies it: >=60 → HIGH.
INSERT INTO propensity_config (config_id, formula, thresholds, bands, is_active) VALUES
    ('default', '{"version": "v0_equal"}', '{"high_min": 60}',
     '{"HIGH": [60, 100], "LOW": [0, 60]}', 1)
ON CONFLICT (config_id) DO UPDATE SET
    formula = EXCLUDED.formula, thresholds = EXCLUDED.thresholds,
    bands = EXCLUDED.bands, is_active = 1, updated_at = NOW();

-- ── sample eligibility (the §10 walkthrough user) ────────────────────────────
-- Computed-eligibility form (what the recommend pipeline writes): the `eligible`
-- flag drives the {"eligible": true} gates; propensity 72 → HIGH via config; Gromo
-- is eligible via its Zype lender (Zype scored 80 → HIGH).
INSERT INTO eligibility_input (mobile, source, payload) VALUES
    ('9990001002', 'seed', '{"partner": "PREFR",     "eligible": true, "propensity": 72}'),
    ('9990001002', 'seed', '{"partner": "MONEYVIEW", "eligible": true}'),
    ('9990001002', 'seed', '{"partner": "KISSHT",    "eligible": true}'),
    ('9990001002', 'seed', '{"partner": "GROMO",     "eligible": true, "lenders": {"ZYPE": 1, "RAMFIN": 0}, "lender_propensity": {"ZYPE": 80}}');

-- ── CONTROL parity: priority_rules + off-by-default flag ─────────────────────
-- Representative legacy ordering rules (real parity loads production's rules).
--   eval_order 10: MV/KISSHT A/B by deterministic mobile hash (cohort_split)
--   eval_order 100: unconditional DEFAULT order (fallback for everyone)
-- Turn parity ON by setting legacy_parity_cohort='CONTROL'; '' = off (engine path).
INSERT INTO priority_rules (name, eval_order, condition, ordering) VALUES
    ('mv_kissht_ab', 10,
     '{"type": "cohort_split", "hash_mod": 2, "cohort_value": 0}',
     '[{"partner": "MONEYVIEW", "priority": 1}, {"partner": "KISSHT", "priority": 2}]'),
    ('default_order', 100, '{}',
     '[{"partner": "PREFR", "priority": 1}, {"partner": "MONEYVIEW", "priority": 2},
       {"partner": "KISSHT", "priority": 3}, {"partner": "GROMO", "priority": 4}]')
ON CONFLICT DO NOTHING;

INSERT INTO cascade_feature_flags (flag_key, flag_value, notes) VALUES
    ('legacy_parity_cohort', '', 'cohort_id served via legacy PriorityResolver (CONTROL parity); empty = off')
ON CONFLICT (flag_key) DO NOTHING;

-- ── cascade_audit_log (initial HADES release version history) ─────────────────
INSERT INTO cascade_audit_log (v, date, "by", change, before, lb, after, l1, d3, d7, d14, users, status) VALUES
    ('v11', '2026-06-20', 'kushal', 'Add Ram Fincorp floor below Gromo (non-onboarded)', 24.10, 28.50, 24.50, 28.90, 0.20, 0.30, 0.40, 39000, 'promoted'),
    ('v10', '2026-06-08', 'ayushi', 'Prefr L1 restricted to PQ1 (PAPQ) only', 24.80, 27.50, 24.50, 27.20, -0.10, -0.20, -0.30, 112000, 'rolled back'),
    ('v9',  '2026-05-27', 'ayushi', 'CreditSea:PaisaBoxx overlap split 70/30', 23.90, 21.80, 24.10, 22.00, 0.10, 0.20, 0.20, 108000, 'promoted'),
    ('v8',  '2026-05-12', 'raghav', 'MoneyView:Kissht onboarded split 50/50 -> 70/30', 24.00, 30.60, 24.90, 31.50, 0.50, 0.80, 0.90, 132000, 'promoted')
ON CONFLICT (v) DO NOTHING;

COMMIT;

