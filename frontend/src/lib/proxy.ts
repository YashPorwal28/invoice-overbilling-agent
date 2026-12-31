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
