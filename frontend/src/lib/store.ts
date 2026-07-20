import "server-only";
import { presetSketch, type AuditRow, type Cohort, type SwitchDef } from "./prd";

// BFF-side live state, persisted on globalThis across dev reloads.
// LATER: cohorts/switches/audit come from loan-scout (GET /admin/config,
// /admin/switches, /admin/versions) and applies proxy POST /admin/config/apply.
type HadesState = {
  cohorts: Cohort[];
  switches: SwitchDef[];
  audit: AuditRow[];
  version: number;
};

const g = globalThis as typeof globalThis & { __hadesState?: HadesState };

function seed(): HadesState {
  return {
    cohorts: presetSketch(),
    switches: [],
    version: 12,
    audit: [
      { v: "v11", date: "2026-06-20", by: "kushal", change: "Add Ram Fincorp floor below Gromo (non-onboarded)", before: 24.1, lb: 28.5, after: 24.5, l1: 28.9, d3: 0.2, d7: 0.3, d14: 0.4, users: 39000, status: "promoted" },
      { v: "v10", date: "2026-06-08", by: "ayushi", change: "Prefr L1 restricted to PQ1 (PAPQ) only", before: 24.8, lb: 27.5, after: 24.5, l1: 27.2, d3: -0.1, d7: -0.2, d14: -0.3, users: 112000, status: "rolled back" },
      { v: "v9", date: "2026-05-27", by: "ayushi", change: "CreditSea:PaisaBoxx overlap split 70/30", before: 23.9, lb: 21.8, after: 24.1, l1: 22.0, d3: 0.1, d7: 0.2, d14: 0.2, users: 108000, status: "promoted" },
      { v: "v8", date: "2026-05-12", by: "raghav", change: "MoneyView:Kissht onboarded split 50/50 → 70/30", before: 24.0, lb: 30.6, after: 24.9, l1: 31.5, d3: 0.5, d7: 0.8, d14: 0.9, users: 132000, status: "promoted" },
    ],
  };
}

export function getState(): HadesState {
  if (!g.__hadesState) g.__hadesState = seed();
  return g.__hadesState;
}

// Implement (either grain): replace cohorts, bump version, audit as "measuring".
export function applyState(cohorts: Cohort[], change: string): HadesState {
  const s = getState();
  s.cohorts = cohorts;
  s.version++;
  s.audit.unshift({
    v: "v" + s.version,
    date: "just now",
    by: "you",
    change,
    before: null, lb: null, after: null, l1: null, d3: null, d7: null, d14: null, users: null,
    status: "measuring",
  });
  return s;
}

export function setSwitches(switches: SwitchDef[]): HadesState {
  const s = getState();
  s.switches = switches;
  return s;
}
