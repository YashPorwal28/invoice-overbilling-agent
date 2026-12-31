"use client";

import Form from "next/form";
import Link from "next/link";
import { DECISION, ERROR_TYPE } from "@/lib/labels";
import type { Supplier } from "@/lib/types";

interface Props {
  suppliers: Supplier[];
  values: { status: string; decision: string; supplier: string; error_type: string; q: string };
}

export function QueueFilters({ suppliers, values }: Props) {
  const selects = [
    { name: "decision", label: "Recommendation", options: Object.entries(DECISION) },
    { name: "supplier", label: "Supplier", options: suppliers.map((s) => [s.id, s.name]) },
    { name: "error_type", label: "Error type", options: Object.entries(ERROR_TYPE) },
  ] as const;
  const filtered = Object.values(values).some(Boolean);

  return (
    <Form action="/" className="flex flex-wrap items-end gap-3">
      {values.status && <input type="hidden" name="status" value={values.status} />}
      <label className="flex w-full flex-col gap-1 sm:w-64">
        Search
        <input type="search" name="q" defaultValue={values.q} placeholder="Invoice no. or supplier" />
      </label>
      {selects.map(({ name, label, options }) => (
        <label key={name} className="flex w-full flex-col gap-1 sm:w-48">
          {label}
          <select
            name={name}
            defaultValue={values[name]}
            onChange={(event) => event.currentTarget.form?.requestSubmit()}
          >
            <option value="">All</option>
            {options.map(([value, text]) => (
              <option key={value} value={value}>
                {text}
              </option>
            ))}
          </select>
        </label>
      ))}
      <button className="button">Search</button>
      {filtered && (
        <Link href="/" className="py-1.5">
          Clear filters
        </Link>
      )}
    </Form>
  );
}
