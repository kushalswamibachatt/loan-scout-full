import { NextResponse } from "next/server";
import { loanScout, loanScoutConfigured } from "@/lib/loanscout";

// BFF: config validation report. This one is REAL — proxies loan-scout's
// GET /admin/config/report when configured, else returns a safe stub.
export async function GET() {
  if (loanScoutConfigured()) {
    try {
      const data = await loanScout("/admin/config/report");
      return NextResponse.json(data);
    } catch (e) {
      return NextResponse.json({ error: String(e), ok: false }, { status: 502 });
    }
  }
  return NextResponse.json({ ok: true, cohorts: 3, experiments: ["acq_split_v3"], issues: [], sample: true });
}
