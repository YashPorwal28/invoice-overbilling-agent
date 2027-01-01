import { dateTime } from "@/lib/format";
import type { AuditEntry } from "@/lib/types";

export function AuditHistory({ entries }: { entries: AuditEntry[] }) {
  return (
    <section>
      <h2>Audit history</h2>
      {entries.length === 0 ? (
        <p className="text-soft">Nothing has been recorded for this invoice.</p>
      ) : (
        <table className="ledger stack">
          <thead>
            <tr>
              <th className="w-52">When</th>
              <th className="w-40">Who</th>
              <th className="w-56">Event</th>
              <th>Details</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((entry) => (
              <tr key={entry.id}>
                <td data-label="When" className="whitespace-nowrap tabular-nums">
                  {dateTime(entry.created_at)}
                </td>
                <td data-label="Who">{entry.actor}</td>
                <th data-label="Event">{entry.event.replaceAll("_", " ")}</th>
                <td data-label="Details">
                  <details>
                    <summary>Show</summary>
                    <pre className="id mt-1 whitespace-pre-wrap text-left">
                      {JSON.stringify(entry.payload, null, 2)}
                    </pre>
                  </details>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
