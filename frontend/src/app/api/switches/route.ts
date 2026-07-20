import { NextResponse } from "next/server";
import { setSwitches, getState } from "@/lib/store";
import { loanScout, loanScoutConfigured } from "@/lib/loanscout";
import type { SwitchDef } from "@/lib/prd";

export async function GET() {
  if (loanScoutConfigured()) {
    try {
      const data = await loanScout<SwitchDef[]>("/admin/switches");
      return NextResponse.json(data);
    } catch {
      // Fallback to local store if backend call fails
    }
  }
  const s = getState();
  return NextResponse.json(s.switches);
}

export async function POST(req: Request) {
  return handleUpdate(req);
}

export async function PUT(req: Request) {
  return handleUpdate(req);
}

async function handleUpdate(req: Request) {
  const body = (await req.json()) as { switches: SwitchDef[] };
  if (!body || !Array.isArray(body.switches)) {
    return NextResponse.json({ error: "switches[] required" }, { status: 400 });
  }
  for (const s of body.switches) {
    if (!s.partner) return NextResponse.json({ error: "partner is required on every switch" }, { status: 400 });
  }
  if (loanScoutConfigured()) {
    try {
      const result = await loanScout<{ ok: boolean; count: number }>("/admin/switches", {
        method: "POST",
        body: JSON.stringify({ switches: body.switches }),
      });
      setSwitches(body.switches);
      return NextResponse.json(result);
    } catch (e) {
      // If loan-scout backend isn't ready yet, update local state safely
    }
  }
  setSwitches(body.switches);
  return NextResponse.json({ ok: true, count: body.switches.length });
}
