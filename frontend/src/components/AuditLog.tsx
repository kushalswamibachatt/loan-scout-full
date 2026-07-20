"use client";

import { type AuditRow } from "@/lib/prd";

interface Props {
  audit: AuditRow[];
  sessionLogs?: string[];
}

export default function AuditLog({ audit, sessionLogs = [] }: Props) {
  return (
    <div className="panel">
      <div className="audit-tablewrap">
        <table className="audit">
          <thead>
            <tr>
              <th>Version</th>
              <th>Date</th>
              <th>By</th>
              <th>Change</th>
              <th>
                Approval @ start
                <br />
                <small>overall</small>
              </th>
              <th>
                Approval @ start
                <br />
                <small>1st partner</small>
              </th>
              <th>
                Approval after
                <br />
                <small>overall</small>
              </th>
              <th>
                Approval after
                <br />
                <small>1st partner</small>
              </th>
              <th>Δ 3d</th>
              <th>Δ 7d</th>
              <th>Δ 14d</th>
              <th>Measured on</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody id="auditBody">
            {audit.map((row, idx) => (
              <tr key={row.v + idx}>
                <td className="vv">{row.v}</td>
                <td>{row.date}</td>
                <td>{row.by}</td>
                <td className="au-change">{row.change}</td>
                <td>{row.before != null ? `${row.before}%` : "—"}</td>
                <td>{row.lb != null ? `${row.lb}%` : "—"}</td>
                <td>{row.after != null ? `${row.after}%` : "—"}</td>
                <td>{row.l1 != null ? `${row.l1}%` : "—"}</td>

                <td className={row.d3 == null ? "measuring" : row.d3 > 0 ? "up" : "down"}>
                  {row.d3 != null ? `${row.d3 > 0 ? "+" : ""}${row.d3}%` : "—"}
                </td>
                <td className={row.d7 == null ? "measuring" : row.d7 > 0 ? "up" : "down"}>
                  {row.d7 != null ? `${row.d7 > 0 ? "+" : ""}${row.d7}%` : "—"}
                </td>
                <td className={row.d14 == null ? "measuring" : row.d14 > 0 ? "up" : "down"}>
                  {row.d14 != null ? `${row.d14 > 0 ? "+" : ""}${row.d14}%` : "—"}
                </td>

                <td>{row.users != null ? `${row.users.toLocaleString()} users` : "measuring…"}</td>
                <td>
                  <span
                    className={`st-badge ${
                      row.status === "promoted"
                        ? "st-promoted"
                        : row.status === "rolled back"
                        ? "st-rolled"
                        : "st-measuring"
                    }`}
                  >
                    {row.status}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="audit-caption">
        <b>Status</b> — <b>measuring:</b> live now, inside its window, Δ not trustworthy yet. <b>promoted:</b> window closed, approval improved, kept as default. <b>rolled back:</b> window closed, approval regressed, reverted. <b>Columns</b> — approval @ start (before) vs overall & 1st-partner (L1) approval after; Δ at 3 / 7 / 14 days shows it stabilising as data accrues; &ldquo;measured on&rdquo; = users in the sample (bigger = more reliable).
      </div>

      <div className="panel-h" style={{ margin: "18px 0 0" }}>
        <h3>
          <span className="ic"></span> Changes this session
        </h3>
        <span className="sub">not yet shipped — impact pending</span>
      </div>

      <div className="sess-list" id="sessList">
        {sessionLogs.length === 0 ? (
          <div className="sess">
            <span className="sl">Current workspace synchronized with version log</span>
            <span className="sp2">up to date</span>
          </div>
        ) : (
          sessionLogs.map((log, i) => (
            <div key={i} className="sess">
              <span className="sl">• {log}</span>
              <span className="sp2">uncommitted edit</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
