// Faithful TypeScript port of the Hades PRD prototype's domain logic
// (roster, weighted characteristics, cascade model, seeded simulation,
// guardrail). Pure & isomorphic: everything takes state as arguments.
// SAMPLE data (ROSTER elig/appr, FEATURES weights) is replaced by the
// GET /admin/distribution API later — the logic stays.

/* ================= TYPES ================= */
export type Pq = "PQ1" | "PQ2" | "PQ3";
export type Prop = "ANY" | "HIGH" | "LOW";
export type Basis = "Fixed" | "Weighted" | "Random" | "Propensity";

export type Constituent = {
  partner: string;
  lender: string;
  product: string;
  weight: number | null;
  elig: number;
  pq: Pq;
  prop: Prop;
  active: boolean;
  label?: string;
};
export type Level = { id: string; consts: Constituent[]; basis: Basis; thresh: number; label?: string };
export type Cascade = { id: string; label: string; weight: number; levels: Level[] };
export type Seg = { [key: string]: string[] | undefined };
export type Cohort = { id: string; name: string; seg: Seg; cascades: Cascade[] };
export type SwitchDef = {
  id: string;
  partner: string;
  lender: string | null;
  product: string | null;
  prop: string | null;
  on: boolean;
};
export type AuditRow = {
  v: string;
  date: string;
  by: string;
  change: string;
  before: number | null;
  lb: number | null;
  after: number | null;
  l1: number | null;
  d3: number | null;
  d7: number | null;
  d14: number | null;
  users: number | null;
  status: "measuring" | "promoted" | "rolled back";
};
export type Finding = { kind: "crit" | "warn"; title: string; desc: string; loc: string };

/* ================= ROSTER (SAMPLE) ================= */
export const ROSTER: Record<string, { lenders: Record<string, string[]>; elig: number; pq: Pq; appr: number | null }> = {
  MoneyView: { lenders: { moneyview: ["default"] }, elig: 80, pq: "PQ2", appr: 0.31 },
  Kissht: { lenders: { kissht: ["default"] }, elig: 56, pq: "PQ2", appr: 0.24 },
  Prefr: { lenders: { prefr: ["default"] }, elig: 62, pq: "PQ2", appr: 0.28 },
  Gromo: { lenders: { zype: ["default"], fatakpay: ["default"], lpl: ["default"], ram_pl: ["default"], tez: ["default"] }, elig: 72, pq: "PQ2", appr: null },
  CreditSea: { lenders: { creditsea: ["salaried", "self_emp"] }, elig: 48, pq: "PQ2", appr: 0.19 },
  PaisaBoxx: { lenders: { paisaboxx: ["default"] }, elig: 34, pq: "PQ2", appr: null },
  HeroFincorp: { lenders: { hero: ["default"] }, elig: 44, pq: "PQ2", appr: 0.22 },
  FatakPay: { lenders: { fatakpay: ["default"] }, elig: 52, pq: "PQ2", appr: null },
  RamFincorp: { lenders: { ram: ["payday", "emi_3m", "emi_6m"] }, elig: 58, pq: "PQ2", appr: 0.26 },
};
export const SPLITS: Basis[] = ["Fixed", "Weighted", "Random", "Propensity"];
export const PQS: Pq[] = ["PQ1", "PQ2", "PQ3"];
export const PROPS: Prop[] = ["ANY", "HIGH", "LOW"];
export const PQ_DESC: Record<Pq, string> = { PQ1: "PAPQ · pre-approved", PQ2: "bureau · scrub/soft-pull", PQ3: "no bureau" };
export const PROP_DESC: Record<Prop, string> = { ANY: "all users", HIGH: "propensity ≥ 50", LOW: "propensity < 50" };
export const COHORT_COLORS = ["#0C6E68", "#2F6E8F", "#B5622E", "#6B5CA5", "#3E8E5A", "#A8477E", "#1C8FA0", "#9A7A1E"];
export const TOTAL_USERS = 100000;
export const SEED = 1337;

