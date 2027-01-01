import type {
  AuditEntry,
  ErrorType,
  EvalReport,
  EvalSummary,
  Health,
  InvoiceDetail,
  InvoiceList,
  InvoiceRow,
  ReviewRequest,
  Run,
  TraceStep,
} from "./types";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

// Server components talk to the API directly; the browser goes through /api on this origin,
// which adds the token.
const base = () =>
  typeof window === "undefined" ? (process.env.API_URL ?? "http://127.0.0.1:8101") : "";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(base() + path, { cache: "no-store", ...init });
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const detail =
      body && typeof body === "object" && "detail" in body && typeof body.detail === "string"
        ? body.detail
        : `The service answered ${response.status}.`;
    throw new ApiError(response.status, detail);
  }
  return response.json() as Promise<T>;
}

const id = encodeURIComponent;

// not crypto.randomUUID, which exists only on https and localhost
export const submissionKey = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");

const postJson = (body: unknown, headers: Record<string, string> = {}): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json", ...headers },
  body: JSON.stringify(body),
});

export const api = {
  health: () => request<Health>("/health"),
  invoices: (query: URLSearchParams) => request<InvoiceList>(`/api/invoices?${query}`),
  invoice: (invoiceId: string) => request<InvoiceDetail>(`/api/invoices/${id(invoiceId)}`),
  audit: (invoiceId: string) => request<AuditEntry[]>(`/api/invoices/${id(invoiceId)}/audit`),
  breakable: (invoiceId: string) =>
    request<{ error_types: ErrorType[] }>(`/api/invoices/${id(invoiceId)}/breakable`),
  upload: (file: File) => {
    const form = new FormData();
    form.set("file", file);
    return request<InvoiceRow>("/api/invoices", { method: "POST", body: form });
  },
  startRun: (invoiceId: string) =>
    request<{ run_id: string }>(`/api/invoices/${id(invoiceId)}/runs`, { method: "POST" }),
  breakInvoice: (invoiceId: string, errorType: ErrorType) =>
    request<{ invoice_id: string; run_id: string }>(
      `/api/invoices/${id(invoiceId)}/break`,
      postJson({ error_type: errorType }),
    ),
  run: (runId: string) => request<Run>(`/api/runs/${id(runId)}`),
  trace: (runId: string) => request<TraceStep[]>(`/api/runs/${id(runId)}/trace`),
  review: (runId: string, body: ReviewRequest, idempotencyKey: string) =>
    request<{ run: Run; invoice: InvoiceRow }>(
      `/api/runs/${id(runId)}/review`,
      postJson(body, { "Idempotency-Key": idempotencyKey }),
    ),
  evals: () => request<EvalSummary[]>("/api/evals"),
  evalReport: (reportId: string) => request<EvalReport>(`/api/evals/${id(reportId)}`),
};
