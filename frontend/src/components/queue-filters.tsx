import Form from "next/form";
import Link from "next/link";
import { SEARCH_LENGTH } from "@/lib/filters";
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
    <Form action="/" className="grid grid-cols-2 items-end gap-3 sm:flex sm:flex-wrap">
      {values.status && <input type="hidden" name="status" value={values.status} />}
      <label className="col-span-2 flex flex-col gap-1 sm:w-64">
        Search
        <input
          type="search"
          name="q"
          maxLength={SEARCH_LENGTH}
          defaultValue={values.q}
          placeholder="Invoice no. or supplier"
        />
      </label>
      {selects.map(({ name, label, options }) => (
        <label key={name} className="flex min-w-0 flex-col gap-1 sm:w-48">
          {label}
          <select name={name} defaultValue={values[name]}>
            <option value="">All</option>
            {options.map(([value, text]) => (
              <option key={value} value={value}>
                {text}
              </option>
            ))}
          </select>
        </label>
      ))}
      <button className="button">Apply</button>
      {filtered && (
        <Link href="/" className="py-1.5">
          Clear filters
        </Link>
      )}
    </Form>
  );
}
