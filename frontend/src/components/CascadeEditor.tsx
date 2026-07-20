"use client";

import { useMemo, useState } from "react";
import {
  ROSTER,
  SPLITS,
  PQS,
  PROPS,
  PQ_DESC,
  PROP_DESC,
  activeConsts,
  afSubLabel,
  afSubs,
  allocShares,
  cascade,
  clabel,
  cohortBureaus,
  cohortColor,
  cohortSize,
  cohortWaterfall,
  consti,
  coverageShares,
  expandInto,
  fullKey,
  isUniversallyOff,
  level,
  overlapLabel,
  partnerType,
  presetBroken,
  presetSketch,
  runGuardrail,
  snapshotBaseline,
  splitNote,
  type Basis,
  type Cascade,
  type Cohort,
  type Constituent,
  type Level,
  type Pq,
  type Prop,
  type SwitchDef,
} from "@/lib/prd";
import { postJSON } from "@/lib/api";

interface Props {
  cohorts: Cohort[];
  switches: SwitchDef[];
  totalUsers: number;
  onChangeTotalUsers: (val: number) => void;
  onChangeCohorts: (next: Cohort[]) => void;
  onStateUpdated: (version: number, audit: unknown[]) => void;
  showToast: (msg: string, crit?: boolean) => void;
}

