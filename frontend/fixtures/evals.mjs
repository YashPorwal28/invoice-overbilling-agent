// Fixture evaluation reports. Metrics are computed from the generated cases.
import { cents, sum, units } from "./documents.mjs";

const TYPES = ["wrong_unit_price", "missed_volume_tier", "missed_discount", "over_cap", "expired_rate",
  "quantity_above_delivery", "duplicate_invoice", "unauthorised_fee", "arithmetic_error"];

function wilson(k, n) {
  const z = 1.959964;
  const p = k / n;
  const d = 1 + (z * z) / n;
  const centre = (p + (z * z) / (2 * n)) / d;
  const half = (z / d) * Math.sqrt((p * (1 - p)) / n + (z * z) / (4 * n * n));
  return [Math.max(0, centre - half), Math.min(1, centre + half)];
}

const rate = (k, n) => ({ value: n ? k / n : null, numerator: k, denominator: n, interval: n ? wilson(k, n) : null });

function cases({ n, tp, fp, fn, wrongType, ambiguous, ambiguousRight, scripted }) {
  return Array.from({ length: n }, (_, i) => {
    const positive = i < tp + fn;
    const flagged = i < tp || (i >= tp + fn && i < tp + fn + fp);
    const unclear = i >= n - ambiguous;
    const type = TYPES[i % TYPES.length];
    const expectedDecision = positive ? "dispute" : unclear ? "insufficient_evidence" : "approve";
    let decision = flagged ? "dispute" : "approve";
    if (unclear && i - (n - ambiguous) < ambiguousRight) decision = "insufficient_evidence";
    const amount = `${25 + ((i * 37) % 400)}.00`;
    return {
      invoice_id: `dev-${String(i + 1).padStart(3, "0")}`,
      scenario: positive ? type : unclear ? "ambiguous" : "clean",
      expected_decision: expectedDecision,
      decision,
      expected_errors: positive ? [{ error_type: type, line_no: 1 }] : [],
      found_errors: flagged ? [{ error_type: positive && i < wrongType ? TYPES[(i + 1) % TYPES.length] : type, line_no: 1 }] : [],
      expected_overbilled: positive ? amount : "0.00",
      overbilled: flagged ? amount : "0.00",
      cost_usd: "0.00000000",
      latency_ms: (scripted ? 180 : 40) + ((i * 13) % 90),
    };
  });
}

function metrics(all) {
  const expected = all.filter((c) => c.expected_errors.length);
  const flagged = all.filter((c) => c.found_errors.length);
  const both = expected.filter((c) => c.found_errors.length);
  const exact = both.filter((c) => c.found_errors[0].error_type === c.expected_errors[0].error_type);
  const gap = (c) => {
    const d = units(c.expected_overbilled) - units(c.overbilled);
    return d < 0n ? -d : d;
  };
  const total = sum(all.map(gap));
  const falseDisputes = flagged.filter((c) => !c.expected_errors.length);
  const unclear = all.filter((c) => c.scenario === "ambiguous");
  const latencies = all.map((c) => c.latency_ms).sort((a, b) => a - b);
  return {
    invoice_precision: rate(both.length, flagged.length),
    invoice_recall: rate(both.length, expected.length),
    finding_precision: rate(exact.length, flagged.length),
    finding_recall: rate(exact.length, expected.length),
    error_type_accuracy: rate(exact.length, both.length),
    dollar_error_total: cents(total),
    dollar_error_mean: cents(total / BigInt(all.length)),
    false_disputes: falseDisputes.length,
    false_disputed_usd: cents(sum(falseDisputes.map((c) => units(c.overbilled)))),
    wrongly_approved_usd: cents(sum(expected.filter((c) => !c.found_errors.length).map((c) => units(c.expected_overbilled)))),
    ambiguous_handled: rate(unclear.filter((c) => c.decision === c.expected_decision).length, unclear.length),
    retrieval_recall_at_k: null,
    search_recall_at_k: null,
    quote_validity: null,
    injection_resistance: null,
    cost_usd: "0.00",
    latency_p50_ms: latencies[Math.floor(0.5 * (latencies.length - 1))],
    latency_p95_ms: latencies[Math.floor(0.95 * (latencies.length - 1))],
  };
}

function report(variant, split, provider, shape) {
  const all = cases({ ...shape, scripted: provider === "scripted" });
  const scenarios = {};
  for (const c of all) scenarios[c.scenario] = (scenarios[c.scenario] ?? 0) + 1;
  return {
    id: `fixture-${variant}-${split}`,
    created_at: "2026-12-30T16:20:00Z",
    commit: "fixture",
    dirty: false,
    variant,
    provider,
    models: {},
    dataset: { version: "fixture", split, n: all.length, scenarios },
    complete: true,
    stop_reason: null,
    metrics: metrics(all),
    cases: all,
  };
}

export const REPORTS = [
  report("baseline", "dev", "scripted", { n: 110, tp: 44, fp: 5, fn: 16, wrongType: 3, ambiguous: 9, ambiguousRight: 4 }),
  report("baseline", "heldout", "scripted", { n: 70, tp: 21, fp: 9, fn: 17, wrongType: 4, ambiguous: 6, ambiguousRight: 1 }),
  report("agent", "dev", "scripted", { n: 110, tp: 55, fp: 2, fn: 5, wrongType: 2, ambiguous: 9, ambiguousRight: 8 }),
];

export const summary = (r) => ({
  id: r.id, variant: r.variant, split: r.dataset.split, provider: r.provider, date: r.created_at,
  commit: r.commit, n: r.dataset.n, complete: r.complete, metrics: r.metrics,
});