let UID = 0;
export const uid = (p: string) => p + ++UID + "-" + Math.random().toString(36).slice(2, 6);

/* ================= CHARACTERISTICS (weights = SAMPLE) ================= */
export const FEATURES = [
  { key: "acq", name: "Acquisition", values: ["acquired", "non_acquired"], w: { acquired: 0.45, non_acquired: 0.55 } as Record<string, number> },
  { key: "bureau", name: "Credit profile", values: ["onboarded", "non_onboarded"], w: { onboarded: 0.65, non_onboarded: 0.35 } as Record<string, number> },
  { key: "activity", name: "Activity", values: ["active", "dormant"], w: { active: 0.6, dormant: 0.4 } as Record<string, number> },
];
export const BUREAU_IDX = FEATURES.findIndex((f) => f.key === "bureau");

export function allCells(): string[] {
  let a = [""];
  FEATURES.forEach((f) => {
    const n: string[] = [];
    a.forEach((p) => f.values.forEach((v) => n.push(p ? p + "|" + v : v)));
    a = n;
  });
  return a;
}
export function cellShare(cell: string): number {
  const p = cell.split("|");
  let x = 1;
  FEATURES.forEach((f, i) => (x *= f.w[p[i]] || 0));
  return x * 100;
}
export function cellLabel(cell: string): string {
  return cell.split("|").map((v) => v.replace(/_/g, " ")).join(" · ");
}

/* ================= CONSTRUCTORS ================= */
export function consti(partner: string, lender: string, product?: string, weight?: number | null, elig?: number, pq?: Pq, active?: boolean, prop?: Prop, label?: string): Constituent {
  return {
    partner,
    lender,
    product: product || "default",
    weight: weight == null ? null : weight,
    elig: elig == null ? (ROSTER[partner] ? ROSTER[partner].elig : 60) : elig,
    pq: pq || (ROSTER[partner] ? ROSTER[partner].pq : "PQ2"),
    prop: prop || "ANY",
    active: active === false ? false : true,
    label: label || "",
  };
}
export function level(consts?: Constituent[], basis?: Basis, thresh?: number, label?: string): Level {
  return { id: uid("l"), consts: consts || [], basis: basis || "Fixed", thresh: thresh == null ? 50 : thresh, label: label || "" };
}
export function cascade(label?: string, weight?: number, levels?: Level[]): Cascade {
  return { id: uid("k"), label: label || "Cascade A", weight: weight == null ? 100 : weight, levels: levels || [] };
}
export function cohort(name: string, seg: Seg, levels?: Level[] | Cascade[]): Cohort {
  let cascades: Cascade[];
  const arg = levels as (Level[] & Cascade[]) | undefined;
  if (arg && arg.length && arg[0] && (arg[0] as Cascade).levels !== undefined) cascades = arg as Cascade[];
  else cascades = [cascade("Cascade A", 100, (arg as Level[]) || [])];
  return { id: uid("c"), name, seg, cascades };
}

