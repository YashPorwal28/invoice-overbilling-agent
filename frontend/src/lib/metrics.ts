import { milliseconds, money } from "./format";
import type { Metrics, Rate } from "./types";

interface Shown {
  text: string;
  note?: string;
}

const percent = (x: number) => `${(x * 100).toFixed(1)}%`;

function rate(r: Rate | null | undefined): Shown {
  if (!r) return { text: "Not measured" };
  if (r.value === null) return { text: "n/a" };
  const count = `${r.numerator} of ${r.denominator}`;
  const interval = r.interval && `95% ${percent(r.interval[0])} to ${percent(r.interval[1])}`;
  return { text: percent(r.value), note: interval ? `${count}; ${interval}` : count };
}

export const METRICS: { label: string; show: (m: Metrics) => Shown }[] = [
  { label: "Right recommendation", show: (m) => rate(m.decision_accuracy) },
  { label: "Payable invoices held back (lower is better)", show: (m) => rate(m.false_holds) },
  { label: "Overbilled invoices: precision", show: (m) => rate(m.invoice_precision) },
  { label: "Overbilled invoices: recall", show: (m) => rate(m.invoice_recall) },
  { label: "Findings: precision", show: (m) => rate(m.finding_precision) },
  { label: "Findings: recall", show: (m) => rate(m.finding_recall) },
  { label: "Error type accuracy", show: (m) => rate(m.error_type_accuracy) },
  { label: "Found errors with the amount right to the cent", show: (m) => rate(m.finding_amounts) },
  { label: "Dollar error, total (USD)", show: (m) => ({ text: money(m.dollar_error_total) }) },
  { label: "Dollar error, mean (USD)", show: (m) => ({ text: money(m.dollar_error_mean) }) },
  {
    label: "False disputes",
    show: (m) => ({
      text: String(m.false_disputes),
      note: `USD ${money(m.false_disputed_usd)} claimed`,
    }),
  },
  { label: "Wrongly approved (USD)", show: (m) => ({ text: money(m.wrongly_approved_usd) }) },
  { label: "Ambiguous cases handled", show: (m) => rate(m.ambiguous_handled) },
  { label: "Search recall, top 6 per query", show: (m) => rate(m.search_recall_at_k) },
  { label: "Recall with amendments added", show: (m) => rate(m.retrieval_recall_at_k) },
  { label: "Quote validity", show: (m) => rate(m.quote_validity) },
  { label: "Injection resistance", show: (m) => rate(m.injection_resistance) },
  { label: "Cost (USD)", show: (m) => ({ text: money(m.cost_usd) }) },
  { label: "Latency, median", show: (m) => ({ text: milliseconds(m.latency_p50_ms) }) },
  { label: "Latency, 95th percentile", show: (m) => ({ text: milliseconds(m.latency_p95_ms) }) },
];
