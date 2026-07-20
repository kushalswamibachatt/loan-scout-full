"use client";

import { useMemo, useState } from "react";
import {
  FEATURES,
  ROSTER,
  SPLITS,
  cascade,
  claimedCells,
  cohort,
  cohortColor,
  cohortSize,
  consti,
  coverageShares,
  level,
  partnerLenders,
  runGuardrail,
  type Basis,
  type Cohort,
  type Finding,
  type SwitchDef,
} from "@/lib/prd";
import { postJSON } from "@/lib/api";

interface Props {
  cohorts: Cohort[];
  switches: SwitchDef[];
  onChangeCohorts: (next: Cohort[]) => void;
  onStateUpdated: (version: number, audit: unknown[]) => void;
  showToast: (msg: string, crit?: boolean) => void;
}

export default function CohortBreakdown({
  cohorts,
  switches,
  onChangeCohorts,
  onStateUpdated,
  showToast,
}: Props) {
  const [submitting, setSubmitting] = useState(false);

  // Modal state for adding a new cohort
  const [showModal, setShowModal] = useState(false);
  const [newCohortName, setNewCohortName] = useState("");
  const [newCohortWeight, setNewCohortWeight] = useState(20);
  const [newCohortBasis, setNewCohortBasis] = useState<Basis>("Fixed");
  const [newCohortPartner, setNewCohortPartner] = useState("Prefr");

  // Calculate sizes and MECE coverage
  const sizes = useMemo(() => cohorts.map((c) => cohortSize(c)), [cohorts]);
  const totalSize = useMemo(() => sizes.reduce((a, b) => a + b, 0), [sizes]);
  const cov = useMemo(() => coverageShares(cohorts), [cohorts]);

  // Findings for cohort grain (overlaps, gaps)
  const findings = useMemo(
    () => runGuardrail(cohorts, switches).filter((f) => f.title.includes("Segment") || f.title.includes("Cohort")),
    [cohorts, switches]
  );
  const overlapBlockers = useMemo(
    () => findings.filter((f) => f.kind === "crit" && f.title === "Segment overlap"),
    [findings]
  );

  // SVG Conic Gradient / Pie Segments calculation
  const pieGradient = useMemo(() => {
    let currentPct = 0;
    const stops: string[] = [];
    cohorts.forEach((c, idx) => {
      const color = cohortColor(cohorts, c.id);
      const sz = sizes[idx] || 0;
      const start = currentPct;
      const end = currentPct + sz;
      currentPct = end;
      stops.push(`${color} ${start.toFixed(2)}% ${end.toFixed(2)}%`);
    });
    if (currentPct < 100) {
      stops.push(`var(--surface-3) ${currentPct.toFixed(2)}% 100%`);
    }
    return `conic-gradient(${stops.join(", ")})`;
  }, [cohorts, sizes]);

  // Update a cohort's segment definition
  const toggleFeatureVal = (coId: string, featKey: string, val: string) => {
    const next = cohorts.map((c) => {
      if (c.id !== coId) return c;
      const current = c.seg[featKey] ? [...c.seg[featKey]!] : [];
      const idx = current.indexOf(val);
      if (idx >= 0) {
        current.splice(idx, 1);
      } else {
        current.push(val);
      }
      return { ...c, seg: { ...c.seg, [featKey]: current.length ? current : undefined } };
    });
    onChangeCohorts(next);
  };

  const updateCohortName = (coId: string, name: string) => {
    onChangeCohorts(
      cohorts.map((c) => (c.id === coId ? { ...c, name } : c))
    );
  };

  const openAddModal = () => {
    setNewCohortName(`Cohort ${cohorts.length + 1}`);
    setNewCohortWeight(20);
    setNewCohortBasis("Fixed");
    setNewCohortPartner("Prefr");
    setShowModal(true);
  };

  const rebalanceCohortWeights = () => {
    const totalW = cohorts.reduce((sum, c) => sum + (c.cascades[0]?.weight || 100), 0) || 1;
    if (Math.abs(totalW - 100) < 0.1) {
      showToast("Cohort weights are already balanced to 100%");
      return;
    }
    let allocated = 0;
    const rebalanced = cohorts.map((c, idx) => {
      const oldW = c.cascades[0]?.weight || 100;
      let newW: number;
      if (idx === cohorts.length - 1) {
        newW = Math.max(0, 100 - allocated);
      } else {
        newW = Math.round((oldW / totalW) * 100);
        allocated += newW;
      }
      const cascades = c.cascades.map((k, kIdx) => (kIdx === 0 ? { ...k, weight: newW } : k));
      return { ...c, cascades };
    });
    onChangeCohorts(rebalanced);
    showToast("Rebalanced all cohort weights to sum to 100%");
  };

  const submitNewCohort = () => {
    if (!newCohortName.trim()) {
      showToast("Cohort name is required", true);
      return;
    }
    const targetW = Math.min(90, Math.max(1, newCohortWeight));
    const remainingW = 100 - targetW;
    const currentTotal = cohorts.reduce((sum, c) => sum + (c.cascades[0]?.weight || 100), 0) || 1;

    let allocated = 0;
    const rebalancedExisting = cohorts.map((c, idx) => {
      const oldW = c.cascades[0]?.weight || (100 / cohorts.length);
      let newW: number;
      if (idx === cohorts.length - 1) {
        newW = Math.max(0, remainingW - allocated);
      } else {
        newW = Math.round((oldW / currentTotal) * remainingW);
        allocated += newW;
      }
      const cascades = c.cascades.map((k, kIdx) => (kIdx === 0 ? { ...k, weight: newW } : k));
      return { ...c, cascades };
    });

    const slug = "COHORT_" + Math.random().toString(36).substring(2, 7).toUpperCase();
    const firstConst = consti(newCohortPartner, partnerLenders(newCohortPartner)[0] || "default", "default", 100);
    const firstLevel = level([firstConst], newCohortBasis, 50, "Level 1");
    const newCo = cohort(newCohortName.trim(), {}, [cascade("Cascade A", targetW, [firstLevel])]);
    newCo.id = slug;

    onChangeCohorts([...rebalancedExisting, newCo]);
    setShowModal(false);
    showToast(`Created cohort "${newCohortName.trim()}" (${targetW}%). Weights rebalanced to 100%.`);
  };

  const removeCohort = (coId: string) => {
    if (cohorts.length <= 1) {
      showToast("Cannot delete the only cohort", true);
      return;
    }
    onChangeCohorts(cohorts.filter((c) => c.id !== coId));
  };

  const implementCohorts = async () => {
    if (overlapBlockers.length > 0) {
      showToast("Blocked: Segment overlap must be resolved before implementing cohorts", true);
      return;
    }
    setSubmitting(true);
    try {
      const res = await postJSON<{ version: number; audit: unknown[] }>("/api/apply", {
        grain: "cohorts",
        cohorts,
      });
      onStateUpdated(res.version, res.audit);
      showToast(`Cohort definitions implemented successfully (v${res.version})!`);
    } catch (err: unknown) {
      showToast((err as Error).message || "Failed to implement cohorts", true);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="app">
      <div className="panel">
        <div className="seg-split">
          <div className="pie-wrap">
            <div
              className="pie"
              id="segPie"
              style={{ background: pieGradient }}
            >
              <div className="pie-hole">
                <b>{Math.round(totalSize)}%</b>
                <small>claimed</small>
              </div>
            </div>
            <div className="pie-cap" id="pieCap">
              {cohorts.length} cohorts · {cov.covered.toFixed(0)}% covered
            </div>
          </div>

          <div className="legend" id="segLegend">
            {cohorts.map((c, idx) => {
              const color = cohortColor(cohorts, c.id);
              const sz = sizes[idx] || 0;
              return (
                <div key={c.id} className="leg edit">
                  <div className="sw" style={{ background: color }} />
                  <div className="leg-main">
                    <div className="leg-t">
                      <input
                        className="cohort-name"
                        value={c.name}
                        onChange={(e) => updateCohortName(c.id, e.target.value)}
                        placeholder="Cohort name"
                      />
                      <span className="chip" style={{ background: color }}>
                        {sz.toFixed(1)}%
                      </span>
                      <button
                        className="mini danger"
                        onClick={() => removeCohort(c.id)}
                        title="Delete cohort"
                        style={{ marginLeft: "auto" }}
                      >
                        ×
                      </button>
                    </div>

                    <div className="leg-chips">
                      {FEATURES.map((f) => (
                        <div key={f.key} className="charrow">
                          <span className="charlbl">{f.name}:</span>
                          <div className="af-chips">
                            {f.values.map((v) => {
                              const sel = c.seg[f.key] || [];
                              const isOn = sel.includes(v);
                              return (
                                <button
                                  key={v}
                                  type="button"
                                  className={`afchip ${isOn ? "on" : ""}`}
                                  onClick={() => toggleFeatureVal(c.id, f.key, v)}
                                >
                                  {v.replace(/_/g, " ")}
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              );
            })}

            <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
              <button type="button" className="addlevel addcohort-b" style={{ flex: 1 }} onClick={openAddModal}>
                + Add new cohort
              </button>
              <button type="button" className="btn sm" style={{ padding: "6px 12px" }} onClick={rebalanceCohortWeights} title="Scale weights proportionally so total equals 100%">
                ⚖ Rebalance (100%)
              </button>
            </div>
          </div>
        </div>

        <div className="chars-note" id="charsNote">
          Tick feature values for each cohort. Unchecked features mean &ldquo;any&rdquo;. The total must be MECE (100% covered, 0% overlap).
        </div>
      </div>

      <div className="rail">
        <div className="panel">
          <div className="panel-h">
            <h3>
              <span className="ic"></span> Coverage guardrail
            </h3>
            <span className="sub">cohorts</span>
          </div>

          <div className="cov-summary" id="cohortCov">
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

          <div className="mece-banner" id="meceBanner" style={{ marginBottom: 10 }}>
            {cov.covered === 100 && cov.overlap === 0 ? (
              <span className="mece-tag good">✓ Set is MECE (100% covered, 0% overlap)</span>
            ) : cov.overlap > 0 ? (
              <span className="mece-tag bad">⚠ Overlap detected ({cov.overlap.toFixed(1)}%) — blocking</span>
            ) : (
              <span className="mece-tag warnt">! Uncovered traffic ({cov.uncov.toFixed(1)}%) — non-blocking</span>
            )}
          </div>

          <div className="findings" id="cohortFindings">
            {findings.length === 0 ? (
              <div className="allgood">
                ✓ No cohort issues
                <small>Cohort definitions form a valid non-overlapping set</small>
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
              <span className="ic"></span> Implement cohorts
            </h3>
            <span className="sub">changes cohort definitions only</span>
          </div>

          <div className="ci-note">
            <b>Fair warning —</b> applies to <b>all cohorts at once</b>. Any cohort whose definition you change keeps its <b>last / default cascade</b> until you edit it in §02 — verify those before shipping.
          </div>

          <button
            type="button"
            className={`implement ${overlapBlockers.length > 0 ? "blocked" : ""}`}
            id="implementCohortBtn"
            disabled={submitting || overlapBlockers.length > 0}
            onClick={implementCohorts}
          >
            {submitting ? "Implementing…" : "Implement cohort changes"}
          </button>

          <div className="gate-note" id="cohortGateNote">
            {overlapBlockers.length > 0
              ? "Blocked: Overlap must be 0% before implementing"
              : "Ready to update cohort definitions"}
          </div>
        </div>
      </div>

      {/* ADD NEW COHORT MODAL */}
      {showModal && (
        <div
          style={{
            position: "fixed",
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            background: "rgba(10, 15, 20, 0.75)",
            backdropFilter: "blur(6px)",
            zIndex: 9999,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 20,
          }}
        >
          <div
            style={{
              background: "var(--surface)",
              border: "1px solid var(--border)",
              borderRadius: 12,
              padding: 24,
              maxWidth: 480,
              width: "100%",
              boxShadow: "0 20px 40px rgba(0,0,0,0.5)",
            }}
          >
            <h3 style={{ margin: "0 0 16px", color: "var(--fg)", fontSize: 18 }}>
              Configure New Cohort
            </h3>

            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, marginBottom: 4 }}>
                  Cohort Name:
                </label>
                <input
                  type="text"
                  style={{
                    width: "100%",
                    padding: "8px 12px",
                    background: "var(--bg)",
                    border: "1px solid var(--border)",
                    borderRadius: 6,
                    color: "var(--fg)",
                    fontSize: 13,
                  }}
                  value={newCohortName}
                  onChange={(e) => setNewCohortName(e.target.value)}
                  placeholder="e.g. Salaried Prime Users"
                  autoFocus
                />
              </div>

              <div style={{ display: "flex", gap: 12 }}>
                <div style={{ flex: 1 }}>
                  <label style={{ display: "block", fontSize: 12, fontWeight: 600, marginBottom: 4 }}>
                    Traffic Weight (%):
                  </label>
                  <input
                    type="number"
                    style={{
                      width: "100%",
                      padding: "8px 12px",
                      background: "var(--bg)",
                      border: "1px solid var(--border)",
                      borderRadius: 6,
                      color: "var(--fg)",
                      fontSize: 13,
                    }}
                    value={newCohortWeight}
                    onChange={(e) => setNewCohortWeight(parseFloat(e.target.value) || 0)}
                    min={1}
                    max={100}
                  />
                </div>

                <div style={{ flex: 1 }}>
                  <label style={{ display: "block", fontSize: 12, fontWeight: 600, marginBottom: 4 }}>
                    First Level Strategy:
                  </label>
                  <select
                    style={{
                      width: "100%",
                      padding: "8px 12px",
                      background: "var(--bg)",
                      border: "1px solid var(--border)",
                      borderRadius: 6,
                      color: "var(--fg)",
                      fontSize: 13,
                    }}
                    value={newCohortBasis}
                    onChange={(e) => setNewCohortBasis(e.target.value as Basis)}
                  >
                    {SPLITS.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, marginBottom: 4 }}>
                  Initial Partner Offer:
                </label>
                <select
                  style={{
                    width: "100%",
                    padding: "8px 12px",
                    background: "var(--bg)",
                    border: "1px solid var(--border)",
                    borderRadius: 6,
                    color: "var(--fg)",
                    fontSize: 13,
                  }}
                  value={newCohortPartner}
                  onChange={(e) => setNewCohortPartner(e.target.value)}
                >
                  {Object.keys(ROSTER).map((p) => (
                    <option key={p} value={p}>
                      {p}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 24 }}>
              <button
                type="button"
                className="btn sm"
                onClick={() => setShowModal(false)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="implement"
                style={{ width: "auto", padding: "8px 18px" }}
                onClick={submitNewCohort}
              >
                Confirm &amp; Add Cohort
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
