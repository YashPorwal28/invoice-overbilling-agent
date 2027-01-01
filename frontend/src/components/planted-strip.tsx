import Link from "next/link";
import { money } from "@/lib/format";
import { ERROR_TYPE, onLine } from "@/lib/labels";
import type { Planted, Run } from "@/lib/types";

export function PlantedStrip({ planted, run }: { planted: Planted; run: Run | null }) {
  const findings = run?.assessment?.findings;
  const correctedOrder = run?.investigation?.proposed_po;
  return (
    <section className="border-2 border-dashed border-ink bg-sheet p-4">
      <p className="font-semibold">
        Test copy. An error was planted on a copy of{" "}
        <Link href={`/invoices/${encodeURIComponent(planted.source_invoice_id)}`}>
          this original invoice
        </Link>
        ; it is not a supplier document.
      </p>
      <dl className="mt-3 grid gap-4 sm:grid-cols-2">
        <div>
          <dt className="border-b border-ink text-sm font-semibold">Planted</dt>
          <dd className="num flex flex-wrap justify-between gap-x-4 py-1">
            <span>
              {ERROR_TYPE[planted.error_type]}, {onLine(planted.line_no).toLowerCase()}
            </span>
            <span>{money(planted.overbilled)}</span>
          </dd>
        </div>
        <div>
          <dt className="border-b border-ink text-sm font-semibold">Found by the check</dt>
          {!findings && (
            <dd className="py-1">
              {run?.status === "failed" ? "The check failed." : "The check has not finished."}
            </dd>
          )}
          {findings?.length === 0 && (
            <dd className="py-1">
              {run?.decision === "insufficient_evidence"
                ? "The check reached no conclusion."
                : "Nothing was found."}
            </dd>
          )}
          {findings?.map((finding, index) => (
            <dd key={index} className="num flex flex-wrap justify-between gap-x-4 py-1">
              <span>
                {ERROR_TYPE[finding.error_type]}, {onLine(finding.line_no).toLowerCase()}
              </span>
              <span>{money(finding.overbilled)}</span>
            </dd>
          ))}
        </div>
      </dl>
      {correctedOrder && (
        <p className="mt-2 text-sm">
          The order number on the copy was corrected to {correctedOrder} before the calculation.
        </p>
      )}
    </section>
  );
}
