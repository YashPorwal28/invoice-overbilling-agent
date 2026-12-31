import { DECISION, STATUS } from "@/lib/labels";
import type { Decision, InvoiceStatus } from "@/lib/types";

// The words carry the meaning; colour and the leading mark only repeat it.
const STATUS_STYLE: Record<InvoiceStatus, [string, string]> = {
  received: ["○", "text-soft"],
  processing: ["◔", "text-soft"],
  needs_review: ["●", "font-semibold"],
  approved: ["✓", "text-green"],
  disputed: ["✕", "font-semibold"],
  on_hold: ["‖", "font-semibold"],
  failed: ["!", "font-semibold"],
};

export function StatusText({ status }: { status: InvoiceStatus }) {
  const [mark, style] = STATUS_STYLE[status];
  return (
    <span className={`whitespace-nowrap ${style}`}>
      <span aria-hidden="true" className="mr-1.5 inline-block w-3 text-center">
        {mark}
      </span>
      {STATUS[status]}
    </span>
  );
}

export function DecisionText({ decision }: { decision: Decision }) {
  return <span className={decision === "approve" ? "text-green" : ""}>{DECISION[decision]}</span>;
}
