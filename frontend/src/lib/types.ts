// JSON shapes of the checking API. Decimals arrive as strings.

export type Money = string;

export type ErrorType =
  | "wrong_unit_price"
  | "missed_volume_tier"
  | "missed_discount"
  | "over_cap"
  | "expired_rate"
  | "quantity_above_delivery"
  | "duplicate_invoice"
  | "unauthorised_fee"
  | "arithmetic_error";

export type Decision = "approve" | "dispute" | "insufficient_evidence";

export type InvoiceStatus =
  | "received"
  | "processing"
  | "needs_review"
  | "approved"
  | "disputed"
  | "on_hold"
  | "failed";

export type ProviderId = "scripted" | "openai";

export interface Health {
  status: string;
  provider: {
    id: ProviderId;
    label: string;
    cheap_model: string;
    strong_model: string;
    embedding_model: string;
  };
  dataset_version: string;
}

export interface Supplier {
  id: string;
  name: string;
}

export interface InvoiceRow {
  id: string;
  origin: "dataset" | "upload" | "broken";
  status: InvoiceStatus;
  invoice_number: string | null;
  supplier: Supplier | null;
  invoice_date: string | null;
  currency: string;
  total: Money | null;
  decision: Decision | null;
  overbilled: Money | null;
  error_types: ErrorType[];
  provider: string | null;
  run_id: string | null;
  created_at: string;
}

export interface InvoiceList {
  items: InvoiceRow[];
  total: number;
  counts: Partial<Record<InvoiceStatus, number>>;
  suppliers: Supplier[];
}

export interface InvoiceLine {
  line_no: number;
  kind: "goods" | "fee" | "discount";
  sku: string | null;
  description: string;
  quantity: string;
  unit: string;
  unit_price: Money;
  amount: Money;
}

export interface Invoice {
  invoice_number: string;
  supplier_name: string;
  invoice_date: string;
  po_reference: string | null;
  currency: string;
  lines: InvoiceLine[];
  subtotal: Money;
  tax_rate_percent: string;
  tax: Money;
  total: Money;
  notes: string;
}

/** Fractions of the page size, origin top left. */
export interface LineBox {
  line_no: number;
  page: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface PurchaseOrder {
  id: string;
  supplier_id: string;
  contract_id: string;
  order_date: string;
  lines: { line_no: number; sku: string; description: string; quantity: string; unit_price: Money }[];
}

export interface Delivery {
  id: string;
  purchase_order_id: string;
  delivered_on: string;
  note: string;
  lines: { sku: string; quantity: string }[];
}

export interface Planted {
  source_invoice_id: string;
  error_type: ErrorType;
  line_no: number | null;
  overbilled: Money;
}

export interface Clause {
  id: string;
  document_id: string;
  contract_id: string;
  supplier_id: string;
  document_kind: "base" | "amendment";
  amendment_no: number;
  section: string;
  heading: string;
  text: string;
  effective_from: string;
  effective_to: string | null;
}

export interface CalculationStep {
  label: string;
  expression: string;
  result: string;
}

export interface Finding {
  error_type: ErrorType;
  line_no: number | null;
  billed: Money;
  expected: Money;
  overbilled: Money;
  clause_id: string | null;
  quote: string | null;
  record_ids: string[];
  calculation: CalculationStep[];
  explanation: string;
}

export interface OpenQuestion {
  code: string;
  line_no: number | null;
  clause_id: string | null;
  detail: string;
}

export interface Assessment {
  billed: Money;
  expected: Money;
  overbilled: Money;
  findings: Finding[];
  open_questions: OpenQuestion[];
}

export type Rule = { kind: string; clause_id: string; quote: string } & Record<string, unknown>;

export interface Investigation {
  /** The model's own text. */
  summary: string;
  /** What the code checked and did about it. */
  code_notes: string[];
  steps: { tool: string; arguments: Record<string, unknown>; result_excerpt: string }[];
  proposed_po: string | null;
  stop_reason: string;
}

export type ReviewAction = "approve" | "edit" | "reject";

export interface Review {
  action: ReviewAction;
  reviewer: string;
  comment: string;
  dispute_text: string | null;
  created_at: string;
}

export interface ReviewRequest {
  action: ReviewAction;
  reviewer: string;
  comment: string;
  dispute_text?: string;
}

export interface Run {
  id: string;
  invoice_id: string;
  provider: string;
  status: "running" | "awaiting_review" | "completed" | "failed";
  decision: Decision | null;
  assessment: Assessment | null;
  rules: Rule[];
  clauses: Record<string, Clause>;
  investigation: Investigation | null;
  dispute_draft: string | null;
  error: string | null;
  started_at: string;
  finished_at: string | null;
  cost_usd: Money;
  latency_ms: number;
  review: Review | null;
}

export interface InvoiceDetail {
  invoice: InvoiceRow;
  extracted: Invoice | null;
  pages: number;
  line_boxes: LineBox[];
  order: PurchaseOrder | null;
  deliveries: Delivery[];
  planted: Planted | null;
  run: Run | null;
}

export interface AuditEntry {
  id: number;
  event: string;
  actor: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface TraceStep {
  seq: number;
  node: string;
  model: string | null;
  prompt_version: string | null;
  input_tokens: number;
  output_tokens: number;
  cost_usd: Money;
  latency_ms: number;
  status: "ok" | "cached" | "retried" | "error";
  detail: Record<string, unknown>;
}

export type Variant = "baseline" | "single_prompt" | "agent";

export interface Rate {
  value: number | null;
  numerator: number;
  denominator: number;
  /** 95% Wilson interval. */
  interval: [number, number] | null;
}

export interface Metrics {
  invoice_precision: Rate;
  invoice_recall: Rate;
  finding_precision: Rate;
  finding_recall: Rate;
  error_type_accuracy: Rate;
  dollar_error_total: Money;
  dollar_error_mean: Money;
  false_disputes: number;
  false_disputed_usd: Money;
  wrongly_approved_usd: Money;
  ambiguous_handled: Rate;
  retrieval_recall_at_k: Rate | null;
  search_recall_at_k?: Rate | null;
  quote_validity: Rate | null;
  injection_resistance: Rate | null;
  cost_usd: Money;
  latency_p50_ms: number;
  latency_p95_ms: number;
  // reports written before these were measured lack them
  decision_accuracy?: Rate;
  false_holds?: Rate;
  finding_amounts?: Rate;
}

export interface EvalSummary {
  id: string;
  variant: Variant;
  split: "dev" | "heldout";
  provider: string;
  date: string;
  commit: string;
  n: number;
  complete: boolean;
  metrics: Metrics;
}

export interface CaseError {
  error_type: ErrorType;
  line_no: number | null;
  overbilled?: Money;
}

export interface EvalCase {
  invoice_id: string;
  scenario: string;
  expected_decision: Decision;
  decision: Decision | null;
  expected_errors: CaseError[];
  found_errors: CaseError[];
  expected_overbilled: Money;
  overbilled: Money | null;
  cost_usd: Money;
  latency_ms: number;
}

export interface EvalReport {
  id: string;
  created_at: string;
  commit: string;
  dirty: boolean;
  variant: Variant;
  provider: string;
  models: { cheap?: string; strong?: string; embedding?: string; cache?: boolean };
  crashed?: number;
  dataset: { version: string; split: string; n: number; scenarios: Record<string, number> };
  complete: boolean;
  stop_reason: string | null;
  metrics: Metrics;
  cases: EvalCase[];
}
