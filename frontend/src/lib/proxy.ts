/** A browser POST must come from a page served by this host. */
export function sameOrigin(origin: string | null, host: string | null): boolean {
  if (!origin || !host || !URL.canParse(origin)) return false;
  return new URL(origin).host === host.toLowerCase();
}

/** The API path for the segments after /api/, or null if they would leave /api/. */
export function apiPath(segments: string[]): string | null {
  const unsafe = segments.some((s) => s === "" || s === "." || s === ".." || /[/\\]/.test(s));
  return unsafe ? null : `/api/${segments.map(encodeURIComponent).join("/")}`;
}

/**
 * The names this site is served under. Comparing Origin with Host alone would accept a DNS
 * rebinding page, which sends its own name in both.
 */
export function allowedHost(host: string | null, list = "localhost:3101,127.0.0.1:3101"): boolean {
  const names = list.split(",").map((name) => name.trim().toLowerCase());
  return host !== null && names.includes(host.toLowerCase());
}

/** The API's own limit for an upload: a 5 MB file and its multipart envelope. */
export const MAX_BODY = 5 * 1024 * 1024 + 64 * 1024;

/** The request body, or null as soon as it is declared or found to be over the limit. */
export async function readLimited(request: Request, limit = MAX_BODY) {
  if (Number(request.headers.get("content-length")) > limit) return null;
  const chunks: Uint8Array[] = [];
  let size = 0;
  const reader = request.body?.getReader();
  while (reader) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > limit) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.length;
  }
  return body;
}
