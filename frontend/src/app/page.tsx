"use client";

import { useEffect, useState } from "react";
import { getJSON } from "@/lib/api";
import { presetSketch, runGuardrail, type AuditRow, type Cohort, type SwitchDef } from "@/lib/prd";
import CohortBreakdown from "@/components/CohortBreakdown";
import UniversalSwitches from "@/components/UniversalSwitches";
import CascadeEditor from "@/components/CascadeEditor";
import CohortComparison from "@/components/CohortComparison";
import AuditLog from "@/components/AuditLog";

export default function OverviewPage() {
  const [cohorts, setCohorts] = useState<Cohort[]>([]);
  const [switches, setSwitches] = useState<SwitchDef[]>([]);
  const [audit, setAudit] = useState<AuditRow[]>([]);
  const [version, setVersion] = useState<number>(1);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(false);

  const [totalUsers, setTotalUsers] = useState<number>(50000);
  const [sessionLogs, setSessionLogs] = useState<string[]>([]);

  // Toast notification state
  const [toastMsg, setToastMsg] = useState<string | null>(null);
  const [toastCrit, setToastCrit] = useState(false);

  const showToast = (msg: string, crit = false) => {
    setToastMsg(msg);
    setToastCrit(crit);
    setTimeout(() => {
      setToastMsg((cur) => (cur === msg ? null : cur));
    }, 4000);
  };

  const handleCohortsChange = (next: Cohort[]) => {
    setCohorts(next);
    setSessionLogs((prev) => {
      const msg = `Modified cohort definitions / cascade layout (${next.length} active cohorts)`;
      return prev.includes(msg) ? prev : [...prev, msg];
    });
  };

  const handleSwitchesChange = (next: SwitchDef[]) => {
    setSwitches(next);
    setSessionLogs((prev) => {
      const msg = `Updated universal kill-switches (${next.filter((s) => s.on).length} active switches)`;
      return prev.includes(msg) ? prev : [...prev, msg];
    });
  };

  useEffect(() => {
    getJSON<{ cohorts: Cohort[]; switches: SwitchDef[]; audit: AuditRow[]; version: number; total_users?: number }>("/api/state")
      .then((data) => {
        setCohorts(data.cohorts || presetSketch());
        setSwitches(data.switches || []);
        setAudit(data.audit || []);
        setVersion(data.version || 1);
        if (data.total_users) {
          setTotalUsers(data.total_users);
        }
        setLoading(false);
      })
      .catch(() => {
        setCohorts(presetSketch());
        setLoading(false);
        setErr(true);
      });
  }, []);

  const handleStateUpdated = (newVersion: number, newAudit: unknown[]) => {
    setVersion(newVersion);
    setSessionLogs([]);
    if (Array.isArray(newAudit)) {
      setAudit(newAudit as AuditRow[]);
    }
  };

  const blockingCount = cohorts.length
    ? runGuardrail(cohorts, switches).filter((f) => f.kind === "crit").length
    : 0;

  return (
    <main>
      {/* HERO SECTION */}
      <div className="intro">
        <div className="wrap">
          <div className="intro-head">
            <div className="eyebrow">Traffic routing · self-serve · versioned</div>
            <h1>
              Route every applicant<br />down the <em>cascade</em>.
            </h1>
            <p>
              Break traffic into cohorts by user characteristics, stack routing levels, and compose partner · lender · product · offer · propensity constituents — guardrailed at every gate.
            </p>
            <div className="tiles" style={{ marginTop: 20, maxWidth: 440 }}>
              <div className="tile">
                <div className="v tnum">{loading ? "—" : cohorts.length}</div>
                <div className="l">cohorts</div>
              </div>
              <div className="tile">
                <div className="v tnum good">{loading ? "—" : `v${version}`}</div>
                <div className="l">config version</div>
              </div>
              <div className="tile">
                {err ? (
                  <>
                    <div className="v tnum" style={{ color: "var(--warn)" }}>?</div>
                    <div className="l">offline mode</div>
                  </>
                ) : loading ? (
                  <>
                    <div className="v tnum">—</div>
                    <div className="l">checking…</div>
                  </>
                ) : blockingCount === 0 ? (
                  <>
                    <div className="v tnum good">✓</div>
                    <div className="l">valid · 0 blocking</div>
                  </>
                ) : (
                  <>
                    <div className="v tnum" style={{ color: "var(--crit)" }}>{blockingCount}</div>
                    <div className="l">blocking issues</div>
                  </>
                )}
              </div>
            </div>
          </div>
          <ol className="flowrules">
            <li data-stage="gate">
              <b>Eligibility decides the offers.</b>
              <span>A user only ever sees offers they qualify for — fixed by gating, not by you.</span>
            </li>
            <li data-stage="order">
              <b>The cascade decides the order.</b>
              <span>Each user gets the highest-ranked constituent they&apos;re eligible for; the rest are skipped.</span>
            </li>
            <li data-stage="spill">
              <b>Leftover means eligible for nothing.</b>
              <span>Anyone who passes every level unserved lands on the no-offer page.</span>
            </li>
          </ol>
        </div>
      </div>

      {/* 01 · COHORT BREAKDOWN */}
      <section className="sec" id="breakdown">
        <div className="wrap">
          <div className="sec-h">
            <span className="n">01</span>
            <h2>Cohort breakdown</h2>
            <span className="hint">define who each cohort is — the only place a cohort is edited</span>
          </div>
          <p className="sec-desc">
            Every user falls into exactly one cohort, decided by their characteristics. The pie shows how the base splits; tick each cohort&apos;s characteristics below to define it. The set must be MECE.
          </p>
          <CohortBreakdown
            cohorts={cohorts}
            switches={switches}
            onChangeCohorts={handleCohortsChange}
            onStateUpdated={handleStateUpdated}
            showToast={showToast}
          />
        </div>
      </section>

      {/* UNIVERSAL SWITCHES */}
      <section className="sec" id="switches">
        <div className="wrap">
          <div className="sec-h">
            <span className="n">◨</span>
            <h2>Universal switches</h2>
            <span className="hint">kill-switch across all cohorts &amp; levels</span>
          </div>
          <p className="sec-desc">
            Turn off a partner — or a specific <b>partner · lender · product · propensity</b> combination — everywhere at once, without editing any cascade. Partner is required; leave the rest as “any”. Anything switched off is skipped in every cohort &amp; level.
          </p>
          <UniversalSwitches
            switches={switches}
            onChangeSwitches={handleSwitchesChange}
            showToast={showToast}
          />
        </div>
      </section>

      {/* 02 · CASCADE EDITOR */}
      <section className="sec" id="editor">
        <div className="wrap">
          <div className="sec-h">
            <span className="n">02</span>
            <h2>Cascade editor</h2>
            <span className="hint">each cohort is a full-width section · edit freely</span>
          </div>
          <CascadeEditor
            cohorts={cohorts}
            switches={switches}
            totalUsers={totalUsers}
            onChangeTotalUsers={setTotalUsers}
            onChangeCohorts={handleCohortsChange}
            onStateUpdated={handleStateUpdated}
            showToast={showToast}
          />
        </div>
      </section>

      {/* 03 · COMPARISON */}
      <section className="sec" id="comparison">
        <div className="wrap">
          <div className="sec-h">
            <span className="n">03</span>
            <h2>Comparison</h2>
            <span className="hint">pick cohorts to compare side by side</span>
          </div>
          <p className="sec-desc">
            Select two or more cohorts to compare their size, structure, and outcomes. This is separate from editing — it&apos;s read-only.
          </p>
          <CohortComparison cohorts={cohorts} switches={switches} totalUsers={totalUsers} />
        </div>
      </section>

      {/* 04 · AUDIT */}
      <section className="sec" id="audit">
        <div className="wrap">
          <div className="sec-h">
            <span className="n">04</span>
            <h2>Audit &amp; impact</h2>
            <span className="hint">approval rate is measured after go-live</span>
          </div>
          <p className="sec-desc">
            Approval rate can&apos;t be known in advance — it&apos;s measured after a config runs live for its window (default 14 days). Every implemented config is versioned here; its approval delta is filled in once the window closes.
          </p>
          <AuditLog audit={audit} sessionLogs={sessionLogs} />
        </div>
      </section>

      {/* TOAST POPUP */}
      <div className={`toast ${toastMsg ? "show" : ""} ${toastCrit ? "crit" : ""}`}>
        {toastMsg}
      </div>
    </main>
  );
}
