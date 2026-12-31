import { date } from "@/lib/format";
import { findQuote } from "@/lib/quote";
import type { Clause } from "@/lib/types";

export function ClauseText({ clause, quote }: { clause: Clause; quote: string | null }) {
  const found = quote ? findQuote(clause.text, quote) : null;
  return (
    <figure className="mt-3 border border-rule bg-sheet p-3">
      <figcaption className="mb-2 text-sm">
        <span className="font-semibold">
          Clause {clause.section}, {clause.heading}
        </span>
        <span className="block text-soft">
          {clause.document_kind === "base" ? "Base contract" : `Amendment ${clause.amendment_no}`}{" "}
          <span className="id">{clause.document_id}</span>, clause{" "}
          <span className="id">{clause.id}</span>
        </span>
        <span className="block text-soft">
          Effective {date(clause.effective_from)}{" "}
          {clause.effective_to ? `to ${date(clause.effective_to)}` : "until terminated"}
        </span>
      </figcaption>
      <blockquote className="max-w-prose">
        {found ? (
          <>
            {found.before}
            <mark className="bg-mark text-ink">{found.match}</mark>
            {found.after}
          </>
        ) : (
          clause.text
        )}
      </blockquote>
      {quote && !found && (
        <p className="mt-2 text-sm font-medium">
          The quoted words were not found in this clause: “{quote}”
        </p>
      )}
    </figure>
  );
}
