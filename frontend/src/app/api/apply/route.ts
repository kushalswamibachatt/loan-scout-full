import { NextResponse } from "next/server";
import { applyState } from "@/lib/store";
import { runGuardrail, type Cohort } from "@/lib/prd";
import { loanScout, loanScoutConfigured } from "@/lib/loanscout";

export async function POST(req: Request) {
  const body = (await req.json()) as { grain: "cascades" | "cohorts"; cohorts: Cohort[]; change?: string };
  if (!body || !Array.isArray(body.cohorts) || !["cascades", "cohorts"].includes(body.grain)) {
    return NextResponse.json({ error: "grain and cohorts[] required" }, { status: 400 });
  }

  const findings = runGuardrail(body.cohorts, []);
  const blockers =
    body.grain === "cascades"
      ? findings.filter((f) => f.kind === "crit")
      : findings.filter((f) => f.kind === "crit" && f.title === "Segment overlap");

  if (blockers.length) {
    return NextResponse.json({ error: "validation failed", findings: blockers }, { status: 409 });
  }

  const change =
    body.grain === "cohorts"
      ? "Cohort definitions updated (all cohorts)"
      : "Cascade config: " + (body.change || "edit");

  if (loanScoutConfigured()) {
    try {
      await loanScout("/admin/config/apply", {
        method: "POST",
        body: JSON.stringify({ grain: body.grain, cohorts: body.cohorts, change }),
      });
      const [auditData, configData] = await Promise.allSettled([
        loanScout<unknown[]>("/admin/audit"),
        loanScout<{ version: number }>("/admin/config"),
      ]);
      const audit = auditData.status === "fulfilled" ? auditData.value : undefined;
      const version = configData.status === "fulfilled" ? configData.value.version : undefined;
      const s = applyState(body.cohorts, change);
      return NextResponse.json({
        version: version || s.version,
        audit: audit || s.audit,
      });
    } catch (e) {
      console.error("Failed to apply config to backend", e);
    }
  }

  const s = applyState(body.cohorts, change);
  return NextResponse.json({ version: s.version, audit: s.audit });
}
