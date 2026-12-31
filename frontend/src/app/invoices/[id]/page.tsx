import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { AuditHistory } from "@/components/audit-history";
import { BreakInvoice } from "@/components/break-invoice";
import { PlantedStrip } from "@/components/planted-strip";
import { ReviewWorkspace } from "@/components/review-workspace";
import { StatusText } from "@/components/status";
import { api, ApiError } from "@/lib/api";
import { date } from "@/lib/format";

export const metadata: Metadata = { title: "Review" };

export default async function InvoicePage({ params }: PageProps<"/invoices/[id]">) {
  const { id } = await params;
  const detail = await api.invoice(decodeURIComponent(id)).catch((error: unknown) => {
    if (error instanceof ApiError && error.status === 404) notFound();
    throw error;
  });
  const { invoice, run, planted } = detail;
  const [audit, breakable] = await Promise.all([
    api.audit(invoice.id),
    invoice.origin === "broken" ? { error_types: [] } : api.breakable(invoice.id),
  ]);

  return (
    <div className="space-y-6">
      <div>
        <p className="text-sm">
          <Link href="/">All invoices</Link>
        </p>
        <div className="mt-1 flex flex-wrap items-baseline gap-x-5 gap-y-1">
          <h1>Invoice {invoice.invoice_number ?? <span className="id">{invoice.id}</span>}</h1>
          <StatusText status={invoice.status} />
        </div>
        <p className="text-soft">
          {[
            invoice.supplier?.name,
            invoice.invoice_date && date(invoice.invoice_date),
            detail.extracted?.po_reference && `Order ${detail.extracted.po_reference}`,
          ]
            .filter(Boolean)
            .join(", ")}
        </p>
        {run && (
          <p className="text-sm">
            <Link href={`/invoices/${encodeURIComponent(invoice.id)}/trace`}>
              Steps, cost and timing of this check
            </Link>
          </p>
        )}
      </div>

      {planted && <PlantedStrip planted={planted} run={run} />}
      <ReviewWorkspace detail={detail} />
      <AuditHistory entries={audit} />
      {breakable.error_types.length > 0 && (
        <BreakInvoice invoiceId={invoice.id} errorTypes={breakable.error_types} />
      )}
    </div>
  );
}
