import { NextResponse } from "next/server";
import { getState } from "@/lib/store";
import { loanScout, loanScoutConfigured } from "@/lib/loanscout";
import { ROSTER, type Cohort } from "@/lib/prd";

const PARTNER_MAP: Record<string, string> = {};
Object.keys(ROSTER).forEach((p) => {
  PARTNER_MAP[p.toUpperCase()] = p;
});

function normalizeCasing(cohorts: Cohort[]): Cohort[] {
  return cohorts.map((c) => ({
    ...c,
    cascades: (c.cascades || []).map((k) => ({
      ...k,
      levels: (k.levels || []).map((l) => ({
        ...l,
        consts: (l.consts || []).map((cc) => ({
          ...cc,
          partner: PARTNER_MAP[cc.partner.toUpperCase()] || cc.partner,
        })),
      })),
    })),
  }));
}

export async function GET() {
  if (loanScoutConfigured()) {
    try {
      const [configData, switchesData, auditData] = await Promise.allSettled([
        loanScout<{ cohorts: Cohort[]; version: number; total_users?: number }>("/admin/config"),
        loanScout<unknown>("/admin/switches"),
        loanScout<unknown>("/admin/audit"),
      ]);

      const localState = getState();
      const rawCohorts =
        configData.status === "fulfilled" && configData.value && configData.value.cohorts
          ? configData.value.cohorts
          : localState.cohorts;

      const normalizedCohorts = normalizeCasing(rawCohorts);
      const version =
        configData.status === "fulfilled" && configData.value && configData.value.version
          ? configData.value.version
          : localState.version;

      const totalUsers =
        configData.status === "fulfilled" && configData.value && configData.value.total_users
          ? configData.value.total_users
          : 10000;

      return NextResponse.json({
        cohorts: normalizedCohorts,
        switches:
          switchesData.status === "fulfilled" && switchesData.value
            ? switchesData.value
            : localState.switches,
        audit:
          auditData.status === "fulfilled" && auditData.value
            ? auditData.value
            : localState.audit,
        version,
        total_users: totalUsers,
        sample: false,
      });
    } catch {
      // Fallback to local store on error
    }
  }

  const s = getState();
  return NextResponse.json({ ...s, sample: true });
}
