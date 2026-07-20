import "server-only";

// Server-side client for the real loan-scout API. The X-Api-Key stays here —
// it is never sent to the browser. BFF route handlers call this.
const BASE = process.env.LOAN_SCOUT_BASE_URL; // e.g. http://localhost:8000/loan-scout/api/v1
const KEY = process.env.LOAN_SCOUT_API_KEY;

export function loanScoutConfigured(): boolean {
  return Boolean(BASE && KEY);
}

export async function loanScout<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  if (!BASE || !KEY) throw new Error("loan-scout not configured (LOAN_SCOUT_BASE_URL / LOAN_SCOUT_API_KEY)");
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { "X-Api-Key": KEY, "Content-Type": "application/json", ...(init.headers || {}) },
    cache: "no-store",
  });
  if (!res.ok) throw new Error(`loan-scout ${path} -> ${res.status}`);
  return res.json() as Promise<T>;
}
