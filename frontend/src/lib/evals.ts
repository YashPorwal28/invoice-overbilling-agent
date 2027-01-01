import type { EvalSummary, Variant } from "./types";

// The rules-only baseline calls no model, so the provider setting says nothing about it.
export const isScripted = (report: { variant: Variant; provider: string }) =>
  report.variant !== "baseline" && report.provider === "scripted";

/**
 * One report for each variant and split, scripted runs kept apart: a complete one before a
 * stopped one, then the one over the most invoices, then the newest.
 */
export function latestReports(reports: EvalSummary[]): EvalSummary[] {
  const best = new Map<string, EvalSummary>();
  const ranked = reports.toSorted(
    (a, b) =>
      Number(b.complete) - Number(a.complete) || b.n - a.n || b.date.localeCompare(a.date),
  );
  for (const report of ranked) {
    const key = `${report.variant}/${report.split}/${isScripted(report)}`;
    if (!best.has(key)) best.set(key, report);
  }
  return [...best.values()];
}

export const evalCommand = (variant: Variant, split: string) =>
  `uv run overbilling eval --variant ${variant} --split ${split}` +
  (variant === "baseline" ? "" : " --max-cost-usd 8");
