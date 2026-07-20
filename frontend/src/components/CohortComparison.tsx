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
    cohorts.slice(0, 2).map((c) => c.id)
  );

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  const selectedCohorts = cohorts.filter((c) => selectedIds.includes(c.id));

  return (
    <div className="panel">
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