/* ================= HELPERS ================= */
// a partner sub-classifies by LENDER (Gromo), by PRODUCT (RamFincorp/CreditSea), or is FLAT.
export function partnerType(p: string): "lender" | "product" | "flat" {
  const ls = ROSTER[p] ? Object.keys(ROSTER[p].lenders) : [];
  if (ls.length > 1) return "lender";
  const pr = ls.length ? ROSTER[p].lenders[ls[0]] : ["default"];
  return pr.length > 1 || (pr[0] && pr[0] !== "default") ? "product" : "flat";
}
export function clabel(c: Constituent): string {
  if (c.label && c.label.trim()) return c.label;
  const t = partnerType(c.partner);
  if (t === "flat") return c.partner;
  if (t === "lender") return c.partner + ":" + c.lender + (c.product && c.product !== "default" ? ":" + c.product : "");
  return c.partner + ":" + c.product;
}
export function fullKey(c: Constituent): string {
  return c.partner + ":" + c.lender + ":" + c.product + ":" + c.pq + ":" + c.prop;
}
export function fmtU(n: number): string {
  const a = Math.abs(n);
  return a >= 1000 ? (n / 1000).toFixed(a >= 100000 ? 0 : 1).replace(/\.0$/, "") + "K" : Math.round(n).toString();
}
export function partnerLenders(p: string): string[] {
  return p && ROSTER[p] ? Object.keys(ROSTER[p].lenders) : [];
}
export function lenderProducts(p: string, l: string): string[] {
  return p && l && ROSTER[p] && ROSTER[p].lenders[l] ? ROSTER[p].lenders[l] : ["default"];
}
export function afSubs(partner: string): string[] {
  const t = partnerType(partner);
  if (t === "lender") return partnerLenders(partner);
  if (t === "product") return lenderProducts(partner, partnerLenders(partner)[0]);
  return partnerLenders(partner);
}
export function afSubLabel(partner: string): string {
  return partnerType(partner) === "product" ? "products" : "lenders";
}

export function cohortColor(cohorts: Cohort[], id: string): string {
  return COHORT_COLORS[cohortIndex(cohorts, id) % COHORT_COLORS.length];
}
export function cohortIndex(cohorts: Cohort[], id: string): number {
  return cohorts.findIndex((c) => c.id === id);
}
export function claimedCells(co: Cohort): string[] {
  const any = FEATURES.some((f) => co.seg[f.key] && co.seg[f.key]!.length);
  if (!any) return [];
  let a = [""];
  FEATURES.forEach((f) => {
    const sel = co.seg[f.key] && co.seg[f.key]!.length ? co.seg[f.key]! : f.values;
    const n: string[] = [];
    a.forEach((p) => sel.forEach((v) => n.push(p ? p + "|" + v : v)));
    a = n;
  });
  return a;
}
export function cohortSize(co: Cohort, cohorts?: Cohort[]): number {
  const cells = claimedCells(co);
  if (cells.length > 0) {
    return cells.reduce((s, k) => s + cellShare(k), 0);
  }
  const w = co.cascades && co.cascades.length ? co.cascades[0].weight : 100;
  if (!cohorts || !cohorts.length) return w;
  const totW = cohorts.reduce((sum, c) => sum + (c.cascades && c.cascades.length ? c.cascades[0].weight : 100), 0) || 1;
  return (w / totW) * 100;
}
export function cohortBureaus(co: Cohort): string[] {
  return co.seg.bureau && co.seg.bureau.length ? co.seg.bureau : FEATURES[BUREAU_IDX].values;
}
export function cellOwners(cohorts: Cohort[], cell: string): Cohort[] {
  return cohorts.filter((c) => claimedCells(c).indexOf(cell) >= 0);
}
export function isUniversallyOff(switches: SwitchDef[], x: Constituent): boolean {
  return switches.some(
    (s) => s.on && s.partner === x.partner && (!s.lender || s.lender === x.lender) && (!s.product || s.product === x.product) && (!s.prop || s.prop === x.prop),
  );
}
export function activeConsts(switches: SwitchDef[], l: Level): Constituent[] {
  return l.consts.filter((x) => x.active && !isUniversallyOff(switches, x));
}

