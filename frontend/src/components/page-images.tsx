/* eslint-disable @next/next/no-img-element -- page renders come from the API at their own size */
import { padBoxes } from "@/lib/boxes";
import type { InvoiceDetail } from "@/lib/types";

interface Props {
  detail: InvoiceDetail;
  disputed: number[];
  selectedLine: number | null;
  onSelect: (lineNo: number) => void;
}

export function PageImages({ detail, disputed, selectedLine, onSelect }: Props) {
  const base = `/api/invoices/${encodeURIComponent(detail.invoice.id)}`;
  const boxes = padBoxes(detail.line_boxes).filter((box) => disputed.includes(box.line_no));
  return (
    <div>
      <p className="mb-2 flex flex-wrap justify-between gap-2 text-sm">
        <span className="text-soft">
          {[
            detail.pages > 1 && `${detail.pages} pages.`,
            boxes.length > 0 && "Disputed lines are outlined in red.",
          ]
            .filter(Boolean)
            .join(" ")}
        </span>
        <a className="ml-auto" href={`${base}/pdf`} target="_blank">
          Open the PDF
        </a>
      </p>
      {detail.pages === 0 && (
        <p className="border border-rule bg-sheet p-4">No page image is available.</p>
      )}
      {Array.from({ length: detail.pages }, (_, index) => index + 1).map((page) => (
        <div key={page} className="relative mb-4 border border-rule bg-sheet">
          <img
            src={`${base}/pages/${page}.png`}
            alt={`Page ${page} of invoice ${detail.invoice.invoice_number ?? detail.invoice.id}`}
            className="block w-full"
          />
          {boxes
            .filter((box) => box.page === page)
            .map((box) => {
              const selected = box.line_no === selectedLine;
              return (
                <button
                  key={box.line_no}
                  id={`box-${box.line_no}`}
                  aria-label={`Show the finding on line ${box.line_no}`}
                  aria-pressed={selected}
                  onClick={() => onSelect(box.line_no)}
                  className={`absolute cursor-pointer border-red ${selected ? "border-2 bg-red/10" : "border"}`}
                  style={{
                    left: `${box.x0 * 100}%`,
                    top: `${box.y0 * 100}%`,
                    width: `${(box.x1 - box.x0) * 100}%`,
                    height: `${(box.y1 - box.y0) * 100}%`,
                  }}
                />
              );
            })}
        </div>
      ))}
    </div>
  );
}
