import type { Metadata } from "next";
import Link from "next/link";
import { QueueFilters } from "@/components/queue-filters";
import { DecisionText, StatusText } from "@/components/status";
import { Upload } from "@/components/upload";
import { api } from "@/lib/api";
import { date, isPositive, money } from "@/lib/format";
import { ERROR_TYPE, STATUS } from "@/lib/labels";
import type { InvoiceRow, InvoiceStatus } from "@/lib/types";

export const metadata: Metadata = { title: "Invoices" };

const PAGE_SIZE = 50;

export default async function Queue({ searchParams }: PageProps<"/">) {
  const params = await searchParams;
  const param = (name: string) => (typeof params[name] === "string" ? params[name] : "");
  const values = {
    status: param("status"),
    decision: param("decision"),
    supplier: param("supplier"),
    error_type: param("error_type"),
    q: param("q"),
  };
  const offset = Math.max(0, Number.parseInt(param("offset"), 10) || 0);

  const filters = new URLSearchParams(Object.entries(values).filter(([, value]) => value));
  const query = new URLSearchParams(filters);
  query.set("limit", String(PAGE_SIZE));
  query.set("offset", String(offset));
  const list = await api.invoices(query);

  const href = (changes: Record<string, string>) => {
    const next = new URLSearchParams(filters);
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    return next.size ? `/?${next}` : "/";
  };
  const allCount = Object.values(list.counts).reduce((sum, n) => sum + n, 0);
  const tabs: [string, string, number][] = [
    ["", "All", allCount],
    ...(Object.keys(STATUS) as InvoiceStatus[]).map(
      (s): [string, string, number] => [s, STATUS[s], list.counts[s] ?? 0],
    ),
  ];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <h1>Invoices</h1>
        <Upload />
      </div>

      <nav aria-label="Status" className="flex flex-wrap border-b border-ink">
        {tabs.map(([status, label, count]) => (
          <Link
            key={status}
            href={href({ status })}
            aria-current={values.status === status ? "page" : undefined}
            className="-mb-px border border-transparent px-3 py-1.5 text-sm no-underline aria-[current]:border-ink aria-[current]:border-b-sheet aria-[current]:bg-sheet aria-[current]:font-semibold"
          >
            {label} <span className="num text-soft">{count}</span>
          </Link>
        ))}
      </nav>

      <QueueFilters key={filters.toString()} suppliers={list.suppliers} values={values} />

      {list.items.length === 0 ? (
        <p className="border-y border-rule bg-sheet px-4 py-8">
          {filters.size || offset ? (
            <>
              No invoices match these filters. <Link href="/">Show all invoices</Link>
            </>
          ) : (
            "There are no invoices yet. Upload a PDF to check one."
          )}
        </p>
      ) : (
        <InvoiceTable items={list.items} />
      )}

      {list.total > 0 && (
        <nav aria-label="Pages" className="flex flex-wrap items-center gap-3 text-sm">
          <span className="num">
            {list.items.length
              ? `${offset + 1} to ${offset + list.items.length} of ${list.total}`
              : `${list.total} invoices`}
          </span>
          {offset > 0 && (
            <Link className="button" href={href({ offset: String(Math.max(0, offset - PAGE_SIZE)) })}>
              Previous
            </Link>
          )}
          {offset + PAGE_SIZE < list.total && (
            <Link className="button" href={href({ offset: String(offset + PAGE_SIZE) })}>
              Next
            </Link>
          )}
        </nav>
      )}
    </div>
  );
}

function InvoiceTable({ items }: { items: InvoiceRow[] }) {
  return (
    <table className="ledger stack queue">
      <thead>
        <tr>
          <th>Invoice no.</th>
          <th>Supplier</th>
          <th>Date</th>
          <th className="num">Total</th>
          <th>Recommendation</th>
          <th className="num">Overbilled</th>
          <th>Error types</th>
          <th>Status</th>
        </tr>
      </thead>
      <tbody>
        {items.map((row) => {
          const over = row.overbilled !== null && isPositive(row.overbilled);
          return (
            <tr key={row.id}>
              <th data-col="invoice" data-label="Invoice">
                <span>
                  <Link href={`/invoices/${encodeURIComponent(row.id)}`}>
                    {row.invoice_number ?? <span className="id">{row.id}</span>}
                  </Link>
                  {row.origin === "broken" && <span className="block text-soft">Test copy</span>}
                  {row.origin === "upload" && <span className="block text-soft">Uploaded</span>}
                </span>
              </th>
              <td data-col="supplier" data-label="Supplier">{row.supplier?.name ?? "Not read yet"}</td>
              <td data-col="date" data-label="Date" data-empty={!row.invoice_date || undefined} className="whitespace-nowrap">
                {row.invoice_date && date(row.invoice_date)}
              </td>
              <td data-col="total" data-label="Total" data-empty={!row.total || undefined} className="num">
                {row.total && `${row.currency} ${money(row.total)}`}
              </td>
              <td data-col="decision" data-label="Recommendation" data-empty={!row.decision || undefined}>
                {row.decision && (
                  <>
                    <span className="text-soft md:hidden">Recommended: </span>
                    <DecisionText decision={row.decision} />
                  </>
                )}
              </td>
              <td
                data-col="over" data-label="Overbilled"
                data-empty={row.overbilled === null || undefined}
                className={`num ${over ? "font-semibold text-red" : "text-soft"}`}
              >
                {row.overbilled !== null && money(row.overbilled)}
              </td>
              <td data-col="errors" data-label="Errors" data-empty={!row.error_types.length || undefined}>
                {row.error_types.map((type) => ERROR_TYPE[type]).join(", ")}
              </td>
              <td data-col="status" data-label="Status">
                <StatusText status={row.status} />
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
