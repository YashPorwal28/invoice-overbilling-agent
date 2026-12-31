import type { Metadata } from "next";
import Link from "next/link";
import { date, money } from "@/lib/format";
import { api } from "@/lib/api";
import { DECISION, ERROR_TYPE, SPLIT, VARIANT } from "@/lib/labels";
import { METRICS } from "@/lib/metrics";
import type { EvalCase, EvalReport, EvalSummary, Variant } from "@/lib/types";

export const metadata: Metadata = { title: "Evaluation results" };

const COMMAND: Record<Variant, string> = {
  baseline: "uv run overbilling eval --variant baseline",
  single_prompt: "uv run overbilling eval --variant single_prompt --max-cost-usd 5",
  agent: "uv run overbilling eval --variant agent --max-cost-usd 5",
};

// The rules-only baseline calls no model, so the provider setting says nothing about it.
const isPipelineCheck = (report: EvalSummary) =>
  report.variant !== "baseline" && report.provider === "scripted";

export default async function Evals({ searchParams }: PageProps<"/evals">) {
  const { report: reportId } = await searchParams;
  const summaries = (await api.evals()).toSorted((a, b) => b.date.localeCompare(a.date));
  // The newest report for each variant and split, with scripted runs kept apart.
  const latest = new Map<string, EvalSummary>();
  for (const summary of summaries) {
    const key = `${summary.variant}/${summary.split}/${isPipelineCheck(summary)}`;
    if (!latest.has(key)) latest.set(key, summary);
  }
  const reports = await Promise.all([...latest.values()].map((s) => api.evalReport(s.id)));
  const models = reports.filter((r) => !isScripted(r));
  const checks = reports.filter(isScripted);
  const chosen =
    typeof reportId === "string" && summaries.some((s) => s.id === reportId)
      ? await api.evalReport(reportId)
      : null;

  return (
    <div className="space-y-10">
      <div>
        <h1>Evaluation results</h1>
        <p className="max-w-prose">
          Each variant is scored against the planted errors in the synthetic dataset. The held-out
          split uses contract wordings and layouts that the development split does not.
        </p>
      </div>

      {(["dev", "heldout"] as const).map((split) => (
        <section key={split}>
          <h2>{SPLIT[split]}</h2>
          <Comparison
            split={split}
            variants={["baseline", "single_prompt", "agent"]}
            reports={models}
          />
        </section>
      ))}

      {checks.length > 0 && (
        <section className="border-2 border-dashed border-ink p-4">
          <h2>Pipeline checks with the scripted provider</h2>
          <p className="mb-4 max-w-prose">
            These runs replace the language model with canned rules. They show that the pipeline
            works end to end. They are not a measure of model quality.
          </p>
          {(["dev", "heldout"] as const)
            .filter((split) => checks.some((r) => r.dataset.split === split))
            .map((split) => (
              <div key={split} className="mb-6 last:mb-0">
                <h3 className="mb-2">{SPLIT[split]}</h3>
                <Comparison split={split} variants={["single_prompt", "agent"]} reports={checks} />
              </div>
            ))}
        </section>
      )}

      {chosen && <Cases report={chosen} />}
    </div>
  );
}

function isScripted(report: EvalReport) {
  return report.variant !== "baseline" && report.provider === "scripted";
}

function Comparison({
  split,
  variants,
  reports,
}: {
  split: "dev" | "heldout";
  variants: Variant[];
  reports: EvalReport[];
}) {
  const columns = variants.map((variant) => ({
    variant,
    report: reports.find((r) => r.variant === variant && r.dataset.split === split),
  }));
  return (
    <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={`Metrics, ${SPLIT[split]}`}>
      <table className="ledger min-w-[40rem] table-fixed">
        <thead>
          <tr>
            <th className="w-36 sm:w-64">Metric</th>
            {columns.map(({ variant }) => (
              <th key={variant}>{VARIANT[variant]}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            <th>Report</th>
            {columns.map(({ variant, report }) => (
              <td key={variant}>
                {report ? (
                  <>
                    <span className="num">n = {report.dataset.n}</span>, dataset{" "}
                    {report.dataset.version}
                    <span className="block">
                      Provider {variant === "baseline" ? "none (rules only)" : report.provider}
                    </span>
                    <span className="block">
                      Commit <span className="id">{report.commit.slice(0, 10)}</span>
                      {report.dirty && " with uncommitted changes"}
                    </span>
                    <span className="block">{date(report.created_at)}</span>
                    {!report.complete && (
                      <span className="block font-semibold">
                        Incomplete: {report.stop_reason ?? "stopped early"}
                      </span>
                    )}
                    <Link href={`/evals?report=${encodeURIComponent(report.id)}#cases`}>
                      Show cases
                    </Link>
                  </>
                ) : (
                  <>
                    <span className="font-semibold">Not run yet</span>
                    <code className="id mt-1 block">
                      {COMMAND[variant]} --split {split}
                    </code>
                  </>
                )}
              </td>
            ))}
          </tr>
          {METRICS.map(({ label, show }) => (
            <tr key={label}>
              <th>{label}</th>
              {columns.map(({ variant, report }) => {
                const value = report ? show(report.metrics) : null;
                return (
                  <td key={variant} className="num text-right!">
                    {value?.text}
                    {value?.note && <span className="block whitespace-normal text-soft">{value.note}</span>}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const errorList = (errors: EvalCase["found_errors"]) =>
  errors.map((e) => ERROR_TYPE[typeof e === "string" ? e : e.error_type]).join(", ") || "None";

function Cases({ report }: { report: EvalReport }) {
  return (
    <section id="cases">
      <h2>
        Cases: {VARIANT[report.variant]}, {SPLIT[report.dataset.split as keyof typeof SPLIT].toLowerCase()}
      </h2>
      <p className="mb-2 text-sm">
        Report <span className="id">{report.id}</span>
        {isScripted(report) && ". Scripted provider: a pipeline check, not model quality."}
      </p>
      <table className="ledger stack">
        <thead>
          <tr>
            <th>Invoice</th>
            <th>Scenario</th>
            <th>Expected</th>
            <th>Decided</th>
            <th>Expected errors</th>
            <th>Found errors</th>
            <th className="num">Expected overbilled</th>
            <th className="num">Found overbilled</th>
          </tr>
        </thead>
        <tbody>
          {report.cases.map((c) => (
            <tr key={c.invoice_id}>
              <th data-label="Invoice">
                <Link className="id" href={`/invoices/${encodeURIComponent(c.invoice_id)}`}>
                  {c.invoice_id}
                </Link>
              </th>
              <td data-label="Scenario">{c.scenario.replaceAll("_", " ")}</td>
              <td data-label="Expected">{DECISION[c.expected_decision]}</td>
              <td data-label="Decided">
                {c.decision ? DECISION[c.decision] : "No result"}
                {c.decision !== c.expected_decision && <strong className="ml-1">(wrong)</strong>}
              </td>
              <td data-label="Expected errors">{errorList(c.expected_errors)}</td>
              <td data-label="Found errors">{errorList(c.found_errors)}</td>
              <td data-label="Expected overbilled" className="num">
                {money(c.expected_overbilled)}
              </td>
              <td data-label="Found overbilled" className="num">
                {c.overbilled === null ? "No result" : money(c.overbilled)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
