// Browser -> BFF client. The browser only ever talks to our own /api/* routes,
// never to loan-scout directly (the API key lives server-side in the BFF).
export async function getJSON<T>(path: string): Promise<T> {
  const res = await fetch(path, { cache: "no-store" });
  if (!res.ok) throw new Error(`${path} -> ${res.status}`);
  return res.json() as Promise<T>;
}

export async function postJSON<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const errData = await res.json().catch(() => ({}));
    const err = new Error(errData.error || `${path} -> ${res.status}`);
    (err as unknown as { data: unknown }).data = errData;
    throw err;
  }
  return res.json() as Promise<T>;
}