/* ================= PRESETS ================= */
export function presetSketch(): Cohort[] {
  return [
    cohort("Acquired", { acq: ["acquired"] }, [
      level([consti("Prefr", "prefr", "default", 100, undefined, "PQ1")], "Fixed"),
      level([consti("MoneyView", "moneyview", "default", 70), consti("Kissht", "kissht", "default", 30)], "Weighted"),
      level([consti("Gromo", "zype", "default", 34), consti("Prefr", "prefr", "default", 33, undefined, "PQ2"), consti("Gromo", "ram_pl", "default", 33)], "Propensity", 55),
    ]),
    cohort("Non-acquired · onboarded", { acq: ["non_acquired"], bureau: ["onboarded"] }, [
      level([consti("MoneyView", "moneyview", "default", 50, 85), consti("Kissht", "kissht", "default", 50, 70)], "Weighted"),
      level([consti("Gromo", "ram_pl", "default", 100, 90)], "Fixed"),
    ]),
    cohort("Non-acquired · new-to-credit", { acq: ["non_acquired"], bureau: ["non_onboarded"] }, [
      level([consti("MoneyView", "moneyview", "default", 100, 78, "PQ3")], "Fixed"),
      level([consti("Gromo", "zype", "default", 100, 80, "PQ3")], "Fixed"),
    ]),
  ];
}
export function presetBroken(): Cohort[] {
  return [
    cohort("Acquired · onboarded", { acq: ["acquired"], bureau: ["onboarded"] }, [
      level([consti("Prefr", "prefr", "default", 60, 40, "PQ1"), consti("MoneyView", "moneyview", "default", 30, 45)], "Weighted"),
    ]),
    cohort("Everyone (overlaps)", { acq: ["acquired", "non_acquired"], bureau: ["onboarded"] }, [
      level([], "Fixed"),
      level([consti("PaisaBoxx", "paisaboxx", "default", 100, 20)], "Fixed"),
    ]),
  ];
}

