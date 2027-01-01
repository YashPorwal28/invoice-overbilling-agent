import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { api, ApiError } from "@/lib/api";
import { isInvoiceId } from "@/lib/filters";
import { milliseconds, money } from "@/lib/format";

export const metadata: Metadata = { title: "Trace" };

export default async function TracePage({ params }: PageProps<"/invoices/[id]/trace">) {
  const { id } = await params;
  if (!isInvoiceId(id)) notFound();
  const { invoice, run } = await api.invoice(id).catch((error: unknown) => {
    if (error instanceof ApiError && error.status === 404) notFound();
    throw error;
  });
  const steps = run ? await api.trace(run.id) : [];
  const slowest = Math.max(1, ...steps.map((step) => step.latency_ms));
  const count = (field: "input_tokens" | "output_tokens") =>
    steps.reduce((sum, step) => sum + step[field], 0).toLocaleString("en-US");
  return (
    <div className="space-y-5">
      <div>
        <p className="text-sm">
          <Link href={`/invoices/${encodeURIComponent(invoice.id)}`}>Back to the review</Link>
        </p>
        <h1>Steps of the check on invoice {invoice.invoice_number ?? invoice.id}</h1>
        {run && (
          <p className="text-soft">
            Run <span className="id">{run.id}</span>, provider {run.provider}. The time of a step
            includes the model calls listed above it.
          </p>
        )}
      </div>

      {!run || steps.length === 0 ? (
        <p>No steps have been recorded yet.</p>
      ) : (
        <table className="ledger stack trace">
          <thead>
            <tr>
              <th className="num">#</th>
              <th>Step</th>
              <th>Model</th>
              <th className="num">Tokens in</th>
              <th className="num">Tokens out</th>
              <th className="num">Cost, USD</th>
              <th className="num">Time</th>
              <th className="w-1/5">Share of slowest step</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {steps.map((step) => (
              <tr key={step.seq}>
                <td data-label="Step no." className="num">
                  {step.seq}
                </td>
                <th data-label="Step">
                  <details>
                    <summary className={step.model ? "pl-4 font-normal" : ""}>
                      {step.node}
                      {step.model && " call"}
                    </summary>
                    <pre className="id mt-1 max-w-md whitespace-pre-wrap text-left font-normal">
                      {JSON.stringify(
                        { prompt_version: step.prompt_version, ...step.detail },
                        null,
                        2,
                      )}
                    </pre>
                  </details>
                </th>
                <td data-label="Model" data-empty={!step.model || undefined} className="id">
                  {step.model}
                </td>
                <td data-label="Tokens in" data-empty={!step.model || undefined} className="num">
                  {step.model && step.input_tokens.toLocaleString("en-US")}
                </td>
                <td data-label="Tokens out" data-empty={!step.model || undefined} className="num">
                  {step.model && step.output_tokens.toLocaleString("en-US")}
                </td>
                <td data-label="Cost, USD" data-empty={!step.model || undefined} className="num">
                  {step.model && money(step.cost_usd)}
                </td>
                <td data-label="Time" className="num">
                  {milliseconds(step.latency_ms)}
                </td>
                <td aria-hidden="true" className="max-md:hidden!">
                  <span
                    className="mt-1 block h-2.5 min-w-px bg-ink"
                    style={{ width: `${(step.latency_ms / slowest) * 100}%` }}
                  />
                </td>
                <td data-label="Status" className={step.status === "error" ? "font-semibold" : ""}>
                  {step.status === "ok" ? "OK" : step.status}
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <td className="max-md:hidden!" />
              <th>Total</th>
              <td className="max-md:hidden!" />
              <td data-label="Tokens in" className="num">
                {count("input_tokens")}
              </td>
              <td data-label="Tokens out" className="num">
                {count("output_tokens")}
              </td>
              <td data-label="Cost, USD" className="num">
                {money(run.cost_usd)}
              </td>
              <td data-label="Time" className="num">
                {milliseconds(run.latency_ms)}
              </td>
              <td className="max-md:hidden!" />
              <td className="max-md:hidden!" />
            </tr>
          </tfoot>
        </table>
      )}
    </div>
  );
}
