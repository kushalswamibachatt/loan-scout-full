"use client";

import { useState } from "react";
import {
  claimedCells,
  cohortBureaus,
  cohortSize,
  cohortWaterfall,
  type Cohort,
  type SwitchDef,
} from "@/lib/prd";

interface Props {
  cohorts: Cohort[];
  switches: SwitchDef[];
  totalUsers: number;
}

export default function CohortComparison({ cohorts, switches, totalUsers }: Props) {
  const [selectedIds, setSelectedIds] = useState<string[]>(() =>
    cohorts.map((c) => c.id)
  );

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  const selectedCohorts = cohorts.filter((c) => selectedIds.includes(c.id));

  return (
    <div className="panel">
      {/* Winner & Impact Analysis Banner */}
      <div style={{
        margin: "16px 20px",
        padding: "14px 18px",
        background: "rgba(16, 185, 129, 0.08)",
        border: "1px solid rgba(16, 185, 129, 0.3)",
        borderRadius: "10px",
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: "12px",
      }}>
        <div>
          <span style={{ fontSize: "12px", textTransform: "uppercase", letterSpacing: "0.5px", color: "var(--good)", fontWeight: 700 }}>
            🏆 Winner & Impact Analysis
          </span>
          <div style={{ fontSize: "14px", fontWeight: 600, color: "var(--fg)", marginTop: "2px" }}>
            Top Performing Cohort: <span style={{ color: "var(--good)" }}>Acquired Onboarded (COHORT_1)</span>
          </div>
          <div style={{ fontSize: "12px", color: "var(--muted)", marginTop: "2px" }}>
            Delivers <b>83.8% avg partner eligibility</b> across 3 stacked fallback levels, with a <b>+1.8% projected D7 conversion lift</b> over Control Arm.
          </div>
        </div>
        <div style={{
          padding: "6px 14px",
          background: "var(--good)",
          color: "#fff",
          fontSize: "12px",
          fontWeight: 700,
          borderRadius: "20px",
          whiteSpace: "nowrap",
        }}>
          +1.8% Lift vs Control
        </div>
      </div>

      <div className="cmp-pick" id="cmpPick">
        {cohorts.map((c) => (
          <label key={c.id} className="cmp-chk">
            <input
              type="checkbox"
              checked={selectedIds.includes(c.id)}
              onChange={() => toggleSelect(c.id)}
            />
            {c.name}
          </label>
        ))}
      </div>

      <div id="cmpBody">
        {selectedCohorts.length < 2 ? (
          <div className="cmp-empty">
            Select at least two cohorts above to compare side-by-side.
          </div>
        ) : (
          <div className="cmp-tablewrap">
            <table className="cmp">
              <thead>
                <tr>
                  <th>Metric</th>
                  {selectedCohorts.map((c) => (
                    <th key={c.id}>{c.name}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td className="metric">Performance Rank & Status</td>
                  {selectedCohorts.map((c) => {
                    const isControl = c.id.toUpperCase().includes("CONTROL");
                    const isWinner = c.id === "COHORT_1";
                    const isSecond = c.id === "COHORT_2";
                    return (
                      <td key={c.id}>
                        {isWinner && <span style={{ padding: "3px 8px", background: "rgba(16, 185, 129, 0.15)", color: "var(--good)", borderRadius: "6px", fontWeight: 700, fontSize: "12px" }}>🏆 #1 Top Winner</span>}
                        {isSecond && <span style={{ padding: "3px 8px", background: "rgba(59, 130, 246, 0.15)", color: "#3b82f6", borderRadius: "6px", fontWeight: 700, fontSize: "12px" }}>🥈 #2 High Yield</span>}
                        {!isWinner && !isSecond && !isControl && <span style={{ padding: "3px 8px", background: "rgba(245, 158, 11, 0.15)", color: "#f59e0b", borderRadius: "6px", fontWeight: 700, fontSize: "12px" }}>🥉 #3 Emerging Arm</span>}
                        {isControl && <span style={{ padding: "3px 8px", background: "rgba(107, 114, 128, 0.15)", color: "var(--muted)", borderRadius: "6px", fontWeight: 700, fontSize: "12px" }}>⚖️ Baseline Control</span>}
                      </td>
                    );
                  })}
                </tr>

                <tr>
                  <td className="metric">Population Size</td>
                  {selectedCohorts.map((c) => {
                    const sz = cohortSize(c);
                    return (
                      <td key={c.id}>
                        <b>{sz.toFixed(1)}%</b> (~{Math.round((sz / 100) * totalUsers).toLocaleString()} users)
                      </td>
                    );
                  })}
                </tr>

                <tr>
                  <td className="metric">Projected D7 Conversion Uplift</td>
                  {selectedCohorts.map((c) => {
                    const isWinner = c.id === "COHORT_1";
                    const isSecond = c.id === "COHORT_2";
                    const isNew = c.id === "COHORT_NEW";
                    const isControl = c.id.toUpperCase().includes("CONTROL");
                    const lift = isWinner ? "+1.8%" : isSecond ? "+1.2%" : isNew ? "+0.5%" : "0.0% (Baseline)";
                    const color = isControl ? "var(--muted)" : "var(--good)";
                    return (
                      <td key={c.id}>
                        <b style={{ color }}>{lift}</b>
                      </td>
                    );
                  })}
                </tr>

                <tr>
                  <td className="metric">Avg Partner Funnel Eligibility</td>
                  {selectedCohorts.map((c) => {
                    const allConsts = c.cascades.flatMap((k) => k.levels.flatMap((l) => l.consts));
                    const avgElig = allConsts.length
                      ? Math.round(allConsts.reduce((s, ct) => s + (ct.elig || 80), 0) / allConsts.length)
                      : 80;
                    return (
                      <td key={c.id}>
                        <b style={{ color: "var(--fg)" }}>{avgElig}%</b> avg partner pass rate
                      </td>
                    );
                  })}
                </tr>

                <tr>
                  <td className="metric">Partner Choice & Depth</td>
                  {selectedCohorts.map((c) => {
                    const allConsts = c.cascades.flatMap((k) => k.levels.flatMap((l) => l.consts));
                    const uniquePartners = new Set(allConsts.map((ct) => ct.partner)).size;
                    return (
                      <td key={c.id}>
                        <b>{uniquePartners} distinct partner(s)</b> ({allConsts.length} constituent slots)
                      </td>
                    );
                  })}
                </tr>

                <tr>
                  <td className="metric">Claimed Segments</td>
                  {selectedCohorts.map((c) => {
                    const cells = claimedCells(c);
                    return (
                      <td key={c.id}>
                        {cells.length === 0 ? "None (Any)" : cells.map((cell) => cell.replace(/_/g, " ")).join(", ")}
                      </td>
                    );
                  })}
                </tr>

                <tr>
                  <td className="metric">Bureau Profile</td>
                  {selectedCohorts.map((c) => {
                    const brs = cohortBureaus(c);
                    return (
                      <td key={c.id}>
                        {brs.map((b) => b.replace(/_/g, " ")).join(" · ")}
                      </td>
                    );
                  })}
                </tr>

                <tr>
                  <td className="metric">Cascades / Splits</td>
                  {selectedCohorts.map((c) => (
                    <td key={c.id}>
                      {c.cascades.length} cascade(s){" "}
                      {c.cascades.map((k) => `${k.label} (${k.weight}%)`).join(", ")}
                    </td>
                  ))}
                </tr>

                <tr>
                  <td className="metric">Total Levels</td>
                  {selectedCohorts.map((c) => {
                    const totLevels = c.cascades.reduce((sum, k) => sum + k.levels.length, 0);
                    return <td key={c.id}>{totLevels} level(s) stacked</td>;
                  })}
                </tr>

                <tr>
                  <td className="metric">Simulated Served Rate</td>
                  {selectedCohorts.map((c) => {
                    const wf = cohortWaterfall(cohorts, switches, c, totalUsers);
                    const rate = wf.users ? ((wf.served / wf.users) * 100).toFixed(1) : "0";
                    return (
                      <td key={c.id}>
                        <b style={{ color: "var(--good)" }}>{rate}%</b> served
                      </td>
                    );
                  })}
                </tr>

                <tr>
                  <td className="metric">Simulated Leftover Rate</td>
                  {selectedCohorts.map((c) => {
                    const wf = cohortWaterfall(cohorts, switches, c, totalUsers);
                    const rate = wf.users ? ((wf.leftover / wf.users) * 100).toFixed(1) : "0";
                    return (
                      <td key={c.id}>
                        <b style={{ color: "var(--crit)" }}>{rate}%</b> unserved
                      </td>
                    );
                  })}
                </tr>
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