/* ================= SIM CORE (deterministic, client-side) ================= */
export function mulberry32(a: number): () => number {
  return function () {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
export function userProp(u: number): number {
  const x = Math.sin((u + 1) * 127.13) * 43758.5453;
  return (x - Math.floor(x)) * 100;
}
export function bandOk(p: Prop, up: number): boolean {
  return p === "ANY" || (p === "HIGH" && up >= 50) || (p === "LOW" && up < 50);
}
export function offerOk(pq: Pq, bureau: string): boolean {
  return pq === "PQ3" ? bureau === "non_onboarded" : bureau === "onboarded";
}
function orderConstituents(switches: SwitchDef[], l: Level, rng: () => number, up: number): { c: Constituent; i: number }[] {
  const cs = l.consts.map((c, i) => ({ c, i })).filter((o) => o.c.active && !isUniversallyOff(switches, o.c));
  if (!cs.length) return [];
  if (l.basis === "Fixed") return cs;
  if (l.basis === "Random") {
    for (let i = cs.length - 1; i > 0; i--) {
      const j = Math.floor(rng() * (i + 1));
      [cs[i], cs[j]] = [cs[j], cs[i]];
    }
    return cs;
  }
  if (l.basis === "Weighted") {
    const t = cs.reduce((s, o) => s + (+(o.c.weight || 0) || 0), 0) || 1;
    let x = rng() * t,
      a = 0,
      pk = 0;
    for (let k = 0; k < cs.length; k++) {
      a += +(cs[k].c.weight || 0) || 0;
      if (x < a) {
        pk = k;
        break;
      }
    }
    const p = cs.splice(pk, 1)[0];
    return [p, ...cs];
  }
  if (l.basis === "Propensity") {
    const bs = (c: Constituent) => (c.prop === "HIGH" ? up : c.prop === "LOW" ? 100 - up : 50);
    return cs.map((o) => ({ o, p: bs(o.c) })).sort((a, b) => b.p - a.p).map((s) => s.o);
  }
  return cs;
}
function pickCascade(co: Cohort, rng: () => number): number {
  const cs = co.cascades;
  const t = cs.reduce((s, k) => s + (+k.weight || 0), 0) || 1;
  let x = rng() * t,
    a = 0;
  for (let i = 0; i < cs.length; i++) {
    a += +cs[i].weight || 0;
    if (x < a) return i;
  }
  return cs.length - 1;
}
function pickCohortCell(co: Cohort, rng: () => number): string {
  const cells = claimedCells(co);
  if (!cells.length) return "acquired|onboarded|active";
  const t = cells.reduce((s, c) => s + cellShare(c), 0) || 1;
  let x = rng() * t,
    a = 0;
  for (const c of cells) {
    a += cellShare(c);
    if (x < a) return c;
  }
  return cells[cells.length - 1];
}

export type WaterfallCascade = {
  id: string;
  label: string;
  weight: number;
  users: number;
  levels: { total: number; consts: { label: string; count: number }[] }[];
  leftover: number;
  served: number;
};
export type Waterfall = { users: number; cascades: WaterfallCascade[]; served: number; leftover: number };

// per-cohort waterfall (scaled to user counts) — 3000 seeded samples
export function cohortWaterfall(cohorts: Cohort[], switches: SwitchDef[], co: Cohort, totalUsers: number = TOTAL_USERS): Waterfall {
  const users = (cohortSize(co, cohorts) / 100) * totalUsers;
  const totW = co.cascades.reduce((s, k) => s + (+k.weight || 0), 0) || 1;
  const cwf = co.cascades.map((k) => ({
    id: k.id,
    label: k.label,
    weight: +k.weight || 0,
    users: (users * (+k.weight || 0)) / totW,
    levels: k.levels.map(() => ({ total: 0, consts: [] as { label: string; count: number }[] })),
    leftover: 0,
    served: 0,
  }));

  const SAMPLES = 3000;
  for (let i = 0; i < SAMPLES; i++) {
    const rng = mulberry32(SEED + i * 17);
    const ki = pickCascade(co, rng);
    const casc = co.cascades[ki];
    const wfCasc = cwf[ki];
    const cell = pickCohortCell(co, rng);
    const bureauVal = cell.split("|")[1] || "onboarded";
    const up = userProp(i);

    let servedSlot: Constituent | null = null;
    let servedLi = -1;

    for (let li = 0; li < casc.levels.length; li++) {
      const l = casc.levels[li];
      if (l.basis === "Propensity" && up < l.thresh) continue;

      const ordered = orderConstituents(switches, l, rng, up);
      for (const { c } of ordered) {
        if (!bandOk(c.prop, up)) continue;
        if (!offerOk(c.pq, bureauVal)) continue;
        servedSlot = c;
        servedLi = li;
        break;
      }
      if (servedSlot) break;
    }

    if (servedSlot && servedLi >= 0) {
      wfCasc.served++;
      wfCasc.levels[servedLi].total++;
      const lbl = clabel(servedSlot);
      const constsArr = wfCasc.levels[servedLi].consts;
      const ex = constsArr.find((x) => x.label === lbl);
      if (ex) ex.count++;
      else constsArr.push({ label: lbl, count: 1 });
    } else {
      wfCasc.leftover++;
    }
  }

  let totalServed = 0;
  let totalLeftover = 0;
  cwf.forEach((k) => {
    const scale = k.users / (SAMPLES || 1);
    k.served *= scale;
    k.leftover *= scale;
    k.levels.forEach((l) => {
      l.total *= scale;
      l.consts.forEach((c) => (c.count *= scale));
    });
    totalServed += k.served;
    totalLeftover += k.leftover;
  });

  return { users, cascades: cwf, served: totalServed, leftover: totalLeftover };
}
export function snapshotBaseline(cohorts: Cohort[], switches: SwitchDef[]): Record<string, number> {
  const b: Record<string, number> = {};
  cohorts.forEach((c) => (b[c.id] = cohortWaterfall(cohorts, switches, c).served));
  return b;
}

/* ================= LEVEL READOUTS ================= */
export function allocShares(l: Level): number[] {
  const cs = l.consts;
  if (!cs.length) return [];
  if (l.basis === "Weighted" || l.basis === "Fixed") {
    const t = cs.reduce((s, x) => s + (x.active ? +(x.weight || 0) || 0 : 0), 0) || 1;
    return cs.map((x) => (x.active ? ((+(x.weight || 0) || 0) / t) * 100 : 0));
  }
  const act = cs.filter((x) => x.active).length || 1;
  return cs.map((x) => (x.active ? 100 / act : 0));
}
export function splitNote(l: Level): string {
  if (l.basis === "Fixed") return "Strict priority — everyone tries top→bottom.";
  if (l.basis === "Weighted") return "Overlap split — for users eligible for 2+ here, the weights decide who is tried FIRST (the rest fall through).";
  if (l.basis === "Random") return "Primary picked at random, then next eligible.";
  return "Ordered by propensity; gate ≥" + l.thresh + ".";
}
export function overlapLabel(switches: SwitchDef[], l: Level): string {
  if (l.basis !== "Weighted") return "";
  const act = activeConsts(switches, l);
  if (act.length < 2) return "";
  const tot = act.reduce((s, x) => s + (+(x.weight || 0) || 0), 0) || 1;
  return "overlap → " + act.map((x) => x.partner + " " + Math.round(((+(x.weight || 0) || 0) / tot) * 100) + "% first").join(" · ");
}

/* ================= GUARDRAIL ================= */
export function runGuardrail(cohorts: Cohort[], switches: SwitchDef[]): Finding[] {
  const F: Finding[] = [];
  const cells = allCells();
  cells.forEach((cell) => {
    const o = cellOwners(cohorts, cell);
    if (o.length === 0)
      F.push({ kind: "warn", title: "Segment not covered", desc: `No cohort claims “${cellLabel(cell)}” (${cellShare(cell).toFixed(1)}% of users) — they get no offer. Allowed; not a blocker.`, loc: cellLabel(cell) });
    else if (o.length > 1)
      F.push({ kind: "crit", title: "Segment overlap", desc: `“${cellLabel(cell)}” claimed by ${o.map((x) => x.name).join(" + ")} — ambiguous routing.`, loc: cellLabel(cell) });
  });
  cohorts.forEach((c, ci) => {
    const tag = "C" + (ci + 1),
      br = cohortBureaus(c),
      noB = br.indexOf("non_onboarded") >= 0,
      yesB = br.indexOf("onboarded") >= 0,
      multi = c.cascades.length > 1;
    if (claimedCells(c).length === 0) F.push({ kind: "warn", title: "Cohort claims nothing", desc: `${tag} ("${c.name}") matches no users.`, loc: tag });
    const anyLive = c.cascades.some((k) => k.levels.some((l) => activeConsts(switches, l).length));
    if (!anyLive) F.push({ kind: "crit", title: "Dead-end cohort", desc: `${tag} has no active constituents in any cascade.`, loc: tag });
    if (multi) {
      const wsum = c.cascades.reduce((s, k) => s + (+k.weight || 0), 0);
      if (Math.round(wsum) !== 100) F.push({ kind: "warn", title: "Cascade weights ≠ 100", desc: `${tag} cascade splits sum to ${wsum}% (should be 100).`, loc: tag });
    }
    c.cascades.forEach((k) => {
      const ctag = tag + (multi ? "·" + k.label.replace("Cascade ", "") : "");
      if (k.levels.length === 0 && multi) F.push({ kind: "warn", title: "Empty cascade", desc: `${ctag} has no levels.`, loc: tag });
      k.levels.forEach((l, li) => {
        const loc = ctag + "·L" + (li + 1);
        if (l.consts.length === 0) F.push({ kind: "warn", title: "Empty level", desc: `${loc} has no constituents.`, loc });
        else if (activeConsts(switches, l).length === 0) F.push({ kind: "warn", title: "All-off level", desc: `${loc} — every constituent disabled.`, loc });
        if ((l.basis === "Weighted" || l.basis === "Fixed") && activeConsts(switches, l).length) {
          const ws = activeConsts(switches, l).reduce((s, x) => s + (+(x.weight || 0) || 0), 0);
          if (ws !== 100) F.push({ kind: "warn", title: "Split ≠ 100", desc: `${loc} (${l.basis}) active arms sum to ${ws}%.`, loc });
        }
        l.consts.forEach((x) => {
          if (!x.active) return;
          if (x.pq === "PQ3" && !noB) F.push({ kind: "warn", title: "Offer-source mismatch", desc: `${loc} · ${clabel(x)} is PQ3 (no-bureau) but ${tag} has bureau users only.`, loc });
          if ((x.pq === "PQ1" || x.pq === "PQ2") && noB && !yesB)
            F.push({ kind: "warn", title: "Offer-source mismatch", desc: `${loc} · ${clabel(x)} is ${x.pq} (needs bureau) but ${tag} is non-onboarded only.`, loc });
        });
        const bands = activeConsts(switches, l).map((x) => x.prop);
        if (bands.length && bands.indexOf("ANY") < 0) {
          if (bands.indexOf("HIGH") >= 0 && bands.indexOf("LOW") < 0) F.push({ kind: "warn", title: "Propensity gap", desc: `${loc} serves only HIGH — low-propensity users skip it.`, loc });
          if (bands.indexOf("LOW") >= 0 && bands.indexOf("HIGH") < 0) F.push({ kind: "warn", title: "Propensity gap", desc: `${loc} serves only LOW — high-propensity users skip it.`, loc });
        }
      });
    });
  });
  F.sort((a, b) => (a.kind === "crit" ? 0 : 1) - (b.kind === "crit" ? 0 : 1));
  return F;
}

/* coverage shares (population-weighted) */
export function coverageShares(cohorts: Cohort[]) {
  const cells = allCells();
  const uncov = cells.filter((c) => cellOwners(cohorts, c).length === 0).reduce((s, c) => s + cellShare(c), 0);
  const overlap = cells.filter((c) => cellOwners(cohorts, c).length > 1).reduce((s, c) => s + cellShare(c), 0);
  return { uncov, overlap, covered: Math.max(0, 100 - uncov - overlap) };
}

/* row expansion: multi-select "apply" splits a constituent into variants.
   conflict = a resulting constituent already in ANOTHER level of the SAME cascade. */
export function expandInto(
  c: Cohort,
  ki: number,
  li: number,
  replaceXi: number | null,
  partner: string,
  subs: string[],
  pqs: string[],
  props: string[],
): { added: number; conflicts: { label: string; exLi: number }[] } {
  const t = partnerType(partner),
    theLender = partnerLenders(partner)[0],
    levels = c.cascades[ki].levels,
    l = levels[li];
  const specs: { lender: string; product: string; pq: string; pr: string }[] = [];
  subs.forEach((s) => {
    let lender: string, product: string;
    if (t === "product") {
      lender = theLender;
      product = s;
    } else {
      lender = s;
      product = "default";
    }
    pqs.forEach((pq) => props.forEach((pr) => specs.push({ lender, product, pq, pr })));
  });
  const conflicts: { label: string; exLi: number }[] = [],
    toAdd: Constituent[] = [];
  specs.forEach((sp) => {
    const nc = consti(partner, sp.lender, sp.product, 0, undefined, sp.pq as Pq, true, sp.pr as Prop),
      key = fullKey(nc);
    let exLi = -1;
    for (let idx = 0; idx < levels.length; idx++) {
      if (levels[idx].consts.some((x, xi2) => fullKey(x) === key && !(idx === li && xi2 === replaceXi))) {
        exLi = idx;
        break;
      }
    }
    if (exLi >= 0) {
      if (exLi !== li) conflicts.push({ label: clabel(nc), exLi });
      return;
    }
    toAdd.push(nc);
  });
  if (replaceXi != null) {
    const o = l.consts[replaceXi];
    toAdd.forEach((n) => {
      n.weight = o.weight;
      n.active = o.active;
      n.elig = o.elig;
    });
    if (toAdd.length) l.consts.splice(replaceXi, 1, ...toAdd);
  } else l.consts.push(...toAdd);
  return { added: toAdd.length, conflicts };
}
