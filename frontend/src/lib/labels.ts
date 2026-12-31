import type { Decision, ErrorType, InvoiceStatus, ReviewAction, Variant } from "./types";

export const STATUS: Record<InvoiceStatus, string> = {
  needs_review: "Needs review",
  received: "Not checked",
  processing: "Checking",
  approved: "Approved",
  disputed: "Disputed",
  on_hold: "On hold",
  failed: "Check failed",
};

export const DECISION: Record<Decision, string> = {
  approve: "Approve",
  dispute: "Dispute",
  insufficient_evidence: "Not enough evidence",
};

export const ERROR_TYPE: Record<ErrorType, string> = {
  wrong_unit_price: "Wrong unit price",
  missed_volume_tier: "Missed volume tier",
  missed_discount: "Missed discount",
  over_cap: "Over the cap",
  expired_rate: "Expired rate",
  quantity_above_delivery: "More than delivered",
  duplicate_invoice: "Duplicate invoice",
  unauthorised_fee: "Fee not allowed",
  arithmetic_error: "Arithmetic error",
};

export const REVIEW_ACTION: Record<ReviewAction, string> = {
  approve: "accepted the recommendation",
  edit: "sent an edited dispute",
  reject: "rejected the recommendation",
};

export const VARIANT: Record<Variant, string> = {
  baseline: "Rules-only baseline",
  single_prompt: "Single prompt",
  agent: "Agent",
};

export const SPLIT = { dev: "Development split", heldout: "Held-out split" };

export const onLine = (lineNo: number | null) =>
  lineNo === null ? "Whole invoice" : `Line ${lineNo}`;
