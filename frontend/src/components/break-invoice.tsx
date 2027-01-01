"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/lib/api";
import { ERROR_TYPE } from "@/lib/labels";
import type { ErrorType } from "@/lib/types";

export function BreakInvoice({
  invoiceId,
  errorTypes,
}: {
  invoiceId: string;
  errorTypes: ErrorType[];
}) {
  const router = useRouter();
  const [errorType, setErrorType] = useState(errorTypes[0]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function plant() {
    setPending(true);
    setError("");
    try {
      const copy = await api.breakInvoice(invoiceId, errorType);
      router.push(`/invoices/${encodeURIComponent(copy.invoice_id)}`);
    } catch (e) {
      setError((e as Error).message);
      setPending(false);
    }
  }

  return (
    <section id="break">
      <h2>Break this invoice</h2>
      <p className="max-w-prose text-sm">
        Plants one error on a test copy, checks the copy and opens it. This invoice is not changed.
      </p>
      <div className="mt-3 flex flex-wrap items-end gap-3">
        <label className="flex w-full flex-col gap-1 sm:w-64">
          Error to plant
          <select value={errorType} onChange={(e) => setErrorType(e.target.value as ErrorType)}>
            {errorTypes.map((type) => (
              <option key={type} value={type}>
                {ERROR_TYPE[type]}
              </option>
            ))}
          </select>
        </label>
        <button className="button" onClick={plant} disabled={pending}>
          {pending ? "Making the copy…" : "Plant error on a copy"}
        </button>
      </div>
      {error && (
        <p role="alert" className="mt-2 font-medium">
          The copy was not made. {error}
        </p>
      )}
    </section>
  );
}