export default function CascadeEditor({
  cohorts,
  switches,
  totalUsers,
  onChangeTotalUsers,
  onChangeCohorts,
  onStateUpdated,
  showToast,
}: Props) {
  const [submitting, setSubmitting] = useState(false);
  const [baseline, setBaselineState] = useState<Record<string, number> | null>(null);

  // Guardrails & Coverage
  const findings = useMemo(() => runGuardrail(cohorts, switches), [cohorts, switches]);
  const blockers = useMemo(() => findings.filter((f) => f.kind === "crit"), [findings]);
  const cov = useMemo(() => coverageShares(cohorts), [cohorts]);

  // Baseline setter
  const setBaseline = () => {
    const b = snapshotBaseline(cohorts, switches);
    setBaselineState(b);
    showToast("Baseline captured for impact tracking!");
  };

  // Preset resets
  const resetToSketch = () => {
    onChangeCohorts(presetSketch());
    showToast("Reset config to sketch preset");
  };

  const loadBroken = () => {
    onChangeCohorts(presetBroken());
    showToast("Loaded broken config (testing guardrails)", true);
  };

  // Drag and drop state for constituent reordering
  const [dragInfo, setDragInfo] = useState<{
    coId: string;
    ki: number;
    li: number;
    xi: number;
  } | null>(null);

  // Add Constituent Form state per (coId, ki, li)
  const [activeFormKey, setActiveFormKey] = useState<string | null>(null);
  const [formPartner, setFormPartner] = useState<string>(Object.keys(ROSTER)[0]);
  const [formSubs, setFormSubs] = useState<string[]>([]);
  const [formPqs, setFormPqs] = useState<string[]>(["PQ2"]);
  const [formProps, setFormProps] = useState<string[]>(["ANY"]);

  const openForm = (coId: string, ki: number, li: number) => {
    const key = `${coId}-${ki}-${li}`;
    setActiveFormKey(key);
    const p = Object.keys(ROSTER)[0];
    setFormPartner(p);
    setFormSubs(afSubs(p));
    setFormPqs(["PQ2"]);
    setFormProps(["ANY"]);
  };

  const closeForm = () => setActiveFormKey(null);

  const handlePartnerSelect = (p: string) => {
    setFormPartner(p);
    setFormSubs(afSubs(p));
  };

  const toggleFormSub = (s: string) => {
    setFormSubs((prev) =>
      prev.includes(s) ? prev.filter((x) => x !== s) : [...prev, s]
    );
  };

  const toggleFormPq = (pq: string) => {
    setFormPqs((prev) =>
      prev.includes(pq) ? prev.filter((x) => x !== pq) : [...prev, pq]
    );
  };

  const toggleFormProp = (pr: string) => {
    setFormProps((prev) =>
      prev.includes(pr) ? prev.filter((x) => x !== pr) : [...prev, pr]
    );
  };

  const applyAddForm = async (coId: string, ki: number, li: number) => {
    if (!formSubs.length || !formPqs.length || !formProps.length) {
      showToast("Select at least one option for sub-type, PQ, and Propensity", true);
      return;
    }
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cCopy = JSON.parse(JSON.stringify(c)) as Cohort;
      const res = expandInto(
        cCopy,
        ki,
        li,
        null,
        formPartner,
        formSubs,
        formPqs,
        formProps
      );
      if (res.conflicts.length) {
        showToast(
          `Skipped ${res.conflicts.length} duplicate constituent(s) existing in other levels`,
          true
        );
      }
      return cCopy;
    });
    onChangeCohorts(next);
    closeForm();

    try {
      const res = await postJSON<{ version: number; audit: unknown[] }>("/api/apply", {
        grain: "cascades",
        cohorts: next,
        change: `Added ${formPartner} constituent`,
      });
      onStateUpdated(res.version, res.audit);
      showToast(`Constituent added & persisted to database (v${res.version})!`);
    } catch {
      showToast("Constituent added. Click 'Implement configuration' to save permanently to DB.", true);
    }
  };

  // Constituent & Level mutations
  const updateLevelBasis = (coId: string, ki: number, li: number, basis: Basis) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[ki].levels];
      levels[li] = { ...levels[li], basis };
      cascades[ki] = { ...cascades[ki], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const updateLevelThresh = (coId: string, ki: number, li: number, thresh: number) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[ki].levels];
      levels[li] = { ...levels[li], thresh };
      cascades[ki] = { ...cascades[ki], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const updateLevelLabel = (coId: string, ki: number, li: number, label: string) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[ki].levels];
      levels[li] = { ...levels[li], label };
      cascades[ki] = { ...cascades[ki], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const updateConstituentLabel = (coId: string, ki: number, li: number, xi: number, label: string) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[ki].levels];
      const consts = [...levels[li].consts];
      consts[xi] = { ...consts[xi], label };
      levels[li] = { ...levels[li], consts };
      cascades[ki] = { ...cascades[ki], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const toggleConstituentActive = (coId: string, ki: number, li: number, xi: number) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[ki].levels];
      const consts = [...levels[li].consts];
      consts[xi] = { ...consts[xi], active: !consts[xi].active };
      levels[li] = { ...levels[li], consts };
      cascades[ki] = { ...cascades[ki], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const updateConstituentWeight = (coId: string, ki: number, li: number, xi: number, weight: number) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[ki].levels];
      const consts = [...levels[li].consts];
      consts[xi] = { ...consts[xi], weight };
      levels[li] = { ...levels[li], consts };
      cascades[ki] = { ...cascades[ki], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const removeConstituent = (coId: string, ki: number, li: number, xi: number) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[ki].levels];
      const consts = [...levels[li].consts];
      consts.splice(xi, 1);
      levels[li] = { ...levels[li], consts };
      cascades[ki] = { ...cascades[ki], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const addLevel = async (coId: string, ki: number) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[ki].levels, level([], "Fixed")];
      cascades[ki] = { ...cascades[ki], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);

    try {
      const res = await postJSON<{ version: number; audit: unknown[] }>("/api/apply", {
        grain: "cascades",
        cohorts: next,
        change: "Added level to cascade",
      });
      onStateUpdated(res.version, res.audit);
      showToast(`New level added & persisted to database (v${res.version})!`);
    } catch {
      showToast("Level added. Click 'Implement configuration' to save permanently to DB.", true);
    }
  };

  const removeLevel = (coId: string, ki: number, li: number) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[ki].levels];
      levels.splice(li, 1);
      cascades[ki] = { ...cascades[ki], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const addCascade = (coId: string) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [
        ...c.cascades,
        cascade(`Cascade ${String.fromCharCode(65 + c.cascades.length)}`, 50, []),
      ];
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const removeCascade = (coId: string, ki: number) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      if (c.cascades.length <= 1) {
        showToast("Cannot delete the last cascade in a cohort", true);
        return c;
      }
      const cascades = [...c.cascades];
      cascades.splice(ki, 1);
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  const updateCascadeWeight = (coId: string, ki: number, weight: number) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const cascades = [...c.cascades];
      cascades[ki] = { ...cascades[ki], weight };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
  };

  // Reorder constituents via Drag and Drop
  const handleDrop = (targetCoId: string, targetKi: number, targetLi: number, targetXi: number) => {
    if (!dragInfo) return;
    if (dragInfo.coId !== targetCoId || dragInfo.ki !== targetKi || dragInfo.li !== targetLi) return;
    const next = cohorts.map((c) => {
      if (c.id !== targetCoId) return c;
      const cascades = [...c.cascades];
      const levels = [...cascades[targetKi].levels];
      const consts = [...levels[targetLi].consts];
      const [moved] = consts.splice(dragInfo.xi, 1);
      consts.splice(targetXi, 0, moved);
      levels[targetLi] = { ...levels[targetLi], consts };
      cascades[targetKi] = { ...cascades[targetKi], levels };
      return { ...c, cascades };
    });
    onChangeCohorts(next);
    setDragInfo(null);
  };

  // Implement Cascades
  const implementCascades = async () => {
    if (blockers.length > 0) {
      showToast("Blocked: Critical guardrail issues must be fixed before implementing cascades", true);
      return;
    }
    setSubmitting(true);
    try {
      const res = await postJSON<{ version: number; audit: unknown[] }>("/api/apply", {
        grain: "cascades",
        cohorts,
        change: "Cascade routing configuration updated",
      });
      onStateUpdated(res.version, res.audit);
      showToast(`Cascade configuration implemented (v${res.version})!`);
    } catch (err: unknown) {
      showToast((err as Error).message || "Failed to implement cascades", true);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="app">
      <div>
        <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center", marginBottom: 14 }}>
          <button type="button" className="btn sm" onClick={resetToSketch}>
            Reset to sketch
          </button>
          <button type="button" className="btn sm" onClick={loadBroken}>
            Load a broken config
          </button>
          <button type="button" className="btn sm" onClick={setBaseline}>
            Set baseline (for impact)
          </button>

          <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 6, fontFamily: "var(--font-mono)", fontSize: 11 }}>
            <span>Applicant Volume:</span>
            <input
              type="number"
              className="numin"
              style={{ width: 90, padding: "3px 6px" }}
              value={totalUsers}
              onChange={(e) => onChangeTotalUsers(Math.max(100, parseInt(e.target.value) || 10000))}
              step={5000}
            />
            <span style={{ color: "var(--muted)" }}>users</span>
          </div>
        </div>

        <div className="cohorts-row" id="cohortsRow">
          {cohorts.map((co) => {
            const color = cohortColor(cohorts, co.id);
            const sz = cohortSize(co);
            const bureaus = cohortBureaus(co);
            const wf = cohortWaterfall(cohorts, switches, co, totalUsers);
            const baseServed = baseline ? baseline[co.id] : null;

            return (
              <div key={co.id} className="col full">
                <div className="col-hd">
                  <div className="col-top">
                    <span className="chip" style={{ background: color }}>
                      {co.name}
                    </span>
                    <div className="col-size">
                      <b>{sz.toFixed(1)}%</b> of users ({Math.round((sz / 100) * totalUsers).toLocaleString()})
                    </div>
                  </div>

                  <div className="segchips">
                    {bureaus.map((b) => (
                      <span key={b} className="segchip on">
                        {b.replace(/_/g, " ")}
                      </span>
                    ))}
                  </div>
                </div>

                <div className="card-body">
                  {/* Left Column: Waterfall Instrument Readout */}
                  <div className="wf-col">
                    <div className="wf">
                      <div className="wf-top">
                        <b>{Math.round(wf.users).toLocaleString()}</b> users in cohort
                      </div>

                      <div className="wf-row">
                        <span className="wf-l">Served</span>
                        <div className="wf-bar">
                          <i style={{ width: `${wf.users ? (wf.served / wf.users) * 100 : 0}%` }} />
                        </div>
                        <span className="wf-n">
                          {Math.round(wf.served).toLocaleString()} ({wf.users ? ((wf.served / wf.users) * 100).toFixed(1) : 0}%)
                        </span>
                      </div>

                      <div className="wf-row lo">
                        <span className="wf-l">Leftover</span>
                        <div className="wf-bar">
                          <i className="loi" style={{ width: `${wf.users ? (wf.leftover / wf.users) * 100 : 0}%` }} />
                        </div>
                        <span className="wf-n">
                          {Math.round(wf.leftover).toLocaleString()} ({wf.users ? ((wf.leftover / wf.users) * 100).toFixed(1) : 0}%)
                        </span>
                      </div>

                      {/* Waterfall level breakdown */}
                      {wf.cascades.map((cw, ki) => (
                        <div key={cw.id} className="wf-casc">
                          {co.cascades.length > 1 && (
                            <div className="wf-casc-h">
                              {cw.label} ({cw.weight}%)
                            </div>
                          )}
                          {cw.levels.map((l, li) => (
                            <div key={li} className="wf-lv">
                              <div className="wf-crow">
                                <span className="wf-l">L{li + 1}</span>
                                <div className="wf-bar sm">
                                  <i style={{ width: `${cw.users ? (l.total / cw.users) * 100 : 0}%` }} />
                                </div>
                                <span className="wf-n">{Math.round(l.total).toLocaleString()}</span>
                              </div>
                              {l.consts.map((cc) => (
                                <div key={cc.label} className="wf-cl" style={{ marginLeft: 16 }}>
                                  • {cc.label}: {Math.round(cc.count).toLocaleString()}
                                </div>
                              ))}
                            </div>
                          ))}
                        </div>
                      ))}

                      {baseServed != null && (
                        <div className="wf-impact">
                          Baseline: {Math.round(baseServed).toLocaleString()} served
                          <br />
                          Delta:{" "}
                          <span
                            className={
                              wf.served > baseServed
                                ? "up"
                                : wf.served < baseServed
                                ? "down"
                                : "flat"
                            }
                          >
                            {wf.served >= baseServed ? "+" : ""}
                            {(wf.served - baseServed).toLocaleString()} (
                            {(((wf.served - baseServed) / (baseServed || 1)) * 100).toFixed(1)}%)
                          </span>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Right Column: Cascades & Flow spine */}
                  <div className="cascades-col">
                    {co.cascades.map((k, ki) => (
                      <div key={k.id} className={`cascade ${co.cascades.length === 1 ? "solo" : ""}`}>
                        {co.cascades.length > 1 && (
                          <div className="casc-hd">
                            <span className="casc-tag">{k.label}</span>
                            <div className="casc-wt">
                              Split:
                              <input
                                type="number"
                                value={k.weight}
                                onChange={(e) =>
                                  updateCascadeWeight(co.id, ki, parseFloat(e.target.value) || 0)
                                }
                              />
                              %
                            </div>
                            <button
                              type="button"
                              className="mini danger mini"
                              onClick={() => removeCascade(co.id, ki)}
                              title="Delete cascade"
                            >
                              ×
                            </button>
                          </div>
                        )}

                        <div className="levels-flow">
                          {k.levels.map((l, li) => {
                            const shares = allocShares(l);
                            const activeCount = activeConsts(switches, l).length;
                            const ovLbl = overlapLabel(switches, l);
                            const formKey = `${co.id}-${ki}-${li}`;
                            const isFormOpen = activeFormKey === formKey;

                            return (
                              <div key={l.id} className="level">
                                <div className="level-hd">
                                  <span className="lvltag">L{li + 1}</span>
                                  <input
                                    type="text"
                                    className="lvl-name-input"
                                    style={{
                                      border: "1px solid var(--border)",
                                      background: "var(--surface)",
                                      borderRadius: 4,
                                      padding: "2px 6px",
                                      fontSize: 12,
                                      color: "var(--fg)",
                                      maxWidth: 140,
                                    }}
                                    value={l.label || ""}
                                    placeholder={`Level ${li + 1} Name`}
                                    onChange={(e) => updateLevelLabel(co.id, ki, li, e.target.value)}
                                  />
                                  <select
                                    value={l.basis}
                                    onChange={(e) =>
                                      updateLevelBasis(co.id, ki, li, e.target.value as Basis)
                                    }
                                  >
                                    {SPLITS.map((s) => (
                                      <option key={s} value={s}>
                                        {s}
                                      </option>
                                    ))}
                                  </select>

                                  {l.basis === "Propensity" && (
                                    <div className="thresh">
                                      Gate: ≥
                                      <input
                                        type="number"
                                        value={l.thresh}
                                        onChange={(e) =>
                                          updateLevelThresh(
                                            co.id,
                                            ki,
                                            li,
                                            parseFloat(e.target.value) || 0
                                          )
                                        }
                                      />
                                    </div>
                                  )}

                                  <div className="lvl-tools">
                                    <button
                                      type="button"
                                      className="mini danger"
                                      onClick={() => removeLevel(co.id, ki, li)}
                                      title="Delete level"
                                    >
                                      ×
                                    </button>
                                  </div>
                                </div>

                                <div className="constituents">
                                  {l.consts.map((cc, xi) => {
                                    const isOff = isUniversallyOff(switches, cc);
                                    const share = shares[xi] || 0;

                                    return (
                                      <div
                                        key={fullKey(cc) + xi}
                                        className={`crow ${!cc.active ? "off" : ""} ${isOff ? "uoff" : ""}`}
                                        draggable
                                        onDragStart={() =>
                                          setDragInfo({ coId: co.id, ki, li, xi })
                                        }
                                        onDragOver={(e) => e.preventDefault()}
                                        onDrop={() => handleDrop(co.id, ki, li, xi)}
                                      >
                                        <div className="cmain">
                                          <span className="grip">⋮⋮</span>
                                          <span className="order">{xi + 1}</span>
                                          <div className="clabel" style={{ display: "flex", alignItems: "center", gap: 6 }}>
                                            <input
                                              type="text"
                                              className="c-name-input"
                                              style={{
                                                border: "none",
                                                background: "transparent",
                                                fontWeight: 600,
                                                fontSize: 12,
                                                color: "var(--fg)",
                                                maxWidth: 160,
                                                padding: "1px 4px",
                                              }}
                                              value={cc.label || ""}
                                              placeholder={clabel(cc)}
                                              onChange={(e) => updateConstituentLabel(co.id, ki, li, xi, e.target.value)}
                                            />
                                            {isOff && (
                                              <span className="uoff-badge">OFF</span>
                                            )}
                                          </div>
                                          <div
                                            className={`toggle ${cc.active && !isOff ? "on" : ""}`}
                                            onClick={() =>
                                              toggleConstituentActive(co.id, ki, li, xi)
                                            }
                                          />
                                          <button
                                            type="button"
                                            className="mini danger"
                                            onClick={() => removeConstituent(co.id, ki, li, xi)}
                                          >
                                            ×
                                          </button>
                                        </div>

                                        <div className="cmeta">
                                          {l.basis === "Weighted" && cc.active && (
                                            <div className="metatag">
                                              wt:
                                              <input
                                                type="number"
                                                className="tiny"
                                                value={cc.weight || 0}
                                                onChange={(e) =>
                                                  updateConstituentWeight(
                                                    co.id,
                                                    ki,
                                                    li,
                                                    xi,
                                                    parseFloat(e.target.value) || 0
                                                  )
                                                }
                                              />
                                            </div>
                                          )}

                                          <span
                                            className={`pqb ${
                                              cc.pq === "PQ1"
                                                ? "pq1"
                                                : cc.pq === "PQ2"
                                                ? "pq2"
                                                : "pq3"
                                            }`}
                                          >
                                            {cc.pq}
                                          </span>

                                          <span
                                            className={`pqb ${
                                              cc.prop === "HIGH"
                                                ? "prh"
                                                : cc.prop === "LOW"
                                                ? "prl"
                                                : "pq3"
                                            }`}
                                          >
                                            {cc.prop}
                                          </span>
                                        </div>
                                      </div>
                                    );
                                  })}
                                </div>

                                {l.basis === "Weighted" && activeCount > 1 && (
                                  <div className="allocbar">
                                    {l.consts.map((cc, xi) => (
                                      <i
                                        key={xi}
                                        style={{
                                          width: `${shares[xi] || 0}%`,
                                          background: `hsl(${(xi * 90) % 360}, 60%, 50%)`,
                                        }}
                                      />
                                    ))}
                                  </div>
                                )}

                                <div className="split-note">{splitNote(l)}</div>
                                {ovLbl && <div className="ov-note">{ovLbl}</div>}

                                {/* Add Constituent Form toggle / inline component */}
                                {!isFormOpen ? (
                                  <button
                                    type="button"
                                    className="addlevel-sm"
                                    onClick={() => openForm(co.id, ki, li)}
                                  >
                                    + Add constituent to L{li + 1}
                                  </button>
                                ) : (
                                  <div className="addform">
                                    <div className="afp">
                                      <div className="af-row">
                                        <span className="af-l">Partner</span>
                                        <select
                                          value={formPartner}
                                          onChange={(e) =>
                                            handlePartnerSelect(e.target.value)
                                          }
                                        >
                                          {Object.keys(ROSTER).map((p) => (
                                            <option key={p} value={p}>
                                              {p}
                                            </option>
                                          ))}
                                        </select>
                                      </div>

                                      <div className="af-row">
                                        <span className="af-l">
                                          {afSubLabel(formPartner)}
                                        </span>
                                        <div className="af-chips">
                                          {afSubs(formPartner).map((s) => (
                                            <button
                                              key={s}
                                              type="button"
                                              className={`afchip ${
                                                formSubs.includes(s) ? "on" : ""
                                              }`}
                                              onClick={() => toggleFormSub(s)}
                                            >
                                              {s}
                                            </button>
                                          ))}
                                        </div>
                                      </div>

                                      <div className="af-row">
                                        <span className="af-l">PQ</span>
                                        <div className="af-chips">
                                          {PQS.map((pq) => (
                                            <button
                                              key={pq}
                                              type="button"
                                              className={`afchip ${
                                                formPqs.includes(pq) ? "on" : ""
                                              }`}
                                              onClick={() => toggleFormPq(pq)}
                                              title={PQ_DESC[pq]}
                                            >
                                              {pq}
                                            </button>
                                          ))}
                                        </div>
                                      </div>

                                      <div className="af-row">
                                        <span className="af-l">Propensity</span>
                                        <div className="af-chips">
                                          {PROPS.map((pr) => (
                                            <button
                                              key={pr}
                                              type="button"
                                              className={`afchip ${
                                                formProps.includes(pr) ? "on" : ""
                                              }`}
                                              onClick={() => toggleFormProp(pr)}
                                              title={PROP_DESC[pr]}
                                            >
                                              {pr}
                                            </button>
                                          ))}
                                        </div>
                                      </div>

                                      <div className="af-foot">
                                        <button
                                          type="button"
                                          className="btn sm accent"
                                          onClick={() => applyAddForm(co.id, ki, li)}
                                        >
                                          Apply to level
                                        </button>
                                        <button
                                          type="button"
                                          className="btn sm"
                                          onClick={closeForm}
                                        >
                                          Cancel
                                        </button>
                                      </div>
                                    </div>
                                  </div>
                                )}
                              </div>
                            );
                          })}

                          <button
                            type="button"
                            className="addlevel"
                            onClick={() => addLevel(co.id, ki)}
                          >
                            + Add level to {k.label}
                          </button>
                        </div>
                      </div>
                    ))}

                    <button
                      type="button"
                      className="addcascade"
                      onClick={() => addCascade(co.id)}
                    >
                      + Add new cascade (A/B split)
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Rail on the right: Guardrails & Implement */}
      <div className="rail">
        <div className="panel">
          <div className="panel-h">
            <h3>
              <span className="ic"></span> Coverage guardrail
            </h3>
            <span className="sub">validate()</span>
          </div>

          <div className="cov-summary" id="covSummary">
            <div className={`cov-pill ${cov.covered === 100 ? "ok" : "warn"}`}>
              <div className="n">{cov.covered.toFixed(0)}%</div>
              <div className="t">covered</div>
            </div>
            <div className={`cov-pill ${cov.overlap > 0 ? "crit" : "ok"}`}>
              <div className="n">{cov.overlap.toFixed(0)}%</div>
              <div className="t">overlap</div>
            </div>
            <div className={`cov-pill ${cov.uncov > 0 ? "warn" : "ok"}`}>
              <div className="n">{cov.uncov.toFixed(0)}%</div>
              <div className="t">uncovered</div>
            </div>
          </div>

          <div className="findings" id="findings">
            {findings.length === 0 ? (
              <div className="allgood">
                ✓ Config fully valid
                <small>Zero critical errors or warnings across cascades</small>
              </div>
            ) : (
              findings.map((f, i) => (
                <div key={i} className={`finding ${f.kind}`}>
                  <div className="ft">{f.title}</div>
                  <div className="fd">{f.desc}</div>
                  <div className="loc">{f.loc}</div>
                </div>
              ))
            )}
          </div>
        </div>

        <div className="panel">
          <div className="panel-h">
            <h3>
              <span className="ic"></span> Implement cascades
            </h3>
            <span className="sub">changes cascades only</span>
          </div>

          <div className="gate-uncovered" id="gateUncovered">
            {blockers.map((b, i) => (
              <div key={i} className="guc">
                <div className="gt">⛔ {b.title}</div>
                <div className="gd">{b.desc}</div>
              </div>
            ))}
          </div>

          <button
            type="button"
            className={`implement ${blockers.length > 0 ? "blocked" : ""}`}
            id="implementBtn"
            disabled={submitting || blockers.length > 0}
            onClick={implementCascades}
          >
            {submitting ? "Implementing…" : "Implement configuration"}
          </button>

          <div className="gate-note" id="gateNote">
            {blockers.length > 0
              ? `Blocked: ${blockers.length} critical error(s) must be fixed`
              : "Applies the cascades (levels & constituents) to live traffic."}
          </div>
        </div>
      </div>
    </div>
  );
}
