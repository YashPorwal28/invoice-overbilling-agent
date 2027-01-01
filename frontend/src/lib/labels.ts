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
  edit: "recorded a dispute in their own words",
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

const OPEN_QUESTION: Record<string, string> = {
  unknown_supplier: "Unknown supplier",
  purchase_order_not_found: "Purchase order not found",
  no_contract_in_force: "No contract in force",
  no_price_term: "No price term",
  ambiguous_term: "Ambiguous term",
  conflicting_terms: "Conflicting terms",
  no_delivery_record: "No delivery record",
  item_not_on_order: "Item not on the order",
  unreadable_invoice: "Invoice unreadable",
  unverified_quote: "Quote not verified",
  budget_exhausted: "Spending limit reached",
};

const sentence = (code: string) => code[0].toUpperCase() + code.slice(1).replaceAll("_", " ");

export const openQuestionLabel = (code: string) => OPEN_QUESTION[code] ?? sentence(code);

const EARLY_STOP: Record<string, string> = {
  token_budget: "it used up its token budget",
  budget: "the run reached its spending limit",
  step_limit: "it reached the step limit",
  timeout: "it took too long",
  error: "it hit an error",
};

export const earlyStop = (reason: string) => EARLY_STOP[reason] ?? reason.replaceAll("_", " ");

export const ORIGIN = { dataset: null, upload: "Uploaded", broken: "Test copy" };
